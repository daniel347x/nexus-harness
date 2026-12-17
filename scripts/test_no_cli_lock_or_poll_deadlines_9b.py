"""9b-scoped Destination 2 mechanical, deadline, I-3 caller, and Room.await_boom_runs contract tests.

Filename carries the `_9b` suffix to remain 100% file-disjoint from parallel leg 9c's `_9c.py`.
Runs strictly on tmp_path and in-memory Room doubles: zero live stores, sockets, hosts, or Workflowy writes.
"""
from __future__ import annotations

import ctypes
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

PRODUCTION_9B_FILES: tuple[str, ...] = (
    "agy_records.py",
    "oc_view.py",
    "oc_view_now.py",
    "oc_view_sources.py",
    "oc_view_summary.py",
    "oc_view_reports.py",
    "oc_view_usage.py",
    "oc_view_cache.py",
    "oc_view_story.py",
    "oc_view_answer.py",
    "oc_view_find.py",
    "oc_view_research.py",
    "oc_view_run.py",
    "oc_claude_view.py",
    "oc_claude_usage.py",
    "oc_human.py",
    "oc_fork_packet.py",
    "oc_engage.py",
    "oc_peek.py",
    "oc_running.py",
    "oc_running_accounts.py",
    "oc_starred.py",
    "oc_wfsize.py",
    "oc_session.py",
    "oc_search.py",
    "session_display.py",
)


from engine.prog.boom import Boom
from engine.room import BoomRunNotFoundError, Room, RoomWatchError
from engine.state import process as state_process, schema as state_schema
from engine.store import Store


