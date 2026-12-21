"""L4 App consumer proofs for LOCKED spec [ap:40QKKD] rev 3 (lock [ap:3JEL1B]).

Every proof exercises real production seams over a private tmp_path Store, real Room.over(store),
real Mail(store), and real server.Handler over loopback HTTP (zero mocks of Core SQL, zero live
store reads). Written against the locked §2-§6 Core contract (live_state, last_activity_at,
stop_act_generation / ended_by_act, purge_state, Room.running_sessions, Room.stopped_sessions,
Room.stood_down, and the one stop door oc_seat.stop_session).

Only external host/engine process transport (and L1's oc_seat doors on the pre-L1 Phase 2 base)
are injected on the AppServer fixture, matching test_app_send_and_operations.py.
"""
from __future__ import annotations

import inspect
import sys
from pathlib import Path
from typing import Any

import pytest

WT_TESTS = Path(__file__).resolve().parent
WT_PANE = WT_TESTS.parent
WT_ROOT = WT_PANE.parent
for _p in (str(WT_TESTS), str(WT_PANE), str(WT_ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import scratch_settings  # noqa: E402,F401  (install scratch Library/locks before any pane import)
import claude_accounts  # noqa: E402
import claude_live  # noqa: E402
import history_archive  # noqa: E402
import native_status  # noqa: E402
import oc_backend  # noqa: E402
import pane_room  # noqa: E402
import server  # noqa: E402
import standing_agents  # noqa: E402
import view_writer  # noqa: E402
from engine import room as room_mod  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.operations import schema as ops_schema  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.refusals import schema as refusals_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
from test_app_send_and_operations import (  # noqa: E402
    AppServer,
    EMAIL,
    dan_door,
    setup_attested_app,
    setup_fake_proc,
    verifier,
    write_proc_stat,
)

BOOT_ID = "boot-lifecycle-l4"


def _open_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Store, Path]:
    setup_attested_app(tmp_path, monkeypatch, attest=True)
    proc = setup_fake_proc(tmp_path, monkeypatch, boot_id=BOOT_ID)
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
    ops_schema.ensure(store)
    return store, proc


def _insert_session(
    store: Store,
    proc: Path,
    sid: str,
    *,
    engine: str = "claude",
    role: str = "manager",
    live_state: str = "running",
    stop_act_generation: int | None = None,
    last_activity_at: float = 1700000100.0,
    started_at: float = 1700000000.0,
    generation: int | None = 1,
    pid: int | None = None,
    alive: bool = False,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    program: str | None = None,
    socket: str | None = None,
    transcript_path: str | None = None,
    login: str | None = None,
) -> None:
    eff_gen = None if engine == "opencode" else generation
    if pid is not None and alive:
        write_proc_stat(proc, pid, 500 + pid)
    pid_start = (500 + pid) if pid is not None else None
    boot_id = BOOT_ID if pid is not None else None
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, program, socket, "
            "generation, covered_seq, close_on_done, pid, pid_start, boot_id, started_at, "
            "transcript_path, login, live_state, last_activity_at, stop_act_generation) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                sid,
                engine,
                role,
                seat,
                seat_number,
                holds_seat,
                program,
                socket,
                eff_gen,
                pid,
                pid_start,
                boot_id,
                started_at,
                transcript_path,
                login,
                live_state,
                last_activity_at,
                stop_act_generation,
            ),
        )


def _insert_purge(store: Store, sid: str, *, engine: str, state: str) -> None:
    with store.write("purge") as tx:
        tx.execute(
            "INSERT INTO purges (target, engine, state, plan_count, plan_notice_key, members_json) "
            "VALUES (?, ?, ?, 0, ?, ?)",
            (
                sid,
                engine,
                state,
                f"purge-plan:{sid}" if state == "planned" else None,
                "[]" if state in ("deleting", "purged") else None,
            ),
        )


@pytest.fixture
def app():
    started: list[AppServer] = []

    def start(**owners: Any) -> AppServer:
        instance = AppServer(**owners)
        started.append(instance)
        return instance

    yield start
    for instance in started:
        instance.close()


