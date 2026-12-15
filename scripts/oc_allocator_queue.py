#!/usr/bin/env python3
"""Dan's allocator overlay: show, add, set, hold, lift, remove, move, spike and check.

`engine.sqlite3` is the one authority, behind `engine.alloc.Allocator` for every write and behind `Room` for
every read. A mutation commits in SQLite first and a one-way post-commit mirror publishes the queue page
(`--page` selects that page), so a mirror failure never rolls a commit back. Run through oc.sh.
Only --words, --care, --note and --why carry supplied words; every prose flag also takes a
--X-file PATH, or - for stdin, read literally. Automatic lifecycle calls print facts.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

from oc_allocator_compile import care_value
from oc_common import WorkflowyHTTP, prose_flag
from oc_posture import QUEUE_PAGE, iso, parse_moment

AP_HANDLE = re.compile(r"^(?:program:)?\[ap:[A-Za-z0-9]+\]$", re.I)
CLASSES = ("critical", "important", "background")
_MISSING = object()


def warn(text):
    print(f"⚠️ allocator queue: {text}", file=sys.stderr)


def _clip(text, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else clean[: max(limit - 1, 1)].rstrip() + "…"


def _alloc_table(store, table) -> bool:
    """Whether one store holds a table."""
    return bool(store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))


def _calling_conductor_session(room):
    """The calling Conductor's session when this process is one, else None (Dan, Manager, worker, helper)."""
    try:
        from engine.meta import calling_session
        sid = calling_session()
    except Exception:  # noqa: BLE001 — an unreadable environment names no session
        sid = None
    if not sid:
        return None
    try:
        answer = room.me(index_only=True)
        data = (answer or {}).get("data") if isinstance(answer, dict) else None
        if isinstance(data, dict):
            if data.get("role") in ("primary", "inbox", "manager", "allocator"):
                return None   # a standing Manager/Allocator role is never fenced as a Conductor
            if {data.get("role"), data.get("lifetime_class"), data.get("kind")} & {"conductor", "conductor_fork"}:
                return str(data.get("session") or sid)
    except Exception:  # noqa: BLE001 — an unindexed session falls through to the tables
        pass
    return _conductor_session_from_tables(room.store, sid)


def _conductor_session_from_tables(store, sid):
    """The tables' own answer for a session the index does not carry; a standing role is never fenced."""
    try:
        if _alloc_table(store, "seats_tenures"):
            columns = {row["name"] for row in store.read("PRAGMA table_info(seats_tenures)")}
            if store.read("SELECT 1 FROM seats_tenures WHERE session=? AND ended_at IS NULL "
                          "AND role IN ('primary','inbox','allocator') LIMIT 1", (sid,)):
                return None
            if "scope" in columns:
                if store.read("SELECT 1 FROM seats_tenures WHERE role='conductor' AND session=? LIMIT 1", (sid,)):
                    return sid
            elif store.read("SELECT 1 FROM seats_tenures WHERE role LIKE '[ap:%' AND session=? LIMIT 1", (sid,)):
                return sid
        if _alloc_table(store, "meta_programs") and store.read(
                "SELECT 1 FROM meta_programs WHERE conductor=? LIMIT 1", (sid,)):
            return sid
        if _alloc_table(store, "meta_tenures") and store.read(
                "SELECT 1 FROM meta_tenures WHERE session=? LIMIT 1", (sid,)):
            return sid
    except Exception:  # noqa: BLE001 — an unreadable table names no Conductor
        return None
    return None


# ----------------------------------------------------------------------------- the typed store


def _open_alloc():
    """(store, writer, room): one writable engine store with its Allocator and a Room over the same store."""
    from engine.alloc import Allocator
    from engine.room import Room
    from engine.store import Store
    store = Store.open()
    try:
        writer = Allocator(store)
    except BaseException:
        store.close()
        raise
    return store, writer, Room.over(store)


def _open_room():
    """A read-only Room over engine.sqlite3; a missing or unreadable store raises."""
    from engine.room import Room
    return Room.open()


def _answer_error(answer) -> str:
    """The one line a failed Room answer carries."""
    error = answer.get("error") if isinstance(answer, dict) else None
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "unknown coverage")
    return str(error) if error else "unknown coverage"


def _items(answer) -> list[dict]:
    """One Room answer's rows; refuses loudly on any Room error envelope."""
    if not isinstance(answer, dict) or answer.get("error") or answer.get("ok") is False:
        raise RuntimeError(f"allocator Room read failed: {_answer_error(answer)}")
    data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    rows = data.get("items") or answer.get("items") or []
    return [row for row in rows if isinstance(row, dict)]


