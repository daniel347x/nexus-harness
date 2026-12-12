"""V2 marks bridge: read strictly through Room (marks, mark_revisions, notes), write through engine.mark.MarkStore, exact V1 subjects, 0 idle FDs."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sys
import time
import uuid
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from engine.mark import (  # noqa: E402
    TAG_COLORS,
    TAG_NAME_MAX,
    MarkAddressError,
    MarkConflictError,
    MarkMigrationPendingError,
    MarkNotFoundError,
    MarkStore,
    addresses,
)
from engine.room import Room  # noqa: E402
from engine.store import default_path as _engine_default_path  # noqa: E402

USE_DEFAULT_ENGINE_DB: Any = object()
NAME_LIMIT = 80
EXCERPT_LIMIT = 200
BATCH_READ_LIMIT = 2000
_PART_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_TAG_ID_RE = re.compile(r"^[a-z0-9]{4,24}$")
_CORE_RE = re.compile(r"^(?:\[ap:)?([A-Z0-9]{3,16})\]?$")
_STEP_RE = re.compile(r"^step-(\d+)$")
_SYNTHETIC_TURN_PREFIXES = ("hist-", "btrd-", "u-", "a-", "s-")
_GLOBAL_REV_KINDS = (
    "stars",
    "item-favorites",
    "turn",
    "showcase",
    "bookmarks",
    "item-tags",
    "session-names",
    "round-reads",
)
_LEGITIMATE_MANAGER_STATES = frozenset(("starting", "open", "closed"))
_TAG_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"


def default_engine_db_path() -> Path:
    """Resolve the live engine store path dynamically through engine.store.default_path()."""
    return _engine_default_path()


def resolve_engine_db_path(engine_db_path: Path | str | None | Any = USE_DEFAULT_ENGINE_DB) -> Path | None:
    """Return None when disabled, an explicit Path override, or engine.store.default_path()."""
    if engine_db_path is USE_DEFAULT_ENGINE_DB:
        return _engine_default_path()
    if engine_db_path is None:
        return None
    return Path(engine_db_path)


def _open_room_for_path(engine_db_path: Path | str | None | Any) -> Room | None:
    """Open read-only Room via engine.store.default_path() (or explicit override) when present, else None."""
    resolved = resolve_engine_db_path(engine_db_path)
    if resolved is None or not resolved.is_file():
        return None
    return Room.open(None if engine_db_path is USE_DEFAULT_ENGINE_DB else resolved)


class MarkBridgeError(Exception):
    """Structured HTTP error returned by V2 mark endpoints."""

    def __init__(self, code: int, status: str, message: str) -> None:
        super().__init__(message)
        self.code = int(code)
        self.status = status


# --------------------------------------------------------------------------- Canonical V1 subject builders

# @beacon[
#   id=opc-v2@agy_row_uuid,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=Computes V1's exact deterministic Antigravity/Neon stored-row UUIDv5 from (host_sid, native_brain_id, step_index) matching scripts/claude_headless/agy_reads.py:766 with zero host.sqlite3 or rows.sqlite3 reads.,
# ]
def agy_row_uuid(host_sid: str, native_brain_id: str, step_index: int) -> str | None:
    """Return V1's exact Antigravity stored row UUIDv5 for (agy-<host>, brain_uuid, step_index)."""
    if not isinstance(host_sid, str) or not host_sid.startswith("agy-") or host_sid.startswith("agy-native:"):
        return None
    if not isinstance(native_brain_id, str) or not native_brain_id:
        return None
    if isinstance(step_index, bool) or not isinstance(step_index, int) or step_index < 0:
        return None
    try:
        ns = uuid.UUID(host_sid[4:])
        native_norm = str(uuid.UUID(native_brain_id))
    except ValueError:
        return None
    canonical_payload = json.dumps([native_norm, step_index], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return str(uuid.uuid5(ns, canonical_payload))


# @beacon[
#   id=opc-v2@turn_subject,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=Builds V1's exact canonical turn:<sid>@<message> mark subject for Claude, OpenCode, and Antigravity/Neon turns (using deterministic UUIDv5 on Neon with zero host.sqlite3 reads); returns None when no canonical V1 subject exists.,
# ]
def turn_subject(session_id: str, runtime: str, native_id: str | None, native_turn_id: str | None) -> str | None:
    """Build V1's exact canonical turn:<sid>@<message> subject, or None if the turn cannot be canonically keyed."""
    if not isinstance(session_id, str) or not isinstance(native_turn_id, str) or not native_turn_id:
        return None
    if native_turn_id.startswith(_SYNTHETIC_TURN_PREFIXES):
        return None
    if runtime == "antigravity" or session_id.startswith("agy-"):
        if session_id.startswith("agy-native:") or not session_id.startswith("agy-"):
            return None
        m = _STEP_RE.fullmatch(native_turn_id)
        if m:
            row_uuid = agy_row_uuid(session_id, native_id or "", int(m.group(1)))
            if not row_uuid:
                return None
            cand = f"turn:{session_id}@{row_uuid}"
        elif _PART_RE.fullmatch(native_turn_id):
            cand = f"turn:{session_id}@{native_turn_id}"
        else:
            return None
    elif runtime == "claude" or session_id.startswith("cc-"):
        if not session_id.startswith("cc-") or not _PART_RE.fullmatch(native_turn_id):
            return None
        cand = f"turn:{session_id}@{native_turn_id}"
    elif runtime == "opencode" or session_id.startswith("ses_"):
        if not session_id.startswith("ses_") or not _PART_RE.fullmatch(native_turn_id):
            return None
        cand = f"turn:{session_id}@{native_turn_id}"
    else:
        return None
    try:
        return addresses.validate_subject(cand)
    except MarkAddressError:
        return None


def program_subject(handle: str) -> str:
    raw = str(handle or "").strip()
    if raw.startswith("program:"):
        raw = raw[len("program:"):]
    m = _CORE_RE.fullmatch(raw)
    if not m:
        raise MarkBridgeError(400, "schema", f"invalid program handle: {handle!r}")
    return addresses.validate_subject(f"program:[ap:{m.group(1)}]")


def session_subject(sid: str) -> str:
    raw = str(sid or "").strip()
    if not raw.startswith("session:"):
        raw = "session:" + raw
    try:
        return addresses.validate_subject(raw)
    except MarkAddressError as exc:
        raise MarkBridgeError(400, "schema", str(exc)) from None


def _valid_display_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.strip()
    if not name or len(name) > NAME_LIMIT or any(ord(c) < 32 or ord(c) == 127 for c in name):
        return None
    return name


def _valid_tag_name(value: Any) -> str:
    name = " ".join(value.split()) if isinstance(value, str) else ""
    if not name or len(name) > TAG_NAME_MAX or not name.isprintable():
        raise MarkBridgeError(400, "schema", f"a tag name is 1 to {TAG_NAME_MAX} printable characters on one line")
    return name


# --------------------------------------------------------------------------- Read via Room only (0 idle FDs)

def _room_answer_items(ans: Any, what: str) -> list[dict[str, Any]]:
    """Validate one Room answer envelope and return its items; Room failures never fall back to MarkStore."""
    if not isinstance(ans, dict) or not ans.get("ok"):
        err = ans.get("error") if isinstance(ans, dict) else None
        code = err.get("code") if isinstance(err, dict) else "read_error"
        msg = err.get("message") if isinstance(err, dict) else f"{what} failed"
        if code == "mark_migration_pending":
            raise MarkMigrationPendingError(str(msg))
        raise MarkBridgeError(502, str(code or "read_error"), str(msg or f"{what} failed"))
    return list(ans.get("items") or [])


def _room_mark(
    room: Room,
    subject: str,
    kind: str,
    *,
    value: str = "",
    include_cleared: bool = False,
) -> dict[str, Any] | None:
    """One mark row (the active one unless include_cleared) read strictly through Room.marks."""
    cursor: str | None = None
    while True:
        ans = room.marks(kind=kind, subject=subject, include_cleared=include_cleared, limit=500, cursor=cursor)
        for item in _room_answer_items(ans, "Room.marks"):
            if kind == "tag" and str(item.get("value") or "") != value:
                continue
            return item
        if not ans.get("has_more") or not ans.get("next_cursor"):
            return None
        cursor = ans["next_cursor"]


def _room_tag_defs(room: Room, *, include_cleared: bool = False) -> list[dict[str, Any]]:
    """Shared tag definitions (live only unless include_cleared) read strictly through Room.marks(include_tag_defs=True)."""
    ans = room.marks(include_tag_defs=True, include_cleared=include_cleared, limit=1)
    _room_answer_items(ans, "Room.marks")
    data = ans.get("data") if isinstance(ans, dict) else None
    raw = data.get("tag_defs") if isinstance(data, dict) else None
    return [d for d in raw or [] if isinstance(d, dict) and d.get("tag_id")]


def _mark_revisions(room: Room, kinds: tuple[str, ...]) -> tuple[float | None, dict[str, int]] | None:
    """Read round_reads_since and revision counters strictly through Room.mark_revisions (no MarkStore reads)."""
    try:
        ans = room.mark_revisions(kinds=list(kinds))
    except Exception:  # noqa: BLE001
        return None
    data = ans.get("data") if isinstance(ans, dict) and ans.get("ok") else None
    if not isinstance(data, dict):
        return None
    raw_since = data.get("round_reads_since")
    try:
        since = float(raw_since) if raw_since not in (None, "") else None
    except (TypeError, ValueError):
        since = None
    revisions: dict[str, int] = {}
    raw_revs = data.get("revisions")
    if isinstance(raw_revs, dict):
        for kind, val in raw_revs.items():
            try:
                revisions[str(kind)] = int(val)
            except (TypeError, ValueError):
                revisions[str(kind)] = 0
    return since, revisions


def read_marks_witness(room: Room) -> tuple[tuple[str, str], ...]:
    """Cheap (~0.05 ms) read-only revision witness for global non-turn marks on an already-open Room."""
    got = _mark_revisions(room, _GLOBAL_REV_KINDS)
    if got is None:
        return ()
    since, revisions = got
    return (
        ("round_reads_since", "" if since is None else str(since)),
        *tuple((f"rev:{k}", str(revisions.get(k, 0))) for k in _GLOBAL_REV_KINDS),
    )


def _read_round_reads_since(room: Room) -> float | None:
    got = _mark_revisions(room, ("round-reads",))
    return None if got is None else got[0]


def _drain_room_marks(
    room: Room,
    *,
    kind: str | None = None,
    subject_prefix: str | None = None,
    subject: str | None = None,
    include_tag_defs: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Page Room.marks() to completion without keeping any store handle open past the caller's finally."""
    items: list[dict[str, Any]] = []
    tag_defs: list[dict[str, Any]] = []
    cursor: str | None = None
    first = True
    while True:
        ans = room.marks(
            kind=kind,
            subject_prefix=subject_prefix,
            subject=subject,
            include_tag_defs=(include_tag_defs and first),
            limit=500,
            cursor=cursor,
        )
        if not isinstance(ans, dict) or not ans.get("ok"):
            err = ans.get("error") if isinstance(ans, dict) else None
            code = err.get("code") if isinstance(err, dict) else "read_error"
            msg = err.get("message") if isinstance(err, dict) else "Room.marks failed"
            if code == "mark_migration_pending":
                raise MarkMigrationPendingError(msg)
            raise MarkBridgeError(502, str(code or "read_error"), str(msg or "Room.marks failed"))
        if first and include_tag_defs:
            raw_defs = (ans.get("data") or {}).get("tag_defs") or []
            tag_defs = sorted(
                (
                    {
                        "tag_id": str(d["tag_id"]),
                        "name": str(d["name"]),
                        "color": str(d["color"]),
                        "created_at": float(d.get("created_at") or 0.0),
                    }
                    for d in raw_defs
                    if isinstance(d, dict) and d.get("tag_id")
                ),
                key=lambda d: (d["created_at"], d["tag_id"]),
            )
        first = False
        items.extend(ans.get("items") or [])
        if not ans.get("has_more") or not ans.get("next_cursor"):
            break
        cursor = ans["next_cursor"]
    return items, tag_defs


def _drain_room_notes(
    room: Room,
    *,
    subject_kind: str | None = None,
    state: str = "live",
    include_empty: bool = False,
) -> list[dict[str, Any]]:
    """Page Room.notes() to completion without keeping any store handle open past the caller's finally."""
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        ans = room.notes(
            subject_kind=subject_kind,
            state=state,
            include_empty=include_empty,
            include_parts=False,
            limit=500,
            cursor=cursor,
        )
        if not isinstance(ans, dict) or not ans.get("ok"):
            err = ans.get("error") if isinstance(ans, dict) else None
            code = err.get("code") if isinstance(err, dict) else "read_error"
            msg = err.get("message") if isinstance(err, dict) else "Room.notes failed"
            if code == "mark_migration_pending":
                raise MarkMigrationPendingError(msg)
            raise MarkBridgeError(502, str(code or "read_error"), str(msg or "Room.notes failed"))
        items.extend(ans.get("items") or [])
        if not ans.get("has_more") or not ans.get("next_cursor"):
            break
        cursor = ans["next_cursor"]
    return items


def _empty_program_marks() -> dict[str, Any]:
    return {"starred": False, "keep": False, "pinned": False, "bookmarked": False, "tags": []}


def _empty_session_marks() -> dict[str, Any]:
    return {"starred": False, "pinned": False, "name": None, "manager_session": None, "tags": []}


def _fold_session_rows(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        subj = str(row.get("subject") or "")
        if not subj.startswith("session:"):
            continue
        sid = subj[len("session:"):]
        entry = out.setdefault(sid, _empty_session_marks())
        kind = row.get("kind")
        if kind == "star":
            entry["starred"] = True
        elif kind == "showcase":
            entry["pinned"] = True
        elif kind == "name":
            val = row.get("value")
            if isinstance(val, str) and val.strip():
                entry["name"] = val.strip()
            meta = row.get("meta")
            if isinstance(meta, dict) and meta.get("manager_session"):
                entry["manager_session"] = str(meta["manager_session"])
        elif kind == "tag":
            tid = str(row.get("value") or "")
            if tid and tid not in entry["tags"]:
                entry["tags"].append(tid)
    return out


# @beacon[
#   id=opc-v2@read_global_marks,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=Reads program and session marks (including kind=name), shared tag definitions, and round_reads_since strictly through Room.marks and Room.mark_revisions via engine.store.default_path() (always closing Room in finally for 0 idle engine store FDs).,
# ]
def read_global_marks(engine_db_path: Path | str | None | Any = USE_DEFAULT_ENGINE_DB, *, room: Room | None = None) -> dict[str, Any]:
    """Read all active program/session marks + tag definitions + round_reads_since through Room (marks and mark_revisions)."""
    own_room = room is None
    if own_room:
        room = _open_room_for_path(engine_db_path)
        if room is None:
            return {
                "available": False,
                "tag_defs": [],
                "round_reads_since": None,
                "programs": {},
                "sessions": {},
                "witness": (),
            }
    assert room is not None
    try:
        prog_rows, tag_defs = _drain_room_marks(room, subject_prefix="program:", include_tag_defs=True)
        sess_rows, _ = _drain_room_marks(room, subject_prefix="session:")
        since = _read_round_reads_since(room)
        witness = read_marks_witness(room)
    except MarkMigrationPendingError:
        return {
            "available": False,
            "tag_defs": [],
            "round_reads_since": None,
            "programs": {},
            "sessions": {},
            "witness": (),
        }
    finally:
        if own_room:
            try:
                room.store.close()
            except Exception:  # noqa: BLE001
                pass

    valid_tag_ids = {d["tag_id"] for d in tag_defs}
    programs: dict[str, dict[str, Any]] = {}
    for row in prog_rows:
        subj = str(row.get("subject") or "")
        if not subj.startswith("program:"):
            continue
        handle = subj[len("program:"):]
        entry = programs.setdefault(handle, _empty_program_marks())
        kind = row.get("kind")
        if kind == "star":
            entry["starred"] = True
        elif kind == "keep":
            entry["keep"] = True
        elif kind == "showcase":
            entry["pinned"] = True
        elif kind == "bookmark":
            entry["bookmarked"] = True
        elif kind == "tag":
            tid = str(row.get("value") or "")
            if tid and (not valid_tag_ids or tid in valid_tag_ids) and tid not in entry["tags"]:
                entry["tags"].append(tid)

    sessions = _fold_session_rows(sess_rows)
    for entry in sessions.values():
        if valid_tag_ids:
            entry["tags"] = [t for t in entry["tags"] if t in valid_tag_ids]

    return {
        "available": True,
        "tag_defs": tag_defs,
        "round_reads_since": since,
        "programs": programs,
        "sessions": sessions,
        "witness": witness,
    }


# @beacon[
#   id=opc-v2@read_session_marks,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=Reads one conversation's turn marks (read/unread, stars, tags), Room.marks(kind="name", subject="session:<sid>") conversation name, other session marks (star, pin, tags), shared tag definitions, and round_reads_since strictly through Room.marks and Room.mark_revisions and closes Room in finally (0 idle engine store FDs).,
# ]
def read_session_marks(engine_db_path: Path | str | None | Any, sid: str) -> dict[str, Any]:
    """Read turn marks + session marks (name strictly via Room.marks(kind='name', subject='session:<sid>')) through Room."""
    try:
        sess_subj = session_subject(sid)
    except MarkBridgeError:
        return {
            "ok": True,
            "available": False,
            "session_id": sid,
            "round_reads_since": None,
            "tag_defs": [],
            "session": _empty_session_marks(),
            "turns": {},
        }
    clean_sid = sess_subj[len("session:"):]
    room = _open_room_for_path(engine_db_path)
    if room is None:
        return {
            "ok": True,
            "available": False,
            "session_id": clean_sid,
            "round_reads_since": None,
            "tag_defs": [],
            "session": _empty_session_marks(),
            "turns": {},
        }
    try:
        turn_rows, tag_defs = _drain_room_marks(room, subject_prefix=f"turn:{clean_sid}@", include_tag_defs=True)
        name_rows, _ = _drain_room_marks(room, kind="name", subject=sess_subj)
        sess_rows, _ = _drain_room_marks(room, subject=sess_subj)
        since = _read_round_reads_since(room)
    except MarkMigrationPendingError:
        return {
            "ok": True,
            "available": False,
            "session_id": clean_sid,
            "round_reads_since": None,
            "tag_defs": [],
            "session": _empty_session_marks(),
            "turns": {},
        }
    finally:
        try:
            room.store.close()
        except Exception:  # noqa: BLE001
            pass

    valid_tag_ids = {d["tag_id"] for d in tag_defs}
    turns: dict[str, dict[str, Any]] = {}
    for row in turn_rows:
        subj = str(row.get("subject") or "")
        entry = turns.setdefault(subj, {"read": None, "starred": False, "tags": []})
        kind = row.get("kind")
        if kind == "read":
            entry["read"] = row.get("value") == "1"
        elif kind == "star":
            entry["starred"] = True
        elif kind == "tag":
            tid = str(row.get("value") or "")
            if tid and (not valid_tag_ids or tid in valid_tag_ids) and tid not in entry["tags"]:
                entry["tags"].append(tid)

    sess_map = _fold_session_rows([r for r in sess_rows if r.get("kind") != "name"] + name_rows)
    sess_entry = sess_map.get(clean_sid) or _empty_session_marks()
    if valid_tag_ids:
        sess_entry["tags"] = [t for t in sess_entry["tags"] if t in valid_tag_ids]

    return {
        "ok": True,
        "available": True,
        "session_id": clean_sid,
        "round_reads_since": since,
        "tag_defs": tag_defs,
        "session": sess_entry,
        "turns": turns,
    }


# @beacon[
#   id=opc-v2@read_session_room_info,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=On-demand single-session Room lookup for direct /api/v2/sessions/<id> or cold/older opens: calls Room.session(sid, index_only=True) for canonical context (occupancy_tokens, window_tokens, measured_at, model, planning_reference) and Room.marks(kind="name", subject="session:<sid>") (plus other session marks) strictly through Room and closes Room immediately in finally for 0 idle engine store FDs.,
# ]
def read_session_room_info(
    engine_db_path: Path | str | None | Any,
    sid: str,
    *,
    include_session: bool = True,
    include_marks: bool = True,
) -> dict[str, Any]:
    """Read one session's Room.session(sid, index_only=True) data/context and Room.marks(kind='name', subject='session:<sid>')."""
    try:
        sess_subj = session_subject(sid)
    except MarkBridgeError:
        return {"available": False, "session": None, "marks": None}
    clean_sid = sess_subj[len("session:"):]
    room = _open_room_for_path(engine_db_path)
    if room is None:
        return {"available": False, "session": None, "marks": None}

    session_data: dict[str, Any] | None = None
    sess_marks: dict[str, Any] | None = None
    try:
        if include_session:
            try:
                ans = room.session(clean_sid, index_only=True)
                cov = ans.get("coverage") if isinstance(ans, dict) else None
                indexed = not (isinstance(cov, dict) and cov.get("index") == "not_indexed")
                data = ans.get("data") if isinstance(ans, dict) else None
                if indexed and isinstance(data, dict) and data.get("id") == clean_sid:
                    session_data = data
            except Exception:  # noqa: BLE001
                session_data = None
        if include_marks:
            try:
                name_rows, _ = _drain_room_marks(room, kind="name", subject=sess_subj)
                sess_rows, _ = _drain_room_marks(room, subject=sess_subj)
                sess_map = _fold_session_rows([r for r in sess_rows if r.get("kind") != "name"] + name_rows)
                sess_marks = sess_map.get(clean_sid) or _empty_session_marks()
            except (MarkMigrationPendingError, MarkBridgeError):
                sess_marks = None
    finally:
        try:
            room.store.close()
        except Exception:  # noqa: BLE001
            pass

    return {"available": True, "session": session_data, "marks": sess_marks}


# @beacon[
#   id=opc-v2@read_recent_managers,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=Reads legitimate recent Managers strictly through Room tenures, sessions and name marks; only the open root tenure is primary, session-backed sub-sessions retain their own tenure fields without replacing root fields, and conversation-less sub-sessions are skipped. Closes owned Room in finally for 0 idle FDs.,
# ]
def read_recent_managers(
    engine_db_path: Path | str | None | Any = USE_DEFAULT_ENGINE_DB,
    *,
    room: Room | None = None,
    session_names: dict[str, dict[str, Any]] | None = None,
    limit: int = 12,
) -> dict[str, Any]:
    """Read legitimate recent Managers through Room, prioritizing only the open root primary tenure."""
    cap = max(1, min(int(limit), 30))
    own_room = room is None
    if own_room:
        room = _open_room_for_path(engine_db_path)
        if room is None:
            return {"available": False, "managers": []}
    assert room is not None
    try:
        ten_ans = room.tenures("primary", limit=max(cap, 12))
        ten_items = list((ten_ans.get("items") or []) if isinstance(ten_ans, dict) and ten_ans.get("ok") else [])
        sess_ans = room.sessions(kind="manager", limit=max(cap * 2, 20))
        sess_items = list((sess_ans.get("items") or []) if isinstance(sess_ans, dict) and sess_ans.get("ok") else [])
        names_map = session_names
        if names_map is None:
            try:
                name_rows, _ = _drain_room_marks(room, kind="name", subject_prefix="session:")
                names_map = _fold_session_rows(name_rows)
            except (MarkMigrationPendingError, MarkBridgeError):
                names_map = {}
    except Exception:  # noqa: BLE001
        return {"available": False, "managers": []}
    finally:
        if own_room:
            try:
                room.store.close()
            except Exception:  # noqa: BLE001
                pass

    by_sid: dict[str, dict[str, Any]] = {}
    for row in sess_items:
        sid = row.get("id")
        if not isinstance(sid, str) or not sid:
            continue
        state = str(row.get("state") or "unknown")
        if state not in _LEGITIMATE_MANAGER_STATES:
            continue
        rec = row.get("recency") or row.get("state_at") or row.get("created") or 0
        rec_s = float(rec) / 1000.0 if isinstance(rec, (int, float)) and rec > 1e11 else (float(rec) if isinstance(rec, (int, float)) else 0.0)
        by_sid[sid] = {
            "id": sid,
            "runtime": str(row.get("backend") or ("opencode" if sid.startswith("ses_") else ("antigravity" if sid.startswith("agy-") else "claude"))),
            "state": state,
            "phase": row.get("phase"),
            "turn_live": bool(row.get("turn_live")),
            "is_primary": False,
            "tenure_state": None,
            "tenure_number": None,
            "tenure_title": None,
            "title": row.get("title"),
            "recency": rec_s,
            "started_at": None,
            "ended_at": None,
        }

    for trow in ten_items:
        sid = trow.get("session")
        if not isinstance(sid, str) or not sid:
            continue
        state = str(trow.get("state") or "unknown")
        if state not in _LEGITIMATE_MANAGER_STATES:
            by_sid.pop(sid, None)
            continue
        started = float(trow["started_at"]) if isinstance(trow.get("started_at"), (int, float)) else 0.0
        ended = float(trow["ended_at"]) if isinstance(trow.get("ended_at"), (int, float)) else None
        is_primary = str(trow.get("tenure_state") or "") == "open" and (trow.get("sub_ordinal") or "") == ""
        entry = by_sid.get(sid)
        if entry is None:
            entry = {
                "id": sid,
                "runtime": str(trow.get("backend") or ("opencode" if sid.startswith("ses_") else ("antigravity" if sid.startswith("agy-") else "claude"))),
                "state": state,
                "phase": trow.get("phase"),
                "turn_live": False,
                "is_primary": is_primary,
                "tenure_state": trow.get("tenure_state"),
                "tenure_number": trow.get("number"),
                "tenure_title": trow.get("title"),
                "title": trow.get("title"),
                "recency": started,
                "started_at": started or None,
                "ended_at": ended,
            }
            by_sid[sid] = entry
        else:
            entry["is_primary"] = entry["is_primary"] or is_primary
            if entry["tenure_number"] is None or is_primary:
                entry["tenure_state"] = trow.get("tenure_state")
                entry["tenure_number"] = trow.get("number")
                entry["tenure_title"] = trow.get("title")
                entry["started_at"] = started or entry.get("started_at")
                entry["ended_at"] = ended
            if started > (entry.get("recency") or 0):
                entry["recency"] = started

    managers: list[dict[str, Any]] = []
    for sid, entry in by_sid.items():
        nm = (names_map or {}).get(sid) if isinstance(names_map, dict) else None
        mark_name = nm.get("name") if isinstance(nm, dict) and isinstance(nm.get("name"), str) and nm["name"].strip() else None
        ms_num = nm.get("manager_session") if isinstance(nm, dict) else None
        entry["display_name"] = mark_name or entry.get("tenure_title") or entry.get("title") or sid
        entry["manager_session"] = ms_num
        managers.append(entry)

    managers.sort(
        key=lambda m: (
            not bool(m.get("is_primary")),
            m.get("state") not in ("starting", "open"),
            -(float(m.get("recency") or 0.0)),
            str(m.get("id") or ""),
        )
    )
    return {"available": True, "managers": managers[:cap]}


# @beacon[
#   id=opc-v2@read_turn_items,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=Reads all active turn stars, turn tags, and live non-empty turn notes strictly through Room.marks, Room.notes and Room.mark_revisions via engine.store.default_path() (closing Room in finally for 0 idle FDs) to power V2's unified Rounds and Starred pane.,
# ]
def read_turn_items(
    engine_db_path: Path | str | None | Any = USE_DEFAULT_ENGINE_DB,
    *,
    room: Room | None = None,
    session_names: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Read starred, noted, and tagged turn items across all conversations strictly through Room."""
    own_room = room is None
    if own_room:
        room = _open_room_for_path(engine_db_path)
        if room is None:
            return {
                "available": False,
                "tag_defs": [],
                "round_reads_since": None,
                "session_names": {},
                "items": {},
                "witness": (),
            }
    assert room is not None
    try:
        star_rows, tag_defs = _drain_room_marks(room, kind="star", subject_prefix="turn:", include_tag_defs=True)
        tag_rows, _ = _drain_room_marks(room, kind="tag", subject_prefix="turn:")
        note_rows = _drain_room_notes(room, subject_kind="turn", state="live", include_empty=False)
        names_map = session_names
        if names_map is None:
            name_rows, _ = _drain_room_marks(room, kind="name", subject_prefix="session:")
            names_map = _fold_session_rows(name_rows)
        since = _read_round_reads_since(room)
        witness = read_marks_witness(room)
    except MarkMigrationPendingError:
        return {
            "available": False,
            "tag_defs": [],
            "round_reads_since": None,
            "session_names": {},
            "items": {},
            "witness": (),
        }
    finally:
        if own_room:
            try:
                room.store.close()
            except Exception:  # noqa: BLE001
                pass

    valid_tag_ids = {d["tag_id"] for d in tag_defs}
    items: dict[str, dict[str, Any]] = {}

    def ensure_item(subj: str) -> dict[str, Any] | None:
        if not subj.startswith("turn:") or "@" not in subj:
            return None
        sid = subj[len("turn:"):].partition("@")[0]
        if not sid:
            return None
        return items.setdefault(
            subj,
            {
                "subject": subj,
                "session_id": sid,
                "starred": False,
                "set_at": None,
                "meta": {},
                "note": "",
                "noted_at": None,
                "note_version": None,
                "tags": [],
            },
        )

    for row in star_rows:
        entry = ensure_item(str(row.get("subject") or ""))
        if entry is None:
            continue
        entry["starred"] = True
        if isinstance(row.get("set_at"), (int, float)):
            entry["set_at"] = float(row["set_at"])
        meta = row.get("meta")
        if isinstance(meta, dict):
            entry["meta"] = {
                "role": meta.get("role"),
                "time": meta.get("time"),
                "excerpt": meta.get("excerpt") or "",
                "seq": meta.get("seq"),
                "backend": meta.get("backend"),
                "label": dict(meta["label"]) if isinstance(meta.get("label"), dict) else {},
            }

    for row in note_rows:
        entry = ensure_item(str(row.get("subject") or ""))
        if entry is None:
            continue
        text = str(row.get("text") or "")
        if not text.strip():
            continue
        entry["note"] = text
        nat = row.get("noted_at") or row.get("updated_at") or row.get("created_at")
        entry["noted_at"] = float(nat) if isinstance(nat, (int, float)) else None
        entry["note_version"] = int(row["version"]) if isinstance(row.get("version"), int) else None

    for row in tag_rows:
        entry = ensure_item(str(row.get("subject") or ""))
        if entry is None:
            continue
        tid = str(row.get("value") or "")
        if tid and (not valid_tag_ids or tid in valid_tag_ids) and tid not in entry["tags"]:
            entry["tags"].append(tid)

    return {
        "available": True,
        "tag_defs": tag_defs,
        "round_reads_since": since,
        "session_names": dict(names_map or {}),
        "items": items,
        "witness": witness,
    }


# @beacon[
#   id=opc-v2@read_desk_decisions,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=On-demand Room read for the V2 Rounds scale icon (⚖️): queries Room.cards() and Room.decisions(open_only=True) strictly through Room via engine.store.default_path() and closes Room immediately in finally for 0 idle FDs.,
# ]
def read_desk_decisions(
    engine_db_path: Path | str | None | Any = USE_DEFAULT_ENGINE_DB,
    *,
    program: str | None = None,
) -> dict[str, Any]:
    """Read open Desk cards and open Docket decisions strictly through Room."""
    clean_prog: str | None = None
    if isinstance(program, str) and program.strip():
        m = _CORE_RE.fullmatch(program.strip())
        if m:
            clean_prog = f"[ap:{m.group(1)}]"
    room = _open_room_for_path(engine_db_path)
    if room is None:
        return {"ok": True, "available": False, "program": clean_prog, "cards": [], "decisions": []}
    try:
        cards_ans = room.cards(program=clean_prog, limit=100)
        decs_ans = room.decisions(open_only=True, program=clean_prog, limit=100)
    except Exception as exc:  # noqa: BLE001
        return {"ok": True, "available": False, "program": clean_prog, "error": str(exc), "cards": [], "decisions": []}
    finally:
        try:
            room.store.close()
        except Exception:  # noqa: BLE001
            pass

    cards_ok = isinstance(cards_ans, dict) and bool(cards_ans.get("ok"))
    decs_ok = isinstance(decs_ans, dict) and bool(decs_ans.get("ok"))
    if not cards_ok and not decs_ok:
        return {"ok": True, "available": False, "program": clean_prog, "cards": [], "decisions": []}

    cards_out: list[dict[str, Any]] = []
    bound_decision_ids: set[str] = set()
    for c in (cards_ans.get("items") or []) if cards_ok else []:
        if not isinstance(c, dict):
            continue
        did = c.get("decision_id")
        if isinstance(did, str) and did:
            bound_decision_ids.add(did)
        item = c.get("item") if isinstance(c.get("item"), dict) else {}
        written = c.get("written") if isinstance(c.get("written"), dict) else {}
        cards_out.append({
            "id": c.get("id"),
            "decision_id": did,
            "outcome": c.get("outcome"),
            "state": c.get("state"),
            "decider": c.get("decider"),
            "program": item.get("program"),
            "title": c.get("title") or "",
            "question": c.get("question") or "",
            "ruling": c.get("ruling") or "",
            "recommend": c.get("recommend") or "",
            "desk": written.get("desk"),
            "written_at": written.get("at"),
            "ref": item.get("ref"),
        })

    decs_out: list[dict[str, Any]] = []
    for d in (decs_ans.get("items") or []) if decs_ok else []:
        if not isinstance(d, dict):
            continue
        did = d.get("id")
        decs_out.append({
            "id": did,
            "seq": d.get("seq"),
            "program": d.get("program"),
            "asker": d.get("asker"),
            "decider": d.get("decider"),
            "state": d.get("state"),
            "effective_rev": d.get("effective_rev"),
            "effective_authority": d.get("effective_authority"),
            "applied_rev": d.get("applied_rev"),
            "resume_owed": bool(d.get("resume_owed")),
            "opened_at": d.get("opened_at"),
            "refs": list(d.get("refs") or []),
            "has_open_card": bool(did and did in bound_decision_ids),
        })

    return {
        "ok": True,
        "available": True,
        "program": clean_prog,
        "cards": cards_out,
        "decisions": decs_out,
    }


# --------------------------------------------------------------------------- Write via MarkStore (0 idle FDs)

def _build_turn_star_capture(
    subject: str,
    reader: Any,
    fallback_capture: dict[str, Any] | None,
    now: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build V1 ItemStars-compatible (fields, body) so turns starred in V2 open cleanly in V1's ★ Starred panel."""
    rest = subject[len("turn:"):]
    sid, _, _tail = rest.partition("@")
    backend = addresses.backend_of_sid(sid)
    wire_session = f"{backend}:{sid}"
    wire_key = addresses.to_wire(subject)

    meta: dict[str, Any] = {}
    turn: dict[str, Any] | None = None
    if reader is not None and hasattr(reader, "get_turn_by_subject"):
        found = reader.get_turn_by_subject(sid, subject)
        if found is not None:
            meta, turn = found

    if turn is None:
        if isinstance(fallback_capture, dict) and isinstance(fallback_capture.get("text"), str):
            turn = {
                "role": fallback_capture.get("role") or "assistant",
                "text": fallback_capture.get("text") or "",
                "ts": int(fallback_capture.get("ts") or int(now * 1000)),
                "seq": int(fallback_capture.get("seq") or 0),
                "model": fallback_capture.get("model"),
            }
            meta = dict(fallback_capture.get("meta") or {})
        else:
            raise MarkBridgeError(404, "missing", f"turn not found for capture: {subject}")

    text = str(turn.get("text") or "")
    ts_ms = turn.get("ts")
    time_s = float(ts_ms) / 1000.0 if isinstance(ts_ms, (int, float)) and ts_ms > 0 else now
    seq = int(turn.get("seq") or 0)
    role = str(turn.get("role") or "assistant")

    label: dict[str, str] = {}
    title = meta.get("title")
    if isinstance(title, str) and title.strip() and title.isprintable():
        label["title"] = title.strip()[:400]
    srole = meta.get("role")
    if isinstance(srole, str) and srole.strip() and srole.isprintable():
        label["role"] = srole.strip()[:40]
    prog = meta.get("program")
    if isinstance(prog, str):
        cm = _CORE_RE.fullmatch(prog.strip())
        if cm and len(cm.group(1)) == 6:
            label["program"] = cm.group(1)

    fields = {
        "kind": "message",
        "role": role,
        "time": time_s,
        "excerpt": text[:EXCERPT_LIMIT],
        "availability": "complete",
        "session": wire_session,
        "backend": backend,
        "seq": seq,
        "label": label,
        "completeness": "full",
    }
    body = {
        "schemaVersion": 1,
        "key": wire_key,
        "kind": "message",
        "role": role,
        "text": text,
        "textBytes": len(text.encode("utf-8")),
        "parts": None,
        "time": time_s,
        "model": turn.get("model"),
        "effort": None,
        "savedAt": now,
        "completeness": "full",
        "source": {"backend": backend, "session": wire_session, "seq": seq},
    }
    return fields, body


def _star_turn(
    marks: MarkStore,
    subject: str,
    reader: Any,
    fallback_capture: dict[str, Any] | None,
    now: float,
    *,
    active: bool,
    retained: bool,
) -> str:
    """Star a conversation turn with exact V1 ItemStars semantics from Room pre-state (restore retained, or capture + put_note)."""
    note_id = subject[len("turn:"):]
    if active:
        return "existing"
    if retained:
        marks.set_mark(subject, "star", preserve_set_at=True)
        return "restored"

    fields, body_value = _build_turn_star_capture(subject, reader, fallback_capture, now)
    raw = json.dumps(body_value, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    result = {"how": "captured"}

    def commit(store: MarkStore) -> None:
        # The same recheck V1 made inside the transaction, done read-only through Room.over on the writer's own
        # Store: a star that appeared (or was retained) between the pre-state read and this batch wins, so a
        # captured note never overwrites one a concurrent writer already saved. Zero MarkStore read methods.
        row = _room_mark(Room.over(store._store), subject, "star", include_cleared=True)
        if row is not None:
            if row.get("cleared_at") is None:
                result["how"] = "existing"
            else:
                store.set_mark(subject, "star", preserve_set_at=True)
                result["how"] = "restored"
            return
        store.set_mark(subject, "star", meta=dict(fields))
        store.put_note("turn", note_id, text="", captured=raw, captured_sha256=digest)
        result["how"] = "captured"

    marks.batch(commit)
    return result["how"]


def _star_program_or_session(marks: MarkStore, subject: str, on: bool, row: dict[str, Any] | None) -> bool:
    """Star or unstar a program/session matching scripts/oc_pins.py::SessionPins 1:1 from Room pre-state."""
    if on:
        meta = row.get("meta") if isinstance(row, dict) else None
        preserve = (
            row is None
            or row.get("cleared_at") is None
            or (isinstance(meta, dict) and meta.get("retained_keep") is not None)
            or subject.startswith("program:")
        )
        marks.set_mark(subject, "star", preserve_set_at=preserve)
        return True
    marks.clear_mark(subject, "star", retain=subject.startswith("program:"))
    return False


# @beacon[
#   id=opc-v2@mutate_mark,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=Applies one validated V2 mark or turn-note write: pre-state strictly through Room.marks and Room tag definitions (turn stars recheck atomically inside the mark transaction through Room.over on the writer Store), every mutation through engine.mark.MarkStore (resolved via engine.store.default_path()) with Room and MarkStore closed immediately in finally for 0 idle engine store FDs, using exact V1 subjects and semantics for read/unread, stars (+ turn captured note & program Keep/retention), turn notes (put_note/delete_note), showcase pins, bookmarks, shared tags, session names, batch_read, and create_tag.,
# ]
def mutate_mark(
    engine_db_path: Path | str | None | Any,
    payload: dict[str, Any],
    *,
    reader: Any = None,
    clock=time.time,
) -> dict[str, Any]:
    """Apply one mark write through MarkStore, reading pre-state through Room, and close both immediately."""
    if not isinstance(payload, dict):
        raise MarkBridgeError(400, "schema", "mark payload must be a JSON object")
    resolved = resolve_engine_db_path(engine_db_path)
    if resolved is None or not resolved.is_file():
        raise MarkBridgeError(503, "unavailable", "engine mark store unavailable")

    action = payload.get("action")
    marks = MarkStore.open(None if engine_db_path is USE_DEFAULT_ENGINE_DB else resolved, clock=clock)
    room: Room | None = None
    try:
        marks.require_migrated()
        room = Room.open(None if engine_db_path is USE_DEFAULT_ENGINE_DB else resolved)
        now = float(clock())

        if action == "batch_read":
            raw_sid = payload.get("session")
            items = payload.get("items")
            if not isinstance(raw_sid, str) or not isinstance(items, dict) or not 1 <= len(items) <= BATCH_READ_LIMIT:
                raise MarkBridgeError(400, "schema", f"batch_read takes session and 1..{BATCH_READ_LIMIT} items")
            sess_subj = session_subject(raw_sid)
            clean_sid = sess_subj[len("session:"):]
            prefix = f"turn:{clean_sid}@"
            checked: list[tuple[str, bool | None]] = []
            for subj, val in items.items():
                if not isinstance(subj, str) or not subj.startswith(prefix):
                    raise MarkBridgeError(400, "schema", f"every subject must belong to {prefix}")
                try:
                    addresses.validate_subject(subj)
                except MarkAddressError as exc:
                    raise MarkBridgeError(400, "schema", str(exc)) from None
                if val is not None and type(val) is not bool:
                    raise MarkBridgeError(400, "schema", "read value must be true, false, or null")
                checked.append((subj, val))

            def commit_batch(store: MarkStore) -> None:
                for subj, val in checked:
                    if val is None:
                        store.clear_mark(subj, "read", retain=False)
                    else:
                        store.set_mark(subj, "read", value="1" if val else "0", preserve_set_at=False)

            marks.batch(commit_batch)
            return {"ok": True, "action": "batch_read", "session": clean_sid, "updated": len(checked), "scope": "turn"}

        if action == "create_tag":
            name = _valid_tag_name(payload.get("name"))
            color = str(payload.get("color") or "gray").strip().lower()
            if color not in TAG_COLORS:
                raise MarkBridgeError(400, "schema", "tag color must be one of " + ", ".join(sorted(TAG_COLORS)))
            # Allocation excludes cleared definitions too (include_cleared=True), so a fresh id can never revive
            # an old tag's cleared history.
            existing_ids = {str(d["tag_id"]) for d in _room_tag_defs(room, include_cleared=True)}
            tag_id = ""
            for _ in range(32):
                cand = "".join(secrets.choice(_TAG_ALPHABET) for _ in range(8))
                if cand not in existing_ids:
                    tag_id = cand
                    break
            if not tag_id:
                raise MarkBridgeError(500, "internal", "could not allocate tag id")
            row = marks.put_tag_def(tag_id, name=name, color=color)
            return {
                "ok": True,
                "action": "create_tag",
                "tag_def": {"tag_id": row.tag_id, "name": row.name, "color": row.color, "created_at": row.created_at},
                "scope": "global",
            }

        if action not in ("set", "clear", "toggle"):
            raise MarkBridgeError(400, "schema", "action must be set, clear, toggle, batch_read, or create_tag")

        raw_subject = payload.get("subject")
        kind = payload.get("kind")
        if not isinstance(raw_subject, str) or not isinstance(kind, str):
            raise MarkBridgeError(400, "schema", "subject and kind are required")
        try:
            subject = addresses.validate_subject(raw_subject)
        except MarkAddressError as exc:
            raise MarkBridgeError(400, "schema", str(exc)) from None

        value = payload.get("value")

        if kind == "read":
            if not subject.startswith("turn:"):
                raise MarkBridgeError(400, "schema", "read marks apply to turn: subjects only")
            if action == "clear" or (action == "set" and value is None):
                marks.clear_mark(subject, "read", retain=False)
                state_val: bool | None = None
            elif action == "toggle":
                cur = _room_mark(room, subject, "read")
                next_bool = not (cur is not None and cur.get("value") == "1")
                marks.set_mark(subject, "read", value="1" if next_bool else "0", preserve_set_at=False)
                state_val = next_bool
            else:
                if type(value) is not bool:
                    raise MarkBridgeError(400, "schema", "read set takes boolean value (or null to clear)")
                marks.set_mark(subject, "read", value="1" if value else "0", preserve_set_at=False)
                state_val = value
            return {"ok": True, "subject": subject, "kind": "read", "value": state_val, "scope": "turn"}

        if kind == "star":
            if subject.startswith("turn:"):
                row = _room_mark(room, subject, "star", include_cleared=True)
                active = row is not None and row.get("cleared_at") is None
                want = (not active) if action == "toggle" else (action == "set")
                if want:
                    how = _star_turn(marks, subject, reader, payload.get("capture"), now,
                                     active=active, retained=row is not None)
                    return {"ok": True, "subject": subject, "kind": "star", "active": True, "saved": how, "scope": "turn", "turn_items_changed": True}
                marks.clear_mark(subject, "star", retain=True)
                return {"ok": True, "subject": subject, "kind": "star", "active": False, "scope": "turn", "turn_items_changed": True}
            if subject.startswith(("program:", "session:")):
                row = _room_mark(room, subject, "star", include_cleared=True)
                active = row is not None and row.get("cleared_at") is None
                want = (not active) if action == "toggle" else (action == "set")
                active_now = _star_program_or_session(marks, subject, want, row)
                return {"ok": True, "subject": subject, "kind": "star", "active": active_now, "scope": "global"}
            raise MarkBridgeError(400, "schema", "star marks apply to program:, session:, or turn: subjects")

        if kind == "keep":
            if not subject.startswith("program:"):
                raise MarkBridgeError(400, "schema", "keep marks apply to program: subjects only")
            cur = _room_mark(room, subject, "keep")
            want = (cur is None) if action == "toggle" else (action == "set")
            if want:
                marks.set_mark(subject, "keep")
                return {"ok": True, "subject": subject, "kind": "keep", "active": True, "scope": "global"}
            if _room_mark(room, subject, "star") is not None:
                marks.clear_mark(subject, "keep", retain=False)
            return {"ok": True, "subject": subject, "kind": "keep", "active": False, "scope": "global"}

        if kind == "showcase":
            if not subject.startswith(("program:", "session:")):
                raise MarkBridgeError(400, "schema", "showcase pins apply to program: or session: subjects")
            cur = _room_mark(room, subject, "showcase")
            want = (cur is None) if action == "toggle" else (action == "set")
            if want:
                if cur is None:
                    marks.set_mark(subject, "showcase", preserve_set_at=False)
                return {"ok": True, "subject": subject, "kind": "showcase", "active": True, "scope": "global"}
            marks.clear_mark(subject, "showcase", retain=False)
            return {"ok": True, "subject": subject, "kind": "showcase", "active": False, "scope": "global"}

        if kind == "bookmark":
            if not subject.startswith("program:"):
                raise MarkBridgeError(400, "schema", "bookmarks apply to program: subjects only")
            cur = _room_mark(room, subject, "bookmark")
            want = (cur is None) if action == "toggle" else (action == "set")
            if want:
                if cur is None:
                    marks.set_mark(subject, "bookmark", preserve_set_at=False)
                return {"ok": True, "subject": subject, "kind": "bookmark", "active": True, "scope": "global"}
            marks.clear_mark(subject, "bookmark", retain=False)
            return {"ok": True, "subject": subject, "kind": "bookmark", "active": False, "scope": "global"}

        if kind == "tag":
            if not subject.startswith(("turn:", "program:", "session:")):
                raise MarkBridgeError(400, "schema", "tags apply to turn:, program:, or session: subjects")
            if not isinstance(value, str) or not _TAG_ID_RE.fullmatch(value):
                raise MarkBridgeError(400, "schema", "tag value must be a valid tag_id (4..24 lowercase alphanumeric)")
            cur = _room_mark(room, subject, "tag", value=value)
            want = (cur is None) if action == "toggle" else (action == "set")
            scope = "turn" if subject.startswith("turn:") else "global"
            if want:
                live_defs = {str(d["tag_id"]) for d in _room_tag_defs(room)}
                if value not in live_defs:
                    raise MarkBridgeError(404, "missing", f"unknown tag definition: {value}")
                if cur is None:
                    marks.set_mark(subject, "tag", value=value, preserve_set_at=False)
                return {"ok": True, "subject": subject, "kind": "tag", "value": value, "active": True, "scope": scope, "turn_items_changed": scope == "turn"}
            marks.clear_mark(subject, "tag", value=value, retain=False)
            return {"ok": True, "subject": subject, "kind": "tag", "value": value, "active": False, "scope": scope, "turn_items_changed": scope == "turn"}

        if kind == "note":
            if not subject.startswith("turn:"):
                raise MarkBridgeError(400, "schema", "turn notes apply to turn: subjects only")
            note_id = subject[len("turn:"):]
            raw_text = "" if (action == "clear" or value is None) else str(value)
            if not raw_text.strip():
                marks.delete_note("turn", note_id)
                return {"ok": True, "subject": subject, "kind": "note", "text": "", "active": False, "scope": "turn", "turn_items_changed": True}
            base = payload.get("base")
            if base is not None and not isinstance(base, str):
                base = None
            raw_cap: str | None = None
            cap_sha: str | None = None
            try:
                _fields, body_value = _build_turn_star_capture(subject, reader, payload.get("capture"), now)
                raw_cap = json.dumps(body_value, ensure_ascii=False, separators=(",", ":"))
                cap_sha = hashlib.sha256(raw_cap.encode("utf-8")).hexdigest()
            except MarkBridgeError:
                raw_cap = None
                cap_sha = None
            row, outcome = marks.put_note(
                "turn",
                note_id,
                text=raw_text,
                captured=raw_cap,
                captured_sha256=cap_sha,
                base=base,
            )
            return {
                "ok": True,
                "subject": subject,
                "kind": "note",
                "text": row.text,
                "noted_at": row.noted_at,
                "version": row.version,
                "outcome": outcome.outcome,
                "active": bool(row.text.strip()),
                "scope": "turn",
                "turn_items_changed": True,
            }

        if kind == "name":
            if not subject.startswith("session:"):
                raise MarkBridgeError(400, "schema", "session names apply to session: subjects only")
            existing = _room_mark(room, subject, "name")
            meta = existing.get("meta") if isinstance(existing, dict) else None
            kept_ms = (
                str(meta["manager_session"])
                if isinstance(meta, dict) and meta.get("manager_session")
                else None
            )
            clearing = action == "clear" or value is None or (isinstance(value, str) and not value.strip())
            if clearing:
                if kept_ms:
                    marks.set_mark(subject, "name", value="", meta={"manager_session": kept_ms}, preserve_set_at=False)
                else:
                    marks.clear_mark(subject, "name", retain=False)
                return {"ok": True, "subject": subject, "kind": "name", "value": None, "scope": "global"}
            clean = _valid_display_name(value)
            if clean is None:
                raise MarkBridgeError(400, "schema", f"a session name is 1..{NAME_LIMIT} printable characters")
            marks.set_mark(
                subject,
                "name",
                value=clean,
                meta={"manager_session": kept_ms} if kept_ms else {},
                preserve_set_at=False,
            )
            return {"ok": True, "subject": subject, "kind": "name", "value": clean, "scope": "global"}

        raise MarkBridgeError(400, "schema", f"unsupported mark kind: {kind!r}")
    except MarkMigrationPendingError as exc:
        raise MarkBridgeError(503, "mark_migration_pending", str(exc)) from None
    except MarkNotFoundError as exc:
        raise MarkBridgeError(404, "missing", str(exc)) from None
    except MarkConflictError as exc:
        raise MarkBridgeError(409, "conflict", str(exc)) from None
    except (ValueError, MarkAddressError) as exc:
        raise MarkBridgeError(400, "schema", str(exc)) from None
    finally:
        if room is not None:
            try:
                room.store.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            marks.close()
        except Exception:  # noqa: BLE001
            pass
