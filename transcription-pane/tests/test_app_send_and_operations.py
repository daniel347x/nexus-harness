"""Send and the App's presses: explicit target, one Mail key, no self-retry, F4 close, New Manager, and Reconnect.

Every request reaches `server.Handler` over real HTTP against a private `tmp_path` Store and `tmp_path`
ownership TOML listing `app:oc-manager-app` (exact Unit 2 F4 pattern). Close and New Manager run end-to-end
through `oc_seat.close_session` and `oc_seat.launch_manager_session` across Claude, OpenCode, and Antigravity.
"""
from __future__ import annotations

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

import oc_backend  # noqa: E402
import oc_client  # noqa: E402
from engine import identity  # noqa: E402
from engine import room as room_mod  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.refusals import schema as refusals_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import process as state_process, schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
import server  # noqa: E402  (the real Handler and its route table)

CLOSE_SID = "cc-11111111-2222-3333-4444-555555555555"
INIT_CGROUP_NS = "cgroup:[4026531835]"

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


def setup_attested_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, attest: bool = True) -> Path:
    for var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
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
    if attest:
        ns_link = tmp_path / "ns_oc-manager-app"
        if not ns_link.exists() and not ns_link.is_symlink():
            ns_link.symlink_to(INIT_CGROUP_NS)
        cg = tmp_path / "cg_oc-manager-app"
        cg.write_text("0::/system.slice/oc-manager-app.service\n", encoding="utf-8")
        monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
        monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)
    return cfg


def setup_fake_proc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, boot_id: str = "boot-app") -> Path:
    proc = tmp_path / "proc"
    boot_path = proc / "sys" / "kernel" / "random" / "boot_id"
    boot_path.parent.mkdir(parents=True, exist_ok=True)
    boot_path.write_text(boot_id + "\n", encoding="utf-8")
    monkeypatch.setattr(state_process, "PROC", proc)
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", boot_path)
    return proc


def write_proc_stat(proc: Path, pid: int, start_ticks: int) -> None:
    p = proc / str(pid) / "stat"
    p.parent.mkdir(parents=True, exist_ok=True)
    after = ["S"] + ["0"] * 18 + [str(start_ticks)] + ["0"] * 10
    p.write_text(f"{pid} (claude) " + " ".join(after) + "\n", encoding="utf-8")


class RoomDouble:
    """The Room facade as these routes use it: exactly the rows the test recorded."""

    def __init__(self, sessions=None):
        self.sessions = dict(sessions or {})
        self.calls = []

    def session(self, sid, **_kw):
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


def session_row(sid, *, engine="claude", generation=3, process="gone",
                live_state="running", stop_act_generation=None, ended_by_act=False, purge_state=None):
    """Exactly the recorded facts `POST /api/claude/reconnect` reads from Room.session(S) (§2.2)."""
    return {"id": sid, "engine": engine, "generation": generation, "process": process,
            "live_state": live_state, "stop_act_generation": stop_act_generation,
            "ended_by_act": ended_by_act, "purge_state": purge_state}


@pytest.fixture
def engine_store():
    """The App's own default engine store on this test's tmp_path, migrated, with one running row (§2.1)."""
    owner = Store.open(create=True)
    state_schema.ensure(owner)
    app_schema.ensure(owner)
    purge_schema.ensure(owner)
    refusals_schema.ensure(owner)
    try:
        with owner.write("state") as tx:
            tx.execute("INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, close_on_done, "
                       "live_state, last_activity_at) "
                       "VALUES (?, 'claude', 'manager', 2, 0, 0, 0, 'running', 1000.0)", (CLOSE_SID,))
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


def test_send_retry_same_key_returns_same_message(app, engine_store):
    mail = MailDouble()
    local = app(store=engine_store, room=RoomDouble(), mail=mail)
    body = {"target": "role:primary", "messageUuid": "uuid-retry-1", "submitted": "hello"}
    first_status, first = local.call("POST", "/api/send", body)
    second_status, second = local.call("POST", "/api/send", body)
    assert first_status == second_status == 200
    assert first["created"] is True and second["created"] is False
    assert first["message"] == second["message"]
    assert [call["key"] for call in mail.calls] == ["uuid-retry-1", "uuid-retry-1"]
    assert len(mail.rows) == 1


