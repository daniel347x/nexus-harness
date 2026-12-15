"""The App's verified doors and write classes, over the real Handler and real HTTP.

Every request below reaches `server.Handler` itself; only the owners it reads are test-named
injections (`room`, `access_verifier`, `mail`, `tokens`). No store is opened, no live path is
touched and no module is faked. The door is the whole point: a value its source does not prove
is never recorded, and a Class A or C press from `loopback` is refused `403 dan_door_required`
even when every header a proxy could set claims Dan.

The pairing store's own schema (Unit 2 `2f4`'s `app_pairings` and its compare-and-set
transitions) is absent at this base, so the store half of `test_store_holds_only_credential_hash`
is not exercised here; the door half is, and the transition seam answers its own named refusal.
"""
from __future__ import annotations

import hashlib
import http.client
from http.server import ThreadingHTTPServer
import inspect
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

import server  # noqa: E402  (the real Handler and its route table)

TEAM = "fixture-team.cloudflareaccess.com"
AUD = "fixture-aud-0123456789abcdef"
EMAIL = "dan@example.test"  # fixture only, never Dan's configuration
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "fixture-kid-1"


def jwks():
    """The team's published keys, as Cloudflare serves them."""
    return {"keys": [{**json.loads(RSAAlgorithm.to_jwk(KEY.public_key())), "kid": KID,
                      "alg": "RS256", "use": "sig"}]}


def access_token(email=EMAIL, **claims):
    """One locally signed RS256 Access token for the configured identity."""
    now = int(time.time())
    payload = {"aud": [AUD], "iss": "https://" + TEAM, "email": email, "iat": now, "nbf": now,
               "exp": now + 600, "type": "app", "sub": "fixture-user", **claims}
    return jwt.encode(payload, KEY, algorithm="RS256", headers={"kid": KID})


def verifier():
    """The real verifier, over the fixture's published keys and no network."""
    from cloudflare_access import AccessVerifier
    return AccessVerifier(TEAM, AUD, EMAIL, fetch=lambda url: jwks())


CF = lambda: {"Cf-Access-Jwt-Assertion": access_token()}  # noqa: E731  (one fresh token per request)


class RoomDouble:
    """The Room facade as the routes use it: exactly the rows the test recorded, every call kept."""

    def __init__(self, sessions=None, pairings=None):
        self.sessions = dict(sessions or {})
        self.pairings = dict(pairings or {})
        self.calls = []

    def session(self, sid):
        self.calls.append(("session", sid))
        row = self.sessions.get(sid)
        if row is None:
            return {"ok": False, "error": {"code": "not_found"}}
        return {"ok": True, "data": dict(row)}

    def app_pairing_by_credential(self, credential_id):
        self.calls.append(("app_pairing_by_credential", credential_id))
        row = self.pairings.get(credential_id)
        if row is None:
            return {"ok": False, "error": {"code": "not_found"}}
        return {"ok": True, "data": dict(row)}


class MailDouble:
    """The Mail owner's documented keyed insert: one row per key, `created` false on a retry."""

    def __init__(self):
        self.calls = []
        self.rows = {}

    def send(self, **fields):
        self.calls.append(fields)
        key = fields["key"]
        created = key not in self.rows
        if created:
            self.rows[key] = {"id": len(self.rows) + 1, "key": key, "to": fields["to"],
                              "body": fields["body"], "door": fields["door"],
                              "delivery": fields["delivery"]}
        return dict(self.rows[key]), created


class TokensDouble:
    """The tokens owner: answers one read body and keeps each request."""

    def __init__(self):
        self.calls = []

    def answer(self, args):
        self.calls.append(args)
        return 200, {"schemaVersion": 1, "tokens": [], "echo": args}


class AppServer:
    """The real Handler over real HTTP on loopback, with only its owners injected."""

    def __init__(self, handler=server.Handler, **owners):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        for name, owner in owners.items():
            setattr(self.httpd, name, owner)
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()

    def call(self, method, path, body=None, headers=None, cookie=None):
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        fields = {"Content-Type": "application/json"} if payload is not None else {}
        if cookie is not None:
            fields["Cookie"] = cookie
        fields.update(headers or {})
        connection = http.client.HTTPConnection(*self.httpd.server_address, timeout=10)
        try:
            connection.request(method, path, body=payload, headers=fields)
            response = connection.getresponse()
            raw = response.read()
            answer = (json.loads(raw) if raw and response.getheader("Content-Type", "").startswith("application/json")
                      else None)
            return response.status, answer, dict(response.getheaders())
        finally:
            connection.close()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class RemotePeerHandler(server.Handler):
    """The same Handler the phone reaches; its peer address is not loopback."""

    @property
    def client_address(self):
        return ("198.51.100.7", 51234)

    @client_address.setter
    def client_address(self, value):
        pass


