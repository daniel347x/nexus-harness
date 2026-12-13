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
CAPTURE_META_MAX_BYTES = 1024
BATCH_READ_LIMIT = 2000
_REPORT_STATES = frozenset(("open", "writing", "landed", "archived"))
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
_NON_MANAGER_ROLES = frozenset((
    "worker",
    "subagent",
    "conductor",
    "helper",
    "quick",
    "tower",
    "seat",
    "planner",
    "auditor",
    "scout",
    "desk",
    "optimizer",
))
_ARCHIVE_BANNER_RE = re.compile(r"⚠️⚠️⚠️ ARCHIVED NODE(?::.*| · .*)?")
_TAG_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"


def epoch_ms(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num <= 0:
        return None
    return int(num * 1000) if num < 1e11 else int(num)


def runtime_from_sid(sid: str) -> str:
    if sid.startswith("ses_"):
        return "opencode"
    if sid.startswith("agy-"):
        return "antigravity"
    return "claude"


def is_program_archived_or_sealed(prog: dict[str, Any]) -> bool:
    """Return True iff Room's own program record marks it sealed or archived (single shared helper)."""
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
        try:
            import workflowy_read  # type: ignore[import-not-found]
            is_arch, _, _ = workflowy_read.split_node_read(name)
            if is_arch:
                return True
        except Exception:  # noqa: BLE001
            first_line = name.partition("\n")[0]
            if _ARCHIVE_BANNER_RE.fullmatch(first_line):
                return True
    return False


def compact_room_session(sdata: dict[str, Any]) -> dict[str, Any]:
    """Single shared Room.session -> V2 RAM projection (including manager_session and verbatim context)."""
    sid = str(sdata.get("id") or "")
    ctx = sdata.get("context")
    return {
        "id": sid,
        "runtime": sdata.get("backend") or runtime_from_sid(sid),
        "program": sdata.get("program"),
        "socket": sdata.get("socket"),
        "parent": sdata.get("parent"),
        "kind": sdata.get("kind"),
        "role": sdata.get("role"),
        "state": sdata.get("state") or "unknown",
        "phase": sdata.get("phase"),
        "title": sdata.get("title"),
        "manager_session": sdata.get("manager_session"),
        "created": sdata.get("created"),
        "ended_at": sdata.get("ended_at"),
        "recency": sdata.get("recency"),
        "updated_at": epoch_ms(sdata.get("recency") or sdata.get("state_at") or sdata.get("created")) or 0,
        "turn_live": bool(sdata.get("turn_live")),
        "context": dict(ctx) if isinstance(ctx, dict) else None,
    }


def is_manager_session(meta: dict[str, Any] | None, *, session_marks: dict[str, Any] | None = None) -> bool:
    """Canonical D1 Manager predicate: Room kind=='manager', role=='manager', or recorded manager_session.

    A recorded worker, Conductor, helper, subagent, Tower, or unknown role is NEVER a Manager
    (no read dots, no unread counts, no Mark all read).
    """
    m = meta if isinstance(meta, dict) else {}
    sm = session_marks if isinstance(session_marks, dict) else (m.get("marks") if isinstance(m.get("marks"), dict) else {})
    role_l = str(m.get("role") or "").strip().lower()
    kind_l = str(m.get("kind") or "").strip().lower()
    if role_l in _NON_MANAGER_ROLES or kind_l in _NON_MANAGER_ROLES:
        return False
    if kind_l == "manager" or role_l == "manager":
        return True
    ms = m.get("manager_session") or sm.get("manager_session")
    return isinstance(ms, str) and bool(ms.strip())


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
    """Cheap (~0.05 ms) read-only revision witness for global/turn marks on an already-open Room."""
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
    include_cleared: bool = False,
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
            include_cleared=include_cleared,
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

    sess_map = _fold_session_rows(sess_rows)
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
#   comment=On-demand single-session Room lookup for direct /api/v2/sessions/<id> or cold/older opens: calls Room.session(sid, index_only=True) for canonical context (occupancy_tokens, window_tokens, measured_at, model, planning_reference) and a single Room.marks(subject="session:<sid>") call strictly through Room and closes Room immediately in finally for 0 idle engine store FDs.,
# ]
def read_session_room_info(
    engine_db_path: Path | str | None | Any,
    sid: str,
    *,
    include_session: bool = True,
    include_marks: bool = True,
) -> dict[str, Any]:
    """Read one session's Room.session(sid, index_only=True) data/context and Room.marks(subject='session:<sid>')."""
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
                sess_rows, _ = _drain_room_marks(room, subject=sess_subj)
                sess_map = _fold_session_rows(sess_rows)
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
#   id=opc-v2@read_room_turns,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=Reads turns strictly through Room.turns and Room.session, preserving Room's selected copy provenance beside its session metadata for Reply serialization; no archive inference from lifecycle or browser state. Opens via engine.store.default_path and closes Room in finally for 0 idle FDs.,
# ]
def read_room_turns(
    engine_db_path: Path | str | None | Any,
    sid: str,
    *,
    page_size: int = 500,
    max_pages: int = 10,
) -> dict[str, Any] | None:
    """Read Room turns and retain its explicit selected-copy provenance, closing Room in finally."""
    if not sid or sid.startswith("agy-native:"):
        return None
    room = _open_room_for_path(engine_db_path)
    if room is None:
        return None
    try:
        pages: list[list[dict[str, Any]]] = []
        cursor: str | None = None
        turns_data: dict[str, Any] = {}
        for _ in range(max(1, int(max_pages))):
            kwargs: dict[str, Any] = {"body": True, "last": page_size, "limit": page_size}
            if cursor is not None:
                kwargs["cursor"] = cursor
            ans = room.turns(sid, **kwargs)
            if not isinstance(ans, dict) or not ans.get("ok"):
                if not pages:
                    return None
                break
            if not pages and isinstance(ans.get("data"), dict):
                turns_data = dict(ans["data"])
            batch = [it for it in (ans.get("items") or []) if isinstance(it, dict)]
            pages.append(batch)
            if not ans.get("has_more") or not ans.get("next_cursor"):
                break
            cursor = str(ans["next_cursor"])

        sess_data: dict[str, Any] = {}
        try:
            sans = room.session(sid, index_only=True)
            if isinstance(sans, dict) and isinstance(sans.get("data"), dict) and sans["data"].get("id") == sid:
                sess_data = dict(sans["data"])
        except Exception:  # noqa: BLE001
            sess_data = {}
    except Exception:  # noqa: BLE001
        return None
    finally:
        try:
            room.store.close()
        except Exception:  # noqa: BLE001
            pass

    # Room.turns pages newest-last backward by cursor; reverse pages to restore chronological order.
    ordered_items: list[dict[str, Any]] = []
    for batch in reversed(pages):
        ordered_items.extend(batch)

    compact = compact_room_session(sess_data) if sess_data else {}
    turns_out: list[dict[str, Any]] = []
    for idx, item in enumerate(ordered_items):
        raw_role = str(item.get("role") or "assistant").lower()
        role = raw_role if raw_role in ("user", "assistant", "system") else "assistant"
        mid = str(item.get("message_id") or f"room-{idx}")
        addr = item.get("address")
        subj: str | None = None
        if isinstance(addr, str) and addr.startswith("turn:"):
            try:
                subj = addresses.validate_subject(addr)
            except MarkAddressError:
                subj = None
        raw_tools = item.get("tools") if isinstance(item.get("tools"), list) else []
        pub_tools: list[dict[str, Any]] = []
        for ti, tool in enumerate(raw_tools):
            if not isinstance(tool, dict):
                continue
            inp = tool.get("input") or tool.get("preview") or ""
            in_str = inp if isinstance(inp, str) else json.dumps(inp, ensure_ascii=False, separators=(",", ":"))
            out = tool.get("output") or ""
            out_str = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, separators=(",", ":"))
            pub_tools.append({
                "id": str(tool.get("id") or tool.get("call_id") or f"room-{idx}-{ti}"),
                "name": str(tool.get("name") or tool.get("tool") or "tool"),
                "status": str(tool.get("status") or "ok"),
                "in_preview": in_str[:120],
                "in_bytes": len(in_str.encode("utf-8")),
                "out_preview": out_str[:120],
                "out_bytes": len(out_str.encode("utf-8")),
                "has_ref": False,
            })
        usage = item.get("usage") if isinstance(item.get("usage"), dict) else {}
        in_tok = usage.get("input_tokens") if isinstance(usage.get("input_tokens"), int) else usage.get("input")
        out_tok = usage.get("output_tokens") if isinstance(usage.get("output_tokens"), int) else usage.get("output")
        cache_tok = usage.get("cache_read_input_tokens") if isinstance(usage.get("cache_read_input_tokens"), int) else usage.get("cache_read_tokens")
        turns_out.append({
            "seq": idx,
            "native_turn_id": mid,
            "subject": subj,
            "role": role,
            "ts": epoch_ms(item.get("ts")) or 0,
            "text": str(item.get("text") or ""),
            "thinking": None,
            "tools": pub_tools,
            "_raw_tools": [],
            "model": item.get("model"),
            "input_tokens": in_tok if isinstance(in_tok, int) else None,
            "output_tokens": out_tok if isinstance(out_tok, int) else None,
            "cache_read_tokens": cache_tok if isinstance(cache_tok, int) else None,
        })

    first_ts = turns_out[0]["ts"] if turns_out else 0
    last_ts = turns_out[-1]["ts"] if turns_out else 0
    meta = {
        "id": sid,
        "runtime": compact.get("runtime") or runtime_from_sid(sid),
        "native_id": sid[3:] if sid.startswith("cc-") else sid,
        "source_path": None,
        "program": compact.get("program"),
        "role": compact.get("role"),
        "kind": compact.get("kind") or "room_turns",
        "socket": compact.get("socket"),
        "parent_id": compact.get("parent"),
        "title": compact.get("title") or turns_data.get("label") or sid,
        "state": compact.get("state") or ("archived" if turns_data.get("copy") == "archive" else "closed"),
        "manager_session": compact.get("manager_session"),
        "model": None,
        "created_at": epoch_ms(compact.get("created")) or first_ts,
        "updated_at": compact.get("updated_at") or last_ts,
        "turn_count": len(turns_out),
        "rev": 1,
        "from_room_turns": True,
        "copy": turns_data.get("copy"),
    }
    return {"meta": meta, "rev": 1, "turns": turns_out, "dirty": False, "dirty_from_seq": None, "source": "room_turns"}


