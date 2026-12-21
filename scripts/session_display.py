"""Pure display formatting for Room session rows (Destination 2, U9-P1).

Projects display fields strictly from fields already carried by a Room.session
row or archived History record. Pure display formatting with no legacy meta rules,
no prefix-to-engine inference, and no host or file reads.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Mapping
import uuid


_PROGRAM_CORE_RE = re.compile(r"\[ap:([A-Z0-9]{6})\]")


def canonical_uuid(value: Any) -> bool:
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def execution_uuid(execution: Any) -> str | None:
    """Syntax-only UUID extraction from a canonical host execution id, else None."""
    if not isinstance(execution, str) or "-" not in execution:
        return None
    _, _, tail = execution.partition("-")
    return tail if canonical_uuid(tail) else None


def _agy_url_epoch(raw_epoch: Any) -> str:
    """Deterministic URL/validator-safe fileEpoch from a recorded epoch token."""
    if not isinstance(raw_epoch, str) or not raw_epoch:
        return "agy1_empty"
    return "agy1_" + hashlib.sha256(raw_epoch.encode("utf-8")).hexdigest()[:32]


def normalize_agy_record(record: Any) -> Any:
    """Project a Room or History Antigravity session record without inferring engine from id prefix."""
    if not isinstance(record, Mapping):
        return record
    engine = record.get("engine") or record.get("backend")
    if engine != "antigravity":
        return dict(record)
    out = dict(record)
    out["engine"] = "antigravity"
    out["backend"] = "antigravity"
    sid = out.get("id") or out.get("execution_id")
    host_uid = out.get("host_uuid") or out.get("native_uuid") or execution_uuid(sid)
    if host_uid:
        out["host_uuid"] = host_uid
        out["native_uuid"] = host_uid
    if "started_at" in out and "first_launched_at" not in out and out["started_at"] is not None:
        out["first_launched_at"] = out["started_at"]
    return out


def _label(record: Mapping[str, Any], sid: str | None = None) -> str:
    """Recorded label/title when present; otherwise the session id or 'not recorded'."""
    for key in ("label", "title"):
        value = record.get(key)
        if isinstance(value, str) and value.strip() and len(value.encode("utf-8")) <= 4096:
            return value.strip()
    ident = record.get("id") or record.get("execution_id") or sid
    return ident if isinstance(ident, str) and ident else "not recorded"


def _program_core(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    match = _PROGRAM_CORE_RE.fullmatch(value.strip())
    if match:
        return match.group(1)
    text = value.strip()
    return text if re.fullmatch(r"[A-Z0-9]{6}", text) else None


def _display_role(record: Mapping[str, Any]) -> str:
    """Display role read strictly from the Room session row's recorded `role` field."""
    role = record.get("role")
    if isinstance(role, str) and role.strip():
        return role.strip()
    return "not recorded"


def _lineage(record: Mapping[str, Any]) -> dict[str, Any] | None:
    """Lineage projection strictly from Room.session fields (`program`, `role`, `parent`, `seat_number`, `label`)."""
    core = _program_core(record.get("program"))
    role = _display_role(record)
    parent = record.get("parent") if isinstance(record.get("parent"), str) and record.get("parent") else None
    seat_number = record.get("seat_number")
    if core is None and parent is None and role == "not recorded":
        return None
    lineage: dict[str, Any] = {"kind": role}
    if core is not None:
        lineage["program"] = core
    if type(seat_number) is int and 1 <= seat_number <= 999:
        lineage["conductorN"] = seat_number
    if parent is not None:
        lineage["parent"] = parent
    label = record.get("label")
    if isinstance(label, str) and label.strip() and len(label.encode("utf-8")) <= 4096:
        lineage["title"] = label.strip()
    return lineage


# @beacon[
#   id=opc@format_room_session,
#   slice_labels=opc-history,opc-memory,
#   kind=ast,
#   comment=Pure Room-session display projection includes live state, activity and purge facts beside identity, process, shows and lineage, without meta rules, inferred engine identity or native reads.,
# ]
def format_room_session(record: Mapping[str, Any]) -> dict[str, Any]:
    """Format one Room.session row for display strictly from its recorded fields."""
    row = normalize_agy_record(record)
    sid = row.get("id") or row.get("execution_id")
    engine = row.get("engine") or row.get("backend")
    uid = row.get("engine_session_id") or row.get("native_uuid") or row.get("host_uuid") or execution_uuid(sid)
    login = row.get("login")
    fields: dict[str, Any] = {
        "id": sid,
        "uuid": uid,
        "title": _label(row, sid=sid if isinstance(sid, str) else None),
        "engine": engine if isinstance(engine, str) and engine else "not recorded",
        "role": _display_role(row),
        "displayRole": _display_role(row),
        "roleSource": "room",
        "executionId": sid,
        "generation": row.get("generation"),
        "model": row.get("model"),
        "shows": row.get("shows"),
        "process": row.get("process"),
        "login": login if isinstance(login, str) and login else "not recorded",
        "started_at": row.get("started_at"),
        "live_state": row.get("live_state"),
        "last_activity_at": row.get("last_activity_at"),
        "purge_state": row.get("purge_state"),
    }
    if isinstance(engine, str) and engine:
        fields["backend"] = engine
    if isinstance(login, str) and login:
        fields["account"] = {"label": login}
    lineage = _lineage(row)
    if lineage:
        fields["lineage"] = lineage
    if isinstance(row.get("socket"), str) and len(row["socket"]) <= 128:
        fields["socket"] = row["socket"]
    if isinstance(row.get("label"), str) and row["label"].strip():
        fields["sessionLabel"] = row["label"].strip()
    return fields


def host_row_fields(record: Mapping[str, Any], placed: Any = None) -> dict[str, Any]:
    """Alias for format_room_session; `placed` is ignored (Room carries all lineage directly)."""
    del placed
    return format_room_session(record)