def test_uncertain_press_never_retried(app, engine_store):
    mail = MailDouble(lose_first_reply=True)
    local = app(store=engine_store, room=RoomDouble(), mail=mail)
    body = {"target": "role:primary", "messageUuid": "uuid-uncertain", "submitted": "hello"}
    status, reply = local.call("POST", "/api/send", body)
    assert status == 503 and reply.get("ok") is False
    assert len(mail.calls) == 1, "a lost reply leaves exactly one attempt: the App never retries a press"
    assert mail.calls[0]["key"] == "uuid-uncertain"
    status, reply = local.call("POST", "/api/send", body)
    assert status == 200 and reply["created"] is True
    assert [call["key"] for call in mail.calls] == ["uuid-uncertain", "uuid-uncertain"]


def test_send_to_a_gone_session_resumes_before_it_sends(app, engine_store, tmp_path, monkeypatch):
    setup_attested_app(tmp_path, monkeypatch, attest=True)
    setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-app")
    with engine_store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, close_on_done, "
            "pid, pid_start, boot_id, started_at, live_state, last_activity_at) "
            "VALUES ('cc-gone', 'claude', 'manager', 3, 0, 0, 0, 99123, 777, 'boot-app', 1000.0, 'running', 1000.0)"
        )
    events = []

    def refuse_resume(sid, **kw):
        events.append(("resume_refused", sid, kw["expect_generation"], kw["door"]))
        raise oc_backend.SeatError("resume refused", oc_backend.EXIT_ERROR, code="door_required")

    local = app(store=engine_store, resume_session=refuse_resume)
    status, reply = local.call("POST", "/api/send", {
        "target": "session:cc-gone", "messageUuid": "uuid-gone", "submitted": "hello"})
    assert (status, reply["status"]) == (403, "door_required")
    assert engine_store.read("SELECT id FROM messages") == [], \
        "a send waits for the admitted resume; it never sends into a gone process"

    def allow_resume(sid, **kw):
        assert engine_store.read("SELECT id FROM messages") == [], \
            "resume must run strictly before Mail insertion"
        events.append(("resume_ok", sid, kw["expect_generation"], kw["attested_actor"], kw["door"]))
        return {"session": sid, "generation": kw["expect_generation"] + 1}

    dan = app(store=engine_store, access_verifier=verifier(), resume_session=allow_resume)
    status, reply = dan.call("POST", "/api/send", {
        "target": "session:cc-gone", "messageUuid": "uuid-gone-2", "submitted": "hello"}, headers=dan_door())
    assert status == 200 and reply["created"] is True, (status, reply)
    assert events[-1] == ("resume_ok", "cc-gone", 3, True, "cloudflare_access:" + EMAIL)
    stored = Room.over(engine_store).message(reply["message"]["id"])["data"]
    assert stored["to"] == "cc-gone"
    assert stored["door"] == "cloudflare_access:" + EMAIL
    assert stored["author_kind"] == "dan_app"