# @beacon[
#   id=opc-v2@read_recent_managers,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=Reads legitimate recent Managers strictly through Room.tenures("primary"), Room.sessions(kind="manager"), and Room.marks(kind="name") via engine.store.default_path(); only the open root tenure (sub_ordinal == "") is primary, session-backed sub-sessions retain their own tenure fields without replacing root fields, conversation-less sub-sessions are skipped, and Room generation, manager_session, display, context, account, resumable, and can_receive_now fields are forwarded. Closes owned Room in finally for 0 idle FDs.,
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
        assessment = row.get("assessment") if isinstance(row.get("assessment"), dict) else {}
        lifecycle = assessment.get("lifecycle") if isinstance(assessment.get("lifecycle"), dict) else {}
        work = assessment.get("work") if isinstance(assessment.get("work"), dict) else {}
        disp = row.get("display")
        ctx = row.get("context")
        acct = row.get("account")
        can_recv = work.get("can_receive_now")
        by_sid[sid] = {
            "id": sid,
            "runtime": str(row.get("backend") or ("opencode" if sid.startswith("ses_") else ("antigravity" if sid.startswith("agy-") else "claude"))),
            "state": state,
            "phase": row.get("phase"),
            "turn_live": bool(row.get("turn_live")),
            "generation": row.get("generation"),
            "manager_session": row.get("manager_session"),
            "display": dict(disp) if isinstance(disp, dict) else None,
            "context": dict(ctx) if isinstance(ctx, dict) else None,
            "account": dict(acct) if isinstance(acct, dict) else None,
            "resumable": lifecycle.get("resumable"),
            "can_receive_now": dict(can_recv) if isinstance(can_recv, dict) else can_recv,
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
                "generation": None,
                "manager_session": None,
                "display": None,
                "context": None,
                "account": None,
                "resumable": None,
                "can_receive_now": None,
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
        entry["manager_session"] = ms_num or entry.get("manager_session")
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


def _extract_turn_meta(meta: Any) -> dict[str, Any]:
    if not isinstance(meta, dict):
        return {}
    out: dict[str, Any] = {
        "role": meta.get("role"),
        "time": meta.get("time"),
        "excerpt": meta.get("excerpt") or "",
        "seq": meta.get("seq"),
        "backend": meta.get("backend"),
        "label": dict(meta["label"]) if isinstance(meta.get("label"), dict) else {},
    }
    if any(out[k] for k in ("role", "time", "excerpt", "backend", "label")) or out["seq"] is not None:
        return out
    return {}


# @beacon[
#   id=opc-v2@read_turn_items,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=Reads all active turn stars, turn tags, and live non-empty turn notes strictly through Room.marks (with include_cleared=True on turn stars so unstarred-but-noted/tagged turns recover retained metadata without creating fake star rows), Room.notes (with capture_meta) and Room.mark_revisions via engine.store.default_path(), closing Room in finally for 0 idle FDs.,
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
        star_rows, tag_defs = _drain_room_marks(
            room,
            kind="star",
            subject_prefix="turn:",
            include_cleared=True,
            include_tag_defs=True,
        )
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
    cleared_star_meta: dict[str, dict[str, Any]] = {}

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
        subj = str(row.get("subject") or "")
        extracted = _extract_turn_meta(row.get("meta"))
        if row.get("cleared_at") is not None:
            # Keep retained star metadata ONLY for subjects that carry a live note or active tag (never emit fake stars).
            if extracted:
                cleared_star_meta[subj] = extracted
            continue
        entry = ensure_item(subj)
        if entry is None:
            continue
        entry["starred"] = True
        if isinstance(row.get("set_at"), (int, float)):
            entry["set_at"] = float(row["set_at"])
        if extracted:
            entry["meta"] = extracted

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
        if not entry["meta"]:
            cap_meta = _extract_turn_meta(row.get("capture_meta"))
            if cap_meta:
                entry["meta"] = cap_meta

    for row in tag_rows:
        entry = ensure_item(str(row.get("subject") or ""))
        if entry is None:
            continue
        tid = str(row.get("value") or "")
        if tid and (not valid_tag_ids or tid in valid_tag_ids) and tid not in entry["tags"]:
            entry["tags"].append(tid)
        if not entry["meta"]:
            tag_meta = _extract_turn_meta(row.get("meta"))
            if tag_meta:
                entry["meta"] = tag_meta

    for subj, entry in items.items():
        if not entry["meta"] and subj in cleared_star_meta:
            entry["meta"] = cleared_star_meta[subj]

    return {
        "available": True,
        "tag_defs": tag_defs,
        "round_reads_since": since,
        "session_names": dict(names_map or {}),
        "items": items,
        "witness": witness,
    }


_DECISION_ID_RE = re.compile(r"^(?:D-\d+|DR-\d{8}-\d+)$", re.IGNORECASE)
_NOTE_KIND_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


# @beacon[
#   id=opc-v2@read_decision,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=On-demand Room.decision(ruling_id) lookup for clicking a DR-… or D-… badge in V2 Rounds/Conversation, resolving engine.store.default_path() and closing Room immediately in finally for 0 idle FDs.,
# ]
def read_decision(
    engine_db_path: Path | str | None | Any,
    ruling_id: str,
) -> dict[str, Any]:
    """Read one Desk ruling (DR-YYYYMMDD-NNN) or Docket decision (D-N) strictly through Room.decision()."""
    clean_id = str(ruling_id or "").strip().upper()
    if not _DECISION_ID_RE.fullmatch(clean_id):
        raise MarkBridgeError(400, "schema", "expected decision id D-<n> or ruling id DR-YYYYMMDD-NNN")
    room = _open_room_for_path(engine_db_path)
    if room is None:
        return {"ok": True, "available": False, "id": clean_id, "decision": None, "rulings": [], "fates": []}
    try:
        ans = room.decision(clean_id)
    finally:
        try:
            room.store.close()
        except Exception:  # noqa: BLE001
            pass

    if not isinstance(ans, dict):
        raise MarkBridgeError(502, "read_error", "Room.decision returned invalid response")
    if not ans.get("ok"):
        err = ans.get("error") if isinstance(ans.get("error"), dict) else {}
        code = str(err.get("code") or "read_error")
        msg = str(err.get("message") or f"decision lookup failed for {clean_id}")
        if code == "not_found":
            raise MarkBridgeError(404, "missing", msg)
        if code == "unknown_coverage":
            return {"ok": True, "available": False, "id": clean_id, "error": msg, "decision": None, "rulings": [], "fates": []}
        raise MarkBridgeError(502, code, msg)

    data = ans.get("data") if isinstance(ans.get("data"), dict) else {}
    return {
        "ok": True,
        "available": True,
        "id": clean_id,
        "decision": data.get("decision"),
        "card_open": bool(data.get("card_open")),
        "effective": data.get("effective"),
        "instructions": list(data.get("instructions") or []),
        "rulings": list(data.get("rulings") or []),
        "fates": list(data.get("fates") or []),
        "resume_owed": bool(data.get("resume_owed")),
        "resume_paid_at": data.get("resume_paid_at"),
    }


# @beacon[
#   id=opc-v2@read_note,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=On-demand Room.note(subject_kind, subject_id, include_captured=True) lookup for expanding saved turn bodies in V2 Rounds All scope and Read Whole, resolving engine.store.default_path() and closing Room immediately in finally for 0 idle FDs.,
# ]
def read_note(
    engine_db_path: Path | str | None | Any,
    subject_kind: str,
    subject_id: str,
    *,
    include_parts: bool = True,
    include_captured: bool = True,
) -> dict[str, Any]:
    """Read one note plus its captured body strictly through Room.note()."""
    kind = str(subject_kind or "").strip()
    sid = str(subject_id or "").strip()
    if not _NOTE_KIND_RE.fullmatch(kind):
        raise MarkBridgeError(400, "schema", f"invalid note subject_kind: {subject_kind!r}")
    if not sid or len(sid) > 512:
        raise MarkBridgeError(400, "schema", "subject_id must be a non-empty string")
    room = _open_room_for_path(engine_db_path)
    if room is None:
        raise MarkBridgeError(503, "unavailable", "engine mark store unavailable")
    try:
        ans = room.note(kind, sid, include_parts=include_parts, include_captured=include_captured)
    except MarkNotFoundError as exc:
        raise MarkBridgeError(404, "missing", str(exc)) from None
    except MarkMigrationPendingError as exc:
        raise MarkBridgeError(503, "mark_migration_pending", str(exc)) from None
    finally:
        try:
            room.store.close()
        except Exception:  # noqa: BLE001
            pass

    if not isinstance(ans, dict) or not ans.get("ok"):
        err = ans.get("error") if isinstance(ans, dict) and isinstance(ans.get("error"), dict) else {}
        code = str(err.get("code") or "read_error")
        msg = str(err.get("message") or f"Room.note failed for {kind}:{sid}")
        if code == "mark_migration_pending":
            raise MarkBridgeError(503, "mark_migration_pending", msg)
        if code in ("not_found", "missing"):
            raise MarkBridgeError(404, "missing", msg)
        raise MarkBridgeError(502, code, msg)

    data = dict(ans.get("data") or {})
    raw_cap = data.get("captured")
    captured_body: dict[str, Any] | None = None
    if isinstance(raw_cap, str) and raw_cap.strip():
        try:
            parsed = json.loads(raw_cap)
            if isinstance(parsed, dict):
                captured_body = parsed
        except ValueError:
            captured_body = None
    data["captured_body"] = captured_body
    return {"ok": True, "available": True, "note": data}


def _build_capture_meta(fields: Any) -> dict[str, Any] | None:
    """Build an explicit allowlisted capture_meta dict bounded to CAPTURE_META_MAX_BYTES UTF-8 bytes."""
    meta = _extract_turn_meta(fields)
    if not meta:
        return None
    meta = {k: v for k, v in meta.items() if v is not None and (k != "label" or bool(v))}
    if not meta:
        return None

    def _encoded_len(obj: dict[str, Any]) -> int:
        return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8"))

    if _encoded_len(meta) <= CAPTURE_META_MAX_BYTES:
        return meta
    meta = dict(meta)
    if isinstance(meta.get("label"), dict):
        meta["label"] = dict(meta["label"])
    for key in ("excerpt", "label"):
        while _encoded_len(meta) > CAPTURE_META_MAX_BYTES and key in meta:
            val = meta[key]
            if isinstance(val, str) and val:
                meta[key] = val[: len(val) // 2]
            elif isinstance(val, dict) and val:
                largest = max(val, key=lambda k: len(json.dumps(val[k], ensure_ascii=False)))
                text = val[largest]
                if isinstance(text, str) and len(text) > 1:
                    val[largest] = text[: len(text) // 2]
                else:
                    val.pop(largest)
                if not val:
                    meta.pop(key)
            else:
                meta.pop(key)
    while _encoded_len(meta) > CAPTURE_META_MAX_BYTES and meta:
        meta.pop(max(meta, key=lambda k: len(json.dumps(meta[k], ensure_ascii=False))))
    return meta or None


def _normalize_program_handle(raw: str) -> str:
    s = str(raw or "").strip()
    m = _CORE_RE.fullmatch(s)
    if not m:
        raise MarkBridgeError(400, "schema", f"invalid program handle: {raw!r}")
    return f"[ap:{m.group(1)}]"


# @beacon[
#   id=opc-v2@read_program_card,
#   slice_labels=opc-v2,opc-v2-reader,opc-programs,opc-cards-reports,
#   kind=ast,
#   comment=On-demand fail-closed Room.card(program) reader for Stage B hover/touch program cards: short-circuits without touching the engine store when Room.card capability is absent, auto-lights once Train 4 publishes Room.card, returns available=false on any Room failure (never 500), and closes Room immediately in finally for 0 idle engine store FDs.,
# ]
def read_program_card(
    engine_db_path: Path | str | None | Any,
    program_handle: str,
    *,
    room_caps: dict[str, bool] | None = None,
) -> dict[str, Any]:
    """Read one program's card, owed items, and card-scoped reports strictly through Room.card()."""
    handle = _normalize_program_handle(program_handle)
    if isinstance(room_caps, dict) and room_caps.get("card") is False:
        return {
            "ok": True,
            "available": False,
            "program": handle,
            "reason": "Room.card not on the running engine",
            "card": None,
            "owed": [],
            "reports": [],
        }
    room = _open_room_for_path(engine_db_path)
    if room is None:
        return {
            "ok": True,
            "available": False,
            "program": handle,
            "reason": "engine store unavailable",
            "card": None,
            "owed": [],
            "reports": [],
        }
    try:
        if not hasattr(room, "card"):
            return {
                "ok": True,
                "available": False,
                "program": handle,
                "reason": "Room.card not on the running engine",
                "card": None,
                "owed": [],
                "reports": [],
            }
        ans = room.card(handle)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": True,
            "available": False,
            "program": handle,
            "reason": f"Room.card unavailable: {type(exc).__name__}: {exc}",
            "card": None,
            "owed": [],
            "reports": [],
        }
    finally:
        try:
            room.store.close()
        except Exception:  # noqa: BLE001
            pass

    if not isinstance(ans, dict):
        return {
            "ok": True,
            "available": False,
            "program": handle,
            "reason": "Room.card returned invalid response",
            "card": None,
            "owed": [],
            "reports": [],
        }
    if not ans.get("ok"):
        err = ans.get("error") if isinstance(ans.get("error"), dict) else {}
        code = str(err.get("code") or "read_error")
        msg = str(err.get("message") or f"Room.card failed for {handle}")
        if code == "not_found":
            return {
                "ok": True,
                "available": True,
                "found": False,
                "program": handle,
                "card": None,
                "owed": [],
                "reports": [],
            }
        return {
            "ok": True,
            "available": False,
            "program": handle,
            "reason": msg,
            "card": None,
            "owed": [],
            "reports": [],
        }

    data = dict(ans.get("data") or {})
    owed_raw = data.pop("owed", None)
    owed_items = list(owed_raw.get("items") or []) if isinstance(owed_raw, dict) else (list(owed_raw) if isinstance(owed_raw, list) else [])
    reports_raw = data.pop("reports", None)
    reports_items = list(reports_raw) if isinstance(reports_raw, list) else []
    return {
        "ok": True,
        "available": True,
        "found": True,
        "program": handle,
        "card": data,
        "owed": owed_items,
        "reports": reports_items,
    }


# @beacon[
#   id=opc-v2@read_reports,
#   slice_labels=opc-v2,opc-v2-reader,opc-programs,opc-cards-reports,
#   kind=ast,
#   comment=THE ONE universal HTML-reports interface over Room.reports(home_program, program, state, limit) with item.links: short-circuits fail-closed without touching the engine store when Room.reports capability is absent, auto-lights once Train 4 publishes Room.reports, returns available=false with items=[] on any Room failure (never 500), and closes Room immediately in finally for 0 idle engine store FDs.,
# ]
def read_reports(
    engine_db_path: Path | str | None | Any,
    *,
    home_program: str | None = None,
    program: str | None = None,
    state: str | None = None,
    limit: int = 20,
    room_caps: dict[str, bool] | None = None,
) -> dict[str, Any]:
    """Read HTML reports and their links strictly through the ONE universal Room.reports() interface."""
    norm_home = _normalize_program_handle(home_program) if home_program else None
    norm_prog = _normalize_program_handle(program) if program else None
    clean_state: str | None = None
    if state is not None and str(state).strip():
        clean_state = str(state).strip().lower()
        if clean_state not in _REPORT_STATES:
            raise MarkBridgeError(400, "schema", "report state must be one of " + ", ".join(sorted(_REPORT_STATES)))
    cap = max(1, min(int(limit), 200))

    if isinstance(room_caps, dict) and room_caps.get("reports") is False:
        return {
            "ok": True,
            "available": False,
            "reason": "Room.reports not on the running engine",
            "count": 0,
            "items": [],
        }
    room = _open_room_for_path(engine_db_path)
    if room is None:
        return {
            "ok": True,
            "available": False,
            "reason": "engine store unavailable",
            "count": 0,
            "items": [],
        }
    try:
        if not hasattr(room, "reports"):
            return {
                "ok": True,
                "available": False,
                "reason": "Room.reports not on the running engine",
                "count": 0,
                "items": [],
            }
        ans = room.reports(home_program=norm_home, program=norm_prog, state=clean_state, limit=cap)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": True,
            "available": False,
            "reason": f"Room.reports unavailable: {type(exc).__name__}: {exc}",
            "count": 0,
            "items": [],
        }
    finally:
        try:
            room.store.close()
        except Exception:  # noqa: BLE001
            pass

    if not isinstance(ans, dict) or not ans.get("ok"):
        err = ans.get("error") if isinstance(ans, dict) and isinstance(ans.get("error"), dict) else {}
        msg = str(err.get("message") or "Room.reports unavailable")
        return {
            "ok": True,
            "available": False,
            "reason": msg,
            "count": 0,
            "items": [],
        }

    raw_items = ans.get("items")
    if not isinstance(raw_items, list):
        raw_items = (ans.get("data") or {}).get("items") if isinstance(ans.get("data"), dict) else []
    items: list[dict[str, Any]] = []
    for row in raw_items or []:
        if not isinstance(row, dict):
            continue
        item = dict(row)
        raw_links = item.get("links")
        item["links"] = [
            {"target_ap": str(lk.get("target_ap") or ""), "link_kind": str(lk.get("link_kind") or "")}
            for lk in (raw_links if isinstance(raw_links, list) else [])
            if isinstance(lk, dict)
        ]
        items.append(item)
    return {"ok": True, "available": True, "count": len(items), "items": items}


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
    title = meta.get("display_name") or meta.get("title")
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
    ms_raw = meta.get("manager_session") or meta.get("managerSession") or (
        (meta.get("marks") or {}).get("manager_session") if isinstance(meta.get("marks"), dict) else None
    )
    if is_manager_session(meta) and isinstance(ms_raw, str) and ms_raw.strip() and ms_raw.isprintable():
        label["managerSession"] = ms_raw.strip()[:80]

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
    cap_meta = _build_capture_meta(fields)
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
        store.put_note("turn", note_id, text="", captured=raw, captured_sha256=digest, capture_meta=cap_meta)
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
#   comment=Applies one validated V2 mark or turn-note write: pre-state strictly through Room.marks and Room tag definitions (turn stars recheck atomically inside the mark transaction through Room.over on the writer Store), every mutation through engine.mark.MarkStore (resolved via engine.store.default_path()) with Room and MarkStore closed immediately in finally for 0 idle engine store FDs, using exact V1 subjects and semantics for read/unread, stars (+ turn captured note with explicit bounded capture_meta & label fields, plus program Keep/retention), full C8 turn notes (put_note/delete_note forwarding base, operation_id, retry, parts, expected_version, and explicit capture_meta), showcase pins, bookmarks, shared tags (attaching compact turn meta on never-starred turns), session names, batch_read, and create_tag.,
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
                    tag_meta: dict[str, Any] = {}
                    if subject.startswith("turn:"):
                        try:
                            fields, _body = _build_turn_star_capture(subject, reader, payload.get("capture"), now)
                            tag_meta = _extract_turn_meta(fields)
                        except MarkBridgeError:
                            tag_meta = _extract_turn_meta(payload.get("meta"))
                    marks.set_mark(subject, "tag", value=value, meta=tag_meta, preserve_set_at=False)
                return {"ok": True, "subject": subject, "kind": "tag", "value": value, "active": True, "scope": scope, "turn_items_changed": scope == "turn"}
            marks.clear_mark(subject, "tag", value=value, retain=False)
            return {"ok": True, "subject": subject, "kind": "tag", "value": value, "active": False, "scope": scope, "turn_items_changed": scope == "turn"}

        if kind == "note":
            if not subject.startswith("turn:"):
                raise MarkBridgeError(400, "schema", "turn notes apply to turn: subjects only")
            note_id = subject[len("turn:"):]
            raw_op = payload.get("operation_id") if "operation_id" in payload else payload.get("operationId")
            operation_id = str(raw_op).strip() if isinstance(raw_op, str) and raw_op.strip() else None
            raw_exp = payload.get("expected_version") if "expected_version" in payload else payload.get("expectedVersion")
            expected_version: int | None = None
            if raw_exp is not None:
                if isinstance(raw_exp, bool) or not isinstance(raw_exp, int):
                    raise MarkBridgeError(400, "schema", "expected_version must be an integer")
                expected_version = raw_exp
            raw_parts = payload.get("parts")
            parts: list[Any] | None = None
            if raw_parts is not None:
                if not isinstance(raw_parts, list):
                    raise MarkBridgeError(400, "schema", "parts must be a list")
                parts = raw_parts
            base = payload.get("base")
            if base is not None and not isinstance(base, str):
                base = None
            retry = bool(payload.get("retry", False))
            raw_text = "" if (action == "clear" or (value is None and parts is None)) else (None if (value is None and parts is not None) else str(value))
            if action == "clear" or (base is None and parts is None and (raw_text is None or not raw_text.strip())):
                marks.delete_note("turn", note_id, expected_version=expected_version, operation_id=operation_id)
                return {"ok": True, "subject": subject, "kind": "note", "text": "", "active": False, "scope": "turn", "turn_items_changed": True}
            raw_cap: str | None = None
            cap_sha: str | None = None
            cap_meta: dict[str, Any] | None = None
            try:
                _fields, body_value = _build_turn_star_capture(subject, reader, payload.get("capture"), now)
                raw_cap = json.dumps(body_value, ensure_ascii=False, separators=(",", ":"))
                cap_sha = hashlib.sha256(raw_cap.encode("utf-8")).hexdigest()
                cap_meta = _build_capture_meta(_fields)
            except MarkBridgeError:
                raw_cap = None
                cap_sha = None
                cap_meta = _build_capture_meta(payload.get("meta"))
            row, outcome = marks.put_note(
                "turn",
                note_id,
                text=raw_text,
                parts=parts,
                captured=raw_cap,
                captured_sha256=cap_sha,
                capture_meta=cap_meta,
                base=base,
                operation_id=operation_id,
                retry=retry,
                expected_version=expected_version,
            )
            return {
                "ok": True,
                "subject": subject,
                "kind": "note",
                "text": row.text,
                "noted_at": row.noted_at,
                "version": row.version,
                "outcome": outcome.outcome,
                "kept_version_id": outcome.kept_version_id,
                "revision": outcome.snapshot_revision,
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