def test_p1_app_send_resumes_or_delivers_stopped_sessions_across_all_three_engines(app, tmp_path, monkeypatch):
    """§9 P1 App case / §5.1 / §4.3: POST /api/send resumes or delivers to stopped sessions on all three engines."""
    store, proc = _open_store(tmp_path, monkeypatch)
    try:
        cc_stopped = "cc-p1stop01-1111-4222-8333-444444444401"
        agy_stopped = "agy-p1stop02-1111-4222-8333-444444444402"
        oc_stopped = "ses_p1stop0000000003"
        cc_planned = "cc-p1plan04-1111-4222-8333-444444444404"
        cc_running = "cc-p1live05-1111-4222-8333-444444444405"

        _insert_session(
            store, proc, cc_stopped, engine="claude", live_state="stopped",
            generation=2, stop_act_generation=2, pid=5101, alive=False,
        )
        _insert_session(
            store, proc, agy_stopped, engine="antigravity", live_state="stopped",
            generation=3, stop_act_generation=3, pid=5102, alive=False,
        )
        _insert_session(
            store, proc, oc_stopped, engine="opencode", live_state="stopped",
            generation=None, stop_act_generation=None, pid=None, alive=False,
        )
        _insert_session(
            store, proc, cc_planned, engine="claude", live_state="stopped",
            generation=4, stop_act_generation=4, pid=5104, alive=False,
        )
        _insert_purge(store, cc_planned, engine="claude", state="planned")
        _insert_session(
            store, proc, cc_running, engine="claude", live_state="running",
            generation=1, stop_act_generation=None, pid=5105, alive=True,
        )

        resumed: list[tuple[str, int | None, bool, str | None, int]] = []

        def spy_resume(sid: str, **kw: Any) -> dict[str, Any]:
            # Verify Mail row for this message has not been inserted yet when resume runs.
            existing = store.read('SELECT id FROM messages WHERE "to" = ?', (sid,))
            resumed.append((sid, kw["expect_generation"], kw["attested_actor"], kw["door"], len(existing)))
            gen = kw["expect_generation"]
            return {"session": sid, "generation": (gen + 1) if isinstance(gen, int) else None}

        srv = app(store=store, access_verifier=verifier(), resume_session=spy_resume)

        # 1. Stopped Claude, stopped Neon, and stopped planned-purge Claude all resume synchronously before Mail insert.
        for idx, (sid, exp_gen) in enumerate(((cc_stopped, 2), (agy_stopped, 3), (cc_planned, 4)), start=1):
            st, reply = srv.call(
                "POST",
                "/api/send",
                {"target": f"session:{sid}", "messageUuid": f"p1-app-host-{idx}", "submitted": f"wake {sid}"},
                headers=dan_door(),
            )
            assert st == 200, (sid, st, reply)
            assert reply["created"] is True
            stored = Room.over(store).message(reply["message"]["id"])["data"]
            assert stored["to"] == sid
            assert stored["author_kind"] == "dan_app"
            assert (sid, exp_gen, True, "cloudflare_access:" + EMAIL, 0) in resumed

        # 2. Stopped OpenCode session resumes synchronously before Mail insert (Conductor answer 4 / §4.3)
        #    and commits bare <sid> to Mail (never 409 target_closed).
        st_oc, reply_oc = srv.call(
            "POST",
            "/api/send",
            {"target": f"session:{oc_stopped}", "messageUuid": "p1-app-oc-1", "submitted": "wake opencode"},
            headers=dan_door(),
        )
        assert st_oc == 200, (st_oc, reply_oc)
        assert reply_oc["created"] is True
        stored_oc = Room.over(store).message(reply_oc["message"]["id"])["data"]
        assert stored_oc["to"] == oc_stopped
        assert (oc_stopped, None, True, "cloudflare_access:" + EMAIL, 0) in resumed

        # 3. Running alive Claude session delivers directly without calling resume_session.
        resumed_before_live = list(resumed)
        st_live, reply_live = srv.call(
            "POST",
            "/api/send",
            {"target": f"session:{cc_running}", "messageUuid": "p1-app-live-1", "submitted": "ping live"},
            headers=dan_door(),
        )
        assert st_live == 200 and reply_live["created"] is True
        assert resumed == resumed_before_live, "running alive session must never invoke resume_session"
    finally:
        store.close()


def test_send_refuses_purged_sessions_409_target_deleted_across_all_engines(app, tmp_path, monkeypatch):
    """§5.1 / §6.2: purged targets on every engine answer 409 target_deleted before resume or Mail insert."""
    store, proc = _open_store(tmp_path, monkeypatch)
    try:
        purged = (
            ("cc-purged01-1111-4222-8333-444444444401", "claude", 2, 5201),
            ("agy-purged02-1111-4222-8333-444444444402", "antigravity", 2, 5202),
            ("ses_purged0000000003", "opencode", None, None),
        )
        for sid, engine, gen, pid in purged:
            _insert_session(
                store, proc, sid, engine=engine, live_state="stopped",
                generation=gen, stop_act_generation=gen if engine != "opencode" else None,
                pid=pid, alive=False,
            )
            _insert_purge(store, sid, engine=engine, state="purged")

        resumed: list[str] = []

        def spy_resume(sid: str, **_kw: Any) -> dict[str, Any]:
            resumed.append(sid)
            return {"session": sid, "generation": 99}

        srv = app(store=store, access_verifier=verifier(), resume_session=spy_resume)
        for idx, (sid, _engine, _gen, _pid) in enumerate(purged, start=1):
            st, reply = srv.call(
                "POST",
                "/api/send",
                {"target": f"session:{sid}", "messageUuid": f"purged-{idx}", "submitted": "still there?"},
                headers=dan_door(),
            )
            assert st == 409, (sid, st, reply)
            assert reply["ok"] is False and reply["status"] == "target_deleted", (sid, reply)
            assert sid in reply["error"]
        assert resumed == [], "purged sessions must never invoke resume_session"
        assert store.read("SELECT id FROM messages") == [], "purged refusal must write zero Mail rows"
    finally:
        store.close()