def _parse_strict_moment(value, message: str) -> float:
    """Parse an explicit timestamp; reject None, bool, blank strings, and unparseable or non-finite values."""
    if value is None or isinstance(value, bool) or (isinstance(value, str) and not value.strip()):
        raise ValueError(message)
    try:
        result = parse_moment(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(message) from exc
    if result is None or not math.isfinite(result):
        raise ValueError(message)
    return float(result)


def _program_key(program) -> tuple[str | None, str]:
    """(the canonical [ap:CORE] program, the queue key): an AP handle canonicalizes, any other words are the key."""
    text = str(program or "").strip()
    if not text:
        raise ValueError("a program handle or a queue key is required")
    if AP_HANDLE.match(text):
        from engine.alloc import canonical_program
        core = canonical_program(text)
        return core, core
    return None, text


def _entry_and_hold(room, program) -> tuple[dict | None, dict | None]:
    """The committed queue row for one program or key, and its one active hold."""
    prog, key_id = _program_key(program)
    rows = _items(room.allocator_queue(program=prog, include_removed=True) if prog
                  else room.allocator_queue(include_removed=True))
    entry = next((row for row in rows
                  if (row.get("queue_key") == key_id if prog is None else row.get("program") == prog)), None)
    holds = _items(room.allocator_holds(program=prog, active_only=True) if prog
                   else room.allocator_holds(active_only=True))
    hold = next((row for row in holds
                 if (row.get("queue_key") == key_id if prog is None else row.get("program") == prog)), None)
    return entry, hold


def _release_parts(release, active):
    """(release_kind, release_at, blocker programs) from explicit release words, or the hold already in force."""
    if release is not None and not isinstance(release, str):
        raise ValueError(f"invalid --release value: {release!r}")
    text = (release or "").strip()
    lowered = text.lower()
    if not text:
        if active is None:
            raise ValueError("hold requires --release (resume, manual, sealed <program...>, or at <moment>)")
        kind = active.get("release_kind")
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError("existing hold release_kind is not recorded")
        return kind, active.get("release_at"), [str(b) for b in active.get("blockers") or ()]
    if lowered == "resume":
        return "resume", None, []
    if lowered in ("dan", "manual"):
        return "manual", None, []
    if lowered == "sealed" or lowered.startswith("sealed "):
        return "sealed", None, [token for token in text.split()[1:] if token]
    if lowered.startswith("at "):
        ts = _parse_strict_moment(text[3:].strip(), f"invalid --release timestamp: {release!r}")
        return "at", ts, []
    raise ValueError(f"unknown --release value: {release!r}")


async def _mirror(wf, page) -> dict | None:
    """Publish the committed queue page strictly after the commit, from a fresh read-only store."""
    if wf is None:
        return None
    from engine.alloc.render import sync_queue_mirror
    from engine.store import Store
    store = None
    try:
        store = Store.reader()
        result = await sync_queue_mirror(store, wf, handle=page)
        if isinstance(result, dict) and result.get("mirror_synced") is False:
            warn(f"the queue page was not mirrored: {result.get('error')}")
        return result
    except Exception as error:  # noqa: BLE001 - SQLite stays committed; the mirror says so and carries on
        warn(f"the queue page was not mirrored: {' '.join(str(error).split())[:200]}")
        return None
    finally:
        if store is not None:
            try:
                store.close()
            except Exception:  # noqa: BLE001 - an already-closed reader closes nothing
                pass


def _queue_updates(changes: dict) -> dict:
    """The alloc_queue columns one changes mapping names, validated with zero silent defaults."""
    updates: dict = {}
    if "words" in changes:
        updates["words"] = str(changes.get("words") or "")
    if "note" in changes:
        updates["note"] = str(changes.get("note") or "")
    if "care" in changes:
        raw_care = changes.get("care")
        if raw_care is None or isinstance(raw_care, bool):
            raise ValueError("care: use strict, careful, flexible, open, or an importance from 1 to 10")
        if isinstance(raw_care, str):
            text = raw_care.strip().lower()
            if not text:
                raise ValueError("care: use strict, careful, flexible, open, or an importance from 1 to 10")
            raw_care = int(text) if text.isascii() and text.isdecimal() else text
        care, _ = care_value(raw_care)
        updates["care"] = care
    if "unlined" in changes:
        raw_unlined = changes.get("unlined")
        if isinstance(raw_unlined, bool):
            updates["unlined"] = int(raw_unlined)
        elif type(raw_unlined) is int and raw_unlined in (0, 1):
            updates["unlined"] = raw_unlined
        else:
            raise ValueError(f"unlined: expected bool (true or false), got {raw_unlined!r}")
    if "class" in changes:
        raw_class = changes.get("class")
        if not isinstance(raw_class, str) or not raw_class.strip():
            raise ValueError("class: use critical, important, or background; 'ordinary' is refused")
        klass = raw_class.strip().lower()
        if klass not in CLASSES:
            raise ValueError("class: use critical, important, or background; 'ordinary' is refused")
        updates["class"] = klass
    for column in ("lines_fixed", "lines_min", "lines_max"):
        if column in changes and changes[column] is not None:
            raw_lines = changes[column]
            if isinstance(raw_lines, (bool, float)):
                raise ValueError(f"{column}: expected a non-negative integer, got {raw_lines!r}")
            if isinstance(raw_lines, int):
                val = raw_lines
            elif isinstance(raw_lines, str) and raw_lines.strip().isascii() and raw_lines.strip().isdecimal():
                val = int(raw_lines.strip())
            else:
                raise ValueError(f"{column}: expected a non-negative integer, got {raw_lines!r}")
            if val < 0:
                raise ValueError(f"{column}: expected a non-negative integer, got {raw_lines!r}")
            updates[column] = val
    return updates


def _desired_order(rows: list[dict], key_id: str, before, after) -> dict[str, int]:
    """The whole queue's sort_order after landing key_id immediately before `before` or after `after`."""
    if before and after:
        raise ValueError("pass only one of before or after")
    raw_anchor = before or after
    order = [row["queue_key"] for row in rows if row["queue_key"] != key_id]
    if raw_anchor:
        _, anchor = _program_key(raw_anchor)
        if anchor == key_id:
            raise ValueError(f"cannot move {key_id!r} relative to itself")
        if anchor not in order:
            raise ValueError(f"move anchor {anchor!r} was not found in allocator_queue")
        index = order.index(anchor) + (1 if after else 0)
    else:
        index = len(order)
    order.insert(index, key_id)
    return {queue_key: position for position, queue_key in enumerate(order)}


def _validate_release_changes(active, changes: dict, *, key_id: str) -> None:
    """Validate release/held_at inputs before queue writes so invalid inputs never partially commit."""
    hold_change = changes.get("hold", _MISSING)
    if hold_change is _MISSING:
        if "release" in changes and active is None:
            _release_parts(changes.get("release"), None)
            raise ValueError(f"{key_id}: --release requires an active hold")
        if "held_at" in changes and active is None:
            raise ValueError(f"{key_id}: held_at requires an active hold")
        if not (("release" in changes or "held_at" in changes) and active is not None):
            return
    elif hold_change is False or hold_change is None:
        return
    _release_parts(changes.get("release"), active)
    if changes.get("held_at") is not None:
        _parse_strict_moment(changes.get("held_at"), f"invalid held_at timestamp: {changes.get('held_at')!r}")
    if active is not None:
        active_kind = active.get("release_kind")
        if not isinstance(active_kind, str) or not active_kind.strip():
            raise ValueError("existing hold release_kind is not recorded")


def _apply_release(writer, active, changes: dict, *, key_id, prog, now: float, stamp_hold: bool,
                   caller_conductor_session=None) -> bool:
    """Create, re-date, replace or lift the one active hold named by `changes`; → whether anything changed."""
    hold_change = changes.get("hold", _MISSING)
    touched = "release" in changes or "held_at" in changes
    if hold_change is _MISSING:
        if "release" in changes and active is None:
            _release_parts(changes.get("release"), None)
            raise ValueError(f"{key_id}: --release requires an active hold")
        if "held_at" in changes and active is None:
            raise ValueError(f"{key_id}: held_at requires an active hold")
        if not (touched and active is not None):
            return False
    if hold_change is False:
        if active is None:
            return False
        writer.lift_hold(hold_id=active["hold_id"], reason=str(changes.get("why") or ""),
                         expected_version=active["version"], updated_by="allocator_queue",
                         caller_conductor_session=caller_conductor_session)
        return True
    if hold_change is None:
        return False
    kind, release_at, blockers = _release_parts(changes.get("release"), active)
    reason = hold_change if isinstance(hold_change, str) else ""
    held_at = None
    if changes.get("held_at") is not None:
        held_at = _parse_strict_moment(changes.get("held_at"),
                                       f"invalid held_at timestamp: {changes.get('held_at')!r}")
    elif stamp_hold:
        held_at = now
    if active is not None:
        active_kind = active.get("release_kind")
        if not isinstance(active_kind, str) or not active_kind.strip():
            raise ValueError("existing hold release_kind is not recorded")
        same_shape = (active_kind == kind
                      and active.get("release_at") == release_at
                      and [str(b) for b in active.get("blockers") or ()] == blockers)
        updates = {"reason_text": reason or str(active.get("reason_text") or "")}
        if held_at is not None:
            updates["held_at"] = held_at
        if same_shape:
            writer.set_hold(hold_id=active["hold_id"], row=updates, expected_version=active["version"],
                            updated_by="allocator_queue", caller_conductor_session=caller_conductor_session)
            return True
        writer.lift_hold(hold_id=active["hold_id"], reason=reason or "replaced",
                         expected_version=active["version"], updated_by="allocator_queue",
                         caller_conductor_session=caller_conductor_session)
    writer.create_hold(hold_id=f"hold-{key_id}-{int(now)}", queue_key=key_id, program=prog, state="active",
                       owner_kind="dan", held_at=held_at if held_at is not None else now, release_kind=kind,
                       release_at=release_at, reason_text=reason, blockers=blockers,
                       updated_by="allocator_queue", caller_conductor_session=caller_conductor_session)
    return True


def _edit_queue(writer, room, program, changes: dict, *, remove, before, after, stamp_hold,
                resume_only, now: float, caller_conductor_session=None, allow_create: bool = True) -> bool:
    """One queue row's typed write: create, update, reorder, hold or remove; never a note edit."""
    prog, key_id = _program_key(program)
    if prog is not None:
        require_holds([prog])   # a direct Python caller of edit() is fenced exactly like the CLI
    entry, active = _entry_and_hold(room, program)
    if resume_only:
        if active is None:
            return False
        active_kind = active.get("release_kind")
        if not isinstance(active_kind, str) or not active_kind.strip():
            raise ValueError("existing hold release_kind is not recorded")
        if active_kind != "resume":
            return False
    if remove:
        if entry is None:
            return False
        writer.remove_queue_entry(queue_key=entry["queue_key"], expected_version=entry["version"],
                                  caller_conductor_session=caller_conductor_session)
        return True
    updates = _queue_updates(changes)
    if entry is None:
        if changes.get("hold") is False and not updates and not before and not after:
            return False
        if before or after or not allow_create:
            raise ValueError(f"{key_id}: no allocator queue entry; add it first")
        if "class" not in updates:
            raise ValueError("alloc_queue.class is not recorded: supply --class critical, important, or background")
        if "care" not in updates:
            raise ValueError("alloc_queue.care is not recorded: supply --care strict, careful, flexible, or open")
        _validate_release_changes(active, changes, key_id=key_id)
        row = {"queue_key": key_id, "words": key_id, "source": "dan", **updates}
        if prog is not None:
            row["program"] = prog
        writer.create_queue_entry(row=row, updated_by="allocator_queue",
                                  caller_conductor_session=caller_conductor_session)
        wanted_order = None
    else:
        wanted_order = _desired_order(_items(room.allocator_queue(include_removed=False)), key_id, before, after) \
            if (before or after) else None
        if wanted_order is not None:
            updates["sort_order"] = wanted_order[key_id]
        _validate_release_changes(active, changes, key_id=key_id)
        if updates:
            writer.set_queue_entry(queue_key=entry["queue_key"], row=updates, expected_version=entry["version"],
                                   updated_by="allocator_queue", caller_conductor_session=caller_conductor_session)
    held = _apply_release(writer, active, changes, key_id=key_id, prog=prog, now=now, stamp_hold=stamp_hold,
                          caller_conductor_session=caller_conductor_session)
    if wanted_order is not None:
        rows = {row["queue_key"]: row for row in _items(room.allocator_queue(include_removed=False))}
        for queue_key, position in wanted_order.items():
            row = rows.get(queue_key)
            if row is not None and int(row.get("sort_order") or 0) != position:
                writer.set_queue_entry(queue_key=queue_key, row={"sort_order": position},
                                       expected_version=row["version"], updated_by="allocator_queue",
                                       caller_conductor_session=caller_conductor_session)
    return bool(updates or held or entry is None)


def _edit_spikes(writer, room, program, changes: dict, *, remove, now: float,
                 caller_conductor_session=None) -> bool:
    """Add one spike with its typed programs/families, or expire one by its one-based show number."""
    spikes = _items(room.allocator_spikes(active_only=False))
    if remove:
        if program is None or isinstance(program, (bool, float)):
            raise ValueError(f"spike {program}: not found")
        try:
            index = int(program)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"spike {program}: not found") from exc
        if not 0 < index <= len(spikes):
            raise ValueError(f"spike {program}: not found")
        row = spikes[index - 1]
        require_holds(list(row.get("programs") or ()))
        writer.set_spike(spike_id=row["spike_id"], state="expired", cancelled_at=now,
                         cancelled_by="allocator_queue", expected_version=row["version"],
                         caller_conductor_session=caller_conductor_session)
        return True
    start = _parse_strict_moment(changes.get("from"), "a spike needs valid --from and --release-by timestamps")
    release = _parse_strict_moment(changes.get("release_by"),
                                   "a spike needs valid --from and --release-by timestamps")
    if release <= start:
        raise ValueError("a spike requires --release-by strictly after --from")
    programs = changes.get("for") or []
    programs = [programs] if isinstance(programs, str) else list(programs)
    families = changes.get("on") or []
    families = [families] if isinstance(families, str) else list(families)
    why = changes.get("why")
    raw_pace = changes.get("pace")
    if raw_pace is None or isinstance(raw_pace, bool):
        raise ValueError("a spike needs a numeric --pace in (0, 1]")
    try:
        pace = float(raw_pace)
    except (TypeError, ValueError) as exc:
        raise ValueError("a spike needs a numeric --pace in (0, 1]") from exc
    if not (math.isfinite(pace) and 0.0 < pace <= 1.0):
        raise ValueError("a spike needs a numeric --pace in (0, 1]")
    require_holds(programs)
    writer.create_spike(row={"spike_id": f"spike-{int(now)}-{len(spikes) + 1}", "label": _clip(why, 80) or "spike",
                             "starts_at": start, "release_by": release, "pace": pace, "state": "pending",
                             "note": None if why is None else str(why)},
                        programs=programs, families=families, updated_by="allocator_queue",
                        caller_conductor_session=caller_conductor_session)
    return True


