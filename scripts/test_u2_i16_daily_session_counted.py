"""Targeted tests for Unit 2 I-16 `daily_session_counted` concurrency admission in `sessions.start` ([ap:G6FWJ1] WO 6/F3, [ap:6CS150], [ap:AT60M6])."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

import oc_engine
from engine import identity
from engine.alloc import schema as alloc_schema
from engine.app import schema as app_schema
from engine.desk import schema as desk_schema
from engine.login import schema as login_schema
from engine.mark import schema as mark_schema
from engine.operations import ensure as operations_ensure
from engine.purge import schema as purge_schema
from engine.refusals import schema as refusals_schema
from engine.state import (
    CoreExtensions,
    StateRefused,
    process as state_process,
    schema as state_schema,
    sessions as state_sessions,
    start_write_modules,
)
from engine.store import Store
from engine.supervision import schema as supervision_schema


def _open_full_store(tmp_path: Path | None = None) -> Store:
    store = Store.memory() if tmp_path is None else Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    desk_schema.ensure(store)
    login_schema.ensure(store)
    app_schema.ensure(store)
    alloc_schema.ensure(store)
    refusals_schema.ensure(store)
    operations_ensure(store)
    return store


def _empty_extensions() -> CoreExtensions:
    return CoreExtensions(hooks={}, store_modules={}, contexts={}, pieces=())


def _seed_session(
    tx: Any,
    sid: str,
    *,
    engine: str = "claude",
    role: str = "worker",
    started_by_job: str | None = "job:oc-engine-daily",
    started_at: float = 1000.0,
    live_state: str = "running",
    pid: int | None = 7001,
    pid_start: int | None = 1111,
    boot_id: str | None = "boot-1",
    generation: int | None = 1,
    drained_generation: int | None = None,
    binding_sha256: str | None = None,
    run_dir: str | None = None,
    cwd: str | None = None,
    effort: str | None = None,
) -> None:
    """Seed one current-schema daily row. ``live_state='stopped'`` on a Claude/Neon row is our own stop act (stop_act_generation = generation, the 14c.2 backfill of a close-requested row)."""
    is_witnessed = engine in ("claude", "antigravity")
    eff_gen = generation if is_witnessed else None
    eff_drained = drained_generation if is_witnessed else None
    eff_pid = pid if is_witnessed else None
    eff_pid_start = pid_start if is_witnessed else None
    eff_boot = boot_id if is_witnessed else None
    eff_bind = binding_sha256 if binding_sha256 is not None else ("bind-sha" if is_witnessed else None)
    eff_run_dir = run_dir if run_dir is not None else ("/tmp/daily-run" if is_witnessed else None)
    eff_cwd = cwd if cwd is not None else ("/tmp/daily-cwd" if is_witnessed else None)
    eff_effort = effort if effort is not None else ("xhigh" if is_witnessed else None)
    # [ap:40QKKD] rev 5 §2.1 14a/14c: live_state replaces the retired close_requested_at flag; a Claude/Neon row our
    # act stopped carries stop_act_generation = generation (NULL on OpenCode).
    eff_stop_act_generation = eff_gen if live_state == "stopped" else None
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256, spool, read_offset,
            seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, live_state, stop_act_generation,
            engine_session_id, program_kind, transcript_path, run_dir, cwd, effort, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source
        ) VALUES (
            ?, ?, NULL, NULL, NULL, ?,
            NULL, 'openai/gpt-6-sol', NULL, NULL,
            ?, ?, ?, ?, ?, NULL, NULL,
            NULL, NULL, 0, NULL,
            0, NULL, NULL,
            NULL, NULL, NULL,
            ?, ?, ?, ?,
            NULL, 'freestanding', NULL, ?, ?, ?, NULL,
            ?, 1, NULL, NULL, NULL
        )""",
        (
            sid,
            engine,
            role,
            eff_gen,
            eff_pid,
            eff_pid_start,
            eff_boot,
            eff_bind,
            started_at,
            started_by_job,
            live_state,
            eff_stop_act_generation,
            eff_run_dir,
            eff_cwd,
            eff_effort,
            eff_drained,
        ),
    )


