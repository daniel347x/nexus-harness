"""Meta-owned active session reference reads on Room's single read-only snapshot."""
from __future__ import annotations

import re


def _canon_ap(raw) -> str | None:
    """Normalize a bare or bracketed AP core to the same handle stored on indexed sessions."""
    core = str(raw or "").strip()
    if core[:4].lower() == "[ap:":
        core = core[4:]
    if core.endswith("]"):
        core = core[:-1]
    core = core.upper()
    return f"[ap:{core}]" if re.fullmatch(r"[A-Z0-9]{2,}", core) else None


# @beacon[
#   id=engine-meta@read_active_session_references,
#   slice_labels=opc-room-api,opc-history,
#   kind=ast,
#   comment=Read the required-table witness and complete active session union on the caller's one snapshot. Meta owns all static SQL and canonical socket joins over prog_conductor_items, meta_legs, meta_sessions and seats_tenures; missing tables return no partial union and unreadable tables propagate to Room's unknown_coverage envelope.,
# ]
def read_active_session_references(snapshot) -> tuple[list[str], dict]:
    """Return missing tables and reference data without opening another snapshot or writing the store."""
    required = ("prog_conductor_items", "meta_legs", "meta_sessions", "seats_tenures")
    present = {r["name"] for r in snapshot.read(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
        "('prog_conductor_items','meta_legs','meta_sessions','seats_tenures')")}
    missing = sorted(set(required) - present)
    if missing:
        return missing, {"sessions": [], "by_source": {
            "conductor_items": [], "open_legs": [], "open_tenures": []}}
    conductor_items, open_legs, open_tenures = set(), set(), set()
    ci_sockets, leg_sockets = set(), set()
    for row in snapshot.read("SELECT session_id, socket_ap FROM prog_conductor_items WHERE status = 'open'"):
        if row["session_id"]:
            conductor_items.add(row["session_id"])
        socket = _canon_ap(row["socket_ap"])
        if socket:
            ci_sockets.add(socket)
    # Train 2 W6-Engine-Typed @c89c6357 join statically adds result_execution_id here.
    for row in snapshot.read("SELECT socket, execution_id, worker FROM meta_legs "
                             "WHERE status IN ('dispatched', 'running', 'partial')"):
        open_legs.update(row[k] for k in ("execution_id", "worker") if row[k])
        socket = _canon_ap(row["socket"])
        if socket:
            leg_sockets.add(socket)
    all_sockets = sorted(ci_sockets | leg_sockets)
    for start in range(0, len(all_sockets), 500):
        chunk = all_sockets[start:start + 500]
        marks = ",".join("?" for _ in chunk)
        for row in snapshot.read("SELECT id, socket FROM meta_sessions WHERE socket IN (" + marks + ")", chunk):
            if row["id"] and row["socket"] in ci_sockets:
                conductor_items.add(row["id"])
            if row["id"] and row["socket"] in leg_sockets:
                open_legs.add(row["id"])
    for row in snapshot.read("SELECT session FROM seats_tenures WHERE state = 'open' AND session IS NOT NULL"):
        if row["session"]:
            open_tenures.add(row["session"])
    return [], {"sessions": sorted(conductor_items | open_legs | open_tenures),
                "by_source": {"conductor_items": sorted(conductor_items), "open_legs": sorted(open_legs),
                              "open_tenures": sorted(open_tenures)}}
