#!/usr/bin/env python3
"""Dan's allocator overlay: show, add, set, hold, lift, remove, move and spike.

`engine.sqlite3` is the one authority, behind `engine.alloc.Allocator` for every write and behind `Room` for
every read. A mutation commits in SQLite first and a one-way post-commit mirror publishes the queue page
(`--page` selects that page), so a mirror failure never rolls a commit back. Run through oc.sh.
Only --words, --care, --note and --why carry supplied words; every prose flag also takes a
--X-file PATH, or - for stdin, read literally.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import sys
import time
from typing import Any
import uuid

import yaml

from oc_allocator_compile import LANGUAGE, care_value, prose_flag
from oc_posture import QUEUE_PAGE, iso, parse_moment

WorkflowyHTTP = None


def _workflowy_http_cls():
    if WorkflowyHTTP is not None:
        return WorkflowyHTTP
    from oc_common import WorkflowyHTTP as _cls
    return _cls

AP_HANDLE = re.compile(r"^(?:program:)?\[ap:[A-Za-z0-9]+\]$", re.I)
CLASSES = ("critical", "important", "background")
_MISSING = object()


def warn(text):
    print(f"⚠️ allocator queue: {text}", file=sys.stderr)


def _clip(text, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else clean[: max(limit - 1, 1)].rstrip() + "…"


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
    if prog is None:
        rows = _items(room.allocator_queue(queue_key=key_id, include_removed=True))
        holds = _items(room.allocator_holds(queue_key=key_id, active_only=True))
        entry = next((row for row in rows if row.get("queue_key") == key_id), None)
        hold = next((row for row in holds if row.get("queue_key") == key_id), None)
        return entry, hold
    rows = _items(room.allocator_queue(program=prog, include_removed=True))
    holds = _items(room.allocator_holds(program=prog, active_only=True))
    entry = next((row for row in rows if row.get("program") == prog), None)
    hold = next((row for row in holds if row.get("program") == prog), None)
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
        blockers = [str(b) for b in active.get("blockers") or ()]
        if kind == "sealed" and not blockers:
            raise ValueError("existing sealed hold requires at least one blocker program handle")
        return kind, active.get("release_at"), blockers
    if lowered == "resume":
        return "resume", None, []
    if lowered in ("dan", "manual"):
        return "manual", None, []
    if lowered == "sealed" or lowered.startswith("sealed "):
        raw_blockers = [token for token in text.split()[1:] if token]
        if not raw_blockers:
            raise ValueError("--release sealed requires at least one blocker program handle")
        from engine.alloc import canonical_program
        blockers = list(dict.fromkeys(canonical_program(token) for token in raw_blockers))
        return "sealed", None, blockers
    if lowered.startswith("at "):
        ts = _parse_strict_moment(text[3:].strip(), f"invalid --release timestamp: {release!r}")
        return "at", ts, []
    raise ValueError(f"unknown --release value: {release!r}")


def _room_queue_snapshot(room) -> dict:
    """Build the mirror snapshot strictly from Room answers via engine.alloc.render.queue_snapshot."""
    from engine.alloc.render import queue_snapshot
    return queue_snapshot(room)


async def _mirror(wf, page) -> dict | None:
    """Publish the committed queue page strictly after the commit, reading only through Room."""
    if wf is None:
        return None
    from engine.alloc.render import _push_note, _queue_generation, render_queue_mirror
    room = None
    try:
        room = _open_room()
        snapshot = _room_queue_snapshot(room)
        text = render_queue_mirror(snapshot)
        generation = _queue_generation(snapshot)
    except Exception as error:  # noqa: BLE001 — SQLite stays committed; name the failure in output
        detail = " ".join(str(error).split())[:200] or type(error).__name__
        warn(f"the queue page was not mirrored: {detail}")
        return {"mirror_synced": False, "handle": page, "error": detail}
    finally:
        if room is not None:
            room.store.close()
    try:
        await _push_note(wf, page, text)
    except Exception as error:  # noqa: BLE001 — SQLite stays committed; name the failure in output
        detail = " ".join(str(error).split())[:200] or type(error).__name__
        warn(f"the queue page was not mirrored: {detail}")
        return {"mirror_synced": False, "handle": page, "error": detail}
    return {"mirror_synced": True, "handle": page, "mirror_generation": generation}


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
    for flag_col in ("unlined", "audit_final"):
        if flag_col in changes:
            raw_flag = changes.get(flag_col)
            if raw_flag is None:
                updates[flag_col] = None
            elif isinstance(raw_flag, bool):
                updates[flag_col] = int(raw_flag)
            elif type(raw_flag) is int and raw_flag in (0, 1):
                updates[flag_col] = raw_flag
            else:
                raise ValueError(f"{flag_col}: expected bool (true or false), got {raw_flag!r}")
    if "class" in changes:
        raw_class = changes.get("class")
        if not isinstance(raw_class, str) or not raw_class.strip():
            raise ValueError("class: use critical, important, or background; 'ordinary' is refused")
        klass = raw_class.strip().lower()
        if klass not in CLASSES:
            raise ValueError("class: use critical, important, or background; 'ordinary' is refused")
        updates["class"] = klass
    for column in ("lines_fixed", "demand_lines", "lines_min", "lines_max"):
        if column not in changes:
            continue
        raw_lines = changes[column]
        if raw_lines is None:
            updates[column] = None
            continue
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
    if "share" in changes:
        raw_share = changes["share"]
        if raw_share is None:
            updates["share"] = None
        else:
            if isinstance(raw_share, bool):
                raise ValueError(f"share: expected a finite number in (0, 1], got {raw_share!r}")
            if isinstance(raw_share, (int, float)):
                share_val = float(raw_share)
            elif isinstance(raw_share, str) and raw_share.strip():
                try:
                    share_val = float(raw_share.strip())
                except ValueError as exc:
                    raise ValueError(f"share: expected a finite number in (0, 1], got {raw_share!r}") from exc
            else:
                raise ValueError(f"share: expected a finite number in (0, 1], got {raw_share!r}")
            if not (math.isfinite(share_val) and 0.0 < share_val <= 1.0):
                raise ValueError(f"share: expected a finite number in (0, 1], got {raw_share!r}")
            updates["share"] = share_val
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


def _plan_hold_action(active, changes: dict, *, key_id, prog, now: float, stamp_hold: bool) -> dict | None:
    """Build the hold mutation payload for one atomic Allocator.apply_queue_edit call, or None."""
    hold_change = changes.get("hold", _MISSING)
    touched = "release" in changes or "held_at" in changes
    if hold_change is _MISSING:
        if "release" in changes and active is None:
            _release_parts(changes.get("release"), None)
            raise ValueError(f"{key_id}: --release requires an active hold")
        if "held_at" in changes and active is None:
            raise ValueError(f"{key_id}: held_at requires an active hold")
        if not (touched and active is not None):
            return None
    if hold_change is False:
        if active is None:
            return None
        return {
            "op": "lift",
            "hold_id": active["hold_id"],
            "reason": str(changes.get("why") or ""),
            "expected_version": active["version"],
        }
    if hold_change is None:
        return None
    kind, release_at, blockers = _release_parts(changes.get("release"), active)
    reason = hold_change if isinstance(hold_change, str) else ""
    held_at = None
    if changes.get("held_at") is not None:
        held_at = _parse_strict_moment(
            changes.get("held_at"),
            f"invalid held_at timestamp: {changes.get('held_at')!r}",
        )
    elif stamp_hold:
        held_at = now
    if active is not None:
        active_kind = active.get("release_kind")
        if not isinstance(active_kind, str) or not active_kind.strip():
            raise ValueError("existing hold release_kind is not recorded")
        same_shape = (
            active_kind == kind
            and active.get("release_at") == release_at
            and [str(b) for b in active.get("blockers") or ()] == blockers
        )
        effective_reason = reason or str(active.get("reason_text") or "")
        updates = {"reason_text": effective_reason}
        if held_at is not None:
            updates["held_at"] = held_at
        if same_shape:
            return {
                "op": "set",
                "hold_id": active["hold_id"],
                "row": updates,
                "expected_version": active["version"],
            }
        return {
            "op": "replace",
            "lift": {
                "hold_id": active["hold_id"],
                "reason": reason or "replaced",
                "expected_version": active["version"],
            },
            "create": {
                "row": {
                    "hold_id": f"hold-{key_id}-{int(now)}-{uuid.uuid4().hex[:8]}",
                    "queue_key": key_id,
                    "program": prog,
                    "state": "active",
                    "held_at": held_at if held_at is not None else now,
                    "release_kind": kind,
                    "release_at": release_at,
                    "reason_text": effective_reason,
                },
                "blockers": blockers,
            },
        }
    return {
        "op": "create",
        "row": {
            "hold_id": f"hold-{key_id}-{int(now)}-{uuid.uuid4().hex[:8]}",
            "queue_key": key_id,
            "program": prog,
            "state": "active",
            "held_at": held_at if held_at is not None else now,
            "release_kind": kind,
            "release_at": release_at,
            "reason_text": reason,
        },
        "blockers": blockers,
    }


def _edit_queue(writer, room, program, changes: dict, *, remove, before, after, stamp_hold,
                resume_only, now: float, allow_create: bool = True, caller=None, env=None) -> bool:
    """One queue CLI invocation's typed write in ONE atomic I-3 fenced Store.write('alloc') transaction."""
    prog, key_id = _program_key(program)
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
        writer.remove_queue_entry(
            queue_key=entry["queue_key"],
            expected_version=entry["version"],
            caller=caller,
            env=env,
        )
        return True
    updates = _queue_updates(changes)
    create_row = None
    queue_update = None
    reorder_updates: list[dict] = []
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
        create_row = {"queue_key": key_id, "words": key_id, **updates}
        if prog is not None:
            create_row["program"] = prog
    else:
        if before or after:
            all_rows = _items(room.allocator_queue(include_removed=False))
            wanted_order = _desired_order(all_rows, key_id, before, after)
            updates["sort_order"] = wanted_order[key_id]
            rows_by_key = {row["queue_key"]: row for row in all_rows}
            for queue_key, position in wanted_order.items():
                if queue_key == key_id:
                    continue
                peer = rows_by_key.get(queue_key)
                if peer is not None and int(peer.get("sort_order") or 0) != position:
                    reorder_updates.append({
                        "queue_key": queue_key,
                        "sort_order": position,
                        "expected_version": peer["version"],
                    })
        _validate_release_changes(active, changes, key_id=key_id)
        if updates:
            queue_update = {
                "queue_key": entry["queue_key"],
                "row": updates,
                "expected_version": entry["version"],
            }
    hold_action = _plan_hold_action(
        active, changes, key_id=key_id, prog=prog, now=now, stamp_hold=stamp_hold,
    )
    if create_row is None and queue_update is None and hold_action is None and not reorder_updates:
        return False
    writer.apply_queue_edit(
        create_row=create_row,
        queue_update=queue_update,
        hold_action=hold_action,
        reorder_updates=reorder_updates,
        now=now,
        caller=caller,
        env=env,
    )
    return True