def _seed_step8_closed_session(tx: Any, sid: str) -> None:
    """Seed one closed Claude daily row on the pre-lifecycle state step 8 schema (no live_state column there)."""
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256, spool, read_offset,
            seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, close_requested_at, close_requested_by,
            engine_session_id, program_kind, transcript_path, run_dir, cwd, effort, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source
        ) VALUES (
            ?, 'claude', NULL, NULL, NULL, 'worker',
            NULL, 'openai/gpt-6-sol', NULL, NULL,
            1, 7001, 1111, 'boot-1', 'bind-sha', NULL, NULL,
            NULL, NULL, 0, NULL,
            0, NULL, NULL,
            NULL, NULL, NULL,
            1000.0, 'job:oc-engine-daily', 1500.0, 'job:oc-engine-daily',
            NULL, 'freestanding', NULL, '/tmp/daily-run', '/tmp/daily-cwd', 'xhigh', NULL,
            1, 1, NULL, NULL, NULL
        )""",
        (sid,),
    )


def _core_row(
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    parent: str | None = None,
    requested_model: str | None = "openai/gpt-6-sol",
) -> dict[str, Any]:
    if engine in ("claude", "antigravity"):
        return {
            "id": sid,
            "engine": engine,
            "program": None,
            "program_kind": "freestanding",
            "socket": None,
            "parent": parent,
            "role": role,
            "model": None,
            "requested_model": requested_model,
            "requested_ladder": None,
            "requested_rung": None,
            "generation": 1,
            "boot_id": "boot-1",
            "binding_sha256": hashlib.sha256(b"secret").hexdigest(),
            "run_dir": "/tmp/daily-run",
            "cwd": "/tmp/daily-cwd",
            "effort": "xhigh",
            "close_on_done": 1,
            "label": None,
            "excluded_families": None,
            "prompt_source": None,
        }
    return {
        "id": sid,
        "engine": "opencode",
        "program": None,
        "program_kind": "freestanding",
        "socket": None,
        "parent": parent,
        "role": role,
        "model": None,
        "requested_model": requested_model,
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
    }


@pytest.mark.parametrize("existing_engine", ["opencode", "claude", "antigravity"])
@pytest.mark.parametrize("auth_mode", ["attested_job_start", "attested_peer"])
def test_open_daily_row_refuses_second_daily_start_on_every_engine(
    existing_engine: str,
    auth_mode: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Running (live_state = 'running') daily row on any engine refuses a second job:oc-engine-daily start."""
    store = _open_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                f"daily-open-{existing_engine}",
                engine=existing_engine,
                live_state="running",
            )

        monkeypatch.setattr(identity, "load_extension_fillers", _empty_extensions)
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))

        def _forbid_read_process(*_a: Any, **_kw: Any) -> str:
            raise AssertionError("open daily row must refuse before calling read_process")

        monkeypatch.setattr(state_process, "read_process", _forbid_read_process)

        start_kwargs: dict[str, Any] = {"env": {}, "now": 2000.0}
        if auth_mode == "attested_job_start":
            start_kwargs["attested_job_start"] = True
        else:
            start_kwargs["attested_peer"] = "job:oc-engine-daily"

        with pytest.raises(StateRefused) as exc:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row=_core_row("ses_daily_second", engine="opencode"),
                    **start_kwargs,
                )

        assert exc.value.code == "daily_session_counted"
        assert exc.value.message == f"daily session daily-open-{existing_engine} is running"
        assert store.read("SELECT id FROM sessions WHERE id = 'ses_daily_second'") == []
    finally:
        store.close()


