"""Integration with 6d7ef8a or newer, using only ephemeral databases and loopback."""

import json
import secrets
import threading
import time
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

import pytest

from fow.api.http import FowApi
from fow.domain import CandidateSpec
from fow.orchestration import event_sink
from fow.remote import TeamSession
from fow.runtime import FowRuntime
from fow.store import FowStore
from server.fow_server import Hub, key, make_handler


def verify_replay(sink, run_id, read, cursor=0):
    event = {"runId":run_id, "eventId":"event-first", "type":"code.log", "payload":{"line":"first"}}
    first = sink(event)
    assert first == {"seq":cursor + 1}
    assert sink(dict(event, payload={"line":"changed"}, type="other")) == first
    for name in ("second", "third"):
        sink(dict(event, eventId="event-" + name, payload={"line":name}))
    start = read(cursor, 1)
    assert start["hasMore"] and start["nextSeq"] == first["seq"]
    assert start["events"][0]["type"] == "code.log"
    rest = read(start["nextSeq"], 100)
    rows = start["events"] + rest["events"]
    assert [r["data"]["line"] for r in rows] == ["first", "second", "third"]
    assert [r["seq"] for r in rows] == list(range(cursor + 1, cursor + 4))
    assert [r["eventId"] for r in rows] == ["event-first", "event-second", "event-third"]
    assert all(r["runId"] == run_id for r in rows)
    assert not rest["hasMore"] and read(rest["nextSeq"], 100)["events"] == []
    print(run_id, [(r["seq"], r["data"]["line"]) for r in rows])


@pytest.mark.skipif(not hasattr(FowStore, "append_run_event"), reason="local run writer requires 6d7ef8a")
def test_local_trial_writer(tmp_path):
    store = FowStore(tmp_path / "local.db")
    api = FowApi(store)
    try:
        runtime = FowRuntime(store)
        work = runtime.create_work(team_id=api.team_id,title="Isolated",objective="Test run writer",created_by="fixture")
        wid = work["work_id"]
        frozen = runtime.freeze_contract(wid,repository_binding_id="repo_default")
        candidate = CandidateSpec("candidate_temp",wid,frozen["contract_digest"],"config",{"tile":64})
        store.add_candidate(candidate)
        trial = store.create_trial(wid,candidate.candidate_id,1)
        run_id = trial["trial_id"]
        assert run_id != wid
        sink = event_sink(api.store.append_run_event,api.team_id)
        def read(after, limit):
            status, page = api.dispatch("GET",f"/api/v2/runs/{run_id}/events?afterSeq={after}&limit={limit}",None)
            assert status == 200
            return page
        verify_replay(sink,run_id,read,cursor=read(0,100)["nextSeq"])
    finally:
        api.executor.close()
        store.close()


@pytest.mark.skipif(not hasattr(TeamSession,"append_run_event") or not hasattr(Hub,"append_run_event"),reason="team run writer requires 6d7ef8a")
def test_team_session_writer_and_v2_cursor(tmp_path):
    members={"fixture":{"corpId":"corp","team":"test","handle":"fixture","role":"author"}}
    hub=Hub(tmp_path / "team.db", {"DINGTALK_CORP_ID":"corp"},members)
    token=secrets.token_urlsafe(16)
    hub.sessions[key(token)]=("fixture",time.time()+300)
    httpd=ThreadingHTTPServer(("127.0.0.1",0),make_handler(hub))
    thread=threading.Thread(target=httpd.serve_forever,daemon=True)
    thread.start()
    try:
        class LoopbackClient:
            def request(self,path,body,token,timeout):
                conn=HTTPConnection("127.0.0.1",httpd.server_port,timeout=timeout)
                try:
                    conn.request("GET" if body is None else "POST",path,None if body is None else json.dumps(body),headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"})
                    response=conn.getresponse()
                    assert response.status==200
                    return json.load(response)
                finally:
                    conn.close()

        # Exercise the bound method without launching the session's background sync threads.
        session=TeamSession.__new__(TeamSession)
        session.client=LoopbackClient()
        session.token=token
        sink=event_sink(session.append_run_event)
        def read(after,limit):
            return session.client.request(f"/api/v2/runs/run-http/events?afterSeq={after}&limit={limit}",None,token,5)
        verify_replay(sink,"run-http",read)
    finally:
        httpd.shutdown()
        thread.join(timeout=3)
        httpd.server_close()
        hub.db.close()