# @beacon[
#   id=oc-allocator-queue@edit,
#   slice_labels=opc-allocator-agent,opc-allocator,
#   kind=ast,
#   comment=The single queue writer, shared by the CLI and lifecycle owners: commits the typed row in engine.sqlite3 behind Allocator first (create requiring declared class and care when allow_create=True, update with version CAS, in-place sort_order reorder refusing missing/dual/self anchors, hold create/redate/replace/lift, or spike add/expire) and publishes the one-way queue mirror after commit. Every refusal (Conductor fence, Room error envelope, invalid input, missing entry/anchor, store/version error) propagates loudly out of edit() with zero silent swallow.,
# ]
async def edit(wf, program, changes=None, *, page=QUEUE_PAGE, key="allocator_queue", remove=False,
               before=None, after=None, raw_entry=None, out=print, stamp_hold=True, resume_only=False,
               allow_create=True):
    """The single queue writer: SQLite first, the mirror strictly after the commit."""
    changes = dict(changes or {})
    store = None
    changed = False
    try:
        store, writer, room = _open_alloc()
        now = time.time()
        conductor_sid = _calling_conductor_session(room)
        if key == "spikes":
            changed = _edit_spikes(writer, room, program, changes, remove=remove, now=now,
                                   caller_conductor_session=conductor_sid)
        else:
            changed = _edit_queue(writer, room, program, changes, remove=remove, before=before, after=after,
                                  stamp_hold=stamp_hold, resume_only=resume_only, now=now,
                                  caller_conductor_session=conductor_sid, allow_create=allow_create)
    finally:
        if store is not None:
            try:
                store.close()
            except Exception:  # noqa: BLE001 - an already-closed writer closes nothing
                pass
    if changed:
        label = f"spike {program or 'new'}" if key == "spikes" else program
        out(f"🎛️ {label}: {'removed' if remove else 'committed'} in engine.sqlite3, {iso(time.time())}")
    if changed or remove:
        await _mirror(wf, page)
    return changed


