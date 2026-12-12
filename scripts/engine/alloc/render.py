"""One-way allocator presenters: the post-commit Workflowy mirrors, the steer composer and the typed report.

The allocator's SQLite generation is the only authority. A mirror is rendered strictly after a committed SQLite
transaction, under one per-page ``flock`` that re-reads the latest committed WAL generation, and its HTTP push runs
outside every SQLite transaction: a mirror failure never rolls back a commit. Nothing here reads a mirror back —
``engine.alloc.migrate`` owns the one explicit import path.
"""
from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import inspect
import json
import os
from pathlib import Path
import time

from .store import _require_admitted, canonical_program

MIRROR_HANDLES = {"queue": "[ap:153CP4]", "ladders": "[ap:UM3CSW]"}
MIRROR_DIRECTORY = ("opencode-companion", "engine")


def _iso(at) -> str:
    """One epoch second as the UTC instant a reader types back into the importer."""
    return datetime.fromtimestamp(float(at), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _text(value) -> str:
    """One display string as a double-quoted YAML scalar (JSON quoting is valid YAML)."""
    return json.dumps("" if value is None else str(value), ensure_ascii=False)


def _list(values) -> str:
    return "[" + ", ".join(_text(value) for value in values or ()) + "]"


def _mirror_lock(kind: str) -> Path:
    """One page's lock file, outside SQLite, shared by every writer of that page."""
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    folder = Path(state).joinpath(*MIRROR_DIRECTORY)
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"mirror-{kind}.lock"


def _queue_snapshot(store) -> dict:
    """The committed queue generation a mirror renders: every non-removed entry plus its one active hold."""
    look = store.read("SELECT version, ladders_revision FROM alloc_look_state WHERE scope='*'")
    queue = [dict(row) for row in store.read(
        "SELECT * FROM alloc_queue WHERE state != 'removed' ORDER BY sort_order, queue_key")]
    holds = [dict(row) for row in store.read("SELECT * FROM alloc_holds WHERE state='active'")]
    blockers: dict[str, list[str]] = {}
    for row in store.read("SELECT hold_id, blocker_program FROM alloc_hold_blockers"):
        blockers.setdefault(row["hold_id"], []).append(row["blocker_program"])
    spikes = [dict(row) for row in store.read("SELECT * FROM alloc_spikes ORDER BY starts_at, spike_id")]
    programs: dict[str, list[str]] = {}
    families: dict[str, list[str]] = {}
    for row in store.read("SELECT spike_id, program FROM alloc_spike_programs"):
        programs.setdefault(row["spike_id"], []).append(row["program"])
    for row in store.read("SELECT spike_id, family FROM alloc_spike_families"):
        families.setdefault(row["spike_id"], []).append(row["family"])
    return {"look": dict(look[0]) if look else {}, "queue": queue, "holds": holds, "blockers": blockers,
            "spikes": spikes, "spike_programs": programs, "spike_families": families}


def _ladders_snapshot(store) -> dict:
    """The committed global ladder generation a mirror renders (caller-scoped overlays stay in SQLite)."""
    look = store.read("SELECT ladders_revision FROM alloc_look_state WHERE scope='*'")
    ladders = [dict(row) for row in store.read(
        "SELECT * FROM alloc_ladders WHERE scope_kind='global' ORDER BY ladder_name")]
    ids = {row["ladder_id"] for row in ladders}
    rungs = [dict(row) for row in store.read(
        "SELECT * FROM alloc_ladder_rungs ORDER BY ladder_id, tier, ordinal")]
    return {"ladders_revision": int(look[0]["ladders_revision"]) if look else 0, "ladders": ladders,
            "rungs": [rung for rung in rungs if rung["ladder_id"] in ids]}


def _release_text(hold: dict, blockers: list[str]) -> str:
    kind = hold.get("release_kind")
    if kind == "manual":
        return "dan"
    if kind == "sealed":
        return " ".join(["sealed", *blockers]).strip()
    if kind == "at":
        return f"at {_iso(hold.get('release_at') or 0)}"
    return "resume"


def _queue_generation(snapshot: dict) -> int:
    """A deterministic stamp that moves whenever queue or hold content moves."""
    look = snapshot.get("look") or {}
    versions = [int(row.get("version") or 0) for row in snapshot.get("queue") or ()]
    versions += [int(row.get("version") or 0) for row in snapshot.get("holds") or ()]
    versions.append(int(look.get("ladders_revision") or 0))
    return max(versions or [0]) * 1000 + len(snapshot.get("queue") or ())


def render_queue_mirror(snapshot: dict) -> str:
    """Render the queue page's one-way YAML: the live fields an importer round-trips, plus the active hold."""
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
        lines.append(f"    class: {entry.get('class') or 'important'}")
        lines.append(f"    care: {entry.get('care') or 'flexible'}")
        lines.append(f"    note: {_text(entry.get('note'))}")
        lines.append(f"    unlined: {'true' if entry.get('unlined') else 'false'}")
        hold = holds.get(entry.get("queue_key"))
        if hold is not None:
            lines.append(f"    hold: {_text(hold.get('reason_text'))}")
            lines.append(f"    release: {_text(_release_text(hold, blockers.get(hold.get('hold_id'), [])))}")
            lines.append(f"    held_at: {_text(_iso(hold.get('held_at') or 0))}")
    spikes = snapshot.get("spikes") or ()
    if spikes:
        lines.append("spikes:")
        for spike in spikes:
            lines.append(f"  - label: {_text(spike.get('label'))}")
            lines.append(f"    from: {_text(_iso(spike.get('starts_at') or 0))}")
            lines.append(f"    release_by: {_text(_iso(spike.get('release_by') or 0))}")
            lines.append(f"    pace: {float(spike.get('pace') or 0)}")
            covered = (snapshot.get("spike_programs") or {}).get(spike.get("spike_id")) or []
            if covered:
                lines.append(f"    for: {_list(covered)}")
            on = (snapshot.get("spike_families") or {}).get(spike.get("spike_id")) or []
            if on:
                lines.append(f"    on: {_list(on)}")
            lines.append(f"    why: {_text(spike.get('note'))}")
    return "\n".join(lines) + "\n"


def _ladder_generation(snapshot: dict) -> int:
    revision = int(snapshot.get("ladders_revision") or 0)
    versions = sum(int(row.get("version") or 0) for row in snapshot.get("ladders") or ())
    return revision * 1000 + versions * 10 + len(snapshot.get("rungs") or ())


def render_ladders_mirror(snapshot: dict) -> str:
    """Render the seat-ladders page's one-way YAML in the live ``seat_ladders`` shape."""
    tiers = ("preferred", "acceptable", "last_resort", "company_facing")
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
        try:
            roles = json.loads(ladder.get("roles_json") or "[]")
        except (TypeError, ValueError):
            roles = []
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


async def _sync(store, wf, *, kind: str, handle: str) -> dict:
    """Take the page's flock, re-read the latest committed generation, close SQLite, push, then release the flock.

    The lock is held across BOTH the snapshot read and the HTTP push, so a later generation can never be overwritten
    by an earlier writer that was already in flight; no SQLite transaction is open while the push awaits.
    """
    _require_admitted(store)
    if getattr(store.db, "in_transaction", False):
        raise RuntimeError("the mirror flock and its HTTP push never run inside a SQLite transaction")
    lock = _mirror_lock(kind)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            with store.read_snapshot():
                if kind == "queue":
                    snapshot = _queue_snapshot(store)
                    text = render_queue_mirror(snapshot)
                    generation = _queue_generation(snapshot)
                else:
                    snapshot = _ladders_snapshot(store)
                    text = render_ladders_mirror(snapshot)
                    generation = _ladder_generation(snapshot)
            try:
                await _push_note(wf, handle, text)
            except (OSError, RuntimeError) as error:
                return {"mirror_synced": False, "handle": handle, "error": str(error)}
            except Exception as error:  # noqa: BLE001 — a Workflowy client's own failure keeps SQLite committed
                return {"mirror_synced": False, "handle": handle, "error": f"{type(error).__name__}: {error}"}
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
    return {"mirror_synced": True, "handle": handle, "mirror_generation": generation}


# @beacon[
#   id=engine-alloc@sync_queue_mirror,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Publish the queue page strictly after commit: refuse while write admission is closed, take the per-page flock outside every SQLite transaction and hold it across BOTH the latest committed WAL generation's read and the awaited Workflowy edit, render that generation's YAML with mirror_generation and return the same integer, close SQLite before the HTTP push, and never roll SQLite back on a mirror failure.,
# ]
async def sync_queue_mirror(store, wf, *, handle: str = MIRROR_HANDLES["queue"]) -> dict:
    """One-way queue mirror: latest committed generation under the page flock, HTTP outside SQLite."""
    return await _sync(store, wf, kind="queue", handle=handle)


# @beacon[
#   id=engine-alloc@sync_ladders_mirror,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Publish the seat-ladders page strictly after commit under the same protocol as the queue mirror: write admission first, the per-page flock outside SQLite and held across the generation read and the awaited push, the latest committed global ladder generation rendered with mirror_generation and returned as the same integer, banned rungs left out, and no SQLite rollback on a failed push.,
# ]
async def sync_ladders_mirror(store, wf, *, handle: str = MIRROR_HANDLES["ladders"]) -> dict:
    """One-way ladders mirror: latest committed generation under the page flock, HTTP outside SQLite."""
    return await _sync(store, wf, kind="ladders", handle=handle)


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


def _group_map(raw, key_col: str, val_col: str) -> dict[str, list[str]]:
    """One id → list map from either a pre-grouped dict or the raw join rows a snapshot query returns."""
    if isinstance(raw, dict):
        return {str(key): [str(item) for item in (value or ())] for key, value in raw.items()}
    grouped: dict[str, list[str]] = {}
    for row in raw or ():
        if isinstance(row, dict):
            grouped.setdefault(str(row.get(key_col)), []).append(str(row.get(val_col)))
    return grouped


# @beacon[
#   id=engine-alloc@build_report,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Build the exact allocator_report/1 envelope from one already-read snapshot: look state, programs, spikes, notices, artifacts and the generation map (look_version, ladders_revision, budget_revision, queue_versions, hold_versions, policy_versions). Each queue row's active_hold comes only from active holds and carries its normalized blockers; spike programs and families accept pre-grouped maps or raw join rows. Pure presentation: no storage read happens here.,
# ]
def build_report(snapshot: dict, *, look_id: str | None = None) -> dict:
    """One typed report from one snapshot; every generation witness the cockpit compares is carried."""
    look = snapshot.get("look") or {}
    queue = snapshot.get("queue") or ()
    holds = snapshot.get("holds") or ()
    policies = snapshot.get("policies") or ()
    blockers = _group_map(snapshot.get("blockers"), "hold_id", "blocker_program")
    spike_programs = _group_map(snapshot.get("spike_programs"), "spike_id", "program")
    spike_families = _group_map(snapshot.get("spike_families"), "spike_id", "family")
    active_holds = [hold for hold in holds if hold.get("state") == "active"]
    programs = []
    for row in queue:
        hold = next((hold for hold in active_holds if hold.get("queue_key") == row.get("queue_key")), None)
        if hold is not None:
            hold = {**hold, "blockers": blockers.get(hold.get("hold_id"), [])}
        programs.append({**row, "active_hold": hold})
    spikes = [{**row, "programs": spike_programs.get(row.get("spike_id"), [])}
              for row in snapshot.get("spikes") or ()]
    spikes = [{**row, "families": spike_families.get(row.get("spike_id"), [])}
              for row in spikes]
    look_state = {key: value for key, value in look.items()}
    generation = {
        "look_version": int(look.get("version") or 0),
        "ladders_revision": int(look.get("ladders_revision") or 0),
        "budget_revision": int(look.get("budget_revision") or 0),
        "queue_versions": {row.get("program") or row.get("queue_key"): int(row.get("version") or 0)
                           for row in queue},
        "hold_versions": {row.get("hold_id"): int(row.get("version") or 0) for row in active_holds},
        "policy_versions": {row.get("program"): int(row.get("version") or 0) for row in policies},
    }
    return {"schema": "allocator_report/1", "as_of": snapshot.get("as_of"),
            "coverage": {"allocator": "ok"}, "generation": generation,
            "look_id": look_id or look.get("last_look_id"), "look_state": look_state,
            "programs": programs, "spikes": spikes,
            "notices": list(snapshot.get("notices") or ()),
            "artifacts": list(snapshot.get("artifacts") or ())}


def withdraw_directive(store, directive_id: str, *, by: str = "manager", now: float | None = None) -> dict:
    """Withdraw one proposed directive revision; an effective directive is superseded by a commit, never withdrawn.

    This is the explicit CLI door for ``directive withdraw`` and lives inside the sole-writer package because
    ``engine/alloc/store.py`` is outside this piece's write grant; it performs no other write.
    """
    _require_admitted(store)
    at = time.time() if now is None else float(now)
    with store.write("alloc") as tx:
        row = tx.execute("SELECT * FROM alloc_directives WHERE directive_id=?", (directive_id,)).fetchone()
        if row is None:
            raise ValueError(f"unknown directive: {directive_id}")
        if row["disposition"] == "effective":
            raise ValueError("an effective directive is superseded by a new commit, never withdrawn")
        tx.execute("UPDATE alloc_directives SET disposition='withdrawn' WHERE directive_id=?", (directive_id,))
        tx.event("alloc.directive_committed", at=at, program=canonical_program(row["program"]),
                 subject=directive_id, module="alloc", state="withdrawn", by=by)
        return {**dict(row), "disposition": "withdrawn"}
