import json
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from server.fow_server import FowServer, load_config


def _members():
    return {
        "a": {"corpId": "corp", "team": "one", "handle": "a", "role": "author"},
        "b": {"corpId": "corp", "team": "two", "handle": "b", "role": "author"},
    }


def _token(service, uid):
    import secrets
    from server.fow_server import key
    token = secrets.token_urlsafe(12)
    service.hub.sessions[key(token)] = (uid, time.time() + 300)
    return token


def test_config_rejects_public_binding_by_default(tmp_path):
    path = tmp_path / ".env"
    path.write_text("FOW_SERVER_HOST=0.0.0.0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="FOW_SERVER_ALLOW_PUBLIC"):
        load_config(path)


def test_service_lifecycle_health_and_data_survive_restart(tmp_path):
    cfg = {"FOW_SERVER_HOST": "127.0.0.1", "FOW_SERVER_PORT": "0", "DINGTALK_CORP_ID": "corp"}
    db = tmp_path / "team.sqlite3"
    service = FowServer(cfg, _members(), db_path=db)
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    for _ in range(50):
        if service.server:
            break
        time.sleep(0.01)
    try:
        token = _token(service, "a")
        base = "http://" + service.endpoint
        with urlopen(base + "/live") as response:
            assert json.load(response)["status"] == "live"
        with urlopen(base + "/ready") as response:
            assert json.load(response)["ok"] is True
        request = Request(base + "/api/v2/projects", data=json.dumps({"projectId": "p1", "name": "P1"}).encode(), method="POST", headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with urlopen(request) as response:
            assert json.load(response)["projectId"] == "p1"
    finally:
        service.close()
        thread.join(timeout=2)
    assert db.exists()
    reopened = FowServer(cfg, _members(), db_path=db)
    try:
        token = _token(reopened, "a")
        assert reopened.hub.list_projects(token)["projects"][0]["projectId"] == "p1"
        other = _token(reopened, "b")
        with pytest.raises(Exception):
            reopened.hub.get_project(other, "p1")
    finally:
        reopened.close()


def test_projects_tasks_and_missing_legacy_parent_are_scoped(tmp_path):
    cfg = {"FOW_SERVER_HOST": "127.0.0.1", "FOW_SERVER_PORT": "0", "DINGTALK_CORP_ID": "corp"}
    service = FowServer(cfg, _members(), db_path=tmp_path / "team.sqlite3")
    try:
        one = _token(service, "a")
        two = _token(service, "b")
        project = service.hub.create_project(one, {"projectId": "p", "name": "Project"})
        task = service.hub.create_task(one, "p", {"taskId": "t", "title": "Task"})
        assert task["projectId"] == project["projectId"]
        with pytest.raises(Exception):
            service.hub.get_project(two, "p")
        service.hub.save_run_metadata(one, "legacy", {"projectId": "missing", "taskId": "missing-task"})
        pending = service.hub.db.execute("SELECT reason FROM fow_migration_pending WHERE run_id='legacy'").fetchone()
        assert pending[0] == "missing_parent"
    finally:
        service.close()


def test_tasks_project_filter_and_pending_read_route_are_scoped_and_paginated(tmp_path):
    cfg = {"FOW_SERVER_HOST": "127.0.0.1", "FOW_SERVER_PORT": "0", "DINGTALK_CORP_ID": "corp"}
    service = FowServer(cfg, _members(), db_path=tmp_path / "team.sqlite3")
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    for _ in range(50):
        if service.server:
            break
        time.sleep(0.01)
    try:
        one = _token(service, "a")
        two = _token(service, "b")
        base = "http://" + service.endpoint

        def get(path, token):
            request = Request(base + path, headers={"Authorization": "Bearer " + token})
            try:
                with urlopen(request) as response:
                    return response.status, json.load(response)
            except HTTPError as exc:
                return exc.code, json.load(exc)

        service.hub.create_project(one, {"projectId": "p1", "name": "P1"})
        service.hub.create_project(one, {"projectId": "p2", "name": "P2"})
        service.hub.create_task(one, "p1", {"taskId": "t1", "title": "T1"})
        service.hub.create_task(one, "p2", {"taskId": "t2", "title": "T2"})
        status, body = get("/api/v2/tasks?projectId=p1", one)
        assert status == 200 and [item["taskId"] for item in body["tasks"]] == ["t1"]
        status, body = get("/api/v2/tasks?projectId=p2", two)
        assert status == 200 and body["tasks"] == []

        for run_id in ("orphan-1", "orphan-2", "orphan-3"):
            service.hub.save_run_metadata(one, run_id, {"projectId": "missing", "taskId": run_id})
        service.hub.save_run_metadata(two, "other-team-orphan", {"projectId": "other", "taskId": "other-task"})
        status, body = get("/api/v2/migrations/pending?limit=2", one)
        assert status == 200
        assert body["limit"] == 2 and body["hasMore"] is True
        assert all(item["reason"] == "missing_parent" for item in body["items"])
        assert "other-team-orphan" not in {item["runId"] for item in body["items"]}
        status, next_page = get("/api/v2/migrations/pending?limit=2&cursor=" + body["nextCursor"], one)
        assert status == 200 and next_page["hasMore"] is False
        assert "other-team-orphan" not in {item["runId"] for item in next_page["items"]}
        status, body = get("/api/v2/migrations/pending?cursor=bad", one)
        assert status == 400 and "cursor" in body["error"]
    finally:
        service.close()
        thread.join(timeout=2)
