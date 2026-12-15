"""F6 Desk-flow extension fillers (X8, X14, X18) and shared schedule/ring helpers (Design §5.4 F6 rev 37c).

Registered in config/field_ownership.toml under piece = "F6" (store_modules = ["desk"], zero
message_key_families). All reads inside X18 and X8 go through bounded Room readers and core
state primitives; no catalog-table probe, no hardcoded schedule fallback, no second classifier.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import time
from typing import Any, Callable, Mapping, Sequence

import seat_roles
from ..state import BoundFillerContext, FillerLoadError, StateRefused, messages, sessions

REQUIRED_SCHEDULED_SEATS: frozenset[str] = frozenset({"role:inbox", "role:desk"})
ALLOWED_SCHEDULED_SEATS: frozenset[str] = frozenset({"role:inbox", "role:desk", "role:allocator"})


def _load_scheduled_seats(path: Path | str | None = None) -> dict[str, int]:
    """Fail-closed reader for [scheduled_seats] in config/seat_roles.toml (zero code fallback)."""
    try:
        document = seat_roles.load_seat_roles(path=path)
    except seat_roles.InvalidSeatRolesConfig as err:
        raise StateRefused("seat_schedule_unconfigured", str(err)) from None

    raw = document.get("scheduled_seats")
    if not isinstance(raw, dict):
        raise StateRefused(
            "seat_schedule_unconfigured",
            "[scheduled_seats] table is missing or not a TOML table in config/seat_roles.toml",
        )
    missing = sorted(REQUIRED_SCHEDULED_SEATS - set(raw.keys()))
    if missing:
        raise StateRefused(
            "seat_schedule_unconfigured",
            f"[scheduled_seats] missing required seat key(s): {', '.join(missing)}",
        )
    parsed: dict[str, int] = {}
    for seat, period in raw.items():
        if seat not in ALLOWED_SCHEDULED_SEATS:
            raise StateRefused(
                "seat_schedule_unconfigured",
                f"[scheduled_seats] contains disallowed seat {seat!r} (allowed: {sorted(ALLOWED_SCHEDULED_SEATS)})",
            )
        if type(period) is not int or period <= 0:
            raise StateRefused(
                "seat_schedule_unconfigured",
                f"[scheduled_seats].{seat} must be a positive integer in seconds, got {period!r}",
            )
        parsed[seat] = period
    return parsed


def _is_ring_root(tx: Any, msg: int | Mapping[str, Any]) -> bool:
    """Single F6 semantic-root ring classifier over core messages.root_of (R37b-5)."""
    return messages.root_of(tx, msg)["kind"] == "ring"


def _parse_msg_id(value: Any) -> int:
    if isinstance(value, bool):
        raise StateRefused("invalid_argument", f"invalid message id: {value!r}")
    if isinstance(value, int):
        mid = value
    elif isinstance(value, str):
        text = value.strip()
        if text[:2].lower() == "m-" and text[2:].isdigit():
            mid = int(text[2:])
        elif text.isdigit():
            mid = int(text)
        else:
            raise StateRefused("invalid_argument", f"invalid message id: {value!r}")
    else:
        raise StateRefused("invalid_argument", f"invalid message id: {value!r}")
    if mid < 1:
        raise StateRefused("invalid_argument", f"message id must be positive, got {value!r}")
    return mid


def _exhaust_relays_for_message(room: Any, relay_msg_id: int, *, tx: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        res = room.desk_relays_for_message(relay_msg_id, limit=200, cursor=cursor, tx=tx)
        if not res["ok"]:
            raise StateRefused(str(res["code"]), str(res["message"]))
        rows.extend(res["items"])
        if not res["has_more"]:
            break
        cursor = res["next_cursor"]
    return rows


# @beacon[
#   id=engine-desk-fillers@x14_scheduled_wake,
#   slice_labels=opc-desk-rulings,opc-data-map,opc-engine,
#   kind=ast,
#   comment=F6 X14 wake filler (phase='wake' only; phase='record' no-op): Step 0 unconditionally validates REQUIRED_SCHEDULED_SEATS in config/seat_roles.toml (seat_schedule_unconfigured), skips explicit wake or carry/ring or unscheduled addresses, and returns clock-aligned at:<(floor(now)//period_s + 1)*period_s>.,
# ]
def x14_scheduled_wake(
    tx: Any,
    *,
    phase: str,
    sender: str | None,
    to: str,
    kind: str,
    key: str,
    wake: str | None,
    door: str | None = None,
    message_id: int | None = None,
    now: float | None = None,
    original_text: str | None = None,
    reply_segments_json: str | None = None,
    author_kind: str | None = None,
) -> str | None:
    """Assign clock-aligned `at:T` wake at message birth for configured scheduled seats (Design §5.4.1)."""
    del tx, sender, key, door, message_id, original_text, reply_segments_json, author_kind
    if phase != "wake":
        return None
    # Step 0: unconditional fail-closed validation on every wake call.
    schedule = _load_scheduled_seats()
    # Step 1: explicit wake, carry/ring, or non-scheduled address keeps core default.
    if wake is not None or kind in ("carry", "ring") or to not in schedule:
        return None
    # Step 2: first integer UTC epoch multiple of period_s strictly after floor(now).
    period_s = schedule[to]
    ts = time.time() if now is None else float(now)
    next_tick = (int(math.floor(ts)) // period_s + 1) * period_s
    return f"at:{next_tick}"


# @beacon[
#   id=engine-desk-fillers@x18_answer_custodian,
#   slice_labels=opc-desk-rulings,opc-data-map,opc-engine,
#   kind=ast,
#   comment=F6 X18 answer-obligation gate (CH-F6-1): reads desk_relays, desk_run_items, desk_runs, and caller session solely via bounded Room queries on tx (failing closed on unknown_coverage) and enforces the exact 4-case single-owner custodian truth table (role:desk, role:primary, program:[ap:P], concrete/other).,
# ]
def x18_answer_custodian(
    tx: Any,
    *,
    caller: str,
    root: Mapping[str, Any],
    reply_to_id: int,
) -> None:
    """Enforce single-custodian answer ownership for `kind='answer'` (Design §5.4.3 / CH-F6-1)."""
    from ..room import Room

    del reply_to_id
    room = Room.over(tx.store)
    root_id = int(root["id"])

    latest_res = room.desk_relay_for_root(root_id, tx=tx)
    if not latest_res["ok"]:
        raise StateRefused(str(latest_res["code"]), str(latest_res["message"]))
    latest = latest_res["data"]
    custodian = root["to"] if latest is None else latest["to_seat"]

    def _caller_role() -> str | None:
        sres = room.session(caller, tx=tx, live=False)
        if not sres["ok"]:
            if sres["code"] == "not_found":
                return None
            raise StateRefused(str(sres["code"]), str(sres["message"]))
        return sres["data"].get("role")

    # Case A: custodian == 'role:desk'
    if custodian == "role:desk":
        if sessions.holds(tx, caller, "role:inbox"):
            raise StateRefused("obligation_relayed", f"ask M-{root_id} was relayed to role:desk")
        if sessions.holds(tx, caller, "role:desk"):
            raise StateRefused(
                "must_answer_in_desk_run",
                f"ask M-{root_id} must be answered by its open desk-run session, not role:desk",
            )
        open_res = room.desk_open_item_for_root(root_id, tx=tx)
        if not open_res["ok"]:
            raise StateRefused(str(open_res["code"]), str(open_res["message"]))
        open_item = open_res["data"]
        if open_item is None or open_item["exit"] is not None:
            raise StateRefused(
                "not_answer_holder",
                f"ask M-{root_id} has no open unexited Desk run item",
            )
        run_res = room.desk_run(open_item["run_id"], tx=tx)
        if not run_res["ok"]:
            raise StateRefused(str(run_res["code"]), str(run_res["message"]))
        run = run_res["data"]
        if run is not None and run["state"] == "open" and caller == run["desk_session"]:
            return None
        if _caller_role() == "desk-run":
            raise StateRefused(
                "item_not_in_run",
                f"ask M-{root_id} is owned by Desk run {open_item['run_id']}, not caller {caller!r}",
            )
        raise StateRefused(
            "not_answer_holder",
            f"caller {caller!r} is not the open desk-run session for ask M-{root_id}",
        )

    # Case B: custodian == 'role:primary'
    if custodian == "role:primary":
        if latest is not None and (
            sessions.holds(tx, caller, "role:inbox")
            or sessions.holds(tx, caller, "role:desk")
            or _caller_role() == "desk-run"
        ):
            raise StateRefused(
                "obligation_escalated_to_primary",
                f"ask M-{root_id} custody is with role:primary",
            )
        if sessions.holds(tx, caller, "role:primary"):
            return None
        raise StateRefused(
            "not_answer_holder",
            f"caller {caller!r} does not hold role:primary for ask M-{root_id}",
        )

    # Case C: custodian.startswith('program:')
    if isinstance(custodian, str) and custodian.startswith("program:"):
        if latest is not None and (
            sessions.holds(tx, caller, "role:inbox")
            or sessions.holds(tx, caller, "role:desk")
            or _caller_role() == "desk-run"
        ):
            raise StateRefused(
                "obligation_delegated_to_program",
                f"ask M-{root_id} custody is delegated to {custodian}",
            )
        if sessions.holds(tx, caller, custodian):
            return None
        raise StateRefused(
            "not_answer_holder",
            f"caller {caller!r} does not hold {custodian} for ask M-{root_id}",
        )

    # Case D: all other custodians (latest is None: role:inbox, role:allocator, or concrete session id)
    if caller == custodian or sessions.holds(tx, caller, custodian):
        return None
    raise StateRefused(
        "not_answer_holder",
        f"caller {caller!r} is not custodian {custodian!r} for ask M-{root_id}",
    )


# @beacon[
#   id=engine-desk-fillers@x8_start_run,
#   slice_labels=opc-desk-rulings,opc-data-map,opc-engine,
#   kind=ast,
#   comment=F6 X8 dispatch filler run inside U2-P5 Tx2 ('desk','state'): no-op for non-desk-run roles; for desk-run attests caller holds role:desk or role:primary, validates open desk-run session W, re-derives exact unclaimed (root_id, source_id, prior_released_run_id) rejecting ring roots (_is_ring_root) and open-item collisions (item_claimed) and drift (batch_changed_before_dispatch), and inserts desk_runs(open) + desk_run_items(open).,
# ]
def x8_start_run(
    tx: Any,
    *,
    caller: str,
    session_id: str,
    m1_message_id: int,
    role: str | None = None,
    ring_message_id: int | None = None,
    dispatch_args: Mapping[str, Any] | None = None,
    run_id: str | None = None,
    from_messages: Sequence[int | str] | None = None,
    expected_items: Sequence[tuple[int, int, str | None]] | None = None,
    desk_label: str | None = None,
    mode_by_program: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Commit Desk run and claimed item rows inside U2-P5 Tx2 (`("desk", "state")`; Design §5.4.4)."""
    del ring_message_id
    if role is not None and role != "desk-run":
        return None

    extra = dispatch_args if isinstance(dispatch_args, Mapping) else {}
    eff_run_id = run_id if run_id is not None else extra.get("run_id")
    eff_from_messages = from_messages if from_messages is not None else extra.get("from_messages")
    eff_expected_items = expected_items if expected_items is not None else extra.get("expected_items")
    eff_desk_label = desk_label if desk_label is not None else extra.get("desk_label")
    eff_mode_by_program = mode_by_program if mode_by_program is not None else extra.get("mode_by_program")

    if not isinstance(eff_run_id, str) or not eff_run_id.strip():
        raise StateRefused("invalid_argument", "X8 desk-run dispatch requires non-empty run_id")
    if eff_from_messages is None or not isinstance(eff_from_messages, (list, tuple)) or not eff_from_messages:
        raise StateRefused("invalid_argument", "X8 desk-run dispatch requires non-empty from_messages")
    if eff_expected_items is None or not isinstance(eff_expected_items, (list, tuple)):
        raise StateRefused("invalid_argument", "X8 desk-run dispatch requires expected_items")

    # 1. Verify caller holds role:desk or role:primary, and W is open desk-run child not already in desk_runs.
    if not (sessions.holds(tx, caller, "role:desk") or sessions.holds(tx, caller, "role:primary")):
        raise StateRefused(
            "no_authority",
            f"caller {caller!r} holds neither role:desk nor role:primary for Desk run start",
        )
    from ..room import Room

    room = Room.over(tx.store)
    w_res = room.session(session_id, tx=tx, live=False)
    if not w_res["ok"]:
        raise StateRefused(str(w_res["code"]), str(w_res["message"]))
    w_row = w_res["data"]
    if w_row.get("close_requested_at") is not None:
        raise StateRefused("session_not_open", f"desk-run session {session_id!r} already has close requested")
    if w_row.get("role") != "desk-run":
        raise StateRefused(
            "invalid_session_role",
            f"session {session_id!r} has role {w_row.get('role')!r}, expected 'desk-run'",
        )
    if w_row.get("parent") != caller:
        raise StateRefused(
            "parent_mismatch",
            f"session {session_id!r} parent {w_row.get('parent')!r} does not equal caller {caller!r}",
        )
    already_run = tx.execute(
        "SELECT run_id FROM desk_runs WHERE desk_session = ? LIMIT 1",
        (session_id,),
    ).fetchone()
    if already_run is not None:
        raise StateRefused(
            "session_already_assigned",
            f"session {session_id!r} is already named by desk_runs row {already_run['run_id']}",
        )

    # 2. Re-derive exact unclaimed (root_id, source_id, prior_released_run_id) from tx over from_messages.
    expanded_by_root: dict[int, int] = {}
    expanded_order: list[tuple[int, int]] = []
    for raw_mid in eff_from_messages:
        mid = _parse_msg_id(raw_mid)
        m_res = room.message(mid, tx=tx)
        if not m_res["ok"]:
            raise StateRefused(str(m_res["code"]), str(m_res["message"]))
        m_row = m_res["data"]
        if m_row["to"] != "role:desk" or m_row["state"] != "passed":
            raise StateRefused(
                "invalid_batch_item",
                f"message M-{mid} has to={m_row['to']!r}, state={m_row['state']!r}; expected to='role:desk', state='passed'",
            )
        root_row = messages.root_of(tx, mid)
        if _is_ring_root(tx, root_row):
            raise StateRefused(
                "ring_not_batch_item",
                f"message M-{mid} (root M-{root_row['id']}) is ring-rooted and cannot enter a Desk batch",
            )
        source_id = int(root_row["id"])
        relays = _exhaust_relays_for_message(room, source_id, tx=tx)
        pairs = (
            [(int(rel["root_message_id"]), source_id) for rel in relays]
            if relays
            else [(source_id, source_id)]
        )
        for root_id, src_id in pairs:
            prev_src = expanded_by_root.get(root_id)
            if prev_src is not None:
                if prev_src != src_id:
                    raise StateRefused(
                        "duplicate_root",
                        f"root M-{root_id} expanded from multiple sources: M-{prev_src} and M-{src_id}",
                    )
                continue
            expanded_by_root[root_id] = src_id
            expanded_order.append((root_id, src_id))

    unclaimed: list[tuple[int, int]] = []
    for root_id, src_id in expanded_order:
        done_row = tx.execute(
            "SELECT 1 FROM desk_run_items INDEXED BY desk_run_items_root_source "
            "WHERE root_message_id = ? AND source_message_id = ? AND state = 'done' LIMIT 1",
            (root_id, src_id),
        ).fetchone()
        if done_row is None:
            unclaimed.append((root_id, src_id))

    if not unclaimed:
        raise StateRefused("all_items_already_done", "all items in from_messages are already done")

    actual: list[tuple[int, int, str | None]] = []
    for root_id, src_id in unclaimed:
        open_res = room.desk_open_item_for_root(root_id, tx=tx)
        if not open_res["ok"]:
            raise StateRefused(str(open_res["code"]), str(open_res["message"]))
        open_item = open_res["data"]
        if open_item is not None:
            raise StateRefused(
                "item_claimed",
                f"root M-{root_id} is already open in Desk run {open_item['run_id']}",
                details={"root_message_id": root_id, "run_id": open_item["run_id"]},
            )
        rel_row = tx.execute(
            "SELECT run_id FROM desk_run_items INDEXED BY desk_run_items_root_released "
            "WHERE root_message_id = ? AND state = 'released' ORDER BY run_id DESC LIMIT 1",
            (root_id,),
        ).fetchone()
        prior_released = rel_row["run_id"] if rel_row is not None else None
        actual.append((root_id, src_id, prior_released))

    normalized_expected = [
        (int(item[0]), int(item[1]), (None if item[2] is None else str(item[2])))
        for item in eff_expected_items
    ]
    if actual != normalized_expected:
        raise StateRefused(
            "batch_changed_before_dispatch",
            f"batch changed before dispatch: expected {normalized_expected!r}, got {actual!r}",
            details={"expected": normalized_expected, "actual": actual},
        )

    # 3. Insert desk_runs(state='open') and desk_run_items(state='open').
    ts = time.time() if now is None else float(now)
    mode_json = (
        json.dumps(eff_mode_by_program, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if eff_mode_by_program is not None
        else None
    )
    tx.execute(
        """INSERT INTO desk_runs (
            run_id, desk_label, desk_session, dispatcher, state,
            m1_message_id, escalate_message_id, card_notice_message_id, for_dan_json,
            started_at, finished_at, why, mode_by_program_json, legacy_imported
        ) VALUES (?, ?, ?, ?, 'open', ?, NULL, NULL, NULL, ?, NULL, NULL, ?, 0)""",
        (eff_run_id, eff_desk_label, session_id, caller, int(m1_message_id), ts, mode_json),
    )
    for root_id, src_id, prior_released in actual:
        tx.execute(
            """INSERT INTO desk_run_items (
                run_id, root_message_id, source_message_id, state, exit, ruling_id, prior_released_run_id
            ) VALUES (?, ?, ?, 'open', NULL, NULL, ?)""",
            (eff_run_id, root_id, src_id, prior_released),
        )
    return {
        "run_id": eff_run_id,
        "desk_session": session_id,
        "m1_message_id": int(m1_message_id),
        "items": [
            {
                "root_message_id": root_id,
                "source_message_id": src_id,
                "prior_released_run_id": prior_released,
            }
            for root_id, src_id, prior_released in actual
        ],
    }


# @beacon[
#   id=engine-desk-fillers@build_f6_fillers,
#   slice_labels=opc-desk-rulings,opc-data-map,opc-engine,
#   kind=ast,
#   comment=Single F6 extension-filler factory registered in config/field_ownership.toml: validates [scheduled_seats] fail-closed at load (raising FillerLoadError on misconfiguration) and returns bound X8, X14, and X18 hooks.,
# ]
def build_f6_fillers(ctx: BoundFillerContext) -> dict[str, Callable[..., Any]]:
    """Build F6's X8, X14, and X18 extension hooks, failing closed if [scheduled_seats] is invalid."""
    try:
        _load_scheduled_seats()
    except StateRefused as err:
        raise FillerLoadError(err.message, piece=ctx.piece, code=err.code) from None
    return {
        "X8": x8_start_run,
        "X14": x14_scheduled_wake,
        "X18": x18_answer_custodian,
    }
