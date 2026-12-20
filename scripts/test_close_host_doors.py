"""Close stream 2 (Host + oc-park + CLI doors) for spec [ap:8A9S5O] rev 14.

Private in-memory stores, fake /proc and stub hosts only; zero live-store, host or service touches. Covers: the
`idle_at` writers and the any-park fence in `sessions.record_process` / `record_output`; the fail-closed
`[park].idle_s` reader; `oc_park`'s attestation, phase-1 idle parks and phase-2 stop retry; the everyday-close door
`oc_seat.park_session` (park then the owed stop; the Defect-3 retry on a flagged row; not known refused);
`oc_seat.resume_session`'s authority-first OpenCode branches and the login watch's parked refusal;
`close_covered` over the active read; `inspect_recipient` (everyday closed, idle held); the conductor fence; and
`next_generation`'s idle wake, which is not a crash recovery (no X20, no recovered_generations caller).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from engine import identity
from engine.msg import worker
from engine.room import Room
import engine.state as engine_state
from engine.state import StateRefused, messages, resume_write_modules, sessions
from test_close_core_park import OC_PARK_ACTOR, _Reader, _park
from test_engine_state_writers import (
    _open_store,
    _reg_mod,
    _seed_session,
    _setup_cgroup,
    _setup_fake_proc,
    _write_ownership_toml,
)

LOGIN_WATCH_ACTOR = (
    '[[non_session_actors]]\nid = "job:oc-login-watch"\nkind = "job"\nunit = "oc-login-watch.service"\n'
    'acts = ["own_failure", "login_resume"]\n\n'
)


def _cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, unit: str = "oc-park", x1: list | None = None,
         x20: list | None = None, x20_raise: str | None = None) -> None:
    """Fake F5/F2 fillers recording X1/X20/X22 and an ownership file listing job:oc-park and job:oc-login-watch."""
    mod_name = "_test_close_host_fillers"
    _setup_cgroup(tmp_path, monkeypatch, unit)

    def _x20(tx: Any, **kw: Any) -> None:
        if x20 is not None:
            x20.append(kw)
        if x20_raise is not None:
            raise StateRefused(x20_raise, "test X20 refusal")

    _reg_mod(
        monkeypatch,
        mod_name,
        {
            "make_f5": lambda ctx: {
                "X22": lambda tx, **kw: None,
                "X1": lambda tx, **kw: x1.append(kw) if x1 is not None else None,
                "X20": _x20,
            },
            "make_f2": lambda ctx: {"X6": lambda tx, **kw: None},
        },
    )
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X1", "X20", "X22"]\n\n'
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\ninterfaces = ["X6"]\n'
        ),
        extra_actors_toml=OC_PARK_ACTOR + LOGIN_WATCH_ACTOR,
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)


class _Host:
    """Stub host connection: records every call and answers a structured stop success."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call(self, method: str, **kw: Any) -> dict[str, Any]:
        self.calls.append((method, kw))
        return {"status": "orphans_ended", "generation": 9}


def _store() -> Any:
    from engine.warm import schema as warm_schema

    store = _open_store()
    warm_schema.ensure(store)
    return store


def _row(store: Any, sid: str, cols: str) -> tuple:
    return tuple(store.read(f"SELECT {cols} FROM sessions WHERE id = ?", (sid,))[0])


# ---------------------------------------------------------------- idle_at writers and the any-park fence


def test_record_process_writes_idle_at_and_reports_any_park_like_the_flag(tmp_path, monkeypatch):
    _cfg(tmp_path, monkeypatch)
    store = _store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-a", engine="claude", generation=2)
            _seed_session(tx, "cc-p", engine="claude", generation=2)
            _park(tx, "cc-p", "everyday", 2)
        with store.write("state") as tx:
            res = sessions.record_process(tx, session="cc-a", generation=2, pid=11, pid_start=5, spool="/s", now=100.0)
        assert res == {"updated": True, "close_requested": False}
        assert _row(store, "cc-a", "pid, idle_at") == (11, 100.0)
        with store.write("state") as tx:
            parked = sessions.record_process(tx, session="cc-p", generation=2, pid=12, pid_start=6, spool="/s", now=101.0)
        assert parked == {"updated": True, "close_requested": True}  # the host stops a process spawned onto a park
    finally:
        store.close()