def test_close_press_routes_through_the_one_stop_door(app, tmp_path, monkeypatch):
    """§4.1 / §8.2: POST /api/session/close delegates strictly to oc_seat.stop_session (stopped / already_stopped)."""
    store, proc = _open_store(tmp_path, monkeypatch)
    try:
        sid = "cc-stopdoor-1111-4222-8333-444444444401"
        _insert_session(store, proc, sid, engine="claude", live_state="running", generation=2, pid=5301, alive=True)

        # Verify Handler._close_press itself wires oc_seat.stop_session (never retired park_session / close_session).
        close_src = inspect.getsource(server.Handler._close_press)
        assert "stop_session" in close_src
        assert "park_session" not in close_src and "close_session" not in close_src

        calls: list[tuple[str, dict[str, Any]]] = []
        replies = iter([
            {"session": sid, "engine": "claude", "generation": 2, "status": "stopped", "changed": True},
            {"session": sid, "engine": "claude", "generation": 2, "status": "already_stopped", "changed": False},
        ])

        def fake_stop_session(target_sid: str, **kw: Any) -> dict[str, Any]:
            calls.append((target_sid, kw))
            return next(replies)

        # Loopback refuses 403 dan_door_required before calling stop_session.
        loopback = app(store=store, stop_session=fake_stop_session)
        st_lb, r_lb = loopback.call("POST", "/api/session/close", {"targetRef": sid})
        assert (st_lb, r_lb["status"]) == (403, "dan_door_required")
        assert calls == []

        # Missing session refuses 404 not_found before calling stop_session.
        dan = app(store=store, access_verifier=verifier(), stop_session=fake_stop_session)
        st_nf, r_nf = dan.call("POST", "/api/session/close", {"targetRef": "cc-missing"}, headers=dan_door())
        assert (st_nf, r_nf["status"]) == (404, "not_found")
        assert calls == []

        # First press -> stopped; second idempotent press -> already_stopped.
        st1, r1 = dan.call("POST", "/api/session/close", {"targetRef": sid}, headers=dan_door())
        assert (st1, r1["status"], r1["changed"]) == (200, "stopped", True)
        assert calls[0][0] == sid
        assert calls[0][1]["attested_actor"] is True
        assert calls[0][1]["door"] == "cloudflare_access:" + EMAIL

        st2, r2 = dan.call("POST", "/api/session/close", {"targetRef": sid}, headers=dan_door())
        assert (st2, r2["status"], r2["changed"]) == (200, "already_stopped", False)

        # SeatError(code="session_deleted") maps to HTTP 409, not 502.
        def deleted_stop(_sid: str, **_kw: Any) -> dict[str, Any]:
            raise oc_backend.SeatError("session deleted", oc_backend.EXIT_ERROR, code="session_deleted")

        dan_err = app(store=store, access_verifier=verifier(), stop_session=deleted_stop)
        st_del, r_del = dan_err.call("POST", "/api/session/close", {"targetRef": sid}, headers=dan_door())
        assert (st_del, r_del["status"]) == (409, "session_deleted")
    finally:
        store.close()


