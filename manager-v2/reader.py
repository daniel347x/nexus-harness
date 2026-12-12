"""Sole serialized reader for Manager App v2: single RO SQLite connection + 20-conversation RAM LRU + in-memory Room programs."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import zlib
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

import db as v2db
import marks_bridge

DEFAULT_HISTORY_DB = Path.home() / ".local/state/opencode-companion/history/archive.sqlite3"
DEFAULT_CACHE_MAX = 20
_ARCHIVE_BANNER_RE = re.compile(r"⚠️⚠️⚠️ ARCHIVED NODE(?::.*| · .*)?")
_STATUS_SORT_ORDER = {"running": 0, "waiting": 1, "paused": 2, "halted": 3, "done": 4, "UNKNOWN": 5}


def _is_program_archived_or_sealed(prog: dict[str, Any]) -> bool:
    if not isinstance(prog, dict):
        return False
    if str(prog.get("status") or "").lower() == "sealed":
        return True
    if prog.get("archived") is True:
        return True
    lc = prog.get("lifecycle")
    if isinstance(lc, dict) and (lc.get("sealed") or lc.get("sealed_at")):
        return True
    name = prog.get("name")
    if isinstance(name, str) and name:
        first_line = name.partition("\n")[0]
        if _ARCHIVE_BANNER_RE.fullmatch(first_line):
            return True
    return False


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


def _public_turn(turn: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in turn.items() if k != "_raw_tools"}


# @beacon[
#   id=opc-v2@V2Reader,
#   slice_labels=opc-v2,opc-v2-reader,
#   kind=ast,
#   comment=Sole serialized reader over v2.sqlite3 (one mode=ro connection guarded by one lock), bounded 20-conversation RAM LRU, and in-memory Room programs/context/marks snapshot (archived/sealed excluded; canonical Room status, turn_live, and program/session marks + tag_defs passed through without V2 derivation; turns stamped with canonical V1 subjects including deterministic Neon UUIDv5) refreshed via updater notify() or immediate mark writeback with zero reader polling threads.,
# ]
class V2Reader:
    def __init__(
        self,
        db_path: Path | str = v2db.DEFAULT_DB_PATH,
        *,
        cache_max: int = DEFAULT_CACHE_MAX,
        history_db_path: Path | str | None = DEFAULT_HISTORY_DB,
    ) -> None:
        self.db_path = Path(db_path)
        self.cache_max = max(1, int(cache_max))
        self.history_db_path = Path(history_db_path) if history_db_path is not None else None

        self._db_lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

        self._cache_lock = threading.Lock()
        self._cond = threading.Condition(self._cache_lock)
        self._lru: OrderedDict[str, dict[str, Any]] = OrderedDict()

        # In-memory Room programs & global marks snapshot (Room owns program/mark state; never stored in v2.sqlite3).
        self._programs_list: list[dict[str, Any]] = []
        self._room_sessions: dict[str, dict[str, Any]] = {}
        self._marks_snapshot: dict[str, Any] = {
            "available": False,
            "tag_defs": [],
            "round_reads_since": None,
            "programs": {},
            "sessions": {},
        }
        self._programs_rev: int = 0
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

    def notify(
        self,
        changed_seqs: dict[str, int] | set[str],
        *,
        programs_snapshot: list[dict[str, Any]] | None = None,
        room_sessions: dict[str, dict[str, Any]] | None = None,
        marks_snapshot: dict[str, Any] | None = None,
    ) -> None:
        """Called by V2Updater after a commit to mark cached conversations dirty and refresh RAM programs/marks."""
        seq_map = changed_seqs if isinstance(changed_seqs, dict) else {sid: 0 for sid in changed_seqs}
        with self._cond:
            for sid, min_seq in seq_map.items():
                entry = self._lru.get(sid)
                if entry is not None:
                    prev_dirty = entry.get("dirty_from_seq")
                    entry["dirty"] = True
                    entry["dirty_from_seq"] = min_seq if prev_dirty is None else min(prev_dirty, min_seq)
            if programs_snapshot is not None:
                self._programs_list = programs_snapshot
            if room_sessions is not None:
                self._room_sessions = room_sessions
            if marks_snapshot is not None:
                self._marks_snapshot = marks_snapshot
            if programs_snapshot is not None or room_sessions is not None or marks_snapshot is not None or seq_map:
                self._programs_rev += 1
                self._programs_payload_cache = None
            self._cond.notify_all()

    def set_marks_snapshot(self, marks_snapshot: dict[str, Any]) -> None:
        """Immediately update in-memory global marks snapshot after a V2 MarkStore write."""
        with self._cond:
            self._marks_snapshot = marks_snapshot
            self._programs_rev += 1
            self._programs_payload_cache = None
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

    def get_programs(self) -> dict[str, Any]:
        """Return programs list + per-program sessions + recent/freestanding sessions + marks directly from RAM snapshot."""
        with self._cache_lock:
            if self._programs_payload_cache is not None:
                return self._programs_payload_cache
            programs_copy = [dict(p) for p in self._programs_list]
            room_sess_copy = {k: dict(v) for k, v in self._room_sessions.items()}
            marks_snap = dict(self._marks_snapshot)
            rev = self._programs_rev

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
            if not h or _is_program_archived_or_sealed(p):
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
        payload = {
            "ok": True,
            "rev": rev,
            "programs": programs_out,
            "recent": freestanding[:150],
            "tag_defs": tag_defs,
            "round_reads_since": round_reads_since,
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
            if cached is not None:
                self._lru.move_to_end(sid)
                if not cached.get("dirty"):
                    return cached
                dirty_from = int(cached.get("dirty_from_seq") or 0)
                existing_turns = list(cached["turns"])
            else:
                dirty_from = 0
                existing_turns = []

        # Single serialized DB read.
        meta_row = None
        new_turn_rows: list[sqlite3.Row] = []
        if self.db_path.is_file():
            with self._db_lock:
                con = self._ro_conn()
                meta_row = con.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
                if meta_row is not None:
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
                        dirty_from = 0
                        existing_turns = []
                        new_turn_rows = con.execute(
                            "SELECT seq, native_turn_id, role, ts, text, thinking, thinking_z, tools_json, "
                            "model, input_tokens, output_tokens, cache_read_tokens "
                            "FROM turns WHERE session_id = ? ORDER BY seq ASC",
                            (sid,),
                        ).fetchall()

        if meta_row is None:
            # Optional read-only fallback to History archive if live native store is gone.
            return self._read_history_fallback(sid)

        meta = dict(meta_row)
        # Overlay freshest Room metadata from RAM if available.
        with self._cache_lock:
            rm = self._room_sessions.get(sid)
            if rm:
                for key in ("program", "role", "kind", "socket", "state", "title"):
                    if rm.get(key) and not meta.get(key):
                        meta[key] = rm[key]
                if rm.get("state"):
                    meta["state"] = rm["state"]

        # Merge incrementally fetched turns onto existing RAM turn list.
        rt = str(meta.get("runtime") or "")
        nat_id = meta.get("native_id")
        if dirty_from == 0 or not existing_turns:
            merged_turns = [_row_to_turn(r, session_id=sid, runtime=rt, native_id=nat_id) for r in new_turn_rows]
        else:
            prefix = [t for t in existing_turns if t["seq"] < dirty_from]
            merged_turns = prefix + [_row_to_turn(r, session_id=sid, runtime=rt, native_id=nat_id) for r in new_turn_rows]

        entry = {
            "meta": meta,
            "rev": int(meta["rev"]),
            "turns": merged_turns,
            "dirty": False,
            "dirty_from_seq": None,
            "source": "v2",
        }
        with self._cache_lock:
            self._lru[sid] = entry
            self._lru.move_to_end(sid)
            while len(self._lru) > self.cache_max:
                self._lru.popitem(last=False)
        return entry

    def _read_history_fallback(self, sid: str) -> dict[str, Any] | None:
        if self.history_db_path is None or not self.history_db_path.is_file():
            return None
        con: sqlite3.Connection | None = None
        try:
            con = sqlite3.connect(f"file:{self.history_db_path}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA busy_timeout=2000")
            srow = con.execute(
                "SELECT key, id, backend, title, program_core, role, socket, created_at, last_at, turns "
                "FROM sessions WHERE id = ? ORDER BY last_at DESC LIMIT 1",
                (sid,),
            ).fetchone()
            if srow is None:
                return None
            brow = con.execute("SELECT body FROM bodies WHERE key = ?", (srow["key"],)).fetchone()
            turns_out: list[dict[str, Any]] = []
            if brow is not None and brow["body"]:
                payload = json.loads(zlib.decompress(brow["body"]).decode("utf-8", errors="replace"))
                raw_turns = payload.get("turns") if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
                for idx, rt in enumerate(raw_turns or []):
                    if not isinstance(rt, dict):
                        continue
                    role = rt.get("role") if rt.get("role") in ("user", "assistant", "system") else "assistant"
                    tools_raw = rt.get("tools") or []
                    pub_tools = [
                        {
                            "id": str(t.get("id") or f"hist-{idx}-{ti}"),
                            "name": str(t.get("name") or "tool"),
                            "status": str(t.get("status") or "ok"),
                            "in_preview": str(t.get("preview") or ""),
                            "in_bytes": len(str(t.get("preview") or "")),
                            "out_preview": "",
                            "out_bytes": 0,
                            "has_ref": False,
                        }
                        for ti, t in enumerate(tools_raw)
                        if isinstance(t, dict)
                    ]
                    turns_out.append({
                        "seq": idx,
                        "native_turn_id": f"hist-{idx}",
                        "subject": None,
                        "role": role,
                        "ts": int(rt.get("ts") or rt.get("time") or srow["last_at"] or 0),
                        "text": str(rt.get("text") or ""),
                        "thinking": None,
                        "tools": pub_tools,
                        "_raw_tools": [],
                        "model": rt.get("model"),
                        "input_tokens": None,
                        "output_tokens": None,
                        "cache_read_tokens": None,
                    })
            meta = {
                "id": sid,
                "runtime": srow["backend"],
                "native_id": sid,
                "source_path": None,
                "program": f"[ap:{srow['program_core']}]" if srow["program_core"] else None,
                "role": srow["role"],
                "kind": "history",
                "socket": srow["socket"],
                "parent_id": None,
                "title": srow["title"] or sid,
                "state": "archived",
                "model": None,
                "created_at": int(srow["created_at"] or 0),
                "updated_at": int(srow["last_at"] or 0),
                "turn_count": len(turns_out),
                "rev": 1,
                "from_history_fallback": True,
            }
            return {"meta": meta, "rev": 1, "turns": turns_out, "dirty": False, "dirty_from_seq": None, "source": "history"}
        except (sqlite3.Error, zlib.error, ValueError, OSError):
            return None
        finally:
            if con is not None:
                con.close()

    def _session_context(self, sid: str) -> dict[str, Any] | None:
        with self._cache_lock:
            rm = self._room_sessions.get(sid)
            ctx = rm.get("context") if isinstance(rm, dict) else None
            return dict(ctx) if isinstance(ctx, dict) else None

    def _overlay_live_meta(self, sid: str, base_meta: dict[str, Any]) -> dict[str, Any]:
        meta = dict(base_meta)
        with self._cache_lock:
            rm = self._room_sessions.get(sid)
            if isinstance(rm, dict):
                for key in ("program", "role", "kind", "socket", "title"):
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
            meta["display_name"] = meta["marks"]["name"] or meta.get("title") or sid
        return meta

    def get_session(
        self,
        raw_id: str,
        *,
        on_demand_ingest: Callable[[str], bool] | None = None,
    ) -> dict[str, Any] | None:
        sid = v2db.extract_session_id(raw_id)
        if not sid:
            return None
        entry = self._load_or_refresh_entry(sid, on_demand_ingest=on_demand_ingest)
        if entry is None:
            return None
        meta = self._overlay_live_meta(sid, entry["meta"])
        return {"ok": True, "session": meta, "context": meta.get("context"), "rev": entry["rev"], "turn_count": len(entry["turns"]), "source": entry["source"]}

    def get_turns(
        self,
        raw_id: str,
        *,
        after_seq: int = -1,
        rev: int = 0,
        limit: int = 500,
        wait_s: float = 0.0,
        on_demand_ingest: Callable[[str], bool] | None = None,
    ) -> dict[str, Any] | None:
        sid = v2db.extract_session_id(raw_id)
        if not sid:
            return None
        entry = self._load_or_refresh_entry(sid, on_demand_ingest=on_demand_ingest)
        if entry is None:
            return None

        # Fast-path: client already holds current revision and tail seq; optionally wait briefly for notify().
        last_seq = entry["turns"][-1]["seq"] if entry["turns"] else -1
        if rev > 0 and entry["rev"] == rev and after_seq >= last_seq:
            if wait_s > 0 and entry["source"] == "v2":
                capped = min(float(wait_s), 15.0)
                with self._cond:
                    cached = self._lru.get(sid)
                    if cached is not None and not cached.get("dirty") and cached["rev"] == rev:
                        self._cond.wait(timeout=capped)
                entry = self._load_or_refresh_entry(sid)
                if entry is None:
                    return None
                last_seq = entry["turns"][-1]["seq"] if entry["turns"] else -1
            if entry["rev"] == rev and after_seq >= last_seq:
                return {
                    "ok": True,
                    "changed": False,
                    "session_id": sid,
                    "context": self._session_context(sid),
                    "rev": entry["rev"],
                    "turn_count": len(entry["turns"]),
                    "turns": [],
                    "has_more": False,
                }

        # When rev advanced while after_seq is already near tail, include the last few turns so in-place settlements
        # (streaming assistant text or newly attached tool_result previews) update cleanly on the client!
        effective_after = after_seq
        if rev > 0 and entry["rev"] != rev and after_seq >= 0:
            effective_after = max(-1, after_seq - 6)

        limit = max(1, min(int(limit), 2000))
        sliced = [t for t in entry["turns"] if t["seq"] > effective_after]
        has_more = len(sliced) > limit
        page = [_public_turn(t) for t in sliced[:limit]]
        meta = self._overlay_live_meta(sid, entry["meta"])
        return {
            "ok": True,
            "changed": True,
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
        """Locate one turn and its live session metadata by canonical V1 turn subject."""
        sid = v2db.extract_session_id(raw_id)
        if not sid or not subject:
            return None
        entry = self._load_or_refresh_entry(sid, on_demand_ingest=on_demand_ingest)
        if entry is None:
            return None
        meta = self._overlay_live_meta(sid, entry["meta"])
        for turn in reversed(entry["turns"]):
            if turn.get("subject") == subject:
                return meta, _public_turn(turn)
        return None
