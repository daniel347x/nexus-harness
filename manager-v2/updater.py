"""Sole writer thread for Manager App v2: 3-second delta updater across Claude, OpenCode, Neon, and Room."""
from __future__ import annotations

import json
import os
import queue
import sqlite3
import stat
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

import db as v2db
import marks_bridge
from marks_bridge import compact_room_session, epoch_ms as _epoch_ms, is_program_archived_or_sealed
import parsers

DEFAULT_CLAUDE_ROOTS = (
    Path.home() / ".claude/projects",
    Path.home() / ".claude-third/projects",
    Path.home() / ".claude-work/projects",
)
DEFAULT_OPENCODE_DB = Path.home() / ".local/share/opencode/opencode.db"
DEFAULT_AGY_BRAIN_ROOT = Path.home() / ".gemini/antigravity-cli/brain"
DEFAULT_AGY_RUNS_ROOT = Path.home() / ".local/state/opencode-companion/claude-headless/antigravity"
ROOM_SESSIONS_MAX_PAGES = 20
ROOM_SESSIONS_PAGE_SIZE = 500

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))


def _dedupe_roots(roots: tuple[Path, ...]) -> list[Path]:
    """Resolve and deduplicate directory roots by real path so symlinked .claude* roots scan once."""
    seen: set[str] = set()
    out: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            real = os.path.realpath(str(root))
        except OSError:
            real = str(root)
        if real in seen:
            continue
        seen.add(real)
        out.append(Path(real))
    return out