def queue_flags(parser, *, keep=False):
    """The shared allocator-entry flags; care, note and hold carry prose with a file/stdin twin."""
    parser.add_argument("--queue-class", help="allocator entry class; optional, never a launch requirement")
    for field in ("care", "note", "hold"):
        prose_flag(parser, f"--queue-{field}",
                   help=f"allocator entry {field}; optional, never a launch requirement")
    if keep:
        parser.add_argument("--keep-hold", action="store_true", help="keep the allocator hold across this resume")


# @beacon[
#   id=oc-allocator-queue@require_holds,
#   slice_labels=opc-allocator-agent,opc-addressing,
#   kind=ast,
#   comment=The program fence before one allocator-overlay edit: each program a mutating verb changes (add, set, hold, lift, remove, move, both spike forms) is checked through conductor_fence.require_conductor_hold before any store opens, so a retired Conductor edits nobody's overlay and commits nothing. Reads (show, check) never ask, and every non-Conductor caller passes.,
# ]
def require_holds(programs) -> None:
    """Refuse a retired Conductor before an overlay edit names any program it no longer holds."""
    from conductor_fence import require_conductor_hold
    for program in dict.fromkeys(p for p in programs if p):
        require_conductor_hold(program)


async def event(program, args=None, **kwargs):
    """Use a separate client so an overlay failure never invalidates its caller's client.

    The typed overlay commits whether or not a client can be opened: the page is a one-way mirror, never the
    authority, so an unreachable Workflowy costs the mirror and never the queue row.
    """
    try:
        client, wf = None, None
        try:
            client = WorkflowyHTTP()
            wf = await client.__aenter__()
        except Exception as error:  # noqa: BLE001 - the mirror is optional; the typed write is not
            warn(f"{program}: the page mirror is unavailable ({error}); the typed overlay still commits")
        try:
            await lifecycle(wf, program, args, **kwargs)
        finally:
            if wf is not None:
                await client.__aexit__(None, None, None)
    except Exception as error:
        warn(f"{program}: {error}; lifecycle continues")