def _edit_spikes(writer, room, program, changes: dict, *, remove, now: float,
                 caller=None, env=None) -> bool:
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
        writer.set_spike(
            spike_id=row["spike_id"],
            state="expired",
            cancelled_at=now,
            expected_version=row["version"],
            caller=caller,
            env=env,
        )
        return True
    start = _parse_strict_moment(changes.get("from"), "a spike needs valid --from and --release-by timestamps")
    release = _parse_strict_moment(
        changes.get("release_by"),
        "a spike needs valid --from and --release-by timestamps",
    )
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
    writer.create_spike(
        row={
            "spike_id": f"spike-{int(now)}-{len(spikes) + 1}",
            "label": _clip(why, 80) or "spike",
            "starts_at": start,
            "release_by": release,
            "pace": pace,
            "state": "pending",
            "note": "" if why is None else str(why),
        },
        programs=programs,
        families=families,
        caller=caller,
        env=env,
    )
    return True


# @beacon[
#   id=oc-allocator-queue@edit,
#   slice_labels=opc-allocator-agent,opc-allocator,
#   kind=ast,
#   comment=The single queue writer behind I-3 fenced Allocator acts: commits one compound queue edit (create or update including nullable R15 lines_fixed/demand_lines/share clears, hold create/redate/replace/lift rejecting bare sealed, and peer sort_order reorder with per-row I-3 fences) atomically inside ONE Store.write('alloc') transaction via Allocator.apply_queue_edit (or spike add/expire / queue remove) and publishes the one-way queue mirror strictly through Room after commit. Every refusal rolls back completely and propagates loudly with zero silent swallow.,
# ]
async def edit(wf, program, changes=None, *, page=QUEUE_PAGE, key="allocator_queue", remove=False,
               before=None, after=None, raw_entry=None, out=print, stamp_hold=True, resume_only=False,
               allow_create=True, caller=None, env=None):
    """The single queue writer: SQLite first behind I-3 fenced acts, the Room mirror strictly after the commit."""
    changes = dict(changes or {})
    store = None
    changed = False
    try:
        store, writer, room = _open_alloc()
        now = time.time()
        if key == "spikes":
            changed = _edit_spikes(writer, room, program, changes, remove=remove, now=now, caller=caller, env=env)
        else:
            changed = _edit_queue(
                writer, room, program, changes, remove=remove, before=before, after=after,
                stamp_hold=stamp_hold, resume_only=resume_only, now=now,
                allow_create=allow_create, caller=caller, env=env,
            )
    finally:
        if store is not None:
            store.close()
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


