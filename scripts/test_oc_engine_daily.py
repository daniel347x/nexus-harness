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
    close_requested_at: float | None = None,
    pid: int | None = 7001,
    pid_start: int | None = 1111,
    boot_id: str | None = "boot-1",
) -> None:
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256, spool, read_offset,
            seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, close_requested_at, close_requested_by,
            engine_session_id, program_kind, transcript_path, run_dir, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source
        ) VALUES (
            ?, ?, NULL, NULL, NULL, 'worker',
            'anthropic/claude-opus-5-5', 'anthropic/claude-opus-5-5', NULL, NULL,
            1, ?, ?, ?, NULL, NULL, NULL,
            NULL, NULL, 0, NULL,
            0, NULL, NULL,
            NULL, NULL, NULL,
            ?, 'job:oc-engine-daily', ?, NULL,
            NULL, 'freestanding', NULL, NULL, NULL,
            NULL, 1, NULL, NULL, NULL
        )""",
        (sid, engine, pid, pid_start, boot_id, started_at, close_requested_at),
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


def test_daily_start_refused_while_daily_row_counted_including_close_requested_alive(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_daily_session(tx, "cc-daily-alive", started_at=1900.0, close_requested_at=1950.0)

        started_calls: list[Any] = []
        res = oc_engine.daily(
            now=2000.0,
            direct=True,
            store=store,
            start_seat=lambda **kw: started_calls.append(kw) or {"session": "never"},
            read_proc=lambda *_a, **_kw: "alive",
            run_root=tmp_path / "daily",
            env={},
        )
        assert res["state"] == "refused"
        assert res["reason"] == "daily_session_counted"
        assert res["session"] == "cc-daily-alive"
        assert started_calls == []
    finally:
        store.close()


def test_daily_session_one_hour_cutoff_closes_via_started_by_job_notifies_primary_and_unblocks_next_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_daily_session(tx, "cc-daily-old", started_at=1000.0, close_requested_at=None)

        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))
        stopped_engines: list[str] = []
        started_runs: list[str] = []

        def _close_engine(row: Any) -> dict[str, Any]:
            stopped_engines.append(str(row["id"]))
            return {"ok": True}

        def _start_seat(**kw: Any) -> dict[str, Any]:
            started_runs.append(str(kw["run_id"]))
            return {"session": "cc-daily-new", "message_id": 99}

        # Process reads gone once engine closer ran, unblocking the next daily pass immediately.
        res = oc_engine.daily(
            now=1000.0 + 3600.0,
            direct=True,
            store=store,
            start_seat=_start_seat,
            close_engine=_close_engine,
            read_proc=lambda *_a, **_kw: "gone" if "cc-daily-old" in stopped_engines else "alive",
            run_root=tmp_path / "daily",
            env={},
        )
        assert res["state"] == "started"
        assert res["session"] == "cc-daily-new"
        assert stopped_engines == ["cc-daily-old"]
        assert len(started_runs) == 1
        assert len(res["cutoffs"]) == 1

        old_row = store.read(
            "SELECT close_requested_at, close_requested_by FROM sessions WHERE id = 'cc-daily-old'"
        )[0]
        assert old_row["close_requested_at"] == 4600.0
        assert old_row["close_requested_by"] == "job:oc-engine-daily"

        notices = store.read("SELECT sender, \"to\", kind, key FROM messages WHERE key = 'daily-cutoff:cc-daily-old'")
        assert len(notices) == 1
        assert notices[0]["sender"] == "job:oc-engine-daily"
        assert notices[0]["to"] == "role:primary"
        assert notices[0]["kind"] == "notice"
    finally:
        store.close()