def test_p1_app_send_resumes_stopped_and_refuses_purged_sessions(app, engine_store, tmp_path, monkeypatch):
    """§9 P1 App case (§4.3, §5.1, §6.2): POST /api/send resumes stopped rows across all three engines and refuses purged 409 target_deleted."""
    setup_attested_app(tmp_path, monkeypatch, attest=True)
    setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-app")
    with engine_store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, close_on_done, "
            "pid, pid_start, boot_id, started_at, live_state, last_activity_at, stop_act_generation) "
            "VALUES ('cc-p1-stop', 'claude', 'manager', 2, 0, 0, 0, 99201, 701, 'boot-app', 1000.0, 'stopped', 1050.0, 2)"
        )
        tx.execute(
            "INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, close_on_done, "
            "pid, pid_start, boot_id, started_at, live_state, last_activity_at, stop_act_generation) "
            "VALUES ('agy-p1-stop', 'antigravity', 'manager', 3, 0, 0, 0, 99202, 702, 'boot-app', 1000.0, 'stopped', 1050.0, 3)"
        )
        tx.execute(
            "INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, close_on_done, "
            "started_at, live_state, last_activity_at) "
            "VALUES ('ses_p1stop0001', 'opencode', 'manager', NULL, 0, 0, 0, 1000.0, 'stopped', 1050.0)"
        )
        tx.execute(
            "INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, close_on_done, "
            "pid, pid_start, boot_id, started_at, live_state, last_activity_at, stop_act_generation) "
            "VALUES ('cc-p1-purged', 'claude', 'manager', 2, 0, 0, 0, 99203, 703, 'boot-app', 1000.0, 'stopped', 1050.0, 2)"
        )
    with engine_store.write("purge") as tx:
        tx.execute(
            "INSERT INTO purges (target, engine, state, plan_count, members_json) "
            "VALUES ('cc-p1-purged', 'claude', 'purged', 0, '[]')"
        )
    resumed = []

    def allow_resume(sid, **kw):
        assert engine_store.read('SELECT id FROM messages WHERE "to" = ?', (sid,)) == [], \
            "resume must run strictly before Mail insertion (§4.3)"
        resumed.append((sid, kw["expect_generation"], kw["attested_actor"], kw["door"]))
        gen = kw["expect_generation"]
        return {"session": sid, "generation": (gen + 1) if isinstance(gen, int) else None}

    dan = app(store=engine_store, access_verifier=verifier(), resume_session=allow_resume)
    for idx, (sid, gen) in enumerate((("cc-p1-stop", 2), ("agy-p1-stop", 3), ("ses_p1stop0001", None)), start=1):
        st, reply = dan.call("POST", "/api/send", {
            "target": f"session:{sid}", "messageUuid": f"p1-stop-{idx}", "submitted": "wake up"
        }, headers=dan_door())
        assert st == 200 and reply["created"] is True, (sid, st, reply)
        assert (sid, gen, True, "cloudflare_access:" + EMAIL) in resumed

    st_p, r_p = dan.call("POST", "/api/send", {
        "target": "session:cc-p1-purged", "messageUuid": "p1-purged-1", "submitted": "gone?"
    }, headers=dan_door())
    assert (st_p, r_p["status"]) == (409, "target_deleted")
    assert engine_store.read('SELECT id FROM messages WHERE "to" = ?', ("cc-p1-purged",)) == []