async def steer_event(program, args, text, *, resumed=False, fact=None):
    """Explicit queue words or a witnessed resume event; never infer intent from prose."""
    flags = any(getattr(args, f"queue_{field}", None) is not None for field in ("class", "care", "note", "hold"))
    if flags or resumed:
        await event(program, args, resume=resumed, fact=fact)


def card_done(program):
    """Start the one writer without waiting on it; a card acknowledgement never waits for the overlay."""
    try:
        subprocess.Popen(["bash", str(Path(__file__).with_name("oc.sh")), "allocator_queue", "remove", program],
                         stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr, start_new_session=True)
        print(f"🎛️ {program}: queued removal, card done, {iso(time.time())}", file=sys.stderr)
    except Exception as error:
        warn(f"{program}: card done queue removal was not started: {error}")


def _read_entry(program) -> tuple[dict | None, dict | None]:
    """(the committed entry, its one active hold); a missing or unreadable store is simply an absent overlay."""
    try:
        room = _open_room()
    except Exception:  # noqa: BLE001 - a program that was never queued has no store yet; the writer creates it
        return None, None
    try:
        return _entry_and_hold(room, program)
    except Exception:  # noqa: BLE001 - an odd overlay never changes a successful lifecycle event
        return None, None
    finally:
        room.store.close()


