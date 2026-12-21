"""Targeted tests for Unit 4 4c U4-P10 duty 4 (`oc_engine.daily` and `oc-engine-daily.service`)."""
from __future__ import annotations

import inspect
from pathlib import Path
import subprocess
from typing import Any

import pytest

import oc_engine
from engine import identity
from engine.purge import schema as purge_schema
from engine.state import schema as state_schema
from engine.store import Store
from engine.supervision import schema as supervision_schema


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    return store


def _seed_daily_session(
    tx: Any,
    sid: str,
    *,
    engine: str = "claude",
    started_at: float = 1000.0,
    live_state: str = "running",
    pid: int | None = 7001,
    pid_start: int | None = 1111,
    boot_id: str | None = "boot-1",
    generation: int | None = 1,
) -> None:
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256, spool, read_offset,
            seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, live_state, last_activity_at,
            engine_session_id, program_kind, transcript_path, run_dir, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source
        ) VALUES (
            ?, ?, NULL, NULL, NULL, 'worker',
            'anthropic/claude-opus-5-5', 'anthropic/claude-opus-5-5', NULL, NULL,
            ?, ?, ?, ?, NULL, NULL, NULL,
            NULL, NULL, 0, NULL,
            0, NULL, NULL,
            NULL, NULL, NULL,
            ?, 'job:oc-engine-daily', ?, 1000.0,
            NULL, 'freestanding', NULL, NULL, NULL,
            NULL, 1, NULL, NULL, NULL
        )""",
        (sid, engine, generation, pid, pid_start, boot_id, started_at, live_state),
    )


def test_daily_starts_through_start_act_as_job(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        captured: dict[str, Any] = {}

        def _fake_start(**kwargs: Any) -> dict[str, Any]:
            captured.update(kwargs)
            return {"session": "cc-daily-1", "message_id": 42}

        res = oc_engine.daily(
            now=2000.0,
            direct=True,
            store=store,
            start_seat=_fake_start,
            run_root=tmp_path / "daily",
            env={},
        )
        assert res["state"] == "started"
        assert res["code"] == 0
        assert res["session"] == "cc-daily-1"
        assert res["message_id"] == 42
        assert captured["store"] is store
        assert (Path(res["folder"]) / "brief.md").is_file()
    finally:
        store.close()


def test_default_start_daily_seat_calls_posture_chooser_and_unpacks_seat_choice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WO 7 (F6) + [ap:L4KASY]/[ap:BFXY9D] WO-2 Option A: _default_start_daily_seat calls
    oc_seat_posture.choose_seat(neon_allowed=False) and dispatches OpenCode DAILY_SEAT offline."""
    import oc_backend
    import oc_client
    import oc_seat
    import oc_seat_posture
    from engine.alloc import schema as alloc_schema
    from engine.desk import schema as desk_schema
    from engine.operations import schema as ops_schema

    store = _open_store(tmp_path)
    alloc_schema.ensure(store)
    desk_schema.ensure(store)
    ops_schema.ensure(store)
    try:
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))

        choose_calls: list[dict[str, Any]] = []
        orig_choose = oc_seat_posture.choose_seat

        def _spy_choose(*args: Any, **kwargs: Any) -> oc_seat_posture.SeatChoice:
            choose_calls.append({"args": args, "kwargs": dict(kwargs)})
            res = orig_choose(*args, **kwargs)
            assert isinstance(res, oc_seat_posture.SeatChoice)
            return res

        monkeypatch.setattr(oc_seat_posture, "choose_seat", _spy_choose)

        dispatch_calls: list[dict[str, Any]] = []
        orig_dispatch = oc_seat.dispatch_two_tx

        def _spy_dispatch(**kwargs: Any) -> dict[str, Any]:
            dispatch_calls.append(dict(kwargs))
            return orig_dispatch(**kwargs)

        monkeypatch.setattr(oc_seat, "dispatch_two_tx", _spy_dispatch)

        create_calls: list[dict[str, Any]] = []

        def _fake_create_session(**kwargs: Any) -> dict[str, Any]:
            create_calls.append(dict(kwargs))
            return {"id": f"ses_daily_real_{len(create_calls)}"}

        monkeypatch.setattr(oc_client, "oc_create_session", _fake_create_session)
        entries = []
        monkeypatch.setattr(
            oc_client, "oc_put_instruction_entry",
            lambda sid, key, text: (entries.append((sid, key, text)) or (204, None)),
        )
        monkeypatch.setattr(
            oc_backend,
            "connect",
            lambda **_kw: (_ for _ in ()).throw(AssertionError("OpenCode DAILY_SEAT must not connect to Claude host")),
        )

        # 1. Direct call to _default_start_daily_seat (not bypassed via start_seat).
        folder = tmp_path / "daily" / "DP-direct"
        folder.mkdir(parents=True)
        direct_res = oc_engine._default_start_daily_seat(
            store=store,
            run_id="DP-direct",
            folder=folder,
            brief_text="direct daily brief",
            env={},
            catalog=None,
        )
        assert direct_res["session"] == "ses_daily_real_1"
        assert isinstance(direct_res["message_id"], int)
        assert len(choose_calls) == 1
        assert choose_calls[0]["kwargs"]["neon_allowed"] is False
        assert choose_calls[0]["kwargs"]["agent"] == oc_engine.DAILY_SEAT["agent"]
        assert choose_calls[0]["kwargs"]["model"] == oc_engine.DAILY_SEAT["model"]
        assert choose_calls[0]["kwargs"]["variant"] == oc_engine.DAILY_SEAT["effort"]
        assert choose_calls[0]["kwargs"]["catalog"] is not None
        assert len(dispatch_calls) == 1
        assert dispatch_calls[0]["engine"] == "opencode"
        assert dispatch_calls[0]["agent"] == oc_engine.DAILY_SEAT["agent"]
        assert dispatch_calls[0]["model"] == oc_engine.DAILY_SEAT["model"]
        assert dispatch_calls[0]["requested_model"] == oc_engine.DAILY_SEAT["model"]
        assert dispatch_calls[0]["requested_ladder"] is None
        assert dispatch_calls[0]["requested_rung"] is None
        assert dispatch_calls[0]["variant"] == oc_engine.DAILY_SEAT["effort"]
        assert dispatch_calls[0]["cwd"] == str(oc_seat.QUICK_DIR)
        assert dispatch_calls[0]["system_prompt"] == oc_seat._compose_system_prompt(
            "opencode", mode="quick", agent=oc_engine.DAILY_SEAT["agent"],
        )
        assert dispatch_calls[0]["attested_job_start"] is True
        assert len(create_calls) == 1
        assert create_calls[0]["directory"] == str(oc_seat.QUICK_DIR)
        assert entries[0] == (
            "ses_daily_real_1", "launch-doctrine", dispatch_calls[0]["system_prompt"],
        )

        row1 = store.read(
            "SELECT engine, started_by_job, close_on_done FROM sessions WHERE id = 'ses_daily_real_1'"
        )[0]
        assert row1["engine"] == "opencode"
        assert row1["started_by_job"] == "job:oc-engine-daily"
        assert row1["close_on_done"] == 1

        # 2. Production daily(direct=True) with default start_seat=None runs _default_start_daily_seat end-to-end
        # on a fresh store so Part 1's open daily row does not collide once Unit 2 lands I-16 daily_session_counted.
        e2e_dir = tmp_path / "e2e"
        e2e_dir.mkdir()
        store2 = _open_store(e2e_dir)
        alloc_schema.ensure(store2)
        desk_schema.ensure(store2)
        ops_schema.ensure(store2)
        try:
            res = oc_engine.daily(
                now=2000.0,
                direct=True,
                store=store2,
                run_root=tmp_path / "daily",
                env={},
            )
            assert res["state"] == "started"
            assert res["code"] == 0
            assert res["session"] == "ses_daily_real_2"
            assert len(choose_calls) == 2
            assert len(create_calls) == 2
            assert create_calls[1]["directory"] == str(oc_seat.QUICK_DIR)
            assert res["folder"] == str(tmp_path / "daily" / res["run"])
            assert str(Path(res["folder"]) / "report.md") in res["brief"]
            assert (Path(res["folder"]) / "brief.md").is_file()

            row2 = store2.read(
                "SELECT engine, started_by_job, close_on_done FROM sessions WHERE id = 'ses_daily_real_2'"
            )[0]
            assert row2["engine"] == "opencode"
            assert row2["started_by_job"] == "job:oc-engine-daily"
            assert row2["close_on_done"] == 1

            # M1 message committed as job:oc-engine-daily.
            msgs = store2.read("SELECT sender, \"to\", kind, key FROM messages WHERE \"to\" = 'ses_daily_real_2'")
            assert len(msgs) == 1
            assert msgs[0]["sender"] == "job:oc-engine-daily"
            assert msgs[0]["key"] == f"engine-daily:{res['run']}"
        finally:
            store2.close()
    finally:
        store.close()


