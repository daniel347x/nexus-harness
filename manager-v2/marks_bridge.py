"""V2 marks bridge: read strictly through Room, write strictly through engine.mark.MarkStore.

Every read is one request-scoped Room query over the core's own mark rows (`mark_marks`, `mark_notes`,
`mark_meta`); every write is one mark transaction. The canonical V1 subjects are built here and nowhere
else: `program:[ap:CORE]`, `session:<prefixed sid>` and `turn:<prefixed sid>@<message>` through
`turn_subject`, with Neon's row UUIDv5 delegated to `agy_records.agy_row_uuid`. A turn's captured copy (the
V1 ☆ body) is supplied by the caller's own conversation projection, so no second parser lives here.
A fact the store does not record reads `not recorded`, or refuses loudly by the core's own code.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sys
import time
from pathlib import Path
from typing import Any, Callable, Sequence

_HERE = Path(__file__).resolve().parent
_SCRIPTS = _HERE.parent / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import agy_records  # noqa: E402
from engine.mark import (  # noqa: E402
    TAG_COLORS,
    TAG_NAME_MAX,
    MarkAddressError,
    MarkConflictError,
    MarkNotFoundError,
    MarkStore,
    addresses,
)
from engine.room import Room  # noqa: E402
from engine.store import StoreError, default_path as _engine_default_path  # noqa: E402

USE_DEFAULT_ENGINE_DB: Any = object()
NAME_LIMIT = 80
EXCERPT_LIMIT = 200
CAPTURE_META_MAX_BYTES = 1024
BATCH_READ_LIMIT = 2000
CORE_RE = re.compile(r"^(?:\[ap:)?([A-Z0-9]{3,16})\]?$")
_PART_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_TAG_ID_RE = re.compile(r"^[a-z0-9]{4,24}$")
_STEP_RE = re.compile(r"^step-(\d+)$")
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
_TAG_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"


class MarkBridgeError(Exception):
    """One V2 request failure: an HTTP code, a status name, and a message that names the fact."""

    def __init__(self, code: int, status: str, message: str) -> None:
        super().__init__(message)
        self.code = int(code)
        self.status = status


# --------------------------------------------------------------------------- clock and store access


def epoch_ms(val: Any) -> int | None:
    """Epoch milliseconds from a recorded epoch-second or epoch-millisecond value."""
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num <= 0:
        return None
    return int(num * 1000) if num < 1e11 else int(num)


def default_engine_db_path() -> Path:
    """The live engine store path through engine.store.default_path()."""
    return _engine_default_path()


def resolve_engine_db_path(engine_db_path: Path | str | None | Any = USE_DEFAULT_ENGINE_DB) -> Path | None:
    """None when disabled, an explicit Path override, or engine.store.default_path()."""
    if engine_db_path is USE_DEFAULT_ENGINE_DB:
        return _engine_default_path()
    if engine_db_path is None:
        return None
    return Path(engine_db_path)


def open_room(engine_db_path: Path | str | None | Any = USE_DEFAULT_ENGINE_DB) -> Room:
    """Open one request-scoped read-only Room; an absent store refuses by name instead of reading empty."""
    resolved = resolve_engine_db_path(engine_db_path)
    if resolved is None or not resolved.is_file():
        raise MarkBridgeError(503, "engine_store_unavailable", f"engine store not found: {resolved}")
    return Room.open(None if engine_db_path is USE_DEFAULT_ENGINE_DB else resolved)


def _open_mark_store(engine_db_path: Path | str | None | Any, *, clock=time.time) -> MarkStore:
    resolved = resolve_engine_db_path(engine_db_path)
    if resolved is None or not resolved.is_file():
        raise MarkBridgeError(503, "engine_store_unavailable", f"engine store not found: {resolved}")
    return MarkStore.open(None if engine_db_path is USE_DEFAULT_ENGINE_DB else resolved, clock=clock)


# --------------------------------------------------------------------------- canonical V1 subjects


# @beacon[
#   id=opc-v2@agy_row_uuid,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=Thin delegate to agy_records.agy_row_uuid: V1's exact Neon row UUIDv5 from (host sid, native conversation id, step), None when the ids are not canonical.,
# ]
def agy_row_uuid(host_sid: str, native_brain_id: str, step_index: int) -> str | None:
    """V1's exact deterministic Neon row UUIDv5, delegated to the one Neon decoder; None when unkeyable."""
    try:
        return agy_records.agy_row_uuid(host_sid, native_brain_id, step_index)
    except (TypeError, ValueError):
        return None


