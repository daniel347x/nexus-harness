"""POST /api/launch-manager subSessionOf route tests (so-r20 item 3 C2, LOCK [ap:UUSVSN] A1).

Every request hits the real `server.Handler` over loopback HTTP against a private `tmp_path` Store,
private attestation env, fake Claude/Neon host, and monkeypatched OpenCode create_session.
"""
from __future__ import annotations

import hashlib
import http.client
from http.server import ThreadingHTTPServer
import json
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

import oc_client  # noqa: E402
from engine import identity  # noqa: E402
from engine.alloc import schema as alloc_schema  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.login import schema as login_schema  # noqa: E402
from engine.mark import schema as mark_schema  # noqa: E402
from engine.neon_gate import schema as neon_gate_schema, store as neon_gate_store  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.refusals import schema as refusals_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema, sessions as state_sessions, start_write_modules  # noqa: E402
from engine.store import Store  # noqa: E402
from engine.supervision import schema as sup_schema  # noqa: E402
import server  # noqa: E402

INIT_CGROUP_NS = "cgroup:[4026531835]"
TEAM = "fixture-team.cloudflareaccess.com"
AUD = "fixture-aud-0123456789abcdef"
EMAIL = "dan@example.test"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "fixture-kid-sub"


def _dan_door() -> dict[str, str]:
    now = int(time.time())
    token = jwt.encode(
        {"aud": [AUD], "iss": "https://" + TEAM, "email": EMAIL, "iat": now, "nbf": now,
         "exp": now + 600, "type": "app", "sub": "fixture-user"},
        KEY, algorithm="RS256", headers={"kid": KID},
    )
    return {"Cf-Access-Jwt-Assertion": token}


def _verifier():
    from cloudflare_access import AccessVerifier
    keys = {"keys": [{**json.loads(RSAAlgorithm.to_jwk(KEY.public_key())), "kid": KID,
                      "alg": "RS256", "use": "sig"}]}
    return AccessVerifier(TEAM, AUD, EMAIL, fetch=lambda _url: keys)


