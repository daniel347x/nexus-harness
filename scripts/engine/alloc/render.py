"""One-way allocator presenters: post-commit Workflowy mirrors and the one-way steer formatter.

The allocator's SQLite step-4 tables are the sole authority, read strictly through Room. Mirrors render
strictly after a committed SQLite transaction with their HTTP push running outside every SQLite
transaction: a mirror failure never rolls back a commit and nothing reads a mirror back.
"""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timezone
import inspect
import json

from .store import CoverageError

MIRROR_HANDLES = {"queue": "[ap:153CP4]", "ladders": "[ap:UM3CSW]"}


class MirrorCoverageError(CoverageError):
    """Raised when a Room read feeding an allocator mirror returns a non-ok envelope."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _iso(at) -> str:
    """One epoch second as a UTC ISO-8601 instant."""
    return datetime.fromtimestamp(float(at), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _text(value) -> str:
    """One display string as a double-quoted YAML scalar (JSON quoting is valid YAML)."""
    return json.dumps("" if value is None else str(value), ensure_ascii=False)


def _list(values) -> str:
    return "[" + ", ".join(_text(value) for value in values or ()) + "]"


def _bool_or_unrecorded(value) -> str:
    if value is None:
        return "not recorded"
    return "true" if value else "false"


def _as_room(room_or_store):
    """Accept a Room directly or wrap a Store via Room.over(store)."""
    if hasattr(room_or_store, "allocator_queue") or hasattr(room_or_store, "allocator_ladders"):
        return room_or_store
    from ..room import Room

    return Room.over(room_or_store)


def _snapshot_scope(room):
    """Share one read-only snapshot across multi-call Room reads when a real Store is attached."""
    store = getattr(room, "store", None)
    if store is not None and hasattr(store, "read_snapshot"):
        return store.read_snapshot()
    return nullcontext()


def _room_items(answer, *, query: str) -> list[dict]:
    """Unpack one Room envelope's items; fail loudly on any non-ok or malformed envelope."""
    if not isinstance(answer, dict) or answer.get("ok") is not True or answer.get("error"):
        err = answer.get("error") if isinstance(answer, dict) else None
        if isinstance(err, dict):
            code = str(err.get("code") or answer.get("code") or "unknown_coverage")
            message = str(err.get("message") or answer.get("message") or f"{query} failed")
        elif isinstance(answer, dict):
            code = str(answer.get("code") or "unknown_coverage")
            message = str(err or answer.get("message") or f"{query} failed")
        else:
            code = "unknown_coverage"
            message = f"{query} returned invalid Room envelope: {answer!r}"
        raise MirrorCoverageError(code, f"{query} ({code}): {message}")
    items = answer.get("items")
    if items is None and isinstance(answer.get("data"), dict):
        items = answer["data"].get("items")
    if not isinstance(items, list):
        raise MirrorCoverageError("unknown_coverage", f"{query} returned non-list items")
    return [dict(row) for row in items if isinstance(row, dict)]


def queue_snapshot(room_or_store) -> dict:
    """The committed queue generation a mirror renders, read strictly through Room."""
    room = _as_room(room_or_store)
    with _snapshot_scope(room):
        queue = _room_items(room.allocator_queue(include_removed=False), query="Room.allocator_queue")
        holds = _room_items(room.allocator_holds(active_only=True), query="Room.allocator_holds")
        spikes = _room_items(room.allocator_spikes(active_only=False), query="Room.allocator_spikes")
    blockers = {
        row["hold_id"]: list(row.get("blockers") or ())
        for row in holds
        if row.get("hold_id")
    }
    programs = {
        row["spike_id"]: list(row.get("programs") or ())
        for row in spikes
        if row.get("spike_id")
    }
    families = {
        row["spike_id"]: list(row.get("families") or ())
        for row in spikes
        if row.get("spike_id")
    }
    return {
        "queue": queue,
        "holds": holds,
        "blockers": blockers,
        "spikes": spikes,
        "spike_programs": programs,
        "spike_families": families,
    }