def test_close_press_uses_the_attested_core_act_or_its_own_name(app, engine_store, tmp_path, monkeypatch):
    # Unattested caller refuses 403 not_attested and writes nothing (§4.1).
    setup_attested_app(tmp_path, monkeypatch, attest=False)
    stopped_sid = "cc-99999999-2222-3333-4444-555555555555"
    with engine_store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, close_on_done, "
            "live_state, last_activity_at, stop_act_generation) "
            "VALUES (?, 'claude', 'worker', 1, 0, 0, 0, 'stopped', 99.0, 1)",
            (stopped_sid,),
        )

    host_calls: list[tuple[str, dict[str, Any]]] = []

    class FakeHost:
        def call(self, method: str, **params: Any) -> dict[str, Any]:
            host_calls.append((method, dict(params)))
            return {
                "status": "already_absent",
                "code": None,
                "reason": "close",
                "pids": [],
                "scope": "identity_carrying_only",
                "detail": "already_absent (test fixture)",
                "unknown_proc_entries": [],
            }

    dan_unattested = app(store=engine_store, access_verifier=verifier(), host=FakeHost())
    status, reply = dan_unattested.call("POST", "/api/session/close", {"targetRef": stopped_sid}, headers=dan_door())
    # §4.1: oc_seat.stop_session enforces attestation before acting on a stopped or running row.
    assert status == 403 and reply["status"] in ("not_attested", "act_not_listed")
    assert stored_row(engine_store, stopped_sid)["live_state"] == "stopped", "a refused press wrote nothing"

    status, reply = dan_unattested.call("POST", "/api/session/close", {"targetRef": CLOSE_SID}, headers=dan_door())
    assert status == 403 and reply["status"] in ("not_attested", "act_not_listed")
    assert stored_row(engine_store, CLOSE_SID)["live_state"] == "running", "a refused close wrote nothing"
    assert host_calls == []

    # Loopback refuses 403 dan_door_required.
    loopback = app(store=engine_store, host=FakeHost())
    status, reply = loopback.call("POST", "/api/session/close", {"targetRef": CLOSE_SID})
    assert (status, reply["status"]) == (403, "dan_door_required")

    # Attested App with Dan door closes through the one stop door oc_seat.stop_session (§4.1).
    setup_attested_app(tmp_path, monkeypatch, attest=True)
    dan = app(store=engine_store, access_verifier=verifier(), host=FakeHost())
    status, reply = dan.call("POST", "/api/session/close", {"targetRef": CLOSE_SID}, headers=dan_door())
    assert (status, reply["status"]) == (200, "stopped")
    assert reply["session"] == CLOSE_SID and reply["changed"] is True
    row = stored_row(engine_store, CLOSE_SID)
    assert (row["live_state"], row["stop_act_generation"]) == ("stopped", 2)  # §4.1 act-stop mark
    assert host_calls == [("close_session", {
        "session_id": CLOSE_SID, "generation": 2, "stop_id": reply["stop_id"],
    })]
    receipt = Room.over(engine_store).stop_receipt(reply["stop_id"])["data"]
    assert (receipt["actor"], receipt["entry_point"]) == ("app:oc-manager-app", "app.close_press")
    from engine.app.pairings import is_dan_door
    assert is_dan_door(receipt["door"])


