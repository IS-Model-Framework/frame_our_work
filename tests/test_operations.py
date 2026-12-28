"""Pure local operations shaping tests."""

from datetime import datetime, timedelta, timezone

from fow.api.http import FowApi


def operation_work(status="waiting_approval", *, updated_at=None, evidence=()):
    return {
        "work_id": "work_demo123456",
        "title": "Demo work",
        "status": status,
        "updated_at": updated_at or datetime.now(timezone.utc).isoformat(),
        "evidence": [{"kind": kind, "payload": payload} for kind, payload in evidence],
    }


def test_operations_include_waiting_approval_identity_and_action():
    api = FowApi.__new__(FowApi)
    result = api._operations([operation_work()])
    assert result == [
        {
            "workId": "work_demo123456",
            "title": "Demo work",
            "status": "waiting_approval",
            "reason": "等待人工确认",
            "severity": "warning",
            "updatedAt": result[0]["updatedAt"],
            "remoteJob": None,
            "remoteName": None,
            "nextAction": "查看复测证据",
        }
    ]


def test_operations_mark_stale_queued_work_without_acting():
    api = FowApi.__new__(FowApi)
    updated = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    result = api._operations(
        [
            operation_work(
                "searching",
                updated_at=updated,
                evidence=(("dispatch", {"state": "queued", "job": 42, "name": "fow-job"}),),
            )
        ]
    )
    assert result[0]["reason"] == "作业同步已过期"
    assert result[0]["remoteJob"] == 42
    assert result[0]["nextAction"] == "同步已有作业"
