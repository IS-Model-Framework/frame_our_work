"""Local model routes. Work contracts carry provider references, never credentials."""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import tomllib
from pathlib import Path
from urllib.parse import quote, urlsplit

from . import search
from .domain import canonical_json, digest_json
from .store import StoreError

STAGES = ("initial", "feedback", "diagnose")


def codex_cli():
    found = shutil.which("codex.exe" if os.name == "nt" else "codex")
    if found:
        return found
    files = sorted(
        Path.home().glob(".vscode/extensions/openai.chatgpt-*/bin/windows-x86_64/codex.exe")
    )
    return str(files[-1]) if files else None


def endpoint(url):
    p = urlsplit(url)
    if (
        not p.hostname
        or p.username
        or p.password
        or p.query
        or p.fragment
        or not (
            p.scheme == "https"
            or (p.scheme == "http" and p.hostname in ("localhost", "127.0.0.1", "::1"))
        )
    ):
        raise StoreError("API 地址须为 HTTPS 或本机回环地址。")
    return p


def usage(data):
    raw = data.get("usage") or {}

    def count(key, alt=None):
        value = raw.get(key, raw.get(alt))
        return value if type(value) is int and value >= 0 else None

    return {
        "input": count("input_tokens", "prompt_tokens"),
        "output": count("output_tokens", "completion_tokens"),
        "cached": count("cached_input_tokens")
        if "cached_input_tokens" in raw
        else (raw.get("input_tokens_details") or raw.get("prompt_tokens_details") or {}).get(
            "cached_tokens"
        ),
    }


def request_api(provider, model, prompt, effort=None):
    p = endpoint(provider["base"])
    responses = provider["wire"] == "responses"
    if effort is not None and not responses:
        raise StoreError("thinking effort 仅支持 Responses 协议；当前接口未声明支持。")
    route = "/responses" if responses else "/chat/completions"
    body = {"model": model}
    headers = {"Content-Type": "application/json"}
    path = p.path.rstrip("/")
    key = provider["key"]
    if provider["wire"] == "gemini":
        headers["x-goog-api-key"] = key
        route = (
            ("" if path.endswith(("/v1beta", "/v1")) else "/v1beta")
            + "/models/"
            + quote(model.removeprefix("models/"), safe="")
            + ":generateContent"
        )
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
    elif provider["wire"] == "anthropic":
        headers["anthropic-version"] = "2023-06-01"
        if provider.get("bearer"):
            headers["Authorization"] = "Bearer " + key
        else:
            headers["x-api-key"] = key
        route = "/messages" if path.endswith("/v1") else "/v1/messages"
        body.update(messages=[{"role": "user", "content": prompt}], max_tokens=2048)
    else:
        headers["Authorization"] = "Bearer " + key
        if responses:
            body.update(
                input=[{"role": "user", "content": [{"type": "input_text", "text": prompt}]}],
                store=False,
                stream=True,
            )
            if effort is not None:
                body["reasoning"] = {"effort": effort}
        else:
            body.update(messages=[{"role": "user", "content": prompt}], stream=False)
    cls = http.client.HTTPSConnection if p.scheme == "https" else http.client.HTTPConnection
    conn = cls(p.hostname, p.port, timeout=75)
    try:
        conn.request(
            "POST",
            p.path.rstrip("/") + route,
            canonical_json(body).encode(),
            headers,
        )
        r = conn.getresponse()
        if r.status != 200:
            raise StoreError(f"模型接口返回 HTTP {r.status}，检查模型权限和接口类型。")
        if "text/event-stream" in r.getheader("Content-Type"):
            text = ""
            consumed = 0
            while line := r.readline(1048576):
                consumed += len(line)
                if consumed > 8_388_608:
                    break
                if not line.startswith(b"data:") or line.strip() == b"data: [DONE]":
                    continue
                event = json.loads(line[5:])
                kind = event.get("type")
                if kind == "response.output_text.delta":
                    text += event["delta"]
                if kind == "response.completed":
                    data = event["response"]
                    if text:
                        return text, usage(data)
                    break
            else:
                raise StoreError("模型流未完成。")
            if consumed > 8_388_608:
                raise StoreError("模型响应过长。")
        else:
            data = json.loads(r.read(2_097_152))
        if provider["wire"] == "anthropic":
            tokens = usage(data)
            tokens["cached"] = (
                data["usage"].get("cache_read_input_tokens") if "usage" in data else None
            )
            return "".join(
                part["text"] for part in data["content"] if part.get("type") == "text"
            ), tokens
        if provider["wire"] == "gemini":
            used = data.get("usageMetadata", {})
            return "".join(
                part.get("text", "")
                for part in data["candidates"][0]["content"]["parts"]
                if not part.get("thought")
            ), {
                "input": used.get("promptTokenCount"),
                "output": used.get("candidatesTokenCount"),
                "cached": used.get("cachedContentTokenCount"),
            }
        if not responses:
            return data["choices"][0]["message"]["content"], usage(data)
        return "".join(
            part["text"]
            for msg in data["output"]
            if msg.get("type") == "message"
            for part in msg["content"]
            if part.get("type") == "output_text"
        ), usage(data)
    finally:
        conn.close()


