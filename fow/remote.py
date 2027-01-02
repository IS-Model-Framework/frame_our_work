"""Desktop bridge. Only this process holds the pairing proof and FOW session."""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import ssl
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from .client_config import DEFAULT_SERVER_URL, FowClientConfig, load_client_config
from .domain import digest_json, utc_now
from .sharing import asset_record, work_record
from .store import FowStore, StoreError
from .team_data import project_artifact, redact

__all__ = ["DEFAULT_SERVER_URL", "FowClientConfig", "RemoteServerError", "RemoteSyncClient"]


def default_server_url():
    return load_client_config().server_url


def default_server_ca_file():
    return load_client_config().ca_file


class RemoteServerError(RuntimeError):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


class RemoteSyncClient:
    def __init__(self, url, ca_file=None):
        if not url:
            raise ValueError("未配置团队服务器地址；本地模式无需连接团队服务")
        self.url = urlsplit(url.rstrip("/"))
        if (
            self.url.scheme != "https"
            or not self.url.hostname
            or self.url.path
            or self.url.username
            or self.url.query
            or self.url.fragment
        ):
            raise ValueError("需要 HTTPS 服务器地址")
        try:
            self.context = ssl.create_default_context(cafile=ca_file or None)
        except (OSError, ssl.SSLError) as exc:
            raise ValueError(f"团队服务器 CA 文件无效: {ca_file}") from exc

    def request(self, path, body=None, token=None, timeout=5):
        conn = http.client.HTTPSConnection(
            self.url.hostname, self.url.port, timeout=timeout, context=self.context
        )
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        try:
            conn.request(
                "GET" if body is None else "POST",
                path,
                None if body is None else json.dumps(body, ensure_ascii=False).encode(),
                headers,
            )
            response = conn.getresponse()
            data = json.load(response)
            if response.status != 200:
                raise RemoteServerError(response.status, data.get("error", "请求失败"))
            return data
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise RemoteServerError(503, "无法连接团队服务器，请检查内网、VPN 和证书。") from exc
        finally:
            conn.close()


