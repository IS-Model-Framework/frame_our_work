"""Isolated team API adapter. Mount behind a trusted session verifier, never the desktop handler."""

import json
import re
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from uuid import uuid4

from ..domain import canonical_json, digest_json, utc_now
from ..sharing import _validate_markdown


@dataclass(frozen=True)
class Principal:
    issuer: str
    subject: str


def project(work):
    """Opt-in projection. No arbitrary text, credentials, provider bindings or local paths."""
    c = work["contract"]
    if not c or work["contract_digest"] != digest_json(c):
        raise ValueError("contract mismatch")
    graph = c["budget"]["graph"]
    return {
        "workId": work["work_id"],
        "version": work["version"],
        "status": work["status"],
        "contract": work["contract_digest"],
        "profile": c["execution_profile_id"],
        "graphVersion": graph["version"],
        "stages": [
            {k: stage[k] for k in ("id", "version", "requires", "selected")}
            for stage in graph.get("stages", [])
        ],
        "proofs": [
            e["digest"]
            for e in work["evidence"]
            if e["kind"] in ("verification", "regression_check", "measurement", "failure")
        ],
    }


class TeamAPI:
    """One authority per tenant; provision from a directory out of band, not via HTTP."""

    def __init__(self, store):
        self.store = store
        self.db = store._conn
        with store.write():
            self.db.execute("""CREATE TABLE IF NOT EXISTS membership(
                team TEXT, issuer TEXT, subject TEXT, member TEXT, role TEXT, handle TEXT,
                PRIMARY KEY(team,issuer,subject), UNIQUE(team,member), UNIQUE(team,handle))""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS shared_versions(
                team TEXT, asset TEXT, version INTEGER, owner TEXT, kind TEXT, content TEXT,
                origin TEXT, created TEXT, published_by TEXT, PRIMARY KEY(team,asset,version))""")

    def provision(self, team, principal, role, handle):
        if (
            role not in ("reader", "author", "publisher", "disabled")
            or not principal.issuer
            or not principal.subject
            or not re.fullmatch("[a-z][a-z0-9-]{0,30}", handle)
        ):
            raise ValueError("invalid membership")
        with self.store.write():
            self.db.execute(
                """INSERT INTO membership VALUES(?,?,?,?,?,?)
                ON CONFLICT(team,issuer,subject) DO UPDATE SET role=excluded.role,handle=excluded.handle""",
                (team, principal.issuer, principal.subject, uuid4().hex, role, handle),
            )

    def dispatch(self, principal, method, path, data):
        match = re.fullmatch(r"/team/v1/([a-zA-Z0-9_-]{1,64})/(me|assets|fork|publish|use)", path)
        if not match:
            return 404, {"error": "not found"}
        if not isinstance(principal, Principal):
            return 401, {"error": "sign in"}
        team, action = match.groups()
        with self.store.write():
            row = self.db.execute(
                "SELECT * FROM membership WHERE team=? AND issuer=? AND subject=?",
                (team, principal.issuer, principal.subject),
            ).fetchone()
            if not row or row["role"] == "disabled":
                return 403, {"error": "membership required"}
            actor, role = row["member"], row["role"]
            if method == "GET" and action == "me":
                return 200, {
                    "member": actor,
                    "role": role,
                    "jobPrefix": row["handle"] + "-fow-flex-",
                }
            if method == "GET" and action == "assets":
                rows = self.db.execute(
                    """SELECT * FROM shared_versions WHERE team=? AND
                    (published_by IS NOT NULL OR owner=? OR ?='publisher') ORDER BY rowid DESC""",
                    (team, actor, role),
                )
                return 200, {"assets": [dict(r) for r in rows]}
            if method != "POST" or role == "reader":
                return 403, {"error": "not permitted"}
            fields = {"id", "version"}
            if action == "assets":
                fields |= {"kind", "markdown"}
                if "id" not in data:
                    fields -= {"id", "version"}
            if set(data) != fields or action == "me":
                return 400, {"error": "unexpected fields"}
            previous = None
            if "id" in fields:
                if type(data["version"]) is not int or not isinstance(data["id"], str):
                    return 400, {"error": "invalid reference"}
                previous = self.db.execute(
                    "SELECT * FROM shared_versions WHERE team=? AND asset=? AND version=?",
                    (team, data["id"], data["version"]),
                ).fetchone()
                if not previous or (
                    not previous["published_by"]
                    and previous["owner"] != actor
                    and role != "publisher"
                ):
                    return 404, {"error": "not found"}
                if action == "publish":
                    if (
                        role != "publisher"
                        or previous["owner"] == actor
                        or previous["published_by"]
                    ):
                        return 403, {"error": "independent publisher required"}
                    self.db.execute(
                        "UPDATE shared_versions SET published_by=? WHERE team=? AND asset=? AND version=?",
                        (actor, team, data["id"], data["version"]),
                    )
                    self.log(actor, team, action, data)
                    return 200, data
                if action in ("fork", "use") and not previous["published_by"]:
                    return 403, {"error": "unpublished"}
                if action == "use":
                    self.log(actor, team, action, data)
                    return 200, {
                        **data,
                        "markdown": previous["content"],
                        "kind": previous["kind"],
                        "requiresVerification": True,
                    }
            origin = None
            asset, version = uuid4().hex, 1
            if action == "fork":
                kind, text, origin = previous["kind"], previous["content"], canonical_json(data)
            else:
                kind, text = data["kind"], data["markdown"]
                if kind not in ("memory", "skill", "node", "template") or not _validate_markdown(
                    text
                ):
                    return 400, {"error": "invalid content"}
                if previous:
                    if previous["owner"] != actor or previous["kind"] != kind:
                        return 403, {"error": "fork required"}
                    asset, version, origin = (
                        previous["asset"],
                        previous["version"] + 1,
                        previous["origin"],
                    )
                    if self.db.execute(
                        "SELECT 1 FROM shared_versions WHERE team=? AND asset=? AND version=?",
                        (team, asset, version),
                    ).fetchone():
                        return 409, {"error": "stale version"}
            self.db.execute(
                "INSERT INTO shared_versions VALUES(?,?,?,?,?,?,?,?,NULL)",
                (team, asset, version, actor, kind, text, origin, utc_now()),
            )
            ref = {"id": asset, "version": version}
            self.log(actor, team, action, ref)
            return 201, ref

    def log(self, actor, team, action, ref):
        self.store._audit(
            self.db, "shared", uuid4().hex, action, {"team": team, "actor": actor, **ref}, 1
        )


def handler(api, verify_session):
    """The injected verifier must validate issuer, audience, signature and expiry or return None."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def handle_api(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 <= length <= 65536 or self.headers.get("Transfer-Encoding"):
                    raise ValueError
                body = json.loads(self.rfile.read(length).decode("utf8")) if length else {}
                if not isinstance(body, dict):
                    raise ValueError
                principal = verify_session(self.headers.get("Authorization", ""))
                code, response = api.dispatch(principal, self.command, self.path, body)
            except (ValueError, TypeError, RecursionError):
                code, response = 400, {"error": "invalid request"}
            raw = canonical_json(response).encode("utf8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = handle_api

    return Handler
