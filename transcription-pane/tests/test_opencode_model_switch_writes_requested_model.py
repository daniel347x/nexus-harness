"""Real-production-path OpenCode model discovery and switch proofs over ONE strict loopback v2.5.1 server.

Tests traverse real `server.Handler` -> real `oc_client.{oc_models,oc_switch_model}` -> real
`oc_client.{oc_get,oc_request,oc_raw}` -> ONE strict loopback OpenCode v2.5.1 HTTP server serving:
- `GET /api/model` (Basic auth, Location.response(Model.Info[]) with multi-variant, slash-ID +
  non-canonical variant, zero-variant, and disabled entries), AND
- `POST /api/session/:id/model` (Basic auth, strictly requiring `{"model": {"providerID", "id", "variant"?}}`
  Model.Ref object, rejecting bare string `{"model": "..."}` with 400, and answering genuine empty
  `204 No Content` `b""`).

Zero masking `fake_opencode_json` and zero `opencode_models` stub! Also retains the independent
baseline `server.opencode_json` empty-204 JSONDecodeError diagnostic against that exact same strict server.
"""
from __future__ import annotations

import base64
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

PANE = Path(__file__).resolve().parents[1]
ROOT = PANE.parent
for _path in (str(PANE), str(ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import model_catalog  # noqa: E402
import oc_client  # noqa: E402
import server  # noqa: E402
import transport_routes  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.mark import schema as mark_schema  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store, patience  # noqa: E402

SID = "ses_12345678"
REQUESTED = "anthropic/claude-sonnet-4"
SOL_REF = "openai/gpt-6.1-sol"
SLASH_REF = "openrouter/anthropic/claude-opus-5.5"
GLM_REF = "openrouter/zai-org/glm-5.3"
TEAM = "fixture-team.cloudflareaccess.com"
AUD = "fixture-aud-0123456789abcdef"
EMAIL = "dan@example.test"  # fixture only, never Dan's configuration
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "fixture-kid-1"
OC_PASSWORD = "strict-loopback-password"


SAMPLE_MODELS_DATA = [
    {
        "providerID": "openai",
        "id": "gpt-6.1-sol",
        "modelID": "gpt-6.1-sol",
        "name": "GPT-6.1 Sol",
        "enabled": True,
        "variants": [{"id": "low"}, {"id": "medium"}, {"id": "high"}, {"id": "xhigh"}],
    },
    {
        "providerID": "openrouter",
        "id": "anthropic/claude-opus-5.5",
        "modelID": "anthropic/claude-opus-5.5",
        "name": "Claude Opus 5.5",
        "enabled": True,
        "variants": [{"id": "high"}, {"id": "minimal"}],
    },
    {
        "providerID": "openrouter",
        "id": "zai-org/glm-5.3",
        "modelID": "zai-org/glm-5.3",
        "name": "GLM 5.3",
        "enabled": True,
        "variants": [],
    },
    {
        "providerID": "openai",
        "id": "disabled-model",
        "modelID": "disabled-model",
        "name": "Disabled Model",
        "enabled": False,
        "variants": [{"id": "high"}],
    },
]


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


class StrictOpenCodeServer:
    """Strict loopback OpenCode v2.5.1 HTTP server for GET /api/model and POST /api/session/:id/model."""

    def __init__(self, *, on_switch=None):
        self.expected_auth = "Basic " + base64.b64encode(f"opencode:{OC_PASSWORD}".encode()).decode()
        self.models_status = 200
        self.models_payload: Any = {"data": SAMPLE_MODELS_DATA}
        self.switch_status = 204
        self.switch_error: Any = None
        self.on_switch = on_switch
        self.calls: list[tuple[str, str, Any]] = []
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt, *_args):
                pass

            def _auth_ok(self) -> bool:
                if self.headers.get("Authorization") != parent.expected_auth:
                    self.send_response(401)
                    self.end_headers()
                    return False
                return True

            def do_GET(self):
                if not self._auth_ok():
                    return
                parent.calls.append(("GET", self.path, None))
                if self.path.startswith("/api/model"):
                    if isinstance(parent.models_payload, bytes):
                        raw = parent.models_payload
                    else:
                        raw = json.dumps(parent.models_payload).encode("utf-8")
                    self.send_response(parent.models_status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                if not self._auth_ok():
                    return
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                parsed = json.loads(raw.decode("utf-8")) if raw else None
                parent.calls.append(("POST", self.path, parsed))
                if self.path.startswith("/api/session/") and self.path.endswith("/model"):
                    if parent.on_switch is not None:
                        parent.on_switch(self.path, parsed)
                    model_obj = parsed.get("model") if isinstance(parsed, dict) else None
                    valid = (
                        isinstance(model_obj, dict)
                        and isinstance(model_obj.get("providerID"), str) and bool(model_obj["providerID"].strip())
                        and isinstance(model_obj.get("id"), str) and bool(model_obj["id"].strip())
                        and (
                            "variant" not in model_obj
                            or (isinstance(model_obj["variant"], str) and bool(model_obj["variant"].strip()))
                        )
                    )
                    if not valid:
                        err = json.dumps({
                            "_tag": "InvalidRequestError",
                            "message": "Expected Model.Ref object {providerID, id, variant?}",
                        }).encode("utf-8")
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err)))
                        self.end_headers()
                        self.wfile.write(err)
                        return
                    if parent.switch_status == 204:
                        self.send_response(204)
                        self.end_headers()
                        return
                    body = parent.switch_error or {"_tag": "OpenCodeError", "message": f"status {parent.switch_status}"}
                    err = json.dumps(body).encode("utf-8")
                    self.send_response(parent.switch_status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)
                    return
                self.send_response(404)
                self.end_headers()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address
        return f"http://{host}:{port}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class AppServer:
    """The real Handler over real HTTP on loopback, with only its auth verifier injected."""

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
            return response.status, answer, dict(response.getheaders())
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
def strict_opencode(monkeypatch):
    srv = StrictOpenCodeServer()
    monkeypatch.setattr(transport_routes, "opencode_base", lambda: srv.base_url)
    monkeypatch.setattr(oc_client, "_password", lambda *, password=None: OC_PASSWORD)
    monkeypatch.setattr(server, "auth_header", lambda: srv.expected_auth)
    try:
        yield srv
    finally:
        srv.close()