def test_running_and_stopped_views_read_running_sessions_and_stopped_sessions(app, tmp_path, monkeypatch):
    """§2.2 / §1.3 / §8.2: Running views read Room.running_sessions; Stopped view reads Room.stopped_sessions."""
    store, proc = _open_store(tmp_path, monkeypatch)
    try:
        _insert_session(
            store, proc, "cc-run-1", engine="claude", role="worker", live_state="running",
            generation=1, pid=5401, alive=True, last_activity_at=1700000300.0,
        )
        _insert_session(
            store, proc, "cc-stop-1", engine="claude", role="worker", live_state="stopped",
            generation=2, stop_act_generation=2, pid=5402, alive=False, last_activity_at=1700000100.0,
        )
        _insert_session(
            store, proc, "agy-run-1", engine="antigravity", role="worker", live_state="running",
            generation=1, pid=5403, alive=True, last_activity_at=1700000310.0,
        )
        _insert_session(
            store, proc, "agy-stop-1", engine="antigravity", role="worker", live_state="stopped",
            generation=1, stop_act_generation=1, pid=5404, alive=False, last_activity_at=1700000110.0,
        )
        _insert_session(
            store, proc, "ses_run00000001", engine="opencode", role="worker", live_state="running",
            generation=None, last_activity_at=1700000320.0,
        )
        _insert_session(
            store, proc, "ses_stop0000001", engine="opencode", role="worker", live_state="stopped",
            generation=None, last_activity_at=1700000120.0,
        )

        srv = app(store=store, antigravity_processes=lambda: [])

        # Running views include ONLY live_state == 'running'.
        st_cc, cc_open = srv.call("GET", "/api/claude/open-sessions")
        assert st_cc == 200 and [r["id"] for r in cc_open["sessions"]] == ["cc-run-1"]
        assert cc_open["count"] == 1

        st_cs, cs_list = srv.call("GET", "/api/claude/sessions")
        assert st_cs == 200 and [r["id"] for r in cs_list["sessions"]] == ["cc-run-1"]

        st_agy, agy_open = srv.call("GET", "/api/neon/sessions")
        assert st_agy == 200 and [r["id"] for r in agy_open["sessions"]] == ["agy-run-1"]
        assert agy_open["safeToSignIn"] is False  # agy-run-1 is alive

        # Stopped view reads Room.stopped_sessions across all engines and by engine filter.
        st_all, stopped_all = srv.call("GET", "/api/sessions/stopped")
        assert st_all == 200 and stopped_all["schemaVersion"] == 1 and stopped_all["engine"] is None
        assert {r["id"] for r in stopped_all["sessions"]} == {"cc-stop-1", "agy-stop-1", "ses_stop0000001"}
        assert stopped_all["count"] == 3
        for row in stopped_all["sessions"]:
            assert row["live_state"] == "stopped"
            for retired in ("close_requested_at", "close_requested_by", "parked_reason",
                            "parked_generation", "parked_at", "idle_at", "closed"):
                assert retired not in row, (row["id"], retired)

        st_flt, stopped_cc = srv.call("GET", "/api/sessions/stopped?engine=claude")
        assert st_flt == 200 and stopped_cc["engine"] == "claude"
        assert [r["id"] for r in stopped_cc["sessions"]] == ["cc-stop-1"] and stopped_cc["count"] == 1

        # Invalid engine -> 400; non-GET -> 404 (POST blocked by _admit_write) / 405 (HEAD); removed /api/sessions/parked -> 404.
        assert srv.call("GET", "/api/sessions/stopped?engine=bogus")[0] == 400
        assert srv.call("POST", "/api/sessions/stopped", {})[0] == 404
        assert srv.call("HEAD", "/api/sessions/stopped")[0] == 405
        assert srv.call("GET", "/api/sessions/parked")[0] == 404
        assert not hasattr(server.Handler, "_parked_sessions_route")
    finally:
        store.close()