def request_cli(provider, model, prompt, effort=None):
    if effort is not None and effort not in _model_efforts(provider, model):
        raise StoreError("当前 CLI 模型不支持所选 thinking effort。")
    with tempfile.TemporaryDirectory() as folder:
        args = [
            provider["cli"],
            "exec",
            "--ignore-user-config",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "--json",
            "--model",
            model,
        ]
        if effort is not None:
            args.extend(["-c", f"model_reasoning_effort={effort}"])
        args.append("-")
        result = subprocess.run(
            args,
            input=prompt,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            cwd=folder,
            timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    if result.returncode:
        raise StoreError("Codex CLI 调用失败。请先在终端执行 codex login，检查账号和模型权限。")
    answer = ""
    tokens = usage({})
    for line in result.stdout.splitlines():
        item = json.loads(line)
        if item.get("type") == "turn.completed":
            tokens = usage(item)
        if item.get("type") == "item.completed" and item["item"].get("type") == "agent_message":
            answer = item["item"]["text"]
    return answer, tokens


def cc_config(agent, settings, meta):
    env = settings.get("env") or {}
    options = settings.get("options") or {}
    models = [
        m["model"] for m in (settings.get("modelCatalog") or {}).get("models", []) if m.get("model")
    ]
    catalog = [m for m in (settings.get("modelCatalog") or {}).get("models", []) if m.get("model")]
    bearer = False
    if agent == "codex":
        config = tomllib.loads(settings["config"])
        provider = config["model_providers"][config["model_provider"]]
        base = provider["base_url"]
        key = settings["auth"]["OPENAI_API_KEY"]
        wire = provider.get("wire_api", "responses")
        models.append(config.get("model"))
    elif agent in ("claude", "claude-desktop"):
        base = env.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com"
        key = env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY")
        bearer = bool(env.get("ANTHROPIC_AUTH_TOKEN"))
        wire = meta.get("apiFormat") or "anthropic"
        models.extend(
            v.removesuffix("[1M]").removesuffix("[1m]")
            for k, v in env.items()
            if k.endswith("_MODEL") and isinstance(v, str)
        )
    elif agent in ("gemini", "agy"):
        base = (
            env.get("GOOGLE_GEMINI_BASE_URL")
            or env.get("GEMINI_BASE_URL")
            or "https://generativelanguage.googleapis.com"
        )
        key = env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY")
        wire = meta.get("apiFormat") or "gemini"
        model = (settings.get("config") or {}).get("model")
        models.extend(
            [env.get("GEMINI_MODEL"), model.get("name") if isinstance(model, dict) else model]
        )
    else:
        base = options.get("baseURL") or settings.get("baseUrl") or env.get("OPENAI_BASE_URL")
        key = options.get("apiKey") or settings.get("apiKey") or env.get("OPENAI_API_KEY")
        wire = (
            meta.get("apiFormat")
            or settings.get("api")
            or {
                "@ai-sdk/anthropic": "anthropic",
                "@ai-sdk/google": "gemini",
                "@ai-sdk/openai": "responses",
                "@ai-sdk/openai-compatible": "chat",
            }.get(settings.get("npm"))
        )
        models.extend(m.get("id") if isinstance(m, dict) else m for m in settings.get("models", []))
        models.append(env.get("OPENAI_MODEL"))
    wire = {
        "openai_chat": "chat",
        "openai-completions": "chat",
        "openai_responses": "responses",
        "openai-responses": "responses",
        "anthropic-messages": "anthropic",
        "google-generative-ai": "gemini",
    }.get(wire, wire)
    models = list(dict.fromkeys(m.strip() for m in models if isinstance(m, str) and m.strip()))
    if (
        base
        and isinstance(key, str)
        and key
        and models
        and wire in ("chat", "responses", "anthropic", "gemini")
    ):
        efforts_by_model = {}
        for item in catalog:
            model_name = item.get("model") or item.get("slug") or item.get("id")
            efforts = _declared_efforts(item)
            if isinstance(model_name, str) and efforts:
                efforts_by_model[model_name] = efforts
        configured_effort = config.get("model_reasoning_effort") if agent == "codex" else None
        configured_model = config.get("model") if agent == "codex" else None
        if isinstance(configured_model, str) and isinstance(configured_effort, str):
            efforts_by_model.setdefault(configured_model, []).append(configured_effort)
            efforts_by_model[configured_model] = _normalize_efforts(
                efforts_by_model[configured_model]
            )
        return dict(
            wire=wire,
            key=key,
            base=base,
            models=models,
            bearer=bearer,
            efforts=[],
            effortsByModel=efforts_by_model,
        )


def _model_efforts(source, model):
    by_model = source.get("effortsByModel") or {}
    values = _lookup_efforts(model, by_model)
    return values or _normalize_efforts(source.get("efforts", []))


def _validate_effort(source, model, effort):
    if effort is not None and (
        not isinstance(effort, str) or effort not in _model_efforts(source, model)
    ):
        raise StoreError("所选模型未声明该 thinking effort；请从目录提供的值中选择。")


def _declared_efforts(item):
    for key in ("efforts", "reasoningEfforts", "reasoning_efforts", "supported_reasoning_levels"):
        values = item.get(key)
        normalized = _normalize_efforts(values)
        if normalized:
            return normalized
    default = item.get("default_reasoning_level") or item.get("defaultReasoningLevel")
    if isinstance(default, str) and default.strip():
        return _normalize_efforts([default])
    return []


def _normalize_efforts(values):
    if not isinstance(values, list):
        return []
    result = []
    for value in values:
        if isinstance(value, dict):
            value = value.get("effort") or value.get("level") or value.get("name")
        if isinstance(value, str) and value.strip():
            value = value.strip().lower()
            if value not in result:
                result.append(value)
    return result


def _model_aliases(model):
    if not isinstance(model, str):
        return ()
    value = model.strip().lower().removeprefix("models/")
    if not value:
        return ()
    aliases = [value, re.sub(r"[^a-z0-9]+", "", value)]
    family = re.sub(r"\d+(?:\.\d+)?", "", value)
    if family != value:
        aliases.append(re.sub(r"[^a-z0-9]+", "", family))
    return tuple(dict.fromkeys(aliases))


def _lookup_efforts(model, by_model):
    if not isinstance(by_model, dict):
        return []
    aliases = _model_aliases(model)
    exact = set(aliases[:2])
    family = set(aliases[2:])
    family_matches = []
    for candidate, values in by_model.items():
        candidate_aliases = _model_aliases(candidate)
        if exact.intersection(candidate_aliases):
            normalized = _normalize_efforts(values)
            if normalized:
                return normalized
        if family.intersection(candidate_aliases):
            family_matches.append(values)
    if len(family_matches) == 1:
        return _normalize_efforts(family_matches[0])
    return []


class Providers:
    def __init__(self, home=None):
        self.home = home or Path.home()
        self.manual = {}
        self.login_process = None

    def account(self, launch=False):
        cli = codex_cli()
        if not cli:
            raise StoreError("未安装 Codex CLI。请使用个人 API 或 CC Switch。")
        if self.login_process and self.login_process.poll() is None:
            return {"state": "pending"}
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            result = subprocess.run(
                [cli, "login", "status"], capture_output=True, timeout=12, creationflags=flags
            )
            if result.returncode == 0:
                return {
                    "state": "account"
                    if b"chatgpt" in (result.stdout + result.stderr).lower()
                    else "other"
                }
            if not launch:
                return {"state": "offline"}
            self.login_process = subprocess.Popen(
                [cli, "login"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
            return {"state": "pending"}
        except (OSError, subprocess.SubprocessError) as exc:
            raise StoreError("无法启动 Codex CLI。请在终端检查 codex login status。") from exc

    def close(self):
        if self.login_process and self.login_process.poll() is None:
            self.login_process.terminate()

    def add(self, data):
        if not all(isinstance(data.get(k), str) for k in ("base", "apiKey", "model", "wire")):
            raise StoreError("请填写连接信息。")
        base = data["base"].strip().rstrip("/")
        endpoint(base)
        key = data["apiKey"].strip()
        name = data["model"].strip()
        wire = data["wire"]
        if not key or not name or wire not in ("chat", "responses") or len(name) > 120:
            raise StoreError("请填写模型、API Key 并选择协议。")
        ref = "api:" + digest_json([base, name, wire])[:16]
        self.manual[ref] = {
            "label": "个人 API · " + urlsplit(base).hostname,
            "base": base,
            "key": key,
            "models": [name],
            "wire": wire,
            "efforts": list(data.get("efforts", []))
            if isinstance(data.get("efforts", []), list)
            else [],
        }
        return ref

    def sources(self):
        sources = dict(self.manual)
        if os.getenv("FOW_API_KEY") and os.getenv("FOW_MODEL"):
            sources["env"] = {
                "label": "个人 API · 环境变量",
                "base": os.getenv("FOW_API_BASE", "https://api.openai.com/v1"),
                "key": os.environ["FOW_API_KEY"],
                "models": [os.environ["FOW_MODEL"]],
                "wire": os.getenv("FOW_API_WIRE", "responses"),
                "efforts": [],
            }
        path = self.home / ".cc-switch/cc-switch.db"
        if path.is_file():
            try:
                db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
                try:
                    columns = {row[1] for row in db.execute("PRAGMA table_info(providers)")}
                    meta = "meta" if "meta" in columns else "NULL"
                    rows = db.execute(
                        f"SELECT id,name,app_type,settings_config,{meta} FROM providers ORDER BY is_current DESC,app_type,name"
                    ).fetchall()
                finally:
                    db.close()
            except sqlite3.Error:
                rows = []
            for ref, name, agent, raw, meta in rows:
                source = {
                    "label": f"{agent} · {name}",
                    "agent": agent,
                    "wire": "unavailable",
                    "models": [],
                    "efforts": [],
                    "reason": "预设未提供可调用的模型、协议或凭据",
                }
                try:
                    details = cc_config(agent, json.loads(raw), json.loads(meta or "{}"))
                    if details:
                        endpoint(details["base"])
                        source.pop("reason")
                        source.update(details)
                except (TypeError, AttributeError, KeyError, ValueError, StoreError):
                    source["reason"] = "配置不完整或接口地址无效"
                ident = str(ref) if agent == "codex" else agent + ":" + str(ref)
                sources["cc:" + ident] = source
        cli = codex_cli()
        cache = self.home / ".codex/models_cache.json"
        efforts_by_model = {}
        if cache.is_file():
            try:
                cached_payload = json.loads(cache.read_text("utf8"))
                cached = cached_payload.get("models", []) if isinstance(cached_payload, dict) else []
                cached = cached if isinstance(cached, list) else []
                cache_models = [
                    m
                    for m in cached
                    if isinstance(m, dict)
                    and isinstance(m.get("slug") or m.get("id") or m.get("model"), str)
                ]
                models = [
                    m.get("slug") or m.get("id") or m.get("model")
                    for m in cache_models
                    if m.get("visibility", "list") == "list"
                ]
                efforts_by_model = {
                    (m.get("slug") or m.get("id") or m.get("model")): _declared_efforts(m)
                    for m in cache_models
                    if _declared_efforts(m)
                }
            except (OSError, ValueError, KeyError, TypeError):
                models = []
        else:
            models = []
        if cli:
            sources["cli"] = {
                "label": "Codex CLI · 本机登录",
                "cli": cli,
                "wire": "cli",
                "models": models,
                "efforts": [],
                "effortsByModel": efforts_by_model,
            }
        for p in sources.values():
            p.setdefault("efforts", [])
            p.setdefault("effortsByModel", {})
            if p["wire"] in ("cli", "responses"):
                for model in p["models"]:
                    efforts = _lookup_efforts(model, efforts_by_model)
                    if efforts:
                        p["effortsByModel"][model] = efforts
            if p["wire"] not in ("cli", "responses"):
                p.update(efforts=[], effortsByModel={})
            p["efforts"] = _normalize_efforts(p["efforts"])
            p["binding"] = digest_json([p["wire"], p.get("base"), p.get("cli")])
        return sources

    def catalog(self):
        return [
            {
                "id": k,
                **{
                    n: v[n]
                    for n in (
                        "label",
                        "wire",
                        "models",
                        "efforts",
                        "effortsByModel",
                        "agent",
                        "reason",
                    )
                    if n in v
                },
            }
            for k, v in self.sources().items()
        ]

    def routes(self, selected):
        if selected is None:
            return {}
        if not isinstance(selected, dict) or set(selected) - set(STAGES):
            raise StoreError("未知模型阶段。")
        routes = {}
        sources = self.sources()
        for stage, r in selected.items():
            if not isinstance(r, dict) or set(r) - {"id", "model", "effort"}:
                raise StoreError("请选择模型。")
            if set(r) not in ({"id", "model"}, {"id", "model", "effort"}) or not all(
                isinstance(v, str) for v in r.values()
            ):
                raise StoreError("请选择模型。")
            p = sources.get(r["id"])
            if not p or r["model"] not in p["models"]:
                raise StoreError("模型不在当前目录，请重新选择。")
            _validate_effort(p, r["model"], r.get("effort"))
            routes[stage] = {**r, "label": p["label"], "binding": p["binding"]}
        return routes

    def invoke(self, route, prompt):
        p = self.sources().get(route["id"])
        if not p or p["binding"] != route["binding"] or route["model"] not in p["models"]:
            raise StoreError("模型来源失效或地址已改变，请恢复原配置。")
        effort = route.get("effort")
        _validate_effort(p, route["model"], effort)
        try:
            request = request_cli if p["wire"] == "cli" else request_api
            if effort is None:
                return request(p, route["model"], prompt)
            return request(p, route["model"], prompt, effort)
        except (
            OSError,
            subprocess.SubprocessError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
            http.client.HTTPException,
        ) as exc:
            raise StoreError("模型连接或响应格式异常，请检查网络、协议和账号。") from exc

    def propose(self, store, w):
        stage = "feedback" if w["search_generation"] else "initial"
        route = w["contract"]["budget"].get("models", {}).get(stage)
        if not route:
            return None
        record = {
            "stage": stage,
            "round": w["search_generation"] + 1,
            "provider": route["label"],
            "model": route["model"],
            "effort": route.get("effort"),
            "status": "failed",
            "usage": usage({}),
        }
        start = time.monotonic()
        try:
            record["input"] = search.brief(w, automatic=True)
            text, record["usage"] = self.invoke(route, record["input"])
            data = json.loads(text)
            if isinstance(data, dict) and set(data) == {"candidates"}:
                data["contractDigest"] = w["contract_digest"]
            search.validate_proposal(
                data, w["contract_digest"], w["contract"]["workload"].get("knobs", search.KNOBS)
            )
            record["proposed"] = data["candidates"]
            record["status"] = "ok"
            return data
        except (ValueError, TypeError) as exc:
            raise StoreError("模型未返回合同规定的 JSON。") from exc
        finally:
            record["elapsedMs"] = round(1000 * (time.monotonic() - start), 2)
            with store.write():
                store.add_evidence(w["work_id"], "model_call", record, trusted=False)