def test_brief_ends_with_stop_close(tmp_path: Path) -> None:
    res = oc_engine.daily(now=2000.0, dry_run=True, run_root=tmp_path / "daily")
    assert res["state"] == "dry run"
    assert res["code"] == 0
    brief = res["brief"].strip()
    last_line = brief.splitlines()[-1]
    assert "--close" in last_line
    assert "stop --close" in last_line


def test_manual_daily_runs_through_the_unit(tmp_path: Path) -> None:
    seen: list[list[str]] = []

    def _run(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        seen.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    res = oc_engine.daily(now=2000.0, direct=False, run_systemctl=_run, run_root=tmp_path / "daily")
    assert res["state"] == "delegated"
    assert res["code"] == 0
    assert seen == [["sudo", "-n", "systemctl", "start", "oc-engine-daily.service"]]


def test_no_folder_scan_lock_or_tripwire_read() -> None:
    src = inspect.getsource(oc_engine.daily) + "\n" + inspect.getsource(oc_engine.daily_brief)
    assert "last_daily" not in src
    assert "_alone" not in src
    assert "_halt" not in src
    assert "glob(" not in src
    assert "flock" not in src
    assert "oc_tripwire" not in src
    assert not hasattr(oc_engine, "last_daily")
    assert not hasattr(oc_engine, "_alone")
    assert not hasattr(oc_engine, "_halt")
    assert not hasattr(oc_engine, "_seat_busy")


def test_daily_unit_carries_halt_gate() -> None:
    text = oc_engine.unit_text("oc-engine-daily.service", user="daniel347x", home="/home/daniel347x", uid=1000)
    unit_section = text.split("[Service]")[0]
    assert "ConditionPathExists=!/var/lib/oc-tripwire/halt.lock" in unit_section
    assert "ExecStart=/bin/bash" in text
    assert "engine daily --direct" in text


def test_daily_unit_carries_measured_per_run_deadline_with_its_basis_at_least_one_hour() -> None:
    text = oc_engine.unit_text("oc-engine-daily.service", user="daniel347x", home="/home/daniel347x", uid=1000)
    assert "TimeoutStartSec=3600" in text
    assert "TimeoutStopSec=3600" in text
    assert "ExecStopPost=/bin/bash" in text
    assert "engine stopped" in text
    assert "2026-12-15" in text
    assert "5.811s" in text
    assert "[ap:ERSQ0A]" in text
    assert "[ap:MGS0KW]" in text


def test_daily_uses_room_open_sessions_with_zero_private_sql_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WO 6 (F3): daily executes zero private SELECT ... FROM sessions queries and reads active daily rows via Room."""
    import re

    from engine.room import Room

    src = inspect.getsource(oc_engine.daily)
    assert re.search(r"SELECT\s+.*FROM\s+sessions", src, re.IGNORECASE | re.DOTALL) is None
    assert "running_sessions(live=False)" in src

    store = _open_store(tmp_path)
    try:
        # Seed a closed historical daily row: daily must NOT query Store.read directly to scan it.
        with store.write("state") as tx:
            _seed_daily_session(tx, "cc-daily-closed-hist", started_at=500.0, live_state="stopped")

        monkeypatch.setattr(
            store,
            "read",
            lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("daily must not execute raw Store.read SQL")),
        )
        open_calls: list[dict[str, Any]] = []
        orig_active_sessions = Room.running_sessions

        def _spy_active_sessions(self: Any, **kw: Any) -> dict[str, Any]:
            open_calls.append(dict(kw))
            return orig_active_sessions(self, **kw)

        monkeypatch.setattr(Room, "running_sessions", _spy_active_sessions)

        res = oc_engine.daily(
            now=2000.0,
            direct=True,
            store=store,
            start_seat=lambda **_kw: {"session": "cc-daily-fresh", "message_id": 77},
            run_root=tmp_path / "daily",
            env={},
        )
        assert res["state"] == "started"
        assert res["session"] == "cc-daily-fresh"
        assert open_calls == [{"live": False}]
    finally:
        store.close()


def test_daily_delegates_concurrency_refusal_from_start_act(tmp_path: Path) -> None:
    """WO 6 (F3): daily surfaces core I-16 start refusals (StateRefused / SeatError) without a private scan."""
    import oc_backend
    from engine.state import StateRefused

    store = _open_store(tmp_path)
    try:
        def _refuse_state(**_kw: Any) -> dict[str, Any]:
            raise StateRefused("daily_session_counted", "an open or close-requested alive daily session is counted")

        r1 = oc_engine.daily(
            now=2000.0,
            direct=True,
            store=store,
            start_seat=_refuse_state,
            run_root=tmp_path / "daily",
            env={},
        )
        assert r1["state"] == "refused"
        assert r1["code"] == 1
        assert r1["reason"] == "daily_session_counted"

        def _refuse_seat(**_kw: Any) -> dict[str, Any]:
            raise oc_backend.SeatError("❌ daily_session_counted", oc_backend.EXIT_ERROR, code="daily_session_counted")

        r2 = oc_engine.daily(
            now=2001.0,
            direct=True,
            store=store,
            start_seat=_refuse_seat,
            run_root=tmp_path / "daily",
            env={},
        )
        assert r2["state"] == "refused"
        assert r2["code"] == 1
        assert r2["reason"] == "daily_session_counted"
    finally:
        store.close()


def test_daily_start_refused_while_daily_row_counted_including_close_requested_alive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unit 2 expected-red (I-16 daily-count seam in scripts/engine/state/sessions.py::start not yet landed on base 53d0a3f11):
    daily concurrency admission for open and close-requested-but-alive rows belongs solely to core I-16 sessions.start (WO 6 / F3)."""
    from engine.alloc import schema as alloc_schema
    from engine.operations import schema as ops_schema
    from engine.state import process as state_process, sessions as state_sessions, start_write_modules

    store = _open_store(tmp_path)
    alloc_schema.ensure(store)
    ops_schema.ensure(store)
    try:
        with store.write("state") as tx:
            _seed_daily_session(tx, "cc-daily-alive", started_at=1900.0, live_state="stopped")

        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))
        monkeypatch.setattr(state_process, "read_process", lambda *_a, **_kw: "alive")

        def _start_via_core_i16(**kw: Any) -> dict[str, Any]:
            with kw["store"].write(start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row={
                        "id": "ses_daily_second",
                        "engine": "opencode",
                        "program": None,
                        "program_kind": "freestanding",
                        "socket": None,
                        "parent": None,
                        "role": "worker",
                        "model": None,
                        "requested_model": oc_engine.DAILY_SEAT["model"],
                        "requested_ladder": None,
                        "requested_rung": None,
                        "generation": None,
                        "boot_id": None,
                        "binding_sha256": None,
                        "run_dir": None,
                        "cwd": None,
                        "effort": None,
                        "close_on_done": 1,
                        "label": None,
                        "excluded_families": None,
                        "prompt_source": None,
                    },
                    attested_job_start=True,
                    env=kw["env"],
                    now=2000.0,
                )
            return {"session": "ses_daily_second", "message_id": 1}

        res = oc_engine.daily(
            now=2000.0,
            direct=True,
            store=store,
            start_seat=_start_via_core_i16,
            run_root=tmp_path / "daily",
            env={},
        )
        assert res["state"] == "refused"
        assert res["reason"] == "daily_session_counted"
    finally:
        store.close()