def test_claude_reconnect_and_control_follow_live_state_ended_by_act_and_purge(app, tmp_path, monkeypatch):
    """§4.3 / §5.1 / §6.2: reconnect resumes stopped/crashed non-purged rows and refuses purged 409 target_deleted."""
    store, proc = _open_store(tmp_path, monkeypatch)
    try:
        cc_stopped = "cc-rec01-1111-4222-8333-444444444401"
        agy_crashed = "agy-rec02-1111-4222-8333-444444444402"
        cc_purged = "cc-rec03-1111-4222-8333-444444444403"
        cc_alive_run = "cc-rec04-1111-4222-8333-444444444404"
        cc_alive_stopping = "cc-rec05-1111-4222-8333-444444444405"

        _insert_session(
            store, proc, cc_stopped, engine="claude", live_state="stopped",
            generation=3, stop_act_generation=3, pid=5501, alive=False,
        )
        _insert_session(
            store, proc, agy_crashed, engine="antigravity", live_state="stopped",
            generation=3, stop_act_generation=None, pid=5502, alive=False,
        )
        _insert_session(
            store, proc, cc_purged, engine="claude", live_state="stopped",
            generation=3, stop_act_generation=3, pid=5503, alive=False,
        )
        _insert_purge(store, cc_purged, engine="claude", state="purged")
        _insert_session(
            store, proc, cc_alive_run, engine="claude", live_state="running",
            generation=3, stop_act_generation=None, pid=5504, alive=True,
        )
        _insert_session(
            store, proc, cc_alive_stopping, engine="claude", live_state="running",
            generation=3, stop_act_generation=3, pid=5505, alive=True,
        )

        resumed: list[str] = []
        host_calls: list[tuple[str, dict[str, Any]]] = []

        def fake_resume(sid: str, **kw: Any) -> dict[str, Any]:
            resumed.append(sid)
            return {"session": sid, "generation": kw["expect_generation"] + 1}

        class FakeHost:
            def call(self, method: str, **params: Any) -> dict[str, Any]:
                host_calls.append((method, params))
                return {"ok": True}

        dan = app(store=store, access_verifier=verifier(), resume_session=fake_resume, host=FakeHost())

        # Reconnect succeeds for act-stopped gone Claude and crashed gone Neon.
        for sid in (cc_stopped, agy_crashed):
            st, reply = dan.call(
                "POST", "/api/claude/reconnect", {"targetRef": sid, "generation": 3}, headers=dan_door(),
            )
            assert st == 200 and reply["result"]["generation"] == 4, (sid, st, reply)
        assert resumed == [cc_stopped, agy_crashed]

        # Reconnect refuses purged 409 target_deleted and alive 409 process_alive.
        st_p, r_p = dan.call(
            "POST", "/api/claude/reconnect", {"targetRef": cc_purged, "generation": 3}, headers=dan_door(),
        )
        assert (st_p, r_p["status"]) == (409, "target_deleted")

        st_a, r_a = dan.call(
            "POST", "/api/claude/reconnect", {"targetRef": cc_alive_run, "generation": 3}, headers=dan_door(),
        )
        assert (st_a, r_a["status"]) == (409, "process_alive")

        # Control interrupt succeeds on running alive row, refuses purged (target_deleted) and stopping/stopped (session_stopped).
        st_ok, _ = dan.call(
            "POST", "/api/claude/control",
            {"targetRef": cc_alive_run, "generation": 3, "operation": "interrupt"},
            headers=dan_door(),
        )
        assert st_ok == 200 and len(host_calls) == 1

        st_cp, r_cp = dan.call(
            "POST", "/api/claude/control",
            {"targetRef": cc_purged, "generation": 3, "operation": "interrupt"},
            headers=dan_door(),
        )
        assert (st_cp, r_cp["status"]) == (409, "target_deleted")

        for sid in (cc_stopped, cc_alive_stopping):
            st_cs, r_cs = dan.call(
                "POST", "/api/claude/control",
                {"targetRef": sid, "generation": 3, "operation": "interrupt"},
                headers=dan_door(),
            )
            assert (st_cs, r_cs["status"]) == (409, "session_stopped"), (sid, st_cs, r_cs)
        assert len(host_calls) == 1
    finally:
        store.close()


def test_claude_facade_capabilities_and_lifecycle_follow_live_state_ended_by_act_and_purge(tmp_path, monkeypatch):
    """§2.2 / §8.2: ClaudeFacade capabilities, lifecycle word, and reconnect blockers over real Room.session rows."""
    store, proc = _open_store(tmp_path, monkeypatch)
    try:
        cases = (
            ("cc-cap-run", "running", None, 5601, True, None),
            ("cc-cap-draining", "running", 2, 5602, True, None),     # slow stop reconciled running; ended_by_act True
            ("cc-cap-stop-alive", "stopped", 2, 5603, True, None),   # act-stopped, process still alive
            ("cc-cap-stop-gone", "stopped", 2, 5604, False, None),   # act-stopped, process gone -> reconnectable
            ("cc-cap-crashed", "stopped", None, 5605, False, None),  # crashed -> reconnectable
            ("cc-cap-planned", "stopped", 2, 5606, False, "planned"),
            ("cc-cap-purged", "stopped", 2, 5607, False, "purged"),
        )
        for sid, ls, sag, pid, alive, pstate in cases:
            _insert_session(
                store, proc, sid, engine="claude", role="manager", live_state=ls,
                generation=2, stop_act_generation=sag, pid=pid, alive=alive,
                transcript_path=f"/tmp/{sid}.jsonl",
            )
            if pstate is not None:
                _insert_purge(store, sid, engine="claude", state=pstate)

        room = Room.over(store)

        def row_for(sid: str) -> dict[str, Any]:
            data = room.session(sid)["data"]
            return {**data, "role": "Manager"}

        run_r = row_for("cc-cap-run")
        assert claude_live.ClaudeFacade._capabilities(run_r)["controls"] is True
        assert claude_live.ClaudeFacade._capabilities(run_r)["nativeInput"] is True
        assert claude_live.ClaudeFacade._capabilities(run_r)["reconnect"] is False
        assert claude_live.ClaudeFacade._lifecycle_word(run_r) == "live"

        # Slow-stopping or act-stopped with process still alive: no controls, no nativeInput, no reconnect, pending.
        for sid in ("cc-cap-draining", "cc-cap-stop-alive"):
            r = row_for(sid)
            caps = claude_live.ClaudeFacade._capabilities(r)
            assert (caps["controls"], caps["nativeInput"], caps["reconnect"]) == (False, False, False), sid
            assert claude_live.ClaudeFacade._lifecycle_word(r) == "pending", sid

        # Act-stopped, crashed, and planned-purge gone Managers are all reconnectable (sleeping).
        for sid in ("cc-cap-stop-gone", "cc-cap-crashed", "cc-cap-planned"):
            r = row_for(sid)
            caps = claude_live.ClaudeFacade._capabilities(r)
            assert (caps["controls"], caps["nativeInput"], caps["reconnect"]) == (False, False, True), sid
            assert claude_live.ClaudeFacade._lifecycle_word(r) == "sleeping", sid
            assert claude_live.ClaudeFacade._reconnect_blockers(r) == [], sid

        # Purged Manager is ended and not reconnectable.
        purged_r = row_for("cc-cap-purged")
        caps_p = claude_live.ClaudeFacade._capabilities(purged_r)
        assert (caps_p["controls"], caps_p["nativeInput"], caps_p["reconnect"]) == (False, False, False)
        assert claude_live.ClaudeFacade._lifecycle_word(purged_r) == "ended"
        assert claude_live.ClaudeFacade._reconnect_blockers(purged_r), "purged row must name a reconnect blocker"
    finally:
        store.close()