def test_await_boom_runs_delegates_to_room_arms_watch_before_read_wakes_post_commit_fails_loudly_on_watch_error_and_exits_on_cancelled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """oc_view_run.await_boom_runs and real Room.await_boom_runs arm inotify before read, wake on boom.wake, and fail loudly."""
    import oc_view_run as view_run

    assert view_run.TERMINAL == frozenset({"ready", "failed", "cancelled"})
    assert not hasattr(view_run, "wait_runs")
    assert hasattr(Room, "await_boom_runs")

    # Zero engine.sqlite3 or boom.wake references in any client module.
    for name in ("oc_view_run.py", "oc_view_now.py", "oc_view_find.py"):
        src = (SCRIPTS / name).read_text(encoding="utf-8")
        assert "engine.sqlite3" not in src, f"{name} must not name engine.sqlite3"
        assert "boom.wake" not in src, f"{name} must not name boom.wake"

    # Prove real file-backed Store + Boom + Room (zero mock _InotifyRoom, zero time.sleep).
    db_path = tmp_path / "boom_9b" / "engine.sqlite3"
    store = Store.open(db_path, create=True)
    try:
        state_schema.ensure(store)
        Boom.ensure(store)
        boom = Boom(store)
        boom.register_program("p1", "[ap:BM9B01]")
        witness = state_process.capture_witness(os.getpid())
        assert witness is not None

        enq_ready = boom.enqueue_run(
            program_uuid="p1",
            program="[ap:BM9B01]",
            account_key="summary",
            is_standing=True,
            mode="summary",
            kind="full",
            config_model="anthropic/claude-opus-5-5",
            config_effort="high",
            config_policy="standard",
        )
        enq_cancel = boom.enqueue_run(
            program_uuid="p1",
            program="[ap:BM9B01]",
            account_key="tools",
            is_standing=False,
            mode="tools",
            kind="full",
            config_model="anthropic/claude-opus-5-5",
            config_effort="high",
            config_policy="standard",
        )
        rid_ready = enq_ready["run"]["run_id"]
        rid_cancel = enq_cancel["run"]["run_id"]
        claimed = boom.claim_run(rid_ready, witness)
        assert claimed["status"] == "claimed"

        room = Room.over(store)
        order_log: list[str] = []
        armed_event = threading.Event()
        real_boom_run = room.boom_run
        real_read = os.read
        blocked_event = threading.Event()

        def _observed_boom_run(ident: str) -> dict[str, Any]:
            order_log.append(f"read:{ident}")
            return real_boom_run(ident)

        def _observed_read(fd: int, n: int) -> bytes:
            order_log.append("block")
            blocked_event.set()
            return real_read(fd, n)

        import engine.room as room_mod

        real_libc = room_mod._libc_inotify()
        real_add_watch = real_libc.inotify_add_watch

        class _ObservedLibc:
            def inotify_init1(self, flags: int) -> int:
                return int(real_libc.inotify_init1(flags))

            def inotify_add_watch(self, fd: int, path: bytes, mask: int) -> int:
                wd = int(real_add_watch(fd, path, mask))
                order_log.append("armed")
                armed_event.set()
                return wd

        monkeypatch.setattr(room_mod, "_libc_inotify", lambda: _ObservedLibc())
        monkeypatch.setattr(room, "boom_run", _observed_boom_run)
        monkeypatch.setattr(os, "read", _observed_read)

        producer_errors: list[BaseException] = []

        def _producer() -> None:
            try:
                assert armed_event.wait(timeout=5.0)
                assert blocked_event.wait(timeout=5.0)
                order_log.append("commit")
                res1 = boom.finish_no_generation(rid_ready, owner_witness=witness, reason="unchanged")
                assert res1["applied"] is True
                res2 = boom.cancel_run(rid_cancel, reason="user_cancelled")
                assert res2["applied"] is True
                order_log.append("wake")
            except BaseException as exc:  # noqa: BLE001 — wake blocked test thread loudly on error
                producer_errors.append(exc)
                (db_path.parent / "boom.wake").unlink(missing_ok=True)

        worker = threading.Thread(target=_producer, daemon=True)
        worker.start()
        finished = view_run.await_boom_runs([("p1", rid_ready), ("p1", rid_cancel), ("p1", rid_ready)], room=room)
        worker.join(timeout=5.0)
        assert not producer_errors, producer_errors
        assert not worker.is_alive()
        assert list(finished.keys()) == [rid_ready, rid_cancel]
        assert order_log[0] == "armed"
        assert "block" in order_log
        assert finished[rid_ready]["state"] == "ready"
        assert finished[rid_cancel]["state"] == "cancelled"

        # Already-terminal runs return immediately without calling os.read.
        order_log.clear()
        already = view_run.await_boom_runs([("p1", rid_ready), ("p1", rid_cancel)], room=room)
        assert already[rid_ready]["state"] == "ready"
        assert already[rid_cancel]["state"] == "cancelled"
        assert "block" not in order_log

        # Missing run fails loudly (never coerced to "ready").
        with pytest.raises(BoomRunNotFoundError, match="r-missing"):
            view_run.await_boom_runs([("p1", "r-missing")], room=room)

        # Watch initialization failure raises RoomWatchError loudly (never falls back to polling).
        class _FailLibc:
            def inotify_init1(self, flags: int) -> int:
                ctypes.set_errno(24)  # EMFILE
                return -1

            def inotify_add_watch(self, fd: int, path: bytes, mask: int) -> int:
                return -1

        monkeypatch.setattr(room_mod, "_libc_inotify", lambda: _FailLibc())
        with pytest.raises(RoomWatchError):
            view_run.await_boom_runs([("p1", rid_ready)], room=room)
    finally:
        store.close()


def test_summary_has_no_call_deadline() -> None:
    """oc_view_summary carries zero call_limit / CALL_SECONDS / claude_crunch / BoomNotMigrated / 'Dan' default."""
    import oc_view_summary

    for retired in ("CALL_SECONDS", "CALL_SCALE_TOKENS", "EFFORT_FACTOR", "call_limit", "_annual_guard_snapshot"):
        assert not hasattr(oc_view_summary, retired), f"oc_view_summary must not define {retired}"
    src = (SCRIPTS / "oc_view_summary.py").read_text(encoding="utf-8")
    for token in ("CALL_SECONDS", "CALL_SCALE_TOKENS", "EFFORT_FACTOR", "call_limit", "claude_crunch", "BoomNotMigrated", "OC_VIEW_SUMMARY_MODEL"):
        assert token not in src, f"oc_view_summary.py must not contain {token}"


