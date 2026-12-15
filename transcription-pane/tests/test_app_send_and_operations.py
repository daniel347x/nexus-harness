"""Send and the App's presses: explicit target, one Mail key, no self-retry, Reconnect's four facts.

Every request reaches `server.Handler` over real HTTP; the owners it reads are the test's own
(`room`, `mail`, `access_verifier`). The real Mail's CH-F4-1 provenance arguments
(`original_text`, `reply_segments_json`, `author_kind`) and `oc_seat.resume_session` are Unit 2's
producers and are absent at this base: the route's call shape is asserted here against a
test-named owner, and each absent producer answers its own named refusal rather than a guess.
"""
from __future__ import annotations

import http.client
from http.server import ThreadingHTTPServer
import json
import sys
import threading
import time
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

PANE = Path(__file__).resolve().parents[1]
ROOT = PANE.parent
for _path in (str(PANE), str(ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
import server  # noqa: E402  (the real Handler and its route table)

CLOSE_SID = "cc-11111111-2222-3333-4444-555555555555"

TEAM = "fixture-team.cloudflareaccess.com"
AUD = "fixture-aud-0123456789abcdef"
EMAIL = "dan@example.test"  # fixture only, never Dan's configuration
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "fixture-kid-1"


def access_token():
    """One locally signed RS256 Access token for the configured identity, with no network."""
    now = int(time.time())
    payload = {"aud": [AUD], "iss": "https://" + TEAM, "email": EMAIL, "iat": now, "nbf": now,
               "exp": now + 600, "type": "app", "sub": "fixture-user"}
    return jwt.encode(payload, KEY, algorithm="RS256", headers={"kid": KID})


def verifier():
    from cloudflare_access import AccessVerifier
    keys = {"keys": [{**json.loads(RSAAlgorithm.to_jwk(KEY.public_key())), "kid": KID,
                      "alg": "RS256", "use": "sig"}]}
    return AccessVerifier(TEAM, AUD, EMAIL, fetch=lambda url: keys)


def dan_door():
    return {"Cf-Access-Jwt-Assertion": access_token()}


class RoomDouble:
    """The Room facade as these routes use it: exactly the rows the test recorded."""

    def __init__(self, sessions=None):
        self.sessions = dict(sessions or {})
        self.calls = []

    def session(self, sid):
        self.calls.append(("session", sid))
        row = self.sessions.get(sid)
        if row is None:
            return {"ok": False, "error": {"code": "not_found"}}
        return {"ok": True, "data": dict(row)}


class MailDouble:
    """The Mail owner's documented keyed insert, keeping every call and optionally losing one reply."""

    def __init__(self, lose_first_reply=False):
        self.calls = []
        self.rows = {}
        self.lose_first_reply = lose_first_reply

    def send(self, **fields):
        self.calls.append(fields)
        if self.lose_first_reply and len(self.calls) == 1:
            raise RuntimeError("reply lost after the commit")
        key = fields["key"]
        created = key not in self.rows
        if created:
            self.rows[key] = {"id": len(self.rows) + 1, "key": key, "to": fields["to"],
                              "body": fields["body"], "door": fields["door"]}
        return dict(self.rows[key]), created


class AppServer:
    """The real Handler over real HTTP on loopback, with only its owners injected."""

    def __init__(self, **owners):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        for name, owner in owners.items():
            setattr(self.httpd, name, owner)
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()

    def call(self, method, path, body=None, headers=None):
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        fields = {"Content-Type": "application/json"} if payload is not None else {}
        fields.update(headers or {})
        connection = http.client.HTTPConnection(*self.httpd.server_address, timeout=10)
        try:
            connection.request(method, path, body=payload, headers=fields)
            response = connection.getresponse()
            raw = response.read()
            answer = (json.loads(raw) if raw and response.getheader("Content-Type", "").startswith("application/json")
                      else None)
            return response.status, answer
        finally:
            connection.close()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def app():
    started = []

    def start(**owners):
        instance = AppServer(**owners)
        started.append(instance)
        return instance

    yield start
    for instance in started:
        instance.close()


def session_row(sid, *, engine="claude", generation=3, process="gone", close_requested_at=None):
    """Exactly the recorded facts `POST /api/claude/reconnect` reads from Room.session(S)."""
    return {"id": sid, "engine": engine, "generation": generation, "process": process,
            "close_requested_at": close_requested_at}


@pytest.fixture
def engine_store():
    """The App's own default engine store on this test's tmp_path, migrated, with one open row."""
    owner = Store.open()
    state_schema.ensure(owner)
    try:
        with owner.write("state") as tx:
            tx.execute("INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done) "
                       "VALUES (?, 'claude', 'primary', 0, 0, 0)", (CLOSE_SID,))
        yield owner
    finally:
        owner.close()


def stored_row(owner, sid):
    return dict(owner.read("SELECT * FROM sessions WHERE id = ?", (sid,))[0])


def test_missing_target_refused_400(app):
    mail = MailDouble()
    local = app(room=RoomDouble(), mail=mail)
    for body in ({"messageUuid": "k-1", "submitted": "hello"},
                 {"target": "", "messageUuid": "k-2", "submitted": "hello"},
                 {"target": "session:", "messageUuid": "k-3", "submitted": "hello"},
                 {"target": "role:nobody", "messageUuid": "k-4", "submitted": "hello"},
                 {"target": "role:primary", "submitted": "hello"}):
        status, reply = local.call("POST", "/api/send", body)
        assert status == 400, (body, status, reply)
        assert reply["status"] in ("missing_target", "invalid_target", "missing_message_uuid"), (body, reply)
    assert mail.calls == [], "nothing is inferred from a selected conversation"


def test_send_retry_same_key_returns_same_message(app):
    mail = MailDouble()
    local = app(room=RoomDouble(), mail=mail)
    body = {"target": "role:primary", "messageUuid": "uuid-retry-1", "submitted": "hello"}
    first_status, first = local.call("POST", "/api/send", body)
    second_status, second = local.call("POST", "/api/send", body)
    assert first_status == second_status == 200
    assert first["created"] is True and second["created"] is False
    assert first["message"] == second["message"]
    assert [call["key"] for call in mail.calls] == ["uuid-retry-1", "uuid-retry-1"]
    assert len(mail.rows) == 1


def test_uncertain_press_never_retried(app):
    mail = MailDouble(lose_first_reply=True)
    local = app(room=RoomDouble(), mail=mail)
    body = {"target": "role:primary", "messageUuid": "uuid-uncertain", "submitted": "hello"}
    status, reply = local.call("POST", "/api/send", body)
    assert status == 503 and reply.get("ok") is False
    assert len(mail.calls) == 1, "a lost reply leaves exactly one attempt: the App never retries a press"
    assert mail.calls[0]["key"] == "uuid-uncertain"
    status, reply = local.call("POST", "/api/send", body)
    assert status == 200 and reply["created"] is True
    assert [call["key"] for call in mail.calls] == ["uuid-uncertain", "uuid-uncertain"]


def test_send_to_a_gone_session_resumes_before_it_sends(app):
    room = RoomDouble({"cc-gone": session_row("cc-gone")})
    mail = MailDouble()
    local = app(room=room, mail=mail)
    status, reply = local.call("POST", "/api/send", {
        "target": "session:cc-gone", "messageUuid": "uuid-gone", "submitted": "hello"})
    assert (status, reply["status"]) == (503, "resume_producer_not_available")
    assert mail.calls == [], "a send waits for the admitted resume; it never sends into a gone process"


def test_close_press_uses_the_attested_core_act_or_its_own_name(app, engine_store):
    room = RoomDouble({
        "cc-closed": session_row("cc-closed", close_requested_at=99.0),
        CLOSE_SID: session_row(CLOSE_SID),
    })
    dan = app(room=room, access_verifier=verifier())
    status, reply = dan.call("POST", "/api/session/close", {"targetRef": "cc-closed"}, headers=dan_door())
    assert (status, reply["status"]) == (200, "already_closed")
    assert reply["session"]["close_requested_at"] == 99.0, "a closed row answers with its recorded close"

    status, reply = dan.call("POST", "/api/session/close", {"targetRef": CLOSE_SID}, headers=dan_door())
    assert status == 409 and reply["status"] in ("not_attested", "act_not_listed"), \
        "Unit 2's app:oc-manager-app actor row and this unit's attestation are the close act's producer"
    assert stored_row(engine_store, CLOSE_SID)["close_requested_at"] is None, "a refused close wrote nothing"

    loopback = app(room=room)
    status, reply = loopback.call("POST", "/api/session/close", {"targetRef": CLOSE_SID})
    assert (status, reply["status"]) == (403, "dan_door_required")


def test_reconnect_resumes_only_gone_unclosed_claude(app):
    rows = {
        "cc-gone": session_row("cc-gone"),
        "cc-alive": session_row("cc-alive", process="alive"),
        "cc-closed": session_row("cc-closed", close_requested_at=12.5),
        "cc-stale": session_row("cc-stale", generation=4),
        "ses-opencode": session_row("ses-opencode", engine="opencode"),
        "agy-gone": session_row("agy-gone", engine="antigravity"),
    }
    room = RoomDouble(rows)
    dan = app(room=room, access_verifier=verifier())

    def reconnect(sid, generation):
        return dan.call("POST", "/api/claude/reconnect",
                        {"targetRef": sid, "generation": generation}, headers=dan_door())

    status, reply = reconnect("cc-stale", 3)
    assert (status, reply["status"]) == (409, "stale_generation")
    status, reply = reconnect("cc-alive", 3)
    assert (status, reply["status"]) == (409, "process_alive"), "an alive process is never resumed twice"
    status, reply = reconnect("cc-closed", 3)
    assert (status, reply["status"]) == (409, "close_requested")
    status, reply = reconnect("ses-opencode", 3)
    assert (status, reply["status"]) == (409, "wrong_engine"), "Reconnect is Claude and Antigravity only"
    status, reply = reconnect("cc-gone", 3)
    assert (status, reply["status"]) == (503, "resume_producer_not_available"), \
        "Wave 18 Unit 2's oc_seat.resume_session is absent at this base; the named seam, never a guessed resume"
    status, reply = reconnect("agy-gone", 3)
    assert (status, reply["status"]) == (503, "resume_producer_not_available")

    loopback = app(room=room)
    status, reply = loopback.call("POST", "/api/claude/reconnect", {"targetRef": "cc-gone", "generation": 3})
    assert (status, reply["status"]) == (403, "dan_door_required")
    assert room.calls == [("session", sid) for sid in
                          ("cc-stale", "cc-alive", "cc-closed", "ses-opencode", "cc-gone", "agy-gone")], \
        "each press read its recorded row; the loopback press was refused a Dan door before any read"