def validate_queue_args(args) -> dict[str, Any]:
    """Validate explicit `--queue-*` / `--keep-hold` flags BEFORE an owning act's first write (R12).

    Refuses invalid class (including retired `'ordinary'`), invalid care, empty note/hold, or
    non-boolean `keep_hold` by ValueError naming the flag and value; synthesizes zero defaults.
    """
    validated: dict[str, Any] = {}

    raw_class = getattr(args, "queue_class", None)
    if raw_class is not None:
        if not isinstance(raw_class, str) or raw_class.strip().lower() not in LANGUAGE["classes"]:
            allowed = ", ".join(LANGUAGE["classes"])
            raise ValueError(
                f"invalid --queue-class {raw_class!r}: must be one of {allowed} ('ordinary' is refused)"
            )
        validated["class"] = raw_class.strip().lower()

    raw_care = getattr(args, "queue_care", None)
    if raw_care is not None:
        if not isinstance(raw_care, str) or raw_care.strip().lower() not in LANGUAGE["care"]:
            allowed = ", ".join(LANGUAGE["care"])
            raise ValueError(f"invalid --queue-care {raw_care!r}: must be one of {allowed}")
        validated["care"] = raw_care.strip().lower()

    raw_note = getattr(args, "queue_note", None)
    if raw_note is not None:
        if not isinstance(raw_note, str) or not raw_note.strip():
            raise ValueError(f"invalid --queue-note {raw_note!r}: must be non-empty text")
        validated["note"] = raw_note.strip()

    raw_hold = getattr(args, "queue_hold", None)
    if raw_hold is not None:
        if not isinstance(raw_hold, str) or not raw_hold.strip():
            raise ValueError(f"invalid --queue-hold {raw_hold!r}: must be non-empty text")
        validated["hold"] = raw_hold.strip()

    keep_hold = getattr(args, "keep_hold", False)
    if type(keep_hold) is not bool:
        raise ValueError(f"invalid --keep-hold {keep_hold!r}: must be true or false")
    validated["keep_hold"] = keep_hold

    return validated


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
    commitments = []
    if entry.get("lines_fixed") is not None:
        commitments.append(f"fixed={entry['lines_fixed']}")
    if entry.get("demand_lines") is not None:
        commitments.append(f"demand={entry['demand_lines']}")
    if entry.get("share") is not None:
        commitments.append(f"share={entry['share']}")
    commit_mark = (" · " + " ".join(commitments)) if commitments else ""
    note_mark = " · note" if entry.get("note") else ""
    raw_words = str(entry.get("words") or "").strip()
    tail = "" if (not raw_words or raw_words == handle) else f" — {_clip(raw_words, 56)}"
    return f"  #{rank:<{rank_w}} {handle} {cls_care} · {state}{commit_mark}{note_mark}{tail}"


