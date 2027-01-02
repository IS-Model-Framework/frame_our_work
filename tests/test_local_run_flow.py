"""End-to-end API and Playwright UI tests for the local New Run -> Result flow."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import subprocess
import threading
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from fow import FowStore, providers
from fow.api.http import FowApi, serve
from fow.local_run import PROFILE as LOCAL_RUN_PROFILE

STATIC_ROOT = Path(__file__).parents[1] / "fow" / "web"


def _git(root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout.strip()


def _make_git_repo(tmp_path: Path, name: str = "sample-repo") -> tuple[Path, dict[str, str]]:
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    (repo / "README.md").write_text("# Sample Repo\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(
        repo,
        "-c",
        "user.name=fow-test",
        "-c",
        "user.email=test@example.org",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "initial commit",
    )
    main_sha = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "-b", "feat/reference")
    (repo / "module.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(
        repo,
        "-c",
        "user.name=fow-test",
        "-c",
        "user.email=test@example.org",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "add reference module",
    )
    feat_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "main")
    return repo.resolve(), {"main": main_sha, "feat/reference": feat_sha}


class _LocalModelStub:
    """Real loopback OpenAI-compatible HTTP server for deterministic agent invocation."""

    def __init__(self) -> None:
        self.status_code = 200
        self.reply_text = (
            "## 执行分析\n"
            "- 已核对冻结分支提交与目标验收标准。\n"
            "- 建议逐项确认日志、合同摘要与产物后完成人工归档。\n"
        )
        self.requests: list[dict] = []
        self.block_requests = False
        self.request_entered = threading.Event()
        self.release_request = threading.Event()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                stub.requests.append({"path": self.path, "body": body})
                if stub.block_requests:
                    stub.request_entered.set()
                    stub.release_request.wait(10)
                if stub.status_code != 200:
                    payload = json.dumps({"error": {"message": "unauthorized api key"}}).encode()
                    self.send_response(stub.status_code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                resp = {
                    "id": "chatcmpl-local-ref",
                    "choices": [{"message": {"role": "assistant", "content": stub.reply_text}}],
                    "usage": {"prompt_tokens": 112, "completion_tokens": 48},
                }
                raw = json.dumps(resp, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/v1"

    def close(self) -> None:
        self.server.shutdown()
        self.thread.join(2)
        self.server.server_close()


def _launch_browser(playwright):
    channel = os.getenv("FOW_BROWSER_CHANNEL")
    if not channel and not Path(playwright.chromium.executable_path).exists():
        if not Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe").exists():
            pytest.skip("Install Playwright Chromium or set FOW_BROWSER_CHANNEL")
        channel = "msedge"
    return playwright.chromium.launch(channel=channel, headless=True)


def test_local_repo_discovery_and_contract_validation(tmp_path):
    repo, branches = _make_git_repo(tmp_path)
    not_git = tmp_path / "plain-dir"
    not_git.mkdir()

    store = FowStore(tmp_path / "local_run.db")
    api = FowApi(store)
    api.executor.providers = providers.Providers(tmp_path)
    try:
        # Valid repo inspection discovers real branches
        st, data = api.dispatch("GET", f"/api/v2/local/repositories?path={repo}", None)
        assert st == 200
        assert data["inspected"]["valid"] is True
        assert data["inspected"]["branches"] == branches
        assert any(wf["id"] == "local-agent-verify" for wf in data["workflows"])

        # Non-git directory reports concrete error
        st, bad = api.dispatch("GET", f"/api/v2/local/repositories?path={not_git}", None)
        assert st == 200
        assert bad["inspected"]["valid"] is False
        assert "Git" in bad["inspected"]["error"]

        # Nonexistent branch rejected in preview
        st, err = api.dispatch(
            "POST",
            "/api/v2/preview",
            {
                "profile": LOCAL_RUN_PROFILE,
                "title": "Bad Branch",
                "objective": "Check validation",
                "repo": str(repo),
                "branch": "does-not-exist",
                "workflow": "local-agent-verify",
                "acceptanceCriteria": "Must pass checks",
                "agent": {"id": "unconfigured-agent"},
            },
        )
        assert st == 409
        assert "分支" in err["error"]

        # Missing acceptance criteria rejected
        st, err = api.dispatch(
            "POST",
            "/api/v2/preview",
            {
                "profile": LOCAL_RUN_PROFILE,
                "title": "Missing Criteria",
                "objective": "Check validation",
                "repo": str(repo),
                "branch": "main",
                "workflow": "local-agent-verify",
                "acceptanceCriteria": "   ",
                "agent": {"id": "unconfigured-agent"},
            },
        )
        assert st == 409
        assert "验收标准" in err["error"]
    finally:
        api.executor.close()
        store.close()


def test_local_run_lifecycle_pause_resume_result_and_artifacts(tmp_path):
    repo, branches = _make_git_repo(tmp_path)
    stub = _LocalModelStub()
    store = FowStore(tmp_path / "lifecycle.db")
    api = FowApi(store, actor="qihang")
    api.executor.providers = providers.Providers(tmp_path)
    api.executor.interval = 60
    provider_id = api.executor.providers.add(
        {
            "base": stub.base_url,
            "model": "local-ref-agent",
            "wire": "chat",
            "apiKey": "test-local-key",
        }
    )
    try:
        # 1. Create Draft
        st, draft = api.dispatch(
            "POST",
            "/api/v2/works",
            {
                "profile": LOCAL_RUN_PROFILE,
                "title": "Reference Local Run",
                "objective": "Verify local New Run -> Result contract",
                "repo": str(repo),
                "branch": "feat/reference",
                "workflow": "local-agent-verify",
                "acceptanceCriteria": "1. Repo & branch verified\n2. Real agent output recorded",
                "agent": {"id": provider_id, "model": "local-ref-agent"},
            },
        )
        assert st == 201, draft
        wid = draft["work_id"]
        assert draft["status"] == "draft"
        assert draft["created_by"] == "qihang"
        assert draft["draft"]["preview"]["base_revision"] == branches["feat/reference"]

        # 2. Confirm & Freeze
        st, frozen = api.dispatch(
            "POST",
            f"/api/v2/works/{wid}/contract/freeze",
            {"confirmed": True, "digest": draft["draft"]["digest"], "version": draft["version"]},
        )
        assert st == 200, frozen
        assert frozen["status"] == "contract_frozen"

        # Results are unavailable until execution reaches human acceptance.
        st, err = api.dispatch("GET", f"/api/v2/works/{wid}/result", None)
        assert st == 409
        assert "人工验收" in err["error"]

        # 3. Start -> preflight succeeds synchronously, background waits on interval
        st, started = api.dispatch(
            "POST", f"/api/v2/works/{wid}/start", {"version": frozen["version"]}
        )
        assert st == 202, started
        assert started["status"] == "baseline_ready"

        # 4. Pause while worker is waiting
        st, paused = api.dispatch(
            "POST", f"/api/v2/works/{wid}/pause", {"reason": "检查预检日志"}
        )
        assert st == 200, paused
        assert paused["status"] == "paused"
        assert api.executor.active is None

        # 5. Resume -> executes real HTTP agent + verify -> waiting_approval
        api.executor.interval = 0
        st, resumed = api.dispatch(
            "POST", f"/api/v2/works/{wid}/resume", {"version": paused["version"]}
        )
        assert st == 202, resumed
        if api.executor.worker:
            api.executor.worker.join(5)
        waiting = store.get_work(wid)
        assert waiting["status"] == "waiting_approval"
        assert len(stub.requests) == 1
        assert "feat/reference" in stub.requests[0]["body"]["messages"][0]["content"]

        # 6. Logs, Events, Result & Artifacts
        st, result = api.dispatch("GET", f"/api/v2/works/{wid}/result", None)
        assert st == 200
        assert result["runId"] == wid
        assert result["owner"] == "qihang"
        assert result["branch"] == "feat/reference"
        assert result["blocked"] is None

        st, arts = api.dispatch("GET", f"/api/v2/runs/{wid}/artifacts", None)
        assert st == 200
        art_ids = {a["artifact_id"] for a in arts["artifacts"]}
        assert {"summary-json", "contract-json", "run-log", "agent-output-md"}.issubset(art_ids)

        st, log_art = api.dispatch("GET", f"/api/v2/runs/{wid}/artifacts/run-log", None)
        assert st == 200
        assert wid in log_art["content"]
        assert "Owner: qihang" in log_art["content"]
        assert "PAUSED" in log_art["content"]
        assert "RESUMED" in log_art["content"]

        st, out_art = api.dispatch("GET", f"/api/v2/runs/{wid}/artifacts/agent-output-md", None)
        assert st == 200
        assert "已核对冻结分支提交" in out_art["content"]

        # Explicit confirmation is required and rejected requests leave the run waiting.
        for action, payload in (("approve", {}), ("archive", {"confirmed": False})):
            st, rejected = api.dispatch("POST", f"/api/v2/works/{wid}/{action}", payload)
            assert st == 409
            assert "true" in rejected["error"]
            assert store.get_work(wid)["status"] == "waiting_approval"

        # 7. Human Confirmation -> Archived
        st, archived = api.dispatch(
            "POST", f"/api/v2/works/{wid}/archive", {"confirmed": True, "comment": "人工验收通过"}
        )
        assert st == 200
        assert archived["status"] == "archived"
    finally:
        api.executor.close()
        store.close()
        stub.close()


def test_local_run_cc_switch_live_smoke(tmp_path):
    """Run the opt-in smoke against the configured CC Switch source, never a stub."""
    if os.getenv("FOW_LIVE_CC_SWITCH") != "1":
        pytest.skip("Set FOW_LIVE_CC_SWITCH=1 to enable the real CC Switch smoke test")

    repo, _ = _make_git_repo(tmp_path, "cc-switch-live-repo")
    registry = providers.Providers()
    sources = registry.sources()
    configured = next(
        (
            (source_id, source)
            for source_id, source in sources.items()
            if source.get("agent") == "codex"
            and source.get("key")
            and source.get("models")
            and source.get("wire") in ("chat", "responses")
        ),
        None,
    )
    if configured is None:
        registry.close()
        pytest.fail("No usable CC Switch Codex source with configured credentials was found")

    source_id, source = configured
    db_path = registry.home / ".cc-switch" / "cc-switch.db"
    db = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    try:
        row = db.execute(
            "SELECT settings_config FROM providers WHERE id = ?",
            (source_id.removeprefix("cc:"),),
        ).fetchone()
    finally:
        db.close()
    if row is None:
        registry.close()
        pytest.fail("CC Switch source disappeared before reading its configured model")
    try:
        settings = json.loads(row[0])
        configured_model = tomllib.loads(settings["config"]).get("model")
    except (KeyError, TypeError, ValueError, tomllib.TOMLDecodeError):
        registry.close()
        pytest.fail("CC Switch source has no readable configured model")
    model = next((candidate for candidate in source["models"] if candidate == configured_model), None)
    if model is None:
        registry.close()
        pytest.fail("Configured CC Switch model is missing from the provider catalog")
    nonce = "F25_LIVE_" + secrets.token_hex(10).upper()
    invalid_key = "F25_INVALID_CREDENTIAL_" + secrets.token_hex(10).upper()
    store = FowStore(tmp_path / "cc-switch-live.db")
    api = FowApi(store, actor="f25-live-smoke")
    api.executor.providers = registry
    api.executor.interval = 0

    def assert_not_leaked(payload, secret):
        blob = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        leaked = isinstance(secret, str) and bool(secret) and secret in blob
        if leaked:
            pytest.fail("credential leaked", pytrace=False)

    def start_run(agent, objective, criteria):
        st, draft = api.dispatch(
            "POST",
            "/api/v2/works",
            {
                "profile": LOCAL_RUN_PROFILE,
                "title": "F25 CC Switch live smoke",
                "objective": objective,
                "repo": str(repo),
                "branch": "main",
                "workflow": "local-agent-verify",
                "acceptanceCriteria": criteria,
                "agent": agent,
            },
        )
        assert st == 201, draft
        wid = draft["work_id"]
        st, frozen = api.dispatch(
            "POST",
            f"/api/v2/works/{wid}/contract/freeze",
            {"confirmed": True, "digest": draft["draft"]["digest"], "version": draft["version"]},
        )
        assert st == 200, frozen
        st, started = api.dispatch(
            "POST", f"/api/v2/works/{wid}/start", {"version": frozen["version"]}
        )
        assert st == 202, started
        if api.executor.worker:
            api.executor.worker.join(120)
        return wid, store.get_work(wid)

    try:
        wid, work = start_run(
            {"id": source_id, "model": model, "label": source["label"]},
            f"Output exactly this nonce and nothing else: {nonce}",
            f"The Result response must equal exactly {nonce}; do not add punctuation or explanation.",
        )
        assert work["status"] == "waiting_approval"
        calls = [event["payload"] for event in work["evidence"] if event["kind"] == "model_call"]
        outputs = [event["payload"] for event in work["evidence"] if event["kind"] == "agent_output"]
        assert len(calls) == 1
        assert len(outputs) == 1
        assert calls[0]["status"] == "ok"
        assert outputs[0]["output"].strip() == nonce
        call_execution_id = calls[0].get("executionId")
        output_execution_id = outputs[0].get("executionId")
        assert isinstance(call_execution_id, str) and call_execution_id
        assert isinstance(output_execution_id, str) and output_execution_id
        assert call_execution_id == output_execution_id

        st, result = api.dispatch("GET", f"/api/v2/works/{wid}/result", None)
        assert st == 200
        assert result["runId"] == wid
        assert result["agentOutputSummary"] == nonce
        st, page = api.dispatch(
            "GET", f"/api/v2/runs/{wid}/events?afterSeq=0&limit=100", None
        )
        assert st == 200
        call_event = next(event for event in page["events"] if event["type"] == "agent_progress")
        output_event = next(event for event in page["events"] if event["type"] == "agent_output")
        assert call_event["payload"]["executionId"] == output_execution_id
        assert output_event["payload"]["executionId"] == output_execution_id
        st, artifact = api.dispatch(
            "GET", f"/api/v2/runs/{wid}/artifacts/agent-output-md", None
        )
        assert st == 200
        assert nonce in artifact["content"]
        print(f"F25_CC_SWITCH_LIVE run_id={wid[:8]}...{wid[-8:]} output_exact=True events_linked=True")

        invalid_source_id = registry.add(
            {
                "base": source["base"],
                "model": model,
                "wire": source["wire"],
                "apiKey": invalid_key,
            }
        )
        invalid_wid, invalid_work = start_run(
            {"id": invalid_source_id, "model": model},
            "Output exactly INVALID",
            "This run must expose the upstream authentication failure and must not fall back.",
        )
        assert invalid_work["status"] == "blocked"
        invalid_block = next(
            event["payload"]
            for event in reversed(invalid_work["evidence"])
            if event["kind"] == "blocked"
        )
        assert invalid_block["code"] == "agent_invocation_failed"
        assert "HTTP 401" in invalid_block["reason"]
        assert not any(event["kind"] == "agent_output" for event in invalid_work["evidence"])
        assert_not_leaked(json.dumps(invalid_work, ensure_ascii=False), invalid_key)
        assert invalid_wid != wid

        missing_wid, missing_work = start_run(
            {"id": "missing-cc-switch-source", "model": model},
            "This run must stop before invocation",
            "Missing authorization must be reported without a fallback provider.",
        )
        assert missing_work["status"] == "blocked"
        missing_block = next(
            event["payload"]
            for event in reversed(missing_work["evidence"])
            if event["kind"] == "blocked"
        )
        assert missing_block["code"] == "agent_unavailable"
        assert not any(
            event["kind"] in ("model_call", "agent_output") for event in missing_work["evidence"]
        )
        assert missing_wid not in {wid, invalid_wid}
        print(
            f"F25_CC_SWITCH_AUTH invalid_run={invalid_wid[:8]}...{invalid_wid[-8:]} "
            f"blocked=agent_invocation_failed missing_run={missing_wid[:8]}...{missing_wid[-8:]} "
            "blocked=agent_unavailable"
        )

        recorded = json.dumps(
            {"work": work, "result": result, "events": page, "artifact": artifact},
            ensure_ascii=False,
        )
        assert_not_leaked(recorded, source["key"])
        assert "apiKey" not in recorded
    finally:
        api.executor.close()
        store.close()


def test_local_run_agent_call_does_not_hold_store_lock_or_commit_late_result(tmp_path):
    repo, _ = _make_git_repo(tmp_path)
    stub = _LocalModelStub()
    stub.block_requests = True
    store = FowStore(tmp_path / "agent-lock.db")
    api = FowApi(store, actor="lock-check")
    api.executor.providers = providers.Providers(tmp_path)
    api.executor.interval = 0
    provider_id = api.executor.providers.add(
        {
            "base": stub.base_url,
            "model": "local-lock-agent",
            "wire": "chat",
            "apiKey": "test-local-key",
        }
    )
    cancel_result = {}
    cancel_done = threading.Event()
    progress_result = {}
    progress_done = threading.Event()

    try:
        st, draft = api.dispatch(
            "POST",
            "/api/v2/works",
            {
                "profile": LOCAL_RUN_PROFILE,
                "title": "Agent lock boundary",
                "objective": "Keep store responsive while Agent waits",
                "repo": str(repo),
                "branch": "feat/reference",
                "workflow": "local-agent-verify",
                "acceptanceCriteria": "Agent output must be recorded",
                "agent": {"id": provider_id, "model": "local-lock-agent"},
            },
        )
        assert st == 201, draft
        wid = draft["work_id"]
        st, frozen = api.dispatch(
            "POST",
            f"/api/v2/works/{wid}/contract/freeze",
            {"confirmed": True, "digest": draft["draft"]["digest"], "version": draft["version"]},
        )
        assert st == 200, frozen

        st, started = api.dispatch(
            "POST", f"/api/v2/works/{wid}/start", {"version": frozen["version"]}
        )
        assert st == 202, started
        assert stub.request_entered.wait(5)

        def read_progress():
            progress_result["value"] = api.dispatch("GET", f"/api/v2/works/{wid}/progress", None)
            progress_done.set()

        threading.Thread(target=read_progress, daemon=True).start()
        assert progress_done.wait(1), "progress read blocked while Agent call was waiting"
        assert progress_result["value"][0] == 200
        assert progress_result["value"][1]["work"]["status"] == "baseline_ready"

        def cancel_run():
            cancel_result["value"] = api.dispatch(
                "POST", f"/api/v2/works/{wid}/cancel", {"reason": "cancel while Agent waits"}
            )
            cancel_done.set()

        cancel_thread = threading.Thread(target=cancel_run, daemon=True)
        cancel_thread.start()
        try:
            assert cancel_done.wait(3), "cancel write blocked while Agent call was waiting"
        finally:
            stub.release_request.set()
            cancel_thread.join(5)

        assert cancel_result["value"][0] == 200
        assert cancel_result["value"][1]["status"] == "cancelled"
        if api.executor.worker:
            api.executor.worker.join(5)
        cancelled = store.get_work(wid)
        assert cancelled["status"] == "cancelled"
        assert not any(e["kind"] in {"model_call", "agent_output"} for e in cancelled["evidence"])
    finally:
        stub.release_request.set()
        api.executor.close()
        store.close()
        stub.close()


def test_local_run_blocked_reason_recovery_and_cancel(tmp_path):
    repo, _ = _make_git_repo(tmp_path)
    stub = _LocalModelStub()
    stub.status_code = 401
    store = FowStore(tmp_path / "blocked.db")
    api = FowApi(store, actor="local-operator")
    api.executor.providers = providers.Providers(tmp_path)
    api.executor.interval = 0
    provider_id = api.executor.providers.add(
        {
            "base": stub.base_url,
            "model": "auth-check-model",
            "wire": "chat",
            "apiKey": "bad-key",
        }
    )
    try:
        # Case A: Unconfigured real agent blocks at preflight
        st, draft_a = api.dispatch(
            "POST",
            "/api/v2/works",
            {
                "profile": LOCAL_RUN_PROFILE,
                "title": "Blocked Preflight Run",
                "objective": "Verify concrete preflight blocker",
                "repo": str(repo),
                "branch": "main",
                "workflow": "local-agent-verify",
                "acceptanceCriteria": "Require valid real agent",
                "agent": {"id": "missing-agent", "label": "缺失的 Agent"},
            },
        )
        assert st == 201
        wid_a = draft_a["work_id"]
        st, frozen_a = api.dispatch(
            "POST",
            f"/api/v2/works/{wid_a}/contract/freeze",
            {"confirmed": True, "digest": draft_a["draft"]["digest"], "version": draft_a["version"]},
        )
        assert st == 200
        st, started_a = api.dispatch(
            "POST", f"/api/v2/works/{wid_a}/start", {"version": frozen_a["version"]}
        )
        assert st == 202
        assert started_a["status"] == "blocked"
        blk_a = next(e["payload"] for e in reversed(started_a["evidence"]) if e["kind"] == "blocked")
        assert blk_a["code"] == "agent_unavailable"
        assert blk_a["phase"] == "preflight"
        assert "不可用" in blk_a["reason"]

        # Cancel blocked run -> cannot resume afterward
        st, cancelled_a = api.dispatch(
            "POST",
            f"/api/v2/works/{wid_a}/cancel",
            {"version": started_a["version"], "reason": "切换到有效 Agent"},
        )
        assert st == 200
        assert cancelled_a["status"] == "cancelled"
        st, err = api.dispatch(
            "POST", f"/api/v2/works/{wid_a}/resume", {"version": cancelled_a["version"]}
        )
        assert st == 409
        assert "已取消" in err["error"]

        # Case B: HTTP 401 during agent_exec -> blocked with concrete HTTP 401 reason -> recovers on resume
        st, draft_b = api.dispatch(
            "POST",
            "/api/v2/works",
            {
                "profile": LOCAL_RUN_PROFILE,
                "title": "Blocked Agent Exec Run",
                "objective": "Verify agent_exec failure surfaces concrete blocked reason",
                "repo": str(repo),
                "branch": "main",
                "workflow": "local-repo-audit",
                "acceptanceCriteria": "Agent returns valid analysis",
                "agent": {"id": provider_id, "model": "auth-check-model"},
            },
        )
        assert st == 201
        wid_b = draft_b["work_id"]
        st, frozen_b = api.dispatch(
            "POST",
            f"/api/v2/works/{wid_b}/contract/freeze",
            {"confirmed": True, "digest": draft_b["draft"]["digest"], "version": draft_b["version"]},
        )
        assert st == 200
        st, _ = api.dispatch("POST", f"/api/v2/works/{wid_b}/start", {"version": frozen_b["version"]})
        assert st == 202
        if api.executor.worker:
            api.executor.worker.join(5)
        blocked_b = store.get_work(wid_b)
        assert blocked_b["status"] == "blocked"
        blk_b = next(e["payload"] for e in reversed(blocked_b["evidence"]) if e["kind"] == "blocked")
        assert blk_b["code"] == "agent_invocation_failed"
        assert blk_b["phase"] == "agent_exec"
        assert "HTTP 401" in blk_b["reason"]

        # Operations surface reports critical blocker
        st, ov = api.dispatch("GET", "/api/v2/overview", None)
        assert st == 200
        op = next(o for o in ov["operations"] if o["workId"] == wid_b)
        assert op["severity"] == "critical"
        assert "HTTP 401" in op["reason"]

        # Fix upstream key (200) -> resume completes cleanly
        stub.status_code = 200
        st, _ = api.dispatch(
            "POST", f"/api/v2/works/{wid_b}/resume", {"version": blocked_b["version"]}
        )
        assert st == 202
        if api.executor.worker:
            api.executor.worker.join(5)
        recovered = store.get_work(wid_b)
        assert recovered["status"] == "waiting_approval"
    finally:
        api.executor.close()
        store.close()
        stub.close()


def test_local_run_preflight_rejects_dirty_tree_and_revision_drift(tmp_path):
    repo, branches = _make_git_repo(tmp_path)
    store = FowStore(tmp_path / "preflight-boundaries.db")
    api = FowApi(store, actor="boundary-check")
    api.executor.providers = providers.Providers(tmp_path)

    def freeze(title: str):
        st, draft = api.dispatch(
            "POST",
            "/api/v2/works",
            {
                "profile": LOCAL_RUN_PROFILE,
                "title": title,
                "objective": "Check local preflight boundary",
                "repo": str(repo),
                "branch": "main",
                "workflow": "local-agent-verify",
                "acceptanceCriteria": "Repository must remain clean and unchanged",
                "agent": {"id": "unconfigured-agent"},
            },
        )
        assert st == 201, draft
        wid = draft["work_id"]
        st, frozen = api.dispatch(
            "POST",
            f"/api/v2/works/{wid}/contract/freeze",
            {"confirmed": True, "digest": draft["draft"]["digest"], "version": draft["version"]},
        )
        assert st == 200, frozen
        return wid, frozen

    try:
        dirty_wid, dirty_frozen = freeze("Dirty tree is rejected")
        (repo / "README.md").write_text("# Changed after freeze\n", encoding="utf-8")
        st, blocked = api.dispatch(
            "POST", f"/api/v2/works/{dirty_wid}/start", {"version": dirty_frozen["version"]}
        )
        assert st == 202
        dirty_info = next(e["payload"] for e in reversed(blocked["evidence"]) if e["kind"] == "blocked")
        assert blocked["status"] == "blocked"
        assert dirty_info["code"] == "repo_dirty"
        assert "uncommitted" in dirty_info["reason"]
        assert "changedFiles=1" in dirty_info["detail"]

        _git(repo, "restore", "README.md")
        drift_wid, drift_frozen = freeze("Revision drift is rejected")
        (repo / "README.md").write_text("# New committed revision\n", encoding="utf-8")
        _git(repo, "add", "README.md")
        _git(
            repo,
            "-c",
            "user.name=fow-test",
            "-c",
            "user.email=test@example.org",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            "revision drift",
        )
        st, blocked = api.dispatch(
            "POST", f"/api/v2/works/{drift_wid}/start", {"version": drift_frozen["version"]}
        )
        assert st == 202
        drift_info = next(e["payload"] for e in reversed(blocked["evidence"]) if e["kind"] == "blocked")
        assert blocked["status"] == "blocked"
        assert drift_info["code"] == "revision_changed"
        assert "revision changed" in drift_info["reason"]
        assert branches["main"] in drift_info["detail"]
        assert "current=" in drift_info["detail"]
    finally:
        api.executor.close()
        store.close()


def test_local_run_ui_end_to_end_walkthrough_and_blocked_cancel(tmp_path, monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    repo, _ = _make_git_repo(tmp_path, "local-demo-repo")
    stub = _LocalModelStub()

    for key in ("FOW_PALLAS_REPO", "FOW_LLOSCOPE_REPO", "FOW_FLEX_DOCS", "FOW_RUN_ROOT"):
        monkeypatch.setenv(key, str(tmp_path / key))
    monkeypatch.setenv("FOW_LOCAL_REPO", str(repo))

    store = FowStore(tmp_path / "ui_walkthrough.db")
    server = serve(store, port=0, static_root=STATIC_ROOT)
    server.api.executor.providers = providers.Providers(tmp_path)
    server.api.local_run.providers = server.api.executor.providers
    server.api.executor.interval = 60
    provider_id = server.api.executor.providers.add(
        {
            "base": stub.base_url,
            "model": "local-ref-agent",
            "wire": "chat",
            "apiKey": "walkthrough-key",
        }
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    shot_dir_env = os.getenv("FOW_LOCAL_RUN_SHOT_DIR", "").strip()
    shot_dir = Path(shot_dir_env) if shot_dir_env else None

    def capture(page, name: str):
        if shot_dir:
            shot_dir.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(shot_dir / f"{name}.png"), full_page=False)

    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with pw.sync_playwright() as playwright:
            browser = _launch_browser(playwright)
            try:
                page = browser.new_page(viewport={"width": 1380, "height": 900})
                page.set_default_timeout(12000)
                page_errors: list[str] = []
                console_errors: list[str] = []
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
                )

                # --- Flow 1: New Run -> Confirm -> Start -> Pause -> Resume -> Result ---
                page.goto(base + "/")
                page.locator('.sidebar [data-action="new"]').click()
                page.locator("#create").wait_for()

                # Local run profile is selected by default when Flex repo is not present
                assert page.locator('#create input[name="profile"][value="local-agent-run-v1"]').is_checked()

                page.locator('#create input[name="title"]').fill("本地仓库参考运行 E2E")
                page.locator('#create input[name="repo"]').fill(str(repo))
                page.locator('#create [data-action="inspect-local-repo"]').click()
                page.locator('#local-repo-status.is-ok').wait_for()

                page.locator('#create select[name="branch"]').select_option("feat/reference")
                page.locator('#create select[name="workflow"]').select_option("local-agent-verify")
                page.locator('#create select[name="agentProvider"]').select_option(provider_id)
                page.locator('#create select[name="agentModel"]').select_option("local-ref-agent")
                page.locator('#create textarea[name="acceptanceCriteria"]').fill(
                    "1. 确认 feat/reference 提交摘要\n2. 记录真实 Agent 分析输出与日志\n3. 人工确认结果归档"
                )

                page.locator('#create button[type="submit"]:enabled').wait_for()
                page.wait_for_function(
                    "() => document.querySelector('#preview')?.textContent.includes('feat/reference')"
                )
                assert "feat/reference" in page.locator("#preview").inner_text()
                capture(page, "01_new_run_form")

                # Create draft & verify Confirm view
                page.locator('#create button[type="submit"]').click()
                page.locator('[data-run-meta="true"]').wait_for()
                run_id = page.locator("[data-run-id]").inner_text().strip()
                assert run_id.startswith("work_")
                assert "待审合同" in page.locator("[data-run-phase]").inner_text()
                assert page.locator("[data-run-owner]").inner_text().strip() != ""
                assert "feat/reference" in page.locator('[data-run-meta="true"]').inner_text()
                assert "确认 feat/reference 提交摘要" in page.locator("[data-acceptance-criteria]").inner_text()
                capture(page, "02_draft_confirm")

                # Confirm & Freeze contract
                page.locator('[data-action="freeze"]').first.click()
                page.locator('[data-local-run-detail="true"]').wait_for()
                assert "待启动" in page.locator("[data-run-phase]").inner_text()

                # Start -> preflight completes -> Pause while running
                page.locator('[data-action="start"]').click()
                page.locator('[data-action="pause"]').wait_for()
                page.locator('[data-action="pause"]').click()
                page.locator('[data-run-phase="paused"]').wait_for()
                assert "已暂停" in page.locator("[data-run-phase]").inner_text()
                assert page.locator('[data-action="resume"]').is_visible()
                assert page.locator('[data-action="cancel-run"]').is_visible()
                capture(page, "03_paused_state")

                # Resume -> completes real agent + verify -> Result waiting approval
                server.api.executor.interval = 0
                page.locator('[data-action="resume"]').click()
                page.locator('[data-run-phase="waiting_approval"]').wait_for(timeout=15000)
                page.locator('[data-agent-result="true"]').wait_for()
                assert "已核对冻结分支提交" in page.locator('[data-agent-result="true"]').inner_text()
                assert run_id in page.locator('[data-run-logs="true"]').inner_text()
                page.locator('#artifacts-browser [data-artifact-pick="agent-output-md"]').wait_for()
                page.locator('#artifacts-browser [data-artifact-pick="agent-output-md"]').click()
                page.wait_for_function(
                    "() => document.querySelector('.artifact-preview-head strong')?.textContent.includes('agent-output.md')"
                )
                assert "已核对冻结分支提交" in page.locator(".artifact-code").inner_text()
                capture(page, "04_result_logs_artifacts")

                # Confirm Result -> Archived
                page.locator('[data-action="approve-local"]').click()
                page.locator('[data-run-phase="archived"]').wait_for()
                assert "已完成 · 已归档" in page.locator("[data-run-phase]").inner_text()

                # --- Flow 2: Concrete Blocked Reason + Cancel ---
                stub.status_code = 401
                page.locator('.sidebar [data-action="new"]').click()
                page.locator("#create").wait_for()
                page.locator('#create input[name="title"]').fill("阻断原因验证运行")
                page.locator('#create input[name="repo"]').fill(str(repo))
                page.locator('#create [data-action="inspect-local-repo"]').click()
                page.locator('#local-repo-status.is-ok').wait_for()
                page.locator('#create select[name="branch"]').select_option("main")
                page.locator('#create select[name="agentProvider"]').select_option(provider_id)
                page.locator('#create textarea[name="acceptanceCriteria"]').fill("验证 401 鉴权失败进入阻塞态")
                page.locator('#create button[type="submit"]:enabled').wait_for()
                page.locator('#create button[type="submit"]').click()

                page.locator('[data-action="freeze"]').first.wait_for()
                page.locator('[data-action="freeze"]').first.click()
                page.locator('[data-action="start"]').wait_for()
                page.locator('[data-action="start"]').click()

                # Verify blocked reason banner appears cleanly with concrete HTTP 401 cause
                page.locator('[data-blocked-reason="true"]').wait_for(timeout=15000)
                assert page.locator('[data-run-phase="blocked"]').is_visible()
                blocked_text = page.locator('[data-blocked-reason="true"]').inner_text()
                assert "agent_invocation_failed" in blocked_text
                assert "HTTP 401" in blocked_text
                assert not page.locator('[data-agent-result="true"]').count()
                capture(page, "05_blocked_reason")

                # Cancel the blocked run via inline page confirmation
                page.locator('.heading [data-action="cancel-run"]').click()
                page.locator('[data-cancel-confirm="true"]').wait_for()
                assert not page.locator("dialog[open]").count()
                page.locator("#cancel-run-reason").wait_for()
                page.locator("#cancel-run-reason").fill("API Key 鉴权未通过，取消本次运行")
                page.locator('[data-action="confirm-cancel-run"]').click()
                page.locator('[data-run-phase="cancelled"]').wait_for()
                assert "已取消" in page.locator("[data-run-phase]").inner_text()
                assert "API Key 鉴权未通过" in page.locator('[data-local-run-detail="true"]').inner_text()
                capture(page, "06_cancelled_state")

                assert not page_errors, page_errors
                assert not console_errors, console_errors
                assert page.locator("#error").is_hidden(), page.locator("#error").inner_text()
                assert page.locator('.fow-toast[data-toast-variant="err"]').count() == 0
            finally:
                browser.close()
    finally:
        server.shutdown()
        thread.join(2)
        server.server_close()
        server.executor.close()
        store.close()
        stub.close()