@pytest.mark.parametrize("existing_engine", ["claude", "antigravity"])
@pytest.mark.parametrize("proc_state", ["alive", "not known"])
def test_close_requested_witnessed_daily_row_refuses_when_alive_or_not_known(
    existing_engine: str,
    proc_state: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stopped Claude/Neon daily row (our act, generation not drained) fails closed when I-9 read_process returns alive or not known."""
    store = _open_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                f"daily-closing-{existing_engine}",
                engine=existing_engine,
                live_state="stopped",
                pid=43210,
                pid_start=998877,
                boot_id="boot-daily-1",
            )

        monkeypatch.setattr(identity, "load_extension_fillers", _empty_extensions)
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))

        seen_calls: list[tuple[Any, Any, Any]] = []

        def _fake_read_process(pid: Any, pid_start: Any, boot_id: Any) -> str:
            seen_calls.append((pid, pid_start, boot_id))
            return proc_state

        monkeypatch.setattr(state_process, "read_process", _fake_read_process)

        with pytest.raises(StateRefused) as exc:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row=_core_row("ses_daily_blocked", engine="opencode"),
                    attested_job_start=True,
                    env={},
                    now=2000.0,
                )

        assert exc.value.code == "daily_session_counted"
        assert exc.value.message == f"daily session daily-closing-{existing_engine} is stopped but {proc_state}"
        assert seen_calls == [(43210, 998877, "boot-daily-1")]
        assert store.read("SELECT id FROM sessions WHERE id = 'ses_daily_blocked'") == []
    finally:
        store.close()


@pytest.mark.parametrize("existing_engine", ["claude", "antigravity"])
def test_close_requested_witnessed_daily_row_with_null_pid_fails_closed_via_real_read_process(
    existing_engine: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real I-9 read_process + Design §3.1:38 boot-change proof for stopped pid IS NULL daily rows.

    - Same boot (boot_id matches current kernel boot_id): refuses daily_session_counted ('not known').
    - Unreadable current boot_id: refuses daily_session_counted ('not known').
    - Row boot_id IS NULL even on a different boot: refuses daily_session_counted ('not known').
    - Different boot (boot_id != readable current kernel boot_id): admits the next daily start without
      mutating process.read_process's I-9 contract (read_process(None, None, 'boot-old') stays 'not known').
    """
    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-old\n", encoding="utf-8")
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", boot_file)
    monkeypatch.setattr(identity, "load_extension_fillers", _empty_extensions)
    monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))

    store = _open_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                f"daily-null-pid-{existing_engine}",
                engine=existing_engine,
                live_state="stopped",
                pid=None,
                pid_start=None,
                boot_id="boot-old",
                drained_generation=None,
            )

        # 1. Same boot: refuses fail-closed via real read_process -> 'not known'.
        with pytest.raises(StateRefused) as exc_same:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row=_core_row("ses_daily_null_pid_same_boot", engine="opencode"),
                    attested_job_start=True,
                    env={},
                    now=2000.0,
                )
        assert exc_same.value.code == "daily_session_counted"
        assert "not known" in exc_same.value.message

        # 2. Unreadable current boot_id: refuses fail-closed ('not known').
        monkeypatch.setattr(state_process, "BOOT_ID_PATH", tmp_path / "missing_boot_id")
        with pytest.raises(StateRefused) as exc_unreadable:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row=_core_row("ses_daily_null_pid_unreadable", engine="opencode"),
                    attested_job_start=True,
                    env={},
                    now=2001.0,
                )
        assert exc_unreadable.value.code == "daily_session_counted"
        assert "not known" in exc_unreadable.value.message

        # 3. Different boot: honors Design §3.1:38 boot-change proof and admits next daily start,
        #    while process.read_process keeps its exact I-9 contract (pid is None -> 'not known').
        boot_file.write_text("boot-new\n", encoding="utf-8")
        monkeypatch.setattr(state_process, "BOOT_ID_PATH", boot_file)
        assert state_process.read_process(None, None, "boot-old") == "not known"

        with store.write("state") as tx:
            res_rebooted = state_sessions.start(
                tx,
                core_row=_core_row("ses_daily_after_reboot", engine="opencode"),
                attested_job_start=True,
                env={},
                now=2002.0,
            )
        assert res_rebooted == {"session": "ses_daily_after_reboot", "generation": None, "refused": False}

        # Stop the newly admitted OpenCode daily row so we can check null row boot_id fail-closed.
        with store.write("state") as tx:
            # [ap:40QKKD] rev 5 §2.1/§4.1: a row our act stopped is live_state='stopped' (no close flag on OpenCode).
            tx.execute("UPDATE sessions SET live_state = 'stopped' WHERE id = 'ses_daily_after_reboot'")
            _seed_session(
                tx,
                f"daily-null-boot-{existing_engine}",
                engine=existing_engine,
                live_state="stopped",
                pid=None,
                pid_start=None,
                boot_id=None,
                drained_generation=None,
            )

        # 4. Null boot_id on row still refuses fail-closed even when current boot_id is readable.
        with pytest.raises(StateRefused) as exc_null_boot:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row=_core_row("ses_daily_null_boot_blocked", engine="opencode"),
                    attested_job_start=True,
                    env={},
                    now=2005.0,
                )
        assert exc_null_boot.value.code == "daily_session_counted"
        assert "not known" in exc_null_boot.value.message
    finally:
        store.close()