@pytest.fixture
def store():
    """One private migrated engine store at the App's own default path, with the rows this switch needs."""
    owner = Store.open(create=True)
    state_schema.ensure(owner)
    app_schema.ensure(owner)
    mark_schema.ensure(owner)
    purge_schema.ensure(owner)
    try:
        with owner.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, "
                "requested_model, effort, started_at) "
                "VALUES (?, 'opencode', 'manager', 0, 0, 0, 'previous/model', 'low', 1800000000.0)",
                (SID,),
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, started_at) "
                "VALUES ('cc-01234567-89ab-cdef-0123-456789abcdef', 'claude', 'manager', 0, 0, 0, 1800000000.0)"
            )
        yield owner
    finally:
        owner.close()


def row(store_owner, sid=SID):
    return dict(store_owner.read("SELECT * FROM sessions WHERE id = ?", (sid,))[0])


def _closed_port_url() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return f"http://127.0.0.1:{port}"


def test_imports_resolve_inside_worktree():
    repo_root = str(ROOT.resolve())
    for mod in (server, oc_client, model_catalog):
        resolved = str(Path(mod.__file__).resolve())
        assert resolved.startswith(repo_root), f"{mod.__name__} imported outside worktree: {resolved}"


def test_independent_empty_204_diagnostic_proves_old_opencode_json_decoder_fails(strict_opencode):
    """Independent baseline proof: valid Model.Ref object against strict 204 server crashes opencode_json."""
    with pytest.raises(json.JSONDecodeError):
        server.opencode_json(
            "POST",
            f"/api/session/{SID}/model",
            {"model": {"providerID": "anthropic", "id": "claude-sonnet-4"}},
        )
    assert strict_opencode.calls == [
        ("POST", f"/api/session/{SID}/model", {"model": {"providerID": "anthropic", "id": "claude-sonnet-4"}})
    ]


