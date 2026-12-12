"""V2 marks bridge: read through Room.marks, write through engine.mark.MarkStore, exact V1 subjects, 0 idle FDs."""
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
from engine.store import StoreError  # noqa: E402

DEFAULT_ENGINE_DB = Path.home() / ".local/state/opencode-companion/engine/engine.sqlite3"
NAME_LIMIT = 80
EXCERPT_LIMIT = 200
BATCH_READ_LIMIT = 2000
_PART_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_TAG_ID_RE = re.compile(r"^[a-z0-9]{4,24}$")
_CORE_RE = re.compile(r"^(?:\[ap:)?([A-Z0-9]{3,16})\]?$")
_STEP_RE = re.compile(r"^step-(\d+)$")
_SYNTHETIC_TURN_PREFIXES = ("hist-", "btrd-", "u-", "a-", "s-")
_GLOBAL_META_KEYS = (
    "round_reads_since",
    "rev:stars",
    "rev:showcase",
    "rev:bookmarks",
    "rev:item-tags",
    "rev:session-names",
    "rev:round-reads-since",
)
_TAG_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"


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


# --------------------------------------------------------------------------- Read via Room.marks (0 idle FDs)

def read_marks_witness(room: Room) -> tuple[tuple[str, str], ...]:
    """Cheap (~0.05 ms) revision witness for global non-turn marks on an already-open read-only Room."""
    try:
        ph = ",".join("?" for _ in _GLOBAL_META_KEYS)
        rows = room.store.read(
            f"SELECT key, value FROM mark_meta WHERE key IN ({ph}) ORDER BY key",
            _GLOBAL_META_KEYS,
        )
        return tuple((str(r["key"]), str(r["value"])) for r in rows)
    except Exception:  # noqa: BLE001
        return ()


def _read_round_reads_since(room: Room) -> float | None:
    try:
        rows = room.store.read("SELECT value FROM mark_meta WHERE key = 'round_reads_since'")
        if not rows or rows[0]["value"] in (None, ""):
            return None
        return float(rows[0]["value"])
    except (ValueError, TypeError, StoreError, Exception):  # noqa: BLE001
        return None