def test_launch_manager_route_wires_f4_launch_manager_session(app, tmp_path, monkeypatch):
    setup_attested_app(tmp_path, monkeypatch, attest=True)
    proc = setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-app")
    monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())
    monkeypatch.setattr(
        room_mod,
        "_read_opencode_live_state",
        lambda _sid, **_kw: {"idle_since": None, "tokens": None, "live_context": None, "last_turn_outcome": None},
    )

    store = Store.open(create=True)
    state_schema.ensure(store)
    app_schema.ensure(store)
    purge_schema.ensure(store)
    refusals_schema.ensure(store)
    try:
        counter = [0]
        oc_counter = [0]
        host_calls: list[tuple[str, dict[str, Any]]] = []

        class FakeHost:
            def call(self, method: str, **params: Any) -> dict[str, Any]:
                host_calls.append((method, dict(params)))
                if method == "launch":
                    counter[0] += 1
                    sid = f"cc-mgr-{counter[0]}"
                    pid = 7000 + counter[0]
                    write_proc_stat(proc, pid, 111)
                    with store.write("state") as tx:
                        tx.execute(
                            "INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, "
                            "close_on_done, pid, pid_start, boot_id, started_at, live_state, last_activity_at) "
                            "VALUES (?, 'claude', 'manager', 1, 0, 0, 0, ?, 111, 'boot-app', 1000.0, 'running', 1000.0)",
                            (sid, pid),
                        )
                    return {"session": sid}
                if method == "antigravity" and params.get("operation") == "launch":
                    counter[0] += 1
                    sid = f"agy-mgr-{counter[0]}"
                    pid = 8000 + counter[0]
                    write_proc_stat(proc, pid, 222)
                    with store.write("state") as tx:
                        tx.execute(
                            "INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, "
                            "close_on_done, pid, pid_start, boot_id, started_at, live_state, last_activity_at) "
                            "VALUES (?, 'antigravity', 'manager', 1, 0, 0, 0, ?, 222, 'boot-app', 1000.0, 'running', 1000.0)",
                            (sid, pid),
                        )
                    return {"session": sid}
                if method == "close_session" or (method == "antigravity" and params.get("operation") == "close"):
                    return {
                        "status": "already_absent",
                        "code": None,
                        "reason": "close",
                        "pids": [],
                        "scope": "identity_carrying_only",
                        "detail": "already_absent (test fixture)",
                        "unknown_proc_entries": [],
                    }
                return {"ok": True}

        def fake_oc_create(**_kw: Any) -> dict[str, Any]:
            oc_counter[0] += 1
            return {"id": f"ses_mgr_0000{oc_counter[0]}"}

        monkeypatch.setattr(oc_client, "oc_create_session", fake_oc_create)
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda _sid: (200, {}))
        srv = app(store=store, access_verifier=verifier(), host=FakeHost())

        # Loopback refused 403 dan_door_required.
        st, reply = srv.call("POST", "/api/launch-manager", {"operationId": "op-lb", "engine": "claude", "number": 1})
        assert (st, reply["status"]) == (403, "dan_door_required")

        # 1. Fresh Claude Manager seat (9h expects sid / session_id beside session).
        st, r1 = srv.call("POST", "/api/launch-manager", {
            "operationId": "op-claude-1", "engine": "claude", "model": "anthropic/claude-opus-5-5",
            "effort": "high", "number": 1, "body": "Manager boot"}, headers=dan_door())
        assert st == 200 and r1["session"] == "cc-mgr-1"
        assert r1["sid"] == "cc-mgr-1" and r1["session_id"] == "cc-mgr-1"
        assert r1["seat"] == "role:primary" and r1["seat_number"] == 1 and r1["deduped"] is False

        # Same operationId dedupes cleanly without starting another session.
        st, r1_dup = srv.call("POST", "/api/launch-manager", {
            "operationId": "op-claude-1", "engine": "claude", "number": 1}, headers=dan_door())
        assert st == 200 and r1_dup["deduped"] is True and r1_dup["sid"] == "cc-mgr-1"

        # New Manager while a live Manager holds role:primary is Dan's hand-over (§3.5 case 6): the new
        # OpenCode Manager takes the seat (seat_number=2) and the outgoing Claude Manager stays open.
        st, r2 = srv.call("POST", "/api/launch-manager", {
            "operationId": "op-oc-2", "engine": "opencode", "model": "openai/gpt-6.2-sol",
            "body": "OpenCode Manager"}, headers=dan_door())
        assert st == 200 and r2["engine"] == "opencode" and r2["sid"] == r2["session"] == "ses_mgr_00001"
        assert r2["seat_number"] == 2
        outgoing = Room.over(store).session("cc-mgr-1", live=False)["data"]
        assert outgoing["live_state"] == "running"  # §4.3: hand-over without handoff_close_outgoing leaves outgoing running

        # Close OpenCode Manager, then seat Antigravity Manager (seat_number=3).
        st, _ = srv.call("POST", "/api/session/close", {"targetRef": "ses_mgr_00001"}, headers=dan_door())
        assert st == 200
        st, r3 = srv.call("POST", "/api/launch-manager", {
            "operationId": "op-agy-3", "engine": "antigravity", "model": "antigravity/gemini-4-neon",
            "effort": "high", "body": "Neon Manager"}, headers=dan_door())
        assert st == 200 and r3["engine"] == "antigravity" and r3["sid"] == r3["session"] == "agy-mgr-2"
        assert r3["seat_number"] == 3
    finally:
        store.close()