def _setup_attested_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    ns_link = tmp_path / "ns_oc-manager-app"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to(INIT_CGROUP_NS)
    cg = tmp_path / "cg_oc-manager-app"
    cg.write_text("0::/system.slice/oc-manager-app.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)

    cfg = tmp_path / "ownership.toml"
    cfg.write_text(
        '[[message_key_families]]\npiece = "F5"\nprefixes = ["deadline:", "base-gone:"]\n\n'
        '[[message_key_families]]\npiece = "F1"\nprefixes = ["login-expiring:", "signin-age:", "login-config-missing:", "login-recover:", "claude-refusal:"]\n\n'
        '[[extension_fillers]]\npiece = "F4"\nfactory = "engine.app.fillers:build_f4_fillers"\ninterfaces = ["X14"]\nstore_modules = []\n\n'
        '[[extension_fillers]]\npiece = "F5"\nfactory = "engine.supervision.hooks:build_f5_fillers"\n'
        'interfaces = ["X1", "X2", "X3", "X5", "X6", "X13", "X19", "X20"]\nstore_modules = ["supervision"]\n\n'
        '[[extension_fillers]]\npiece = "F1"\nfactory = "engine.login.fillers:build_fillers"\n'
        'interfaces = ["X1", "X3", "X4", "X13", "X15"]\nstore_modules = []\n\n'
        '[[extension_fillers]]\npiece = "F3"\nfactory = "engine.alloc.fillers:build_f3_fillers"\n'
        'interfaces = ["X1", "X7"]\nstore_modules = ["alloc"]\n\n'
        '[[non_session_actors]]\nid = "app:oc-manager-app"\nkind = "app"\nunit = "oc-manager-app.service"\n'
        'acts = ["own_failure", "mail", "close", "seal", "reopen", "pause", "pairing", "new_manager", "resume"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)


class _AppServer:
    def __init__(self, **owners: Any) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        for k, v in owners.items():
            setattr(self.httpd, k, v)
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()

    def call(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None):
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        hdrs = {"Content-Type": "application/json"} if payload is not None else {}
        hdrs.update(headers or {})
        conn = http.client.HTTPConnection(*self.httpd.server_address, timeout=10)
        try:
            conn.request(method, path, body=payload, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            ans = json.loads(raw) if raw and resp.getheader("Content-Type", "").startswith("application/json") else None
            return resp.status, ans
        finally:
            conn.close()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


@pytest.mark.parametrize("primary_title", ["Manager-Session-219", "Custom primary for the crisis"])
def test_launch_manager_sub_session_route_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, primary_title: str
) -> None:
    _setup_attested_app(tmp_path, monkeypatch)
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    for mod in (state_schema, alloc_schema, app_schema, sup_schema, login_schema, mark_schema, neon_gate_schema, purge_schema, refusals_schema):
        mod.ensure(store)

    # Open Neon gate and seed running primary seat 220 with a different display title, plus stopped primary 218.
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, program_kind, close_on_done, covered_seq, "
            "started_at, generation, live_state, last_activity_at) "
            "VALUES ('ses_alloc', 'opencode', 'allocator', 'role:allocator', 1, 1, 'freestanding', 0, 0, "
            "100.0, 1, 'running', 100.0)"
        )
        tx.execute(
            "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, program_kind, close_on_done, covered_seq, "
            "started_at, generation, live_state, last_activity_at, stop_act_generation) "
            "VALUES "
            "('cc-prim-220', 'claude', 'manager', 'role:primary', 220, 1, 'freestanding', 0, 0, "
            "120.0, 1, 'running', 120.0, NULL),"
            "('cc-prim-218', 'claude', 'manager', 'role:primary', 218, 0, 'freestanding', 0, 0, "
            "110.0, 1, 'stopped', 115.0, 1)"
        )
        tx.execute("UPDATE sessions SET label = ? WHERE id = 'cc-prim-220'", (primary_title,))
    neon_gate_store.set_gate(store, state="open", expected_version=0, caller="ses_alloc",
                             env={"OPENCODE_SESSION_ID": "ses_alloc"}, now=100.0)

    counter = [0]
    oc_counter = [0]

    class _Host:
        def call(self, method: str, **params: Any) -> dict[str, Any]:
            if method == "launch":
                engine, prefix = "claude", "cc-sub"
            elif method == "antigravity" and params.get("operation") == "launch":
                engine, prefix = "antigravity", "agy-sub"
            else:
                return {"ok": True}
            counter[0] += 1
            sid = f"{prefix}-{counter[0]}"
            with store.write(start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row={
                        "id": sid,
                        "engine": engine,
                        "program": None,
                        "program_kind": "freestanding",
                        "socket": None,
                        "parent": params.get("parent"),
                        "role": params["role"],
                        "requested_model": params.get("model"),
                        "generation": 1,
                        "boot_id": "boot-1",
                        "binding_sha256": hashlib.sha256(sid.encode()).hexdigest(),
                        "seat": None,
                        "run_dir": str(tmp_path / sid),
                        "cwd": params.get("cwd") or str(tmp_path),
                        "effort": params.get("effort") or "high",
                        "close_on_done": 0,
                    },
                    start_args=params.get("start_args"),
                    now=500.0,
                )
            return {"session": sid}

    monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: (oc_counter.__setitem__(0, oc_counter[0] + 1), {"id": f"ses_sub_{oc_counter[0]}"})[1])
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda _sid: (200, {}))
    monkeypatch.setattr(server._first_messages, "get", lambda: {"manager": "default mgr", "subSession": "default sub opening"})

    srv = _AppServer(store=store, room=Room.over(store), access_verifier=_verifier(), host=_Host(), attestation_env={})
    try:
        st, metadata = srv.call("GET", "/api/v2/managers")
        assert st == 200, metadata
        assert metadata["primary_seat_number"] == 220
        assert next(row for row in metadata["managers"] if row["is_primary"])["title"] == primary_title

        # Loopback refused 403 dan_door_required.
        st, r = srv.call("POST", "/api/launch-manager", {"operationId": "op-lb", "engine": "claude", "subSessionOf": 219})
        assert (st, r["status"]) == (403, "dan_door_required")

        # Invalid subSessionOf refused 400 schema.
        for bad in (0, -3, True, "abc"):
            st, r = srv.call("POST", "/api/launch-manager",
                             {"operationId": f"op-bad-{bad}", "engine": "claude", "subSessionOf": bad},
                             headers=_dan_door())
            assert (st, r["status"]) == (400, "schema"), (bad, st, r)

        # Unknown primary number refused 404 not_found.
        st, r = srv.call("POST", "/api/launch-manager",
                         {"operationId": "op-404", "engine": "claude", "subSessionOf": 999},
                         headers=_dan_door())
        assert (st, r["status"]) == (404, "not_found")

        # The Room metadata, not display title 219, supplies the POST parent number.
        st, r1 = srv.call("POST", "/api/launch-manager", {
            "operationId": "op-sub-cc", "engine": "claude", "model": "anthropic/claude-opus-5-5",
            "effort": "xhigh", "subSessionOf": metadata["primary_seat_number"], "name": "Manager-Session-220-a",
            "opening": "Hello 220-a", "cwd": str(tmp_path),
        }, headers=_dan_door())
        assert st == 200
        assert r1["session"] == r1["sid"] == r1["session_id"] == "cc-sub-1"
        assert r1["role"] == "manager_sub" and r1["parent"] == "cc-prim-220" and r1["deduped"] is False
        child = Room.over(store).session(r1["sid"], live=False)["data"]
        assert child["role"] == "manager_sub" and child["parent"] == "cc-prim-220"
        m1 = Room.over(store).message(r1["message_id"])["data"]
        assert m1["body"] == "Hello 220-a" and m1["key"] == "app:new-manager:op-sub-cc"
        # Live primary 220 stays seated.
        assert Room.over(store).seat("role:primary")["data"]["holder"] == "cc-prim-220"
        # The App's Manager list shows the new sub-session (438-a was missing: V2 read role='manager' only).
        st, listed = srv.call("GET", "/api/v2/managers")
        assert st == 200 and "cc-sub-1" in [row["id"] for row in listed["managers"]], listed

        # Dedupe retry returns deduped=True without spawning a new session.
        st, r1_dup = srv.call("POST", "/api/launch-manager", {
            "operationId": "op-sub-cc", "engine": "claude", "subSessionOf": 220,
        }, headers=_dan_door())
        assert st == 200 and r1_dup["deduped"] is True and r1_dup["sid"] == "cc-sub-1"

        # OpenCode sub-session under stopped primary 218 falls back to subSession default first message.
        st, r2 = srv.call("POST", "/api/launch-manager", {
            "operationId": "op-sub-oc", "engine": "opencode", "subSessionOf": 218,
            "name": "Manager-Session-218-a",
        }, headers=_dan_door())
        assert st == 200 and r2["engine"] == "opencode" and r2["role"] == "manager_sub" and r2["parent"] == "cc-prim-218"
        m2 = Room.over(store).message(r2["message_id"])["data"]
        assert m2["body"] == "default sub opening"

        # Neon sub-session under live primary 220.
        st, r3 = srv.call("POST", "/api/launch-manager", {
            "operationId": "op-sub-agy", "engine": "antigravity", "model": "antigravity/gemini-4-neon",
            "effort": "high", "subSessionOf": 220, "opening": "Hello Neon sub", "cwd": str(tmp_path),
        }, headers=_dan_door())
        assert st == 200 and r3["engine"] == "antigravity" and r3["role"] == "manager_sub" and r3["parent"] == "cc-prim-220"
    finally:
        srv.close()
        store.close()