def test_standing_agents_role_reading_uses_live_state_ended_by_act_stood_down_and_purge(tmp_path, monkeypatch):
    """§2.2 / §4.3 / §5.1 / §9 P11: standing_agents._role_reading reads real Room.session and Room.stood_down."""
    store, proc = _open_store(tmp_path, monkeypatch)
    try:
        # Primary actor row needed for standing_stand_downs foreign key.
        _insert_session(
            store, proc, "cc-primary-actor", engine="claude", role="manager",
            seat="role:primary", seat_number=1, holds_seat=1, live_state="running", pid=5700, alive=True,
        )

        # 1. Running alive inbox holder -> covering.
        _insert_session(
            store, proc, "agy-inbox-1", engine="antigravity", role="standing",
            seat="role:inbox", seat_number=1, holds_seat=1, live_state="running", generation=1, pid=5701, alive=True,
        )
        room = Room.over(store)
        covering = standing_agents._role_reading(room, "inbox")
        assert covering["status"] == "covering" and covering["reason"] is None

        # 2. Act-stopped inbox holder (NOT stood down) -> stopped, wakes on a message, status in WORDS.
        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET live_state = 'stopped', stop_act_generation = 1, pid = 5799 WHERE id = 'agy-inbox-1'"
            )
        act_stopped = standing_agents._role_reading(room, "inbox")
        assert act_stopped["status"] == "stopped" and act_stopped["status"] in standing_agents.WORDS
        assert "wake" in (act_stopped["reason"] or "").lower()

        # 3. Stood-down inbox holder (standing_stand_downs row for seat_number=1) -> stopped, stood down (not waking).
        with store.write("operations") as tx:
            tx.execute(
                "INSERT INTO standing_stand_downs (seat, seat_number, stood_down_at, stood_down_by) "
                "VALUES ('role:inbox', 1, 1700000200.0, 'cc-primary-actor')"
            )
        stood = standing_agents._role_reading(room, "inbox")
        assert stood["status"] == "stopped" and stood["status"] in standing_agents.WORDS
        assert "stood down" in (stood["reason"] or "").lower()
        assert "wake" not in (stood["reason"] or "").lower()

        # 4. Crashed allocator holder (not stood down, not ended_by_act, process gone) -> stopped, process is gone.
        _insert_session(
            store, proc, "cc-alloc-1", engine="claude", role="standing",
            seat="role:allocator", seat_number=2, holds_seat=1, live_state="stopped",
            generation=1, stop_act_generation=None, pid=5798, alive=False,
        )
        crashed = standing_agents._role_reading(room, "allocator")
        assert crashed["status"] == "stopped" and crashed["reason"] == "its holder process is gone"

        # 5. Purged desk holder -> stopped, deleted.
        _insert_session(
            store, proc, "cc-desk-1", engine="claude", role="standing",
            seat="role:desk", seat_number=3, holds_seat=1, live_state="stopped",
            generation=1, stop_act_generation=1, pid=5797, alive=False,
        )
        _insert_purge(store, "cc-desk-1", engine="claude", state="purged")
        purged = standing_agents._role_reading(room, "desk")
        assert purged["status"] == "stopped" and "deleted" in (purged["reason"] or "").lower()
    finally:
        store.close()


