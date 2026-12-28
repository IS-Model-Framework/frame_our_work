import json
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread

import pytest

from fow.api.team import Principal, TeamAPI, handler, project
from fow.domain import digest_json
from fow.store import FowStore


@pytest.mark.parametrize(
    "markdown",
    [
        "Prompt: You are an expert. Repository: /workspace/project. Return a patch.",
        "See (/home/alice/project/src/main.py)",
        r"See (C:\Users\alice\project\src\main.py)",
        "sk-proj-1234567890abcdef1234567890abcdef",
        "2026-12-28T10:00:00Z INFO request completed status=200",
        "model=gpt-5 temperature=0.2 endpoint=https://provider.example/v1",
        "API_KEY=not-for-sharing",
    ],
)
def test_shared_asset_rejects_common_private_material(tmp_path, markdown):
    store = FowStore(tmp_path / "privacy.db")
    api = TeamAPI(store)
    principal = Principal("test-issuer", "owner")
    api.provision("pilot", principal, "publisher", "owner")
    try:
        code, result = api.dispatch(
            principal,
            "POST",
            "/team/v1/pilot/assets",
            {"kind": "skill", "markdown": markdown},
        )
        assert code == 400, result
        assert result == {"error": "invalid content"}
    finally:
        store.close()


def test_membership_authority_and_fork(tmp_path):
    store = FowStore(tmp_path / "authority.db")
    api = TeamAPI(store)
    people = {s: Principal("test-issuer", s) for s in ["owner", "author", "review", "read"]}
    for member, role in zip(people, ["author", "author", "publisher", "reader"], strict=True):
        api.provision("pilot", people[member], role, member)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler(api, people.get))
    thread = Thread(target=server.serve_forever)
    thread.start()

    def call(who, path="assets", body=None, expected=200, team="pilot"):
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        conn.request(
            "GET" if body is None else "POST",
            f"/team/v1/{team}/{path}",
            None if body is None else json.dumps(body),
            {"Authorization": who, "Content-Type": "application/json"},
        )
        r = conn.getresponse()
        result = json.loads(r.read())
        conn.close()
        assert r.status == expected, result
        return result

    try:
        call("guest", expected=401)
        call("owner", team="other", expected=403)
        assert call("author", "me")["jobPrefix"] == "author-fow-flex-"
        original = {"kind": "skill", "markdown": "# 固定用例"}
        call("author", body={**original, "owner": "owner"}, expected=400)
        ref = call("owner", body=original, expected=201)
        assert not call("author")["assets"]
        call("author", "fork", ref, 404)
        call("owner", "publish", ref, 403)
        call("review", "publish", ref)
        assert call("read")["assets"][0]["content"] == original["markdown"]
        call("read", "fork", ref, 403)
        assert call("author", "use", ref)["requiresVerification"]
        call("author", body=original | ref, expected=403)
        new = call("author", "fork", ref, 201)
        assert new["id"] != ref["id"]
        assert call("author", body=original | new, expected=201)["version"] == 2
        call("author", body=original | new, expected=409)
        assert len(call("owner")["assets"]) == 1
        api.provision("pilot", people["author"], "disabled", "author")
        call("author", expected=403)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        store.close()


def test_shared_projection_drops_local_material():
    c = {
        "execution_profile_id": "local",
        "budget": {"models": {"key": "PRIVATE"}, "graph": {"version": 1}},
        "workload": {"repo": "PRIVATE"},
        "objective": "PRIVATE",
    }
    work = {
        "work_id": "work_a",
        "version": 1,
        "status": "archived",
        "contract": c,
        "contract_digest": digest_json(c),
        "evidence": [{"kind": "model_call", "payload": "PRIVATE"}],
    }
    assert "PRIVATE" not in json.dumps(project(work))