@pytest.mark.parametrize("case, expected", [
    ("held", 220), ("closed", 220), ("empty", None), ("held_without_number", None),
])
def test_managers_primary_number_is_room_owned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, expected: int | None
) -> None:
    """No title guess, no latest-number fallback while held, and closed primaries remain usable."""
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    for mod in (state_schema, mark_schema, purge_schema):
        mod.ensure(store)
    room = Room.over(store)
    if case != "empty":
        # Seed live_state and purge_schema per [ap:40QKKD] rev 4 §§2.1, 2.2, 6.2; purged primary leaves /api/v2/managers while seat_latest_number keeps 220.
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, label, "
                "program_kind, close_on_done, covered_seq, started_at, live_state, stop_act_generation) VALUES "
                "('cc-primary', 'claude', 'manager', 'role:primary', ?, ?, 'Manager-Session-219', "
                "'freestanding', 0, 0, 100.0, ?, ?)",
                (
                    None if case == "held_without_number" else 220,
                    int(case != "closed"),
                    "stopped" if case == "closed" else "running",
                    1 if case == "closed" else None,
                ),
            )
        if case == "closed":
            with store.write("purge") as tx:
                tx.execute(
                    "INSERT INTO purges (target, engine, state, members_json) "
                    "VALUES ('cc-primary', 'claude', 'purged', '[]')"
                )
    if case.startswith("held"):
        def no_latest(_seat):
            raise AssertionError("a held primary must not read a historical number")
        monkeypatch.setattr(room, "seat_latest_number", no_latest)
    srv = _AppServer(store=store, room=room)
    try:
        st, payload = srv.call("GET", "/api/v2/managers")
        assert st == 200, payload
        assert payload["primary_seat_number"] == expected
        if case in ("closed", "empty"):
            assert payload["managers"] == []
    finally:
        srv.close()
        store.close()
