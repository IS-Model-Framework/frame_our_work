import json
import re

from .domain import WorkStatus

_LOCAL_PATH = re.compile(
    r"(?i)(?:[a-z]:[\\/]|\\\\(?:localhost|[a-z0-9_.-]+)\\|"
    r"(?:^|[\s(\[<{])~[/\\]|(?:^|[\s(\[<{])/(?:users|home|private|tmp|var|workspace|workspaces|root|opt|etc)(?:[/\\]|$))"
)
_CREDENTIAL = re.compile(
    r"(?i)(?:\b(?:sk|pk|rk|ghp|github_pat|xox[baprs]-|AIza|AKIA)[-_a-z0-9]{8,}\b|"
    r"\b(?:api[_ -]?key|access[_ -]?token|secret|password|authorization)\s*[:=]\s*\S+)"
)
_SENSITIVE_SECTION = re.compile(
    r"(?im)^\s*(?:prompt|system\s+prompt|developer\s+prompt|user\s+prompt|"
    r"(?:model|llm)\s+output|raw\s+(?:log|trace)|provider\s+(?:setting|config)|"
    r"(?:environment|env)\s+(?:variable|var)|cc\s*switch)\s*[:=]"
)
_LOG_LINE = re.compile(
    r"(?im)\b\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?"
    r"(?:z|[+-]\d{2}:?\d{2})?\s+(?:trace|debug|info|warn(?:ing)?|error|fatal)\b"
)
_PROVIDER_ASSIGNMENT = re.compile(
    r"(?im)^\s*(?:model|llm|temperature|endpoint|base[_ -]?url|api[_ -]?base|provider)\s*[:=]\s*\S+"
)
_ENV_ASSIGNMENT = re.compile(r"(?im)^\s*[A-Z][A-Z0-9_]{2,}\s*=\s*\S+")


def _validate_markdown(text):
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 16000:
        return False
    # Shared assets are deliberately limited to reviewable, reusable prose. The
    # server cannot reliably redact arbitrary Markdown, so reject common carriers
    # for local paths, credentials, prompts, provider settings, and raw logs.
    return not any(
        pattern.search(text)
        for pattern in (
            _LOCAL_PATH,
            _CREDENTIAL,
            _SENSITIVE_SECTION,
            _LOG_LINE,
            _PROVIDER_ASSIGNMENT,
            _ENV_ASSIGNMENT,
        )
    )


def clean(text, limit=160):
    if not _validate_markdown(text) or len(text) > limit or re.search(r"(?i)\bbearer\s+\S+", text):
        raise ValueError("内容包含本机路径、敏感字段或超长文本")