def test_launch_manager_primary_opening_inserts_single_m1_row_verbatim(app, tmp_path, monkeypatch):
    """WO-2: POST /api/launch-manager with rendered `opening` + `name` inserts exactly 1 M1 row verbatim (no {N})."""
    setup_attested_app(tmp_path, monkeypatch, attest=True)
    proc = setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-app")
    monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())
    monkeypatch.setattr(
        room_mod,
        "_read_opencode_live_state",
        lambda _sid, **_kw: {"idle_since": None, "tokens": None, "live_context": None, "last_turn_outcome": None},
    )

    store = Store.open(create=True)
    state_schema.ensure(store)
    app_schema.ensure(store)
    purge_schema.ensure(store)
    refusals_schema.ensure(store)
    try:
        counter = [0]
        oc_counter = [0]
        launched_titles: list[tuple[str, str | None]] = []

        class FakeHost:
            def call(self, method: str, **params: Any) -> dict[str, Any]:
                if method == "launch":
                    counter[0] += 1
                    sid = f"cc-m1-{counter[0]}"
                    pid = 7500 + counter[0]
                    write_proc_stat(proc, pid, 111)
                    title = (params.get("start_args") or {}).get("title")
                    launched_titles.append(("claude", title))
                    with store.write("state") as tx:
                        tx.execute(
                            "INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, "
                            "close_on_done, pid, pid_start, boot_id, started_at, label, live_state, last_activity_at) "
                            "VALUES (?, 'claude', 'manager', 1, 0, 0, 0, ?, 111, 'boot-app', 1000.0, ?, 'running', 1000.0)",
                            (sid, pid, title),
                        )
                    return {"session": sid}
                if method == "antigravity" and params.get("operation") == "launch":
                    counter[0] += 1
                    sid = f"agy-m1-{counter[0]}"
                    pid = 8500 + counter[0]
                    write_proc_stat(proc, pid, 222)
                    title = (params.get("start_args") or {}).get("title")
                    launched_titles.append(("antigravity", title))
                    with store.write("state") as tx:
                        tx.execute(
                            "INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, "
                            "close_on_done, pid, pid_start, boot_id, started_at, label, live_state, last_activity_at) "
                            "VALUES (?, 'antigravity', 'manager', 1, 0, 0, 0, ?, 222, 'boot-app', 1000.0, ?, 'running', 1000.0)",
                            (sid, pid, title),
                        )
                    return {"session": sid}
                if method == "close_session" or (method == "antigravity" and params.get("operation") == "close"):
                    return {
                        "status": "already_absent", "code": None, "reason": "close", "pids": [],
                        "scope": "identity_carrying_only", "detail": "already_absent (test fixture)",
                        "unknown_proc_entries": [],
                    }
                return {"ok": True}

        def fake_oc_create(**kw: Any) -> dict[str, Any]:
            oc_counter[0] += 1
            launched_titles.append(("opencode", kw.get("title")))
            return {"id": f"ses_m1_0000{oc_counter[0]}"}

        monkeypatch.setattr(oc_client, "oc_create_session", fake_oc_create)
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda _sid: (200, {}))
        # Seed a stopped prior primary seat 430 so primary launches omit `number` just like Desktop and Phone (§2.1).
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, generation, "
                "covered_seq, close_on_done, started_at, live_state, last_activity_at, stop_act_generation) "
                "VALUES ('cc-prev-430', 'claude', 'manager', 'role:primary', 430, 0, 1, 0, 0, 900.0, 'stopped', 950.0, 1)"
            )
        srv = app(store=store, access_verifier=verifier(), host=FakeHost())

        cases = [
            ("op-m1-claude-1", "claude", {"model": "anthropic/claude-opus-5-5", "effort": "high"},
             "Manager-Session-431", "Greetings! This is Manager-Session-431.\n\nStart with the audit."),
            ("op-m1-oc-2", "opencode", {},
             "Manager-Session-432", "Greetings! This is Manager-Session-432.\n\nOpenCode crisis check."),
            ("op-m1-agy-3", "antigravity", {"model": "antigravity/gemini-4-neon", "effort": "high"},
             "Manager-Session-433", "Greetings! This is Manager-Session-433.\n\nNeon primary check."),
        ]
        for idx, (op_id, engine, extra, name, opening) in enumerate(cases, start=1):
            st, reply = srv.call("POST", "/api/launch-manager", {
                "operationId": op_id,
                "engine": engine,
                **extra,
                "name": name,
                "opening": opening,
            }, headers=dan_door())
            assert st == 200, (engine, st, reply)
            sid = reply["sid"]
            rows = [dict(r) for r in store.read("SELECT id, key, body FROM messages ORDER BY id")]
            assert len(rows) == idx, f"expected exactly 1 M1 row added for {engine}, got {rows}"
            m1 = rows[-1]
            assert m1["key"] == f"app:new-manager:{op_id}"
            assert m1["body"] == opening
            assert "{N}" not in m1["body"]
            assert launched_titles[-1] == (engine, name)

            # Same operationId dedupes without inserting a second message row.
            st_dup, dup = srv.call("POST", "/api/launch-manager", {
                "operationId": op_id,
                "engine": engine,
                **extra,
                "name": name,
                "opening": opening,
            }, headers=dan_door())
            assert st_dup == 200 and dup["deduped"] is True and dup["sid"] == sid
            assert len(store.read("SELECT id FROM messages")) == idx

            # Close before launching next primary engine.
            st_close, _ = srv.call("POST", "/api/session/close", {"targetRef": sid}, headers=dan_door())
            assert st_close == 200
    finally:
        store.close()