def test_view_now_and_find_identify_manager_via_i3_room_no_transcript_scrape() -> None:
    """oc_view_now and oc_view_find identify Manager callers strictly via I-3 session_identity + Room.session."""
    import oc_view_find
    import oc_view_now

    for mod_name, mod in (("oc_view_now", oc_view_now), ("oc_view_find", oc_view_find)):
        for retired in ("CALL_SEEN_S", "TRANSCRIPT_TAIL", "_holds_call", "own_call_background", "own_shell_background", "manager_call", "MANAGER_FOREGROUND_S"):
            assert not hasattr(mod, retired), f"{mod_name} must not define {retired}"

    class _MgrRoom:
        def __init__(self, rows: dict[str, dict[str, Any]], *, broken: bool = False) -> None:
            self._rows = rows
            self._broken = broken
            self.store = self

        def close(self) -> None:
            return None

        def session(self, sid: str, *, live: bool = True) -> dict[str, Any]:
            del live
            if self._broken:
                return {"ok": False, "error": {"code": "store_error", "message": "corrupt"}}
            row = self._rows.get(sid)
            if row is None:
                return {"ok": False, "error": {"code": "not_found", "message": sid}}
            return {"ok": True, "data": dict(row)}

    room = _MgrRoom(
        {
            "cc-mgr-1": {"id": "cc-mgr-1", "role": "manager", "engine": "claude"},
            "ses-wk-1": {"id": "ses-wk-1", "role": "worker", "engine": "opencode"},
        }
    )
    mgr = oc_view_now.identify_manager_caller(env={"CC_CONTEXT_EXECUTION_ID": "cc-mgr-1"}, room=room)
    assert mgr == {"session_id": "cc-mgr-1", "role": "manager", "engine": "claude"}
    assert oc_view_now.identify_manager_caller(env={"OPENCODE_SESSION_ID": "ses-wk-1"}, room=room) is None
    assert oc_view_now.identify_manager_caller(env={}, room=room) is None
    with pytest.raises(RuntimeError):
        oc_view_now.identify_manager_caller(env={"CC_CONTEXT_EXECUTION_ID": "cc-mgr-1"}, room=_MgrRoom({}, broken=True))