@pytest.fixture
def app():
    started = []

    def start(handler=server.Handler, **owners):
        instance = AppServer(handler, **owners)
        started.append(instance)
        return instance

    yield start
    for instance in started:
        instance.close()


SPOOFED_IDENTITY = {
    "Tailscale-User-Login": "dan@example.test",
    "Cf-Access-Authenticated-User-Email": "dan@example.test",
    "Host": "app.example.test",
    "Origin": "https://app.example.test",
}


def test_tailscale_and_host_headers_never_admit_or_record(app):
    room, mail = RoomDouble(), MailDouble()
    remote = app(handler=RemotePeerHandler, room=room, mail=mail)
    status, reply, _ = remote.call("GET", "/api/pane-quiet", headers=SPOOFED_IDENTITY)
    assert (status, reply["status"]) == (403, "verified_door_required")
    status, reply, _ = remote.call("POST", "/api/send", {
        "target": "role:primary", "messageUuid": "spoofed-1", "submitted": "hello"},
        headers=SPOOFED_IDENTITY)
    assert (status, reply["status"]) == (403, "verified_door_required")
    assert mail.calls == []

    local = app(room=room, mail=mail)
    status, reply, _ = local.call("POST", "/api/send", {
        "target": "role:primary", "messageUuid": "spoofed-2", "submitted": "hello",
        "original": "Dan's words", "reply_segments": [{"text": "Dan's words"}]},
        headers=SPOOFED_IDENTITY)
    assert status == 200
    sent = mail.calls[-1]
    assert sent["door"] == "loopback"
    assert sent["author_kind"] == "author_not_recorded"
    assert sent["original_text"] is None and sent["reply_segments_json"] is None

    door_source = inspect.getsource(server.Handler._request_door)
    assert "Tailscale" not in door_source
    assert "Host" not in door_source and "Origin" not in door_source
    assert "_claude_origin" not in (PANE / "server.py").read_text()
    assert "Cf-Access-Authenticated-User-Email" not in (PANE / "server.py").read_text()


def test_loopback_cannot_press_consequential_routes(app):
    consequential = sorted(server.CLASS_A - {"/api/pairing/approve"})
    assert {"/api/session/close", "/api/note-writer", "/api/opencode/model", "/api/pairing/approve",
            "/api/pairing/revoke", "/api/program-seal", "/api/claude/control", "/api/claude/reconnect",
            "/api/launch-manager"} <= set(server.CLASS_A)
    local = app(room=RoomDouble())
    for path in consequential:
        status, reply, _ = local.call("POST", path, {})
        assert (status, reply["status"]) == (403, "dan_door_required"), (path, status, reply)
    status, reply, _ = local.call("DELETE", "/api/session/close", {})
    assert (status, reply["status"]) == (403, "dan_door_required")
    status, reply, _ = local.call("GET", "/api/session/close")
    assert status == 403 and reply["status"] == "dan_door_required"


def test_pairing_approved_only_through_cloudflare_door(app):
    secret = "device-secret-approve"
    room = RoomDouble(pairings={"cred-approve": {
        "credential_id": "cred-approve", "state": "issued",
        "credential_sha256": hashlib.sha256(secret.encode("utf-8")).hexdigest()}})
    cookie = {"Cookie": server.PAIRING_COOKIE + "=cred-approve." + secret}
    for caller, headers in ((app(room=room), {}), (app(room=room), cookie)):
        status, reply, _ = caller.call("POST", "/api/pairing/approve", {"code": "481920"}, headers=headers)
        assert (status, reply["status"]) == (403, "cloudflare_access_required")
    dan = app(room=room, access_verifier=verifier())
    status, reply, _ = dan.call("POST", "/api/pairing/approve", {"code": "481920"}, headers=CF())
    # Unit 2 (2f4) owns the app_pairings transition adapter; this base answers its own name.
    assert reply["status"].startswith("pairing_") and reply.get("ok") is not True


def test_store_holds_only_credential_hash(app):
    secret = "device-secret-hash"
    digest = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    assert digest != secret
    room = RoomDouble(pairings={
        "cred-hash": {"credential_id": "cred-hash", "state": "issued", "credential_sha256": digest},
        "cred-plain": {"credential_id": "cred-plain", "state": "issued", "credential_sha256": secret},
    })
    accepted = app(room=room)
    status, _, _ = accepted.call("GET", "/api/pane-quiet",
                                 cookie=server.PAIRING_COOKIE + "=cred-hash." + secret)
    assert status == 200
    assert [call for call in room.calls if call[0] == "app_pairing_by_credential"] == [
        ("app_pairing_by_credential", "cred-hash")]
    assert all(secret not in str(call) for call in room.calls), "the door never hands the secret to a reader"
    plaintext = app(room=room)
    status, reply, _ = plaintext.call("GET", "/api/pane-quiet",
                                      cookie=server.PAIRING_COOKIE + "=cred-plain." + secret)
    assert (status, reply["status"]) == (403, "pairing_invalid"), "a store holding the secret cannot satisfy the check"