# @beacon[
#   id=opc-v2@turn_subject,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=Builds V1's canonical turn:<sid>@<message> subject from the explicitly recorded engine and native ids, without a synthetic-id prefix classifier; Neon's row UUIDv5 remains delegated to agy_records.,
# ]
def turn_subject(session_id: str, runtime: str, native_id: str | None, native_turn_id: str | None) -> str | None:
    """V1's exact canonical `turn:<sid>@<message>` subject, or None when the turn cannot be canonically keyed."""
    if not isinstance(session_id, str) or not isinstance(native_turn_id, str) or not native_turn_id:
        return None
    if runtime == "antigravity":
        if session_id.startswith("agy-native:") or not session_id.startswith("agy-"):
            return None
        matched = _STEP_RE.fullmatch(native_turn_id)
        if matched:
            row_uuid = agy_row_uuid(session_id, native_id or "", int(matched.group(1)))
            if not row_uuid:
                return None
            candidate = f"turn:{session_id}@{row_uuid}"
        elif _PART_RE.fullmatch(native_turn_id):
            candidate = f"turn:{session_id}@{native_turn_id}"
        else:
            return None
    elif runtime == "claude":
        if not session_id.startswith("cc-") or not _PART_RE.fullmatch(native_turn_id):
            return None
        candidate = f"turn:{session_id}@{native_turn_id}"
    elif runtime == "opencode":
        if not session_id.startswith("ses_") or not _PART_RE.fullmatch(native_turn_id):
            return None
        candidate = f"turn:{session_id}@{native_turn_id}"
    else:
        return None
    try:
        return addresses.validate_subject(candidate)
    except MarkAddressError:
        return None


def program_subject(handle: str) -> str:
    raw = str(handle or "").strip()
    if raw.startswith("program:"):
        raw = raw[len("program:"):]
    matched = CORE_RE.fullmatch(raw)
    if not matched:
        raise MarkBridgeError(400, "schema", f"invalid program handle: {handle!r}")
    return addresses.validate_subject(f"program:[ap:{matched.group(1)}]")


def session_subject(sid: str) -> str:
    raw = str(sid or "").strip()
    if not raw.startswith("session:"):
        raw = "session:" + raw
    try:
        return addresses.validate_subject(raw)
    except MarkAddressError as exc:
        raise MarkBridgeError(400, "schema", str(exc)) from None


# --------------------------------------------------------------------------- read via Room


def _answer_items(answer: Any, what: str) -> list[dict[str, Any]]:
    """Validate one Room listing answer and return its items; Room failures never fall back elsewhere."""
    if not isinstance(answer, dict) or answer.get("ok") is not True:
        error = answer.get("error") if isinstance(answer, dict) else None
        code = str((error or {}).get("code") or "unknown_coverage")
        message = str((error or {}).get("message") or f"{what} failed")
        raise MarkBridgeError(503, code, message)
    items = answer.get("items")
    if not isinstance(items, list):
        raise MarkBridgeError(503, "unknown_coverage", f"{what} returned no items list")
    return items


def _room_mark(room: Room, subject: str, kind: str, *, value: str = "",
               include_cleared: bool = False) -> dict[str, Any] | None:
    """One mark row (the active one unless include_cleared) read strictly through Room.marks."""
    cursor: str | None = None
    while True:
        answer = room.marks(kind=kind, subject=subject, include_cleared=include_cleared, limit=500, cursor=cursor)
        for item in _answer_items(answer, "Room.marks"):
            if kind == "tag" and str(item.get("value") or "") != value:
                continue
            return item
        if not answer.get("has_more") or not answer.get("next_cursor"):
            return None
        cursor = str(answer["next_cursor"])


def _room_tag_defs(room: Room, *, include_cleared: bool = False) -> list[dict[str, Any]]:
    """Shared tag definitions read strictly through Room.marks(include_tag_defs=True)."""
    answer = room.marks(include_tag_defs=True, include_cleared=include_cleared, limit=1)
    _answer_items(answer, "Room.marks")
    data = answer.get("data") if isinstance(answer, dict) else None
    raw = data.get("tag_defs") if isinstance(data, dict) else None
    return [entry for entry in raw or [] if isinstance(entry, dict) and entry.get("tag_id")]


def _read_revisions(room: Room) -> tuple[float | None, dict[str, int]]:
    """Round-reads cursor and revision counters through Room.mark_revisions.

    A store that records no revision rows yet answers `not_found`: that is the recorded absence of a read
    cursor (JSON null), not a zero and not a swallow. Any other failure refuses by the core's code.
    """
    answer = room.mark_revisions(kinds=list(_GLOBAL_REV_KINDS))
    if not isinstance(answer, dict):
        raise MarkBridgeError(503, "unknown_coverage", "Room.mark_revisions returned no answer")
    if answer.get("ok") is not True:
        error = answer.get("error") if isinstance(answer.get("error"), dict) else {}
        if str(error.get("code") or "") == "not_found":
            return None, {}
        raise MarkBridgeError(503, str(error.get("code") or "unknown_coverage"),
                              str(error.get("message") or "Room.mark_revisions failed"))
    data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    raw_since = data.get("round_reads_since")
    since = float(raw_since) if isinstance(raw_since, (int, float)) and not isinstance(raw_since, bool) else None
    revisions: dict[str, int] = {}
    raw_revisions = data.get("revisions")
    if isinstance(raw_revisions, dict):
        for kind, value in raw_revisions.items():
            revisions[str(kind)] = int(value) if isinstance(value, (int, float)) else 0
    return since, revisions


def _witness(since: float | None, revisions: dict[str, int]) -> tuple[tuple[str, str], ...]:
    """The revision witness of one mark_meta read (a response marker, never stored)."""
    return (
        ("round_reads_since", "" if since is None else str(since)),
        *tuple((f"rev:{kind}", str(revisions.get(kind, 0))) for kind in _GLOBAL_REV_KINDS),
    )