# @beacon[
#   id=oc-allocator-queue@lifecycle,
#   slice_labels=opc-allocator-agent,opc-allocator,
#   kind=ast,
#   comment=Best-effort lifecycle overlay updates against engine.sqlite3: full launches ensure an entry, explicit queue flags carry supplied words, resumes lift only resume releases, a keep-hold resume re-dates that hold's held_at instead, and seals or quick done remove entries. The current entry and its one active hold are read from Room, never a Workflowy note. Automatic output is factual; prose repair hints teach a quoted heredoc.,
# ]
async def lifecycle(wf, program, args=None, *, words=None, ensure=False, resume=False, remove=False,
                    fact=None, page=QUEUE_PAGE, show_rules=False):
    """A missing or odd overlay never changes a successful lifecycle event."""
    try:
        entry, hold = _read_entry(program)
        changes = {field: getattr(args, f"queue_{field}", None) for field in ("class", "care", "note", "hold")}
        changes = {k: v for k, v in changes.items() if v is not None}
        if remove:
            changed = await edit(wf, program, page=page, remove=True)
        else:
            if ensure or changes:
                if not entry and words:
                    changes.setdefault("words", words)
                if "hold" in changes:
                    changes.update(release="resume", held_at=iso(time.time()))
                await edit(wf, program, changes, page=page)
            held_resume = (resume and hold is not None
                           and hold.get("release_kind") == "resume"
                           and "hold" not in changes)
            if held_resume and not getattr(args, "keep_hold", False):
                if await edit(wf, program, {"hold": False}, page=page, resume_only=True):
                    print(f"🎛️ {program}: lifted on resume, {iso(time.time())}" + (f", {fact}" if fact else ""))
            elif held_resume:
                # Kept: date the hold after the card's resume stamp, so posture's backstop sees no later resume.
                stamp = datetime.fromtimestamp(time.time(), timezone.utc).isoformat().replace("+00:00", "Z")
                if await edit(wf, program, {"held_at": stamp}, page=page, resume_only=True):
                    print(f"🎛️ {program}: kept on resume: held_at re-dated {stamp}" + (f", {fact}" if fact else ""))
                else:
                    warn(f"{program}: kept on resume, but held_at was not re-dated; posture may report this hold "
                         "released")
            if show_rules and entry:
                shown = {**entry, "held": hold is not None,
                         "release": (hold or {}).get("release_kind"),
                         "hold": (hold or {}).get("reason_text")}
                print(f"🎛️ {program}: {json.dumps(shown, ensure_ascii=False, default=str)}")
                command = "lift" if hold is not None else "set"
                option = "--why-file -" if hold is not None else "--note-file -"
                print(f'  Change it: oc.sh allocator_queue {command} "{program}" {option} <<\'EOF\'   '
                      "# the literal words, then EOF alone on its own line")
            if ensure and not changes.get("note") and not (entry or {}).get("note"):
                warn(f"{program}: no queue note; add Dan’s words with "
                     f"oc.sh allocator_queue set \"{program}\" --note-file - <<'EOF'   # the literal words, then EOF alone on its own line")
        if remove and fact and changed:
            print(f"🎛️ {program}: {fact}, {iso(time.time())}")
    except Exception as error:
        warn(f"{program}: {error}; lifecycle continues")


def cited_session(text):
    return max([int(n) for n in re.findall(r"(?:Manager-Session-|Dan,\s*)(\d+)", str(text or ""))] or [0])


# @beacon[
#   id=oc-allocator-queue@check,
#   slice_labels=opc-allocator-agent,opc-allocator,
#   kind=ast,
#   comment=Read every recorded Dan rules steer in each listed program and prompt when its session is newer than the newest session the committed queue note cites: the note is read from engine.sqlite3 for every program the typed queue holds (a caller's stale copy is never trusted), all matches are paged through, and nothing is edited.,
# ]
async def check(wf, entries):
    """A session-number heuristic, not an automatic rewrite of Dan's words."""
    live: dict[str, str] = {}
    try:
        room = _open_room()
        try:
            for row in _items(room.allocator_queue()):
                if row.get("program"):
                    live[row["program"]] = str(row.get("note") or "")
        finally:
            room.store.close()
    except Exception as error:  # noqa: BLE001 - an unreadable store keeps the caller's own note
        warn(f"the committed queue is unreadable: {' '.join(str(error).split())[:160]}")
    findings = []
    for entry in entries or [{"program": program, "note": note} for program, note in live.items()]:
        handle = entry.get("program")
        if not handle:
            continue
        newest, offset = 0, 0
        try:
            while True:
                text = await wf.call("node", "search", {"root_handle": handle, "name_filter": "*📨 Steer*",
                                    "query": "Dan rules:", "context_lines": 0, "match_width": 0,
                                    "include_completed": True, "max_matches": 200, "offset": offset})
                newest = max(newest, cited_session(text))
                more = re.search(r"next_offset[\"']?\s*[:=]\s*(\d+)", text)
                if not more or int(more.group(1)) <= offset:
                    break
                offset = int(more.group(1))
            cited = cited_session(live[handle] if handle in live else entry.get("note"))
            if newest > cited:
                findings.append(f"{handle}: note cites session {cited or 'none'}; "
                                f"newest Dan rules steer cites session {newest}. Reread the note against that ruling.")
        except Exception as error:
            warn(f"{handle} note check unavailable: {error}")
    return findings