def _drain_room_marks(
    room: Room,
    *,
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
            if isinstance(val, str) and val:
                entry["name"] = val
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
#   comment=Reads program and session marks, shared tag definitions, and round_reads_since strictly through Room.marks (always closing Room immediately when opened here for 0 idle engine.sqlite3 FDs).,
# ]
def read_global_marks(engine_db_path: Path | str | None = DEFAULT_ENGINE_DB, *, room: Room | None = None) -> dict[str, Any]:
    """Read all active program/session marks + tag definitions + round_reads_since through Room.marks."""
    own_room = room is None
    if own_room:
        if engine_db_path is None or not Path(engine_db_path).is_file():
            return {
                "available": False,
                "tag_defs": [],
                "round_reads_since": None,
                "programs": {},
                "sessions": {},
                "witness": (),
            }
        room = Room.open(engine_db_path)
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
#   comment=Reads one conversation's turn marks (read/unread, stars, tags), session marks (star, pin, display name, tags), shared tag definitions, and round_reads_since strictly through Room.marks and closes Room promptly (0 idle engine.sqlite3 FDs).,
# ]
def read_session_marks(engine_db_path: Path | str | None, sid: str) -> dict[str, Any]:
    """Read turn marks + session marks for one canonical session id through Room.marks."""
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
    if engine_db_path is None or not Path(engine_db_path).is_file():
        return {
            "ok": True,
            "available": False,
            "session_id": clean_sid,
            "round_reads_since": None,
            "tag_defs": [],
            "session": _empty_session_marks(),
            "turns": {},
        }
    room = Room.open(engine_db_path)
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


def _star_turn(marks: MarkStore, subject: str, reader: Any, fallback_capture: dict[str, Any] | None, now: float) -> str:
    """Star a conversation turn with exact V1 ItemStars semantics (restore retained, or capture + put_note)."""
    note_id = subject[len("turn:"):]
    active = marks.get_mark(subject, "star")
    if active is not None:
        return "existing"
    retained = marks.get_mark(subject, "star", include_cleared=True)
    if retained is not None:
        marks.set_mark(subject, "star", preserve_set_at=True)
        return "restored"

    fields, body_value = _build_turn_star_capture(subject, reader, fallback_capture, now)
    raw = json.dumps(body_value, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    result = {"how": "captured"}

    def commit(store: MarkStore) -> None:
        existing_row = store.get_mark(subject, "star", include_cleared=True)
        if existing_row is not None:
            if existing_row.cleared_at is None:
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


def _star_program_or_session(marks: MarkStore, subject: str, on: bool) -> bool:
    """Star or unstar a program/session matching scripts/oc_pins.py::SessionPins 1:1."""
    if on:
        existing = marks.get_mark(subject, "star", include_cleared=True)
        preserve = (
            existing is None
            or existing.cleared_at is None
            or existing.meta.get("retained_keep") is not None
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
#   comment=Applies one validated V2 mark write strictly through engine.mark.MarkStore (closed immediately for 0 idle engine.sqlite3 FDs) using exact V1 subjects and semantics for read/unread, stars (+ turn captured note & program Keep/retention), showcase pins, bookmarks, shared tags, session names, batch_read, and create_tag.,
# ]
def mutate_mark(
    engine_db_path: Path | str | None,
    payload: dict[str, Any],
    *,
    reader: Any = None,
    clock=time.time,
) -> dict[str, Any]:
    """Apply one mark write through MarkStore and close the store immediately."""
    if not isinstance(payload, dict):
        raise MarkBridgeError(400, "schema", "mark payload must be a JSON object")
    if engine_db_path is None or not Path(engine_db_path).is_file():
        raise MarkBridgeError(503, "unavailable", "engine mark store unavailable")

    action = payload.get("action")
    marks = MarkStore.open(engine_db_path, clock=clock)
    try:
        marks.require_migrated()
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
            existing_ids = {d.tag_id for d in marks.list_tag_defs(include_cleared=True)}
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
                cur = marks.get_mark(subject, "read")
                next_bool = not (cur is not None and cur.value == "1")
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
                cur = marks.get_mark(subject, "star")
                want = (cur is None) if action == "toggle" else (action == "set")
                if want:
                    how = _star_turn(marks, subject, reader, payload.get("capture"), now)
                    return {"ok": True, "subject": subject, "kind": "star", "active": True, "saved": how, "scope": "turn"}
                marks.clear_mark(subject, "star", retain=True)
                return {"ok": True, "subject": subject, "kind": "star", "active": False, "scope": "turn"}
            if subject.startswith(("program:", "session:")):
                cur = marks.get_mark(subject, "star")
                want = (cur is None) if action == "toggle" else (action == "set")
                active_now = _star_program_or_session(marks, subject, want)
                return {"ok": True, "subject": subject, "kind": "star", "active": active_now, "scope": "global"}
            raise MarkBridgeError(400, "schema", "star marks apply to program:, session:, or turn: subjects")

        if kind == "keep":
            if not subject.startswith("program:"):
                raise MarkBridgeError(400, "schema", "keep marks apply to program: subjects only")
            cur = marks.get_mark(subject, "keep")
            want = (cur is None) if action == "toggle" else (action == "set")
            if want:
                marks.set_mark(subject, "keep")
                return {"ok": True, "subject": subject, "kind": "keep", "active": True, "scope": "global"}
            if marks.get_mark(subject, "star") is not None:
                marks.clear_mark(subject, "keep", retain=False)
            return {"ok": True, "subject": subject, "kind": "keep", "active": False, "scope": "global"}

        if kind == "showcase":
            if not subject.startswith(("program:", "session:")):
                raise MarkBridgeError(400, "schema", "showcase pins apply to program: or session: subjects")
            cur = marks.get_mark(subject, "showcase")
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
            cur = marks.get_mark(subject, "bookmark")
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
            cur = marks.get_mark(subject, "tag", value=value)
            want = (cur is None) if action == "toggle" else (action == "set")
            scope = "turn" if subject.startswith("turn:") else "global"
            if want:
                live_defs = {d.tag_id for d in marks.list_tag_defs()}
                if value not in live_defs:
                    raise MarkBridgeError(404, "missing", f"unknown tag definition: {value}")
                if cur is None:
                    marks.set_mark(subject, "tag", value=value, preserve_set_at=False)
                return {"ok": True, "subject": subject, "kind": "tag", "value": value, "active": True, "scope": scope}
            marks.clear_mark(subject, "tag", value=value, retain=False)
            return {"ok": True, "subject": subject, "kind": "tag", "value": value, "active": False, "scope": scope}

        if kind == "name":
            if not subject.startswith("session:"):
                raise MarkBridgeError(400, "schema", "session names apply to session: subjects only")
            existing = marks.get_mark(subject, "name")
            kept_ms = (
                str(existing.meta["manager_session"])
                if existing is not None and isinstance(existing.meta, dict) and existing.meta.get("manager_session")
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
        try:
            marks.close()
        except Exception:  # noqa: BLE001
            pass