def validate(row):
    if (
        not isinstance(row, dict)
        or type(row.get("version")) is not int
        or not 0 <= row["version"] < 2**31
    ):
        raise ValueError("invalid version")
    common = {"kind", "id", "version", "title"}
    clean(row["title"])
    if row["kind"] == "work":
        required = common | {
            "profile",
            "status",
            "used",
            "budget",
            "stages",
            "digest",
            "branch",
            "executionGate",
        }
        if (
            set(row) - required
            or (required - {"executionGate"}) - set(row)
            or not re.fullmatch(r"work_[a-f0-9]{12}", row["id"])
        ):
            raise ValueError("invalid work")
        WorkStatus(row["status"])
        if not all(type(row[k]) is int and 0 <= row[k] <= 10000 for k in ("used", "budget")):
            raise ValueError("invalid counters")
        if not isinstance(row["stages"], list) or len(row["stages"]) > 50:
            raise ValueError("invalid stages")
        for stage in row["stages"]:
            clean(stage, 80)
        clean(row["profile"], 80)
        if row["branch"] != "":
            clean(row["branch"])
        if not re.fullmatch(r"(?:[a-f0-9]{64})?", row["digest"]):
            raise ValueError("invalid digest")
        gate = row.get("executionGate")
        if gate is not None:
            if not isinstance(gate, dict) or set(gate) != {
                "stage", "evidenceDigest", "evidenceId", "audit"
            }:
                raise ValueError("invalid execution gate")
            if gate["stage"] is not None and gate["stage"] not in {
                "observe", "suggest", "dispatch-local", "dispatch-remote",
                "release", "blocked", "rolled-back",
            }:
                raise ValueError("invalid execution gate stage")
            if not re.fullmatch(r"(?:[a-f0-9]{64})?", gate["evidenceDigest"]):
                raise ValueError("invalid execution gate evidence")
            if gate["evidenceId"] != "":
                clean(gate["evidenceId"], 160)
            if not isinstance(gate["audit"], list) or len(gate["audit"]) > 100:
                raise ValueError("invalid execution gate audit")
            for item in gate["audit"]:
                if (
                    not isinstance(item, dict)
                    or set(item) != {"sequence", "action", "fromStage", "toStage"}
                    or type(item["sequence"]) is not int
                    or not isinstance(item["action"], str)
                    or not isinstance(item["toStage"], str)
                ):
                    raise ValueError("invalid execution gate audit")
                clean(item["action"], 80)
                clean(item["toStage"], 80)
                if item["fromStage"] is not None:
                    clean(item["fromStage"], 80)
    elif row["kind"] in ("skill", "memory", "node"):
        if (
            set(row) != common | {"text", "module", "retired", "workId"}
            or not re.fullmatch(r"[a-z0-9_-]{12,72}", row["id"])
            or not re.fullmatch(r"work_[0-9a-f]{12}", row["workId"])
            or type(row["retired"]) is not bool
            or not row["version"]
        ):
            raise ValueError("invalid asset")
        clean(row["text"], 16000)
        clean(row["module"], 80)
    elif row["kind"] in ("bot", "template"):
        required = common | {"text", "module", "retired", "workId"}
        optional = {"published", "accepted", "downloadable", "definition", "profile", "digest", "executor"}
        if set(row) - required - optional or not re.fullmatch(r"[a-z0-9_-]{3,72}", row["id"]):
            raise ValueError("invalid team asset")
        if not re.fullmatch(r"(?:work_[0-9a-f]{12})?", row["workId"]):
            raise ValueError("invalid asset work")
        if type(row["retired"]) is not bool:
            raise ValueError("invalid asset state")
        clean(row["text"], 16000)
        clean(row["module"], 80)
        for key in ("published", "accepted", "downloadable"):
            if key in row and type(row[key]) is not bool:
                raise ValueError("invalid asset state")
        if "definition" in row:
            clean(json.dumps(row["definition"], ensure_ascii=False), 16000)
    else:
        raise ValueError("invalid record type")
    return row


def work_record(row):
    contract = row["contract"] or (row.get("draft") or {}).get("preview") or {}
    graph = contract.get("budget", {}).get("graph", {})
    gate = next(
        (e["payload"] for e in reversed(row.get("evidence", ())) if e["kind"] == "execution_gate"),
        {},
    )
    execution_gate = {
        "stage": gate.get("stage"),
        "evidenceDigest": gate.get("evidenceDigest") or "",
        "evidenceId": gate.get("evidenceId") or "",
        "audit": [
            {
                "sequence": item["sequence"],
                "action": item["action"],
                "fromStage": item.get("fromStage"),
                "toStage": item["toStage"],
            }
            for item in gate.get("audit", ())
        ],
    }
    return validate(
        dict(
            kind="work",
            id=row["work_id"],
            title=row["title"],
            version=row["version"],
            profile=contract.get("execution_profile_id", "unknown"),
            status=row["status"],
            used=row["trials_used"],
            budget=row["max_trials"],
            digest=row["contract_digest"] or "",
            branch=contract.get("workload", {}).get("branch") or "",
            stages=[s["name"] for s in graph.get("stages", [])],
            executionGate=execution_gate,
        )
    )


def asset_record(row):
    return validate(
        {
            k: row[k]
            for k in ("kind", "id", "version", "title", "text", "module", "retired", "workId")
        }
    )
