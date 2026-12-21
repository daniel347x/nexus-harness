"""The App's verified doors, write classes, and F4 device pairing transitions, over the real Handler and real HTTP.

Every request below reaches `server.Handler` itself. Pairing transitions run end-to-end against a
private `tmp_path` SQLite store (`state_schema` + `app_schema`), a `tmp_path` ownership TOML listing
`app:oc-manager-app`, and monkeypatched cgroup attestation (matching Unit 2 F4's exact test pattern).
No live store or home path is touched, and no module is faked.
"""
from __future__ import annotations

import hashlib
import http.client
from http.cookies import SimpleCookie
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

from engine import identity  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
import server  # noqa: E402  (the real Handler and its route table)

TEAM = "fixture-team.cloudflareaccess.com"
AUD = "fixture-aud-0123456789abcdef"
EMAIL = "dan@example.test"  # fixture only, never Dan's configuration
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "fixture-kid-1"
INIT_CGROUP_NS = "cgroup:[4026531835]"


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


def setup_attested_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Store:
    """Private tmp_path engine store with F4 app_pairings + X14 filler and attested app:oc-manager-app."""
    for var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    ns_link = tmp_path / "ns_oc-manager-app"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to(INIT_CGROUP_NS)
    cg = tmp_path / "cg_oc-manager-app"
    cg.write_text("0::/system.slice/oc-manager-app.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)

    cfg = tmp_path / "f4_ownership.toml"
    cfg.write_text(
        'message_key_families = []\n\n'
        '[[extension_fillers]]\n'
        'piece = "F4"\n'
        'factory = "engine.app.fillers:build_f4_fillers"\n'
        'interfaces = ["X14"]\n'
        'store_modules = []\n\n'
        '[[non_session_actors]]\n'
        'id = "app:oc-manager-app"\n'
        'kind = "app"\n'
        'unit = "oc-manager-app.service"\n'
        'acts = ["own_failure", "mail", "close", "seal", "reopen", "pause", "pairing", "new_manager", "resume"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = Store.open(create=True)
    state_schema.ensure(store)
    app_schema.ensure(store)
    return store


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


def _header(headers: dict, name: str) -> str | None:
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return v
    return None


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

    store = Store.open(create=True)
    state_schema.ensure(store)
    app_schema.ensure(store)
    try:
        local = app(store=store, room=room, mail=mail)
        status, reply, _ = local.call("POST", "/api/send", {
            "target": "role:primary", "messageUuid": "spoofed-2", "submitted": "hello",
            "original": "Dan's words", "reply_segments": [{"kind": "dan", "text": "Dan's words"}]},
            headers=SPOOFED_IDENTITY)
        assert status == 200
        sent = mail.calls[-1]
        assert sent["door"] == "loopback"
        assert sent["author_kind"] == "author_not_recorded"
        assert sent["original_text"] is None and sent["reply_segments_json"] is None
    finally:
        store.close()

    door_source = inspect.getsource(server.Handler._request_door)
    assert "Tailscale" not in door_source
    assert "Host" not in door_source and "Origin" not in door_source
    assert "_claude_origin" not in (PANE / "server.py").read_text()
    assert "Cf-Access-Authenticated-User-Email" not in (PANE / "server.py").read_text()


def test_loopback_cannot_press_consequential_routes(app):
    away_controls = {"/api/away/set", "/api/away/retry"}
    consequential = sorted(server.CLASS_A - {"/api/pairing/approve"} - away_controls)
    assert {"/api/session/close", "/api/note-writer", "/api/opencode/model", "/api/pairing/approve",
            "/api/pairing/revoke", "/api/program-seal", "/api/claude/control", "/api/claude/reconnect",
            "/api/launch-manager"} <= set(server.CLASS_A)
    local = app(room=RoomDouble())
    assert away_controls <= set(server.CLASS_A)
    for path in sorted(away_controls):
        status, reply, _ = local.call("POST", path, {})
        assert (status, reply["status"]) == (400, "schema"), (path, status, reply)
    for path in consequential:
        status, reply, _ = local.call("POST", path, {})
        assert (status, reply["status"]) == (403, "dan_door_required"), (path, status, reply)
    status, reply, _ = local.call("DELETE", "/api/session/close", {})
    assert (status, reply["status"]) == (403, "dan_door_required")
    status, reply, _ = local.call("GET", "/api/session/close")
    assert status == 403 and reply["status"] == "dan_door_required"


def test_pairing_approved_only_through_cloudflare_door(app, tmp_path, monkeypatch):
    store = setup_attested_app(tmp_path, monkeypatch)
    try:
        srv = app(store=store, access_verifier=verifier())
        # Step 1: request pairing from loopback with 9h deviceLabel key.
        status, req, _ = srv.call("POST", "/api/pairing/request", {"deviceLabel": "Dan Phone"})
        assert status == 200 and req["state"] == "requested" and req["code"] and req["id"]
        assert "code_sha256" not in req

        # Mint a paired door-2 cookie first on a separate pairing so we can verify door 2 cannot approve.
        s2, req2, _ = srv.call("POST", "/api/pairing/request", {"deviceLabel": "Desktop"})
        assert s2 == 200
        sa, _, _ = srv.call("POST", "/api/pairing/approve", {"code": req2["code"]}, headers=CF())
        assert sa == 200
        sf, _, f_headers = srv.call("POST", "/api/pairing/finish", {"code": req2["code"]})
        assert sf == 200
        cookie_hdr = _header(f_headers, "Set-Cookie")
        assert cookie_hdr is not None
        parsed = SimpleCookie()
        parsed.load(cookie_hdr)
        paired_cookie = f"{server.PAIRING_COOKIE}={parsed[server.PAIRING_COOKIE].value}"

        # Loopback and door-2 paired device must both be refused 403 cloudflare_access_required.
        for headers in ({}, {"Cookie": paired_cookie}):
            status, reply, _ = srv.call("POST", "/api/pairing/approve", {"code": req["code"]}, headers=headers)
            assert (status, reply["status"]) == (403, "cloudflare_access_required")

        # Only Cloudflare Access door 1 approves by typed code.
        status, reply, _ = srv.call("POST", "/api/pairing/approve", {"code": req["code"]}, headers=CF())
        assert status == 200 and reply["state"] == "approved"
        assert reply["approved_by"] == "cloudflare_access:" + EMAIL
        assert reply["id"] == req["id"]

        # Unknown code on Cloudflare Access refuses 404 pairing_code_unknown.
        status, reply, _ = srv.call("POST", "/api/pairing/approve", {"code": "UNKNOWN-CODE"}, headers=CF())
        assert (status, reply["status"]) == (404, "pairing_code_unknown")
    finally:
        store.close()


def test_store_holds_only_credential_hash(app, tmp_path, monkeypatch):
    store = setup_attested_app(tmp_path, monkeypatch)
    try:
        srv = app(store=store, access_verifier=verifier())
        st, req, _ = srv.call("POST", "/api/pairing/request", {"deviceLabel": "Dan iPad"})
        assert st == 200
        st, _, _ = srv.call("POST", "/api/pairing/approve", {"code": req["code"]}, headers=CF())
        assert st == 200

        # Finish hands raw credential ONCE solely in HttpOnly SameSite=Strict (Secure on HTTPS) cookie.
        st, fin, headers = srv.call("POST", "/api/pairing/finish", {"code": req["code"]},
                                    headers={"X-Forwarded-Proto": "https"})
        assert st == 200 and fin["state"] == "issued" and fin["credential_id"]
        assert "credential" not in fin and "cookie_value" not in fin and "credential_sha256" not in fin
        set_cookie = _header(headers, "Set-Cookie")
        assert set_cookie is not None
        assert "HttpOnly" in set_cookie and "SameSite=Strict" in set_cookie and "Secure" in set_cookie

        parsed = SimpleCookie()
        parsed.load(set_cookie)
        raw_cookie = parsed[server.PAIRING_COOKIE].value
        cred_id, sep, raw_secret = raw_cookie.partition(".")
        assert sep == "." and cred_id == fin["credential_id"] and raw_secret
        assert raw_secret not in json.dumps(fin)

        # Verify SQLite holds ONLY hashes, never the raw code or raw secret.
        row = dict(store.read("SELECT * FROM app_pairings WHERE id = ?", (req["id"],))[0])
        assert row["code_sha256"] == hashlib.sha256(req["code"].strip().upper().encode("utf-8")).hexdigest()
        assert row["credential_sha256"] == hashlib.sha256(raw_secret.encode("utf-8")).hexdigest()
        assert raw_secret not in json.dumps(row) and req["code"] not in json.dumps(row)

        # Valid paired cookie opens door 2.
        st, _, _ = srv.call("GET", "/api/pane-quiet", cookie=f"{server.PAIRING_COOKIE}={raw_cookie}")
        assert st == 200

        # Tampered secret refuses 403 pairing_invalid.
        st, reply, _ = srv.call("GET", "/api/pane-quiet", cookie=f"{server.PAIRING_COOKIE}={cred_id}.wrong-secret")
        assert (st, reply["status"]) == (403, "pairing_invalid")

        # A store holding plaintext instead of sha256 cannot satisfy constant-time hash verification.
        room = RoomDouble(pairings={
            "cred-plain": {"credential_id": "cred-plain", "state": "issued", "credential_sha256": raw_secret},
        })
        plaintext = app(room=room)
        st, reply, _ = plaintext.call("GET", "/api/pane-quiet",
                                      cookie=f"{server.PAIRING_COOKIE}=cred-plain.{raw_secret}")
        assert (st, reply["status"]) == (403, "pairing_invalid")
    finally:
        store.close()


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


def test_loopback_send_recorded_loopback_not_dan(app, tmp_path, monkeypatch):
    store = setup_attested_app(tmp_path, monkeypatch)
    try:
        local = app(store=store, access_verifier=verifier())
        status, reply, _ = local.call("POST", "/api/send", {
            "target": "role:primary", "messageUuid": "uuid-loopback", "submitted": "status?",
            "original": "Dan's words", "reply_segments": [{"kind": "dan", "text": "Dan's words"}]})
        assert status == 200 and reply["door"] == "loopback" and reply["created"] is True
        lb_msg = Room.over(store).message(reply["message"]["id"])["data"]
        assert lb_msg["door"] == "loopback"
        assert lb_msg["author_kind"] == "author_not_recorded"
        assert lb_msg["original_text"] is None and lb_msg["reply_segments_json"] is None

        status, reply, _ = local.call("POST", "/api/send", {
            "target": "role:inbox", "messageUuid": "uuid-dan", "submitted": "status?",
            "original": "Dan's words", "reply_segments": [{"kind": "dan", "text": "Dan's words"}],
            "delivery": "queue"}, headers=CF())
        assert status == 200 and reply["door"] == "cloudflare_access:" + EMAIL
        dan_msg = Room.over(store).message(reply["message"]["id"])["data"]
        assert dan_msg["door"] == "cloudflare_access:" + EMAIL
        assert dan_msg["author_kind"] == "dan_app"
        assert dan_msg["original_text"] == "Dan's words"
        assert json.loads(dan_msg["reply_segments_json"]) == [{"kind": "dan", "text": "Dan's words"}]
        assert dan_msg["delivery"] == "queue"
    finally:
        store.close()


def test_approve_only_by_typed_code_no_list(app, tmp_path, monkeypatch):
    store = setup_attested_app(tmp_path, monkeypatch)
    try:
        dan = app(store=store, access_verifier=verifier())
        status, reply, _ = dan.call("GET", "/api/pairing/requests", headers=CF())
        assert (status, reply["status"]) == (404, "not_found"), "no pending-request list exists to choose from"
        status, reply, _ = dan.call("POST", "/api/pairing/approve", {}, headers=CF())
        assert status == 400 and reply["status"] == "invalid_argument" and reply.get("ok") is False
        # Room.app_pairings forbids listing 'requested' rows (Desk D-447 no-picker invariant).
        ans = Room.over(store).app_pairings(states=("requested",))
        assert ans["ok"] is False and ans["error"]["code"] == "invalid_argument"
    finally:
        store.close()


def test_revoked_or_second_finish_refused(app, tmp_path, monkeypatch):
    store = setup_attested_app(tmp_path, monkeypatch)
    try:
        srv = app(store=store, access_verifier=verifier())
        st, req, _ = srv.call("POST", "/api/pairing/request", {"deviceLabel": "Phone Revoke"})
        assert st == 200
        st, _, _ = srv.call("POST", "/api/pairing/approve", {"code": req["code"]}, headers=CF())
        assert st == 200

        # First finish issues once with Set-Cookie; second finish refuses 409 pairing_already_issued with NO Set-Cookie.
        st, fin, first_headers = srv.call("POST", "/api/pairing/finish", {"code": req["code"]})
        assert st == 200 and _header(first_headers, "Set-Cookie") is not None
        parsed = SimpleCookie()
        parsed.load(_header(first_headers, "Set-Cookie"))
        cookie_val = f"{server.PAIRING_COOKIE}={parsed[server.PAIRING_COOKIE].value}"

        st, second, second_headers = srv.call("POST", "/api/pairing/finish", {"code": req["code"]})
        assert (st, second["status"]) == (409, "pairing_already_issued")
        assert _header(second_headers, "Set-Cookie") is None, "a credential is handed out once, never twice"

        # Revoke via Dan door using 9h {id} payload; second revoke is idempotent changed=False.
        st, rev1, _ = srv.call("POST", "/api/pairing/revoke", {"id": req["id"]}, headers=CF())
        assert st == 200 and rev1["state"] == "revoked" and rev1["changed"] is True
        st, rev2, _ = srv.call("POST", "/api/pairing/revoke", {"id": req["id"]}, headers=CF())
        assert st == 200 and rev2["state"] == "revoked" and rev2["changed"] is False

        # Revoked cookie is refused immediately on door 2.
        st, reply, _ = srv.call("GET", "/api/pane-quiet", cookie=cookie_val)
        assert (st, reply["status"]) == (403, "pairing_revoked"), "every door-2 check reads the row's state"

        # Revoking an approved-but-not-yet-finished pairing refuses Finish with 409 pairing_revoked and NO Set-Cookie.
        st, req2, _ = srv.call("POST", "/api/pairing/request", {"deviceLabel": "Revoked Before Finish"})
        assert st == 200
        st, _, _ = srv.call("POST", "/api/pairing/approve", {"code": req2["code"]}, headers=CF())
        assert st == 200
        st, _, _ = srv.call("POST", "/api/pairing/revoke", {"id": req2["id"]}, headers=CF())
        assert st == 200
        st, reply, hdrs = srv.call("POST", "/api/pairing/finish", {"code": req2["code"]})
        assert (st, reply["status"]) == (409, "pairing_revoked")
        assert _header(hdrs, "Set-Cookie") is None
    finally:
        store.close()