def test_record_output_writes_idle_at_only_at_turn_end_and_fences_a_parked_error_reply(tmp_path, monkeypatch):
    _cfg(tmp_path, monkeypatch)
    store = _store()
    try:
        with store.write("state") as tx:
            for sid in ("agy-o", "agy-p"):
                _seed_session(tx, sid, engine="antigravity", generation=2, pid=7, pid_start=1, spool=f"/{sid}", read_offset=0)
                m, _ = messages.insert_message(tx, key=f"k-{sid}", kind="steer", sender="x", to=sid, body="b", delivery="steer")
                tx.execute(
                    "UPDATE messages SET state = 'passed', passed_to = ?, generation = 2, native_id = 'n1', passed_seq = 1 WHERE id = ?",
                    (sid, m["id"]),
                )
            tx.execute("UPDATE sessions SET idle_at = 5.0 WHERE id = 'agy-o'")
            _park(tx, "agy-p", "idle", 2)
        with store.write("state") as tx:
            sessions.record_output(tx, session="agy-o", spool_generation=2, spool_path="/agy-o", read_offset=10, now=50.0)
        assert _row(store, "agy-o", "idle_at") == (5.0,)
        with store.write("state") as tx:
            sessions.record_output(
                tx, session="agy-o", spool_generation=2, spool_path="/agy-o", read_offset=20, turn_ended=True, now=60.0,
            )
        assert _row(store, "agy-o", "idle_at, read_offset") == (60.0, 20)
        with store.write("state") as tx:
            sessions.record_output(
                tx, session="agy-p", spool_generation=2, spool_path="/agy-p", read_offset=30,
                neon_replies=(("n1", 61.0, "cancelled"),), turn_ended=True, now=61.0,
            )
        notices = store.read("SELECT id FROM messages WHERE kind = 'notice'")
        assert notices == []  # a parked generation's error reply is its stop, not a turn failure
    finally:
        store.close()


def test_park_idle_seconds_is_required_and_at_least_3600(tmp_path):
    import seat_roles

    base = Path(seat_roles.__file__).resolve().parent.parent / "config" / "seat_roles.toml"
    text = base.read_text(encoding="utf-8")
    assert seat_roles.park_idle_seconds() >= 3600
    without = tmp_path / "no_park.toml"
    without.write_text(text.replace("[park]\nidle_s = 3600\n", ""), encoding="utf-8")
    low = tmp_path / "low.toml"
    low.write_text(text.replace("idle_s = 3600", "idle_s = 1800"), encoding="utf-8")
    for path in (without, low):
        with pytest.raises(seat_roles.InvalidSeatRolesConfig):
            seat_roles.park_idle_seconds(path=path)


# ---------------------------------------------------------------- oc_park


def _seed_idle_candidates(store: Any) -> None:
    with store.write("warm") as tx:
        tx.execute("INSERT INTO warm_bases (session, max_age, until, set_by) VALUES ('cc-warm', 3600, 99999.0, 'x')")
    with store.write("state") as tx:
        _seed_session(tx, "cc-old", engine="claude", generation=2, pid=4242, pid_start=77, boot_id="boot-1")
        _seed_session(tx, "cc-new", engine="claude", generation=2, pid=4243, pid_start=78, boot_id="boot-1")
        _seed_session(tx, "cc-null", engine="claude", generation=2, pid=4244, pid_start=79, boot_id="boot-1")
        _seed_session(tx, "cc-warm", engine="claude", generation=2, pid=4245, pid_start=80, boot_id="boot-1")
        _seed_session(tx, "ses_oc", engine="opencode")
        tx.execute("UPDATE sessions SET idle_at = 1000.0 WHERE id IN ('cc-old', 'cc-warm', 'ses_oc')")
        tx.execute("UPDATE sessions SET idle_at = 9000.0 WHERE id = 'cc-new'")