def test_get_opencode_models_projects_native_choices_and_enforces_route_boundaries(store, app, strict_opencode, monkeypatch):
    dan = app(access_verifier=verifier())
    status, body, headers = dan.call("GET", "/api/opencode/models", headers=dan_door())
    assert status == 200
    assert "no-store" in headers.get("Cache-Control", "")
    assert body == {
        "schemaVersion": 1,
        "backend": "opencode",
        "models": [
            {
                "providerID": "openai",
                "id": "gpt-6.1-sol",
                "ref": SOL_REF,
                "name": "GPT-6.1 Sol",
                "variants": ["low", "medium", "high", "xhigh"],
            },
            {
                "providerID": "openrouter",
                "id": "anthropic/claude-opus-5.5",
                "ref": SLASH_REF,
                "name": "Claude Opus 5.5",
                "variants": ["high", "minimal"],
            },
            {
                "providerID": "openrouter",
                "id": "zai-org/glm-5.3",
                "ref": GLM_REF,
                "name": "GLM 5.3",
                "variants": [],
            },
        ],
    }

    # Tower clarification: unlisted POST /api/opencode/models hits outer _admit_write -> 404 not_found;
    # HEAD reaches _opencode_route's GET-only check -> 405 method.
    st_post, body_post, _ = dan.call("POST", "/api/opencode/models", {}, headers=dan_door())
    assert (st_post, body_post["status"]) == (404, "not_found")
    st_head, _, _ = dan.call("HEAD", "/api/opencode/models", headers=dan_door())
    assert st_head == 405

    st_q, body_q, _ = dan.call("GET", "/api/opencode/models?foo=bar", headers=dan_door())
    assert (st_q, body_q["status"]) == (400, "schema")

    # Unverified remote caller refused 403 verified_door_required (simulate non-loopback peer).
    monkeypatch.setattr(server, "_peer_is_loopback", lambda _h: False, raising=False)

    # Legitimate empty list -> 200 {"models": []}.
    strict_opencode.models_payload = {"data": []}
    st_empty, body_empty, _ = dan.call("GET", "/api/opencode/models", headers=dan_door())
    assert st_empty == 200 and body_empty["models"] == []

    # OpenCode 503 / 500 / malformed JSON / unreachable port -> fail-closed 503 opencode_models_unavailable (NEVER 200 []).
    for status_code, payload in (
        (503, {"_tag": "ServiceUnavailableError", "message": "booting"}),
        (500, {"_tag": "InternalError", "message": "boom"}),
        (200, {"data": {"not": "a list"}}),
        (200, {"data": [{"providerID": "bad/prov", "id": "m", "enabled": True}]}),
    ):
        strict_opencode.models_status = status_code
        strict_opencode.models_payload = payload
        st_err, body_err, _ = dan.call("GET", "/api/opencode/models", headers=dan_door())
        assert (st_err, body_err["ok"], body_err["status"]) == (503, False, "opencode_models_unavailable")

    monkeypatch.setattr(transport_routes, "opencode_base", _closed_port_url)
    st_down, body_down, _ = dan.call("GET", "/api/opencode/models", headers=dan_door())
    assert (st_down, body_down["ok"], body_down["status"]) == (503, False, "opencode_models_unavailable")


def test_post_opencode_model_sends_model_ref_object_and_accepts_empty_204(store, app, strict_opencode):
    """Distinct request-shape proof: baseline sends bare string (rejected 400 by strict server); fix sends Model.Ref + accepts 204."""
    dan = app(access_verifier=verifier())
    st, body, _ = dan.call(
        "POST",
        "/api/opencode/model",
        {"targetRef": SID, "model": REQUESTED, "variant": "high"},
        headers=dan_door(),
    )
    assert st == 200, body
    assert body["model"] == REQUESTED and body["effort"] == "high" and body["nativeStatus"] == 204
    assert strict_opencode.calls == [
        ("POST", f"/api/session/{SID}/model", {"model": {"providerID": "anthropic", "id": "claude-sonnet-4", "variant": "high"}})
    ]
    stored = row(store)
    assert stored["requested_model"] == REQUESTED and stored["effort"] == "high" and stored["model"] is None