@pytest.mark.parametrize("existing_engine", ["claude", "antigravity"])
def test_close_requested_witnessed_daily_row_admits_when_gone(
    existing_engine: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stopped Claude/Neon daily row stops counting once I-9 read_process returns 'gone'."""
    store = _open_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                f"daily-gone-{existing_engine}",
                engine=existing_engine,
                live_state="stopped",
                pid=54321,
                pid_start=112233,
                boot_id="boot-daily-2",
            )

        monkeypatch.setattr(identity, "load_extension_fillers", _empty_extensions)
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))

        seen_calls: list[tuple[Any, Any, Any]] = []

        def _fake_read_process(pid: Any, pid_start: Any, boot_id: Any) -> str:
            seen_calls.append((pid, pid_start, boot_id))
            return "gone"

        monkeypatch.setattr(state_process, "read_process", _fake_read_process)

        with store.write("state") as tx:
            res = state_sessions.start(
                tx,
                core_row=_core_row("agy_daily_new", engine="antigravity"),
                attested_job_start=True,
                env={},
                now=2000.0,
            )

        assert res == {"session": "agy_daily_new", "generation": 1, "refused": False}
        assert seen_calls == [(54321, 112233, "boot-daily-2")]
        # [ap:40QKKD] rev 5 §4.3 Start: the admitted row is live_state='running'.
        row = store.read("SELECT started_by_job, live_state FROM sessions WHERE id = 'agy_daily_new'")[0]
        assert row["started_by_job"] == "job:oc-engine-daily"
        assert row["live_state"] == "running"
    finally:
        store.close()


def test_close_requested_opencode_daily_row_admits_without_calling_read_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Honors [ap:6CS150]: stopped OpenCode daily rows stop counting immediately and never call read_process."""
    store = _open_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                "ses_daily_closed_oc",
                engine="opencode",
                live_state="stopped",
            )

        monkeypatch.setattr(identity, "load_extension_fillers", _empty_extensions)
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))

        def _forbid_read_process(*_a: Any, **_kw: Any) -> str:
            raise AssertionError("close-requested OpenCode daily row must NEVER call read_process")

        monkeypatch.setattr(state_process, "read_process", _forbid_read_process)

        with store.write("state") as tx:
            res = state_sessions.start(
                tx,
                core_row=_core_row("ses_daily_next_oc", engine="opencode"),
                attested_job_start=True,
                env={},
                now=2000.0,
            )

        assert res == {"session": "ses_daily_next_oc", "generation": None, "refused": False}
        row = store.read("SELECT started_by_job, live_state FROM sessions WHERE id = 'ses_daily_next_oc'")[0]
        assert row["started_by_job"] == "job:oc-engine-daily"
        assert row["live_state"] == "running"
    finally:
        store.close()


def test_mixed_history_daily_rows_refuse_until_every_counted_row_leaves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Historical gone/stopped rows are ignored while any remaining stopped-but-alive row still refuses."""
    store = _open_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_hist_oc", engine="opencode", live_state="stopped")
            _seed_session(tx, "cc-hist-gone", engine="claude", live_state="stopped", pid=1001, pid_start=11)
            _seed_session(tx, "agy-hist-alive", engine="antigravity", live_state="stopped", pid=2002, pid_start=22)

        monkeypatch.setattr(identity, "load_extension_fillers", _empty_extensions)
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))

        verdicts = {1001: "gone", 2002: "alive"}
        monkeypatch.setattr(state_process, "read_process", lambda pid, _s, _b: verdicts[pid])

        with pytest.raises(StateRefused) as exc:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row=_core_row("ses_daily_after_mix", engine="opencode"),
                    attested_job_start=True,
                    env={},
                    now=2000.0,
                )
        assert exc.value.code == "daily_session_counted"
        assert "agy-hist-alive" in exc.value.message

        verdicts[2002] = "gone"
        with store.write("state") as tx:
            res = state_sessions.start(
                tx,
                core_row=_core_row("ses_daily_after_mix", engine="opencode"),
                attested_job_start=True,
                env={},
                now=2001.0,
            )
        assert res == {"session": "ses_daily_after_mix", "generation": None, "refused": False}
    finally:
        store.close()


def test_oc_engine_daily_with_real_start_write_modules_refuses_alive_and_admits_gone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mirrors test_oc_engine_daily.py:340-405 with real extension fillers and start_write_modules()."""
    store = _open_full_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                "cc-daily-alive",
                engine="claude",
                started_at=1900.0,
                live_state="stopped",
                pid=7001,
                pid_start=1111,
                boot_id="boot-1",
            )

        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))

        proc_verdict = {"state": "alive"}
        monkeypatch.setattr(state_process, "read_process", lambda *_a, **_kw: proc_verdict["state"])

        def _start_via_core_i16(**kw: Any) -> dict[str, Any]:
            with kw["store"].write(start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row=_core_row("ses_daily_second", engine="opencode"),
                    attested_job_start=True,
                    env=kw["env"],
                    now=2000.0,
                )
            return {"session": "ses_daily_second", "message_id": 1}

        refused = oc_engine.daily(
            now=2000.0,
            direct=True,
            store=store,
            start_seat=_start_via_core_i16,
            run_root=tmp_path / "daily",
            env={},
        )
        assert refused["state"] == "refused"
        assert refused["code"] == 1
        assert refused["reason"] == "daily_session_counted"
        assert store.read("SELECT id FROM sessions WHERE id = 'ses_daily_second'") == []

        proc_verdict["state"] = "gone"
        admitted = oc_engine.daily(
            now=2001.0,
            direct=True,
            store=store,
            start_seat=_start_via_core_i16,
            run_root=tmp_path / "daily",
            env={},
        )
        assert admitted["state"] == "started"
        assert admitted["code"] == 0
        assert admitted["session"] == "ses_daily_second"
        row = store.read("SELECT started_by_job FROM sessions WHERE id = 'ses_daily_second'")[0]
        assert row["started_by_job"] == "job:oc-engine-daily"
    finally:
        store.close()


