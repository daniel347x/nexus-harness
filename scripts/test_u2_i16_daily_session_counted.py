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
    close_requested_at: float | None = None,
    close_requested_by: str | None = None,
    pid: int | None = 7001,
    pid_start: int | None = 1111,
    boot_id: str | None = "boot-1",
    generation: int | None = 1,
    binding_sha256: str | None = None,
    run_dir: str | None = None,
    cwd: str | None = None,
    effort: str | None = None,
) -> None:
    is_witnessed = engine in ("claude", "antigravity")
    eff_gen = generation if is_witnessed else None
    eff_pid = pid if is_witnessed else None
    eff_pid_start = pid_start if is_witnessed else None
    eff_boot = boot_id if is_witnessed else None
    eff_bind = binding_sha256 if binding_sha256 is not None else ("bind-sha" if is_witnessed else None)
    eff_run_dir = run_dir if run_dir is not None else ("/tmp/daily-run" if is_witnessed else None)
    eff_cwd = cwd if cwd is not None else ("/tmp/daily-cwd" if is_witnessed else None)
    eff_effort = effort if effort is not None else ("xhigh" if is_witnessed else None)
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
            ?, ?, NULL, NULL, NULL, ?,
            NULL, 'openai/gpt-6-sol', NULL, NULL,
            ?, ?, ?, ?, ?, NULL, NULL,
            NULL, NULL, 0, NULL,
            0, NULL, NULL,
            NULL, NULL, NULL,
            ?, ?, ?, ?,
            NULL, 'freestanding', NULL, ?, ?, ?, NULL,
            NULL, 1, NULL, NULL, NULL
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
            close_requested_at,
            close_requested_by,
            eff_run_dir,
            eff_cwd,
            eff_effort,
        ),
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
    """Open (close_requested_at IS NULL) daily row on any engine refuses a second job:oc-engine-daily start."""
    store = _open_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                f"daily-open-{existing_engine}",
                engine=existing_engine,
                close_requested_at=None,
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
        assert f"daily-open-{existing_engine}" in exc.value.message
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
    """Close-requested Claude/Neon daily row fails closed when I-9 read_process returns alive or not known."""
    store = _open_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                f"daily-closing-{existing_engine}",
                engine=existing_engine,
                close_requested_at=1950.0,
                close_requested_by="job:oc-engine-daily",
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
        assert f"daily-closing-{existing_engine}" in exc.value.message
        assert proc_state in exc.value.message
        assert seen_calls == [(43210, 998877, "boot-daily-1")]
        assert store.read("SELECT id FROM sessions WHERE id = 'ses_daily_blocked'") == []
    finally:
        store.close()


@pytest.mark.parametrize("existing_engine", ["claude", "antigravity"])
def test_close_requested_witnessed_daily_row_with_null_pid_fails_closed_via_real_read_process(
    existing_engine: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unmocked I-9 read_process returns 'not known' on missing pid witness, so sessions.start fails closed."""
    store = _open_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                f"daily-null-pid-{existing_engine}",
                engine=existing_engine,
                close_requested_at=1950.0,
                close_requested_by="job:oc-engine-daily",
                pid=None,
                pid_start=None,
                boot_id="boot-daily-1",
            )

        monkeypatch.setattr(identity, "load_extension_fillers", _empty_extensions)
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))

        with pytest.raises(StateRefused) as exc:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row=_core_row("ses_daily_null_pid_blocked", engine="opencode"),
                    attested_job_start=True,
                    env={},
                    now=2000.0,
                )

        assert exc.value.code == "daily_session_counted"
        assert "not known" in exc.value.message
    finally:
        store.close()


@pytest.mark.parametrize("existing_engine", ["claude", "antigravity"])
def test_close_requested_witnessed_daily_row_admits_when_gone(
    existing_engine: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Close-requested Claude/Neon daily row stops counting once I-9 read_process returns 'gone'."""
    store = _open_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                f"daily-gone-{existing_engine}",
                engine=existing_engine,
                close_requested_at=1950.0,
                close_requested_by="job:oc-engine-daily",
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
        row = store.read("SELECT started_by_job, close_requested_at FROM sessions WHERE id = 'agy_daily_new'")[0]
        assert row["started_by_job"] == "job:oc-engine-daily"
        assert row["close_requested_at"] is None
    finally:
        store.close()


def test_close_requested_opencode_daily_row_admits_without_calling_read_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Honors [ap:6CS150]: close-requested OpenCode daily rows stop counting immediately and never call read_process."""
    store = _open_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                "ses_daily_closed_oc",
                engine="opencode",
                close_requested_at=1950.0,
                close_requested_by="job:oc-engine-daily",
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
        row = store.read("SELECT started_by_job, close_requested_at FROM sessions WHERE id = 'ses_daily_next_oc'")[0]
        assert row["started_by_job"] == "job:oc-engine-daily"
        assert row["close_requested_at"] is None
    finally:
        store.close()


def test_mixed_history_daily_rows_refuse_until_every_counted_row_leaves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Historical gone/closed rows are ignored while any remaining close-requested alive row still refuses."""
    store = _open_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_hist_oc", engine="opencode", close_requested_at=1100.0)
            _seed_session(tx, "cc-hist-gone", engine="claude", close_requested_at=1200.0, pid=1001, pid_start=11)
            _seed_session(tx, "agy-hist-alive", engine="antigravity", close_requested_at=1900.0, pid=2002, pid_start=22)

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
                close_requested_at=1950.0,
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
            _seed_session(tx, "cc-daily-active", engine="claude", close_requested_at=None)
            _seed_session(
                tx,
                "ses_caller_open",
                engine="opencode",
                role="manager",
                started_by_job=None,
                close_requested_at=None,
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
    """post_create_refusal_mode catches daily_session_counted cleanly with X6/X12(start_key) and does not wedge later daily starts."""
    store = _open_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                "cc-daily-busy",
                engine="claude",
                close_requested_at=1950.0,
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

        # 1. OpenCode post_create_refusal_mode=True catches daily_session_counted, inserts closed row, fires X6+X12 with start_key.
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
        assert res_ref["close_requested_at"] == 2000.0
        ref_row = store.read(
            "SELECT started_by_job, close_requested_at, close_requested_by FROM sessions WHERE id = 'ses_daily_refused_oc'"
        )[0]
        assert ref_row["started_by_job"] == "job:oc-engine-daily"
        assert ref_row["close_requested_at"] == 2000.0
        assert ref_row["close_requested_by"] == "job:oc-engine-daily"
        assert any(name == "X6" and kw["session"] == "ses_daily_refused_oc" for name, kw in events)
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