def read_marks_witness(room: Room) -> tuple[tuple[str, str], ...]:
    """Cheap read-only revision witness for global/turn marks on an already-open Room."""
    since, revisions = _read_revisions(room)
    return _witness(since, revisions)


def _drain_room_marks(
    room: Room,
    *,
    kind: str | None = None,
    subject_prefix: str | None = None,
    subject: str | None = None,
    subjects: Sequence[str] | None = None,
    include_cleared: bool = False,
    include_tag_defs: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Page Room.marks to completion without keeping any store handle open past the caller's finally."""
    items: list[dict[str, Any]] = []
    tag_defs: list[dict[str, Any]] = []
    cursor: str | None = None
    first = True
    while True:
        selection = {"subjects": subjects} if subjects is not None else {}
        answer = room.marks(
            kind=kind,
            subject_prefix=subject_prefix,
            subject=subject,
            include_cleared=include_cleared,
            include_tag_defs=(include_tag_defs and first),
            limit=500,
            cursor=cursor,
            **selection,
        )
        if first and include_tag_defs:
            raw_defs = (answer.get("data") or {}).get("tag_defs") if isinstance(answer, dict) else None
            tag_defs = sorted(
                (
                    {
                        "tag_id": str(entry["tag_id"]),
                        "name": str(entry["name"]),
                        "color": str(entry["color"]),
                        "created_at": float(entry.get("created_at") or 0.0),
                    }
                    for entry in raw_defs or []
                    if isinstance(entry, dict) and entry.get("tag_id")
                ),
                key=lambda entry: (entry["created_at"], entry["tag_id"]),
            )
        first = False
        items.extend(_answer_items(answer, "Room.marks"))
        if not answer.get("has_more") or not answer.get("next_cursor"):
            return items, tag_defs
        cursor = str(answer["next_cursor"])


def _drain_room_notes(
    room: Room, *, subject_kind: str | None = None, subject_prefix: str | None = None,
) -> list[dict[str, Any]]:
    """Page only the requested live, non-empty note subjects through the existing Room reader."""
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        selection = {"subject_prefix": subject_prefix} if subject_prefix is not None else {}
        answer = room.notes(subject_kind=subject_kind, state="live", include_empty=False,
                            include_parts=False, limit=500, cursor=cursor, **selection)
        items.extend(_answer_items(answer, "Room.notes"))
        if not answer.get("has_more") or not answer.get("next_cursor"):
            return items
        cursor = str(answer["next_cursor"])


def _empty_program_marks() -> dict[str, Any]:
    return {"starred": False, "keep": False, "pinned": False, "bookmarked": False, "tags": []}


def _empty_session_marks() -> dict[str, Any]:
    return {"starred": False, "pinned": False, "name": None, "manager_session": None, "tags": []}


def _fold_session_rows(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        subject = str(row.get("subject") or "")
        if not subject.startswith("session:"):
            continue
        sid = subject[len("session:"):]
        entry = out.setdefault(sid, _empty_session_marks())
        kind = row.get("kind")
        if kind == "star":
            entry["starred"] = True
        elif kind == "showcase":
            entry["pinned"] = True
        elif kind == "name":
            value = row.get("value")
            if isinstance(value, str) and value.strip():
                entry["name"] = value.strip()
            meta = row.get("meta")
            if isinstance(meta, dict) and meta.get("manager_session"):
                entry["manager_session"] = str(meta["manager_session"])
        elif kind == "tag":
            tag_id = str(row.get("value") or "")
            if tag_id and tag_id not in entry["tags"]:
                entry["tags"].append(tag_id)
    return out


# @beacon[
#   id=opc-v2@read_global_marks,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=Read global marks or the caller's exact selected program/session subjects through the same Room marks reader before hydration. Preserve complete unfiltered defaults, empty selections, shared tag definitions and revision witnesses; an absent store or failed page never becomes an empty successful inventory.,
# ]
def read_global_marks(engine_db_path: Path | str | None | Any = USE_DEFAULT_ENGINE_DB, *,
                      room: Room | None = None, program_ids: Sequence[str] | None = None,
                      session_ids: Sequence[str] | None = None) -> dict[str, Any]:
    """Active marks for the requested identities; None retains the complete family and [] selects none."""
    own = room is None
    if room is None:
        room = open_room(engine_db_path)
    try:
        program_subjects = [f"program:{pid}" for pid in program_ids] if program_ids is not None else None
        session_subjects = [session_subject(sid) for sid in session_ids] if session_ids is not None else None
        program_rows, tag_defs = _drain_room_marks(
            room, subject_prefix="program:", subjects=program_subjects, include_tag_defs=True,
        )
        session_rows, _ = _drain_room_marks(room, subject_prefix="session:", subjects=session_subjects)
        since, revisions = _read_revisions(room)
    finally:
        if own:
            room.store.close()
    witness = _witness(since, revisions)
    valid_tag_ids = {entry["tag_id"] for entry in tag_defs}
    programs: dict[str, dict[str, Any]] = {}
    for row in program_rows:
        subject = str(row.get("subject") or "")
        if not subject.startswith("program:"):
            continue
        handle = subject[len("program:"):]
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
            tag_id = str(row.get("value") or "")
            if tag_id and (not valid_tag_ids or tag_id in valid_tag_ids) and tag_id not in entry["tags"]:
                entry["tags"].append(tag_id)
    sessions = _fold_session_rows(session_rows)
    for entry in sessions.values():
        if valid_tag_ids:
            entry["tags"] = [tag for tag in entry["tags"] if tag in valid_tag_ids]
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
#   comment=Read one session's marks and, when requested, its turn marks through Room. Metadata and ordinary turns callers omit the unused turn-mark drain; conversation rounds and explicit mark reads retain it. Shared tag definitions, recorded names and revision/error semantics stay unchanged.,
# ]
def read_session_marks(engine_db_path: Path | str | None | Any, sid: str, *,
                       room: Room | None = None, include_turns: bool = True) -> dict[str, Any]:
    """One conversation's session marks, with turn marks only when the caller consumes them."""
    session_subject_value = session_subject(sid)
    clean_sid = session_subject_value[len("session:"):]
    own = room is None
    if room is None:
        room = open_room(engine_db_path)
    try:
        if include_turns:
            turn_rows, tag_defs = _drain_room_marks(room, subject_prefix=f"turn:{clean_sid}@", include_tag_defs=True)
            session_rows, _ = _drain_room_marks(room, subject=session_subject_value)
        else:
            turn_rows = []
            session_rows, tag_defs = _drain_room_marks(
                room, subject=session_subject_value, include_tag_defs=True,
            )
        since, _revisions = _read_revisions(room)
    finally:
        if own:
            room.store.close()
    valid_tag_ids = {entry["tag_id"] for entry in tag_defs}
    turns: dict[str, dict[str, Any]] = {}
    for row in turn_rows:
        subject = str(row.get("subject") or "")
        entry = turns.setdefault(subject, {"read": None, "starred": False, "tags": []})
        kind = row.get("kind")
        if kind == "read":
            entry["read"] = row.get("value") == "1"
        elif kind == "star":
            entry["starred"] = True
        elif kind == "tag":
            tag_id = str(row.get("value") or "")
            if tag_id and (not valid_tag_ids or tag_id in valid_tag_ids) and tag_id not in entry["tags"]:
                entry["tags"].append(tag_id)
    session_entry = _fold_session_rows(session_rows).get(clean_sid) or _empty_session_marks()
    if valid_tag_ids:
        session_entry["tags"] = [tag for tag in session_entry["tags"] if tag in valid_tag_ids]
    return {
        "ok": True,
        "available": True,
        "session_id": clean_sid,
        "round_reads_since": since,
        "tag_defs": tag_defs,
        "session": session_entry,
        "turns": turns,
    }


# @beacon[
#   id=opc-v2@read_turn_items,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=Read all turn items or one conversation's exact turn-subject prefix through Room marks and notes before hydration. Retain cleared-star metadata without inventing stars and select names only for the actual resulting item sessions. One request and Room, with no cache or lost global inventory.,
# ]
def read_turn_items(engine_db_path: Path | str | None | Any = USE_DEFAULT_ENGINE_DB, *,
                    room: Room | None = None, session_id: str | None = None) -> dict[str, Any]:
    """Starred, noted and tagged turn items in the requested conversation scope, or all conversations."""
    clean_sid = session_subject(session_id)[len("session:"):] if session_id is not None else None
    turn_prefix = f"turn:{clean_sid}@" if clean_sid is not None else "turn:"
    own = room is None
    if room is None:
        room = open_room(engine_db_path)
    try:
        star_rows, tag_defs = _drain_room_marks(room, kind="star", subject_prefix=turn_prefix,
                                               include_cleared=True, include_tag_defs=True)
        tag_rows, _ = _drain_room_marks(room, kind="tag", subject_prefix=turn_prefix)
        note_rows = _drain_room_notes(
            room, subject_kind="turn", subject_prefix=turn_prefix if clean_sid is not None else None,
        )
        since, revisions = _read_revisions(room)
        items = _fold_turn_item_rows(star_rows, tag_rows, note_rows, tag_defs)
        item_subjects = list(dict.fromkeys(session_subject(item["session_id"]) for item in items.values()))
        name_rows, _ = _drain_room_marks(
            room, kind="name", subject_prefix="session:", subjects=item_subjects,
        )
    finally:
        if own:
            room.store.close()
    return {
        "available": True,
        "tag_defs": tag_defs,
        "round_reads_since": since,
        "session_names": _fold_session_rows(name_rows),
        "items": items,
        "witness": _witness(since, revisions),
    }


def _fold_turn_item_rows(star_rows, tag_rows, note_rows, tag_defs) -> dict[str, dict[str, Any]]:
    """Fold the existing retained item semantics before selecting the names those items actually use."""
    valid_tag_ids = {entry["tag_id"] for entry in tag_defs}
    items: dict[str, dict[str, Any]] = {}
    cleared_star_meta: dict[str, dict[str, Any]] = {}

    def ensure_item(subject: str) -> dict[str, Any] | None:
        if not subject.startswith("turn:") or "@" not in subject:
            return None
        sid = subject[len("turn:"):].partition("@")[0]
        if not sid:
            return None
        return items.setdefault(subject, {
            "subject": subject,
            "session_id": sid,
            "starred": False,
            "set_at": None,
            "meta": {},
            "note": "",
            "noted_at": None,
            "note_version": None,
            "tags": [],
        })

    for row in star_rows:
        subject = str(row.get("subject") or "")
        extracted = _extract_turn_meta(row.get("meta"))
        if row.get("cleared_at") is not None:
            if extracted:
                cleared_star_meta[subject] = extracted
            continue
        entry = ensure_item(subject)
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
        noted_at = row.get("noted_at") or row.get("updated_at") or row.get("created_at")
        entry["noted_at"] = float(noted_at) if isinstance(noted_at, (int, float)) else None
        entry["note_version"] = int(row["version"]) if isinstance(row.get("version"), int) else None
        if not entry["meta"]:
            cap_meta = _extract_turn_meta(row.get("capture_meta"))
            if cap_meta:
                entry["meta"] = cap_meta
    for row in tag_rows:
        entry = ensure_item(str(row.get("subject") or ""))
        if entry is None:
            continue
        tag_id = str(row.get("value") or "")
        if tag_id and (not valid_tag_ids or tag_id in valid_tag_ids) and tag_id not in entry["tags"]:
            entry["tags"].append(tag_id)
        if not entry["meta"]:
            tag_meta = _extract_turn_meta(row.get("meta"))
            if tag_meta:
                entry["meta"] = tag_meta
    for subject, entry in items.items():
        if not entry["meta"] and subject in cleared_star_meta:
            entry["meta"] = cleared_star_meta[subject]
    return items


def _extract_turn_meta(meta: Any) -> dict[str, Any]:
    """The bounded display hints a turn's own mark recorded, verbatim (never worked out again)."""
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
    if any(out[key] for key in ("role", "time", "excerpt", "backend", "label")) or out["seq"] is not None:
        return out
    return {}


# --------------------------------------------------------------------------- write via MarkStore


def _valid_display_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.strip()
    if not name or len(name) > NAME_LIMIT or any(ord(char) < 32 or ord(char) == 127 for char in name):
        return None
    return name


def _valid_tag_name(value: Any) -> str:
    name = " ".join(value.split()) if isinstance(value, str) else ""
    if not name or len(name) > TAG_NAME_MAX or not name.isprintable():
        raise MarkBridgeError(400, "schema", f"a tag name is 1 to {TAG_NAME_MAX} printable characters on one line")
    return name


def _build_capture_meta(fields: Any) -> dict[str, Any] | None:
    """An explicit allowlisted capture_meta dict bounded to CAPTURE_META_MAX_BYTES UTF-8 bytes."""
    meta = _extract_turn_meta(fields)
    if not meta:
        return None
    meta = {key: value for key, value in meta.items() if value is not None and (key != "label" or bool(value))}
    if not meta:
        return None

    def encoded_len(obj: dict[str, Any]) -> int:
        return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8"))

    if encoded_len(meta) <= CAPTURE_META_MAX_BYTES:
        return meta
    meta = dict(meta)
    if isinstance(meta.get("label"), dict):
        meta["label"] = dict(meta["label"])
    for key in ("excerpt", "label"):
        while encoded_len(meta) > CAPTURE_META_MAX_BYTES and key in meta:
            value = meta[key]
            if isinstance(value, str) and value:
                meta[key] = value[: len(value) // 2]
            elif isinstance(value, dict) and value:
                largest = max(value, key=lambda name: len(json.dumps(value[name], ensure_ascii=False)))
                text = value[largest]
                if isinstance(text, str) and len(text) > 1:
                    value[largest] = text[: len(text) // 2]
                else:
                    value.pop(largest)
                if not value:
                    meta.pop(key)
            else:
                meta.pop(key)
    while encoded_len(meta) > CAPTURE_META_MAX_BYTES and meta:
        meta.pop(max(meta, key=lambda name: len(json.dumps(meta[name], ensure_ascii=False))))
    return meta or None


def _engine_of(room: Room, sid: str) -> str:
    """The session's own recorded engine, for a capture the client supplied without one."""
    answer = room.session(sid)
    if not (isinstance(answer, dict) and answer.get("ok") is True and isinstance(answer.get("data"), dict)):
        code = "unknown_coverage"
        message = f"session {sid} not found"
        if isinstance(answer, dict):
            error = answer.get("error") if isinstance(answer.get("error"), dict) else {}
            code = str(error.get("code") or code)
            message = str(error.get("message") or message)
        raise MarkBridgeError(404 if code == "not_found" else 503, code, message)
    engine = answer["data"].get("engine")
    if not isinstance(engine, str):
        raise MarkBridgeError(503, "unknown_engine", f"session {sid} records no engine")
    return engine


def _capture_from_client(subject: str, engine: str, capture: dict[str, Any], now: float) -> tuple[dict[str, Any], dict[str, Any]]:
    """The V1 fields and body a client's own capture carries (the browser already holds the turn)."""
    sid = subject[len("turn:"):].partition("@")[0]
    role = str(capture.get("role") or "assistant")
    text = str(capture.get("text") or "")
    seq = int(capture.get("seq") or 0)
    ts_ms = capture.get("ts")
    seconds = float(ts_ms) / 1000.0 if isinstance(ts_ms, (int, float)) and ts_ms > 0 else now
    session_key = f"{engine}:{sid}"
    fields = {
        "kind": "message",
        "role": role,
        "time": seconds,
        "excerpt": text[:EXCERPT_LIMIT],
        "availability": "complete",
        "session": session_key,
        "backend": engine,
        "seq": seq,
        "label": {},
        "completeness": "full",
    }
    body = {
        "schemaVersion": 1,
        "key": addresses.to_wire(subject, engine=engine),
        "kind": "message",
        "role": role,
        "text": text,
        "textBytes": len(text.encode("utf-8")),
        "parts": None,
        "time": seconds,
        "model": None,
        "effort": None,
        "savedAt": now,
        "completeness": "full",
        "source": {"backend": engine, "session": session_key, "seq": seq},
    }
    return fields, body


def _capture_for(
    subject: str,
    *,
    room: Room,
    capture: Callable[[str], dict[str, Any] | None] | None,
    fallback: Any,
    now: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The captured copy for one turn: the caller's conversation projection, else the client's own capture."""
    if capture is not None:
        built = capture(subject)
        if isinstance(built, dict) and isinstance(built.get("fields"), dict) and isinstance(built.get("body"), dict):
            return built["fields"], built["body"]
    if isinstance(fallback, dict) and isinstance(fallback.get("text"), str):
        sid = subject[len("turn:"):].partition("@")[0]
        return _capture_from_client(subject, _engine_of(room, sid), fallback, now)
    raise MarkBridgeError(404, "missing", f"turn not found for capture: {subject}")


def _star_turn(
    marks: MarkStore,
    subject: str,
    *,
    room: Room,
    capture: Callable[[str], dict[str, Any] | None] | None,
    fallback: Any,
    now: float,
    active: bool,
    retained: bool,
) -> str:
    """Star a conversation turn with V1 ItemStars semantics (restore a retained row, or capture once)."""
    note_id = subject[len("turn:"):]
    if active:
        return "existing"
    if retained:
        marks.set_mark(subject, "star", preserve_set_at=True)
        return "restored"
    fields, body = _capture_for(subject, room=room, capture=capture, fallback=fallback, now=now)
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    capture_meta = _build_capture_meta(fields)

    def commit(store: MarkStore) -> None:
        store.set_mark(subject, "star", meta=dict(fields))
        store.put_note("turn", note_id, text="", captured=raw, captured_sha256=digest, capture_meta=capture_meta)

    marks.batch(commit)
    return "captured"


def _star_program_or_session(marks: MarkStore, subject: str, on: bool, row: dict[str, Any] | None) -> bool:
    """Star or unstar a program/session 1:1 with scripts/oc_pins.py from Room pre-state."""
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
#   comment=Applies one validated V2 mark or turn-note write directly through engine.mark.MarkStore: pre-state through one request-scoped Room.marks, then read/unread, stars (with the caller's own captured copy), C8 notes, showcase pins, bookmarks, keep, shared tags, session names, batch_read and create_tag; a typed store or address failure is answered by its own class, never swallowed.,
# ]
def mutate_mark(
    engine_db_path: Path | str | None | Any,
    payload: dict[str, Any],
    *,
    capture: Callable[[str], dict[str, Any] | None] | None = None,
    clock=time.time,
) -> dict[str, Any]:
    """Apply one mark write through MarkStore, reading pre-state through Room."""
    if not isinstance(payload, dict):
        raise MarkBridgeError(400, "schema", "mark payload must be a JSON object")
    marks = _open_mark_store(engine_db_path, clock=clock)
    room: Room | None = None
    try:
        room = open_room(engine_db_path)
        now = float(clock())
        action = payload.get("action")

        if action == "batch_read":
            raw_sid = payload.get("session")
            items = payload.get("items")
            if not isinstance(raw_sid, str) or not isinstance(items, dict) or not 1 <= len(items) <= BATCH_READ_LIMIT:
                raise MarkBridgeError(400, "schema", f"batch_read takes session and 1..{BATCH_READ_LIMIT} items")
            session_subject_value = session_subject(raw_sid)
            clean_sid = session_subject_value[len("session:"):]
            prefix = f"turn:{clean_sid}@"
            checked: list[tuple[str, bool | None]] = []
            for subject, value in items.items():
                if not isinstance(subject, str) or not subject.startswith(prefix):
                    raise MarkBridgeError(400, "schema", f"every subject must belong to {prefix}")
                try:
                    addresses.validate_subject(subject)
                except MarkAddressError as exc:
                    raise MarkBridgeError(400, "schema", str(exc)) from None
                if value is not None and type(value) is not bool:
                    raise MarkBridgeError(400, "schema", "read value must be true, false, or null")
                checked.append((subject, value))

            def commit_batch(store: MarkStore) -> None:
                for subject, value in checked:
                    if value is None:
                        store.clear_mark(subject, "read", retain=False)
                    else:
                        store.set_mark(subject, "read", value="1" if value else "0", preserve_set_at=False)

            marks.batch(commit_batch)
            return {"ok": True, "action": "batch_read", "session": clean_sid, "updated": len(checked),
                    "scope": "turn"}

        if action == "create_tag":
            name = _valid_tag_name(payload.get("name"))
            color = str(payload.get("color") or "gray").strip().lower()
            if color not in TAG_COLORS:
                raise MarkBridgeError(400, "schema", "tag color must be one of " + ", ".join(sorted(TAG_COLORS)))
            existing_ids = {str(entry["tag_id"]) for entry in _room_tag_defs(room, include_cleared=True)}
            tag_id = ""
            for _ in range(32):
                candidate = "".join(secrets.choice(_TAG_ALPHABET) for _ in range(8))
                if candidate not in existing_ids:
                    tag_id = candidate
                    break
            if not tag_id:
                raise MarkBridgeError(500, "internal", "could not allocate a tag id")
            row = marks.put_tag_def(tag_id, name=name, color=color)
            return {"ok": True, "action": "create_tag",
                    "tag_def": {"tag_id": row.tag_id, "name": row.name, "color": row.color,
                                "created_at": row.created_at},
                    "scope": "global"}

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
                state_value: bool | None = None
            elif action == "toggle":
                current = _room_mark(room, subject, "read")
                next_value = not (current is not None and current.get("value") == "1")
                marks.set_mark(subject, "read", value="1" if next_value else "0", preserve_set_at=False)
                state_value = next_value
            else:
                if type(value) is not bool:
                    raise MarkBridgeError(400, "schema", "read set takes a boolean value (or null to clear)")
                marks.set_mark(subject, "read", value="1" if value else "0", preserve_set_at=False)
                state_value = value
            return {"ok": True, "subject": subject, "kind": "read", "value": state_value, "scope": "turn"}

        if kind == "star":
            if subject.startswith("turn:"):
                row = _room_mark(room, subject, "star", include_cleared=True)
                active = row is not None and row.get("cleared_at") is None
                want = (not active) if action == "toggle" else (action == "set")
                if want:
                    how = _star_turn(marks, subject, room=room, capture=capture, fallback=payload.get("capture"),
                                     now=now, active=active, retained=row is not None)
                    return {"ok": True, "subject": subject, "kind": "star", "active": True, "saved": how,
                            "scope": "turn", "turn_items_changed": True}
                marks.clear_mark(subject, "star", retain=True)
                return {"ok": True, "subject": subject, "kind": "star", "active": False, "scope": "turn",
                        "turn_items_changed": True}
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
            current = _room_mark(room, subject, "keep")
            want = (current is None) if action == "toggle" else (action == "set")
            if want:
                marks.set_mark(subject, "keep")
                return {"ok": True, "subject": subject, "kind": "keep", "active": True, "scope": "global"}
            if _room_mark(room, subject, "star") is not None:
                marks.clear_mark(subject, "keep", retain=False)
            return {"ok": True, "subject": subject, "kind": "keep", "active": False, "scope": "global"}

        if kind == "showcase":
            if not subject.startswith(("program:", "session:")):
                raise MarkBridgeError(400, "schema", "showcase pins apply to program: or session: subjects")
            current = _room_mark(room, subject, "showcase")
            want = (current is None) if action == "toggle" else (action == "set")
            if want:
                if current is None:
                    marks.set_mark(subject, "showcase", preserve_set_at=False)
                return {"ok": True, "subject": subject, "kind": "showcase", "active": True, "scope": "global"}
            marks.clear_mark(subject, "showcase", retain=False)
            return {"ok": True, "subject": subject, "kind": "showcase", "active": False, "scope": "global"}

        if kind == "bookmark":
            if not subject.startswith("program:"):
                raise MarkBridgeError(400, "schema", "bookmarks apply to program: subjects only")
            current = _room_mark(room, subject, "bookmark")
            want = (current is None) if action == "toggle" else (action == "set")
            if want:
                if current is None:
                    marks.set_mark(subject, "bookmark", preserve_set_at=False)
                return {"ok": True, "subject": subject, "kind": "bookmark", "active": True, "scope": "global"}
            marks.clear_mark(subject, "bookmark", retain=False)
            return {"ok": True, "subject": subject, "kind": "bookmark", "active": False, "scope": "global"}

        if kind == "tag":
            if not subject.startswith(("turn:", "program:", "session:")):
                raise MarkBridgeError(400, "schema", "tags apply to turn:, program:, or session: subjects")
            if not isinstance(value, str) or not _TAG_ID_RE.fullmatch(value):
                raise MarkBridgeError(400, "schema", "tag value must be a valid tag_id (4..24 lowercase alphanumeric)")
            current = _room_mark(room, subject, "tag", value=value)
            want = (current is None) if action == "toggle" else (action == "set")
            scope = "turn" if subject.startswith("turn:") else "global"
            if want:
                live_defs = {str(entry["tag_id"]) for entry in _room_tag_defs(room)}
                if value not in live_defs:
                    raise MarkBridgeError(404, "missing", f"unknown tag definition: {value}")
                if current is None:
                    tag_meta: dict[str, Any] = {}
                    if subject.startswith("turn:"):
                        if capture is not None:
                            built = capture(subject)
                            if isinstance(built, dict) and isinstance(built.get("fields"), dict):
                                tag_meta = _extract_turn_meta(built["fields"])
                        else:
                            tag_meta = _extract_turn_meta(payload.get("meta"))
                    marks.set_mark(subject, "tag", value=value, meta=tag_meta, preserve_set_at=False)
                return {"ok": True, "subject": subject, "kind": "tag", "value": value, "active": True,
                        "scope": scope}
            marks.clear_mark(subject, "tag", value=value, retain=False)
            return {"ok": True, "subject": subject, "kind": "tag", "value": value, "active": False,
                    "scope": scope}

        if kind == "note":
            if not subject.startswith("turn:"):
                raise MarkBridgeError(400, "schema", "turn notes apply to turn: subjects only")
            note_id = subject[len("turn:"):]
            raw_op = payload.get("operation_id") if "operation_id" in payload else payload.get("operationId")
            operation_id = str(raw_op).strip() if isinstance(raw_op, str) and raw_op.strip() else None
            raw_expected = payload.get("expected_version") if "expected_version" in payload else payload.get("expectedVersion")
            expected_version: int | None = None
            if raw_expected is not None:
                if isinstance(raw_expected, bool) or not isinstance(raw_expected, int):
                    raise MarkBridgeError(400, "schema", "expected_version must be an integer")
                expected_version = raw_expected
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
            raw_text = "" if (action == "clear" or (value is None and parts is None)) else (
                None if (value is None and parts is not None) else str(value))
            if action == "clear" or (base is None and parts is None and (raw_text is None or not raw_text.strip())):
                marks.delete_note("turn", note_id, expected_version=expected_version, operation_id=operation_id)
                return {"ok": True, "subject": subject, "kind": "note", "text": "", "active": False,
                        "scope": "turn", "turn_items_changed": True}
            raw_capture: str | None = None
            capture_sha: str | None = None
            captured_meta: dict[str, Any] | None = None
            try:
                fields, body = _capture_for(subject, room=room, capture=capture, fallback=payload.get("capture"),
                                            now=now)
                raw_capture = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
                capture_sha = hashlib.sha256(raw_capture.encode("utf-8")).hexdigest()
                captured_meta = _build_capture_meta(fields)
            except MarkBridgeError as error:
                if error.code != 404:
                    raise
                raw_capture, capture_sha = None, None
                captured_meta = _build_capture_meta(payload.get("meta"))
            row, outcome = marks.put_note(
                "turn", note_id, text=raw_text, parts=parts, captured=raw_capture,
                captured_sha256=capture_sha, capture_meta=captured_meta, base=base,
                operation_id=operation_id, retry=retry, expected_version=expected_version,
            )
            return {"ok": True, "subject": subject, "kind": "note", "text": row.text,
                    "noted_at": row.noted_at, "version": row.version, "outcome": outcome.outcome,
                    "kept_version_id": outcome.kept_version_id, "revision": outcome.snapshot_revision,
                    "active": bool(row.text.strip()), "scope": "turn", "turn_items_changed": True}

        if kind == "name":
            if not subject.startswith("session:"):
                raise MarkBridgeError(400, "schema", "session names apply to session: subjects only")
            existing = _room_mark(room, subject, "name")
            meta = existing.get("meta") if isinstance(existing, dict) else None
            kept_manager = (
                str(meta["manager_session"])
                if isinstance(meta, dict) and meta.get("manager_session")
                else None
            )
            clearing = action == "clear" or value is None or (isinstance(value, str) and not value.strip())
            if clearing:
                if kept_manager:
                    marks.set_mark(subject, "name", value="", meta={"manager_session": kept_manager},
                                   preserve_set_at=False)
                else:
                    marks.clear_mark(subject, "name", retain=False)
                return {"ok": True, "subject": subject, "kind": "name", "value": None, "scope": "global"}
            clean = _valid_display_name(value)
            if clean is None:
                raise MarkBridgeError(400, "schema", f"a session name is 1..{NAME_LIMIT} printable characters")
            marks.set_mark(subject, "name", value=clean,
                           meta={"manager_session": kept_manager} if kept_manager else {},
                           preserve_set_at=False)
            return {"ok": True, "subject": subject, "kind": "name", "value": clean, "scope": "global"}

        raise MarkBridgeError(400, "schema", f"unsupported mark kind: {kind!r}")
    except MarkConflictError as exc:
        raise MarkBridgeError(409, "conflict", str(exc)) from None
    except MarkNotFoundError as exc:
        raise MarkBridgeError(404, "missing", str(exc)) from None
    except (MarkAddressError, ValueError) as exc:
        raise MarkBridgeError(400, "schema", str(exc)) from None
    except StoreError as exc:
        raise MarkBridgeError(503, type(exc).__name__, str(exc)) from None
    finally:
        if room is not None:
            room.store.close()
        marks.close()