def test_history_select_copy_and_room_consumers_use_running_sessions_and_live_state(tmp_path, monkeypatch):
    """§2.2 / §8.2: select_copy, claude_accounts, native_status, pane_room, view_writer, claude_live use new contract."""
    store, proc = _open_store(tmp_path, monkeypatch)
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, started_at, lifecycle) "
                "VALUES ('[ap:PRG123]', 'quick', 'Lifecycle test', 1700000000.0, 'open')"
            )

        _insert_session(
            store, proc, "cc-mgr-run", engine="claude", role="manager", live_state="running",
            generation=1, pid=5801, alive=True, login="alpha", socket="[ap:SCK123]", program="[ap:PRG123]",
            transcript_path=None,
        )
        _insert_session(
            store, proc, "cc-mgr-stop-nopath", engine="claude", role="manager", live_state="stopped",
            generation=1, stop_act_generation=1, pid=5802, alive=False, login="beta",
            socket="[ap:SCK123]", program="[ap:PRG123]", transcript_path=None,
        )
        _insert_session(
            store, proc, "cc-stop-withpath", engine="claude", role="worker", live_state="stopped",
            generation=1, stop_act_generation=1, pid=5803, alive=False, transcript_path="/tmp/live.jsonl",
        )
        _insert_session(
            store, proc, "cc-purged-withpath", engine="claude", role="worker", live_state="stopped",
            generation=1, stop_act_generation=1, pid=5804, alive=False, transcript_path="/tmp/purged.jsonl",
        )
        _insert_purge(store, "cc-purged-withpath", engine="claude", state="purged")
        _insert_session(
            store, proc, "ses_ocrun00001", engine="opencode", role="worker", live_state="running",
            generation=None, socket="[ap:SCK123]", program="[ap:PRG123]",
        )
        _insert_session(
            store, proc, "ses_ocstop0001", engine="opencode", role="worker", live_state="stopped",
            generation=None, socket="[ap:SCK123]", program="[ap:PRG123]",
        )

        room = Room.over(store)

        # 1. history_archive.select_copy over real Room.session rows (zero close_requested_at dependency).
        assert history_archive.select_copy("claude:cc-mgr-run", room.session("cc-mgr-run")["data"])["copy"] == "live"
        assert history_archive.select_copy("claude:cc-mgr-stop-nopath", room.session("cc-mgr-stop-nopath")["data"])["copy"] == "historical"
        assert history_archive.select_copy("claude:cc-stop-withpath", room.session("cc-stop-withpath")["data"])["copy"] == "live"
        assert history_archive.select_copy("claude:cc-purged-withpath", room.session("cc-purged-withpath")["data"])["copy"] == "historical"
        assert history_archive.select_copy("opencode:ses_ocstop0001", room.session("ses_ocstop0001")["data"])["copy"] == "live"

        # 2. claude_accounts._running_accounts counts ONLY running Claude/Neon rows via Room.running_sessions.
        acct_counts = claude_accounts.AccountSwitch()._running_accounts(room)
        assert acct_counts == {"accounts": [{"label": "alpha", "count": 1}], "complete": True, "unrecorded": 0}

        # 3. native_status.NativeStatus counts ONLY running OpenCode rows via Room.running_sessions(engine='opencode').
        ns_store = Store.open()
        ns = native_status.NativeStatus(
            host_health=lambda: {"ok": True, "health": {"protocol_version": 1}, "latencyMs": 1},
            opencode=lambda: {"ok": True, "info": {"version": "2.5.1"}, "latencyMs": 1},
            room=lambda: Room.over(ns_store),
            clock=lambda: 1800000000.0,
        )
        code, payload = ns.status()
        assert code == 200 and payload["reading"]["opencode"]["activeSessions"] == 1
        assert payload["reading"]["opencode"]["activeError"] is None

        # 4. pane_room.drain_socket and drain_program_sessions return ONLY running sessions.
        sock_items, _ = pane_room.drain_socket(room, "[ap:SCK123]")
        assert {r["id"] for r in sock_items} == {"cc-mgr-run", "ses_ocrun00001"}
        prog_row, prog_items, _ = pane_room.drain_program_sessions(room, "[ap:PRG123]")
        assert prog_row is not None and {r["id"] for r in prog_items} == {"cc-mgr-run", "ses_ocrun00001"}

        # 5. view_writer.RoomWriterSources.sessions_for_socket reads Room.running_sessions(socket=H).
        vw = view_writer.RoomWriterSources(room=lambda: room)
        candidates = vw.sessions_for_socket("[ap:SCK123]")
        assert {c["id"] for c in candidates} == {"cc-mgr-run", "ses_ocrun00001"}

        # 6. claude_live.room_open_managers returns ONLY running Managers via Room.running_sessions(role='manager').
        mgrs = claude_live.room_open_managers()
        assert [r["id"] for r in mgrs] == ["cc-mgr-run"]
    finally:
        store.close()