# ----------------------------------------------------------------------------- output


def _entry_line(entry: dict, rank_w: int) -> str:
    handle = entry.get("program") or entry.get("queue_key")
    rank = int(entry.get("rank") or 0)
    cls_care = f"{entry.get('class') or 'not recorded'}/{entry.get('care') or 'not recorded'}"
    if entry.get("held"):
        kind = entry.get("release_kind") or "not recorded"
        display = "dan" if kind == "manual" else kind
        why = _clip(entry.get("hold"), 56) if entry.get("hold") else "no reason"
        state = f"held ({display}: {why})"
    elif entry.get("unlined"):
        state = "unlined"
    else:
        state = "active"
    note_mark = " · note" if entry.get("note") else ""
    raw_words = str(entry.get("words") or "").strip()
    tail = "" if (not raw_words or raw_words == handle) else f" — {_clip(raw_words, 56)}"
    return f"  #{rank:<{rank_w}} {handle} {cls_care} · {state}{note_mark}{tail}"


def _spike_line(number: int, spike: dict) -> str:
    target = ", ".join(map(str, spike.get("programs") or spike.get("for") or ())) or "?"
    why = _clip(spike.get("why") or spike.get("note"), 56)
    return (f"  spike {number}: for {target} · from {spike.get('from') or iso(spike.get('starts_at'))} · "
            f"pace {spike.get('pace')} · release_by {iso(spike.get('release_by'))}"
            f" · {spike.get('state')}" + (f" — {why}" if why else ""))


def render_show(queue: dict, *, program: str | None = None, verbose: bool = False) -> str:
    """`oc.sh allocator_queue show`: one line per entry by default; full YAML for one program or --verbose."""
    entries = queue.get("entries") or []
    spikes = queue.get("spikes") or []
    if program:
        matches = [entry for entry in entries
                   if program in (entry.get("program"), entry.get("queue_key"))]
        if not matches:
            return f"No allocator_queue entry for {program}"
        return "\n".join(yaml.safe_dump(entry, sort_keys=False, allow_unicode=True, width=100000).rstrip()
                         for entry in matches)
    if verbose:
        parts = [_render_mirror(queue)]
        if spikes:
            parts.append(f"Spikes ({len(spikes)}):")
            parts.extend(_spike_line(number, spike) for number, spike in enumerate(spikes, 1))
        return "\n".join(parts)
    if not entries and not spikes:
        return "Allocator queue is empty."
    lines = []
    if entries:
        lines.append(f'Allocator queue ({len(entries)} entries · show "[ap:X]" or --verbose for full rows):')
        rank_w = len(str(max(int(entry.get("rank") or index) for index, entry in enumerate(entries, 1))))
        for entry in entries:
            lines.append(_entry_line(entry, rank_w))
    if spikes:
        lines.append(f"Spikes ({len(spikes)}):")
        for number, spike in enumerate(spikes, 1):
            lines.append(_spike_line(number, spike))
    return "\n".join(lines)


def _render_mirror(queue: dict) -> str:
    """The queue page's own YAML, rendered from the committed generation the mirror publishes."""
    from engine.alloc.render import _queue_snapshot, render_queue_mirror
    from engine.store import Store
    store = None
    try:
        store = Store.reader()
        with store.read_snapshot():
            return render_queue_mirror(_queue_snapshot(store)).rstrip()
    except Exception:  # noqa: BLE001 - a typed dump of the read rows is always available
        return "\n".join(yaml.safe_dump(entry, sort_keys=False, allow_unicode=True, width=100000).rstrip()
                         for entry in queue.get("entries") or [])


def _show(args) -> int:
    """Read the committed queue and print it; a read never opens a mirror client."""
    from oc_posture import read_queue_from_room
    queue, source, error = read_queue_from_room()
    if queue is None:
        print(f"allocator_queue: {error or 'the allocator queue is unreadable'}", file=sys.stderr)
        return 2
    if args.json:
        entries = [entry for entry in queue["entries"]
                   if not args.program or args.program in (entry.get("program"), entry.get("queue_key"))]
        print(json.dumps({**queue, "source": source, "entries": entries},
                         ensure_ascii=False, indent=2, default=str))
    else:
        print(render_show(queue, program=args.program, verbose=args.verbose))
    return 0


