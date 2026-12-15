"""Sole serialized reader for Manager App v2: single RO SQLite connection + 20-conversation RAM LRU + in-memory Room programs."""
from __future__ import annotations

import json
import sqlite3
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

import db as v2db
import marks_bridge
from marks_bridge import compact_room_session, is_manager_session, is_program_archived_or_sealed

DEFAULT_CACHE_MAX = 20
_STATUS_SORT_ORDER = {"running": 0, "waiting": 1, "paused": 2, "halted": 3, "done": 4, "UNKNOWN": 5}
_TIME_SPARK_BINS = 16
_SEAT_CARDS_MAX = 3
_TOKEN_SPARK_FAIL_CLOSED: dict[str, Any] = {
    "available": False,
    "reason": "D-63 · Ticket [ap:M89373] not served",
    "series": [],
}


def _default_room_caps() -> dict[str, bool]:
    return {
        "card": False,
        "program_cards": False,
        "reports": False,
        "owed": False,
        "card_summary": False,
    }


def _build_seat_cards(
    room_seats: list[dict[str, Any]],
    sess_marks_map: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Project up to 3 compact seat cards strictly from RAM Room.sessions rows."""
    if not room_seats:
        return [], 0
    ordered = sorted(
        room_seats,
        key=lambda rs: (
            not bool(rs.get("turn_live")),
            rs.get("state") not in ("open", "starting"),
            -(int(rs.get("updated_at") or 0)),
            str(rs.get("id") or ""),
        ),
    )
    cards: list[dict[str, Any]] = []
    for rs in ordered[:_SEAT_CARDS_MAX]:
        sid = str(rs.get("id") or "")
        sm = sess_marks_map.get(sid)
        mark_name = sm.get("name") if isinstance(sm, dict) and isinstance(sm.get("name"), str) and sm["name"].strip() else None
        ms = rs.get("manager_session") or (sm.get("manager_session") if isinstance(sm, dict) else None)
        last_ms = int(rs.get("updated_at") or 0) or None
        cards.append({
            "id": sid,
            "name": mark_name or rs.get("title") or sid,
            "role": rs.get("role"),
            "kind": rs.get("kind"),
            "runtime": rs.get("runtime") or "claude",
            "state": rs.get("state") or "unknown",
            "phase": rs.get("phase"),
            "turn_live": bool(rs.get("turn_live")),
            "manager_session": ms,
            "since_ms": marks_bridge.epoch_ms(rs.get("created")),
            "last_ms": last_ms,
        })
    return cards, len(room_seats)


def _build_time_spark(room_seats: list[dict[str, Any]], bins: int = _TIME_SPARK_BINS) -> dict[str, Any]:
    """Build fixed-width time spark buckets strictly from RAM Room.sessions created..ended_at/updated_at."""
    intervals: list[tuple[int, int]] = []
    active_count = 0
    for rs in room_seats:
        if rs.get("turn_live") or rs.get("state") in ("open", "starting"):
            active_count += 1
        start_ms = marks_bridge.epoch_ms(rs.get("created"))
        if start_ms is None:
            continue
        end_ms = marks_bridge.epoch_ms(rs.get("ended_at")) or int(rs.get("updated_at") or 0) or start_ms
        if end_ms < start_ms:
            end_ms = start_ms
        intervals.append((start_ms, end_ms))
    if not intervals:
        return {
            "available": False,
            "reason": "no Room.sessions window",
            "start_ms": None,
            "end_ms": None,
            "duration_ms": 0,
            "seat_count": 0,
            "active_count": active_count,
            "buckets": [],
        }
    w_start = min(s for s, _ in intervals)
    w_end = max(e for _, e in intervals)
    span = max(1, w_end - w_start)
    buckets = [0] * bins
    for i in range(bins):
        b_lo = w_start + (span * i) / bins
        b_hi = w_start + (span * (i + 1)) / bins
        is_last = i == bins - 1
        cnt = 0
        for s_ms, e_ms in intervals:
            if is_last:
                if s_ms <= b_hi and e_ms >= b_lo:
                    cnt += 1
            else:
                if s_ms < b_hi and e_ms >= b_lo:
                    cnt += 1
        buckets[i] = cnt
    return {
        "available": True,
        "start_ms": w_start,
        "end_ms": w_end,
        "duration_ms": max(0, w_end - w_start),
        "seat_count": len(intervals),
        "active_count": active_count,
        "buckets": buckets,
    }


def _row_to_turn(
    row: sqlite3.Row,
    *,
    session_id: str = "",
    runtime: str = "",
    native_id: str | None = None,
) -> dict[str, Any]:
    tools = json.loads(row["tools_json"]) if row["tools_json"] else []
    # Strip native lookup refs from list payloads? No: keep compact ref only server-side, send clean UI fields.
    public_tools = [
        {
            "id": t.get("id"),
            "name": t.get("name"),
            "status": t.get("status", "unknown"),
            "in_preview": t.get("in_preview", ""),
            "in_bytes": int(t.get("in_bytes") or 0),
            "out_preview": t.get("out_preview", ""),
            "out_bytes": int(t.get("out_bytes") or 0),
            "has_ref": bool(t.get("ref")),
        }
        for t in tools
    ]
    native_turn_id = row["native_turn_id"]
    subject = marks_bridge.turn_subject(session_id, runtime, native_id, native_turn_id) if session_id else None
    return {
        "seq": int(row["seq"]),
        "native_turn_id": native_turn_id,
        "subject": subject,
        "role": row["role"],
        "ts": int(row["ts"]),
        "text": row["text"] or "",
        "thinking": v2db.decode_thinking(row["thinking"], row["thinking_z"]),
        "tools": public_tools,
        "_raw_tools": tools,
        "model": row["model"],
        "input_tokens": row["input_tokens"],
        "output_tokens": row["output_tokens"],
        "cache_read_tokens": row["cache_read_tokens"],
    }


# @beacon[
#   id=opc-v2@_public_turn,
#   slice_labels=opc-v2,opc-v2-reader,opc-v2-conversation,opc-v2-rounds,
#   kind=ast,
#   comment=Serializes turns with the core wire-key codec and their own session/title/copy projection. Archive is true only for Room archive, false only for Room live or a native v2-store row, and otherwise unknown; never a lifecycle or shell-state inference.,
# ]
def _public_turn(
    turn: dict[str, Any], *, session: dict[str, Any] | None = None, copy_kind: str | None = None
) -> dict[str, Any]:
    """Expose the core wire key and the clicked conversation's existing metadata, when supplied."""
    subject = turn.get("subject")
    return {
        **{k: v for k, v in turn.items() if k != "_raw_tools"},
        "item_key": marks_bridge.addresses.to_wire(subject) if subject else None,
        **({"reply_source": {
            "session_id": session["id"],
            "title": session["display_name"],
            "archived": True if copy_kind == "archive" else False if copy_kind == "live" else None,
        }} if session is not None else {}),
    }


# @beacon[
#   id=opc-v2@V2Reader,
#   slice_labels=opc-v2,opc-v2-reader,
#   kind=ast,
#   comment=Sole serialized reader over v2.sqlite3 (one mode=ro connection guarded by one lock), bounded 20-conversation RAM LRU with generation-guarded invalidation, commit-before-notify convergence (meta_only never absorbs sessions.rev changes and dirty turn reloads monotonically advance published rev with exact min_dirty_seq _rev_changes), reset_epoch convergence, Room.turns fallback (zero raw archive.sqlite3 SQL), and in-memory Room programs/managers/context/marks/turn-items snapshot (with get_programs merging Room and v2.sqlite3:sessions LIMIT 300) refreshed via updater notify() or immediate mark writeback with zero reader polling threads. The revision history, its floor and the per-session reset counts are process-local RAM that a restart starts empty; every published reset_epoch is process_generation (taken by build_server in the cursors row server:generation) times 2^32 plus the resets notified in this process, so no value repeats across server starts; a published rev is max(SQL rev, previous published + 1) and can pass sessions.rev; a clean cached entry is returned with no SQL read until notify() marks it dirty or it leaves the LRU; a dirty reload joins rows from dirty_from onto the cached prefix; get_turns resends from seq 0 on an epoch change, a shorter cached tail or a client rev outside floor..published rev, and otherwise from the recorded dirty_from; it samples the epoch before it obtains the entry, so a response's marker is never newer than its turns. A missing session row is observed, then request_ingest is awaited up to 3 s without holding that observation (False or a timeout serves Room.turns); _last_rev is bounded, and a prune eviction drops the entry, _last_rev and the dirty history but keeps the reset epoch, after which the next load publishes sessions.rev. A load copies the cached turns and both generations under the cache lock, releases it for SQL and writes back unless a prune eviction moved the eviction generation; a capacity eviction drops only the entry, so a load in flight when a notice lands still reads that notice's dirty record at its writeback and installs its entry dirty from seq 0 when a reset landed: no cached entry keeps a row from before a counted reset.,
# ]
class V2Reader:
    def __init__(
        self,
        db_path: Path | str = v2db.DEFAULT_DB_PATH,
        *,
        cache_max: int = DEFAULT_CACHE_MAX,
        engine_db_path: Path | str | None | Any = marks_bridge.USE_DEFAULT_ENGINE_DB,
        process_generation: int = 0,
    ) -> None:
        self.db_path = Path(db_path)
        self.cache_max = max(1, int(cache_max))
        self._engine_db_arg = engine_db_path
        self._epoch_base = int(process_generation) << 32

        self._db_lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

        self._cache_lock = threading.Lock()
        self._cond = threading.Condition(self._cache_lock)
        self._lru: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._notify_gen: dict[str, int] = {}
        self._evict_gen: dict[str, int] = {}
        self._dirty_history: dict[str, list[tuple[int, int]]] = {}
        self._rev_changes: dict[str, list[tuple[int, int]]] = {}
        self._rev_changes_floor: dict[str, int] = {}
        self._last_rev: OrderedDict[str, tuple[int, int]] = OrderedDict()
        self._reset_epoch: dict[str, int] = {}

        # In-memory Room programs, recent Managers & global marks/turn-items snapshots (Room owns all; never stored in v2.sqlite3).
        self._programs_list: list[dict[str, Any]] = []
        self._room_sessions: dict[str, dict[str, Any]] = {}
        self._room_probed: set[str] = set()
        self._recent_managers: list[dict[str, Any]] = []
        self._managers_loaded: bool = False
        self._marks_snapshot: dict[str, Any] = {
            "available": False,
            "tag_defs": [],
            "round_reads_since": None,
            "programs": {},
            "sessions": {},
        }
        self._turn_items_snapshot: dict[str, Any] = {
            "available": False,
            "tag_defs": [],
            "round_reads_since": None,
            "items": {},
        }
        self._programs_rev: int = 0
        self._rounds_rev: int = 0
        self._room_caps: dict[str, bool] = _default_room_caps()
        self._room_caps_loaded: bool = False
        self._programs_payload_cache: dict[str, Any] | None = None

    def close(self) -> None:
        with self._db_lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except sqlite3.Error:
                    pass
                self._conn = None

    def _ro_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = v2db.open_ro(self.db_path)
        return self._conn

    def cached_session_ids(self) -> set[str]:
        """Return session IDs currently held in V2Reader's RAM LRU (used by updater's Claude watchlist)."""
        with self._cache_lock:
            return set(self._lru.keys())

    def room_capabilities(self) -> dict[str, bool] | None:
        """Return the updater-probed Room capabilities dict once loaded, else None (auto-probe on demand)."""
        with self._cache_lock:
            return dict(self._room_caps) if self._room_caps_loaded else None

    def notify(
        self,
        changed_seqs: dict[str, int] | set[str],
        *,
        programs_snapshot: list[dict[str, Any]] | None = None,
        room_sessions: dict[str, dict[str, Any]] | None = None,
        marks_snapshot: dict[str, Any] | None = None,
        recent_managers: list[dict[str, Any]] | None = None,
        turn_items_snapshot: dict[str, Any] | None = None,
        room_caps: dict[str, bool] | None = None,
        reset_sids: set[str] | list[str] | None = None,
        evicted_sids: set[str] | list[str] | None = None,
        meta_changed_sids: set[str] | list[str] | None = None,
    ) -> None:
        """Called by V2Updater after a commit to mark cached conversations dirty, handle resets/evictions, and refresh RAM snapshots."""
        seq_map = changed_seqs if isinstance(changed_seqs, dict) else {sid: 0 for sid in changed_seqs}
        reset_set = set(reset_sids or ())
        evict_set = set(evicted_sids or ())
        meta_set = set(meta_changed_sids or ())
        with self._cond:
            for sid in evict_set:
                self._lru.pop(sid, None)
                self._room_probed.discard(sid)
                self._dirty_history.pop(sid, None)
                self._rev_changes.pop(sid, None)
                self._rev_changes_floor.pop(sid, None)
                self._last_rev.pop(sid, None)
                self._notify_gen[sid] = self._notify_gen.get(sid, 0) + 1
                self._evict_gen[sid] = self._evict_gen.get(sid, 0) + 1
            for sid in reset_set:
                self._reset_epoch[sid] = self._reset_epoch.get(sid, 0) + 1
                self._rev_changes.pop(sid, None)
                self._rev_changes_floor.pop(sid, None)
            for sid, min_seq in seq_map.items():
                eff_min = 0 if sid in reset_set else int(min_seq)
                gen = self._notify_gen.get(sid, 0) + 1
                self._notify_gen[sid] = gen
                hist = self._dirty_history.setdefault(sid, [])
                hist.append((gen, eff_min))
                if len(hist) > 64:
                    collapsed = min(sq for _, sq in hist[:-32])
                    self._dirty_history[sid] = [(hist[-33][0], collapsed), *hist[-32:]]
                entry = self._lru.get(sid)
                if entry is not None:
                    prev_dirty = entry.get("dirty_from_seq")
                    entry["dirty"] = True
                    entry["dirty_from_seq"] = 0 if sid in reset_set else (eff_min if prev_dirty is None else min(prev_dirty, eff_min))
            for sid in meta_set:
                if sid in seq_map or sid in evict_set:
                    continue
                self._notify_gen[sid] = self._notify_gen.get(sid, 0) + 1
                entry = self._lru.get(sid)
                if entry is not None:
                    entry["meta_dirty"] = True
            if programs_snapshot is not None:
                self._programs_list = programs_snapshot
            if room_sessions is not None:
                # Preserve on-demand enriched Room metadata for currently cached older LRU sessions not in snapshot.
                kept = {k: v for k, v in self._room_sessions.items() if k in self._lru and k not in room_sessions and k not in evict_set}
                self._room_sessions = {**kept, **room_sessions}
                self._room_probed.clear()
            if recent_managers is not None:
                self._recent_managers = list(recent_managers)
                self._managers_loaded = True
            if marks_snapshot is not None:
                self._marks_snapshot = marks_snapshot
            if turn_items_snapshot is not None:
                self._turn_items_snapshot = turn_items_snapshot
                self._rounds_rev += 1
            if room_caps is not None:
                merged_caps = _default_room_caps()
                for k in merged_caps:
                    if k in room_caps:
                        merged_caps[k] = bool(room_caps[k])
                self._room_caps = merged_caps
                self._room_caps_loaded = True
            if (
                programs_snapshot is not None
                or room_sessions is not None
                or marks_snapshot is not None
                or recent_managers is not None
                or room_caps is not None
                or seq_map
                or meta_set
                or reset_set
                or evict_set
            ):
                self._programs_rev += 1
                self._programs_payload_cache = None
                if seq_map or marks_snapshot is not None or reset_set or evict_set:
                    self._rounds_rev += 1
            self._cond.notify_all()

    def set_marks_snapshot(self, marks_snapshot: dict[str, Any]) -> None:
        """Immediately update in-memory global marks snapshot after a V2 MarkStore write."""
        with self._cond:
            self._marks_snapshot = marks_snapshot
            self._programs_rev += 1
            self._rounds_rev += 1
            self._programs_payload_cache = None
            self._cond.notify_all()

    def set_turn_items_snapshot(self, turn_items_snapshot: dict[str, Any]) -> None:
        """Immediately update in-memory Room turn stars/notes/tags snapshot after a V2 MarkStore write."""
        with self._cond:
            self._turn_items_snapshot = turn_items_snapshot
            self._rounds_rev += 1
            self._cond.notify_all()

    def cache_stats(self) -> dict[str, Any]:
        with self._cache_lock:
            return {
                "cache_sessions": len(self._lru),
                "cache_max": self.cache_max,
                "programs_count": len(self._programs_list),
                "room_sessions_count": len(self._room_sessions),
                "programs_rev": self._programs_rev,
            }

    def db_counts(self) -> dict[str, int]:
        if not self.db_path.is_file():
            return {"session_count": 0, "turn_count": 0, "db_bytes": 0}
        with self._db_lock:
            con = self._ro_conn()
            s_cnt = int(con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])
            t_cnt = int(con.execute("SELECT COUNT(*) FROM turns").fetchone()[0])
        size = self.db_path.stat().st_size if self.db_path.is_file() else 0
        wal = Path(str(self.db_path) + "-wal")
        if wal.is_file():
            size += wal.stat().st_size
        return {"session_count": s_cnt, "turn_count": t_cnt, "db_bytes": size}

    # @beacon[
    #   id=opc-v2@V2Reader.get_programs,
    #   slice_labels=opc-v2,opc-v2-reader,opc-v2-programs,opc-programs,
    #   kind=ast,
    #   comment=Build the cached /api/v2/programs payload by merging the in-memory Room programs/sessions snapshot with up to 300 recent rows from v2.sqlite3:sessions (ORDER BY updated_at DESC LIMIT 300), attaching marks snapshot, tag definitions and _room_caps.,
    # ]
    def get_programs(self) -> dict[str, Any]:
        """Return programs list + per-program sessions + recent/freestanding sessions + marks directly from RAM snapshot."""
        with self._cache_lock:
            if self._programs_payload_cache is not None:
                return self._programs_payload_cache
            programs_copy = [dict(p) for p in self._programs_list]
            room_sess_copy = {k: dict(v) for k, v in self._room_sessions.items()}
            marks_snap = dict(self._marks_snapshot)
            caps_copy = dict(self._room_caps)
            rev = self._programs_rev

        if not caps_copy.get("card_summary") and any("card_summary" in p for p in programs_copy):
            caps_copy["card_summary"] = True

        room_by_program: dict[str, list[dict[str, Any]]] = {}
        for rs in room_sess_copy.values():
            rprog = rs.get("program")
            if rprog:
                room_by_program.setdefault(str(rprog), []).append(rs)

        prog_marks_map: dict[str, dict[str, Any]] = marks_snap.get("programs") or {}
        sess_marks_map: dict[str, dict[str, Any]] = marks_snap.get("sessions") or {}
        tag_defs = list(marks_snap.get("tag_defs") or [])
        round_reads_since = marks_snap.get("round_reads_since")

        # Merge recent sessions known in v2.sqlite3 so standalone/unmanaged sessions also appear.
        db_sessions: list[dict[str, Any]] = []
        if self.db_path.is_file():
            with self._db_lock:
                con = self._ro_conn()
                rows = con.execute(
                    "SELECT id, runtime, program, role, kind, socket, parent_id, title, state, model, "
                    "created_at, updated_at, turn_count, rev FROM sessions ORDER BY updated_at DESC LIMIT 300"
                ).fetchall()
                db_sessions = [dict(r) for r in rows]

        merged_sessions: dict[str, dict[str, Any]] = {}
        for sid, rs in room_sess_copy.items():
            merged_sessions[sid] = {
                "id": sid,
                "runtime": rs.get("runtime", "claude"),
                "program": rs.get("program"),
                "role": rs.get("role"),
                "kind": rs.get("kind"),
                "socket": rs.get("socket"),
                "parent_id": rs.get("parent"),
                "title": rs.get("title") or sid,
                "state": rs.get("state") or "unknown",
                "model": None,
                "updated_at": int(rs.get("updated_at") or 0),
                "turn_count": 0,
                "turn_live": bool(rs.get("turn_live")),
                "in_v2": False,
            }
        for ds in db_sessions:
            sid = ds["id"]
            if sid in merged_sessions:
                m = merged_sessions[sid]
                m["turn_count"] = int(ds.get("turn_count") or 0)
                m["model"] = ds.get("model") or m.get("model")
                m["updated_at"] = max(int(m["updated_at"] or 0), int(ds.get("updated_at") or 0))
                if not m.get("title") or m["title"] == sid:
                    m["title"] = ds.get("title") or sid
                if not m.get("program"):
                    m["program"] = ds.get("program")
                if not m.get("role"):
                    m["role"] = ds.get("role")
                if not m.get("state") or m["state"] == "unknown":
                    m["state"] = ds.get("state") or m["state"]
                m["in_v2"] = True
            else:
                merged_sessions[sid] = {
                    "id": sid,
                    "runtime": ds.get("runtime", "claude"),
                    "program": ds.get("program"),
                    "role": ds.get("role"),
                    "kind": ds.get("kind"),
                    "socket": ds.get("socket"),
                    "parent_id": ds.get("parent_id"),
                    "title": ds.get("title") or sid,
                    "state": ds.get("state") or "unknown",
                    "model": ds.get("model"),
                    "updated_at": int(ds.get("updated_at") or 0),
                    "turn_count": int(ds.get("turn_count") or 0),
                    "turn_live": False,
                    "in_v2": True,
                }

        by_program: dict[str, list[dict[str, Any]]] = {}
        freestanding: list[dict[str, Any]] = []
        for sess in merged_sessions.values():
            sm = sess_marks_map.get(sess["id"])
            sess["marks"] = (
                {
                    "starred": bool(sm.get("starred")),
                    "pinned": bool(sm.get("pinned")),
                    "name": sm.get("name"),
                    "manager_session": sm.get("manager_session"),
                    "tags": list(sm.get("tags") or []),
                }
                if isinstance(sm, dict)
                else {"starred": False, "pinned": False, "name": None, "manager_session": None, "tags": []}
            )
            sess["display_name"] = sess["marks"]["name"] or sess.get("title") or sess["id"]
            prog = sess.get("program")
            if prog:
                by_program.setdefault(prog, []).append(sess)
            else:
                freestanding.append(sess)

        for slist in by_program.values():
            slist.sort(key=lambda x: (x.get("state") != "open", -(x.get("updated_at") or 0), x["id"]))
        freestanding.sort(key=lambda x: (x.get("state") != "open", -(x.get("updated_at") or 0), x["id"]))

        prog_map: dict[str, dict[str, Any]] = {}
        for p in programs_copy:
            h = p.get("handle")
            if not h or is_program_archived_or_sealed(p):
                continue
            slist = by_program.get(h, [])
            max_upd = max([int(p.get("updated_at") or 0)] + [int(s.get("updated_at") or 0) for s in slist])
            active_sessions = list(p.get("active_sessions") or [])
            # Pass Room's canonical status and turn_live through directly (no V2 status derivation).
            p["status"] = p.get("status") or "UNKNOWN"
            p["turn_live"] = bool(p.get("turn_live"))
            p["active_sessions"] = active_sessions
            p["quiet_since"] = p.get("quiet_since")
            p["sessions"] = slist
            p["updated_at"] = max_upd
            p["open_count"] = int(p.get("open_count") if p.get("open_count") is not None else len(active_sessions))
            p["session_count"] = max(int(p.get("session_count") or 0), len(slist))
            pm = prog_marks_map.get(h)
            room_seats = room_by_program.get(h, [])
            seat_cards, seat_count = _build_seat_cards(room_seats, sess_marks_map)
            time_spark = _build_time_spark(room_seats)
            p["seat_cards"] = seat_cards
            p["seat_count"] = seat_count
            p["time_spark"] = time_spark
            p["token_spark"] = dict(_TOKEN_SPARK_FAIL_CLOSED)
            p["marks"] = (
                {
                    "starred": bool(pm.get("starred")),
                    "keep": bool(pm.get("keep")),
                    "pinned": bool(pm.get("pinned")),
                    "bookmarked": bool(pm.get("bookmarked")),
                    "tags": list(pm.get("tags") or []),
                }
                if isinstance(pm, dict)
                else {"starred": False, "keep": False, "pinned": False, "bookmarked": False, "tags": []}
            )
            prog_map[h] = p

        programs_out = sorted(
            prog_map.values(),
            key=lambda p: (
                not bool(p.get("turn_live")),
                _STATUS_SORT_ORDER.get(str(p.get("status") or "UNKNOWN"), 5),
                -(int(p.get("updated_at") or 0)),
                str(p.get("handle") or ""),
            ),
        )
        seat_cards_by_prog = {str(p["handle"]): p["seat_cards"] for p in programs_out}
        time_spark_by_prog = {str(p["handle"]): p["time_spark"] for p in programs_out}
        any_time_spark = any(bool(ts.get("available")) for ts in time_spark_by_prog.values())
        time_spark_summary: dict[str, Any] = {
            "available": any_time_spark,
            "bins": _TIME_SPARK_BINS,
            "by_program": time_spark_by_prog,
        }
        if not any_time_spark:
            time_spark_summary["reason"] = "no Room.sessions window"
        payload = {
            "ok": True,
            "rev": rev,
            "programs": programs_out,
            "recent": freestanding[:150],
            "tag_defs": tag_defs,
            "round_reads_since": round_reads_since,
            "capabilities": caps_copy,
            "reports_available": bool(caps_copy.get("reports")),
            "card_summary_available": bool(caps_copy.get("card_summary")),
            "seat_cards": seat_cards_by_prog,
            "time_spark": time_spark_summary,
            "token_spark": dict(_TOKEN_SPARK_FAIL_CLOSED),
        }
        with self._cache_lock:
            if self._programs_rev == rev:
                self._programs_payload_cache = payload
        return payload

    def _load_or_refresh_entry(
        self,
        sid: str,
        *,
        on_demand_ingest: Callable[[str], bool] | None = None,
    ) -> dict[str, Any] | None:
        with self._cache_lock:
            cached = self._lru.get(sid)
            start_gen = self._notify_gen.get(sid, 0)
            start_evict = self._evict_gen.get(sid, 0)
            if cached is not None:
                self._lru.move_to_end(sid)
                if not cached.get("dirty") and not cached.get("meta_dirty"):
                    return cached
                meta_only = (not cached.get("dirty")) and bool(cached.get("meta_dirty"))
                dirty_from = int(cached.get("dirty_from_seq") or 0) if not meta_only else -1
                existing_turns = list(cached["turns"])
                prev_rev: int | None = int(cached["rev"])
                raw_db_rev = cached.get("db_rev")
                prev_db_rev: int | None = int(raw_db_rev) if raw_db_rev is not None else prev_rev
            else:
                meta_only = False
                dirty_from = 0
                existing_turns = []
                prev_rev = None
                prev_db_rev = None

        # Single serialized DB read (outside _cache_lock; guarded by start_gen/start_evict on writeback).
        meta_row = None
        new_turn_rows: list[sqlite3.Row] = []
        if self.db_path.is_file():
            with self._db_lock:
                con = self._ro_conn()
                meta_row = con.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
                if meta_row is not None:
                    # C13/C15: meta_only must never absorb a sessions.rev bump without reloading turns.
                    if meta_only and prev_db_rev is not None and int(meta_row["rev"]) != prev_db_rev:
                        meta_only = False
                        dirty_from = 0
                    if not meta_only:
                        new_turn_rows = con.execute(
                            "SELECT seq, native_turn_id, role, ts, text, thinking, thinking_z, tools_json, "
                            "model, input_tokens, output_tokens, cache_read_tokens "
                            "FROM turns WHERE session_id = ? AND seq >= ? ORDER BY seq ASC",
                            (sid, dirty_from),
                        ).fetchall()

        if meta_row is None and on_demand_ingest is not None:
            if on_demand_ingest(sid):
                with self._db_lock:
                    con = self._ro_conn()
                    meta_row = con.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
                    if meta_row is not None:
                        meta_only = False
                        dirty_from = 0
                        existing_turns = []
                        new_turn_rows = con.execute(
                            "SELECT seq, native_turn_id, role, ts, text, thinking, thinking_z, tools_json, "
                            "model, input_tokens, output_tokens, cache_read_tokens "
                            "FROM turns WHERE session_id = ? ORDER BY seq ASC",
                            (sid,),
                        ).fetchall()

        if meta_row is None:
            # Centralized Room.turns fallback when session is not in live v2.sqlite3 (zero raw archive.sqlite3 SQL).
            return self._read_room_turns_fallback(sid)

        meta = dict(meta_row)
        # Overlay freshest Room metadata from RAM if available.
        with self._cache_lock:
            rm = self._room_sessions.get(sid)
            if rm:
                for key in ("program", "role", "kind", "socket", "state", "title", "manager_session"):
                    if rm.get(key) and not meta.get(key):
                        meta[key] = rm[key]
                if rm.get("state"):
                    meta["state"] = rm["state"]

        # Merge incrementally fetched turns onto existing RAM turn list.
        rt = str(meta.get("runtime") or "")
        nat_id = meta.get("native_id")
        if meta_only:
            merged_turns = existing_turns
        elif dirty_from == 0 or not existing_turns:
            merged_turns = [_row_to_turn(r, session_id=sid, runtime=rt, native_id=nat_id) for r in new_turn_rows]
        else:
            prefix = [t for t in existing_turns if t["seq"] < dirty_from]
            merged_turns = prefix + [_row_to_turn(r, session_id=sid, runtime=rt, native_id=nat_id) for r in new_turn_rows]

        db_rev = int(meta["rev"])
        entry: dict[str, Any] = {
            "meta": meta,
            "rev": db_rev,
            "db_rev": db_rev,
            "_gen": start_gen,
            "turns": merged_turns,
            "dirty": False,
            "dirty_from_seq": None,
            "meta_dirty": False,
            "source": "v2",
        }
        with self._cache_lock:
            if self._evict_gen.get(sid, 0) != start_evict:
                return None
            cur_cached = self._lru.get(sid)
            if cur_cached is not None and not cur_cached.get("dirty") and not cur_cached.get("meta_dirty"):
                cur_cached_db_rev = int(cur_cached["db_rev"]) if cur_cached.get("db_rev") is not None else int(cur_cached["rev"])
                if cur_cached.get("_gen", -1) >= start_gen and cur_cached_db_rev >= db_rev:
                    self._lru.move_to_end(sid)
                    return cur_cached

            if prev_rev is None:
                prev_pub = self._last_rev.get(sid)
                if prev_pub is not None:
                    last_pub_rev, last_db_rev = prev_pub
                    if db_rev != last_db_rev:
                        new_rev = max(db_rev, last_pub_rev + 1)
                        self._rev_changes_floor.setdefault(sid, last_pub_rev)
                        changes = self._rev_changes.setdefault(sid, [])
                        changes.append((new_rev, 0))
                        if len(changes) > 64:
                            drop = changes[:-48]
                            self._rev_changes_floor[sid] = drop[-1][0]
                            self._rev_changes[sid] = changes[-48:]
                    else:
                        new_rev = last_pub_rev
                        self._rev_changes_floor.setdefault(sid, new_rev)
                else:
                    new_rev = db_rev
                    self._rev_changes_floor.setdefault(sid, new_rev)
            elif meta_only:
                base_rev = max(prev_rev, int(cur_cached["rev"])) if cur_cached is not None else prev_rev
                new_rev = base_rev
            else:
                # C13/C15: any dirty turn reload advances published rev monotonically and records exact dirty_from,
                # so a commit-before-notify partial reload (e.g. dirty_from=18 missing seq=5) never strands clients
                # behind prev_rev == db_rev -> changed: False once notify({sid: 5}) arrives.
                base_rev = max(prev_rev, int(cur_cached["rev"])) if cur_cached is not None else prev_rev
                new_rev = max(db_rev, base_rev + 1)
                if sid not in self._rev_changes_floor:
                    self._rev_changes_floor[sid] = base_rev
                changes = self._rev_changes.setdefault(sid, [])
                changes.append((new_rev, max(0, dirty_from)))
                if len(changes) > 64:
                    drop = changes[:-48]
                    self._rev_changes_floor[sid] = drop[-1][0]
                    self._rev_changes[sid] = changes[-48:]

            entry["rev"] = new_rev
            self._last_rev[sid] = (new_rev, db_rev)
            self._last_rev.move_to_end(sid)
            max_last_rev = max(256, self.cache_max * 16)
            while len(self._last_rev) > max_last_rev:
                self._last_rev.popitem(last=False)

            cur_gen = self._notify_gen.get(sid, 0)
            if cur_gen != start_gen:
                pending_seqs = [sq for g, sq in self._dirty_history.get(sid, ()) if g > start_gen]
                if pending_seqs:
                    entry["dirty"] = True
                    entry["dirty_from_seq"] = min(pending_seqs)
                else:
                    entry["meta_dirty"] = True
            self._lru[sid] = entry
            self._lru.move_to_end(sid)
            while len(self._lru) > self.cache_max:
                self._lru.popitem(last=False)
        return entry

    def _read_room_turns_fallback(self, sid: str) -> dict[str, Any] | None:
        return marks_bridge.read_room_turns(self._engine_db_arg, sid)

    def _session_context(self, sid: str) -> dict[str, Any] | None:
        with self._cache_lock:
            rm = self._room_sessions.get(sid)
            ctx = rm.get("context") if isinstance(rm, dict) else None
            return dict(ctx) if isinstance(ctx, dict) else None

    def _session_marks(self, sid: str) -> dict[str, Any]:
        with self._cache_lock:
            sm = (self._marks_snapshot.get("sessions") or {}).get(sid)
            return (
                {
                    "starred": bool(sm.get("starred")),
                    "pinned": bool(sm.get("pinned")),
                    "name": sm.get("name"),
                    "manager_session": sm.get("manager_session"),
                    "tags": list(sm.get("tags") or []),
                }
                if isinstance(sm, dict)
                else {"starred": False, "pinned": False, "name": None, "manager_session": None, "tags": []}
            )

    def _ensure_room_enrichment(
        self,
        sid: str,
        on_demand_room: Callable[..., dict[str, Any]] | None,
        *,
        always_refresh: bool = False,
    ) -> dict[str, Any] | None:
        """Populate Room.session(sid) context and Room.marks(kind='name', subject='session:<sid>') on demand."""
        if on_demand_room is None or not sid or sid.startswith("agy-native:"):
            return None
        with self._cache_lock:
            have_room_sess = sid in self._room_sessions
            marks_ready = bool(self._marks_snapshot.get("available"))
            already_probed = sid in self._room_probed
        if not always_refresh:
            if have_room_sess and marks_ready:
                return None
            if already_probed:
                return None
            need_session = not have_room_sess
            need_marks = not marks_ready
        else:
            need_session = True
            need_marks = True
        try:
            info = on_demand_room(sid, include_session=need_session, include_marks=need_marks)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(info, dict) or not info.get("available"):
            return info if isinstance(info, dict) else None
        with self._cache_lock:
            if len(self._room_probed) > 512:
                self._room_probed.clear()
            self._room_probed.add(sid)
            sdata = info.get("session")
            if isinstance(sdata, dict) and sdata.get("id") == sid:
                self._room_sessions[sid] = compact_room_session(sdata)
            smarks = info.get("marks")
            if isinstance(smarks, dict):
                sessions_map = dict(self._marks_snapshot.get("sessions") or {})
                sessions_map[sid] = dict(smarks)
                self._marks_snapshot = {**self._marks_snapshot, "sessions": sessions_map}
        return info

    def _overlay_live_meta(self, sid: str, base_meta: dict[str, Any]) -> dict[str, Any]:
        meta = dict(base_meta)
        with self._cache_lock:
            rm = self._room_sessions.get(sid)
            if isinstance(rm, dict):
                for key in ("program", "role", "kind", "socket", "title", "manager_session"):
                    if rm.get(key) and not meta.get(key):
                        meta[key] = rm[key]
                if rm.get("state"):
                    meta["state"] = rm["state"]
                ctx = rm.get("context")
                meta["context"] = dict(ctx) if isinstance(ctx, dict) else None
            else:
                meta.setdefault("context", None)
            sm = (self._marks_snapshot.get("sessions") or {}).get(sid)
            meta["marks"] = (
                {
                    "starred": bool(sm.get("starred")),
                    "pinned": bool(sm.get("pinned")),
                    "name": sm.get("name"),
                    "manager_session": sm.get("manager_session"),
                    "tags": list(sm.get("tags") or []),
                }
                if isinstance(sm, dict)
                else {"starred": False, "pinned": False, "name": None, "manager_session": None, "tags": []}
            )
            if not meta.get("manager_session") and meta["marks"].get("manager_session"):
                meta["manager_session"] = meta["marks"]["manager_session"]
            meta["is_manager"] = is_manager_session(meta, session_marks=meta["marks"])
            meta["display_name"] = meta["marks"]["name"] or meta.get("title") or sid
        return meta

    def get_session(
        self,
        raw_id: str,
        *,
        on_demand_ingest: Callable[[str], bool] | None = None,
        on_demand_room: Callable[..., dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        sid = v2db.extract_session_id(raw_id)
        if not sid:
            return None
        info = self._ensure_room_enrichment(sid, on_demand_room, always_refresh=True)
        entry = self._load_or_refresh_entry(sid, on_demand_ingest=on_demand_ingest)
        if entry is None:
            if isinstance(info, dict) and isinstance(info.get("session"), dict):
                compact = compact_room_session(info["session"])
                base_meta = {
                    "id": sid,
                    "runtime": compact["runtime"],
                    "native_id": sid[3:] if sid.startswith("cc-") else sid,
                    "source_path": None,
                    "program": compact.get("program"),
                    "role": compact.get("role"),
                    "kind": compact.get("kind"),
                    "socket": compact.get("socket"),
                    "parent_id": compact.get("parent"),
                    "title": compact.get("title"),
                    "state": compact.get("state"),
                    "model": (compact.get("context") or {}).get("model") if isinstance(compact.get("context"), dict) else None,
                    "created_at": 0,
                    "updated_at": compact.get("updated_at") or 0,
                    "turn_count": 0,
                    "rev": 0,
                }
                meta = self._overlay_live_meta(sid, base_meta)
                return {"ok": True, "session": meta, "context": meta.get("context"), "rev": 0, "turn_count": 0, "source": "room"}
            return None
        meta = self._overlay_live_meta(sid, entry["meta"])
        return {"ok": True, "session": meta, "context": meta.get("context"), "rev": entry["rev"], "turn_count": len(entry["turns"]), "source": entry["source"]}

    def _published_epoch(self, sid: str) -> int:
        return self._epoch_base + self._reset_epoch.get(sid, 0)

    # @beacon[
    #   id=opc-v2@V2Reader.get_turns,
    #   slice_labels=opc-v2,opc-v2-reader,opc-v2-conversation,
    #   kind=ast,
    #   comment=Serve /api/v2/sessions/<id>/turns from the 20-conversation RAM LRU (loading v2.sqlite3 or falling back to Room.turns), honoring after_seq, rev, reset_epoch and an optional up-to-15 s long-poll wait on self._cond.,
    # ]
    def get_turns(
        self,
        raw_id: str,
        *,
        after_seq: int = -1,
        rev: int = 0,
        limit: int = 500,
        wait_s: float = 0.0,
        reset_epoch: int | None = None,
        on_demand_ingest: Callable[[str], bool] | None = None,
        on_demand_room: Callable[..., dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        sid = v2db.extract_session_id(raw_id)
        if not sid:
            return None
        self._ensure_room_enrichment(sid, on_demand_room, always_refresh=False)
        with self._cache_lock:
            cur_epoch = self._published_epoch(sid)
        entry = self._load_or_refresh_entry(sid, on_demand_ingest=on_demand_ingest)
        if entry is None:
            return None

        last_seq = entry["turns"][-1]["seq"] if entry["turns"] else -1
        did_reset = (reset_epoch is not None and reset_epoch != cur_epoch) or (after_seq >= 0 and last_seq < after_seq)

        # Fast-path: client already holds current revision, epoch, and tail seq; optionally wait briefly for notify().
        if not did_reset and rev > 0 and entry["rev"] == rev and after_seq >= last_seq:
            if wait_s > 0 and entry["source"] == "v2":
                capped = min(float(wait_s), 15.0)
                with self._cond:
                    cached = self._lru.get(sid)
                    if (
                        cached is not None
                        and not cached.get("dirty")
                        and not cached.get("meta_dirty")
                        and cached["rev"] == rev
                        and self._published_epoch(sid) == cur_epoch
                    ):
                        self._cond.wait(timeout=capped)
                with self._cache_lock:
                    cur_epoch = self._published_epoch(sid)
                entry = self._load_or_refresh_entry(sid)
                if entry is None:
                    return None
                last_seq = entry["turns"][-1]["seq"] if entry["turns"] else -1
                did_reset = (reset_epoch is not None and reset_epoch != cur_epoch) or (after_seq >= 0 and last_seq < after_seq)
            if not did_reset and entry["rev"] == rev and after_seq >= last_seq:
                return {
                    "ok": True,
                    "changed": False,
                    "session_id": sid,
                    "context": self._session_context(sid),
                    "session_marks": self._session_marks(sid),
                    "rev": entry["rev"],
                    "reset_epoch": cur_epoch,
                    "turn_count": len(entry["turns"]),
                    "turns": [],
                    "has_more": False,
                }

        # Use exact recorded min_dirty_seq when rev advanced inside floor..published rev,
        # or resend from seq 0 on reset or an unaccounted client rev.
        effective_after = after_seq
        if did_reset:
            effective_after = -1
        elif rev > 0 and entry["rev"] != rev and after_seq >= 0:
            with self._cache_lock:
                floor = self._rev_changes_floor.get(sid)
                changes = list(self._rev_changes.get(sid, ()))
            if floor is not None and floor <= rev <= entry["rev"]:
                changed_after = [mseq for r, mseq in changes if r > rev]
                if changed_after:
                    effective_after = min(after_seq, min(changed_after) - 1)
                else:
                    effective_after = after_seq
            else:
                did_reset = True
                effective_after = -1

        limit = max(1, min(int(limit), 2000))
        sliced = [t for t in entry["turns"] if t["seq"] > effective_after]
        has_more = len(sliced) > limit
        meta = self._overlay_live_meta(sid, entry["meta"])
        # Native V2 rows are live copies. Room supplies its selected copy explicitly, independently of lifecycle.
        copy_kind = meta.get("copy") if entry["source"] == "room_turns" else "live" if entry["source"] == "v2" else None
        page = [_public_turn(t, session=meta, copy_kind=copy_kind) for t in sliced[:limit]]
        return {
            "ok": True,
            "changed": True,
            "reset": did_reset,
            "reset_epoch": cur_epoch,
            "session_id": sid,
            "session": meta,
            "context": meta.get("context"),
            "rev": entry["rev"],
            "turn_count": len(entry["turns"]),
            "turns": page,
            "has_more": has_more,
            "source": entry["source"],
        }

    def get_tool_ref(
        self,
        raw_id: str,
        call_id: str,
        *,
        on_demand_ingest: Callable[[str], bool] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        sid = v2db.extract_session_id(raw_id)
        if not sid or not call_id:
            return None
        entry = self._load_or_refresh_entry(sid, on_demand_ingest=on_demand_ingest)
        if entry is None:
            return None
        for turn in reversed(entry["turns"]):
            for raw_tool in turn.get("_raw_tools") or []:
                if raw_tool.get("id") == call_id:
                    return entry["meta"], raw_tool
        return None

    def get_turn_by_subject(
        self,
        raw_id: str,
        subject: str,
        *,
        on_demand_ingest: Callable[[str], bool] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Locate one exact turn and serialize its own session and selected-copy metadata."""
        sid = v2db.extract_session_id(raw_id)
        if not sid or not subject:
            return None
        entry = self._load_or_refresh_entry(sid, on_demand_ingest=on_demand_ingest)
        if entry is None:
            return None
        meta = self._overlay_live_meta(sid, entry["meta"])
        for turn in reversed(entry["turns"]):
            if turn.get("subject") == subject:
                copy_kind = meta.get("copy") if entry["source"] == "room_turns" else "live" if entry["source"] == "v2" else None
                return meta, _public_turn(turn, session=meta, copy_kind=copy_kind)
        return None

    def get_managers(
        self,
        *,
        on_demand_managers: Callable[[], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Return bounded recent Managers strictly from Room (overlaying freshest Room kind='name' marks)."""
        with self._cache_lock:
            loaded = self._managers_loaded
            managers_copy = [dict(m) for m in self._recent_managers]
            sess_marks = dict(self._marks_snapshot.get("sessions") or {})
            rev = self._programs_rev

        available = loaded
        if not loaded and on_demand_managers is not None:
            ans = on_demand_managers()
            if isinstance(ans, dict) and ans.get("available"):
                available = True
                managers_copy = [dict(m) for m in (ans.get("managers") or [])]
                with self._cache_lock:
                    self._recent_managers = [dict(m) for m in managers_copy]
                    self._managers_loaded = True
                    sess_marks = dict(self._marks_snapshot.get("sessions") or {})
                    rev = self._programs_rev

        for m in managers_copy:
            sid = m.get("id")
            sm = sess_marks.get(sid) if isinstance(sid, str) else None
            if isinstance(sm, dict) and isinstance(sm.get("name"), str) and sm["name"].strip():
                m["display_name"] = sm["name"].strip()
            if isinstance(sm, dict) and sm.get("manager_session"):
                m["manager_session"] = sm["manager_session"]
        return {"ok": True, "available": available, "rev": rev, "managers": managers_copy}

    @staticmethod
    def _turn_preview(text: str) -> tuple[str, str]:
        """Return (head, tail) compact preview for a round row."""
        clean = str(text or "").strip()
        if len(clean) <= 360:
            return clean, ""
        return clean[:220].rstrip(), clean[-120:].lstrip()

    def _ensure_turn_items_loaded(self, on_demand_turn_items: Callable[[], dict[str, Any]] | None) -> dict[str, Any]:
        with self._cache_lock:
            snap = self._turn_items_snapshot
            loaded = bool(snap.get("available"))
        if loaded or on_demand_turn_items is None:
            return snap
        fresh = on_demand_turn_items()
        if isinstance(fresh, dict) and fresh.get("available"):
            with self._cache_lock:
                self._turn_items_snapshot = fresh
                self._rounds_rev += 1
            return fresh
        return snap

    def overlay_session_turn_notes(
        self,
        sid: str,
        session_marks: dict[str, Any],
        *,
        on_demand_turn_items: Callable[[], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Merge RAM-cached Room turn notes for one session into a read_session_marks payload (zero extra DB scan)."""
        if not isinstance(session_marks, dict) or not session_marks.get("ok"):
            return session_marks
        clean_sid = v2db.extract_session_id(sid) or sid
        if not clean_sid:
            return session_marks
        snap = self._ensure_turn_items_loaded(on_demand_turn_items)
        ti_items = snap.get("items") if isinstance(snap, dict) else None
        if not isinstance(ti_items, dict) or not ti_items:
            return session_marks
        prefix = f"turn:{clean_sid}@"
        turns = session_marks.setdefault("turns", {})
        for subj, ti in ti_items.items():
            if not isinstance(subj, str) or not subj.startswith(prefix):
                continue
            note_text = str(ti.get("note") or "")
            if not note_text.strip():
                continue
            entry = turns.setdefault(subj, {"read": None, "starred": False, "tags": []})
            entry["note"] = note_text
            entry["noted_at"] = ti.get("noted_at")
            entry["note_version"] = ti.get("note_version")
        return session_marks

    # @beacon[
    #   id=opc-v2@V2Reader.get_rounds,
    #   slice_labels=opc-v2,opc-v2-reader,opc-v2-rounds,
    #   kind=ast,
    #   comment=Unified V2 Rounds and Starred projection: both scopes serialize through _public_turn for the core-owned item_key; scope='all' lists Room starred, noted, and tagged turns with cleared-star metadata retention and Desk source stamps; scope='conversation' joins LRU turns with fresh Room session marks (no stale RAM resurrection), enforces Manager-only read/unread eligibility, and annotates Desk-stamped turns.,
    # ]
    def get_rounds(
        self,
        *,
        scope: str = "conversation",
        session_id: str | None = None,
        on_demand_ingest: Callable[[str], bool] | None = None,
        on_demand_room: Callable[..., dict[str, Any]] | None = None,
        on_demand_session_marks: Callable[[str], dict[str, Any]] | None = None,
        on_demand_turn_items: Callable[[], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Unified conversation/all rounds, both serialized through _public_turn with the core's item_key."""
        turn_items_snap = self._ensure_turn_items_loaded(on_demand_turn_items)
        with self._cache_lock:
            ti_items: dict[str, dict[str, Any]] = dict(turn_items_snap.get("items") or {})
            sess_marks_map: dict[str, dict[str, Any]] = dict(turn_items_snap.get("session_names") or {})
            sess_marks_map.update(self._marks_snapshot.get("sessions") or {})
            room_sess_map: dict[str, dict[str, Any]] = dict(self._room_sessions)
            tag_defs = list(turn_items_snap.get("tag_defs") or self._marks_snapshot.get("tag_defs") or [])
            since = turn_items_snap.get("round_reads_since")
            if since is None:
                since = self._marks_snapshot.get("round_reads_since")
            rounds_rev = self._rounds_rev

        if scope == "all":
            rows: list[dict[str, Any]] = []
            for subj, ti in ti_items.items():
                if not (ti.get("starred") or (ti.get("note") or "").strip() or ti.get("tags")):
                    continue
                sid = str(ti.get("session_id") or "")
                meta = ti.get("meta") if isinstance(ti.get("meta"), dict) else {}
                label = meta.get("label") if isinstance(meta.get("label"), dict) else {}
                sm = sess_marks_map.get(sid) if isinstance(sess_marks_map.get(sid), dict) else {}
                rs = room_sess_map.get(sid) if isinstance(room_sess_map.get(sid), dict) else {}
                sess_name = (
                    (sm.get("name") if isinstance(sm.get("name"), str) and sm["name"].strip() else None)
                    or (label.get("title") if isinstance(label.get("title"), str) and label["title"].strip() else None)
                    or (rs.get("title") if isinstance(rs.get("title"), str) and rs["title"].strip() else None)
                    or sid
                )
                prog = rs.get("program")
                if not prog and isinstance(label.get("program"), str) and len(label["program"]) == 6:
                    prog = f"[ap:{label['program']}]"
                rt = (
                    rs.get("runtime")
                    or meta.get("backend")
                    or ("opencode" if sid.startswith("ses_") else ("antigravity" if sid.startswith("agy-") else "claude"))
                )
                excerpt = str(meta.get("excerpt") or "")
                role = str(meta.get("role") or "assistant")
                seq = meta.get("seq")
                raw_time = meta.get("time")
                desk_source: str | None = None
                # Opportunistically fill excerpt/role/seq (and full Desk source when stamped) from already-loaded RAM LRU with zero DB I/O.
                if sid:
                    with self._cache_lock:
                        lru_entry = self._lru.get(sid)
                    if lru_entry is not None:
                        for t in lru_entry.get("turns") or []:
                            if t.get("subject") == subj:
                                full_t = str(t.get("text") or "")
                                if not excerpt:
                                    excerpt = full_t[:300]
                                if "[desk:DR-" in full_t or "From Desk-" in full_t:
                                    desk_source = full_t[:8000]
                                if seq is None:
                                    seq = t.get("seq")
                                if not meta.get("role"):
                                    role = str(t.get("role") or role)
                                if raw_time is None and t.get("ts"):
                                    raw_time = float(t["ts"]) / 1000.0
                                break
                ts_ms = int(float(raw_time) * 1000) if isinstance(raw_time, (int, float)) and raw_time > 0 else 0
                set_at = ti.get("set_at")
                noted_at = ti.get("noted_at")
                sort_ts = max(
                    float(noted_at) if isinstance(noted_at, (int, float)) else 0.0,
                    float(set_at) if isinstance(set_at, (int, float)) else 0.0,
                    float(raw_time) if isinstance(raw_time, (int, float)) else 0.0,
                )
                head, tail = self._turn_preview(excerpt)
                ms_num = sm.get("manager_session") or rs.get("manager_session")
                row_out: dict[str, Any] = {
                    "subject": subj,
                    "session_id": sid,
                    "session_name": sess_name,
                    "manager_session": ms_num,
                    "program": prog,
                    "runtime": rt,
                    "role": role,
                    "seq": seq,
                    "ts": ts_ms,
                    "excerpt": head,
                    "excerpt_tail": tail,
                    "read": None,
                    "starred": bool(ti.get("starred")),
                    "note": str(ti.get("note") or ""),
                    "noted_at": noted_at,
                    "note_version": ti.get("note_version"),
                    "tags": list(ti.get("tags") or []),
                    "set_at": set_at,
                    "_sort_ts": sort_ts,
                }
                if desk_source is not None:
                    row_out["desk_source"] = desk_source
                rows.append(_public_turn(row_out))
            rows.sort(key=lambda r: (-r["_sort_ts"], r["subject"]))
            for r in rows:
                r.pop("_sort_ts", None)
            return {
                "ok": True,
                "available": bool(turn_items_snap.get("available")),
                "scope": "all",
                "rev": rounds_rev,
                "round_reads_since": since,
                "tag_defs": tag_defs,
                "unread_count": 0,
                "items": rows,
            }

        # scope == "conversation"
        sid = v2db.extract_session_id(session_id or "") if session_id else None
        if not sid:
            return {
                "ok": True,
                "available": True,
                "scope": "conversation",
                "session_id": None,
                "session_name": None,
                "program": None,
                "rev": rounds_rev,
                "round_reads_since": since,
                "tag_defs": tag_defs,
                "unread_count": 0,
                "items": [],
            }

        self._ensure_room_enrichment(sid, on_demand_room, always_refresh=False)
        entry = self._load_or_refresh_entry(sid, on_demand_ingest=on_demand_ingest)
        smarks = on_demand_session_marks(sid) if on_demand_session_marks is not None else None
        smarks_ok = isinstance(smarks, dict) and bool(smarks.get("ok")) and bool(smarks.get("available"))
        if smarks_ok:
            if smarks.get("tag_defs"):
                tag_defs = list(smarks["tag_defs"])
            if "round_reads_since" in smarks and smarks["round_reads_since"] is not None:
                since = smarks["round_reads_since"]
        turn_marks = (smarks.get("turns") or {}) if smarks_ok else {}
        sess_mark_obj = (smarks.get("session") or {}) if smarks_ok else {}

        if entry is None:
            return {
                "ok": True,
                "available": True,
                "scope": "conversation",
                "session_id": sid,
                "session_name": sess_mark_obj.get("name") or sid,
                "program": (room_sess_map.get(sid) or {}).get("program"),
                "is_manager": is_manager_session(room_sess_map.get(sid), session_marks=sess_mark_obj),
                "rev": rounds_rev,
                "round_reads_since": since,
                "tag_defs": tag_defs,
                "unread_count": 0,
                "items": [],
            }

        meta = self._overlay_live_meta(sid, entry["meta"])
        is_mgr = is_manager_session(meta, session_marks=sess_mark_obj or meta.get("marks"))
        sess_name = sess_mark_obj.get("name") or meta.get("display_name") or meta.get("title") or sid
        prog = meta.get("program")
        rt = meta.get("runtime") or "claude"
        items_out: list[dict[str, Any]] = []
        unread_count = 0

        for turn in entry["turns"]:
            subj = turn.get("subject")
            role = str(turn.get("role") or "assistant")
            text = str(turn.get("text") or "")
            has_prose = bool(text.strip()) and role in ("user", "assistant")
            tm = turn_marks.get(subj) if (smarks_ok and subj) else None
            ti = ti_items.get(subj) if subj else None
            if smarks_ok:
                # Fresh Room.marks for this session is authoritative: never let stale RAM ti resurrect cleared stars/tags.
                starred = bool(tm.get("starred")) if isinstance(tm, dict) else False
                tags = list(tm.get("tags") or []) if isinstance(tm, dict) else []
            else:
                starred = bool(ti and ti.get("starred"))
                tags = list(ti.get("tags") or []) if ti else []
            note_text = str(ti.get("note") or "") if ti else ""
            if not has_prose and not starred and not note_text.strip() and not tags:
                continue
            ts_ms = int(turn.get("ts") or 0)
            # D1 strict rule: read dots and unread counts ONLY on canonical Manager sessions' assistant prose turns.
            is_prose_round = bool(is_mgr and role == "assistant" and text.strip() and subj)
            read_val: bool | None = None
            if is_prose_round:
                explicit_read = tm.get("read") if isinstance(tm, dict) else None
                if isinstance(explicit_read, bool):
                    read_val = explicit_read
                else:
                    time_s = float(ts_ms) / 1000.0
                    read_val = not (isinstance(since, (int, float)) and time_s >= float(since))
                if not read_val:
                    unread_count += 1
            head, tail = self._turn_preview(text)
            item_out: dict[str, Any] = {
                "subject": subj,
                "session_id": sid,
                "session_name": sess_name,
                "program": prog,
                "runtime": rt,
                "role": role,
                "seq": int(turn["seq"]),
                "ts": ts_ms,
                "excerpt": head,
                "excerpt_tail": tail,
                "read": read_val,
                "starred": starred,
                "note": note_text,
                "noted_at": ti.get("noted_at") if ti else None,
                "note_version": ti.get("note_version") if ti else None,
                "tags": tags,
                "set_at": ti.get("set_at") if ti else None,
            }
            if "[desk:DR-" in text or "From Desk-" in text:
                item_out["desk_source"] = text[:8000]
            items_out.append(_public_turn(item_out))

        return {
            "ok": True,
            "available": True,
            "scope": "conversation",
            "session_id": sid,
            "session_name": sess_name,
            "program": prog,
            "is_manager": is_mgr,
            "rev": f"{entry['rev']}:{rounds_rev}",
            "round_reads_since": since,
            "tag_defs": tag_defs,
            "unread_count": unread_count,
            "items": items_out,
        }
