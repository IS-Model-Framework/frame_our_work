"""Version-pinned templates and resumable, per-Work Bot execution.

The host supplies trusted handlers, a scoped Bot catalog and authenticated gate
actors. Only the server assigns seq. Local events remain replayable as evidence.
"""

from __future__ import annotations

import re
from copy import deepcopy
from graphlib import CycleError, TopologicalSorter
from typing import Mapping

from .cognition import ReadonlySnapshot
from .domain import ACCEPTANCE_MODES, BotDefinition, canonical_json, digest_json, utc_now
from .store import StoreError
from .trusted_execution import TrustedExecution

SCHEMA = "fow.bot-graph.v1"
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,159}")
INVITE = re.compile(r"(?:invite|邀请)\s*[:：]\s*([\w.:-]+)(?:@([1-9]\d*))?", re.I)


def _id(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise StoreError("invalid Bot or instance ID")
    return value


def _number(value, maximum=2**31 - 1):
    if type(value) is not int or not 1 <= value <= maximum:
        raise StoreError(f"expected integer in 1..{maximum}")
    return value


def _mode(*modes):
    if any(not isinstance(m, str) or m not in ACCEPTANCE_MODES for m in modes):
        raise StoreError("invalid gateMode")
    active = set(modes) - {"none"}
    return "both" if len(active) > 1 else next(iter(active), "none")


def legacy_bots(graph):
    """Project selected children, expanding a stage dependency to all active instances."""
    stages = graph["stages"]
    selected = {}
    for stage in stages:
        selected[stage["id"]] = [
            child
            for child in stage["children"]
            if not stage.get("selected") or child["ref"] == stage["selected"]
        ]
    result = []
    for stage in stages:
        deps = [f"{key}::{child['ref']}" for key in stage["requires"] for child in selected[key]]
        for child in selected[stage["id"]]:
            result.append(
                dict(
                    id=f"{stage['id']}::{child['ref']}",
                    botId=child["id"],
                    version=child["version"],
                    dependsOn=deps,
                    gateMode="before_start" if stage["id"] in {"contract", "archive"} else "none",
                )
            )
    return result


class TemplateGraph:
    """Validate the complete topology before saving or executing any instance."""

    @classmethod
    def from_graph(cls, graph, catalog=None):
        if not isinstance(graph, Mapping):
            raise StoreError("expected a TemplateGraph object")
        bots = graph.get("bots")
        if bots is None:
            bots = legacy_bots(graph) if graph.get("stages") else graph.get("templateInstances")
        if not isinstance(bots, list) or not 1 <= len(bots) <= 256:
            raise StoreError("expected 1..256 Bot instances")
        definitions = {}
        raw_defs = graph.get("botDefinitions", []) if catalog is None else catalog
        if isinstance(raw_defs, Mapping):
            raw_defs = raw_defs.values()
        for raw in raw_defs:
            raw = raw.to_dict() if isinstance(raw, BotDefinition) else raw
            if not isinstance(raw, Mapping):
                raise StoreError("invalid Bot definition")
            _number(raw.get("version"))
            targets = raw.get("callableBots", raw.get("callable_bots", []))
            if not isinstance(targets, (list, tuple)):
                raise StoreError("invalid callable_bots")
            for target in targets:
                _id(target)
            try:
                bot = BotDefinition.from_dict(deepcopy(raw))
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise StoreError(f"invalid Bot definition: {exc}") from exc
            key = (_id(bot.bot_id), bot.version)
            if key in definitions:
                raise StoreError("duplicate Bot version")
            definitions[key] = bot
        nodes = {}
        for item in bots:
            if not isinstance(item, Mapping):
                raise StoreError("invalid template instance")
            instance = _id(item.get("id"))
            key = _id(item.get("botId")), _number(item.get("version"))
            if instance in nodes or key not in definitions:
                raise StoreError(f"duplicate instance or missing Bot version: {instance}")
            deps = item.get("dependsOn", [])
            if not isinstance(deps, list) or len({_id(d) for d in deps}) != len(deps):
                raise StoreError("dependsOn must be a list of unique instance IDs")
            gate = _mode(
                item.get("gateMode", "none"),
                definitions[key].acceptance_gate.get("mode", "none"),
                "before_start" if item.get("onEnter") else "none",
                "after_finish" if item.get("onExit") else "none",
            )
            nodes[instance] = dict(
                id=instance, botId=key[0], version=key[1], dependsOn=list(deps), gateMode=gate
            )
        if any(dep not in nodes for item in nodes.values() for dep in item["dependsOn"]):
            raise StoreError("unknown dependency")
        try:
            order = tuple(
                TopologicalSorter({k: v["dependsOn"] for k, v in nodes.items()}).static_order()
            )
        except CycleError as exc:
            raise StoreError("dependency cycle") from exc
        obj = cls()
        obj.bots = [nodes[key] for key in order]
        obj.definitions = definitions
        obj.max_depth = _number(graph.get("maxDepth", 3), 8)
        obj.max_calls = _number(graph.get("maxCalls", max(64, len(nodes))), 512)
        if obj.max_calls < len(nodes):
            raise StoreError("maxCalls smaller than fixed graph")
        return obj

    def freeze(self, prompt=""):
        # Only retain reachable definitions from the caller's authorized catalog.
        keys = {(item["botId"], item["version"]) for item in self.bots}
        for _ in range(self.max_depth):
            allowed = {target for key in keys for target in self.definitions[key].callable_bots}
            keys.update(key for key in self.definitions if key[0] in allowed)
        return dict(
            schema=SCHEMA,
            bots=deepcopy(self.bots),
            maxDepth=self.max_depth,
            maxCalls=self.max_calls,
            botDefinitions=[self.definitions[key].to_dict() for key in sorted(keys)],
            **draft_prompt(prompt, self),
        )

    def target(self, caller, name, version=None):
        if name not in caller.callable_bots or caller.execution_mode == "code_only":
            return None
        if any(item["botId"] == name for item in self.bots):
            return None  # cannot duplicate a fixed node ahead of its prerequisites
        choices = [
            b for (bid, v), b in self.definitions.items() if bid == name and version in (None, v)
        ]
        return choices[0] if len(choices) == 1 else None


def draft_prompt(prompt, template):
    """One explicit invite:botId[@version] per line. Never execute prose or model output here."""
    if not isinstance(prompt, str) or len(prompt) > 16000:
        raise StoreError("invalid prompt")
    invites, warnings = [], []
    for line in prompt.splitlines():
        match = INVITE.fullmatch(line.strip())
        if not match:
            if re.match(r"^(invite|邀请)\b", line.strip(), re.I):
                warnings.append("expected invite:botId[@version]")
            continue
        name, version = match.groups()
        for node in template.bots:
            caller = template.definitions[node["botId"], node["version"]]
            target = template.target(caller, name, int(version) if version else None)
            if target:
                item = dict(caller=node["id"], botId=name, version=target.version)
                if item not in invites:
                    invites.append(item)
                break
        else:
            warnings.append(f"{name}: not callable, already fixed, or ambiguous version")
    if len(invites) + len(template.bots) > template.max_calls:
        raise StoreError("prompt exceeds call budget")
    return dict(prompt=prompt, invitations=invites, warnings=warnings)


def event_sink(writer, team_id=None):
    """Bind TeamSession.append_run_event or partial(hub.append_run_event, token).

    Consume the saved event returned by the underlying writer, not an HTTP response.
    Local FowStore writers additionally require an existing trial as runId.
    """
    if not callable(writer):
        raise StoreError("event writer must be callable")

    def sink(event):
        run_id = _id(event.get("runId"))
        _id(event.get("eventId"))
        data = event.get("data", event.get("payload", {}))
        if not isinstance(data, Mapping):
            raise StoreError("event data must be an object")
        outgoing = deepcopy(dict(event, data=dict(data)))
        outgoing.pop("seq", None)
        if team_id is None:
            saved = writer(run_id, outgoing)
        else:
            saved = writer(run_id, outgoing, team_id)
        if not isinstance(saved, Mapping):
            raise StoreError("event writer must return the saved event object")
        if saved.get("eventId") != event.get("eventId") or saved.get("runId") != event.get("runId"):
            raise StoreError("event writer returned a different event identity")
        if type(saved.get("seq")) is not int or saved["seq"] < 1:
            raise StoreError("event writer must return a positive server seq")
        return {"seq": saved["seq"]}

    return sink


def prompt_draft(prompt, graph, catalog=None):
    """Validate a prompt against an authorized graph and return draft/warnings."""
    template = TemplateGraph.from_graph(graph, catalog) if not isinstance(graph, TemplateGraph) else graph
    return dict(template=template.freeze(prompt), valid=True)


def validate_prompt_draft(draft, catalog=None):
    if not isinstance(draft, Mapping) or "prompt" not in draft:
        raise StoreError("prompt draft must contain prompt")
    graph = draft.get("graph") or draft.get("templateGraph")
    if graph is None:
        return draft_prompt(draft["prompt"], TemplateGraph.from_graph(draft["template"], catalog))
    return prompt_draft(draft["prompt"], graph, catalog)

def is_graph(work):
    return (work.get("contract") or {}).get("budget", {}).get("graph", {}).get("schema") == SCHEMA




def snapshot(work):
    return next(
        (e["payload"] for e in reversed(work["evidence"]) if e["kind"] == "run_graph"), None
    )


def events(work):
    return [e["payload"] for e in work["evidence"] if e["kind"] == "run_event"]


def event_page(records, after_seq=0, limit=100):
    """GET /api/v2/runs/{runId}/events?afterSeq=0&limit=100; exclude unassigned events."""
    if type(after_seq) is not int or after_seq < 0:
        raise StoreError("invalid afterSeq")
    _number(limit, 100)
    indexed = {}
    for e in records:
        if type(e["seq"]) is int and e["seq"] > after_seq:
            indexed.setdefault((e["runId"], e["eventId"]), e)
    return sorted(indexed.values(), key=lambda e: e["seq"])[:limit]


def append_event(store, work_id, kind, call, payload, *, event_id, sink=None):
    """Append within the caller's Work transaction. Never invent a server cursor."""
    with store.write():
        index = {e["eventId"]: e for e in events(store.get_work(work_id)) if e["runId"] == work_id}
        if event_id in index:
            return index[event_id]
        return _publish(store, work_id, kind, call, payload, event_id, sink)


def _publish(store, work_id, kind, call, payload, event_id, sink):
    call = call or {}
    event = dict(
        runId=work_id,
        eventId=event_id,
        seq=None,
        ts=utc_now(),
        type=kind,
        instanceId=call.get("instanceId"),
        botId=call.get("botId"),
        callId=call.get("callId"),
        parentCallId=call.get("parentCallId"),
        attempt=call.get("attempt", 1),
        payload=deepcopy(payload),
    )
    canonical_json(event)
    if sink:
        response = sink(deepcopy(event))
        if response is not None:
            event["seq"] = _number(response["seq"], 2**63 - 1)
    store.add_evidence(work_id, "run_event", event, trusted=False)
    return event


class RunGraph:
    """One checkpoint per command. All effects except registered handlers stay in local evidence."""

    def __init__(
        self, work, store, handlers, agent, sink, cognitive=None, cognitive_scope=None,
        trusted_execution=None,
    ):
        self.work, self.store = work, store
        self.handlers, self.agent, self.sink = handlers, agent, sink
        self.cognitive, self.cognitive_scope = cognitive, cognitive_scope
        self.trusted_execution = trusted_execution
        self.trusted_binding = None
        contract = work["contract"]
        if digest_json(contract) != work["contract_digest"] or not is_graph(work):
            raise StoreError("invalid frozen Bot contract")
        self.graph = contract["budget"]["graph"]
        self.template = TemplateGraph.from_graph(self.graph)
        self.state = deepcopy(snapshot(work))
        if self.state and self.state.get("requiresTrustedExecution") and trusted_execution is None:
            raise StoreError("trusted execution required to resume this Run")
        self.emitted = {event["eventId"] for event in events(work)}
        if self.state is None:
            self.state = dict(
                runId=work["work_id"],
                status="running",
                members=[],
                calls=[],
                gates=[],
                decisions={},
            )
            for node in self.template.bots:
                self._member(node, "template")
            self._event(
                "run.started",
                None,
                dict(contractDigest=work["contract_digest"], warnings=self.graph["warnings"]),
            )

        if trusted_execution is not None:
            self.state["requiresTrustedExecution"] = True

    def _event(self, kind, call, payload):
        call = call or {}
        run_id = self.state["runId"]
        eid = digest_json([run_id, len(self.emitted), kind, call.get("callId")])
        append_event(self.store, run_id, kind, call, payload, event_id=eid, sink=self.sink)
        self.emitted.add(eid)

    def _member(self, node, source, parent=None):
        member = dict(
            instanceId=node["id"],
            botId=node["botId"],
            version=node["version"],
            source=source,
            gateMode=node["gateMode"],
            dependsOn=node["dependsOn"],
            parentCallId=parent,
        )
        self.state["members"].append(member)
        return self._attempt(member, 1, "")

    def _attempt(self, member, attempt, opinion):
        if len(self.state["calls"]) >= self.template.max_calls:
            raise StoreError("call budget exhausted")
        call = dict(
            member,
            callId=f"call_{len(self.state['calls']) + 1}",
            attempt=attempt,
            status="pending",
            opinion=opinion,
        )
        self.state["calls"].append(call)
        return call

    def _gate(self, call, phase):
        gate = dict(
            gateId=f"{self.state['runId']}:{call['callId']}:{phase}",
            callId=call["callId"],
            instanceId=call["instanceId"],
            phase=phase,
            status="waiting",
            attempt=call["attempt"],
        )
        self.state["gates"].append(gate)
        call["status"] = "waiting"
        self._event("gate.waiting", call, gate)

    def resolve(self, gate_id, decision, actor, opinion):
        if (
            not isinstance(actor, str)
            or not actor.strip()
            or not isinstance(opinion, str)
            or len(opinion) > 4000
        ):
            raise StoreError("invalid gate actor or opinion")
        if decision not in {"approve", "reject", "retry"} or (
            decision == "reject" and not opinion.strip()
        ):
            raise StoreError("invalid gate decision or missing rejection reason")
        gate = next((g for g in self.state["gates"] if g["gateId"] == gate_id), None)
        if gate is None:
            raise StoreError("unknown gate")
        key = f"{gate_id}:{decision}"
        data = dict(actor=actor, opinion=opinion, decision=decision, gateId=gate_id)
        previous = self.state["decisions"].get(key)
        if previous == data:
            return False
        if gate["status"] != "waiting" and not (
            gate["status"] == "rejected" and decision == "retry"
        ):
            raise StoreError("stale or conflicting gate decision")
        call = next(c for c in self.state["calls"] if c["callId"] == gate["callId"])
        if self.trusted_execution is not None and decision == "approve" and gate["phase"] == "after_finish":
            self._bind(call, self.template.definitions[call["botId"], call["version"]])
        gate.update(
            data, status={"approve": "approved", "reject": "rejected", "retry": "retried"}[decision]
        )
        self.state["decisions"][key] = data
        self._event("gate.resolved", call, gate)
        if decision == "retry":
            member = next(m for m in self.state["members"] if m["instanceId"] == call["instanceId"])
            self._attempt(member, call["attempt"] + 1, opinion or call.get("opinion", ""))
            call["status"] = "retried"
        elif decision == "reject":
            call.update(status="rejected", opinion=opinion)
        elif gate["phase"] == "before_start":
            call["status"] = "ready"
        else:
            self._finish(call)
        return True

    def _finish(self, call):
        call["status"] = "succeeded"
        self._event("subagent.finished", call, dict(status="succeeded"))

    def _invite(self, call, definition, requests):
        if not isinstance(requests, list) or len(requests) > self.template.max_calls:
            raise StoreError("invalid delegation request")
        invitations = [
            (i["botId"], i["version"], "prompt")
            for i in self.graph["invitations"]
            if i["caller"] == call["instanceId"]
        ]
        invitations.extend((_id(name), None, "dynamic") for name in requests)
        ancestors = {call["botId"]}
        parent = call["parentCallId"]
        while parent:
            ancestor = next(c for c in self.state["calls"] if c["callId"] == parent)
            ancestors.add(ancestor["botId"])
            parent = ancestor["parentCallId"]
        seen = set()
        approved = []
        for name, version, source in invitations:
            if name in seen:
                continue
            seen.add(name)
            target = self.template.target(definition, name, version)
            if not target or name in ancestors or len(ancestors) > self.template.max_depth:
                raise StoreError("delegation denied by callable_bots, fixed edges, cycle or depth")
            approved.append((target, source))
        if len(self.state["calls"]) + len(approved) > self.template.max_calls:
            raise StoreError("call budget exhausted")
        for target, source in approved:
            node = dict(
                id=f"@{call['callId']}:{len(self.state['members'])}",
                botId=target.bot_id,
                version=target.version,
                gateMode=target.acceptance_gate.get("mode", "none"),
                dependsOn=[],
            )
            child = self._member(node, source, call["callId"])
            self._event("bot.invited", child, dict(source=source, version=target.version))

    def _bind(self, call, bot):
        # A checkpoint can detect substitution, never authorize an execution. Revisit
        # the Hub even on retries and after resuming a gate in a different process.
        self.trusted_binding = None
        if not isinstance(self.trusted_execution, TrustedExecution):
            raise StoreError("trusted execution adapter required")
        receipt = self.trusted_execution(
            self.work, self.state["runId"], bot, node_id=call["instanceId"],
            checkpoint=self.state.get("trustedExecution"),
        )
        self.state["trustedExecution"] = {
            key: receipt[key] for key in ("executionId", "bindingId", "fingerprint", "revision")
        }
        self.trusted_binding = receipt

    def _execute(self, call, by_id):
        bot = self.template.definitions[call["botId"], call["version"]]
        code = bot.execution_mode == "code_only"
        handler = self.handlers.get(bot.code_entrypoint) if code else self.agent
        self._event(
            "subagent.started",
            call,
            dict(source=call["source"], version=bot.version, executionMode=bot.execution_mode),
        )

        def progress(kind, payload):
            allowed = {"code.log", "code.progress"} if code else {"agent.progress", "skill.read"}
            if kind not in allowed or not isinstance(payload, dict):
                raise StoreError("invalid executor progress")
            self._event(kind, call, payload)

        try:
            if not callable(handler):
                raise StoreError("missing registered executor")
            context = dict(
                runId=self.state["runId"],
                callId=call["callId"],
                instanceId=call["instanceId"],
                parentCallId=call["parentCallId"],
                attempt=call["attempt"],
                opinion=call["opinion"],
                bot=bot.to_dict(),
                objective=self.work["objective"],
                prompt=self.graph["prompt"],
                workload=self.work["contract"]["workload"],
                upstream={key: by_id[key]["result"] for key in call["dependsOn"]},
            )
            if call["parentCallId"]:
                context["parentOutput"] = next(
                    c["result"]["output"]
                    for c in self.state["calls"]
                    if c["callId"] == call["parentCallId"]
                )
            if self.trusted_execution is not None:
                self._bind(call, bot)
            if not code and self.cognitive is not None:
                bot_version = int(bot.version)
                if not isinstance(bot.bot_id, str) or not bot.bot_id:
                    raise StoreError("Agent Bot 缺少权威 botId")
                if not isinstance(bot_version, int) or bot_version < 1:
                    raise StoreError("Agent Bot 缺少权威 botVersion")
                if not isinstance(self.cognitive_scope, str) or not self.cognitive_scope:
                    raise StoreError("Agent 执行缺少可信 cognitive scope")
                if self.trusted_binding and self.cognitive_scope != "team:" + self.trusted_binding["teamId"]:
                    raise StoreError("trusted cognitive scope mismatch")
                injected = self.cognitive.inject(bot.bot_id, bot_version, self.cognitive_scope)
                context["cognitiveSnapshot"] = (
                    injected.to_dict() if isinstance(injected, ReadonlySnapshot) else injected
                )
            result = handler(deepcopy(context), progress)
            if self.trusted_execution is not None:
                self._bind(call, bot)  # revoked during execution: do not accept output or evidence
            if (
                not isinstance(result, dict)
                or not isinstance(result.get("output"), dict)
                or result.get("ok", True) is not True
            ):
                raise StoreError("invalid or failed Bot output")
            metrics, artifacts = result.get("metrics", {}), result.get("artifacts", [])
            if (
                not isinstance(metrics, dict)
                or not isinstance(artifacts, list)
                or not all(isinstance(a, dict) and a.get("artifactId") for a in artifacts)
            ):
                raise StoreError("invalid metrics or artifact references")
            canonical_json(result)
            if self.cognitive is not None and not code and self.cognitive_scope:
                evidence = result.get("cognitiveEvidence")
                if evidence is not None:
                    if not isinstance(evidence, dict):
                        raise StoreError("cognitive evidence must be an object")
                    self.cognitive.complete_task(
                        self.trusted_binding["taskId"] if self.trusted_binding else self.state["runId"],
                        bot_id=bot.bot_id,
                        bot_version=int(bot.version),
                        scope=self.cognitive_scope,
                        evidence=evidence,
                    )
                result.pop("cognitiveEvidence", None)
            call["result"] = deepcopy(
                dict(output=result["output"], metrics=metrics, artifacts=artifacts)
            )
            self._invite(call, bot, result.get("callableBots", []))
        except Exception as exc:
            call.update(status="failed", error=type(exc).__name__)
            self._event("subagent.finished", call, dict(status="failed", error=call["error"]))
            return
        if metrics:
            self._event("metrics", call, metrics)
        for artifact in artifacts:
            self._event("artifact", call, artifact)
        call["status"] = "joining"

    def advance(self):
        # Later attempts supersede earlier ones; frozen edges only ever read approved results.
        while True:
            current = {c["instanceId"]: c for c in self.state["calls"]}
            for call in current.values():
                if any(current[k]["status"] != "succeeded" for k in call["dependsOn"]):
                    continue
                status, mode = call["status"], call["gateMode"]
                if status == "pending" and mode in ("both", "before_start"):
                    self._gate(call, "before_start")
                elif status in ("pending", "ready"):
                    self._execute(call, current)
                elif status == "joining":
                    children = [c for c in current.values() if c["parentCallId"] == call["callId"]]
                    if any(c["status"] != "succeeded" for c in children):
                        continue
                    if children:
                        call["result"]["children"] = {
                            c["instanceId"]: c["result"] for c in children
                        }
                    if mode in ("both", "after_finish"):
                        self._gate(call, "after_finish")
                    else:
                        self._finish(call)
                else:
                    continue
                break
            else:
                break
        statuses = {c["status"] for c in current.values()}
        if "failed" in statuses:
            self.state["status"] = "failed"
        elif "rejected" in statuses:
            self.state["status"] = "rework_required"
        elif "waiting" in statuses:
            self.state["status"] = "waiting_approval"
        elif statuses == {"succeeded"}:
            self.state["status"] = "succeeded"
        else:
            raise StoreError("unresolvable graph state")
        if self.state["status"] in ("succeeded", "failed"):
            self._event("run.finished", None, dict(status=self.state["status"]))
        self.store.add_evidence(self.work["work_id"], "run_graph", self.state, trusted=False)
        return self.state