def test_oc_park_phase_one_parks_only_old_unretained_rows_and_stops_them(tmp_path, monkeypatch):
    import oc_park

    _cfg(tmp_path, monkeypatch)
    _setup_fake_proc(tmp_path, monkeypatch, live_pids={4242: 77, 4243: 78, 4244: 79, 4245: 80})
    monkeypatch.setattr(Room, "idle_park_reader", lambda self: _Reader("idle"))
    store = _store()
    try:
        _seed_idle_candidates(store)
        host = _Host()
        ledger = oc_park.run_pass(store, env={}, host=host, now=10000.0, idle_s=3600)
        assert [p["session"] for p in ledger["parked"]] == ["cc-old"]
        skipped = {s["session"]: s["code"] for s in ledger["skipped"]}
        assert skipped == {"cc-null": "idle_at_not_recorded", "cc-warm": "warm_base_retained"}
        assert _row(store, "cc-old", "parked_reason, parked_generation, close_requested_at") == ("idle", 2, None)
        assert _row(store, "cc-new", "parked_reason") == (None,)
        assert _row(store, "ses_oc", "parked_reason") == (None,)  # OpenCode is never idle-parked
        assert host.calls == [("close_session", {"session_id": "cc-old", "generation": 2})]
        assert ledger["retried"] == [] and ledger["stop_failed"] == []
    finally:
        store.close()


def test_oc_park_phase_two_retries_the_stop_of_undrained_idle_parks_without_a_park_rewrite(tmp_path, monkeypatch):
    import oc_park

    _cfg(tmp_path, monkeypatch)
    _setup_fake_proc(tmp_path, monkeypatch, live_pids={5151: 88})
    store = _store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "agy-stuck", engine="antigravity", generation=3, pid=5151, pid_start=88, boot_id="boot-1")
            _park(tx, "agy-stuck", "idle", 3)
            _seed_session(tx, "agy-done", engine="antigravity", generation=3, drained_generation=3)
            _park(tx, "agy-done", "idle", 3)
            _seed_session(tx, "agy-every", engine="antigravity", generation=3, pid=5151, pid_start=88, boot_id="boot-1")
            _park(tx, "agy-every", "everyday", 3)
        host = _Host()
        ledger = oc_park.run_pass(store, env={}, host=host, now=10000.0, idle_s=3600)
        assert ledger["parked"] == [] and ledger["retried"] == [{"session": "agy-stuck", "ok": True}]
        assert host.calls == [("antigravity", {"operation": "close", "session_id": "agy-stuck", "generation": 3})]
        assert _row(store, "agy-stuck", "parked_reason, parked_at, close_requested_at") == ("idle", 1.0, None)
    finally:
        store.close()


@pytest.mark.parametrize("engine, prefix, method", [
    ("claude", "cc", "close_session"),
    ("antigravity", "agy", "antigravity"),
])
def test_oc_park_phase_two_retries_all_501_rows_across_pages(tmp_path, monkeypatch, engine, prefix, method):
    """Use Room's real keyset pages; every undrained idle park gets its stop without rewriting stored state."""
    import oc_park

    _cfg(tmp_path, monkeypatch)
    _setup_fake_proc(tmp_path, monkeypatch, live_pids={5151: 88})
    store = _store()
    try:
        ids = [f"{prefix}-p{i:03d}" for i in range(501)]
        with store.write("state") as tx:
            for sid in ids:
                _seed_session(tx, sid, engine=engine, generation=3, pid=5151, pid_start=88, boot_id="boot-1")
                _park(tx, sid, "idle", 3)
        before = [tuple(row) for row in store.read("SELECT * FROM sessions ORDER BY id")]
        host = _Host()
        ledger = oc_park.run_pass(store, env={}, host=host, now=10000.0, idle_s=3600)
        assert ledger["retried"] == [{"session": sid, "ok": True} for sid in ids]
        assert ledger["parked"] == ledger["skipped"] == ledger["stop_failed"] == ledger["not_known"] == []
        assert host.calls == [
            (method, {
                **({"operation": "close"} if engine == "antigravity" else {}),
                "session_id": sid, "generation": 3,
            })
            for sid in ids
        ]
        assert [tuple(row) for row in store.read("SELECT * FROM sessions ORDER BY id")] == before
    finally:
        store.close()