def test_daily_session_one_hour_cutoff_closes_via_started_by_job_notifies_primary_and_unblocks_next_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_daily_session(tx, "cc-daily-old", started_at=1000.0)

        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))
        stopped_engines: list[str] = []
        started_runs: list[str] = []

        import oc_seat
        from engine.state import park_write_modules, sessions

        def _stop(sid, **kwargs):
            assert store._tx is None
            with store.write(park_write_modules()) as tx:
                result = sessions.mark_stopped(
                    tx, session=sid, cause="act", actor="job:oc-engine-daily",
                    env={}, now=4600.0,
                )
            stopped_engines.append(sid)
            return {**result, "status": "stopped", "stop_result": {"status": "already_absent"}}

        monkeypatch.setattr(oc_seat, "stop_session", _stop, raising=False)

        def _start_seat(**kw: Any) -> dict[str, Any]:
            started_runs.append(str(kw["run_id"]))
            return {"session": "cc-daily-new", "message_id": 99}

        # Overdue open daily session is closed via Room.open_sessions(live=False) + request_close, then new run starts.
        res = oc_engine.daily(
            now=1000.0 + 3600.0,
            direct=True,
            store=store,
            start_seat=_start_seat,
            run_root=tmp_path / "daily",
            env={},
        )
        assert res["state"] == "started"
        assert res["session"] == "cc-daily-new"
        assert stopped_engines == ["cc-daily-old"]
        assert len(started_runs) == 1
        assert len(res["cutoffs"]) == 1

        old_row = store.read(
            "SELECT live_state, stop_act_generation FROM sessions WHERE id = 'cc-daily-old'"
        )[0]
        assert old_row["live_state"] == "stopped"
        assert old_row["stop_act_generation"] == 1

        notices = store.read("SELECT sender, \"to\", kind, key FROM messages WHERE key = 'daily-cutoff:cc-daily-old'")
        assert len(notices) == 1
        assert notices[0]["sender"] == "job:oc-engine-daily"
        assert notices[0]["to"] == "role:primary"
        assert notices[0]["kind"] == "notice"
    finally:
        store.close()