def _display_entry(entry: dict) -> dict:
    """Format one queue entry for YAML display, showing NULL nullable flags and R15 commitments as 'not recorded'."""
    shown = dict(entry)
    for flag_key in ("unlined", "audit_final"):
        val = shown.get(flag_key)
        shown[flag_key] = "not recorded" if val is None else bool(val)
    for r15_key in ("lines_fixed", "demand_lines", "share"):
        val = shown.get(r15_key)
        shown[r15_key] = "not recorded" if val is None else val
    return shown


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
        return "\n".join(yaml.safe_dump(_display_entry(entry), sort_keys=False, allow_unicode=True, width=100000).rstrip()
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
    """The queue page's own YAML, rendered strictly from Room (never Store.reader)."""
    from engine.alloc.render import render_queue_mirror
    room = _open_room()
    try:
        return render_queue_mirror(_room_queue_snapshot(room)).rstrip()
    finally:
        room.store.close()


def _show(args) -> int:
    """Read the committed queue and print it; a read never opens a mirror client."""
    from oc_posture import read_queue_from_room
    try:
        queue, source, error = read_queue_from_room()
    except Exception as exc:  # noqa: BLE001 - surface Room failure loudly with exit 2
        print(f"allocator_queue: {exc}", file=sys.stderr)
        return 2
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
    for name in ("add", "set", "hold", "lift", "remove", "move"):
        child = sub.add_parser(name)
        child.add_argument("program")
        if name in ("add", "set"):
            child.add_argument("--class", dest="klass")
            for field in ("words", "care", "note"):
                prose_flag(child, f"--{field}", help=f"allocator entry {field}")
            child.add_argument("--release")
            child.add_argument("--unlined", type=_parse_bool_flag, metavar="{true,false}")
            lf_group = child.add_mutually_exclusive_group()
            lf_group.add_argument("--lines-fixed", dest="lines_fixed", metavar="N",
                                  help="declared lines_fixed (non-negative integer N)")
            lf_group.add_argument("--clear-lines-fixed", dest="clear_lines_fixed", action="store_true",
                                  help="clear lines_fixed back to NULL (not recorded)")
            dl_group = child.add_mutually_exclusive_group()
            dl_group.add_argument("--demand-lines", dest="demand_lines", metavar="N",
                                  help="declared demand_lines (non-negative integer N)")
            dl_group.add_argument("--clear-demand-lines", dest="clear_demand_lines", action="store_true",
                                  help="clear demand_lines back to NULL (not recorded)")
            sh_group = child.add_mutually_exclusive_group()
            sh_group.add_argument("--share", dest="share", metavar="X",
                                  help="declared relative share X in (0, 1]")
            sh_group.add_argument("--clear-share", dest="clear_share", action="store_true",
                                  help="clear share back to NULL (not recorded)")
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


async def run(args):
    if args.command == "show":
        return _show(args)
    client, wf = None, None
    try:
        client = _workflowy_http_cls()()
        wf = await client.__aenter__()
    except Exception as error:  # noqa: BLE001 - the typed write commits whether or not the mirror can
        warn(f"the page mirror is unavailable ({error}); the typed write still commits")
    try:
        if args.command == "spike":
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
            for field, clear_flag in (
                ("lines_fixed", "clear_lines_fixed"),
                ("demand_lines", "clear_demand_lines"),
                ("share", "clear_share"),
            ):
                val = getattr(args, field, None)
                cleared = bool(getattr(args, clear_flag, False))
                if val is not None and cleared:
                    flag = "--" + field.replace("_", "-")
                    raise ValueError(f"cannot pass both {flag} and --clear-{field.replace('_', '-')}")
                if cleared:
                    changes[field] = None
                elif val is not None:
                    changes[field] = val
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
#   comment=Run the allocator overlay verbs through oc.sh: read-only show (displaying NULL unlined/audit_final/lines_fixed/demand_lines/share as not recorded; exiting 2 on unreadable queue) never opens a writer, and every mutating verb (including R15 --lines-fixed/--demand-lines/--share and --clear-* flags) commits atomically inside one I-3 fenced Store.write('alloc') transaction and then publishes the one-way queue mirror via Room. Authority refusals exit 5; invalid flags, bare sealed release, missing required inputs, Room errors, and all other failures print to stderr and exit non-zero (2).,
# ]
def main(argv=None):
    try:
        args = parser().parse_args(argv)
        return asyncio.run(run(args))
    except SystemExit as exc:
        return 0 if exc.code is None else (int(exc.code) if isinstance(exc.code, int) else 1)
    except Exception as error:
        if type(error).__name__ == "ConductorRetiredError" or getattr(error, "code", None) == "no_authority":
            print(str(error), file=sys.stderr)
            return 5
        print(f"allocator_queue: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