@pytest.mark.parametrize("next_cursor", [None, "", 17, "stalled"])
def test_oc_park_phase_two_refuses_a_non_advancing_cursor(tmp_path, monkeypatch, next_cursor):
    import oc_park

    _cfg(tmp_path, monkeypatch)
    cursors: list = []

    def page(self, **kw):
        cursors.append(kw["cursor"])
        return {"ok": True, "items": [], "has_more": True, "next_cursor": next_cursor}

    monkeypatch.setattr(Room, "parked_sessions", page)
    store = _store()
    try:
        with pytest.raises(RuntimeError, match="has_more without an advancing next_cursor"):
            oc_park.run_pass(store, env={}, host=_Host(), now=10000.0, idle_s=3600)
        assert cursors == ([None, "stalled"] if next_cursor == "stalled" else [None])
    finally:
        store.close()


def test_oc_park_refuses_without_its_config_floor_or_its_attested_actor(tmp_path, monkeypatch):
    import oc_park
    import seat_roles

    _cfg(tmp_path, monkeypatch, unit="oc-optimizer")
    store = _store()
    try:
        with pytest.raises(seat_roles.InvalidSeatRolesConfig):
            oc_park.run_pass(store, env={}, host=_Host(), now=1.0, idle_s=1800)
        with pytest.raises(StateRefused) as exc:
            oc_park.run_pass(store, env={}, host=_Host(), now=1.0, idle_s=3600)
        assert exc.value.code == "not_attested"  # job:oc-optimizer is not job:oc-park
    finally:
        store.close()


# ---------------------------------------------------------------- the everyday-close door


def test_park_session_parks_everyday_first_then_stops_and_upgrades_an_idle_park(tmp_path, monkeypatch):
    import oc_seat

    _cfg(tmp_path, monkeypatch)
    _setup_fake_proc(tmp_path, monkeypatch, live_pids={4242: 77})
    store = _store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager")
            _seed_session(tx, "cc-w", engine="claude", generation=2, pid=4242, pid_start=77, boot_id="boot-1")
            _seed_session(tx, "cc-i", engine="claude", generation=4, drained_generation=3)
            _park(tx, "cc-i", "idle", 4)
        host = _Host()
        res = oc_seat.park_session("cc-w", store=store, host=host, by="ses_mgr", env={})
        assert (res["route"], res["parked_reason"], res["changed"], res["stopped"]) == ("park", "everyday", True, True)
        assert _row(store, "cc-w", "parked_reason, close_requested_at") == ("everyday", None)
        assert host.calls == [("close_session", {"session_id": "cc-w", "generation": 2})]
        up = oc_seat.park_session("cc-i", store=store, host=host, by="ses_mgr", env={})
        assert (up["previous_reason"], up["parked_reason"]) == ("idle", "everyday")
        assert _row(store, "cc-i", "parked_reason, close_requested_at") == ("everyday", None)
    finally:
        store.close()


@pytest.mark.parametrize("door", ["cloudflare_access:test", "paired:test"])
def test_park_session_app_keeps_its_existing_dan_door_admission(tmp_path, monkeypatch, door):
    import oc_backend
    import oc_seat

    _cfg(tmp_path, monkeypatch, unit="oc-manager-app")
    store = _store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "agy-target", engine="antigravity", generation=3, drained_generation=3)
        host = _Host()
        for refused_door in (None, "loopback"):
            with pytest.raises(oc_backend.SeatError) as exc:
                oc_seat.park_session(
                    "agy-target", store=store, host=host, attested_actor=True, door=refused_door, env={},
                )
            assert exc.value.code == "dan_door_required"
            assert _row(store, "agy-target", "parked_reason, close_requested_at") == (None, None)
            assert host.calls == []
        res = oc_seat.park_session("agy-target", store=store, host=host, attested_actor=True, door=door, env={})
        assert res["route"] == "park" and res["changed"] is True
        assert _row(store, "agy-target", "parked_reason, close_requested_at") == ("everyday", None)
        assert host.calls == []  # The parked generation is already drained.
    finally:
        store.close()