def test_non_daily_starts_unaffected_while_daily_row_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-daily starts (other listed jobs, caller_check sessions, plain freestanding) stay completely untouched."""
    store = _open_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-daily-active", engine="claude", live_state="running")
            _seed_session(
                tx,
                "ses_caller_open",
                engine="opencode",
                role="manager",
                started_by_job=None,
                live_state="running",
            )

        monkeypatch.setattr(identity, "load_extension_fillers", _empty_extensions)

        def _forbid_read_process(*_a: Any, **_kw: Any) -> str:
            raise AssertionError("non-daily starts must never invoke daily read_process checks")

        monkeypatch.setattr(state_process, "read_process", _forbid_read_process)

        # 1. Different attested job (job:oc-standing-recover) is unaffected.
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-standing-recover"))
        with store.write("state") as tx:
            r_job = state_sessions.start(
                tx,
                core_row=_core_row("ses_other_job", engine="opencode", role="standing"),
                attested_job_start=True,
                env={},
                now=2000.0,
            )
        assert r_job == {"session": "ses_other_job", "generation": None, "refused": False}

        # 2. Session-attested caller_check start is unaffected.
        with store.write("state") as tx:
            r_caller = state_sessions.start(
                tx,
                core_row=_core_row("ses_by_caller", engine="opencode", parent="ses_caller_open"),
                caller_check={"caller": "ses_caller_open", "env": {"OPENCODE_SESSION_ID": "ses_caller_open"}},
                now=2001.0,
            )
        assert r_caller == {"session": "ses_by_caller", "generation": None, "refused": False}

        # 3. Unattested freestanding start (started_by_job=None) is unaffected.
        with store.write("state") as tx:
            r_plain = state_sessions.start(
                tx,
                core_row=_core_row("ses_plain_free", engine="opencode"),
                now=2002.0,
            )
        assert r_plain == {"session": "ses_plain_free", "generation": None, "refused": False}
    finally:
        store.close()


def test_start_key_forwarding_and_post_create_refusal_mode_stay_intact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """post_create_refusal_mode catches daily_session_counted cleanly with X12(start_key) and does not wedge later daily starts."""
    store = _open_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                "cc-daily-busy",
                engine="claude",
                live_state="stopped",
                pid=8801,
                pid_start=5566,
                boot_id="boot-sk",
            )

        events: list[tuple[str, dict[str, Any]]] = []

        def _x1(_tx: Any, **kw: Any) -> None:
            events.append(("X1", kw))

        def _x6(_tx: Any, **kw: Any) -> None:
            events.append(("X6", kw))

        def _x12(_tx: Any, **kw: Any) -> None:
            events.append(("X12", kw))

        exts = CoreExtensions(
            hooks={"X1": [("F1", _x1)], "X6": [("F2", _x6)], "X12": [("F2", _x12)]},
            store_modules={},
            contexts={},
            pieces=("F1", "F2"),
        )
        monkeypatch.setattr(identity, "load_extension_fillers", lambda *_a, **_kw: exts)
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))

        verdict = {"state": "alive"}
        monkeypatch.setattr(state_process, "read_process", lambda *_a, **_kw: verdict["state"])

        # 1. OpenCode post_create_refusal_mode=True catches daily_session_counted, inserts a stopped row and fires X12 with start_key.
        with store.write("state") as tx:
            res_ref = state_sessions.start(
                tx,
                core_row=_core_row("ses_daily_refused_oc", engine="opencode"),
                attested_job_start=True,
                native_source="ses_src_ref",
                start_key="sk-daily-ref-1",
                post_create_refusal_mode=True,
                env={},
                now=2000.0,
            )
        assert res_ref["refused"] is True
        assert res_ref["code"] == "daily_session_counted"
        # [ap:40QKKD] rev 5 §2.1/§4.1: a refused start records live_state='stopped'; the close flag and its writer are retired.
        assert res_ref["live_state"] == "stopped"
        ref_row = store.read("SELECT started_by_job, live_state FROM sessions WHERE id = 'ses_daily_refused_oc'")[0]
        assert ref_row["started_by_job"] == "job:oc-engine-daily"
        assert ref_row["live_state"] == "stopped"
        # [ap:40QKKD] rev 5 §4.1/§5.5: X6's routing close is deleted with the close writer; the refused row fires X12 only.
        assert not any(name == "X6" for name, _kw in events)
        assert any(
            name == "X12"
            and kw["phase"] == "outcome"
            and kw["outcome"] == "refused:daily_session_counted"
            and kw["start_key"] == "sk-daily-ref-1"
            for name, kw in events
        )
        # X1 gate never ran because I-16 refused before X1.
        assert not any(name == "X1" for name, _kw in events)

        # 2. Once cc-daily-busy is gone, the closed OpenCode refused row does NOT block the next daily start, and start_key forwards to X1/X12.
        events.clear()
        verdict["state"] = "gone"
        with store.write("state") as tx:
            res_ok = state_sessions.start(
                tx,
                core_row=_core_row("ses_daily_ok_oc", engine="opencode"),
                attested_job_start=True,
                native_source="ses_src_ok",
                start_key="sk-daily-ok-2",
                env={},
                now=2001.0,
            )
        assert res_ok == {"session": "ses_daily_ok_oc", "generation": None, "refused": False}
        assert any(name == "X1" and kw["phase"] == "gate" and kw["start_key"] == "sk-daily-ok-2" for name, kw in events)
        assert any(name == "X1" and kw["phase"] == "record" and kw["start_key"] == "sk-daily-ok-2" for name, kw in events)
        assert any(
            name == "X12" and kw["phase"] == "outcome" and kw["outcome"] == "created" and kw["start_key"] == "sk-daily-ok-2"
            for name, kw in events
        )
    finally:
        store.close()


def test_wo1_daily_counted_partial_index_migration_and_explain_query_plan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WO-1/WO-3: step 8 -> step 9 migration installs idx_sessions_daily_counted and sessions.start EQP uses it with zero SCAN sessions."""
    # 1. Step 8 -> step 9 upgrade preserves existing rows and installs idx_sessions_daily_counted.
    mig_store = Store.open(tmp_path / "mig_step9.sqlite3", create=True)
    try:
        mig_store.schema("state", state_schema.STATE_SCHEMA[:8], min_writer_version=8, min_reader_version=8)
        assert (
            mig_store.read(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'idx_sessions_daily_counted'"
            )
            == []
        )
        with mig_store.write("state") as tx:
            _seed_step8_closed_session(tx, "pre-step9-hist")

        assert state_schema.ensure(mig_store) == 9
        assert state_schema.ensure(mig_store) == 9  # idempotent
        idx_rows = [
            r for r in mig_store.read("PRAGMA index_list(sessions)") if r["name"] == "idx_sessions_daily_counted"
        ]
        assert len(idx_rows) == 1
        assert idx_rows[0]["unique"] == 0 and idx_rows[0]["partial"] == 1 and idx_rows[0]["origin"] == "c"
        assert [r["name"] for r in mig_store.read("PRAGMA index_info(idx_sessions_daily_counted)")] == [
            "started_by_job",
            "id",
        ]
        assert mig_store.read("SELECT id FROM sessions WHERE id = 'pre-step9-hist'")[0]["id"] == "pre-step9-hist"
    finally:
        mig_store.close()

    # 2. Trace the exact SQL executed by sessions.start for job:oc-engine-daily and verify EXPLAIN QUERY PLAN.
    store = _open_full_store()
    try:
        monkeypatch.setattr(identity, "load_extension_fillers", _empty_extensions)
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))

        traced: list[str] = []
        store.db.set_trace_callback(traced.append)
        try:
            with store.write("state") as tx:
                res = state_sessions.start(
                    tx,
                    core_row=_core_row("ses_daily_eqp_probe", engine="opencode"),
                    attested_job_start=True,
                    env={},
                    now=2000.0,
                )
            assert res == {"session": "ses_daily_eqp_probe", "generation": None, "refused": False}
        finally:
            store.db.set_trace_callback(None)

        daily_selects = [
            sql
            for sql in traced
            if sql.lstrip().upper().startswith("SELECT") and "started_by_job" in sql and "job:oc-engine-daily" in sql
        ]
        assert len(daily_selects) == 1, traced
        executed_sql = daily_selects[0]

        for label, sql_variant in (
            ("executed", executed_sql),
            ("unhinted", executed_sql.replace(" INDEXED BY idx_sessions_daily_counted", "")),
        ):
            plans = [r["detail"] for r in store.read("EXPLAIN QUERY PLAN " + sql_variant)]
            joined = " | ".join(plans)
            assert "SEARCH sessions USING INDEX idx_sessions_daily_counted" in joined, (label, plans)
            assert "SCAN sessions" not in joined, (label, plans)
            assert "TEMP B-TREE" not in joined, (label, plans)
    finally:
        store.close()