def test_reconnect_resumes_only_gone_unpurged_claude_and_neon(app, engine_store):
    rows = {
        "cc-gone": session_row("cc-gone"),
        "cc-stopped": session_row("cc-stopped", live_state="stopped", stop_act_generation=3, ended_by_act=True),
        "cc-alive": session_row("cc-alive", process="alive"),
        "cc-purged": session_row("cc-purged", live_state="stopped", stop_act_generation=3, ended_by_act=True, purge_state="purged"),
        "cc-stale": session_row("cc-stale", generation=4),
        "ses-opencode": session_row("ses-opencode", engine="opencode"),
        "agy-gone": session_row("agy-gone", engine="antigravity"),
    }
    room = RoomDouble(rows)
    resumed = []

    def fake_resume(sid, **kw):
        resumed.append((sid, kw["expect_generation"], kw["live_replacement"], kw["attested_actor"], kw["door"]))
        return {"session": sid, "generation": kw["expect_generation"] + 1}

    dan = app(store=engine_store, room=room, access_verifier=verifier(), resume_session=fake_resume)

    def reconnect(sid, generation):
        return dan.call("POST", "/api/claude/reconnect",
                        {"targetRef": sid, "generation": generation}, headers=dan_door())

    status, reply = reconnect("cc-stale", 3)
    assert (status, reply["status"]) == (409, "stale_generation")
    status, reply = reconnect("cc-alive", 3)
    assert (status, reply["status"]) == (409, "process_alive"), "an alive process is never resumed twice"
    # §5.1 / §6.2: only purged refuses 409 target_deleted; stopped non-purged resumes (§4.3).
    status, reply = reconnect("cc-purged", 3)
    assert (status, reply["status"]) == (409, "target_deleted")
    status, reply = reconnect("ses-opencode", 3)
    assert (status, reply["status"]) == (409, "wrong_engine"), "Reconnect is Claude and Antigravity only"
    status, reply = reconnect("cc-gone", 3)
    assert status == 200 and reply["result"]["generation"] == 4
    status, reply = reconnect("cc-stopped", 3)
    assert status == 200 and reply["result"]["generation"] == 4
    status, reply = reconnect("agy-gone", 3)
    assert status == 200 and reply["result"]["generation"] == 4
    assert resumed == [
        ("cc-gone", 3, False, True, "cloudflare_access:" + EMAIL),
        ("cc-stopped", 3, False, True, "cloudflare_access:" + EMAIL),
        ("agy-gone", 3, False, True, "cloudflare_access:" + EMAIL),
    ]

    loopback = app(store=engine_store, room=room, resume_session=fake_resume)
    status, reply = loopback.call("POST", "/api/claude/reconnect", {"targetRef": "cc-gone", "generation": 3})
    assert (status, reply["status"]) == (403, "dan_door_required")
    assert room.calls == [("session", sid) for sid in
                          ("cc-stale", "cc-alive", "cc-purged", "ses-opencode", "cc-gone", "cc-stopped", "agy-gone")], \
        "each press read its recorded row; the loopback press was refused a Dan door before any read"