def test_park_session_on_a_flagged_row_is_the_close_retry_and_not_known_is_refused(tmp_path, monkeypatch):
    import oc_backend
    import oc_seat

    _cfg(tmp_path, monkeypatch)
    _setup_fake_proc(tmp_path, monkeypatch, live_pids={4242: 77})
    retried: list = []
    monkeypatch.setattr(oc_seat, "close_session", lambda sid, **kw: retried.append(sid) or {"session": sid, "engine": "claude"})
    store = _store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-alive", engine="claude", generation=2, pid=4242, pid_start=77, boot_id="boot-1", close_requested_at=5.0)
            _seed_session(tx, "cc-unknown", engine="claude", generation=2, pid=9999, pid_start=1, close_requested_at=5.0)
            tx.execute("UPDATE sessions SET boot_id = NULL WHERE id = 'cc-unknown'")  # I-9: no boot witness -> not known
        res = oc_seat.park_session("cc-alive", store=store, host=_Host(), by="ses_mgr", env={})
        assert res["route"] == "close_retry" and retried == ["cc-alive"]
        assert _row(store, "cc-alive", "parked_reason, close_requested_at") == (None, 5.0)
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.park_session("cc-unknown", store=store, host=_Host(), by="ses_mgr", env={})
        assert exc.value.code == "process_not_known" and retried == ["cc-alive"]
        assert _row(store, "cc-unknown", "parked_reason, close_requested_at") == (None, 5.0)
    finally:
        store.close()


def test_resume_session_runs_authority_first_then_the_opencode_branches(tmp_path, monkeypatch):
    import oc_backend
    import oc_seat

    _cfg(tmp_path, monkeypatch, x1=[])
    interrupts: list = []
    monkeypatch.setattr(oc_seat.oc_client, "oc_interrupt", lambda sid: interrupts.append(sid) or (200, {}))
    store = _store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            _seed_session(tx, "ses_nobody", role="worker")
            _seed_session(tx, "ses_open", role="worker")
            _seed_session(tx, "ses_parked", role="worker")
            _park(tx, "ses_parked", "everyday")
        with pytest.raises(oc_backend.SeatError) as noauth:
            oc_seat.resume_session("ses_open", store=store, env={"OPENCODE_SESSION_ID": "ses_nobody"})
        assert noauth.value.code == "no_authority"  # authority before the OpenCode branch
        with pytest.raises(oc_backend.SeatError) as offered:
            oc_seat.resume_session("ses_open", store=store, env={"OPENCODE_SESSION_ID": "ses_mgr"})
        assert offered.value.code == "not_offered"
        res = oc_seat.resume_session("ses_parked", store=store, env={"OPENCODE_SESSION_ID": "ses_mgr"})
        assert (res["engine"], res["unparked"], res["previous_reason"], res["generation"]) == ("opencode", True, "everyday", None)
        assert interrupts == ["ses_parked"]
        assert _row(store, "ses_parked", "parked_reason, close_requested_at, generation") == (None, None, None)
    finally:
        store.close()


def test_login_watch_resume_refuses_a_parked_row(tmp_path, monkeypatch):
    import oc_backend
    import oc_seat

    _cfg(tmp_path, monkeypatch, unit="oc-login-watch")
    store = _store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-idle", engine="claude", generation=3, drained_generation=3, model="anthropic/claude-opus-5-5")
            _park(tx, "cc-idle", "idle", 3)
        host = _Host()
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.resume_session("cc-idle", attested_actor=True, store=store, host=host, env={})
        assert exc.value.code == "session_parked" and host.calls == []
    finally:
        store.close()