def ladders_snapshot(room_or_store) -> dict:
    """The committed global ladder generation a mirror renders, read strictly through Room."""
    room = _as_room(room_or_store)
    with _snapshot_scope(room):
        raw = _room_items(room.allocator_ladders(resolved=False), query="Room.allocator_ladders")
    ladders = sorted(
        (row for row in raw if row.get("scope_kind") == "global"),
        key=lambda row: (str(row.get("ladder_name") or ""), str(row.get("ladder_id") or "")),
    )
    rungs = [dict(rung) for row in ladders for rung in (row.get("rungs") or ())]
    return {
        "ladders": ladders,
        "rungs": rungs,
    }


def _release_text(hold: dict, blockers: list[str]) -> str:
    kind = hold.get("release_kind")
    if kind == "manual":
        return "dan"
    if kind == "sealed":
        return " ".join(["sealed", *blockers]).strip()
    if kind == "at":
        return f"at {_iso(hold.get('release_at') or 0)}"
    if kind == "resume":
        return "resume"
    return str(kind or "")


def _queue_generation(snapshot: dict) -> int:
    """A deterministic stamp derived strictly from kept-table versions and row counts."""
    total_versions = (
        sum(int(row.get("version") or 0) for row in snapshot.get("queue") or ())
        + sum(int(row.get("version") or 0) for row in snapshot.get("holds") or ())
        + sum(int(row.get("version") or 0) for row in snapshot.get("spikes") or ())
    )
    return total_versions * 1000 + len(snapshot.get("queue") or ())


def render_queue_mirror(snapshot: dict) -> str:
    """Render the queue page's one-way YAML from committed step-4 rows without silent defaults."""
    holds = {row.get("queue_key"): row for row in snapshot.get("holds") or ()}
    blockers = snapshot.get("blockers") or {}
    lines = [
        "# One-way allocator queue mirror. engine.sqlite3 is the only authority; edits here are never read back.",
        f"mirror_generation: {_queue_generation(snapshot)}",
        "allocator_queue:",
    ]
    entries = snapshot.get("queue") or ()
    if not entries:
        lines[-1] += " []"
    for entry in entries:
        lines.append(f"  - program: {_text(entry.get('program') or entry.get('queue_key'))}")
        lines.append(f"    words: {_text(entry.get('words'))}")
        lines.append(f"    class: {entry['class']}")
        lines.append(f"    care: {entry['care']}")
        lines.append(f"    note: {_text(entry.get('note'))}")
        lines.append(f"    unlined: {_bool_or_unrecorded(entry.get('unlined'))}")
        lines.append(f"    audit_final: {_bool_or_unrecorded(entry.get('audit_final'))}")
        lines.append(
            f"    lines_fixed: {'not recorded' if entry.get('lines_fixed') is None else entry['lines_fixed']}"
        )
        lines.append(
            f"    demand_lines: {'not recorded' if entry.get('demand_lines') is None else entry['demand_lines']}"
        )
        lines.append(
            f"    share: {'not recorded' if entry.get('share') is None else entry['share']}"
        )
        hold = holds.get(entry.get("queue_key"))
        if hold is not None:
            lines.append(f"    hold: {_text(hold.get('reason_text'))}")
            lines.append(f"    owner_seat: {_text(hold.get('owner_seat'))}")
            lines.append(f"    release: {_text(_release_text(hold, blockers.get(hold.get('hold_id'), [])))}")
            lines.append(f"    held_at: {_text(_iso(hold.get('held_at') or 0))}")
    spikes = snapshot.get("spikes") or ()
    if spikes:
        lines.append("spikes:")
        for spike in spikes:
            lines.append(f"  - label: {_text(spike.get('label'))}")
            lines.append(f"    from: {_text(_iso(spike.get('starts_at') or 0))}")
            lines.append(f"    release_by: {_text(_iso(spike.get('release_by') or 0))}")
            lines.append(f"    pace: {float(spike['pace'])}")
            covered = (snapshot.get("spike_programs") or {}).get(spike.get("spike_id")) or []
            if covered:
                lines.append(f"    for: {_list(covered)}")
            on = (snapshot.get("spike_families") or {}).get(spike.get("spike_id")) or []
            if on:
                lines.append(f"    on: {_list(on)}")
            lines.append(f"    why: {_text(spike.get('note'))}")
    return "\n".join(lines) + "\n"


