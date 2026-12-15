"""Typed ``crunch_overlay:boom`` ladder reader over ``Room.allocator_ladders`` (U6-P12).

Reads only enabled ``crunch_overlay:boom`` ladder rows from ``engine.sqlite3`` through ``Room``
and merges strictly the three declared tiers (``preferred``, ``acceptable``, ``last_resort``).
Leaves ``page`` unchanged only on a clean ``ok: true`` Room answer with zero enabled boom overlay
rows; any store open/admission error or Room error envelope raises loudly.
"""
from __future__ import annotations

TIERS = ("preferred", "acceptable", "last_resort")


def _engine_answer(*, room=None, **kwargs) -> dict:
    """Read one ``Room.allocator_ladders`` answer; raise ``StoreError`` on any store or Room failure."""
    from engine.room import Room
    from engine.store import StoreError

    owns_room = room is None
    active_room = Room.open() if owns_room else room
    try:
        answer = active_room.allocator_ladders(**kwargs)
    finally:
        if owns_room and active_room is not None:
            active_room.store.close()
    if not isinstance(answer, dict):
        raise StoreError(f"Room.allocator_ladders returned invalid envelope: {type(answer).__name__}")
    if answer.get("error") or answer.get("ok") is False:
        err = answer.get("error")
        if isinstance(err, dict):
            code = err.get("code") or answer.get("code") or "room_error"
            message = err.get("message") or answer.get("message") or str(err)
        else:
            code = answer.get("code") or "room_error"
            message = answer.get("message") or str(err or "Room.allocator_ladders failed")
        raise StoreError(f"Room.allocator_ladders failed ({code}): {message}")
    return answer


def _has_boom_overlay(*, room=None) -> bool:
    """Return True iff ``engine.sqlite3`` holds any enabled ``crunch_overlay:boom`` ladder row."""
    from engine.store import StoreError

    answer = _engine_answer(room=room, overlay_scope=None, resolved=False)
    items = answer.get("items")
    if items is None and isinstance(answer.get("data"), dict):
        items = answer["data"].get("items")
    if not isinstance(items, list):
        raise StoreError("Room.allocator_ladders(resolved=False) returned non-list items")
    return any(
        isinstance(row, dict)
        and row.get("scope_kind") == "crunch_overlay"
        and row.get("scope_key") == "boom"
        and bool(row.get("enabled"))
        for row in items
    )


def _boom_ladders(*, room=None) -> dict | None:
    """Return resolved ``crunch_overlay:boom`` ladders, or None on clean ok=True with zero enabled rows."""
    from engine.store import StoreError

    if not _has_boom_overlay(room=room):
        return None
    answer = _engine_answer(room=room, overlay_scope="boom", resolved=True)
    data = answer.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("ladders"), dict):
        raise StoreError("Room.allocator_ladders(overlay_scope='boom', resolved=True) missing data.ladders")
    return data["ladders"]


# @beacon[
#   id=claude-crunch@ladders,
#   slice_labels=opc-boom,opc-allocator,
#   kind=ast,
#   comment=Read enabled crunch_overlay:boom ladders via Room.allocator_ladders and merge strictly the three tiers (preferred, acceptable, last_resort) onto page; returns page unchanged only on a clean ok=True answer with zero enabled boom overlay rows, failing loudly on any store or Room error with zero retired file reads.,
# ]
def ladders(page: dict | None = None, *, room=None) -> dict:
    """Apply enabled ``crunch_overlay:boom`` ladders from Room onto ``page`` (three tiers only)."""
    base = dict(page or {})
    resolved = _boom_ladders(room=room)
    if resolved is None:
        return base
    out = dict(base)
    for name, entry in resolved.items():
        if not isinstance(entry, dict):
            continue
        current = base.get(name) if isinstance(base.get(name), dict) else {}
        merged = {key: value for key, value in current.items() if key not in TIERS}
        merged.update({tier: list(entry.get(tier) or ()) for tier in TIERS})
        out[name] = merged
    return out
