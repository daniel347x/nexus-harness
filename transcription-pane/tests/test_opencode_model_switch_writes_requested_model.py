"""Real-production-path OpenCode selected-session Location discovery and switch proofs over ONE strict loopback v2.5.1 server.

Tests traverse real `server.Handler` -> real `oc_client.{oc_session,oc_models,oc_switch_model}` -> real
`oc_client.{oc_get,oc_request,oc_raw}` -> ONE strict loopback OpenCode v2.5.1 HTTP server serving:
- `GET /api/session/:id` (Basic auth, returning `{"data": PublicSessionInfo}` with distinct per-session
  `location.directory` across default, MANAGER_CWD, custom, fork, moved, empty, missing-dir, and malformed cohorts,
  plus `404 SessionNotFoundError` and `400 InvalidRequestError`),
- `GET /api/model` (Basic auth, inspecting exact `location[directory]` query parameter and returning distinct
  per-Location `Location.response(Model.Info[])` catalogs, `404 LocationNotFoundError` for missing directories,
  and default-Location models when `location[directory]` is omitted), AND
- `POST /api/session/:id/model` (Basic auth, strictly requiring `{"model": {"providerID", "id", "variant"?}}`
  Model.Ref object, rejecting bare string `{"model": "..."}` with 400, and answering genuine empty
  `204 No Content` `b""`).

Zero masking `fake_opencode_json`, zero `opencode_session` stub, and zero `opencode_models` stub!
Also retains the independent baseline `server.opencode_json` empty-204 JSONDecodeError diagnostic against
that exact same strict server.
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
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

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
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store, patience  # noqa: E402

SID = "ses_12345678"
SID_DEFAULT = SID
SID_MANAGER = "ses_mgrcwd01"
SID_CUSTOM = "ses_custom01"
SID_FORK = "ses_fork0001"
SID_MOVED = "ses_moved001"
SID_EMPTY_DIR = "ses_emptydir"
SID_MISSING_DIR = "ses_missdir1"
SID_BAD_LOC_NONE = "ses_badloc01"
SID_BAD_LOC_REL = "ses_badloc02"
SID_BAD_LOC_EMPTY = "ses_badloc03"
SID_BAD_ID = "ses_bad_id"
SID_UNKNOWN = "ses_unknown99"

DIR_DEFAULT = "/srv/default"
DIR_MANAGER = "/mnt/e/__daniel347x/__Dan_Root/__repos/manager-sessions"
DIR_CUSTOM = "/tmp/custom-manager-dir"
DIR_EMPTY = "/tmp/empty-catalog-dir"
DIR_MISSING = "/nonexistent/deleted-dir"

REQUESTED = "anthropic/claude-sonnet-4"
DEFAULT_ONLY_REF = "default-only/model-a"
SOL_REF = "openai/gpt-6.1-sol"
SLASH_REF = "openrouter/anthropic/claude-opus-5.5"
GLM_REF = "openrouter/zai-org/glm-5.3"
CUSTOM_REF = "custom-only/model-z"

TEAM = "fixture-team.cloudflareaccess.com"
AUD = "fixture-aud-0123456789abcdef"
EMAIL = "dan@example.test"  # fixture only, never Dan's configuration
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "fixture-kid-1"
OC_PASSWORD = "strict-loopback-password"


DEFAULT_LOCATION_MODELS = [
    {
        "providerID": "default-only",
        "id": "model-a",
        "modelID": "model-a",
        "name": "Default Only Model",
        "enabled": True,
        "variants": [{"id": "high"}],
    },
    {
        "providerID": "anthropic",
        "id": "claude-sonnet-4",
        "modelID": "claude-sonnet-4",
        "name": "Claude Sonnet 4",
        "enabled": True,
        "variants": [{"id": "medium"}, {"id": "high"}],
    },
]

MANAGER_LOCATION_MODELS = [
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

CUSTOM_LOCATION_MODELS = [
    {
        "providerID": "custom-only",
        "id": "model-z",
        "modelID": "model-z",
        "name": "Custom Location Model",
        "enabled": True,
        "variants": [{"id": "medium"}, {"id": "max"}],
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
    """Strict loopback OpenCode v2.5.1 HTTP server for /api/session/:id, /api/model, and /api/session/:id/model."""

    def __init__(self, *, on_switch=None):
        self.expected_auth = "Basic " + base64.b64encode(f"opencode:{OC_PASSWORD}".encode()).decode()
        self.sessions: dict[str, dict[str, Any]] = {
            SID_DEFAULT: {"id": SID_DEFAULT, "location": {"directory": DIR_DEFAULT}},
            SID_MANAGER: {"id": SID_MANAGER, "location": {"directory": DIR_MANAGER}},
            SID_CUSTOM: {"id": SID_CUSTOM, "location": {"directory": DIR_CUSTOM}},
            SID_FORK: {"id": SID_FORK, "forkSessionID": SID_MANAGER, "location": {"directory": DIR_MANAGER}},
            SID_MOVED: {"id": SID_MOVED, "location": {"directory": DIR_DEFAULT}},
            SID_EMPTY_DIR: {"id": SID_EMPTY_DIR, "location": {"directory": DIR_EMPTY}},
            SID_MISSING_DIR: {"id": SID_MISSING_DIR, "location": {"directory": DIR_MISSING}},
            SID_BAD_LOC_NONE: {"id": SID_BAD_LOC_NONE},
            SID_BAD_LOC_REL: {"id": SID_BAD_LOC_REL, "location": {"directory": "relative/dir"}},
            SID_BAD_LOC_EMPTY: {"id": SID_BAD_LOC_EMPTY, "location": {"directory": "   "}},
        }
        self.catalogs: dict[str, list[dict[str, Any]]] = {
            DIR_DEFAULT: list(DEFAULT_LOCATION_MODELS),
            DIR_MANAGER: list(MANAGER_LOCATION_MODELS),
            DIR_CUSTOM: list(CUSTOM_LOCATION_MODELS),
            DIR_EMPTY: [],
        }
        self.session_override: tuple[int, Any] | None = None
        self.models_override: tuple[int, Any] | None = None
        self.switch_status = 204
        self.switch_error: Any = None
        self.on_switch = on_switch
        self.calls: list[tuple[str, str, Any]] = []
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt, *_args):
                pass

            def _send_json(self, code: int, payload: Any):
                raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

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
                parsed = urlsplit(self.path)
                if parsed.path.startswith("/api/session/"):
                    raw_id = parsed.path[len("/api/session/"):]
                    if "/" in raw_id:
                        self._send_json(404, {"_tag": "NotFoundError", "message": "unexpected subpath"})
                        return
                    if parent.session_override is not None:
                        code, payload = parent.session_override
                        self._send_json(code, payload)
                        return
                    sid = unquote(raw_id)
                    if sid == SID_BAD_ID:
                        self._send_json(400, {
                            "_tag": "InvalidRequestError",
                            "message": "Invalid session ID",
                            "field": "sessionID",
                        })
                        return
                    sess = parent.sessions.get(sid)
                    if sess is None:
                        self._send_json(404, {
                            "_tag": "SessionNotFoundError",
                            "message": f"Session not found: {sid}",
                        })
                        return
                    self._send_json(200, {"data": sess})
                    return

                if parsed.path == "/api/model":
                    if parent.models_override is not None:
                        code, payload = parent.models_override
                        self._send_json(code, payload)
                        return
                    qs = parse_qs(parsed.query, keep_blank_values=True)
                    raw_dirs = qs.get("location[directory]")
                    directory = raw_dirs[0] if raw_dirs and raw_dirs[0] else DIR_DEFAULT
                    if directory == DIR_MISSING or directory not in parent.catalogs:
                        self._send_json(404, {
                            "_tag": "LocationNotFoundError",
                            "location": {"directory": directory},
                            "message": f"Location not found: {directory}",
                        })
                        return
                    self._send_json(200, {
                        "location": {"directory": directory},
                        "data": parent.catalogs[directory],
                    })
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
                        self._send_json(400, {
                            "_tag": "InvalidRequestError",
                            "message": "Expected Model.Ref object {providerID, id, variant?}",
                        })
                        return
                    if parent.switch_status == 204:
                        self.send_response(204)
                        self.end_headers()
                        return
                    body = parent.switch_error or {"_tag": "OpenCodeError", "message": f"status {parent.switch_status}"}
                    self._send_json(parent.switch_status, body)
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

    def __init__(self, *, handler_cls=None, **owners):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls or server.Handler)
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

    def start(*, handler_cls=None, **owners):
        instance = AppServer(handler_cls=handler_cls, **owners)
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
            for sid in (SID_DEFAULT, SID_MANAGER, SID_CUSTOM, SID_FORK, SID_MOVED):
                tx.execute(
                    "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, "
                    "requested_model, effort, started_at) "
                    "VALUES (?, 'opencode', 'manager', 0, 0, 0, 'previous/model', 'low', 1800000000.0)",
                    (sid,),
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


def test_oc_session_url_quoting_timeout_compatibility_and_object_validation(strict_opencode, monkeypatch):
    """Tightened oc_session URL-quotes exact ID, preserves zero default timeout, forwards explicit timeout, and validates dict."""
    special_sid = "ses_a/b?x=1#y"
    strict_opencode.sessions[special_sid] = {"id": special_sid, "location": {"directory": DIR_CUSTOM}}

    seen_open_kwargs: list[dict[str, Any]] = []
    real_urlopen = urllib.request.urlopen

    def _spy_urlopen(req, *args, **kwargs):
        seen_open_kwargs.append(dict(kwargs))
        return real_urlopen(req, *args, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", _spy_urlopen)

    sess = oc_client.oc_session(special_sid)
    assert sess == {"id": special_sid, "location": {"directory": DIR_CUSTOM}}
    assert strict_opencode.calls[-1] == ("GET", "/api/session/ses_a%2Fb%3Fx%3D1%23y", None)
    assert "timeout" not in seen_open_kwargs[-1], "oc_session must preserve zero default client timeout"

    sess_timed = oc_client.oc_session(SID_MANAGER, timeout=7.5)
    assert sess_timed["id"] == SID_MANAGER
    assert seen_open_kwargs[-1].get("timeout") == 7.5

    for bad_payload in ({"data": ["not-an-object"]}, {"data": None}, {"data": "plain-string"}):
        strict_opencode.session_override = (200, bad_payload)
        with pytest.raises(oc_client.OpenCodeError) as exc_info:
            oc_client.oc_session(SID_MANAGER)
        assert exc_info.value.status == 502
        assert exc_info.value.tag == "read-failure"


def test_get_opencode_models_resolves_selected_session_location_for_all_cohorts(store, app, strict_opencode):
    """Selected-session Location discovery covers default, MANAGER_CWD, custom, fork, moved, and legitimate empty cohorts."""
    dan = app(access_verifier=verifier())

    # 1. Pre-existing default-Location Manager.
    st_def, body_def, hdrs_def = dan.call("GET", f"/api/opencode/models?id={SID_DEFAULT}", headers=dan_door())
    assert st_def == 200
    assert "no-store" in hdrs_def.get("Cache-Control", "")
    assert body_def["session"] == SID_DEFAULT
    assert body_def["directory"] == DIR_DEFAULT
    assert [m["ref"] for m in body_def["models"]] == [DEFAULT_ONLY_REF, REQUESTED]
    assert strict_opencode.calls[-2:] == [
        ("GET", f"/api/session/{SID_DEFAULT}", None),
        ("GET", "/api/model?location%5Bdirectory%5D=%2Fsrv%2Fdefault", None),
    ]

    # 2. Launch Phase B MANAGER_CWD Manager returns distinct catalog (filtering enabled=False, preserving slash ID).
    st_mgr, body_mgr, hdrs_mgr = dan.call("GET", f"/api/opencode/models?id={SID_MANAGER}", headers=dan_door())
    assert st_mgr == 200
    assert "no-store" in hdrs_mgr.get("Cache-Control", "")
    assert body_mgr == {
        "schemaVersion": 1,
        "backend": "opencode",
        "session": SID_MANAGER,
        "directory": DIR_MANAGER,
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

    # 3. Custom caller-cwd Manager returns its third distinct Location catalog.
    st_cus, body_cus, _ = dan.call("GET", f"/api/opencode/models?id={SID_CUSTOM}", headers=dan_door())
    assert st_cus == 200
    assert body_cus["session"] == SID_CUSTOM
    assert body_cus["directory"] == DIR_CUSTOM
    assert [m["ref"] for m in body_cus["models"]] == [CUSTOM_REF]

    # 4. Native fork cohort resolves its inherited parent Location without migration or cache.
    st_fork, body_fork, _ = dan.call("GET", f"/api/opencode/models?id={SID_FORK}", headers=dan_door())
    assert st_fork == 200
    assert body_fork["session"] == SID_FORK and body_fork["directory"] == DIR_MANAGER
    assert [m["ref"] for m in body_fork["models"]] == [SOL_REF, SLASH_REF, GLM_REF]

    # 5. Moved session cohort reflects its live native Location immediately on the next read (zero cache).
    st_m1, body_m1, _ = dan.call("GET", f"/api/opencode/models?id={SID_MOVED}", headers=dan_door())
    assert st_m1 == 200 and body_m1["directory"] == DIR_DEFAULT
    assert [m["ref"] for m in body_m1["models"]] == [DEFAULT_ONLY_REF, REQUESTED]
    strict_opencode.sessions[SID_MOVED] = {"id": SID_MOVED, "location": {"directory": DIR_CUSTOM}}
    st_m2, body_m2, _ = dan.call("GET", f"/api/opencode/models?id={SID_MOVED}", headers=dan_door())
    assert st_m2 == 200 and body_m2["directory"] == DIR_CUSTOM
    assert [m["ref"] for m in body_m2["models"]] == [CUSTOM_REF]

    # 6. Legitimate empty catalog for an existing Location -> 200 with exact session, directory, and models=[].
    st_empty, body_empty, _ = dan.call("GET", f"/api/opencode/models?id={SID_EMPTY_DIR}", headers=dan_door())
    assert st_empty == 200
    assert body_empty == {
        "schemaVersion": 1,
        "backend": "opencode",
        "session": SID_EMPTY_DIR,
        "directory": DIR_EMPTY,
        "models": [],
    }


def test_get_opencode_models_enforces_exact_query_method_door_and_fail_closed_errors(store, app, strict_opencode, monkeypatch):
    """Exact id query, method/door checks, and fail-closed session/location/model errors never fall back to default Location or 200 []."""
    dan = app(access_verifier=verifier())

    # Exact query validation -> 400 schema with ZERO OpenCode HTTP calls (never falls back to process.cwd() or accepts browser directory).
    for bad_path in (
        "/api/opencode/models",
        "/api/opencode/models?",
        "/api/opencode/models?id=",
        "/api/opencode/models?id=%20%20",
        f"/api/opencode/models?id={SID_MANAGER}&id={SID_DEFAULT}",
        f"/api/opencode/models?id={SID_MANAGER}&foo=bar",
        f"/api/opencode/models?id={SID_MANAGER}&directory={DIR_DEFAULT}",
        "/api/opencode/models?foo=bar",
        "/api/opencode/models?id",
    ):
        st_q, body_q, _ = dan.call("GET", bad_path, headers=dan_door())
        assert (st_q, body_q["ok"], body_q["status"]) == (400, False, "schema"), (bad_path, st_q, body_q)
    assert strict_opencode.calls == [], "Invalid query params must not call OpenCode"

    # Method boundaries: unlisted POST hits outer _admit_write -> 404 not_found; HEAD -> 405 method.
    st_post, body_post, _ = dan.call("POST", f"/api/opencode/models?id={SID_MANAGER}", {}, headers=dan_door())
    assert (st_post, body_post["status"]) == (404, "not_found")
    st_head, _, _ = dan.call("HEAD", f"/api/opencode/models?id={SID_MANAGER}", headers=dan_door())
    assert st_head == 405
    assert strict_opencode.calls == []

    # Unverified remote caller refused 403 verified_door_required with ZERO OpenCode calls.
    class _RemoteHandler(server.Handler):
        def handle(self):
            self.client_address = ("198.51.100.10", 54321)
            super().handle()

    remote_app = app(handler_cls=_RemoteHandler, access_verifier=verifier())
    st_rem, body_rem, _ = remote_app.call("GET", f"/api/opencode/models?id={SID_MANAGER}")
    assert (st_rem, body_rem["ok"], body_rem["status"]) == (403, False, "verified_door_required")
    assert strict_opencode.calls == []

    # Missing session -> 404 opencode_session_not_found, ZERO GET /api/model fallback.
    st_nf, body_nf, _ = dan.call("GET", f"/api/opencode/models?id={SID_UNKNOWN}", headers=dan_door())
    assert (st_nf, body_nf["ok"], body_nf["status"]) == (404, False, "opencode_session_not_found")
    assert [c[1] for c in strict_opencode.calls] == [f"/api/session/{SID_UNKNOWN}"]

    # Malformed native session ID (400 InvalidRequestError) -> 400 invalid_argument, ZERO GET /api/model fallback.
    strict_opencode.calls.clear()
    st_badid, body_badid, _ = dan.call("GET", f"/api/opencode/models?id={SID_BAD_ID}", headers=dan_door())
    assert (st_badid, body_badid["ok"], body_badid["status"]) == (400, False, "invalid_argument")
    assert [c[1] for c in strict_opencode.calls] == [f"/api/session/{SID_BAD_ID}"]

    # Missing, relative, or blank native location.directory -> 503 opencode_location_unavailable, ZERO GET /api/model fallback.
    for bad_loc_sid in (SID_BAD_LOC_NONE, SID_BAD_LOC_REL, SID_BAD_LOC_EMPTY):
        strict_opencode.calls.clear()
        st_loc, body_loc, _ = dan.call("GET", f"/api/opencode/models?id={bad_loc_sid}", headers=dan_door())
        assert (st_loc, body_loc["ok"], body_loc["status"]) == (503, False, "opencode_location_unavailable")
        assert [c[1] for c in strict_opencode.calls] == [f"/api/session/{bad_loc_sid}"]

    # Deleted/missing directory on disk (404 LocationNotFoundError) -> 404 opencode_location_not_found (NEVER 200 [] or default fallback).
    strict_opencode.calls.clear()
    st_mdir, body_mdir, _ = dan.call("GET", f"/api/opencode/models?id={SID_MISSING_DIR}", headers=dan_door())
    assert (st_mdir, body_mdir["ok"], body_mdir["status"]) == (404, False, "opencode_location_not_found")
    assert len(strict_opencode.calls) == 2
    assert strict_opencode.calls[1][1] == "/api/model?location%5Bdirectory%5D=%2Fnonexistent%2Fdeleted-dir"

    # Native /api/session 503 / 500 / non-object JSON -> 503 opencode_models_unavailable.
    for status_code, payload in (
        (503, {"_tag": "ServiceUnavailableError", "message": "booting"}),
        (500, {"_tag": "InternalError", "message": "boom"}),
        (200, {"data": ["not-a-dict"]}),
    ):
        strict_opencode.session_override = (status_code, payload)
        st_serr, body_serr, _ = dan.call("GET", f"/api/opencode/models?id={SID_MANAGER}", headers=dan_door())
        assert (st_serr, body_serr["ok"], body_serr["status"]) == (503, False, "opencode_models_unavailable")
    strict_opencode.session_override = None

    # Native /api/model 503 / 500 / malformed JSON / invalid entry -> 503 opencode_models_unavailable (NEVER 200 []).
    for status_code, payload in (
        (503, {"_tag": "ServiceUnavailableError", "message": "booting"}),
        (500, {"_tag": "InternalError", "message": "boom"}),
        (200, {"data": {"not": "a list"}}),
        (200, {"data": [{"providerID": "bad/prov", "id": "m", "enabled": True}]}),
    ):
        strict_opencode.models_override = (status_code, payload)
        st_err, body_err, _ = dan.call("GET", f"/api/opencode/models?id={SID_MANAGER}", headers=dan_door())
        assert (st_err, body_err["ok"], body_err["status"]) == (503, False, "opencode_models_unavailable")
    strict_opencode.models_override = None

    # Unreachable OpenCode port -> 503 opencode_models_unavailable.
    monkeypatch.setattr(transport_routes, "opencode_base", _closed_port_url)
    st_down, body_down, _ = dan.call("GET", f"/api/opencode/models?id={SID_MANAGER}", headers=dan_door())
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
        mid = row(store, SID_MANAGER)
        assert mid["requested_model"] is None and mid["effort"] is None
        with patience(0.2):
            other = Store.open(store.path)
            try:
                with other.write("state") as tx:
                    tx.execute("UPDATE sessions SET requested_model = 'probe-model' WHERE id = ?", (SID_MANAGER,))
            finally:
                other.close()
        probe["write"] = True

    strict_opencode.on_switch = on_switch
    dan = app(access_verifier=verifier())

    # 1. Read static metadata efforts (zero live OpenCode HTTP) + selected-session Location models for SID_MANAGER.
    st_meta, meta_body, meta_headers = dan.call("GET", "/api/app/metadata", headers=dan_door())
    assert st_meta == 200 and meta_headers.get("ETag")
    assert strict_opencode.calls == [], "GET /api/app/metadata must make ZERO live OpenCode calls"
    canonical = meta_body["models"]["efforts"]["canonical"]

    st_mod, mod_body, _ = dan.call("GET", f"/api/opencode/models?id={SID_MANAGER}", headers=dan_door())
    assert st_mod == 200 and mod_body["session"] == SID_MANAGER and mod_body["directory"] == DIR_MANAGER
    sol = next(m for m in mod_body["models"] if m["ref"] == SOL_REF)
    supported = [v for v in canonical if v in sol["variants"]]
    assert "xhigh" in supported

    # 2. Submit POST /api/opencode/model with discovered MANAGER_CWD model + canonical variant.
    st_sw, sw_body, _ = dan.call(
        "POST",
        "/api/opencode/model",
        {"targetRef": SID_MANAGER, "model": SOL_REF, "variant": "xhigh"},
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
        f"/api/session/{SID_MANAGER}/model",
        {"model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "xhigh"}},
    )

    # 3. Verify Room readback via GET /api/v2/sessions/<sid>.
    st_sess, sess_body, _ = dan.call("GET", f"/api/v2/sessions/{SID_MANAGER}", headers=dan_door())
    assert st_sess == 200
    assert sess_body["session"]["requested_model"] == SOL_REF
    assert sess_body["session"]["effort"] == "xhigh"
    assert sess_body["session"]["model"] is None

    # 4. Slash-ID with #variant round-trips exact providerID + id and strips #variant from requested_model.
    strict_opencode.on_switch = None
    st_sl, sl_body, _ = dan.call(
        "POST",
        "/api/opencode/model",
        {"targetRef": SID_MANAGER, "model": f"{SLASH_REF}#high"},
        headers=dan_door(),
    )
    assert st_sl == 200 and sl_body["model"] == SLASH_REF and sl_body["effort"] == "high"
    assert strict_opencode.calls[-1][2] == {
        "model": {"providerID": "openrouter", "id": "anthropic/claude-opus-5.5", "variant": "high"}
    }
    assert row(store, SID_MANAGER)["requested_model"] == SLASH_REF and row(store, SID_MANAGER)["effort"] == "high"

    # 5. Default (variant omitted or "") omits variant on wire and clears effort to NULL.
    st_def, def_body, _ = dan.call(
        "POST",
        "/api/opencode/model",
        {"targetRef": SID_MANAGER, "model": SOL_REF, "variant": ""},
        headers=dan_door(),
    )
    assert st_def == 200 and def_body["effort"] is None
    assert "variant" not in strict_opencode.calls[-1][2]["model"]
    assert row(store, SID_MANAGER)["requested_model"] == SOL_REF and row(store, SID_MANAGER)["effort"] is None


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

    # Purged session refuses 409 session_deleted with prior provenance untouched and zero HTTP ([ap:40QKKD] rev 4 §§2.1, 5.1).
    with store.write("state") as tx:
        tx.execute(
            "UPDATE sessions SET live_state = 'stopped', requested_model = 'kept/m', effort = 'low' WHERE id = ?",
            (SID,),
        )
    with store.write("purge") as tx:
        tx.execute(
            "INSERT INTO purges (target, engine, state, members_json) VALUES (?, 'opencode', 'purged', '[]')",
            (SID,),
        )
    st, body, _ = dan.call("POST", "/api/opencode/model", {"targetRef": SID, "model": SOL_REF}, headers=dan_door())
    assert (st, body["status"]) == (409, "session_deleted")
    assert row(store)["requested_model"] == "kept/m" and row(store)["effort"] == "low"
