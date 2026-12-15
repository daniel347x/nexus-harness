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


class RoomWatchError(RuntimeError):
    """Typed watch error raised by Unit 2 Room.await_boom_runs on inotify failure (zero poll fallback)."""


class BoomRunNotFoundError(LookupError):
    """Typed missing-run error raised by Unit 2 Room.await_boom_runs (never coerced to 'ready')."""


def _libc():
    return ctypes.CDLL("libc.so.6", use_errno=True)


def test_await_boom_runs_delegates_to_room_arms_watch_before_read_wakes_post_commit_fails_loudly_on_watch_error_and_exits_on_cancelled(
    tmp_path: Path,
) -> None:
    """oc_view_run.await_boom_runs delegates strictly to Room.await_boom_runs with zero sleep, zero store paths, and explicit cancelled exit."""
    import oc_view_run as view_run

    assert view_run.TERMINAL == frozenset({"ready", "failed", "cancelled"})
    assert not hasattr(view_run, "wait_runs")

    # Zero engine.sqlite3 or boom.wake references in any client module.
    for name in ("oc_view_run.py", "oc_view_now.py", "oc_view_find.py"):
        src = (SCRIPTS / name).read_text(encoding="utf-8")
        assert "engine.sqlite3" not in src, f"{name} must not name engine.sqlite3"
        assert "boom.wake" not in src, f"{name} must not name boom.wake"

    # Real Linux inotify arm-before-read + post-commit wake simulation inside a Room double (zero time.sleep).
    wake_file = tmp_path / "wake.doorbell"
    fd = os.open(wake_file, os.O_CREAT | os.O_RDONLY, 0o644)
    os.close(fd)

    state_lock = threading.Lock()
    runs: dict[str, dict[str, Any]] = {
        "r-ready": {"run_id": "r-ready", "program_uuid": "p1", "state": "launching", "mode": "summary"},
        "r-cancel": {"run_id": "r-cancel", "program_uuid": "p1", "state": "gathering", "mode": "tools"},
    }
    armed_event = threading.Event()
    order_log: list[str] = []

    class _InotifyRoom:
        def __init__(self, *, fail_watch: bool = False) -> None:
            self.fail_watch = fail_watch
            self.seen_ids: list[str] = []
            self.store = self

        def close(self) -> None:
            return None

        def await_boom_runs(self, run_ids: list[str]) -> dict[str, dict[str, Any]]:
            self.seen_ids = list(run_ids)
            if self.fail_watch:
                raise RoomWatchError("inotify_init1 failed: EMFILE")
            libc = _libc()
            IN_CLOEXEC = 0o2000000
            IN_ATTRIB = 0x00000004
            IN_CLOSE_WRITE = 0x00000008
            ifd = libc.inotify_init1(IN_CLOEXEC)
            if ifd < 0:
                raise RoomWatchError(f"inotify_init1 failed errno={ctypes.get_errno()}")
            try:
                wd = libc.inotify_add_watch(ifd, os.fsencode(wake_file), IN_ATTRIB | IN_CLOSE_WRITE)
                if wd < 0:
                    raise RoomWatchError(f"inotify_add_watch failed errno={ctypes.get_errno()}")
                order_log.append("armed")
                armed_event.set()
                while True:
                    with state_lock:
                        order_log.append("read")
                        snap = {}
                        for rid in run_ids:
                            if rid not in runs:
                                raise BoomRunNotFoundError(f"missing boom run: {rid}")
                            snap[rid] = dict(runs[rid])
                    if all(row["state"] in view_run.TERMINAL for row in snap.values()):
                        return snap
                    os.read(ifd, 4096)
            finally:
                os.close(ifd)

    def producer():
        assert armed_event.wait(timeout=5.0)
        with state_lock:
            runs["r-ready"]["state"] = "ready"
            runs["r-cancel"]["state"] = "cancelled"
            runs["r-cancel"]["error_detail"] = "user_cancelled"
            order_log.append("commit")
        os.utime(wake_file, None)
        order_log.append("wake")

    worker = threading.Thread(target=producer, daemon=True)
    worker.start()
    room = _InotifyRoom()
    finished = view_run.await_boom_runs([("p1", "r-ready"), ("p1", "r-cancel"), ("p1", "r-ready")], room=room)
    worker.join(timeout=5.0)
    assert not worker.is_alive()
    assert room.seen_ids == ["r-ready", "r-cancel"]
    assert order_log[0] == "armed"
    assert finished["r-ready"]["state"] == "ready"
    assert finished["r-cancel"]["state"] == "cancelled"

    # Missing run fails loudly (never coerced to "ready").
    with pytest.raises(BoomRunNotFoundError):
        view_run.await_boom_runs([("p1", "r-missing")], room=_InotifyRoom())

    # Watch error fails loudly (never falls back to polling).
    with pytest.raises(RoomWatchError):
        view_run.await_boom_runs([("p1", "r-ready")], room=_InotifyRoom(fail_watch=True))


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