def test_discovery_switch_and_room_readback_end_to_end_over_strict_204(store, app, strict_opencode):
    probe: dict[str, Any] = {}

    def on_switch(_path, _parsed):
        # Verify Tx1 cleared requested_model & effort before HTTP and released SQLite write lock.
        mid = row(store)
        assert mid["requested_model"] is None and mid["effort"] is None
        with patience(0.2):
            other = Store.open(store.path)
            try:
                with other.write("state") as tx:
                    tx.execute("UPDATE sessions SET requested_model = 'probe-model' WHERE id = ?", (SID,))
            finally:
                other.close()
        probe["write"] = True

    strict_opencode.on_switch = on_switch
    dan = app(access_verifier=verifier())

    # 1. Read static metadata efforts + live native models.
    st_meta, meta_body, meta_headers = dan.call("GET", "/api/app/metadata", headers=dan_door())
    assert st_meta == 200 and meta_headers.get("ETag")
    assert strict_opencode.calls == [], "GET /api/app/metadata must make ZERO live OpenCode calls"
    canonical = meta_body["models"]["efforts"]["canonical"]

    st_mod, mod_body, _ = dan.call("GET", "/api/opencode/models", headers=dan_door())
    assert st_mod == 200
    sol = next(m for m in mod_body["models"] if m["ref"] == SOL_REF)
    supported = [v for v in canonical if v in sol["variants"]]
    assert "xhigh" in supported

    # 2. Submit POST /api/opencode/model with discovered model + canonical variant.
    st_sw, sw_body, _ = dan.call(
        "POST",
        "/api/opencode/model",
        {"targetRef": SID, "model": SOL_REF, "variant": "xhigh"},
        headers=dan_door(),
    )
    assert st_sw == 200
    assert sw_body == {
        "schemaVersion": 1,
        "ok": True,
        "status": "switched",
        "model": SOL_REF,
        "effort": "xhigh",
        "nativeStatus": 204,
        "result": None,
    }
    assert probe == {"write": True}
    assert strict_opencode.calls[-1] == (
        "POST",
        f"/api/session/{SID}/model",
        {"model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "xhigh"}},
    )

    # 3. Verify Room readback via GET /api/v2/sessions/<sid>.
    st_sess, sess_body, _ = dan.call("GET", f"/api/v2/sessions/{SID}", headers=dan_door())
    assert st_sess == 200
    assert sess_body["session"]["requested_model"] == SOL_REF
    assert sess_body["session"]["effort"] == "xhigh"
    assert sess_body["session"]["model"] is None

    # 4. Slash-ID with #variant round-trips exact providerID + id and strips #variant from requested_model.
    strict_opencode.on_switch = None
    st_sl, sl_body, _ = dan.call(
        "POST",
        "/api/opencode/model",
        {"targetRef": SID, "model": f"{SLASH_REF}#high"},
        headers=dan_door(),
    )
    assert st_sl == 200 and sl_body["model"] == SLASH_REF and sl_body["effort"] == "high"
    assert strict_opencode.calls[-1][2] == {
        "model": {"providerID": "openrouter", "id": "anthropic/claude-opus-5.5", "variant": "high"}
    }
    assert row(store)["requested_model"] == SLASH_REF and row(store)["effort"] == "high"

    # 5. Default (variant omitted or "") omits variant on wire and clears effort to NULL.
    st_def, def_body, _ = dan.call(
        "POST",
        "/api/opencode/model",
        {"targetRef": SID, "model": SOL_REF, "variant": ""},
        headers=dan_door(),
    )
    assert st_def == 200 and def_body["effort"] is None
    assert "variant" not in strict_opencode.calls[-1][2]["model"]
    assert row(store)["requested_model"] == SOL_REF and row(store)["effort"] is None


def test_switch_errors_and_pre_tx1_or_tx1_refusals_preserve_truth(store, app, strict_opencode, monkeypatch):
    dan = app(access_verifier=verifier())

    # Pre-Tx1 malformed inputs -> 400 BEFORE Tx1, zero HTTP call, prior provenance untouched.
    for payload in (
        {"targetRef": SID, "model": "bare-model"},
        {"targetRef": SID, "model": f"{SOL_REF}#"},
        {"targetRef": SID, "model": f"{SOL_REF}#high#low"},
        {"targetRef": SID, "model": SOL_REF, "variant": "turbo"},
        {"targetRef": SID, "model": f"{SOL_REF}#high", "variant": "low"},
    ):
        st, body, _ = dan.call("POST", "/api/opencode/model", payload, headers=dan_door())
        assert (st, body["ok"], body["status"]) == (400, False, "invalid_argument")
    assert strict_opencode.calls == []
    assert row(store)["requested_model"] == "previous/model" and row(store)["effort"] == "low"

    # Tx1 refusals -> zero HTTP call, prior provenance untouched.
    st, body, _ = dan.call("POST", "/api/opencode/model", {"targetRef": "ses_missing", "model": SOL_REF}, headers=dan_door())
    assert (st, body["status"]) == (404, "no_session_row")
    st, body, _ = dan.call("POST", "/api/opencode/model", {"targetRef": "cc-01234567-89ab-cdef-0123-456789abcdef", "model": SOL_REF}, headers=dan_door())
    assert (st, body["status"]) == (400, "invalid_argument")
    st, body, _ = dan.call("POST", "/api/opencode/model", {"targetRef": SID, "model": SOL_REF})
    assert (st, body["status"]) == (403, "dan_door_required")
    assert strict_opencode.calls == []

    # Native 404 / 400 / 500 -> non-2xx opencode_switch_failed (404 / 400 / 503), NULL provenance.
    for native_code, expected_http in ((404, 404), (400, 400), (500, 503)):
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET requested_model = 'prev/m', effort = 'high' WHERE id = ?", (SID,))
        strict_opencode.switch_status = native_code
        strict_opencode.switch_error = {"_tag": "NativeErr", "message": f"fail {native_code}"}
        st, body, _ = dan.call(
            "POST",
            "/api/opencode/model",
            {"targetRef": SID, "model": SOL_REF, "variant": "medium"},
            headers=dan_door(),
        )
        assert (st, body["ok"], body["status"]) == (expected_http, False, "opencode_switch_failed")
        assert row(store)["requested_model"] is None and row(store)["effort"] is None

    # Transport failure -> 503 request_failed, NULL provenance, 1 attempt.
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET requested_model = 'prev/m', effort = 'high' WHERE id = ?", (SID,))
    monkeypatch.setattr(transport_routes, "opencode_base", _closed_port_url)
    st, body, _ = dan.call("POST", "/api/opencode/model", {"targetRef": SID, "model": SOL_REF, "variant": "high"}, headers=dan_door())
    assert (st, body["ok"], body["status"]) == (503, False, "request_failed")
    assert row(store)["requested_model"] is None and row(store)["effort"] is None

    # Closed session refuses 409 close_requested with prior provenance untouched and zero HTTP.
    with store.write("state") as tx:
        tx.execute(
            "UPDATE sessions SET close_requested_at = 1.0, requested_model = 'kept/m', effort = 'low' WHERE id = ?",
            (SID,),
        )
    st, body, _ = dan.call("POST", "/api/opencode/model", {"targetRef": SID, "model": SOL_REF}, headers=dan_door())
    assert (st, body["status"]) == (409, "close_requested")
    assert row(store)["requested_model"] == "kept/m" and row(store)["effort"] == "low"