def test_every_write_route_has_a_class(app):
    for path in server.CLASS_A:
        assert server.write_class(path) == "A"
    for path in server.CLASS_C:
        assert server.write_class(path) == "C"
    for path in server.CLASS_D:
        assert server.write_class(path) == "D"
    for path in server.CLASS_E:
        assert server.write_class(path) == "E"
    for path in server.CLASS_G:
        assert server.write_class(path) == "G"
    assert server.write_class("/api/send") == "B"
    assert server.write_class("/api/marks/stars") == "C"
    assert all(server.write_class(path) is not None for path in server.MUTATION_PATHS)
    assert "/api/pane-activity" not in server.MUTATION_PATHS
    assert server.write_class("/api/pane-activity") is None and server.write_class("/api/cards") is None

    local = app(room=RoomDouble())
    status, reply, _ = local.call("POST", "/api/pane-activity", {"path": "x"})
    assert (status, reply["status"]) == (404, "not_found"), "an unclassified write is not a route"

    tokens = TokensDouble()
    status, reply, _ = app(tokens=tokens).call("POST", "/api/tokens", {})
    assert status == 200 and tokens.calls == [{}], "Class E is a read any door may send"


def test_loopback_send_recorded_loopback_not_dan(app):
    mail = MailDouble()
    local = app(room=RoomDouble(), mail=mail)
    status, reply, _ = local.call("POST", "/api/send", {
        "target": "role:primary", "messageUuid": "uuid-loopback", "submitted": "status?",
        "original": "Dan's words", "reply_segments": [{"text": "Dan's words"}]})
    assert status == 200 and reply["door"] == "loopback" and reply["created"] is True
    sent = mail.calls[-1]
    assert sent["door"] == "loopback"
    assert sent["author_kind"] == "author_not_recorded"
    assert sent["original_text"] is None and sent["reply_segments_json"] is None

    dan = app(room=RoomDouble(), mail=mail, access_verifier=verifier())
    status, reply, _ = dan.call("POST", "/api/send", {
        "target": "role:inbox", "messageUuid": "uuid-dan", "submitted": "status?",
        "original": "Dan's words", "reply_segments": [{"text": "Dan's words"}],
        "delivery": "queue"}, headers=CF())
    assert status == 200 and reply["door"] == "cloudflare_access:" + EMAIL
    sent = mail.calls[-1]
    assert sent["door"] == "cloudflare_access:" + EMAIL
    assert sent["author_kind"] == "dan_app"
    assert sent["original_text"] == "Dan's words"
    assert json.loads(sent["reply_segments_json"]) == [{"text": "Dan's words"}]
    assert sent["delivery"] == "queue"


def test_approve_only_by_typed_code_no_list(app):
    dan = app(room=RoomDouble(), access_verifier=verifier())
    status, reply, _ = dan.call("GET", "/api/pairing/requests", headers=CF())
    assert (status, reply["status"]) == (404, "not_found"), "no pending-request list exists to choose from"
    status, reply, _ = dan.call("POST", "/api/pairing/approve", {}, headers=CF())
    assert isinstance(reply, dict) and not isinstance(reply, list)
    assert reply.get("ok") is not True, "a press without the device's typed code never approves"
    assert reply["status"].startswith("pairing_")


def test_revoked_or_second_finish_refused(app):
    secret = "device-secret-revoked"
    room = RoomDouble(pairings={"cred-revoked": {
        "credential_id": "cred-revoked", "state": "revoked",
        "credential_sha256": hashlib.sha256(secret.encode("utf-8")).hexdigest()}})
    revoked = app(room=room)
    status, reply, _ = revoked.call("GET", "/api/pane-quiet",
                                    cookie=server.PAIRING_COOKIE + "=cred-revoked." + secret)
    assert (status, reply["status"]) == (403, "pairing_revoked"), "every door-2 check reads the row's state"

    finishing = app(room=RoomDouble())
    for _ in range(2):
        status, reply, headers = finishing.call("POST", "/api/pairing/finish", {"code": "one-time-code"})
        assert reply["status"].startswith("pairing_") and reply.get("ok") is not True
        assert "set-cookie" not in {name.lower() for name in headers}, "a credential is handed out once, never twice"