class TeamSession:
    """One principal, local ledger and pair of sync workers. Never retarget a running worker."""

    def __init__(self, client, token, principal, store, factory):
        self.client, self.token, self.me = client, token, principal
        self.store = store
        self.api = factory(store, principal["member"])
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.cursor = 0
        self.records = {}
        self.errors = {"pull": "正在连接", "push": ""}
        self.sent = {}
        self.threads = {}
        self.expires = time.monotonic() + 8 * 3600
        self.rejected = {}
        self.disconnected = False
        for mode in ("pull", "push"):
            if mode == "push" and self.me["role"] == "reader":
                continue
            thread = threading.Thread(
                target=self.run, args=(mode,), name=f"sync-{mode}", daemon=True
            )
            thread.start()
            self.threads[mode] = thread

    def call(self, path, body=None, timeout=5):
        return self.client.request("/api/v1/" + path, body, self.token, timeout)

    def append_run_event(self, run_id, event):
        return self.call(f"runs/{run_id}/events", event)

    def run_events(self, run_id, after_seq=0, limit=100):
        return self.call(f"runs/{run_id}/events?afterSeq={int(after_seq)}&limit={int(limit)}", timeout=25)

    def put_artifact(self, run_id, artifact):
        return self.call(f"runs/{run_id}/artifacts", artifact)

    def put_artifact_content(self, run_id, artifact_id, content_base64):
        return self.client.request(
            f"/api/v2/runs/{run_id}/artifacts/{artifact_id}/content",
            {"contentBase64": content_base64}, self.token,
        )

    @staticmethod
    def _artifact_max_bytes():
        try:
            value = int(os.environ.get("FOW_ARTIFACT_MAX_BYTES", "524288"))
        except (TypeError, ValueError):
            value = 524288
        return max(1, min(value, 524288))

    def artifact_content(self, run_id, artifact_id):
        return self.client.request(
            f"/api/v2/runs/{run_id}/artifacts/{artifact_id}/content", None, self.token,
        )

    def create_cognitive_review(self, team_id, run_id, observation):
        return self.client.request(
            f"/api/v2/teams/{team_id}/cognitive/reviews",
            {"runId": run_id, "observation": observation}, self.token,
        )

    def list_cognitive_reviews(self, team_id, query=""):
        suffix = query if query.startswith("?") or not query else "?" + query
        return self.client.request(
            f"/api/v2/teams/{team_id}/cognitive/reviews{suffix}", None, self.token,
        )

    def get_cognitive_review(self, team_id, review_id):
        return self.client.request(
            f"/api/v2/teams/{team_id}/cognitive/reviews/{review_id}", None, self.token,
        )

    def approve_cognitive_review(self, team_id, review_id):
        return self.client.request(
            f"/api/v2/teams/{team_id}/cognitive/reviews/{review_id}/approve", {}, self.token,
        )

    def revoke_cognitive_review(self, team_id, review_id):
        return self.client.request(
            f"/api/v2/teams/{team_id}/cognitive/reviews/{review_id}/revoke", {}, self.token,
        )

    def cognitive_snapshots(self, team_id):
        return self.client.request(
            f"/api/v2/teams/{team_id}/cognitive/snapshots", None, self.token,
        )

    def latest_cognitive_snapshot(self, team_id, bot_id, bot_version, **query):
        params = {"botId": bot_id, "botVersion": int(bot_version), **query}
        return self.client.request(
            f"/api/v2/teams/{team_id}/cognitive/snapshots/latest?{urlencode(params)}",
            None, self.token,
        )

    def artifact(self, artifact_id):
        return self.call(f"artifacts/{artifact_id}")

    def save_run_metadata(self, run_id, metadata):
        return self.client.request(f"/api/v2/runs/{run_id}/metadata", metadata, self.token)

    def update_run_metrics(self, run_id, metrics):
        return self.client.request(f"/api/v2/runs/{run_id}/metrics", metrics, self.token)

    def assets(self, team_id, kind=None):
        suffix = f"?kind={kind}" if kind else ""
        return self.client.request(f"/api/v2/teams/{team_id}/assets{suffix}", None, self.token)

    def save_asset(self, team_id, asset):
        return self.client.request(f"/api/v2/teams/{team_id}/assets", asset, self.token)

    def publish_asset(self, team_id, asset):
        return self.client.request(f"/api/v2/teams/{team_id}/assets/{asset['id']}/publish", asset, self.token)

    def accept_asset(self, team_id, asset):
        return self.client.request(f"/api/v2/teams/{team_id}/assets/{asset['id']}/accept", asset, self.token)

    def execute_asset(self, team_id, asset_id):
        return self.client.request(f"/api/v2/teams/{team_id}/assets/{asset_id}/execute", {}, self.token)

    def download_asset(self, team_id, asset_id):
        return self.client.request(f"/api/v2/teams/{team_id}/assets/{asset_id}/download", None, self.token)

    def run(self, mode):
        delay = 1
        while not self.stop.is_set():
            try:
                if mode == "pull":
                    result = self.call(
                        f"sync/pull?after={self.cursor}&wait={20 if self.errors[mode] == '' else 0}",
                        timeout=25,
                    )
                    with self.lock:
                        for entry in result["records"]:
                            self.records[entry["id"]] = entry
                            if entry.get("kind") == "run" and entry.get("trialId"):
                                alias = dict(entry, id=f"run:{entry['trialId']}", runId=entry["trialId"])
                                self.records[alias["id"]] = alias
                        self.cursor = result["cursor"]
                        self.errors[mode] = ""
                else:
                    self.wake.clear()
                    self.publish()
                    self.wake.wait(1)
                delay = 1
            except (RemoteServerError, StoreError, ValueError) as exc:
                if isinstance(exc, RemoteServerError) and exc.status in (401, 403):
                    if exc.status == 401 or mode == "pull":
                        self.stop.set()
                        self.disconnected = True
                        return
                with self.lock:
                    self.errors[mode] = str(exc)
                self.stop.wait(delay)
                delay = min(15, delay * 2)

    def publish(self):
        pending = []
        problems = []
        with self.lock:
            shared = {
                r["id"]: r
                for r in self.records.values()
                if r["kind"] not in ("work", "run") and not r["retired"] and r["owner"] == self.me["member"]
            }
        with self.store.read():
            db = self.store._conn
            for wid, version in db.execute(
                "SELECT work_id,version FROM works WHERE team_id=? AND created_by=?",
                ("default", self.me["member"]),
            ):
                if self.sent.get(wid) == version:
                    continue
                if (wid, version) in self.rejected:
                    problems.append(self.rejected[wid, version])
                    continue
                try:
                    pending.append(work_record(self.store.get_work(wid)))
                except ValueError:
                    problems.append("部分任务标题或分支不适合共享")

            if shared:
                for (aid,) in db.execute(
                    "SELECT DISTINCT asset_id FROM assets WHERE team_id='default' AND retired=1"
                ):
                    if aid in shared and aid not in self.sent:
                        pending.append(asset_record(dict(shared[aid], retired=True)))

            run_events = []
            run_sync = []
            for trial_id, work_id in db.execute(
                "SELECT t.trial_id,t.work_id FROM trials t JOIN works w ON w.work_id=t.work_id WHERE w.team_id=?",
                ("default",),
            ):
                trial = self.store.get_run(trial_id, "default")
                work = self.store.get_work(trial["workId"])
                if work["created_by"] != self.me["member"]:
                    continue
                # Each trial is an independent shared Run; Work ID remains metadata and lookup alias.
                run_id = trial_id
                shared_artifacts = []
                for item in trial["artifacts"]:
                    if not (item.get("shared") or item.get("scope") == "team"):
                        continue
                    projected = project_artifact(
                        {
                            key: value
                            for key, value in item.items()
                            if key not in ("content", "path", "localPath")
                        },
                        team_id=self.me["team"],
                        run_id=run_id,
                    )
                    content = item.get("content")
                    if isinstance(content, (str, bytes, bytearray)):
                        raw = content.encode("utf-8") if isinstance(content, str) else bytes(content)
                        if 0 < len(raw) <= self._artifact_max_bytes():
                            projected["_content"] = raw
                            projected["availability"] = "available"
                        else:
                            projected["availability"] = "metadata_only"
                    shared_artifacts.append(projected)
                run_sync.append(
                    {
                        "runId": run_id,
                        "trialId": trial_id,
                        "metadata": {
                            "workId": work["work_id"],
                            "trialId": trial_id,
                            "workStatus": work["status"],
                            "workVersion": work["version"],
                            "candidateId": trial["candidate_id"],
                            "approvals": work["approvals"],
                        },
                        "metrics": trial["metrics"],
                        "artifacts": shared_artifacts,
                    }
                )
                for row in db.execute("SELECT * FROM run_events WHERE trial_id=? ORDER BY seq", (trial_id,)):
                    data = redact(json.loads(row["data_json"] or "{}"))
                    run_events.append({
                        "runId": run_id,
                        "trialId": trial_id,
                        "eventId": row["event_id"],
                        "eventType": row["event_type"],
                        "botId": row["bot_id"],
                        "botVersion": row["bot_version"],
                        "invocationId": row["invocation_id"],
                        "parentInvocationId": row["parent_invocation_id"],
                        "actor": row["actor"],
                        "data": data,
                    })

        def send(rows):
            if self.stop.is_set() or not rows:
                return
            try:
                self.call("sync/push", {"records": rows})
                for row in rows:
                    self.sent[row["id"]] = row["version"]
            except RemoteServerError as exc:
                if exc.status not in (409, 400, 403):
                    raise
                if len(rows) == 1:
                    self.rejected[rows[0]["id"], rows[0]["version"]] = str(exc)
                    problems.append(str(exc))
                    return
                mid = len(rows) // 2
                send(rows[:mid])
                send(rows[mid:])

        for offset in range(0, len(pending), 16):
            send(pending[offset : offset + 16])
        for event in run_events:
            marker = ("run_event", event["runId"], event["eventId"])
            if marker in self.sent:
                continue
            try:
                self.append_run_event(event["runId"], event)
                self.sent[marker] = True
            except RemoteServerError as exc:
                if exc.status not in (400, 403, 409):
                    raise
                problems.append(str(exc))
        for item in run_sync:
            signature = digest_json(
                {
                    "metadata": item["metadata"],
                    "metrics": item["metrics"],
                    "artifacts": [
                        {
                            key: artifact.get(key)
                            for key in ("artifactId", "sha256", "size", "availability")
                        }
                        for artifact in item["artifacts"]
                    ],
                }
            )
            marker = ("run_sync", item["runId"], signature)
            if marker in self.sent:
                continue
            try:
                self.save_run_metadata(item["runId"], item["metadata"])
                self.update_run_metrics(item["runId"], item["metrics"])
                for artifact in item["artifacts"]:
                    content = artifact.pop("_content", None)
                    self.put_artifact(item["runId"], artifact)
                    if content is not None:
                        self.put_artifact_content(
                            item["runId"], artifact["artifactId"],
                            base64.b64encode(content).decode("ascii"),
                        )
                self.sent[marker] = True
            except RemoteServerError as exc:
                if exc.status not in (400, 403, 409):
                    raise
                problems.append(str(exc))
        with self.lock:
            self.errors["push"] = "；".join(dict.fromkeys(problems))

    def state(self, include=False):
        with self.lock:
            state = {
                "cursor": self.cursor,
                "error": "；".join(filter(None, self.errors.values())),
                "principal": self.me,
                "disconnected": self.disconnected,
            }
            if include:
                state["records"] = list(self.records.values())
            return state

    def disconnect(self, reason="hub session unavailable"):
        """Stop Hub workers while retaining the local ledger and active Run state."""
        self.disconnected = True
        self.errors["pull"] = reason
        self.stop.set()
        self.wake.set()

    def share(self, data):
        with self.store.read():
            row = self.store._conn.execute(
                "SELECT content,retired,version FROM assets WHERE team_id=? AND asset_id=? ORDER BY version DESC LIMIT 1",
                ("default", data.get("id")),
            ).fetchone()
            if not row or row["retired"] or row["version"] != data.get("version"):
                raise StoreError("请刷新后再分享")
            asset = asset_record(dict(json.loads(row["content"]), retired=bool(row["retired"])))
        return self.call("sync/push", {"records": [asset]})

    def close(self):
        self.disconnect("closed")
        try:
            self.call("auth/logout", {}, timeout=2)
        except RemoteServerError:
            pass
        self.api.executor.close()
        # A push may still be reading the local SQLite ledger. Let it finish before closing.
        if "push" in self.threads:
            self.threads["push"].join()
        self.threads["pull"].join(timeout=0.2)
        self.store.close()