def test_browser_js_drops_retired_park_and_flag_fields_for_live_state_and_stopped_view():
    """§8.2 / §1.3 / DECISION [ap:4RDVUA]: app.js, m.js, sessions.js, index.html, and v2-programs-pane.js use locked contract."""
    app_js = (WT_PANE / "static/app.js").read_text(encoding="utf-8")
    m_js = (WT_PANE / "static/m.js").read_text(encoding="utf-8")
    sessions_js = (WT_PANE / "static/sessions.js").read_text(encoding="utf-8")
    index_html = (WT_PANE / "static/index.html").read_text(encoding="utf-8")
    v2_pane_js = (WT_ROOT / "manager-v2/static/v2-programs-pane.js").read_text(encoding="utf-8")

    for name, src in (("app.js", app_js), ("m.js", m_js), ("sessions.js", sessions_js)):
        for retired in ("close_requested_at", "parked_reason", "parkBadge", "/api/sessions/parked", "already_closed"):
            assert retired not in src, f"{name} still references retired {retired!r}"

    assert "/api/sessions/stopped" in app_js
    assert "stopped-session-summary" in app_js and "stopped-session-list" in app_js
    assert 'id="stopped-session-summary"' in index_html and 'id="stopped-session-list"' in index_html
    assert "parked-session-summary" not in index_html and "parked-session-list" not in index_html
    assert "already_stopped" in app_js and "already_stopped" in m_js
    for name, src in (("app.js", app_js), ("m.js", m_js), ("sessions.js", sessions_js)):
        assert "live_state" in src and "purge_state" in src, f"{name} missing live_state/purge_state projection"
    assert "close_requested_at" not in v2_pane_js
    assert "live_state" in v2_pane_js and "last_activity_at" in v2_pane_js


def test_manager_v2_reader_uses_running_sessions_and_live_state_projections(tmp_path, monkeypatch):
    """DECISION [ap:4RDVUA] / §2.2: manager-v2/reader.py uses Room.running_sessions, Room.sessions(live_state=...), and live_state facts."""
    import importlib

    if str(WT_ROOT) not in sys.path:
        sys.path.insert(0, str(WT_ROOT))
    v2_reader = importlib.import_module("manager-v2.reader")
    from engine.mark import schema as mark_schema

    store, proc = _open_store(tmp_path, monkeypatch)
    mark_schema.ensure(store)
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, started_at, lifecycle) "
                "VALUES ('[ap:V2L401]', 'quick', 'V2 lifecycle test', 1700000000.0, 'open')"
            )
        _insert_session(
            store, proc, "cc-v2-mgr-run", engine="claude", role="manager", seat="role:primary",
            seat_number=10, holds_seat=1, live_state="running", generation=1, pid=5901, alive=True,
            last_activity_at=1700000500.0,
        )
        _insert_session(
            store, proc, "cc-v2-wrk-run", engine="claude", role="worker", program="[ap:V2L401]",
            live_state="running", generation=1, pid=5902, alive=True, last_activity_at=1700000400.0,
        )
        _insert_session(
            store, proc, "cc-v2-wrk-stop", engine="claude", role="worker", program="[ap:V2L401]",
            live_state="stopped", generation=2, stop_act_generation=2, pid=5903, alive=False,
            last_activity_at=1700000200.0,
        )
        _insert_purge(store, "cc-v2-wrk-stop", engine="claude", state="planned")

        room = Room.over(store)

        # session_meta projects live_state, ended_by_act, purge_state, last_activity_at; omits retired keys.
        meta_stop = v2_reader.session_meta(room.session("cc-v2-wrk-stop", live=False)["data"])
        assert meta_stop["live_state"] == "stopped"
        assert meta_stop["ended_by_act"] is True
        assert meta_stop["purge_state"] == "planned"
        assert meta_stop["last_activity_at"] == 1700000200.0
        assert meta_stop["state"] == "closed"
        for retired in ("close_requested_at", "parked_reason", "parked_at"):
            assert retired not in meta_stop

        # programs_payload lists only running sessions via Room.running_sessions().
        progs = v2_reader.programs_payload(room)
        prog_entry = next(p for p in progs["programs"] if p["handle"] == "[ap:V2L401]")
        assert [s["id"] for s in prog_entry["sessions"]] == ["cc-v2-wrk-run"]

        # program_sessions_payload(scope='closed'|'open') maps onto Room.sessions(live_state='stopped'|'running').
        closed_page = v2_reader.program_sessions_payload(room, "[ap:V2L401]", scope="closed")
        assert [s["id"] for s in closed_page["sessions"]] == ["cc-v2-wrk-stop"]
        open_page = v2_reader.program_sessions_payload(room, "[ap:V2L401]", scope="open")
        assert [s["id"] for s in open_page["sessions"]] == ["cc-v2-wrk-run"]

        # managers_payload lists running managers via Room.running_sessions(role=...).
        mgrs = v2_reader.managers_payload(room)
        assert [m["id"] for m in mgrs["managers"]] == ["cc-v2-mgr-run"]
        assert mgrs["managers"][0]["live_state"] == "running"
    finally:
        store.close()