# @beacon[
#   id=opc-v2@V2Updater,
#   slice_labels=opc-v2,opc-v2-updater,
#   kind=ast,
#   comment=Sole read-write owner of v2.sqlite3 running a 3-second delta tick with persisted bootstrap floor cutoff across restarts over Claude JSONL, OpenCode SQLite (mode=ro, closed per tick), Antigravity transcript_full.jsonl via manager-v2/parsers.py (zero host.sqlite3 reads), and Room (closed per tick, paged Room.sessions capped at 20x500 rows per state — C11 structural limit because projected resumable state='closed' generations have no hard count bound, guarded with one loud error log and health-visible updater.room_sessions_truncated per-state counter if has_more remains true at the 20-page cap — canonical status/turn_live/context/card_summary forwarded directly from Room.programs() with zero N+1 Room calls, archived/sealed excluded, bounded recent Managers via Room.tenures+Room.sessions, plus Room.marks/Room.notes/Room.mark_revisions snapshots refreshed strictly on witness change or reset, Room errors surfaced to health). Claude files are chosen in writer RAM only: every route stats a file before reading it, and a record that lets a later pass skip a file (a signature, a folder mtime) is published only after the commit of the read it describes, while a rollback discards it; _sync_claude deduplicates candidates by realpath (not by session) and makes every watchlist path a candidate, and one pre-read stat decides each: a path the OS reports absent or not a regular file leaves selection (a file that returns changes its folder's mtime), any other OSError keeps the file's records and puts it on the watchlist, and every file passed to the ingest joins the watchlist, whatever it returned, until a later pass finds its published signature equal and it is quiet and unpinned, so a discovered file stays a candidate until a read of it commits. Each Claude cursor records the parser generation that produced its turns, and a cursor from another generation is rebuilt once from offset 0 through the existing reset branch when it is the session's only Claude cursor; the reset deletes every turn of the filename's session. Every route commits its own read (a cursor-only advance included), then publishes its selection and notifies the reader before any later step; tick runs the daily _maybe_prune (deleting the cursors of each pruned session's last source_path and its realpath) after that notice and notifies prune's evictions after it returns; a failed route rolls back and discards its staged selection.,
# ]
class V2Updater:
    def __init__(
        self,
        db_path: Path | str = v2db.DEFAULT_DB_PATH,
        reader: Any = None,
        *,
        tick_seconds: float = 3.0,
        bootstrap_hours: float = 6.0,
        claude_roots: tuple[Path, ...] = DEFAULT_CLAUDE_ROOTS,
        opencode_db_path: Path | str = DEFAULT_OPENCODE_DB,
        agy_brain_root: Path | str = DEFAULT_AGY_BRAIN_ROOT,
        agy_runs_root: Path | str = DEFAULT_AGY_RUNS_ROOT,
        engine_db_path: Path | str | None | Any = marks_bridge.USE_DEFAULT_ENGINE_DB,
        archive_dir: Path | str = v2db.DEFAULT_ARCHIVE_DIR,
        prune_age_days: int = 30,
        log_error: Callable[..., None] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.reader = reader
        self.tick_seconds = max(0.2, float(tick_seconds))
        self.bootstrap_hours = float(bootstrap_hours)
        self.claude_roots = tuple(Path(p) for p in claude_roots)
        self.opencode_db_path = Path(opencode_db_path)
        self.agy_brain_root = Path(agy_brain_root)
        self.agy_runs_root = Path(agy_runs_root)
        self._engine_db_arg = engine_db_path
        self.engine_db_path = marks_bridge.resolve_engine_db_path(engine_db_path)
        self.archive_dir = Path(archive_dir)
        self.prune_age_days = int(prune_age_days)
        self._log_error = log_error

        self._conn = v2db.open_rw(self.db_path)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._poke_queue: queue.Queue[tuple[str, threading.Event, dict[str, Any]]] = queue.Queue()
        self._thread: threading.Thread | None = None

        # Incremental scan caches (in-memory on sole writer thread only).
        self._claude_dir_mtimes: dict[str, int] = {}
        self._claude_file_stats: dict[str, tuple[int, int, int]] = {}
        self._claude_open_paths: set[str] = set()
        self._claude_sid_to_path: dict[str, str] = {}
        self._claude_poked_sids: set[str] = set()
        self._claude_staged_stats: dict[str, tuple[int, int, int]] = {}
        self._claude_staged_dir_mtimes: dict[str, int] = {}
        self._agy_dir_mtimes: dict[str, int] = {}
        self._agy_native_to_host: dict[str, str] = {}
        self._agy_file_stats: dict[str, tuple[int, int, int]] = {}
        self._agy_pending: dict[str, dict[str, Any]] = {}
        self._opencode_active_sids: dict[str, int] = {}  # sid -> last_seen_ms

        # In-memory Room state (never persisted as a programs table).
        self._room_programs: list[dict[str, Any]] = []
        self._room_sessions: dict[str, dict[str, Any]] = {}
        self._room_managers: list[dict[str, Any]] | None = None
        self._room_marks: dict[str, Any] | None = None
        self._room_turn_items: dict[str, Any] | None = None
        self._room_caps: dict[str, bool] = {
            "card": False,
            "program_cards": False,
            "reports": False,
            "owed": False,
            "card_summary": False,
        }
        self._room_marks_witness: tuple[tuple[str, str], ...] = ()
        self._room_cursor: int = 0
        self._room_initialized: bool = False
        self._room_last_full_refresh: float = 0.0
        self._room_error: str | None = None

        # Health telemetry.
        self._metrics_lock = threading.Lock()
        self._tick_count: int = 0
        self._last_tick_ms: float = 0.0
        self._avg_tick_ms: float = 0.0
        self._last_tick_at: int = 0
        self._last_error: str | None = None
        self._last_prune: dict[str, Any] | None = None
        self._room_sessions_truncated: dict[str, int] = {}

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="v2-updater", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None
        try:
            self._conn.close()
        except sqlite3.Error:
            pass

    def metrics(self) -> dict[str, Any]:
        with self._metrics_lock:
            truncated = dict(self._room_sessions_truncated)
            return {
                "tick_seconds": self.tick_seconds,
                "tick_count": self._tick_count,
                "last_tick_ms": round(self._last_tick_ms, 2),
                "avg_tick_ms": round(self._avg_tick_ms, 2),
                "last_tick_at": self._last_tick_at,
                "last_error": self._last_error,
                "last_prune": self._last_prune,
                "room_sessions_truncated": truncated,
                "room_sessions_truncated_total": sum(truncated.values()),
                "room_sessions_page_cap": ROOM_SESSIONS_MAX_PAGES,
            }

    def _end_claude_selection(self, committed: bool) -> None:
        if committed:
            self._claude_file_stats.update(self._claude_staged_stats)
            self._claude_dir_mtimes.update(self._claude_staged_dir_mtimes)
        self._claude_staged_stats.clear()
        self._claude_staged_dir_mtimes.clear()

    def request_ingest(self, sid: str, timeout: float = 3.0) -> bool:
        """Enqueue a single-session on-demand ingest onto the sole writer thread and wait up to timeout."""
        canonical = v2db.extract_session_id(sid)
        if not canonical:
            return False
        if self._thread is None or not self._thread.is_alive():
            # Synchronous fallback when updater thread is not running (e.g., direct unit test calls).
            changed: dict[str, int] = {}
            reset_sids: set[str] = set()
            meta_sids: set[str] = set()
            try:
                found = self._ingest_single(canonical, changed, reset_sids=reset_sids, meta_sids=meta_sids)
                self._conn.commit()
            except Exception:
                try:
                    self._conn.rollback()
                except sqlite3.Error:
                    pass
                self._end_claude_selection(False)
                raise
            self._end_claude_selection(True)
            if changed or reset_sids or meta_sids:
                self._notify_reader(changed, programs_changed=False, reset_sids=reset_sids, meta_changed_sids=meta_sids)
            return found
        done = threading.Event()
        box: dict[str, Any] = {"found": False}
        self._poke_queue.put((canonical, done, box))
        self._wake.set()
        done.wait(timeout=timeout)
        return bool(box.get("found"))

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            self._drain_pokes()
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001
                with self._metrics_lock:
                    self._last_error = f"{type(exc).__name__}: {exc}"
                if self._log_error is not None:
                    self._log_error(f"updater tick failed: {type(exc).__name__}: {exc}", exc_info=True)
            deadline = time.monotonic() + self.tick_seconds
            while not self._stop.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._wake.wait(timeout=min(remaining, 0.5))
                if self._wake.is_set():
                    self._wake.clear()
                    self._drain_pokes()

    def _drain_pokes(self) -> None:
        while True:
            try:
                sid, done, box = self._poke_queue.get_nowait()
            except queue.Empty:
                return
            changed: dict[str, int] = {}
            reset_sids: set[str] = set()
            meta_sids: set[str] = set()
            committed = False
            try:
                found = self._ingest_single(sid, changed, reset_sids=reset_sids, meta_sids=meta_sids)
                self._conn.commit()
                committed = True
                self._end_claude_selection(True)
                if changed or reset_sids or meta_sids:
                    self._notify_reader(changed, programs_changed=False, reset_sids=reset_sids, meta_changed_sids=meta_sids)
                box["found"] = found
            except Exception as exc:  # noqa: BLE001
                if not committed:
                    try:
                        self._conn.rollback()
                    except sqlite3.Error:
                        pass
                    self._end_claude_selection(False)
                box["found"] = False
                box["error"] = str(exc)
                if self._log_error is not None:
                    self._log_error(f"on-demand ingest failed for {sid}: {type(exc).__name__}: {exc}", exc_info=True)
            finally:
                done.set()

    # @beacon[
    #   id=opc-v2@V2Updater.tick,
    #   slice_labels=opc-v2,opc-v2-updater,
    #   kind=ast,
    #   comment=One writer pass over Claude, OpenCode, Antigravity and Room in one transaction: commit, publish the staged selection, notify the reader, then the daily prune and its evictions' notice; any exception rolls back and discards the staged selection.,
    # ]
    def tick(self) -> dict[str, Any]:
        """Run one delta-only update pass across all three runtimes, Room, and daily prune."""
        t0 = time.perf_counter()
        changed_seqs: dict[str, int] = {}
        reset_sids: set[str] = set()
        meta_sids: set[str] = set()
        evicted_sids: list[str] = []
        programs_changed = False
        err: str | None = None
        committed = False

        try:
            boot_cur = v2db.get_cursor(self._conn, "bootstrap:v1")
            is_fresh = boot_cur is None
            now_val = v2db.now_ms()
            if boot_cur is not None and isinstance(boot_cur.get("cutoff_ms"), (int, float)) and boot_cur["cutoff_ms"] > 0:
                floor_cutoff_ms = int(boot_cur["cutoff_ms"])
                need_persist_boot = False
            elif boot_cur is not None:
                anchor = int(boot_cur.get("bootstrapped_at") or now_val)
                floor_cutoff_ms = anchor - int(self.bootstrap_hours * 3_600_000)
                need_persist_boot = True
            else:
                floor_cutoff_ms = now_val - int(self.bootstrap_hours * 3_600_000)
                need_persist_boot = True

            # Always enforce the persisted bootstrap floor cutoff across restarts so restarting V2 never backfills history.
            self._sync_claude(changed_seqs, cutoff_ms=floor_cutoff_ms, reset_sids=reset_sids, meta_sids=meta_sids)
            self._sync_opencode(changed_seqs, cutoff_ms=floor_cutoff_ms if is_fresh else None, floor_cutoff_ms=floor_cutoff_ms, meta_sids=meta_sids)
            self._sync_antigravity(changed_seqs, cutoff_ms=floor_cutoff_ms, reset_sids=reset_sids, meta_sids=meta_sids)
            programs_changed = self._sync_room(changed_seqs, meta_sids=meta_sids)

            if need_persist_boot:
                boot_at = int((boot_cur or {}).get("bootstrapped_at") or now_val)
                v2db.set_cursor(self._conn, "bootstrap:v1", {"bootstrapped_at": boot_at, "cutoff_ms": floor_cutoff_ms})

            self._conn.commit()
            committed = True
            self._end_claude_selection(True)
            if changed_seqs or programs_changed or reset_sids or meta_sids:
                self._notify_reader(
                    changed_seqs,
                    programs_changed=programs_changed,
                    reset_sids=reset_sids,
                    meta_changed_sids=meta_sids,
                )
            evicted_sids = self._maybe_prune()
            if evicted_sids:
                self._notify_reader({}, programs_changed=False, evicted_sids=evicted_sids)
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
            try:
                self._conn.rollback()
            except sqlite3.Error:
                pass
            if not committed:
                self._end_claude_selection(False)
            raise
        finally:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            with self._metrics_lock:
                self._tick_count += 1
                self._last_tick_ms = elapsed_ms
                self._avg_tick_ms = elapsed_ms if self._tick_count == 1 else (self._avg_tick_ms * 0.8 + elapsed_ms * 0.2)
                self._last_tick_at = v2db.now_ms()
                self._last_error = err if err is not None else self._room_error

        return {"elapsed_ms": elapsed_ms, "changed_sessions": len(changed_seqs), "programs_changed": programs_changed}

    def _record_change(self, changed_seqs: dict[str, int], sid: str, seq: int) -> None:
        prev = changed_seqs.get(sid)
        changed_seqs[sid] = seq if prev is None else min(prev, seq)

    def _notify_reader(
        self,
        changed_seqs: dict[str, int],
        *,
        programs_changed: bool,
        reset_sids: set[str] | None = None,
        evicted_sids: list[str] | set[str] | None = None,
        meta_changed_sids: set[str] | None = None,
    ) -> None:
        if self.reader is None:
            return
        self.reader.notify(
            changed_seqs,
            programs_snapshot=list(self._room_programs) if programs_changed else None,
            room_sessions=dict(self._room_sessions) if programs_changed else None,
            marks_snapshot=self._room_marks if programs_changed else None,
            recent_managers=list(self._room_managers) if (programs_changed and self._room_managers is not None) else None,
            turn_items_snapshot=self._room_turn_items if programs_changed else None,
            room_caps=dict(self._room_caps) if programs_changed else None,
            reset_sids=reset_sids,
            evicted_sids=evicted_sids,
            meta_changed_sids=meta_changed_sids,
        )

    # ------------------------------------------------------------------ Claude Code

    def _find_claude_path(self, sid: str) -> str | None:
        if not sid.startswith("cc-"):
            return None
        cached = self._claude_sid_to_path.get(sid)
        if cached:
            if Path(cached).is_file():
                return cached
            self._claude_sid_to_path.pop(sid, None)
        row = self._conn.execute("SELECT source_path FROM sessions WHERE id = ?", (sid,)).fetchone()
        if row is not None and isinstance(row["source_path"], str) and row["source_path"]:
            sp = row["source_path"]
            if Path(sp).is_file():
                self._claude_sid_to_path[sid] = sp
                return sp
        return None

    def _is_claude_pinned(self, sid: str) -> bool:
        if sid in self._claude_poked_sids:
            return True
        if self.reader is not None and hasattr(self.reader, "cached_session_ids"):
            if sid in self.reader.cached_session_ids():
                return True
        rm = self._room_sessions.get(sid)
        if isinstance(rm, dict) and str(rm.get("state") or "").lower() != "ended":
            return True
        return False

    def _track_claude_from_room(self, sid: str, compact: dict[str, Any], *, touched: bool = False) -> None:
        if not sid.startswith("cc-"):
            return
        st = str(compact.get("state") or "").lower()
        if touched or st != "ended":
            fpath = self._find_claude_path(sid)
            if fpath:
                self._claude_open_paths.add(fpath)
        else:
            self._claude_poked_sids.discard(sid)

    # @beacon[
    #   id=opc-v2@V2Updater._sync_claude,
    #   slice_labels=opc-v2,opc-v2-updater,
    #   kind=ast,
    #   comment=Chooses the Claude files a pass reads: folders whose mtime differs from the published one, plus every watchlist path; one pre-read stat decides each candidate, and a discovered file stays a candidate until a read of it commits or the OS reports its path absent or not a regular file.,
    # ]
    def _sync_claude(
        self,
        changed_seqs: dict[str, int],
        *,
        cutoff_ms: int | None,
        reset_sids: set[str] | None = None,
        meta_sids: set[str] | None = None,
    ) -> None:
        candidates: list[Path] = []
        seen_paths: set[str] = set()

        for root in _dedupe_roots(self.claude_roots):
            try:
                proj_dirs = list(os.scandir(root))
            except OSError:
                continue
            for pdir in proj_dirs:
                if not pdir.is_dir(follow_symlinks=False):
                    continue
                try:
                    dmtime = pdir.stat(follow_symlinks=False).st_mtime_ns
                except OSError:
                    continue
                if self._claude_dir_mtimes.get(pdir.path) == dmtime:
                    continue
                try:
                    files = list(os.scandir(pdir.path))
                except OSError:
                    continue
                self._claude_staged_dir_mtimes[pdir.path] = dmtime
                for entry in files:
                    if not entry.name.endswith(".jsonl") or not entry.is_file(follow_symlinks=False):
                        continue
                    stem = entry.name[:-6]
                    if not parsers._UUID_ONLY_RE.match(stem):
                        continue
                    real_entry = os.path.realpath(entry.path)
                    self._claude_sid_to_path["cc-" + stem.lower()] = real_entry
                    if real_entry in seen_paths:
                        continue
                    seen_paths.add(real_entry)
                    candidates.append(Path(real_entry))

        # Keep every Claude session currently in V2Reader._lru on the direct-stat watchlist too.
        if self.reader is not None and hasattr(self.reader, "cached_session_ids"):
            for lru_sid in self.reader.cached_session_ids():
                if lru_sid.startswith("cc-"):
                    fpath = self._find_claude_path(lru_sid)
                    if fpath:
                        self._claude_open_paths.add(fpath)

        # Directly stat known open/Room-active/LRU/poked Claude files even when parent dir mtime did not change.
        for fpath in list(self._claude_open_paths):
            if fpath not in seen_paths:
                candidates.append(Path(fpath))
                seen_paths.add(fpath)

        now = v2db.now_ms()
        for path in candidates:
            key = str(path)
            sid = "cc-" + path.stem.lower()
            try:
                st = path.stat()
            except (FileNotFoundError, NotADirectoryError):
                self._claude_open_paths.discard(key)
                self._claude_file_stats.pop(key, None)
                self._claude_sid_to_path.pop(sid, None)
                continue
            except OSError:
                self._claude_open_paths.add(key)
                continue
            if not stat.S_ISREG(st.st_mode):
                self._claude_open_paths.discard(key)
                self._claude_file_stats.pop(key, None)
                continue
            sig = (int(st.st_ino), int(st.st_size), int(st.st_mtime_ns))
            mtime_ms = int(st.st_mtime * 1000)
            prev_sig = self._claude_file_stats.get(key)
            pinned = self._is_claude_pinned(sid)
            if prev_sig == sig:
                if not pinned and (now - mtime_ms > 1_800_000):
                    self._claude_open_paths.discard(key)
                continue
            if (
                cutoff_ms is not None
                and mtime_ms < cutoff_ms
                and prev_sig is None
                and v2db.get_cursor(self._conn, f"claude:{key}") is None
            ):
                # Fresh bootstrap: skip untouched pre-cutoff files, but keep pinned Room/LRU paths on the watchlist.
                self._claude_file_stats[key] = sig
                if pinned:
                    self._claude_open_paths.add(key)
                continue
            ok = self._ingest_claude_file(path, changed_seqs, reset_sids=reset_sids, meta_sids=meta_sids)
            if ok:
                self._claude_staged_stats[key] = sig
            self._claude_open_paths.add(key)

    # @beacon[
    #   id=opc-v2@V2Updater._ingest_claude_file,
    #   slice_labels=opc-v2,opc-v2-updater,
    #   kind=ast,
    #   comment=Reads one Claude transcript from its cursor into the store, rebuilding the session from offset 0 on an inode change, a shrink or another parser generation when the file holds the session's only Claude cursor; returns False only before any write.,
    # ]
    def _ingest_claude_file(
        self,
        path: Path,
        changed_seqs: dict[str, int],
        *,
        reset_sids: set[str] | None = None,
        meta_sids: set[str] | None = None,
    ) -> bool:
        native_id = path.stem.lower()
        sid = "cc-" + native_id
        self._claude_sid_to_path[sid] = str(path)
        cursor_key = f"claude:{path}"
        cur = v2db.get_cursor(self._conn, cursor_key) or {}
        byte_offset = int(cur.get("byte_offset") or 0)
        prev_inode = cur.get("inode")
        stale = bool(cur) and cur.get("parser") != parsers.CLAUDE_PARSER_GENERATION
        rebuild = stale and {
            row["source"]
            for row in self._conn.execute(
                "SELECT source FROM cursors WHERE source LIKE 'claude:%/' || ? || '.jsonl'",
                (native_id,),
            )
        } == {cursor_key}
        if rebuild:
            byte_offset, prev_inode = 0, None

        try:
            events, new_offset, inode, reset = parsers.parse_claude_delta(path, byte_offset, prev_inode)
        except OSError:
            return False

        if reset or rebuild:
            self._conn.execute("DELETE FROM turns WHERE session_id = ?", (sid,))
            self._conn.execute("UPDATE sessions SET turn_count = 0, rev = rev + 1 WHERE id = ?", (sid,))
            self._record_change(changed_seqs, sid, 0)
            if reset_sids is not None:
                reset_sids.add(sid)

        st = path.stat()
        mtime_ms = int(st.st_mtime * 1000)
        rm = self._room_sessions.get(sid) or {}
        if events or v2db.get_cursor(self._conn, cursor_key) is None:
            session_changed = v2db.upsert_session(
                self._conn,
                sid=sid,
                runtime="claude",
                native_id=native_id,
                source_path=str(path),
                program=rm.get("program"),
                role=rm.get("role"),
                kind=rm.get("kind"),
                socket=rm.get("socket"),
                parent_id=rm.get("parent"),
                title=rm.get("title"),
                state=rm.get("state"),
                created_at=_epoch_ms(rm.get("created")) or mtime_ms,
                updated_at=max(mtime_ms, _epoch_ms(rm.get("recency")) or 0),
            )
            if session_changed and meta_sids is not None:
                meta_sids.add(sid)

        for ev in events:
            if ev["kind"] == "tool_result":
                patched = v2db.patch_tool_result(
                    self._conn,
                    sid,
                    ev["call_id"],
                    status=ev["status"],
                    out_preview=ev["out_preview"],
                    out_bytes=ev["out_bytes"],
                    result_offset=ev["result_offset"],
                )
                if patched is not None:
                    self._record_change(changed_seqs, sid, patched)
            elif ev["kind"] == "turn":
                seq, mutated = v2db.upsert_turn(
                    self._conn,
                    session_id=sid,
                    role=ev["role"],
                    ts=ev["ts"],
                    text=ev["text"],
                    thinking=ev["thinking"],
                    tools=ev["tools"],
                    native_turn_id=ev["native_turn_id"],
                    model=ev.get("model"),
                    input_tokens=ev.get("input_tokens"),
                    output_tokens=ev.get("output_tokens"),
                    cache_read_tokens=ev.get("cache_read_tokens"),
                    merge_existing=bool(ev.get("merge")),
                )
                if mutated:
                    self._record_change(changed_seqs, sid, seq)

        value: dict[str, Any] = {"byte_offset": new_offset, "inode": inode}
        if rebuild or not stale:
            value["parser"] = parsers.CLAUDE_PARSER_GENERATION
        elif "parser" in cur:
            value["parser"] = cur["parser"]
        v2db.set_cursor(self._conn, cursor_key, value)
        return True

    # ------------------------------------------------------------------ OpenCode

    def _sync_opencode(
        self,
        changed_seqs: dict[str, int],
        *,
        cutoff_ms: int | None,
        floor_cutoff_ms: int | None = None,
        meta_sids: set[str] | None = None,
    ) -> None:
        if not self.opencode_db_path.is_file():
            return
        con: sqlite3.Connection | None = None
        try:
            con = sqlite3.connect(f"file:{self.opencode_db_path}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA busy_timeout=2000")

            cur = v2db.get_cursor(self._conn, "opencode:meta")
            now = v2db.now_ms()
            eff_cutoff = cutoff_ms if cutoff_ms is not None else floor_cutoff_ms
            if cur is None and eff_cutoff is not None:
                # Fresh bootstrap or missing opencode cursor: start at the rowid window covering the persisted floor cutoff.
                m_row = con.execute(
                    "SELECT COALESCE(MIN(rowid) - 1, (SELECT COALESCE(MAX(rowid), 0) FROM session_message)) AS r "
                    "FROM session_message WHERE time_created >= ?",
                    (eff_cutoff,),
                ).fetchone()
                p_row = con.execute(
                    "SELECT COALESCE(MIN(rowid) - 1, (SELECT COALESCE(MAX(rowid), 0) FROM session_part)) AS r "
                    "FROM session_part WHERE time_created >= ?",
                    (eff_cutoff,),
                ).fetchone()
                msg_rowid = max(0, int(m_row["r"] or 0))
                part_rowid = max(0, int(p_row["r"] or 0))
                last_updated_ms = eff_cutoff
            else:
                cur = cur or {}
                msg_rowid = int(cur.get("msg_rowid") or 0)
                part_rowid = int(cur.get("part_rowid") or 0)
                last_updated_ms = int(cur.get("last_updated_ms") or 0)
                if floor_cutoff_ms is not None and last_updated_ms < floor_cutoff_ms:
                    last_updated_ms = floor_cutoff_ms

            new_msgs = con.execute(
                "SELECT rowid, id, session_id, type, seq, time_created, time_updated, data "
                "FROM session_message WHERE rowid > ? ORDER BY rowid ASC LIMIT 2000",
                (msg_rowid,),
            ).fetchall()
            if new_msgs:
                msg_rowid = int(new_msgs[-1]["rowid"])

            new_parts = con.execute(
                "SELECT rowid, session_id, message_id, ordinal, type, call_id, time_created, time_updated, data "
                "FROM session_part WHERE rowid > ? ORDER BY rowid ASC LIMIT 5000",
                (part_rowid,),
            ).fetchall()
            if new_parts:
                part_rowid = int(new_parts[-1]["rowid"])

            # Detect active/updated sessions for in-place part settlement (time_updated > time_created).
            updated_sess_rows = con.execute(
                "SELECT id, parent_id, title, agent, model, time_created, time_updated, time_busy, time_idle, time_archived "
                "FROM session_v2 WHERE time_updated >= ? ORDER BY time_updated ASC LIMIT 500",
                (max(0, last_updated_ms - 5000),),
            ).fetchall()
            max_sess_updated = last_updated_ms
            sess_meta_map: dict[str, dict[str, Any]] = {}
            for sr in updated_sess_rows:
                sdict = dict(sr)
                sid = sdict["id"]
                sess_meta_map[sid] = sdict
                self._opencode_active_sids[sid] = now
                if int(sdict["time_updated"] or 0) > max_sess_updated:
                    max_sess_updated = int(sdict["time_updated"])

            # Expire active sessions untouched for >5 minutes.
            for sid in [k for k, seen_at in self._opencode_active_sids.items() if now - seen_at > 300_000]:
                del self._opencode_active_sids[sid]

            touched_msg_keys: set[tuple[str, str]] = set()
            msg_rows_by_key: dict[tuple[str, str], dict[str, Any]] = {}
            touched_sids: set[str] = set(sess_meta_map.keys())
            for mr in new_msgs:
                md = dict(mr)
                k = (md["session_id"], md["id"])
                touched_msg_keys.add(k)
                msg_rows_by_key[k] = md
                touched_sids.add(md["session_id"])
                self._opencode_active_sids[md["session_id"]] = now
            for pr in new_parts:
                k = (pr["session_id"], pr["message_id"])
                touched_msg_keys.add(k)
                touched_sids.add(pr["session_id"])
                self._opencode_active_sids[pr["session_id"]] = now

            # For active/updated sessions, also re-check their newest 2 messages for in-place streaming/tool updates.
            for sid in list(self._opencode_active_sids.keys()):
                recent_msgs = con.execute(
                    "SELECT id, session_id, type, seq, time_created, time_updated, data "
                    "FROM session_message WHERE session_id = ? ORDER BY seq DESC LIMIT 2",
                    (sid,),
                ).fetchall()
                for rm_row in recent_msgs:
                    md = dict(rm_row)
                    k = (sid, md["id"])
                    touched_msg_keys.add(k)
                    msg_rows_by_key[k] = md
                    touched_sids.add(sid)

            # Fetch missing session_v2 rows for touched_sids.
            missing_sids = [s for s in touched_sids if s not in sess_meta_map]
            for i in range(0, len(missing_sids), 200):
                chunk = missing_sids[i : i + 200]
                ph = ",".join("?" for _ in chunk)
                for sr in con.execute(
                    f"SELECT id, parent_id, title, agent, model, time_created, time_updated, time_busy, time_idle, time_archived "
                    f"FROM session_v2 WHERE id IN ({ph})",
                    chunk,
                ).fetchall():
                    sess_meta_map[sr["id"]] = dict(sr)

            # Upsert sessions first (foreign key target).
            for sid, sr in sess_meta_map.items():
                rm = self._room_sessions.get(sid) or {}
                oc_state = "open" if sr.get("time_busy") and (not sr.get("time_idle") or sr["time_busy"] > sr["time_idle"]) else None
                if v2db.upsert_session(
                    self._conn,
                    sid=sid,
                    runtime="opencode",
                    native_id=sid,
                    source_path=None,
                    program=rm.get("program"),
                    role=rm.get("role") or sr.get("agent"),
                    kind=rm.get("kind"),
                    socket=rm.get("socket"),
                    parent_id=rm.get("parent") or sr.get("parent_id"),
                    title=rm.get("title") or sr.get("title"),
                    state=rm.get("state") or oc_state,
                    model=sr.get("model"),
                    created_at=int(sr.get("time_created") or now),
                    updated_at=max(int(sr.get("time_updated") or 0), _epoch_ms(rm.get("recency")) or 0),
                ):
                    if meta_sids is not None:
                        meta_sids.add(sid)

            # Fetch missing message rows and ordered parts using the existing (session_id, message_id, ordinal) index.
            ordered_keys = sorted(
                touched_msg_keys,
                key=lambda k: (msg_rows_by_key.get(k, {}).get("time_created", 0), msg_rows_by_key.get(k, {}).get("seq", 0)),
            )
            for sid, mid in ordered_keys:
                if sid not in sess_meta_map:
                    continue
                md = msg_rows_by_key.get((sid, mid))
                if md is None:
                    row = con.execute(
                        "SELECT id, session_id, type, seq, time_created, time_updated, data "
                        "FROM session_message WHERE id = ?",
                        (mid,),
                    ).fetchone()
                    if row is None:
                        continue
                    md = dict(row)
                part_rows = [
                    dict(r)
                    for r in con.execute(
                        "SELECT ordinal, type, call_id, time_created, time_updated, data "
                        "FROM session_part WHERE session_id = ? AND message_id = ? ORDER BY ordinal ASC",
                        (sid, mid),
                    ).fetchall()
                ]
                turn = parsers.build_opencode_turn(md, part_rows)
                if turn is None:
                    continue
                seq, mutated = v2db.upsert_turn(
                    self._conn,
                    session_id=sid,
                    role=turn["role"],
                    ts=turn["ts"],
                    text=turn["text"],
                    thinking=turn["thinking"],
                    tools=turn["tools"],
                    native_turn_id=turn["native_turn_id"],
                    model=turn["model"],
                    input_tokens=turn["input_tokens"],
                    output_tokens=turn["output_tokens"],
                    cache_read_tokens=turn["cache_read_tokens"],
                    merge_existing=False,
                )
                if mutated:
                    self._record_change(changed_seqs, sid, seq)

            v2db.set_cursor(
                self._conn,
                "opencode:meta",
                {"msg_rowid": msg_rowid, "part_rowid": part_rowid, "last_updated_ms": max_sess_updated},
            )
        finally:
            if con is not None:
                con.close()

    def _ingest_opencode_single(self, sid: str, changed_seqs: dict[str, int]) -> bool:
        if not self.opencode_db_path.is_file():
            return False
        con: sqlite3.Connection | None = None
        try:
            con = sqlite3.connect(f"file:{self.opencode_db_path}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA busy_timeout=2000")
            sr = con.execute(
                "SELECT id, parent_id, title, agent, model, time_created, time_updated, time_busy, time_idle, time_archived "
                "FROM session_v2 WHERE id = ?",
                (sid,),
            ).fetchone()
            if sr is None:
                return False
            sdict = dict(sr)
            rm = self._room_sessions.get(sid) or {}
            v2db.upsert_session(
                self._conn,
                sid=sid,
                runtime="opencode",
                native_id=sid,
                source_path=None,
                program=rm.get("program"),
                role=rm.get("role") or sdict.get("agent"),
                kind=rm.get("kind"),
                socket=rm.get("socket"),
                parent_id=rm.get("parent") or sdict.get("parent_id"),
                title=rm.get("title") or sdict.get("title"),
                state=rm.get("state"),
                model=sdict.get("model"),
                created_at=int(sdict.get("time_created") or v2db.now_ms()),
                updated_at=int(sdict.get("time_updated") or v2db.now_ms()),
            )
            msgs = con.execute(
                "SELECT id, session_id, type, seq, time_created, time_updated, data "
                "FROM session_message WHERE session_id = ? ORDER BY seq ASC, time_created ASC",
                (sid,),
            ).fetchall()
            parts_by_msg: dict[str, list[dict[str, Any]]] = {}
            for pr in con.execute(
                "SELECT message_id, ordinal, type, call_id, time_created, time_updated, data "
                "FROM session_part WHERE session_id = ? ORDER BY message_id, ordinal ASC",
                (sid,),
            ).fetchall():
                parts_by_msg.setdefault(pr["message_id"], []).append(dict(pr))
            for mr in msgs:
                turn = parsers.build_opencode_turn(dict(mr), parts_by_msg.get(mr["id"], []))
                if turn is None:
                    continue
                seq, mutated = v2db.upsert_turn(
                    self._conn,
                    session_id=sid,
                    role=turn["role"],
                    ts=turn["ts"],
                    text=turn["text"],
                    thinking=turn["thinking"],
                    tools=turn["tools"],
                    native_turn_id=turn["native_turn_id"],
                    model=turn["model"],
                    input_tokens=turn["input_tokens"],
                    output_tokens=turn["output_tokens"],
                    cache_read_tokens=turn["cache_read_tokens"],
                    merge_existing=False,
                )
                if mutated:
                    self._record_change(changed_seqs, sid, seq)
            self._record_change(changed_seqs, sid, 0)
            return True
        finally:
            if con is not None:
                con.close()

    # ------------------------------------------------------------------ Antigravity / Neon

    def _sync_antigravity(
        self,
        changed_seqs: dict[str, int],
        *,
        cutoff_ms: int | None,
        reset_sids: set[str] | None = None,
        meta_sids: set[str] | None = None,
    ) -> None:
        # 100% zero host.sqlite3 mapping: native-acp.log + line 0.
        parsers.scan_agy_acp_logs(self.agy_runs_root, self._agy_dir_mtimes, self._agy_native_to_host)
        if not self.agy_brain_root.is_dir():
            return
        try:
            entries = list(os.scandir(self.agy_brain_root))
        except OSError:
            return
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False):
                continue
            brain_id = entry.name.lower()
            tpath = Path(entry.path) / ".system_generated/logs/transcript_full.jsonl"
            try:
                st = tpath.stat()
            except OSError:
                continue
            sig = (int(st.st_ino), int(st.st_size), int(st.st_mtime_ns))
            if self._agy_file_stats.get(brain_id) == sig:
                continue
            mtime_ms = int(st.st_mtime * 1000)
            if cutoff_ms is not None and mtime_ms < cutoff_ms:
                self._agy_file_stats[brain_id] = sig
                continue
            self._ingest_agy_file(brain_id, tpath, changed_seqs, reset_sids=reset_sids, meta_sids=meta_sids)
            self._agy_file_stats[brain_id] = sig

    def _resolve_agy_sid(self, brain_id: str, path: Path) -> str:
        host_sid = self._agy_native_to_host.get(brain_id)
        if host_sid:
            return host_sid
        from_line0 = parsers.extract_agy_host_id_from_line0(path)
        if from_line0:
            self._agy_native_to_host[brain_id] = from_line0
            return from_line0
        return f"agy-native:{brain_id}"

    def _ingest_agy_file(
        self,
        brain_id: str,
        path: Path,
        changed_seqs: dict[str, int],
        *,
        reset_sids: set[str] | None = None,
        meta_sids: set[str] | None = None,
    ) -> bool:
        sid = self._resolve_agy_sid(brain_id, path)
        cursor_key = f"agy:{brain_id}"
        cur = v2db.get_cursor(self._conn, cursor_key) or {}
        byte_offset = int(cur.get("byte_offset") or 0)
        prev_inode = cur.get("inode")

        try:
            events, new_offset, inode, reset = parsers.parse_antigravity_delta(path, byte_offset, prev_inode)
        except OSError:
            return False

        if reset:
            self._conn.execute("DELETE FROM turns WHERE session_id = ?", (sid,))
            self._conn.execute("UPDATE sessions SET turn_count = 0, rev = rev + 1 WHERE id = ?", (sid,))
            self._agy_pending.pop(sid, None)
            self._record_change(changed_seqs, sid, 0)
            if reset_sids is not None:
                reset_sids.add(sid)

        st = path.stat()
        mtime_ms = int(st.st_mtime * 1000)
        rm = self._room_sessions.get(sid) or {}
        if events or v2db.get_cursor(self._conn, cursor_key) is None:
            if v2db.upsert_session(
                self._conn,
                sid=sid,
                runtime="antigravity",
                native_id=brain_id,
                source_path=str(path),
                program=rm.get("program"),
                role=rm.get("role"),
                kind=rm.get("kind"),
                socket=rm.get("socket"),
                parent_id=rm.get("parent"),
                title=rm.get("title"),
                state=rm.get("state"),
                created_at=_epoch_ms(rm.get("created")) or mtime_ms,
                updated_at=max(mtime_ms, _epoch_ms(rm.get("recency")) or 0),
            ):
                if meta_sids is not None:
                    meta_sids.add(sid)

        pending = self._agy_pending.setdefault(
            sid,
            {
                "queue": list(cur.get("pending_queue") or []),
                "result_map": dict(cur.get("result_map") or {}),
                "by_name": dict(cur.get("by_name") or {}),
            },
        )

        for ev in events:
            ekind = ev["kind"]
            if ekind == "turn":
                seq, mutated = v2db.upsert_turn(
                    self._conn,
                    session_id=sid,
                    role=ev["role"],
                    ts=ev["ts"],
                    text=ev["text"],
                    thinking=ev["thinking"],
                    tools=ev["tools"],
                    native_turn_id=ev["native_turn_id"],
                    model=ev.get("model"),
                    input_tokens=ev.get("input_tokens"),
                    output_tokens=ev.get("output_tokens"),
                    cache_read_tokens=ev.get("cache_read_tokens"),
                    merge_existing=False,
                )
                if mutated:
                    self._record_change(changed_seqs, sid, seq)
                if ev["role"] == "assistant" and ev["tools"]:
                    for tool in ev["tools"]:
                        pending["queue"].append([tool["id"], tool["name"]])
                        pending["by_name"][tool["name"]] = tool["id"]
                    pending["queue"] = pending["queue"][-64:]

            elif ekind == "agy_generic":
                if pending["queue"]:
                    call_id, _tname = pending["queue"].pop(0)
                    if ev.get("result_id"):
                        pending["result_map"][ev["result_id"]] = call_id
                        if len(pending["result_map"]) > 128:
                            # Keep bounded.
                            first_k = next(iter(pending["result_map"]))
                            pending["result_map"].pop(first_k, None)
                    patched = v2db.patch_tool_result(
                        self._conn,
                        sid,
                        call_id,
                        status=ev["status"],
                        out_preview=ev["out_preview"],
                        out_bytes=ev["out_bytes"],
                        result_offset=ev["result_offset"],
                    )
                    if patched is not None:
                        self._record_change(changed_seqs, sid, patched)

            elif ekind == "agy_btrd":
                # Link injected BEGIN TOOL RESULT DATA chunk back to its tool call (never store raw chunk as user prose).
                res_id = ev.get("result_id") or ""
                tname = ev.get("tool_name") or "tool_data"
                call_id = pending["result_map"].get(res_id) or pending["by_name"].get(tname)
                patched = None
                if call_id:
                    patched = v2db.patch_tool_result(
                        self._conn,
                        sid,
                        call_id,
                        status="ok",
                        out_preview=ev["out_preview"],
                        out_bytes=ev["out_bytes"],
                        btrd_offset=ev["result_offset"],
                    )
                if patched is not None:
                    self._record_change(changed_seqs, sid, patched)
                else:
                    # Standalone compacted tool-data card (still O(1) fetchable, never raw body in turns.text).
                    cid = ev.get("native_call_id") or f"btrd-{ev.get('step_index') or ev['result_offset']}"
                    chunk_label = ""
                    if ev.get("chunk_total"):
                        chunk_label = f" chunk {int(ev.get('chunk_idx') or 0) + 1}/{ev['chunk_total']}"
                    compacted_tool = [{
                        "id": cid,
                        "name": f"{tname}{chunk_label}",
                        "status": "ok",
                        "in_preview": res_id,
                        "in_bytes": len(res_id),
                        "out_preview": ev["out_preview"],
                        "out_bytes": ev["out_bytes"],
                        "ref": {
                            "kind": "antigravity",
                            "path": ev["path"],
                            "btrd_offsets": [ev["result_offset"]],
                        },
                    }]
                    seq, mutated = v2db.upsert_turn(
                        self._conn,
                        session_id=sid,
                        role="system",
                        ts=ev["ts"],
                        text="",
                        thinking=None,
                        tools=compacted_tool,
                        native_turn_id=f"btrd-{ev.get('step_index') or ev['result_offset']}",
                    )
                    if mutated:
                        self._record_change(changed_seqs, sid, seq)

        v2db.set_cursor(
            self._conn,
            cursor_key,
            {
                "byte_offset": new_offset,
                "inode": inode,
                "sid": sid,
                "pending_queue": pending["queue"][-32:],
                "result_map": dict(list(pending["result_map"].items())[-64:]),
                "by_name": dict(list(pending["by_name"].items())[-64:]),
            },
        )
        return True

    # ------------------------------------------------------------------ On-demand single-session ingest

    # @beacon[
    #   id=opc-v2@V2Updater._ingest_single,
    #   slice_labels=opc-v2,opc-v2-updater,
    #   kind=ast,
    #   comment=On-demand ingest of one session the reader found absent: the first matching transcript in scan order, its stat taken before the read; an exception from the ingest reaches the route, which rolls back.,
    # ]
    def _ingest_single(
        self,
        sid: str,
        changed_seqs: dict[str, int],
        *,
        reset_sids: set[str] | None = None,
        meta_sids: set[str] | None = None,
    ) -> bool:
        if sid.startswith("ses_"):
            return self._ingest_opencode_single(sid, changed_seqs)
        if sid.startswith("cc-"):
            native = sid[3:].lower()
            target_name = f"{native}.jsonl"
            found_candidate: tuple[Path, tuple[int, int, int]] | None = None
            for root in _dedupe_roots(self.claude_roots):
                try:
                    for pdir in os.scandir(root):
                        if not pdir.is_dir(follow_symlinks=False):
                            continue
                        candidate = Path(os.path.realpath(str(Path(pdir.path) / target_name)))
                        if candidate.is_file():
                            st = candidate.stat()
                            found_candidate = (candidate, (int(st.st_ino), int(st.st_size), int(st.st_mtime_ns)))
                            break
                except OSError:
                    continue
                if found_candidate is not None:
                    break
            if found_candidate is None:
                return False
            candidate, sig = found_candidate
            ok = self._ingest_claude_file(candidate, changed_seqs, reset_sids=reset_sids, meta_sids=meta_sids)
            if ok:
                key = str(candidate)
                self._claude_staged_stats[key] = sig
                self._claude_open_paths.add(key)
                self._claude_sid_to_path[sid] = key
                self._claude_poked_sids.add(sid)
            return ok
        if sid.startswith("agy-"):
            parsers.scan_agy_acp_logs(self.agy_runs_root, self._agy_dir_mtimes, self._agy_native_to_host)
            brain_id = None
            if sid.startswith("agy-native:"):
                brain_id = sid[11:].lower()
            else:
                for nat, hsid in self._agy_native_to_host.items():
                    if hsid == sid:
                        brain_id = nat
                        break
                if brain_id is None and self.agy_brain_root.is_dir():
                    for entry in os.scandir(self.agy_brain_root):
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        tp = Path(entry.path) / ".system_generated/logs/transcript_full.jsonl"
                        if tp.is_file() and parsers.extract_agy_host_id_from_line0(tp) == sid:
                            brain_id = entry.name.lower()
                            self._agy_native_to_host[brain_id] = sid
                            break
            if brain_id:
                tp = self.agy_brain_root / brain_id / ".system_generated/logs/transcript_full.jsonl"
                if tp.is_file():
                    ok = self._ingest_agy_file(brain_id, tp, changed_seqs, reset_sids=reset_sids, meta_sids=meta_sids)
                    if ok:
                        st = tp.stat()
                        self._agy_file_stats[brain_id] = (int(st.st_ino), int(st.st_size), int(st.st_mtime_ns))
                    return ok
            return False
        return False

    # ------------------------------------------------------------------ Room metadata (0 idle engine store FDs)

    def _sync_room(self, changed_seqs: dict[str, int], *, meta_sids: set[str] | None = None) -> bool:
        engine_path = marks_bridge.resolve_engine_db_path(self._engine_db_arg)
        self.engine_db_path = engine_path
        if engine_path is None or not engine_path.is_file():
            self._room_error = None
            return False
        try:
            from engine.room import Room
        except Exception as exc:  # noqa: BLE001
            self._room_error = f"room_sync: {type(exc).__name__}: {exc}"
            if self._log_error is not None:
                self._log_error(f"room_sync import failed: {type(exc).__name__}: {exc}", exc_info=True)
            return False

        room = None
        try:
            room = Room.open(None if self._engine_db_arg is marks_bridge.USE_DEFAULT_ENGINE_DB else engine_path)
            now_mono = time.monotonic()
            if not self._room_initialized:
                head_ans = room.changes(since=0, limit=1)
                self._room_cursor = int((head_ans.get("data") or {}).get("head") or 0)
                self._load_room_marks(room)
                self._load_room_full(room, meta_sids=meta_sids)
                self._room_initialized = True
                self._room_last_full_refresh = now_mono
                self._room_error = None
                return True

            ch = room.changes(since=self._room_cursor, limit=200)
            data = ch.get("data") or {}
            items = ch.get("items") or []
            head = int(data.get("head") or self._room_cursor)
            reset = bool(data.get("reset"))
            periodic = (now_mono - self._room_last_full_refresh) >= 300.0
            marks_witness = marks_bridge.read_marks_witness(room)
            marks_changed = marks_witness != self._room_marks_witness

            if not items and not reset and not periodic and not marks_changed:
                self._room_error = None
                return False

            if items or reset:
                self._room_cursor = int(ch.get("next_cursor") or head)

            if reset or periodic:
                # Refresh marks STRICTLY when reset or witness changed (never on periodic!).
                if reset or marks_changed:
                    self._load_room_marks(room)
                self._load_room_full(room, meta_sids=meta_sids)
                self._room_last_full_refresh = now_mono
                self._room_error = None
                return True

            changed_any = False
            if marks_changed:
                self._load_room_marks(room)
                changed_any = True

            missing_prog_sids: set[str] = set()
            if any(ev.get("program") for ev in items):
                # Program events refresh ONLY room.programs (~30 ms) + any newly referenced session IDs,
                # NEVER re-draining all Room sessions or marks on every swarm tick.
                self._load_room_programs(room)
                for p in self._room_programs:
                    cid = p.get("conductor_id")
                    if cid and cid not in self._room_sessions:
                        missing_prog_sids.add(cid)
                    for asid in p.get("active_sessions") or ():
                        if asid and asid not in self._room_sessions:
                            missing_prog_sids.add(asid)
                changed_any = True

            affected_sids = list({ev["session"] for ev in items if ev.get("session")} | missing_prog_sids)
            if affected_sids:
                refreshed = room.sessions_by_id(affected_sids)
                mgr_touched = False
                for sid, sdata in refreshed.items():
                    compact = compact_room_session(sdata)
                    self._room_sessions[sid] = compact
                    self._track_claude_from_room(sid, compact, touched=True)
                    self._apply_room_meta_to_db(sid, compact, meta_sids=meta_sids)
                    if compact.get("kind") == "manager" or str(compact.get("role") or "").lower() == "manager":
                        mgr_touched = True
                if mgr_touched or any("tenure" in str(ev.get("kind") or "") for ev in items):
                    self._load_room_managers(room)
                changed_any = True
            elif any("tenure" in str(ev.get("kind") or "") for ev in items):
                self._load_room_managers(room)
                changed_any = True
            self._room_error = None
            return changed_any
        except Exception as exc:  # noqa: BLE001
            self._room_error = f"room_sync: {type(exc).__name__}: {exc}"
            if self._log_error is not None:
                self._log_error(f"room_sync failed: {type(exc).__name__}: {exc}", exc_info=True)
            return False
        finally:
            if room is not None:
                try:
                    room.store.close()
                except Exception:  # noqa: BLE001
                    pass

    def _load_room_programs(self, room: Any) -> None:
        prog_items: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(10):
            try:
                prog_ans = room.programs(limit=500, include_sealed=False, cursor=cursor) if cursor else room.programs(limit=500, include_sealed=False)
            except TypeError:
                prog_ans = room.programs(limit=500)
                prog_items.extend(prog_ans.get("items") or [])
                break
            prog_items.extend(prog_ans.get("items") or [])
            if not prog_ans.get("has_more") or not prog_ans.get("next_cursor"):
                break
            cursor = prog_ans.get("next_cursor")

        programs: list[dict[str, Any]] = []
        for p in prog_items:
            if is_program_archived_or_sealed(p):
                continue
            holder = p.get("holder") or {}
            counts = p.get("counts") or {}
            active_sessions = list(p.get("active_sessions") or [])
            programs.append({
                "handle": p.get("program"),
                "name": p.get("name") or p.get("program"),
                "kind": p.get("kind"),
                "status": p.get("status") or "UNKNOWN",
                "turn_live": bool(p.get("turn_live")),
                "card_summary": p.get("card_summary"),
                "active_sessions": active_sessions,
                "quiet_since": _epoch_ms(p.get("quiet_since")),
                "paused": bool(p.get("paused")),
                "conductor_id": holder.get("session"),
                "conductor_n": holder.get("number"),
                "conductor_state": holder.get("state"),
                "open_count": int(counts.get("active_sessions") if counts.get("active_sessions") is not None else len(active_sessions)),
                "session_count": int(counts.get("sessions") or 0),
                "updated_at": _epoch_ms(holder.get("state_at")) or _epoch_ms(p.get("quiet_since")) or 0,
            })
        self._room_programs = programs
        self._room_caps = {
            "card": hasattr(room, "card"),
            "program_cards": hasattr(room, "program_cards"),
            "reports": hasattr(room, "reports"),
            "owed": hasattr(room, "owed"),
            "card_summary": any("card_summary" in p for p in prog_items),
        }

    def _load_room_full(self, room: Any, *, meta_sids: set[str] | None = None) -> None:
        self._load_room_programs(room)

        # Rebuild _room_sessions cleanly on full load without scanning tens of thousands of historical ended rows:
        # 1) Drain all running sessions across backends (paged via next_cursor so >500 active sessions never truncate).
        # 2) Drain all non-ended Claude sessions (starting/open/closed) so _claude_open_paths tracks quiet resumed chats.
        # 3) Batch-resolve any remaining active program sessions and existing v2.sqlite3 sessions via sessions_by_id.
        fresh_sessions: dict[str, dict[str, Any]] = {}

        def _ingest_session(sdata: dict[str, Any]) -> None:
            sid = sdata.get("id")
            if not sid:
                return
            compact = compact_room_session(sdata)
            fresh_sessions[sid] = compact
            self._track_claude_from_room(sid, compact)
            self._apply_room_meta_to_db(sid, compact, meta_sids=meta_sids)

        def _drain_sessions(state_label: str, **query_kwargs: Any) -> bool:
            sess_cursor: str | None = None
            pages = 0
            drained_rows = 0
            truncated = False
            for _ in range(ROOM_SESSIONS_MAX_PAGES):
                call_kw = dict(query_kwargs)
                call_kw["limit"] = ROOM_SESSIONS_PAGE_SIZE
                if sess_cursor:
                    call_kw["cursor"] = sess_cursor
                try:
                    sess_ans = room.sessions(**call_kw)
                except TypeError:
                    return False
                pages += 1
                page_items = sess_ans.get("items") or []
                drained_rows += len(page_items)
                for sdata in page_items:
                    _ingest_session(sdata)
                has_more = bool(sess_ans.get("has_more"))
                next_cursor = sess_ans.get("next_cursor")
                if not has_more:
                    break
                if pages >= ROOM_SESSIONS_MAX_PAGES:
                    truncated = True
                    break
                if not next_cursor:
                    break
                sess_cursor = next_cursor
            if truncated:
                with self._metrics_lock:
                    self._room_sessions_truncated[state_label] = self._room_sessions_truncated.get(state_label, 0) + 1
                if self._log_error is not None:
                    self._log_error(
                        f"C11 room_sessions drain truncated for state={state_label!r}: "
                        f"has_more still true at {pages}-page cap "
                        f"({drained_rows} rows drained, cap={ROOM_SESSIONS_MAX_PAGES}x{ROOM_SESSIONS_PAGE_SIZE})"
                    )
            return True

        used_filtered = _drain_sessions("running", running=True)
        if used_filtered:
            for claude_state in ("starting", "open", "closed"):
                _drain_sessions(f"claude:{claude_state}", backend="claude", state=claude_state)
        else:
            # Minimal fallback for callers/mocks whose sessions() only accepts limit/cursor.
            _drain_sessions("unfiltered")

        # Ensure every session referenced by active programs or already cached in v2.sqlite3 is present in _room_sessions.
        extra_sids: set[str] = set()
        for p in self._room_programs:
            cid = p.get("conductor_id")
            if cid and cid not in fresh_sessions:
                extra_sids.add(cid)
            for asid in p.get("active_sessions") or ():
                if asid and asid not in fresh_sessions:
                    extra_sids.add(asid)
        try:
            for (v2_sid,) in self._conn.execute("SELECT id FROM sessions").fetchall():
                if v2_sid and v2_sid not in fresh_sessions:
                    extra_sids.add(v2_sid)
        except Exception:  # noqa: BLE001
            pass
        if extra_sids and hasattr(room, "sessions_by_id"):
            extra_list = sorted(extra_sids)
            for i in range(0, len(extra_list), 500):
                batch = room.sessions_by_id(extra_list[i : i + 500]) or {}
                for _sid, sdata in batch.items():
                    _ingest_session(sdata)

        self._room_sessions = fresh_sessions
        self._load_room_managers(room)

    def _load_room_managers(self, room: Any) -> None:
        sess_names = (self._room_marks or {}).get("sessions") if isinstance(self._room_marks, dict) else None
        mgr_ans = marks_bridge.read_recent_managers(self.engine_db_path, room=room, session_names=sess_names)
        if mgr_ans.get("available"):
            self._room_managers = list(mgr_ans.get("managers") or [])

    def _load_room_marks(self, room: Any) -> None:
        snap = marks_bridge.read_global_marks(self.engine_db_path, room=room)
        self._room_marks = snap
        self._room_marks_witness = tuple(snap.get("witness") or ())
        self._room_turn_items = marks_bridge.read_turn_items(self.engine_db_path, room=room, session_names=snap.get("sessions"))

    def _apply_room_meta_to_db(self, sid: str, meta: dict[str, Any], *, meta_sids: set[str] | None = None) -> None:
        # Only update sessions already present in v2.sqlite3; don't inflate DB with ancient unopened Room rows.
        exists = self._conn.execute("SELECT 1 FROM sessions WHERE id = ?", (sid,)).fetchone()
        if exists is None:
            return
        if v2db.upsert_session(
            self._conn,
            sid=sid,
            runtime=meta["runtime"],
            native_id=sid[3:] if sid.startswith("cc-") else sid,
            program=meta.get("program"),
            role=meta.get("role"),
            kind=meta.get("kind"),
            socket=meta.get("socket"),
            parent_id=meta.get("parent"),
            title=meta.get("title"),
            state=meta.get("state"),
            created_at=_epoch_ms(meta.get("created")),
            updated_at=meta.get("updated_at") or None,
        ):
            if meta_sids is not None:
                meta_sids.add(sid)

    # ------------------------------------------------------------------ Daily 30-day archive prune

    def _maybe_prune(self) -> list[str]:
        now = v2db.now_ms()
        cur = v2db.get_cursor(self._conn, "prune:last") or {}
        last_at = int(cur.get("at") or 0)
        if last_at and (now - last_at) < 86_400_000:
            return []
        # Protect any currently open/Manager sessions known by Room.
        protected = {
            sid
            for sid, meta in self._room_sessions.items()
            if meta.get("state") in ("open", "starting") or (meta.get("role") or "").lower() in ("manager", "primary")
        }
        res = v2db.prune_old_sessions(
            self._conn,
            archive_dir=self.archive_dir,
            max_age_days=self.prune_age_days,
            current_ms=now,
            protected_ids=protected,
        )
        for pmeta in res.get("pruned_sessions") or []:
            psid = pmeta.get("id") or ""
            rt = pmeta.get("runtime") or ""
            sp = pmeta.get("source_path")
            nat = pmeta.get("native_id")
            if rt == "claude" and isinstance(sp, str) and sp:
                self._claude_file_stats.pop(sp, None)
                self._claude_open_paths.discard(sp)
                try:
                    rp = os.path.realpath(sp)
                    self._claude_file_stats.pop(rp, None)
                    self._claude_open_paths.discard(rp)
                except OSError:
                    pass
                self._claude_sid_to_path.pop(psid, None)
                self._claude_poked_sids.discard(psid)
            elif rt == "antigravity" and isinstance(nat, str) and nat:
                self._agy_file_stats.pop(nat, None)
                self._agy_pending.pop(psid, None)
        v2db.set_cursor(self._conn, "prune:last", {"at": now, "pruned": res["pruned"]}, ts_ms=now)
        self._conn.commit()
        with self._metrics_lock:
            self._last_prune = {k: v for k, v in res.items() if k != "pruned_sessions"}
        return list(res.get("pruned_ids") or [])