def test_wfsize_and_session_no_tag_or_title_discovery() -> None:
    """oc_wfsize uses Room.programs() + hung-run systemd unit; oc_session drops all Ledger tag/title discovery."""
    import ast

    wfsize_src = (SCRIPTS / "oc_wfsize.py").read_text(encoding="utf-8")
    for token in ("oc_seal_status", "program_root_tag", "oc_archive_schedule", "quick_state"):
        assert token not in wfsize_src, f"oc_wfsize.py must not contain {token}"
    wfsize_tree = ast.parse(wfsize_src)
    wfsize_names = {
        *(n.id for n in ast.walk(wfsize_tree) if isinstance(n, ast.Name)),
        *(a.name for n in ast.walk(wfsize_tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names),
    }
    assert "parse_root" not in wfsize_names, "oc_wfsize.py must not import or call parse_root"
    docstrings = {
        n.body[0].value
        for n in ast.walk(wfsize_tree)
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and n.body
        and isinstance(n.body[0], ast.Expr)
        and isinstance(n.body[0].value, ast.Constant)
        and isinstance(n.body[0].value.value, str)
    }
    code_strings = [
        n.value
        for n in ast.walk(wfsize_tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and n not in docstrings
    ]
    assert not any("#prog-root" in s for s in code_strings), "oc_wfsize.py must not use #prog-root in code"

    svc_path = SCRIPTS / "systemd" / "oc-wfsize.service"
    assert svc_path.is_file()
    svc_src = svc_path.read_text(encoding="utf-8")
    assert "User=" in svc_src
    assert "ExecStopPost=" in svc_src
    assert "TimeoutStartSec=3600" in svc_src
    for bad in ("/usr/bin/timeout", "ExecStart=-", "|| true", "TimeoutStartSec=0\n", "RuntimeMaxSec="):
        assert bad not in svc_src, f"oc-wfsize.service must not contain {bad!r}"

    sess_src = (SCRIPTS / "oc_session.py").read_text(encoding="utf-8")
    for token in ("_LEDGER_TAG", "_ledger_handle", "_ledger_program", "_all_ledgers", "_program_ledger", '"record_kind"', "oc_doorbell", "engine.seats"):
        assert token not in sess_src, f"oc_session.py must not contain {token}"


def test_view_find_human_and_view_no_sift_cache_or_swallow() -> None:
    """oc_view_find, oc_human, oc_view, oc_view_now, and oc_view_run contain zero sift cache or suppress(Exception)."""
    for name in ("oc_view_find.py", "oc_human.py", "oc_view.py", "oc_view_now.py", "oc_view_run.py"):
        src = (SCRIPTS / name).read_text(encoding="utf-8")
        for token in ("ROOTS_SECONDS", "parse_results", "read_results", "cached_results", "cached_roots", "contextlib.suppress(Exception)"):
            assert token not in src, f"{name} must not contain {token}"


def test_all_9b_production_files_zero_forbidden_deadlines_sleeps_mtimes_or_record_kind() -> None:
    """Scoped 9b mechanical checks across all 26 modified 9b production files and deleted oc_manager_fork.py."""
    assert not (SCRIPTS / "oc_manager_fork.py").exists()

    forbidden_re = re.compile(
        r"session_card|seat_turn|host\.sqlite3|opencode\.db|Room\.turns|Room\.health|Room\.sessions_by_id|"
        r"oc_meta|oc_binding|oc_registry|oc_seal_ledger|oc_archive_schedule|claude_crunch|BoomNotMigrated|"
        r"CardsNotMigrated|OC_VIEW_NO_CHINESE|OC_VIEW_FIND_AGENT|OC_VIEW_ANSWER_AGENT|OC_VIEW_SUMMARY_MODEL|"
        r"STEER_PREFIXES|STEER_HEAD|spawn_owner|attach_owner|UNKNOWN_BOUND_SECONDS|ANSWER_WINDOW_TOKENS|"
        r"ROOTS_SECONDS|parse_results|read_results|cached_results|cached_roots|CALL_SEEN_S|own_call_background|"
        r"own_shell_background|\bmanager_call\b|CALL_SECONDS|call_limit|WAIT_DEFAULT|MANAGER_FOREGROUND_S|"
        r"FORK_PACKET_WAIT_S|SYNC_SECONDS|LIVE_SECONDS|REUSE_SECONDS|SWEEP_SECONDS|KEEP_SECONDS|API_SECONDS|"
        r"_token_candidates|_dial_host|WORKFLOWY_(BROKER|MCP)_|_program_ledger|_LEDGER_TAG|program_root_tag|"
        r'"record_kind"|record_kind\s*=|contextlib\.suppress\(Exception\)|run_bounded|PassDeadline|'
        r"ObservationBudget|CLOSE_GRACE|\bwait_runs\b"
    )
    sleep_re = re.compile(r"\b(time\.sleep|asyncio\.sleep|asyncio\.wait_for|asyncio\.wait)\s*\(")
    timeout_re = re.compile(r"timeout\s*=\s*[0-9A-Za-z_]")
    sqlite_ok_re = re.compile(r"sqlite3\.connect|busy_timeout")
    bare_except_re = re.compile(r"^\s*except\s*:", re.MULTILINE)
    schema_probe_re = re.compile(r"PRAGMA table_info|sqlite_master")

    for name in PRODUCTION_9B_FILES:
        path = SCRIPTS / name
        assert path.is_file(), f"missing 9b file {name}"
        text = path.read_text(encoding="utf-8")
        assert not forbidden_re.search(text), f"{name} matched forbidden pattern: {forbidden_re.search(text).group(0)}"
        assert not sleep_re.search(text), f"{name} matched sleep/wait deadline: {sleep_re.search(text).group(0)}"
        assert "st_mtime" not in text, f"{name} must not use st_mtime"
        assert not bare_except_re.search(text), f"{name} must not have bare except:"
        assert not schema_probe_re.search(text), f"{name} must not probe schema via sqlite_master/PRAGMA table_info"
        for lineno, line in enumerate(text.splitlines(), 1):
            if timeout_re.search(line) and not sqlite_ok_re.search(line):
                raise AssertionError(f"{name}:{lineno} has non-SQLite timeout=: {line.strip()}")