def test_wo1_bounded_scaling_excludes_historical_closed_and_drained_daily_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WO-1/WO-3: 600+ non-daily rows and 90+ closed OpenCode / drained Claude & Neon daily rows trigger 0 read_process calls."""
    store = _open_full_store()
    try:
        with store.write("state") as tx:
            # 600 non-daily rows across all engines and jobs.
            for idx in range(600):
                eng = ("claude", "opencode", "antigravity")[idx % 3]
                job = (None, "job:oc-optimizer", "job:oc-mem-claims")[idx % 3]
                _seed_session(
                    tx,
                    f"non-daily-{idx:04d}",
                    engine=eng,
                    started_by_job=job,
                    started_at=100.0 + idx,
                    live_state="running" if idx % 2 == 0 else "stopped",
                    pid=10000 + idx,
                    pid_start=50000 + idx,
                    boot_id="boot-scale",
                    generation=1,
                    drained_generation=None,
                )
            # 30 stopped OpenCode daily rows.
            for idx in range(30):
                _seed_session(
                    tx,
                    f"hist-daily-oc-{idx:03d}",
                    engine="opencode",
                    started_by_job="job:oc-engine-daily",
                    started_at=1000.0 + idx,
                    live_state="stopped",
                )
            # 30 stopped drained Claude daily rows (including multi-gen drained_generation >= generation).
            for idx in range(30):
                gen = 1 + (idx % 3)
                _seed_session(
                    tx,
                    f"hist-daily-cc-{idx:03d}",
                    engine="claude",
                    started_by_job="job:oc-engine-daily",
                    started_at=1100.0 + idx,
                    live_state="stopped",
                    pid=20000 + idx,
                    pid_start=60000 + idx,
                    boot_id="boot-scale",
                    generation=gen,
                    drained_generation=gen,
                )
            # 30 stopped drained Neon daily rows.
            for idx in range(30):
                gen = 1 + (idx % 2)
                _seed_session(
                    tx,
                    f"hist-daily-agy-{idx:03d}",
                    engine="antigravity",
                    started_by_job="job:oc-engine-daily",
                    started_at=1200.0 + idx,
                    live_state="stopped",
                    pid=30000 + idx,
                    pid_start=70000 + idx,
                    boot_id="boot-scale",
                    generation=gen,
                    drained_generation=gen,
                )

        # Partial-index query visits 0 historical rows.
        assert store.read(state_sessions._DAILY_COUNTED_SESSIONS_SQL) == []

        monkeypatch.setattr(identity, "load_extension_fillers", _empty_extensions)
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))

        seen_probes: list[tuple[Any, Any, Any]] = []

        def _forbid_probe(pid: Any, pid_start: Any, boot_id: Any) -> str:
            seen_probes.append((pid, pid_start, boot_id))
            raise AssertionError(f"historical row must never be probed: {(pid, pid_start, boot_id)!r}")

        monkeypatch.setattr(state_process, "read_process", _forbid_probe)

        with store.write("state") as tx:
            res = state_sessions.start(
                tx,
                core_row=_core_row("ses_daily_scale_ok", engine="opencode"),
                attested_job_start=True,
                env={},
                now=3000.0,
            )
        assert res == {"session": "ses_daily_scale_ok", "generation": None, "refused": False}
        assert seen_probes == []

        # Stop the admitted OpenCode row, then seed a stopped gen-2 Claude row with drained_generation=1
        # (current generation NOT yet drained): it MUST still be visited and probed until generation 2 drains.
        with store.write("state") as tx:
            # [ap:40QKKD] rev 5 §2.1/§4.1: a row our act stopped is live_state='stopped' (no close flag on OpenCode).
            tx.execute("UPDATE sessions SET live_state = 'stopped' WHERE id = 'ses_daily_scale_ok'")
            _seed_session(
                tx,
                "cc-daily-gen2-undrained",
                engine="claude",
                started_by_job="job:oc-engine-daily",
                started_at=3002.0,
                live_state="stopped",
                pid=44444,
                pid_start=88888,
                boot_id="boot-scale",
                generation=2,
                drained_generation=1,
            )

        probed_active: list[tuple[Any, Any, Any]] = []
        monkeypatch.setattr(
            state_process,
            "read_process",
            lambda pid, ps, b: (probed_active.append((pid, ps, b)), "alive")[1],
        )
        with pytest.raises(StateRefused) as exc_gen2:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row=_core_row("ses_daily_blocked_gen2", engine="opencode"),
                    attested_job_start=True,
                    env={},
                    now=3004.0,
                )
        assert exc_gen2.value.code == "daily_session_counted"
        assert probed_active == [(44444, 88888, "boot-scale")]

        # Once generation 2 is recorded drained, SQLite drops it from idx_sessions_daily_counted -> 0 probes!
        with store.write("state") as tx:
            assert state_sessions.record_drained(tx, session="cc-daily-gen2-undrained", generation=2, now=3005.0)
        assert store.read(state_sessions._DAILY_COUNTED_SESSIONS_SQL) == []

        monkeypatch.setattr(state_process, "read_process", _forbid_probe)
        with store.write("state") as tx:
            res2 = state_sessions.start(
                tx,
                core_row=_core_row("ses_daily_after_drain", engine="opencode"),
                attested_job_start=True,
                env={},
                now=3006.0,
            )
        assert res2 == {"session": "ses_daily_after_drain", "generation": None, "refused": False}

        # Running Claude row with drained_generation == generation STILL refuses without calling read_process.
        with store.write("state") as tx:
            # [ap:40QKKD] rev 5 §2.1/§4.1: a row our act stopped is live_state='stopped' (no close flag on OpenCode).
            tx.execute("UPDATE sessions SET live_state = 'stopped' WHERE id = 'ses_daily_after_drain'")
            _seed_session(
                tx,
                "cc-daily-open-drained",
                engine="claude",
                started_by_job="job:oc-engine-daily",
                started_at=3008.0,
                live_state="running",
                pid=44445,
                pid_start=88889,
                boot_id="boot-scale",
                generation=1,
                drained_generation=1,
            )
        with pytest.raises(StateRefused) as exc_open:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row=_core_row("ses_daily_blocked_open", engine="opencode"),
                    attested_job_start=True,
                    env={},
                    now=3009.0,
                )
        assert exc_open.value.code == "daily_session_counted"
        assert "cc-daily-open-drained" in exc_open.value.message
    finally:
        store.close()


@pytest.mark.parametrize("existing_engine", ["claude", "antigravity"])
def test_wo2_open_null_pid_row_still_refuses_across_reboot_while_close_failed_start_recovers(
    existing_engine: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WO-2: running pid IS NULL daily row still refuses even after boot change, whereas close_failed_start recovers on new boot."""
    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-old\n", encoding="utf-8")
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", boot_file)
    exts = CoreExtensions(
        hooks={"X1": [("F1", lambda *_a, **_kw: None)]},
        store_modules={},
        contexts={},
        pieces=("F1",),
    )
    monkeypatch.setattr(identity, "load_extension_fillers", lambda *_a, **_kw: exts)
    monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))

    store = _open_full_store()
    try:
        sid_failed = f"daily-cfs-{existing_engine}"
        # Start a daily Claude/Neon row (pid IS NULL at start, boot_id='boot-old').
        with store.write("state") as tx:
            row = _core_row(sid_failed, engine=existing_engine)
            row["boot_id"] = "boot-old"
            state_sessions.start(
                tx,
                core_row=row,
                attested_job_start=True,
                env={},
                now=1000.0,
            )

        # Even if the kernel boot changes while the row is STILL RUNNING, running daily rows ALWAYS refuse without /proc.
        boot_file.write_text("boot-new\n", encoding="utf-8")
        with pytest.raises(StateRefused) as exc_open:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row=_core_row("ses_daily_blocked_open_reboot", engine="opencode"),
                    attested_job_start=True,
                    env={},
                    now=1001.0,
                )
        assert exc_open.value.code == "daily_session_counted"
        assert "is open" in exc_open.value.message

        # Simulate close_failed_start (live_state='stopped' by our act while pid IS NULL, boot_id='boot-old').
        with store.write("state") as tx:
            closed_at = state_sessions.close_failed_start(tx, session=sid_failed, now=1002.0)
        assert closed_at == 1002.0
        # [ap:40QKKD] rev 5 §4.1/§5.3: the stop act is recorded as live_state='stopped' with stop_act_generation = generation
        # (ended_by_act); the close flag and its closer column are retired (§2.1 14d).
        cfs_row = store.read(
            "SELECT pid, pid_start, boot_id, generation, live_state, stop_act_generation "
            "FROM sessions WHERE id = ?",
            (sid_failed,),
        )[0]
        assert cfs_row["pid"] is None
        assert cfs_row["pid_start"] is None
        assert cfs_row["boot_id"] == "boot-old"
        assert cfs_row["live_state"] == "stopped"
        assert cfs_row["stop_act_generation"] == cfs_row["generation"]

        # On the SAME boot ('boot-old'), close_failed_start row refuses fail-closed via real read_process.
        boot_file.write_text("boot-old\n", encoding="utf-8")
        with pytest.raises(StateRefused) as exc_same:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row=_core_row("ses_daily_cfs_same_boot", engine="opencode"),
                    attested_job_start=True,
                    env={},
                    now=1003.0,
                )
        assert exc_same.value.code == "daily_session_counted"
        assert "not known" in exc_same.value.message

        # After reboot ('boot-new'), close_failed_start row no longer deadlocks job:oc-engine-daily.
        boot_file.write_text("boot-new\n", encoding="utf-8")
        with store.write("state") as tx:
            res_ok = state_sessions.start(
                tx,
                core_row=_core_row("ses_daily_cfs_recovered", engine="opencode"),
                attested_job_start=True,
                env={},
                now=1004.0,
            )
        assert res_ok == {"session": "ses_daily_cfs_recovered", "generation": None, "refused": False}
    finally:
        store.close()