def _parse_bool_flag(raw: str) -> bool:
    if not isinstance(raw, str):
        raise argparse.ArgumentTypeError(f"invalid boolean value {raw!r}: use true or false")
    text = raw.strip().lower()
    if text == "true":
        return True
    if text == "false":
        return False
    raise argparse.ArgumentTypeError(f"invalid boolean value {raw!r}: use true or false")


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--page", default=QUEUE_PAGE, help="mirror page handle; the engine is the authority either way")
    sub = p.add_subparsers(dest="command", required=True)
    show = sub.add_parser("show")
    show.add_argument("program", nargs="?")
    show.add_argument("--json", action="store_true")
    show.add_argument("-v", "--verbose", action="store_true",
                      help="print the whole queue page YAML including complete notes and holds")
    sub.add_parser("check")
    sub.add_parser("normalize", help="a no-op: holds already carry their typed reason in engine.sqlite3")
    for name in ("add", "set", "hold", "lift", "remove", "move"):
        child = sub.add_parser(name)
        child.add_argument("program")
        if name in ("add", "set"):
            child.add_argument("--class", dest="klass")
            for field in ("words", "care", "note"):
                prose_flag(child, f"--{field}", help=f"allocator entry {field}")
            child.add_argument("--release")
            child.add_argument("--unlined", type=_parse_bool_flag, metavar="{true,false}")
        if name in ("hold", "lift"):
            prose_flag(child, "--why", required=name == "hold",
                       help="why the hold, in a word or a line" if name == "hold" else "why it is lifted")
        if name == "hold":
            child.add_argument("--release", required=True)
        if name == "move":
            where = child.add_mutually_exclusive_group(required=True)
            where.add_argument("--before")
            where.add_argument("--after")
    spike = sub.add_parser("spike").add_subparsers(dest="action", required=True)
    spike.add_parser("remove").add_argument("number", type=int, help="one-based spike number from show")
    add = spike.add_parser("add")
    add.add_argument("--for", dest="programs", nargs="+", required=True)
    for field in ("from", "pace", "release_by"):
        add.add_argument("--" + field.replace("_", "-"), dest=field, required=True)
    prose_flag(add, "--why", required=True, help="why this spike, in a word or a line")
    add.add_argument("--on", nargs="+")
    return p


def _verb_programs(args) -> list:
    """The programs one mutating verb names, for the Conductor fence before anything opens."""
    if args.command in ("show", "check", "normalize"):
        return []
    if args.command == "spike":
        if args.action == "add":
            return list(args.programs or [])
        room = _open_room()
        try:
            spikes = _items(room.allocator_spikes(active_only=False))
        finally:
            room.store.close()
        row = spikes[args.number - 1] if 0 < args.number <= len(spikes) else None
        return list((row or {}).get("programs") or ())
    return [getattr(args, "program", None)]


async def run(args):
    require_holds(_verb_programs(args))
    if args.command == "show":
        return _show(args)
    if args.command == "normalize":
        print("🎛️ allocator queue: every hold already carries its typed reason in engine.sqlite3; nothing to convert.")
        return 0
    client, wf = None, None
    try:
        client = WorkflowyHTTP()
        wf = await client.__aenter__()
    except Exception as error:  # noqa: BLE001 - the typed write commits whether or not the mirror can
        warn(f"the page mirror is unavailable ({error}); the typed write still commits")
    try:
        if args.command == "check":
            from oc_posture import read_queue_from_room
            queue, _, error = read_queue_from_room()
            if error:
                warn(error)
            print("\n".join(await check(wf, (queue or {}).get("entries") or []))
                  or "No notes lag a recorded Dan rules session.")
        elif args.command == "spike":
            values = {k: v for k, v in vars(args).items()
                      if k in ("from", "pace", "release_by", "why", "on") and v is not None}
            if args.action == "add":
                values["for"] = args.programs
            await edit(wf, getattr(args, "number", None), values, page=args.page, key="spikes",
                       remove=args.action == "remove")
        elif args.command == "move":
            await edit(wf, args.program, page=args.page, before=args.before, after=args.after, allow_create=False)
        else:
            changes = {k: v for k, v in vars(args).items()
                       if k in ("words", "care", "note", "release", "unlined") and v is not None}
            if getattr(args, "klass", None) is not None:
                changes["class"] = args.klass
            if args.command == "hold":
                changes.update(hold=args.why, held_at=iso(time.time()))
            if args.command == "lift":
                changes["hold"] = False
                changes["why"] = args.why
                if args.why:
                    print(f"🎛️ {args.program}: {args.why}")
            await edit(wf, args.program, changes, page=args.page, remove=args.command == "remove",
                       allow_create=(args.command == "add"))
    finally:
        if wf is not None:
            await client.__aexit__(None, None, None)
    return 0


# @beacon[
#   id=oc-allocator-queue@main,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Run the allocator overlay verbs through oc.sh: read-only show (exiting 2 on unreadable queue) and check never open a writer, and every mutation commits engine.sqlite3 first and then publishes the one-way queue mirror. A Conductor that no longer holds a program is refused with exit 5 before any write or inside the transaction. Invalid flags, missing required inputs, Room errors, and all other failures print to stderr and exit non-zero (2).,
# ]
def main(argv=None):
    try:
        args = parser().parse_args(argv)
        return asyncio.run(run(args))
    except SystemExit as exc:
        return 0 if exc.code is None else (int(exc.code) if isinstance(exc.code, int) else 1)
    except Exception as error:
        if type(error).__name__ == "ConductorRetiredError":
            print(str(error), file=sys.stderr)
            return 5
        print(f"allocator_queue: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