def test_close_covered_reads_active_rows_only_and_parks_them_everyday(tmp_path, monkeypatch):
    import oc_claude_restart

    _cfg(tmp_path, monkeypatch)
    _setup_fake_proc(tmp_path, monkeypatch, live_pids={4242: 77})
    store = _store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager")
            _seed_session(tx, "cc-covered", engine="claude", generation=2, pid=4242, pid_start=77, boot_id="boot-1")
            _seed_session(tx, "cc-idle", engine="claude", generation=2, drained_generation=2)
            _park(tx, "cc-idle", "idle", 2)
        res = oc_claude_restart.close_covered(store=store, host=_Host(), env={"OPENCODE_SESSION_ID": "ses_mgr"})
        assert res == {"closed": ["cc-covered"], "kept": [], "failed": []}
        assert _row(store, "cc-covered", "parked_reason, close_requested_at") == ("everyday", None)
        assert _row(store, "cc-idle", "parked_reason") == ("idle",)  # never upgraded by --close-covered
    finally:
        store.close()


# ---------------------------------------------------------------- Mail, supervision and the fence


def test_inspect_recipient_closes_everyday_and_holds_idle(tmp_path, monkeypatch):
    _cfg(tmp_path, monkeypatch)
    _setup_fake_proc(tmp_path, monkeypatch, live_pids={4242: 77})
    store = _store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "agy-e", engine="antigravity", generation=2, pid=4242, pid_start=77, boot_id="boot-1")
            _park(tx, "agy-e", "everyday", 2)
            _seed_session(tx, "agy-i", engine="antigravity", generation=2, pid=4242, pid_start=77, boot_id="boot-1")
            _park(tx, "agy-i", "idle", 2)
        with store.write("state") as tx:
            every = worker.inspect_recipient(tx, "agy-e")
            idle = worker.inspect_recipient(tx, "agy-i")
        assert (every["disposition"], every["claim_reason"]) == ("target_closed", "session_closed")
        assert (idle["disposition"], idle["claim_reason"], idle["deliverable_now"]) == ("parked_idle", "session_parked_idle", False)
    finally:
        store.close()


def test_conductor_fence_refuses_a_parked_holder():
    import conductor_fence

    class _SeatRoom:
        def __init__(self, parked: str | None) -> None:
            self.parked = parked

        def seat(self, seat: str, **kw: Any) -> dict[str, Any]:
            return {"ok": True, "data": {"status": "held", "holder": "ses_c", "close_requested_at": None, "parked_reason": self.parked}}

    assert conductor_fence.room_hold_refusal("[ap:P10001]", "ses_c", room=_SeatRoom(None)) is None
    refusal = conductor_fence.room_hold_refusal("[ap:P10001]", "ses_c", room=_SeatRoom("idle"))
    assert refusal is not None and "parked" in refusal


def test_next_generation_idle_wake_is_not_a_crash_recovery(tmp_path, monkeypatch):
    x1: list = []
    x20: list = []
    # The real F5 X20 refuses every standing seat (born auto_resume_on_mail = 0); the idle wake must not reach it.
    _cfg(tmp_path, monkeypatch, x1=x1, x20=x20, x20_raise="auto_resume_not_enabled")
    store = _store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "agy-inbox", engine="antigravity", generation=3, drained_generation=3,
                          model="google/gemini-4-neon", seat="role:inbox", seat_number=1, holds_seat=1)
            _park(tx, "agy-inbox", "idle", 3)
            messages.insert_message(tx, key="k-inbox", kind="steer", sender="x", to="role:inbox", body="b", delivery="queue")
            _seed_session(tx, "agy-crash", engine="antigravity", generation=3, drained_generation=3, model="google/gemini-4-neon")
            messages.insert_message(tx, key="k-crash", kind="steer", sender="x", to="agy-crash", body="b", delivery="queue")
        kwargs = dict(expected_generation=3, boot_id="boot-1", binding_sha256="b" * 64, attested_peer="job:oc-session-recover", now=1e10)
        with store.write(resume_write_modules()) as tx:
            assert sessions.next_generation(tx, session="agy-inbox", **kwargs)["generation"] == 4
        assert x20 == [] and {c["caller"] for c in x1} == {None}
        assert _row(store, "agy-inbox", "parked_reason, generation") == (None, 4)
        with pytest.raises(StateRefused) as exc:
            with store.write(resume_write_modules()) as tx:
                sessions.next_generation(tx, session="agy-crash", **kwargs)
        assert exc.value.code == "auto_resume_not_enabled" and len(x20) == 1  # crash recovery keeps X20
    finally:
        store.close()