def test_daily_default_cutoff_delegates_to_shared_oc_seat_stop_checks_changed_and_honest_notice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real L1 stop door preserves exact receipts and the owner's notice on an unsettled stop."""
    import oc_backend
    from engine.room import Room
    from engine.state import sessions as state_sessions

    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_daily_session(tx, "cc-daily-g4", engine="claude", started_at=1000.0, generation=4)
            _seed_daily_session(tx, "agy-daily-fail", engine="antigravity", started_at=1001.0, generation=2)

        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))

        room_session_calls: list[tuple[str, bool, bool]] = []
        orig_room_session = Room.session

        def _spy_room_session(self: Any, session_id: str, *, tx: Any = None, live: bool = True) -> dict[str, Any]:
            room_session_calls.append((session_id, tx is not None, live))
            return orig_room_session(self, session_id, tx=tx, live=live)

        monkeypatch.setattr(Room, "session", _spy_room_session)

        host_calls: list[tuple[str, dict[str, Any], bool]] = []

        class _FakeHost:
            def call(self, verb: str, **params: Any) -> dict[str, Any]:
                host_calls.append((verb, dict(params), store._tx is None))
                return {
                    "status": "not_known" if params.get("session_id") == "agy-daily-fail" else "already_absent",
                    "code": None,
                    "reason": "close",
                    "pids": [],
                    "scope": "identity_carrying_only",
                    "detail": "The private host receipt.",
                    "unknown_proc_entries": [],
                }

        monkeypatch.setattr(oc_backend, "connect", lambda **_kw: _FakeHost())

        # Default production seam: close_engine=None!
        res = oc_engine.daily(
            now=1000.0 + 3600.0 + 5.0,
            direct=True,
            store=store,
            start_seat=lambda **_kw: {"session": "cc-daily-next", "message_id": 101},
            run_root=tmp_path / "daily",
            env={},
        )
        assert res["state"] == "started"
        assert len(res["cutoffs"]) == 2

        by_sid = {c["session"]: c for c in res["cutoffs"]}
        assert by_sid["cc-daily-g4"]["stop_result"]["status"] == "already_absent"
        assert by_sid["agy-daily-fail"]["stop_result"]["status"] == "not_known"

        # Generation read in-tx via Room.session(..., tx=tx, live=False).
        assert ("cc-daily-g4", True, False) in room_session_calls
        assert ("agy-daily-fail", True, False) in room_session_calls

        # Shared oc_seat._stop_session_engine called exact host IPC verbs with generation outside SQLite tx.
        assert ("close_session", {
            "session_id": "cc-daily-g4", "generation": 4,
            "stop_id": Room.over(store).stop_receipts("cc-daily-g4")["items"][0]["stop_id"],
        }, True) in host_calls
        assert (
            "antigravity",
            {"operation": "close", "session_id": "agy-daily-fail", "generation": 2,
             "stop_id": Room.over(store).stop_receipts("agy-daily-fail")["items"][0]["stop_id"]},
            True,
        ) in host_calls

        # Both cutoff notices committed with truthful facts only (zero false "marked timed out" claim).
        n_ok = store.read("SELECT body FROM messages WHERE key = 'daily-cutoff:cc-daily-g4'")[0]["body"]
        assert "stopped session cc-daily-g4" in n_ok
        assert "already_absent" in n_ok
        assert "marked timed out" not in n_ok

        n_fail = store.read("SELECT body FROM messages WHERE key = 'daily-cutoff:agy-daily-fail'")[0]["body"]
        assert "stopped session agy-daily-fail" in n_fail
        assert "not_known" in n_fail
        assert "marked timed out" not in n_fail

        # Already-stopped historical rows are not running cutoff candidates.
        with store.write("state") as tx:
            _seed_daily_session(tx, "cc-daily-raced", engine="claude", started_at=500.0, generation=7, live_state="stopped")

        host_calls.clear()
        res_raced = oc_engine.daily(
            now=5000.0,
            direct=True,
            store=store,
            start_seat=lambda **_kw: {"session": "cc-daily-after-race", "message_id": 102},
            run_root=tmp_path / "daily",
            env={},
        )
        assert res_raced["state"] == "started"
        assert res_raced["cutoffs"] == []
        assert host_calls == []
        assert store.read("SELECT id FROM messages WHERE key = 'daily-cutoff:cc-daily-raced'") == []
    finally:
        store.close()