def _ladder_generation(snapshot: dict) -> int:
    versions = sum(int(row.get("version") or 0) for row in snapshot.get("ladders") or ())
    return versions * 1000 + len(snapshot.get("rungs") or ())


def _ladder_roles(ladder: dict) -> list:
    label = ladder.get("ladder_id") or ladder.get("ladder_name")
    if "roles_json" in ladder and ladder["roles_json"] is not None:
        raw = ladder["roles_json"]
        if isinstance(raw, str):
            try:
                roles = json.loads(raw)
            except ValueError as error:
                raise ValueError(f"invalid roles_json for ladder {label!r}: {error}") from error
        elif isinstance(raw, (list, tuple)):
            roles = list(raw)
        else:
            raise ValueError(f"invalid roles_json for ladder {label!r}: expected JSON array")
    elif "roles" in ladder and ladder["roles"] is not None:
        roles = ladder["roles"]
    else:
        raise ValueError(f"missing roles_json for ladder {label!r}")
    if not isinstance(roles, (list, tuple)):
        raise ValueError(f"invalid roles_json for ladder {label!r}: expected JSON array")
    return list(roles)


def render_ladders_mirror(snapshot: dict) -> str:
    """Render the seat-ladders page's one-way YAML in the kept three-tier shape; raises on invalid roles_json."""
    tiers = ("preferred", "acceptable", "last_resort")
    lines = [
        "# One-way seat-ladders mirror. engine.sqlite3 is the only authority; edit with `oc.sh room allocator ladders`.",
        f"mirror_generation: {_ladder_generation(snapshot)}",
    ]
    ladders = snapshot.get("ladders") or ()
    if not ladders:
        lines.append("seat_ladders: {}")
        return "\n".join(lines) + "\n"
    lines.append("seat_ladders:")
    rungs = snapshot.get("rungs") or ()
    for ladder in ladders:
        name = ladder.get("ladder_name") or ladder.get("ladder_id")
        lines.append(f"  {name}:")
        roles = _ladder_roles(ladder)
        lines.append(f"    roles: {_list(roles)}")
        for tier in tiers:
            seats = [rung["agent"] for rung in rungs
                     if rung["ladder_id"] == ladder["ladder_id"] and rung["tier"] == tier
                     and not rung.get("banned")]
            lines.append(f"    {tier}: {_list(seats)}")
    return "\n".join(lines) + "\n"


# @beacon[
#   id=engine-alloc@push_note,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Publish one one-way mirror note through whichever node writer the client has: edit_note when present, else the node.edit call with diff=none, awaiting either form; a failed push is the caller's to report and never rolls SQLite back.,
# ]
async def _push_note(wf, handle: str, text: str):
    """Write one mirror page through the live client's own node-edit surface."""
    if hasattr(wf, "edit_note"):
        pushed = wf.edit_note(handle, note=text)
    else:
        pushed = wf.call("node", "edit", {"node_handle": handle, "note": text, "diff": "none"})
    return await pushed if inspect.isawaitable(pushed) else pushed


async def _sync(room_or_store, wf, *, kind: str, handle: str) -> dict:
    """Read the latest committed WAL generation through Room outside any write transaction, then push the mirror."""
    room = _as_room(room_or_store)
    store = getattr(room, "store", None)
    if store is not None and getattr(getattr(store, "db", None), "in_transaction", False):
        raise RuntimeError("the mirror HTTP push never runs inside a SQLite transaction")
    if kind == "queue":
        snapshot = queue_snapshot(room)
        text = render_queue_mirror(snapshot)
        generation = _queue_generation(snapshot)
    else:
        snapshot = ladders_snapshot(room)
        text = render_ladders_mirror(snapshot)
        generation = _ladder_generation(snapshot)
    try:
        await _push_note(wf, handle, text)
    except (OSError, RuntimeError) as error:
        return {"mirror_synced": False, "handle": handle, "error": str(error)}
    except Exception as error:  # noqa: BLE001 — a Workflowy client's own failure keeps SQLite committed
        return {"mirror_synced": False, "handle": handle, "error": f"{type(error).__name__}: {error}"}
    return {"mirror_synced": True, "handle": handle, "mirror_generation": generation}