class DesktopTeam:
    def __init__(self, legacy, client, factory):
        self.legacy, self.client, self.factory = legacy, client, factory
        self.session = self.pair = None
        self.lock = threading.RLock()
        self.executor = self

    def close(self):
        with self.lock:
            if self.session:
                self.session.close()
            self.session = self.pair = None

    def legacy_count(self):
        with self.legacy.read():
            claim = self.legacy._conn.execute("SELECT * FROM migration_claim").fetchone()
            if claim and (claim["member"], claim["team"]) != (
                self.session.me["member"],
                self.session.me["team"],
            ):
                return 0
            return self.legacy._conn.execute(
                "SELECT count(*) FROM works WHERE created_by='local-user' AND team_id='default'"
            ).fetchone()[0]

    def connect(self, data):
        me = data["principal"]
        path = Path(self.legacy.path)
        account = hashlib.sha256((me["member"] + "\0" + me["team"]).encode()).hexdigest()
        dest = path.with_name(path.stem + "-" + account + ".db")
        self.session = TeamSession(self.client, data["token"], me, FowStore(dest), self.factory)

    def migrate(self):
        """Claim the old ledger once, then copy it into the logged-in account."""
        s = self.session
        if not s:
            raise StoreError("请先登录钉钉")
        member, team = s.me["member"], s.me["team"]
        tables = (
            "repository_bindings",
            "works",
            "drafts",
            "compositions",
            "assets",
            "candidates",
            "trials",
            "evidence",
            "approvals",
            "experiences",
            "audit_events",
            "step_times",
        )
        dest = str(Path(s.store.path).resolve())
        with self.legacy.write():
            source = self.legacy._conn
            claim = source.execute("SELECT * FROM migration_claim WHERE id=1").fetchone()
            if claim and (claim["member"], claim["team"], claim["target_path"]) != (
                member,
                team,
                dest,
            ):
                raise StoreError("本机旧工作区已经关联到其他钉钉账号")
            if not source.execute(
                "SELECT 1 FROM works WHERE team_id='default' AND created_by='local-user'"
            ).fetchone():
                raise StoreError("没有可导入的本机任务")
            if source.execute(
                "SELECT 1 FROM works WHERE team_id!='default' OR created_by!='local-user'"
            ).fetchone():
                raise StoreError("旧库包含多个身份，请单独迁移")
            if not claim:
                with s.store.read():
                    if s.store._conn.execute("SELECT 1 FROM works").fetchone():
                        raise StoreError("只能导入到空工作区")
                source.execute(
                    "INSERT INTO migration_claim VALUES(1,?,?,?,?)", (member, team, dest, utc_now())
                )
            source_rows = {
                table: source.execute("SELECT * FROM " + table).fetchall() for table in tables
            }

        with s.store.write():
            target = s.store._conn
            marker = target.execute("SELECT * FROM migration_claim WHERE id=1").fetchone()
            if marker:
                if (marker["member"], marker["team"], marker["target_path"]) == (
                    member,
                    team,
                    dest,
                ):
                    return {"ok": True, "alreadyImported": True}
                raise StoreError("账号工作区已经关联到其他钉钉账号")
            data_tables = tuple(table for table in tables if table != "repository_bindings")
            if any(
                target.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in data_tables
            ):
                raise StoreError("只能导入到空工作区")
            target_bindings = {
                row[0]: tuple(row) for row in target.execute("SELECT * FROM repository_bindings")
            }
            for row in source_rows["repository_bindings"]:
                existing = target_bindings.get(row[0])
                if existing is None:
                    marks = ",".join("?" * len(row))
                    target.execute(f"INSERT INTO repository_bindings VALUES ({marks})", tuple(row))
                elif existing != tuple(row):
                    raise StoreError("仓库绑定冲突，未导入")
            counts = {"repository_bindings": len(source_rows["repository_bindings"])}
            for table in data_tables:
                rows = source_rows[table]
                counts[table] = len(rows)
                if not rows:
                    continue
                marks = ",".join("?" * len(rows[0]))
                target.executemany(
                    f"INSERT INTO {table} VALUES ({marks})", [tuple(row) for row in rows]
                )
            target.execute(
                "UPDATE works SET created_by=? WHERE team_id='default' AND created_by='local-user'",
                (member,),
            )
            target.execute(
                "INSERT INTO migration_claim VALUES(1,?,?,?,?)", (member, team, dest, utc_now())
            )
        s.wake.set()
        return {"ok": True, "imported": counts}

    def _local_bot_catalog(self):
        api = getattr(self.session, "api", None)
        if api is None:
            return []
        list_bots = getattr(api, "_list_bots", None)
        if not callable(list_bots):
            return []
        return [bot for bot in list_bots() if bot.get("source") == "builtin"]

    def _local_bot_activity(self):
        api = getattr(self.session, "api", None)
        activity = getattr(api, "_bots_activity", None) if api is not None else None
        return activity() if callable(activity) else None

    def _local_dispatch(self, method, path, body):
        api = getattr(self.session, "api", None)
        if api is None:
            return 404, {"error": "local API unavailable"}
        return api.dispatch(method, path, body)

    def _team_bots(self):
        s = self.session
        remote = s.client.request("/api/v2/bots", None, s.token)
        merged = {bot.get("bot_id"): bot for bot in remote.get("bots", []) if bot.get("bot_id")}
        for bot in self._local_bot_catalog():
            merged.setdefault(bot["bot_id"], bot)
        return {"bots": sorted(merged.values(), key=lambda bot: bot.get("bot_id", ""))}

    def _team_bot_activity(self):
        s = self.session
        remote = s.client.request("/api/v2/bots/activity", None, s.token)
        local = self._local_bot_activity()
        if local:
            before = len(remote.get("bots", []))
            for bot in local.get("bots", []):
                if bot.get("source") == "builtin":
                    if not any(item.get("bot_id") == bot.get("bot_id") for item in remote.get("bots", [])):
                        remote.setdefault("bots", []).append(bot)
            if len(remote.get("bots", [])) != before:
                remote["bots"] = sorted(
                    {bot.get("bot_id"): bot for bot in remote.get("bots", []) if bot.get("bot_id")}.values(),
                    key=lambda bot: bot.get("bot_id", ""),
                )
                remote["summary"] = {
                    "total": len(remote["bots"]),
                    "busy": sum(bot.get("status") == "busy" for bot in remote["bots"]),
                    "waiting_acceptance": sum(bot.get("status") == "waiting_acceptance" for bot in remote["bots"]),
                    "idle": sum(bot.get("status", "idle") == "idle" for bot in remote["bots"]),
                }
        return remote

    def dispatch(self, method, path, body):
        raw_path = path
        path = urlsplit(path).path.rstrip("/")
        with self.lock:
            try:
                if self.session and (
                    self.session.stop.is_set() or time.monotonic() >= self.session.expires
                ):
                    self.session.disconnect("hub session expired or unavailable")
                s = self.session
                if method == "GET" and path == "/api/v2/server/session":
                    if s:
                        return 200, dict(
                            s.state(),
                            configured=True,
                            authenticated=True,
                            legacyCount=self.legacy_count(),
                        )
                    try:
                        health = self.client.request("/health")
                    except RemoteServerError as exc:
                        return exc.status, {
                            "configured": True,
                            "authenticated": False,
                            "diagnostic": "network_unreachable",
                            "error": str(exc),
                        }
                    return 200, {
                        "configured": True,
                        "authenticated": False,
                        "ready": health.get("authConfigured", health["dingtalkConfigured"]),
                        "diagnostic": (
                            "dingtalk_unconfigured"
                            if not health.get("authConfigured", health["dingtalkConfigured"])
                            and health.get("authProvider", "dingtalk") == "dingtalk"
                            else "auth_unconfigured"
                            if not health.get("authConfigured", health["dingtalkConfigured"])
                            else "ready"
                        ),
                    }
                if not s and method == "POST" and path == "/api/v2/server/login":
                    info = self.client.request("/api/v1/auth/dingtalk/start", {})
                    provider = info.get("provider", "dingtalk")
                    if provider != "mock" and not info["authorizationUrl"].startswith(
                        "https://login.dingtalk.com/oauth2/auth?"
                    ):
                        raise ValueError
                    self.pair = {k: info[k] for k in ("proof", "state")}
                    if provider != "mock" and not webbrowser.open(info["authorizationUrl"]):
                        raise StoreError("无法打开系统浏览器")
                    return 200, {"pending": True}
                if not s and method == "POST" and path == "/api/v2/server/finish" and self.pair:
                    data = self.client.request("/api/v1/auth/dingtalk/finish", self.pair)
                    if data.get("pending"):
                        return 200, {"pending": True}
                    self.pair = None
                    self.connect(data)
                    return 200, {"authenticated": True}
                if not s:
                    return 401, {"error": "请先使用钉钉登录"}
                if method == "GET" and path == "/api/v2/skypilot/dashboard":
                    return 200, s.call("skypilot/dashboard")
                if method == "GET" and path == "/api/v2/server/status":
                    return 200, s.state()
                if method == "POST" and path == "/api/v2/server/logout":
                    self.close()
                    return 200, {"ok": True}
                # Hub-authoritative project/task CRUD. Preserve raw query strings and
                # upstream status metadata; never fall back to the local ledger.
                project_task_path = (
                    path == "/api/v2/projects"
                    or path.startswith("/api/v2/projects/")
                    or path == "/api/v2/tasks"
                    or path.startswith("/api/v2/tasks/")
                    or (method == "GET" and path == "/api/v2/migrations/pending")
                )
                if project_task_path:
                    try:
                        return 200, s.client.request(
                            raw_path, None if method == "GET" else body or {}, s.token
                        )
                    except RemoteServerError as exc:
                        return exc.status, {
                            "error": str(exc),
                            "source": "hub",
                            "upstreamStatus": exc.status,
                        }
                # Team Bot status/list/activity, creation/version writes, and manual memory refresh are Hub-authoritative.
                if method == "GET" and (
                    path == "/api/v2/bots"
                    or path == "/api/v2/bots/activity"
                    or path.startswith("/api/v2/bots/")
                ):
                    try:
                        if path == "/api/v2/bots":
                            return 200, self._team_bots()
                        if path == "/api/v2/bots/activity":
                            return 200, self._team_bot_activity()
                        return 200, s.client.request(raw_path, None, s.token)
                    except RemoteServerError as exc:
                        return exc.status, {"error": str(exc)}
                if (
                    method == "POST"
                    and path.startswith("/api/v2/bots/")
                    and path.endswith("/memory/refresh")
                ):
                    try:
                        return 200, s.client.request(path, body or {}, s.token)
                    except RemoteServerError as exc:
                        return exc.status, {"error": str(exc)}
                if method == "POST" and (path == "/api/v2/bots" or path.startswith("/api/v2/bots/")):
                    parts = path.split("/")
                    if (
                        path == "/api/v2/bots"
                        or (len(parts) == 5 and bool(parts[4]))
                        or (len(parts) == 6 and bool(parts[4]) and parts[5] == "versions")
                    ):
                        try:
                            return 200, s.client.request(path, body or {}, s.token)
                        except RemoteServerError as exc:
                            return exc.status, {"error": str(exc)}
                review_parts = path.split("/")
                cognitive_review_post = method == "POST" and (
                    (
                        len(review_parts) == 7
                        and review_parts[1:4] == ["api", "v2", "teams"]
                        and review_parts[5:7] == ["cognitive", "reviews"]
                    )
                    or (
                        len(review_parts) == 9
                        and review_parts[1:4] == ["api", "v2", "teams"]
                        and review_parts[5:7] == ["cognitive", "reviews"]
                        and review_parts[8] in ("approve", "revoke")
                    )
                )
                if cognitive_review_post:
                    try:
                        return 200, s.client.request(
                            raw_path, body or {}, s.token
                        )
                    except RemoteServerError as exc:
                        if exc.status == 404 and method == "GET":
                            local_code, local_result = self._local_dispatch(method, raw_path, body)
                            if local_code != 404:
                                return local_code, local_result
                        return exc.status, {
                            "error": str(exc),
                            "source": "hub",
                            "upstreamStatus": exc.status,
                        }
                if method == "POST" and path in ("/api/v2/models/test", "/api/v2/providers"):
                    return self._local_dispatch(method, raw_path, body)
                if method == "POST" and s.me["role"] == "reader":
                    return 403, {"error": "当前账号为只读角色"}
                if (
                    path == "/api/v2/teams"
                    or path.startswith("/api/v2/teams/")
                    or "/roundtable" in path
                    or (path.startswith("/api/v2/runs/") and path.endswith("/artifacts"))
                    or (path.startswith("/api/v2/runs/") and "/artifacts/" in path)
                ):
                    try:
                        return 200, s.client.request(
                            raw_path, None if method == "GET" else body or {}, s.token
                        )
                    except RemoteServerError as exc:
                        if exc.status == 404 and method == "GET":
                            local_code, local_result = self._local_dispatch(method, raw_path, body)
                            if local_code != 404:
                                return local_code, local_result
                        return exc.status, {
                            "error": str(exc),
                            "source": "hub",
                            "upstreamStatus": exc.status,
                        }
                if method == "POST" and path == "/api/v2/server/share":
                    return 200, s.share(body or {})
                if (
                    method == "POST"
                    and path == "/api/v2/server/import"
                    and body == {"confirmed": True}
                ):
                    return 200, self.migrate()
                if method == "GET" and (
                    path.startswith("/api/v2/runs/") or path.startswith("/api/v2/artifacts/")
                ):
                    try:
                        return 200, s.client.request(raw_path, None, s.token)
                    except RemoteServerError as exc:
                        if exc.status == 404:
                            local_code, local_result = self._local_dispatch(method, raw_path, body)
                            if local_code != 404:
                                return local_code, local_result
                        return exc.status, {
                            "error": str(exc),
                            "source": "hub",
                            "upstreamStatus": exc.status,
                        }
                code, result = self._local_dispatch(method, path, body)
                if method == "POST" and code < 300:
                    s.wake.set()
                if path == "/api/v2/overview" and code == 200:
                    result["team"] = s.state(True)
                return code, result
            except RemoteServerError as exc:
                return exc.status, {"error": str(exc)}
            except (ValueError, StoreError) as exc:
                return 409, {"error": str(exc)}
