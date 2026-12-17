"""The OpenCode model switch: two transactions, the requested model recorded, the HTTP call outside the lock.

Tx1 validates the recorded OpenCode row and clears `requested_*`; the engine's own
`POST /api/session/<id>/model` then runs with no SQLite write lock held; Tx2 writes the requested
model only on a 2xx answer. The store is a private `tmp_path` engine store, the engine call is a
test-named double standing in for OpenCode's HTTP API, and the requests reach the real Handler.
`model` stays NULL: it is OpenCode's own engine-confirmed field, never the App's claim.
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

from engine.app import schema as app_schema  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store, patience  # noqa: E402
import server  # noqa: E402  (the real Handler and its route table)

SID = "ses_12345678"
REQUESTED = "anthropic/claude-sonnet-4"
TEAM = "fixture-team.cloudflareaccess.com"
AUD = "fixture-aud-0123456789abcdef"
EMAIL = "dan@example.test"  # fixture only, never Dan's configuration
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "fixture-kid-1"


def access_token():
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


@pytest.fixture
def store():
    """One private migrated engine store at the App's own default path, with the rows this switch needs.

    `conftest._private_engine_store` points OC_ENGINE_DIR at this test's tmp_path, so the route's
    own `Store.open()` finds exactly this store and never a live one.
    """
    owner = Store.open(create=True)
    state_schema.ensure(owner)
    app_schema.ensure(owner)
    try:
        with owner.write("state") as tx:
            tx.execute("INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done) "
                       "VALUES (?, 'opencode', 'primary', 0, 0, 0)", (SID,))
            tx.execute("INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done) "
                       "VALUES ('cc-01234567-89ab-cdef-0123-456789abcdef', 'claude', 'primary', 0, 0, 0)")
            tx.execute("UPDATE sessions SET requested_model = 'previous-model' WHERE id = ?", (SID,))
        yield owner
    finally:
        owner.close()


def row(store_owner, sid=SID):
    return dict(store_owner.read("SELECT * FROM sessions WHERE id = ?", (sid,))[0])


def test_switch_records_the_requested_model_after_the_engine_answers(store, app, monkeypatch):
    seen = []
    probe = {}

    def fake_opencode_json(method, path, body=None):
        seen.append((method, path, body))
        assert row(store)["requested_model"] is None, "Tx1 cleared the requested model before the engine call"
        with patience(0.2):
            other = Store.open(store.path)
            try:
                with other.write("state") as tx:
                    tx.execute("UPDATE sessions SET requested_model = 'probe-model' WHERE id = ?", (SID,))
            finally:
                other.close()
        probe["write"] = True
        return {"engine": "opencode", "model": REQUESTED}

    monkeypatch.setattr(server, "opencode_json", fake_opencode_json)
    dan = app(access_verifier=verifier())
    status, reply = dan.call("POST", "/api/opencode/model",
                             {"targetRef": SID, "model": REQUESTED}, headers=dan_door())
    assert status == 200
    assert seen == [("POST", "/api/session/" + SID + "/model", {"model": REQUESTED})]
    assert probe == {"write": True}, "another writer committed while the engine call was in flight"
    assert reply["result"] == {"engine": "opencode", "model": REQUESTED}
    stored = row(store)
    assert stored["requested_model"] == REQUESTED, "Tx2 records the model Dan asked for"
    assert stored["requested_ladder"] is None and stored["requested_rung"] is None
    assert stored["model"] is None, "the engine-confirmed field stays OpenCode's alone"


def test_a_failed_engine_call_leaves_the_requested_model_null_once(store, app, monkeypatch):
    calls = []

    def failing(method, path, body=None):
        calls.append((method, path, body))
        raise RuntimeError("opencode_unreachable")

    monkeypatch.setattr(server, "opencode_json", failing)
    dan = app(access_verifier=verifier())
    status, reply = dan.call("POST", "/api/opencode/model",
                             {"targetRef": SID, "model": REQUESTED}, headers=dan_door())
    assert status == 503 and reply.get("ok") is False
    assert reply["error"].startswith("RuntimeError")
    assert len(calls) == 1, "one attempt per press; a lost reply is never retried by the App"
    assert row(store)["requested_model"] is None, "Tx2 leaves the requested model NULL on a failure"


def test_every_refusal_happens_before_the_engine_call(store, app, monkeypatch):
    calls = []

    def record(method, path, body=None):
        calls.append((method, path, body))
        return {"ok": True}

    monkeypatch.setattr(server, "opencode_json", record)
    dan = app(access_verifier=verifier())
    status, reply = dan.call("POST", "/api/opencode/model",
                             {"targetRef": "ses_missing", "model": REQUESTED}, headers=dan_door())
    assert (status, reply["status"]) == (404, "no_session_row")
    status, reply = dan.call("POST", "/api/opencode/model",
                             {"targetRef": "cc-01234567-89ab-cdef-0123-456789abcdef", "model": REQUESTED},
                             headers=dan_door())
    assert (status, reply["status"]) == (400, "invalid_argument")

    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET close_requested_at = 1.0, requested_model = 'previous-model' "
                   "WHERE id = ?", (SID,))
    status, reply = dan.call("POST", "/api/opencode/model",
                             {"targetRef": SID, "model": REQUESTED}, headers=dan_door())
    assert (status, reply["status"]) == (409, "close_requested")
    assert row(store)["requested_model"] == "previous-model", "a refused Tx1 changed nothing"
    assert calls == [], "no refusal reaches OpenCode"

    loopback = app(access_verifier=verifier())
    status, reply = loopback.call("POST", "/api/opencode/model", {"targetRef": SID, "model": REQUESTED})
    assert (status, reply["status"]) == (403, "dan_door_required")
    assert calls == []