# @beacon[
#   id=engine-alloc@sync_queue_mirror,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Publish the one-way queue mirror strictly after commit outside every SQLite transaction: reads queue, holds and spikes strictly through Room (queue_snapshot, failing loudly on any non-ok Room envelope, zero direct SQL), renders nullable unlined/audit_final/R15 fields as not recorded when NULL, pushes to Workflowy, and reports push failure without rolling SQLite back.,
# ]
async def sync_queue_mirror(room_or_store, wf, *, handle: str = MIRROR_HANDLES["queue"]) -> dict:
    """One-way queue mirror: Room snapshot, HTTP push outside SQLite."""
    return await _sync(room_or_store, wf, kind="queue", handle=handle)


# @beacon[
#   id=engine-alloc@sync_ladders_mirror,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Publish the one-way seat-ladders mirror strictly after commit outside every SQLite transaction: reads global ladders and three-tier rungs strictly through Room (ladders_snapshot, failing loudly on non-ok Room envelopes or invalid roles_json, zero direct SQL), omits banned rungs, pushes to Workflowy, and reports push failure without rolling SQLite back.,
# ]
async def sync_ladders_mirror(room_or_store, wf, *, handle: str = MIRROR_HANDLES["ladders"]) -> dict:
    """One-way ladders mirror: Room snapshot, HTTP push outside SQLite."""
    return await _sync(room_or_store, wf, kind="ladders", handle=handle)


# @beacon[
#   id=engine-alloc@compose_steer,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Render one directive as a human steer, strictly one-way: only the four schema verbs run|pause|halt|stop are accepted (anything else is a ValueError), closed families are read from the record or decoded from closed_families_json, holds are never composed here because they stay in alloc_holds, and the emitted prose is a display snapshot that no code path parses back.,
# ]
def compose_steer(directive, seats=()) -> str:
    """Render one directive for a human; never a grammar anything parses back."""
    data = directive.to_row() if hasattr(directive, "to_row") else dict(directive)
    verb = str(data.get("verb") or "")
    if verb not in ("run", "pause", "halt", "stop"):
        raise ValueError(f"unknown directive verb: {verb!r}")
    head = {"run": "Run", "pause": "Pause", "halt": "Halt", "stop": "Stop"}[verb]
    lines = [f"🎛️ Allocator → {data.get('program') or 'program'} · {head}"]
    if data.get("has_lines"):
        lines.append(f"lines: {data.get('lines')}")
    if data.get("lines_held_by_dan"):
        lines.append("lines: held by Dan")
    if data.get("has_audit_level"):
        lines.append(f"audit: {data.get('audit_level')}")
    if data.get("has_closed_families"):
        raw = data.get("closed_families")
        if raw is None:
            raw = data.get("closed_families_json")
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except ValueError:
                    raw = None
        families = list(raw or ()) if isinstance(raw, (list, tuple, set)) else []
        if families:
            lines.append("closed families: " + ", ".join(str(family) for family in families))
    if data.get("has_wait"):
        lines.append(f"wait: {data.get('wait_reason') or 'until ' + _iso(data.get('wait_until') or 0)}")
    if data.get("why"):
        lines.append(f"why: {data.get('why')}")
    seat_rows = list(seats or ())
    if seat_rows:
        lines.append("seats:")
        for seat in seat_rows:
            seat = seat.to_row() if hasattr(seat, "to_row") else dict(seat)
            lines.append(f"  - {seat.get('role_or_ladder')} ×{seat.get('slot_count')} → {seat.get('agent')}"
                         + (f" ({seat.get('account')})" if seat.get("account") else ""))
    return "\n".join(lines) + "\n"
