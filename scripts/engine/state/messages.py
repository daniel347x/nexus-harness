"""Core single-owner writers for the `messages` table (Destination 2, I-5, Design §5 & §7)."""
from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from datetime import datetime, timezone
import inspect
import math
from pathlib import Path
import time
from typing import Any, Mapping

from .. import identity, store as engine_store
from ..identity import IdentityRefused
from . import CoreExtensions, FillerLoadError, StateRefused, require_executable_filler
from . import process as state_process
from .sessions import ended_by_act

STANDING_SEATS: frozenset[str] = frozenset({
    "role:primary",
    "role:inbox",
    "role:desk",
    "role:allocator",
})
VALID_MESSAGE_KINDS: frozenset[str] = frozenset({
    "steer",
    "ask",
    "answer",
    "ring",
    "notice",
    "carry",
    "away",
})
VALID_DELIVERIES: frozenset[str] = frozenset({"steer", "queue"})
_VALID_STOP_KINDS: frozenset[str] = frozenset({"done", "partial", "failed", "halted", "waiting", "handoff"})
_SYSTEM_SENDERS: frozenset[str] = frozenset({"engine", "claude-host"})
_AWAY_MINT, _CATCH_UP_MINT, _EMERGENCY_MINT, _FLOOD_HOLD_MINT, _FLOOD_STOP_MINT = (
    object(),
    object(),
    object(),
    object(),
    object(),
)


def _app_kept() -> bool:
    entry = engine_store.SCHEMA_CODE_VERSIONS.get("app")
    return entry is not None and entry[1] == "kept"


def _load_extensions_requiring(piece: str, interface: str) -> CoreExtensions:
    try:
        exts = identity.load_extension_fillers()
    except FillerLoadError as exc:
        if exc.piece == piece:
            raise StateRefused(
                f"required_piece_missing:{piece}",
                f"required filler {piece} failed to load for {interface}: {exc.message}",
                details={"piece": piece, "interface": interface},
            ) from None
        raise
    require_executable_filler(piece, interface, registry=exts)
    return exts


def _validate_wake_syntax(wake: Any) -> str:
    if not isinstance(wake, str):
        raise StateRefused("invalid_argument", f"wake must be a string, got {wake!r}")
    if wake == "now":
        return wake
    if wake.startswith("at:") and wake[3:].strip():
        return wake
    if wake.startswith("covered:") and wake[8:].strip():
        return wake
    if wake.startswith("gone:") and wake[5:].strip():
        return wake
    raise StateRefused("invalid_argument", f"invalid wake syntax: {wake!r}")


def _resolve_target_program_lifecycle(tx: Any, to: str) -> str | None:
    if to.startswith("program:"):
        prog_id = to[len("program:") :]
        row = tx.execute("SELECT lifecycle FROM programs WHERE id = ?", (prog_id,)).fetchone()
        if row is None:
            raise StateRefused("no_program", f"program {prog_id} has no row")
        return row["lifecycle"]
    if to in STANDING_SEATS:
        return None
    sess = tx.execute("SELECT program FROM sessions WHERE id = ?", (to,)).fetchone()
    if sess is None:
        raise StateRefused("no_session_row", f"session {to!r} has no row")
    if sess["program"] is not None:
        prog = tx.execute("SELECT lifecycle FROM programs WHERE id = ?", (sess["program"],)).fetchone()
        if prog is not None:
            return prog["lifecycle"]
    return None


def _insert_message_impl(
    tx: Any,
    *,
    key: str,
    kind: str,
    sender: str | None,
    to: str,
    body: str | None,
    delivery: str,
    record: str | None = None,
    reply_to: int | None = None,
    supersedes: int | None = None,
    carry_of: int | None = None,
    wake: str | None = None,
    ref: str | None = None,
    door: str | None = None,
    original_text: str | None = None,
    reply_segments_json: str | None = None,
    author_kind: str | None = None,
    now: float | None = None,
    exts: CoreExtensions | None = None,
    _allow_null_sender: bool = False,
    _mint: object | None = None,
) -> tuple[dict[str, Any], bool]:
    if not isinstance(key, str) or not key.strip():
        raise StateRefused("invalid_argument", "message key must be a non-empty string")
    for prefix, mint, kinds in (
        ("away:", _AWAY_MINT, ("away",)),
        ("away-batch:", _AWAY_MINT, ("away",)),
        ("catch-up:", _CATCH_UP_MINT, ("notice",)),
        ("flood-hold:", _FLOOD_HOLD_MINT, ("notice",)),
        ("emergency:engine:flood-stop:", _FLOOD_STOP_MINT, ("notice",)),
        ("emergency:", _EMERGENCY_MINT, ("steer", "ask", "notice")),
    ):
        if key.startswith(prefix):
            if _mint is not mint or kind not in kinds:
                raise StateRefused("reserved_key_family", f"{prefix} is reserved to its message owner")
            break
    if kind == "away" and _mint is not _AWAY_MINT:
        raise StateRefused("reserved_key_family", "kind away is reserved to ManagerAway")
    norm_ref: str | None = None
    if ref is not None:
        if not isinstance(ref, str) or not ref.strip():
            raise StateRefused("invalid_argument", f"ref must be a non-empty string or None, got {ref!r}")
        norm_ref = ref.strip()

    existing = tx.execute("SELECT * FROM messages WHERE key = ?", (key,)).fetchone()
    if existing is not None:
        return dict(existing), False

    if not isinstance(kind, str) or kind not in VALID_MESSAGE_KINDS:
        raise StateRefused("invalid_argument", f"invalid message kind: {kind!r}")
    if not isinstance(delivery, str) or delivery not in VALID_DELIVERIES:
        raise StateRefused(
            "invalid_argument",
            f"delivery must be explicitly 'steer' or 'queue', got {delivery!r}",
        )
    if not isinstance(to, str) or not to.strip():
        raise StateRefused("invalid_argument", "target address 'to' must be a non-empty string")
    if sender is None:
        if kind != "carry" and not _allow_null_sender:
            raise StateRefused("invalid_argument", "sender may be None only for carry messages")
    elif not isinstance(sender, str) or not sender.strip():
        raise StateRefused("invalid_argument", f"invalid sender: {sender!r}")

    lifecycle = _resolve_target_program_lifecycle(tx, to)
    ts = time.time() if now is None else float(now)
    if kind != "carry" and _app_kept():
        if exts is None:
            loaded_exts = _load_extensions_requiring("F4", "X14")
        else:
            require_executable_filler("F4", "X14", registry=exts)
            loaded_exts = exts
    else:
        loaded_exts = identity.load_extension_fillers() if exts is None else exts

    if kind == "ring":
        if not isinstance(wake, str):
            raise StateRefused("invalid_argument", f"ring requires explicit wake, got {wake!r}")
        if wake.startswith("covered:"):
            raw_mid = wake[len("covered:") :]
            if not raw_mid.isdigit() or int(raw_mid) <= 0:
                raise StateRefused("invalid_argument", f"invalid covered: wake target {wake!r}")
            target_mid = int(raw_mid)
            target_msg = tx.execute('SELECT id, "to" FROM messages WHERE id = ?', (target_mid,)).fetchone()
            if target_msg is None:
                raise StateRefused("not_found", f"ring target message M-{target_mid} not found")
            target_to = target_msg["to"]
            if target_to.startswith("program:") or target_to in STANDING_SEATS or target_to.startswith("role:"):
                raise StateRefused(
                    "seat_addressed_target",
                    f"ring cannot target seat-addressed message M-{target_mid} ({target_to})",
                )
            for _piece, hook in loaded_exts.hooks_for("X12"):
                hook(
                    tx,
                    phase="session_fence",
                    session=target_to,
                    program=None,
                    source=None,
                    start_key=None,
                    engine=None,
                    outcome=None,
                    now=ts,
                )
        elif wake.startswith("gone:"):
            target_sid = wake[len("gone:") :].strip()
            if not target_sid:
                raise StateRefused("invalid_argument", f"empty gone: wake target {wake!r}")
            if tx.execute("SELECT 1 FROM sessions WHERE id = ?", (target_sid,)).fetchone() is None:
                raise StateRefused("no_session_row", f"gone: ring target session {target_sid!r} has no row")
            for _piece, hook in loaded_exts.hooks_for("X12"):
                hook(
                    tx,
                    phase="session_fence",
                    session=target_sid,
                    program=None,
                    source=None,
                    start_key=None,
                    engine=None,
                    outcome=None,
                    now=ts,
                )
        elif wake.startswith("at:"):
            if not wake[3:].strip():
                raise StateRefused("invalid_argument", f"empty at: wake time {wake!r}")
        else:
            raise StateRefused("invalid_argument", f"invalid ring wake {wake!r}")

    x14_wakes: list[str] = []
    for _piece, hook in loaded_exts.hooks_for("X14"):
        ans = hook(
            tx,
            phase="wake",
            sender=sender,
            to=to,
            kind=kind,
            key=key,
            wake=wake,
            door=door,
            message_id=None,
            now=ts,
        )
        if ans is not None:
            if not isinstance(ans, str) or not ans.strip():
                raise StateRefused("invalid_argument", f"X14 wake hook returned invalid wake: {ans!r}")
            x14_wakes.append(ans)

    if wake is not None:
        effective_wake = _validate_wake_syntax(wake)
    else:
        distinct = list(dict.fromkeys(x14_wakes))
        if len(distinct) > 1:
            raise StateRefused("invalid_argument", f"conflicting X14 wake answers: {distinct!r}")
        effective_wake = _validate_wake_syntax(distinct[0] if distinct else "now")

    if lifecycle == "sealed":
        state = "returned"
        returned_why: str | None = "sealed"
    else:
        state = "waiting"
        returned_why = None

    cur = tx.execute(
        """INSERT INTO messages (
            key, kind, sender, "to", body, record, reply_to, supersedes, carry_of,
            wake, delivery, created_at, state,
            passed_to, native_id, generation, claim_pid, claim_start, claim_boot,
            claims, rang_on, marked_at, passed_at, passed_seq,
            replied_at, reply_error, refused_at, refused_why, returned_why, body_dropped_at, ref
        ) VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?,
            NULL, NULL, NULL, NULL, NULL, NULL,
            0, NULL, NULL, NULL, NULL,
            NULL, NULL, NULL, NULL, ?, NULL, ?
        )""",
        (
            key,
            kind,
            sender,
            to,
            body,
            record,
            reply_to,
            supersedes,
            carry_of,
            effective_wake,
            delivery,
            ts,
            state,
            returned_why,
            norm_ref,
        ),
    )
    new_id = cur.lastrowid

    for _piece, hook in loaded_exts.hooks_for("X14"):
        hook(
            tx,
            phase="record",
            sender=sender,
            to=to,
            kind=kind,
            key=key,
            wake=effective_wake,
            door=door,
            message_id=new_id,
            now=ts,
            original_text=original_text,
            reply_segments_json=reply_segments_json,
            author_kind=author_kind,
        )

    row = tx.execute("SELECT * FROM messages WHERE id = ?", (new_id,)).fetchone()
    return dict(row), True


# @beacon[
#   id=engine.state.messages@insert_message,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Sole SQL INSERT into messages: enforces the private mints for away:, away-batch:, catch-up:, flood-hold:, emergency:engine:flood-stop: and emergency: and for kind away before key idempotency; preserves explicit delivery, ref, program existence, ring X12, X14 wake/provenance hooks and sealed-program return semantics.,
# ]
def insert_message(
    tx: Any,
    *,
    key: str,
    kind: str,
    sender: str | None,
    to: str,
    body: str | None,
    delivery: str,
    record: str | None = None,
    reply_to: int | None = None,
    supersedes: int | None = None,
    carry_of: int | None = None,
    wake: str | None = None,
    ref: str | None = None,
    door: str | None = None,
    original_text: str | None = None,
    reply_segments_json: str | None = None,
    author_kind: str | None = None,
    now: float | None = None,
    _mint: object | None = None,
) -> tuple[dict[str, Any], bool]:
    """Sole message INSERT, with owner-minted reserved families, core columns, ref and X14 provenance."""
    return _insert_message_impl(
        tx,
        key=key,
        kind=kind,
        sender=sender,
        to=to,
        body=body,
        delivery=delivery,
        record=record,
        reply_to=reply_to,
        supersedes=supersedes,
        carry_of=carry_of,
        wake=wake,
        ref=ref,
        door=door,
        original_text=original_text,
        reply_segments_json=reply_segments_json,
        author_kind=author_kind,
        now=now,
        _mint=_mint,
    )


# @beacon[
#   id=engine.state.messages@emergency_key,
#   slice_labels=opc-mail,opc-away,
#   kind=ast,
#   comment=The one canonical emergency key builder: emergency:<attested sender>:<caller key>. The attested send path and engine notices call it; dedupe prechecks call this same function with the sender they will send as.,
# ]
def emergency_key(sender: str, caller_key: str) -> str:
    """Return the canonical emergency identity; the sending seam attests the sender before calling."""
    return f"emergency:{sender}:{caller_key}"


# @beacon[
#   id=engine.state.messages@send_message,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Core sending seam: attests the session, listed unit act or system sender, preserves delivery, X18 and provenance, and mints declared steer/ask/notice emergencies through emergency_key after attestation with wake now. No producer is implicitly promoted to an emergency. kind='answer' routes through resolve_answer_target to the asker's recorded seat when seated, else exact sender.,
# ]
def send_message(
    tx: Any,
    *,
    kind: str,
    body: str | None,
    key: str | None = None,
    to: str | None = None,
    delivery: str | None = None,
    sender: str | None = None,
    record: str | None = None,
    reply_to: int | None = None,
    supersedes: int | None = None,
    wake: str | None = None,
    ref: str | None = None,
    door: str | None = None,
    original_text: str | None = None,
    reply_segments_json: str | None = None,
    author_kind: str | None = None,
    act: str | None = None,
    env: Mapping[str, Any] | None = None,
    attested_actor: bool = False,
    system_sender: str | None = None,
    now: float | None = None,
    emergency: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Attest the sender, preserve existing send gates, and optionally mint an explicitly declared emergency."""
    from . import sessions

    if not isinstance(kind, str) or kind not in VALID_MESSAGE_KINDS:
        raise StateRefused("invalid_argument", f"invalid message kind: {kind!r}")
    if emergency and (kind not in ("steer", "ask", "notice") or wake not in (None, "now")):
        raise StateRefused("invalid_argument", "emergency requires steer, ask or notice and wake now")

    if system_sender is not None:
        if system_sender not in _SYSTEM_SENDERS:
            raise StateRefused(
                "invalid_argument",
                f"system_sender must be one of {sorted(_SYSTEM_SENDERS)}, got {system_sender!r}",
            )
        actual_sender = system_sender
        effective_door: str | None = None
    elif attested_actor:
        if not isinstance(act, str) or not act.strip():
            raise StateRefused("invalid_argument", "attested_actor=True requires an explicit act name")
        try:
            unit_kind, bare_unit = identity.attested_unit(environ=env)
            actors = identity.load_non_session_actors()
        except IdentityRefused as err:
            raise StateRefused(err.code, err.message) from None
        actor_row = actors.get(f"{bare_unit}.service")
        if actor_row is None or act not in actor_row["acts"]:
            raise StateRefused(
                "act_not_listed",
                f"{unit_kind}:{bare_unit} does not list act {act!r} in config/field_ownership.toml",
            )
        actual_sender = f"{unit_kind}:{bare_unit}"
        effective_door = door if unit_kind == "app" else None
    else:
        caller_row = sessions.check_caller(tx, sender, env)
        actual_sender = caller_row["id"]
        effective_door = None

    if delivery is None:
        eff_delivery = "steer"
    else:
        if not isinstance(delivery, str) or delivery not in VALID_DELIVERIES:
            raise StateRefused("invalid_argument", f"invalid delivery: {delivery!r}")
        eff_delivery = delivery

    loaded_exts: CoreExtensions | None = None
    if kind == "answer":
        if reply_to is None or isinstance(reply_to, bool) or not isinstance(reply_to, int):
            raise StateRefused("invalid_argument", "answer messages require integer reply_to")
        root = root_of(tx, reply_to)
        if root["kind"] != "ask":
            raise StateRefused(
                "invalid_argument",
                f"answer target M-{root['id']} has kind {root['kind']!r}, expected 'ask'",
            )
        if not root["sender"]:
            raise StateRefused("invalid_argument", f"ask M-{root['id']} has no recorded sender")

        desk_entry = engine_store.SCHEMA_CODE_VERSIONS.get("desk")
        if desk_entry is not None and desk_entry[1] == "kept":
            loaded_exts = _load_extensions_requiring("F6", "X18")
            for _piece, hook in loaded_exts.hooks_for("X18"):
                hook(
                    tx,
                    caller=actual_sender,
                    root=root,
                    reply_to_id=reply_to,
                )
        else:
            if actual_sender != root["to"] and not sessions.holds(tx, actual_sender, root["to"]):
                raise StateRefused(
                    "not_answer_holder",
                    f"caller {actual_sender!r} is not holder of ask target {root['to']!r}",
                )
            loaded_exts = identity.load_extension_fillers()
            for _piece, hook in loaded_exts.hooks_for("X18"):
                hook(
                    tx,
                    caller=actual_sender,
                    root=root,
                    reply_to_id=reply_to,
                )

        eff_key = f"answer:{root['id']}"
        eff_supersedes: int | None = None
        eff_body = body

        eff_to = resolve_answer_target(tx, root["sender"])
        eff_reply_to: int | None = root["id"]
    else:
        if not isinstance(key, str) or not key.strip():
            raise StateRefused("invalid_argument", "key is required")
        if not isinstance(to, str) or not to.strip():
            raise StateRefused("invalid_argument", "to is required")
        eff_key = key
        eff_to = to
        eff_reply_to = reply_to
        eff_supersedes = supersedes
        eff_body = body

    if emergency:
        eff_key = emergency_key(actual_sender, eff_key)
        wake = "now"
    return _insert_message_impl(
        tx,
        key=eff_key,
        kind=kind,
        sender=actual_sender,
        to=eff_to,
        body=eff_body,
        delivery=eff_delivery,
        record=record,
        reply_to=eff_reply_to,
        supersedes=eff_supersedes,
        wake=wake,
        ref=ref,
        door=effective_door,
        original_text=original_text,
        reply_segments_json=reply_segments_json,
        author_kind=author_kind,
        now=now,
        _mint=_EMERGENCY_MINT if emergency else None,
        exts=loaded_exts,
    )


def root_of(tx: Any, row_or_id: int | Mapping[str, Any]) -> dict[str, Any]:
    """Return the root message row (follow `carry_of` at most once)."""
    if isinstance(row_or_id, bool):
        raise StateRefused("invalid_argument", "row_or_id must be a message id or row mapping")
    if isinstance(row_or_id, int):
        row = tx.execute("SELECT * FROM messages WHERE id = ?", (row_or_id,)).fetchone()
        if row is None:
            raise StateRefused("not_found", f"message M-{row_or_id} not found")
        row_dict = dict(row)
    else:
        row_dict = dict(row_or_id)
    carry_of = row_dict.get("carry_of")
    if carry_of is None:
        return row_dict
    root = tx.execute("SELECT * FROM messages WHERE id = ?", (carry_of,)).fetchone()
    if root is None:
        raise StateRefused("not_found", f"root message M-{carry_of} not found")
    return dict(root)


def is_superseded(tx: Any, root_id: int) -> bool:
    """Return True iff any message names `root_id` in `supersedes` (indexed lookup)."""
    return (
        tx.execute("SELECT 1 FROM messages WHERE supersedes = ? LIMIT 1", (root_id,)).fetchone()
        is not None
    )


_STANDING_FAILURE_SEATS: frozenset[str] = frozenset({
    "role:inbox",
    "role:desk",
    "role:allocator",
})
_STANDING_FAILURE_ROLES: frozenset[str] = frozenset({
    "standing",
    "inbox",
    "desk",
    "allocator",
})
_PRIMARY_ESCALATED_ROLES: frozenset[str] = frozenset({
    "desk-explain",
    "desk-grill",
    "manager_sub",
    "manager_fork",
    "manager",
})


# @beacon[
#   id=engine.state.messages@resolve_answer_target,
#   slice_labels=opc-mail,opc-addressing,opc-session-lifecycle,
#   kind=ast,
#   comment=Sole canonical answer recipient resolver shared by send_message(kind='answer') and Desk CQ-2 revisions: routes to recorded sessions.seat when seated (preserving sealed-program returns without reading Room.purge), else exact sender.,
# ]
def resolve_answer_target(tx: Any, sender: str) -> str:
    """Resolve an answer destination: recorded `sessions.seat` when seated, else `sender` verbatim."""
    row = tx.execute("SELECT seat FROM sessions WHERE id = ?", (sender,)).fetchone()
    if row is not None and isinstance(row["seat"], str) and row["seat"]:
        return str(row["seat"])
    return sender


def resolve_sender_notice_target(
    tx: Any,
    sender: Any,
    *,
    exclude_to: str | Collection[str] | None = None,
    fallback_if_excluded: str | None = None,
) -> str | None:
    """Resolve the canonical notice destination, reading deletion only through Room.purge."""
    if exclude_to is None:
        excluded: set[str] = set()
    elif isinstance(exclude_to, str):
        excluded = {exclude_to}
    else:
        excluded = {item for item in exclude_to if isinstance(item, str) and item}

    sender_row = (
        tx.execute(
            "SELECT id, seat, holds_seat, program FROM sessions WHERE id = ?",
            (sender,),
        ).fetchone()
        if isinstance(sender, str) and sender
        else None
    )
    if sender_row is not None:
        seat = sender_row["seat"]
        if isinstance(seat, str) and seat:
            if seat.startswith("program:"):
                prow = tx.execute(
                    "SELECT lifecycle FROM programs WHERE id = ?",
                    (seat[len("program:") :],),
                ).fetchone()
                target = seat if (prow is not None and prow["lifecycle"] == "open") else "role:primary"
            else:
                target = seat
        else:
            from ..room import Room

            purge_ans = Room.over(tx.store).purge(sender, tx=tx)
            if not purge_ans["ok"] and purge_ans["code"] != "not_found":
                raise StateRefused(purge_ans["code"], purge_ans["message"])
            if not (purge_ans["ok"] and purge_ans["data"]["state"] == "purged"):
                target = str(sender_row["id"])
            elif isinstance(sender_row["program"], str) and sender_row["program"]:
                prow = tx.execute(
                    "SELECT lifecycle FROM programs WHERE id = ?",
                    (sender_row["program"],),
                ).fetchone()
                target = (
                    f"program:{sender_row['program']}"
                    if (prow is not None and prow["lifecycle"] == "open")
                    else "role:primary"
                )
            else:
                target = "role:primary"
    else:
        target = "role:primary"

    if target in excluded:
        if fallback_if_excluded is None or fallback_if_excluded in excluded:
            return None
        return fallback_if_excluded
    return target


# @beacon[
#   id=engine.state.messages@resolve_supervisor_targets,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,opc-mail,
#   kind=ast,
#   comment=One failure-supervisor router preserves birth, seat, role, parent and coupled carry facts. Normalize absent waiters or deletion confirmed by Room.purge, propagating coverage failures; stopped waiters remain resumable. No unrelated message scan or supervision import.,
# ]
def resolve_supervisor_targets(
    tx: Any,
    *,
    failed_session_row: Mapping[str, Any],
    message_row: Mapping[str, Any] | None = None,
) -> list[str]:
    """Resolve ordered, deduplicated supervisor target addresses for one failed session row."""
    srow = dict(failed_session_row)
    sid = str(srow["id"])
    raw_seat = srow.get("seat")
    seat = raw_seat if isinstance(raw_seat, str) and raw_seat else None
    holds_seat = int(srow["holds_seat"]) if srow.get("holds_seat") is not None else 0
    role = srow.get("role")

    self_addrs: set[str] = {sid}
    if holds_seat == 1 and seat is not None:
        self_addrs.add(seat)

    # Rule 1 — Primary Manager is the human supervision boundary (zero self-loop).
    if seat == "role:primary":
        return []

    # Rule 2 — Standing seat or standing role escalates unconditionally to role:primary.
    if seat in _STANDING_FAILURE_SEATS or role in _STANDING_FAILURE_ROLES:
        return ["role:primary"]

    # Rule 3 — Coupled covered: ring waiters (ONLY when message_row is supplied, i.e., coupled Neon reply).
    if message_row is not None:
        mrow = dict(message_row)
        msg_id = int(mrow["id"])
        raw_carry = mrow.get("carry_of")
        root_id = int(raw_carry) if raw_carry is not None else msg_id
        carry_ids = [
            int(r["id"])
            for r in tx.execute(
                "SELECT id FROM messages WHERE carry_of = ? ORDER BY id ASC",
                (root_id,),
            ).fetchall()
        ]
        chain_ids = sorted({root_id, msg_id, *carry_ids})
        ring_wakes = tuple(f"covered:{cid}" for cid in chain_ids)
        wake_ph = ", ".join("?" for _ in ring_wakes)
        ring_rows = tx.execute(
            f'SELECT id, carry_of, "to" FROM messages '
            f"WHERE state = 'waiting' AND kind = 'ring' AND wake IN ({wake_ph}) "
            f"ORDER BY id ASC",
            ring_wakes,
        ).fetchall()
        ring_targets: list[str] = []
        for r in ring_rows:
            ring_root_id = int(r["carry_of"]) if r["carry_of"] is not None else int(r["id"])
            if is_superseded(tx, ring_root_id):
                continue
            raw_to = str(r["to"])
            if raw_to.startswith("role:") or raw_to.startswith("program:"):
                resolved: str | None = raw_to
            else:
                r_sess = tx.execute(
                    "SELECT id FROM sessions WHERE id = ?",
                    (raw_to,),
                ).fetchone()
                normalize_waiter = r_sess is None
                if r_sess is not None:
                    from ..room import Room

                    purge_ans = Room.over(tx.store).purge(r_sess["id"], tx=tx)
                    if not purge_ans["ok"] and purge_ans["code"] != "not_found":
                        raise StateRefused(purge_ans["code"], purge_ans["message"])
                    normalize_waiter = purge_ans["ok"] and purge_ans["data"]["state"] == "purged"
                if normalize_waiter:
                    resolved = resolve_sender_notice_target(
                        tx,
                        raw_to,
                        exclude_to=self_addrs,
                        fallback_if_excluded=None,
                    )
                else:
                    resolved = raw_to
            if resolved and resolved not in self_addrs:
                ring_targets.append(resolved)
        dedup_rings = list(dict.fromkeys(ring_targets))
        if dedup_rings:
            return dedup_rings

    # Rule 4 — Unconditional birth-column supervisor routing (zero emit-time live-status probing).
    candidates: list[str]
    if role == "desk-run":
        candidates = ["role:desk"]
    elif role in _PRIMARY_ESCALATED_ROLES and seat != "role:primary":
        candidates = ["role:primary"]
    elif ((seat or "").startswith("program:") and holds_seat == 1) or role == "conductor":
        candidates = ["role:inbox"]
    else:
        parent = srow.get("parent")
        parent_target: str | None = None
        if isinstance(parent, str) and parent.strip():
            parent_target = resolve_sender_notice_target(
                tx,
                parent.strip(),
                exclude_to=self_addrs,
                fallback_if_excluded=None,
            )
        if parent_target is not None:
            candidates = [parent_target]
        else:
            prog = srow.get("program")
            if isinstance(prog, str) and prog.strip():
                prow = tx.execute(
                    "SELECT lifecycle FROM programs WHERE id = ?",
                    (prog.strip(),),
                ).fetchone()
                if prow is not None and prow["lifecycle"] == "open":
                    candidates = [f"program:{prog.strip()}"]
                else:
                    candidates = ["role:primary"]
            else:
                candidates = ["role:primary"]

    # Rule 5 — Drop self-addresses and deduplicate preserving order (no raw message_row["sender"] fallback).
    return list(dict.fromkeys(t for t in candidates if t and t not in self_addrs))


# @beacon[
#   id=engine.state.messages@emit_turn_failure_notice,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,opc-mail,
#   kind=ast,
#   comment=One turn-failure emitter suppresses absent or act-stopped subjects, then consults Room.purge for deletion with coverage failures propagated. A reconciled stopped mark is not a cause. Preserve keyed supervisor notices and X14 without coverage or lifecycle writes.,
# ]
def emit_turn_failure_notice(
    tx: Any,
    *,
    session_id: str,
    sender: str,
    event_key_prefix: str,
    body: str,
    message_id: int | None = None,
    now: float | None = None,
    exts: CoreExtensions | None = None,
) -> list[dict[str, Any]]:
    """Emit committed-close-fenced, immutable-keyed turn-failure notices to every resolved supervisor target."""
    if not isinstance(session_id, str) or not session_id.strip():
        raise StateRefused("invalid_argument", "session_id must be a non-empty string")
    if not isinstance(sender, str) or not sender.strip():
        raise StateRefused("invalid_argument", "sender must be a non-empty string")
    if not isinstance(event_key_prefix, str) or not event_key_prefix.strip():
        raise StateRefused("invalid_argument", "event_key_prefix must be a non-empty string")
    if not isinstance(body, str) or not body.strip():
        raise StateRefused("invalid_argument", "body must be a non-empty string")

    sess_row = tx.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    if sess_row is None or ended_by_act(sess_row):
        return []
    from ..room import Room

    purge_ans = Room.over(tx.store).purge(session_id, tx=tx)
    if not purge_ans["ok"] and purge_ans["code"] != "not_found":
        raise StateRefused(purge_ans["code"], purge_ans["message"])
    if purge_ans["ok"] and purge_ans["data"]["state"] == "purged":
        return []

    message_row: Any = None
    if message_id is not None:
        if isinstance(message_id, bool) or not isinstance(message_id, int) or message_id <= 0:
            raise StateRefused("invalid_argument", f"message_id must be a positive int or None, got {message_id!r}")
        message_row = tx.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()

    targets = resolve_supervisor_targets(tx, failed_session_row=sess_row, message_row=message_row)
    if not targets:
        return []

    ts = time.time() if now is None else float(now)
    emitted: list[dict[str, Any]] = []
    for target in targets:
        row, created = _insert_message_impl(
            tx,
            key=f"{event_key_prefix}:{target}",
            kind="notice",
            sender=sender,
            to=target,
            body=body,
            delivery="steer",
            record=None,
            reply_to=None,
            supersedes=None,
            carry_of=None,
            wake=None,
            door=None,
            now=ts,
            exts=exts,
        )
        emitted.append(
            {
                "id": int(row["id"]),
                "key": str(row["key"]),
                "to": str(row["to"]),
                "created": bool(created),
            }
        )
    return emitted


def _carry_impl(
    tx: Any,
    row_id: int,
    *,
    now: float | None = None,
    exts: CoreExtensions | None = None,
) -> tuple[dict[str, Any], bool] | None:
    row = tx.execute("SELECT * FROM messages WHERE id = ?", (row_id,)).fetchone()
    if row is None:
        raise StateRefused("not_found", f"message M-{row_id} not found")
    root = root_of(tx, row)
    if is_superseded(tx, root["id"]):
        return None
    gen_label = str(row["generation"]) if row["generation"] is not None else "none"
    time_label = str(row["passed_at"]) if row["passed_at"] is not None else "unknown"
    body = (
        f"Carried: first handed to {row['passed_to']}, {gen_label} at {time_label}; "
        f"check that holder's handoff, or your own earlier work, before acting.\n\n"
        f"{row['body'] or ''}"
    )
    return _insert_message_impl(
        tx,
        key=f"carry:{row_id}",
        kind="carry",
        sender=root["sender"],
        to=row["to"],
        body=body,
        delivery=root["delivery"],
        record=root["record"],
        reply_to=None,
        supersedes=None,
        carry_of=root["id"],
        wake="now",
        door=None,
        now=now,
        exts=exts,
    )


# @beacon[
#   id=engine.state.messages@carry,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Creates one idempotent carry row keyed carry:<row_id> copying root sender, record, and delivery, skipping superseded roots and returning sealed-program targets as returned/sealed.,
# ]
def carry(tx: Any, row_id: int, *, now: float | None = None) -> tuple[dict[str, Any], bool] | None:
    """Create a labelled carry of `row_id`, copying `sender`, `record`, and `delivery` from its root."""
    return _carry_impl(tx, row_id, now=now)


def notice(
    tx: Any,
    *,
    key: str,
    sender: str,
    to: str,
    body: str,
    record: str | None = None,
    now: float | None = None,
    _mint: object | None = None,
) -> tuple[dict[str, Any], bool]:
    """Insert an internal `engine` or `claude-host` notice (`delivery='steer'`, `wake='now'`)."""
    if sender not in _SYSTEM_SENDERS:
        raise StateRefused(
            "invalid_argument",
            f"notice sender must be one of {sorted(_SYSTEM_SENDERS)}, got {sender!r}",
        )
    return insert_message(
        tx,
        key=key,
        kind="notice",
        sender=sender,
        to=to,
        body=body,
        delivery="steer",
        record=record,
        wake="now",
        now=now,
        _mint=_mint,
    )


# @beacon[
#   id=engine.state.messages@covered_target_message_id,
#   slice_labels=opc-data-map,opc-mail,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Single canonical parser for covered:<M> wake strings shared by evaluate_wake, mark_restored, and engine.msg.worker._read_fork_report_for_ring; returns positive integer message id or None.,
# ]
def covered_target_message_id(wake: Any) -> int | None:
    """Return the positive integer message id targeted by a ``covered:<id>`` wake, else None."""
    if not isinstance(wake, str) or not wake.startswith("covered:"):
        return None
    raw_mid = wake[len("covered:") :].strip()
    if not raw_mid.isascii() or not raw_mid.isdigit():
        return None
    mid = int(raw_mid)
    return mid if mid > 0 else None


# @beacon[
#   id=engine.state.messages@mark_restored,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Post-restore act: snapshots non-away waiting/passing rows and waiting covered: ring targets first, marks delivery uncertainty as not known and emits deduped restore notices. Internal kind away records are excluded: their state and bodies stay intact and receive no restored notice.,
# ]
def mark_restored(tx: Any, *, now: float | None = None) -> int:
    """Mark non-away delivery uncertainty after restore; leave internal away records and their bodies intact."""
    snap = tx.execute(
        "SELECT * FROM messages WHERE state IN ('waiting', 'passing') AND kind != 'away' ORDER BY id"
    ).fetchall()
    if not snap:
        return 0

    ring_targets: dict[int, list[str]] = {}
    for row in snap:
        if row["state"] == "waiting" and row["kind"] == "ring":
            mid = covered_target_message_id(row["wake"])
            if mid is not None:
                bucket = ring_targets.setdefault(mid, [])
                if row["to"] not in bucket:
                    bucket.append(row["to"])

    for row in snap:
        tx.execute("UPDATE messages SET state = 'not known' WHERE id = ?", (row["id"],))

    ts = time.time() if now is None else float(now)
    exts = identity.load_extension_fillers()
    for row in snap:
        targets = ring_targets.get(row["id"])
        if not targets:
            sender = row["sender"]
            if (
                sender is not None
                and tx.execute("SELECT 1 FROM sessions WHERE id = ?", (sender,)).fetchone() is not None
            ):
                targets = [sender]
            else:
                targets = ["role:primary"]
        for target in targets:
            _insert_message_impl(
                tx,
                key=f"restored:{row['id']}:{target}",
                kind="notice",
                sender="engine",
                to=target,
                body=f"Message M-{row['id']} marked not known after store restore; decide drop or resend.",
                delivery="steer",
                record=None,
                reply_to=None,
                supersedes=None,
                carry_of=None,
                wake="now",
                door=None,
                now=ts,
                exts=exts,
            )
    return len(snap)


def _return_waiting_bound(
    tx: Any,
    *,
    piece: str,
    key_prefixes: tuple[str, ...],
    key: str,
    why: str,
) -> bool:
    """Internal implementation exposed ONLY through BoundFillerContext.return_waiting."""
    if why not in ("covered", "session_closed", "sealed", "retired"):
        raise StateRefused(
            "invalid_argument",
            f"return_waiting why must be 'covered', 'session_closed', 'sealed', or 'retired', got {why!r}",
        )
    if not isinstance(key, str) or not any(key.startswith(prefix) for prefix in key_prefixes):
        raise StateRefused(
            "key_family_not_owned",
            f"piece {piece} does not own message key {key!r}",
        )
    cur = tx.execute(
        "UPDATE messages SET state = 'returned', returned_why = ? WHERE key = ? AND state = 'waiting'",
        (why, key),
    )
    return cur.rowcount == 1


def _send_ring_bound(
    tx: Any,
    *,
    piece: str,
    key_prefixes: tuple[str, ...],
    sender: str | None,
    key: str,
    to: str,
    wake: str,
    body: str,
    supersedes: int | None = None,
    now: float | None = None,
) -> tuple[dict[str, Any], bool]:
    """Internal CH-S ring writer exposed ONLY through BoundFillerContext.send_ring."""
    if not isinstance(key, str) or not any(key.startswith(prefix) for prefix in key_prefixes):
        raise StateRefused(
            "key_family_not_owned",
            f"piece {piece} does not own message key {key!r}",
        )
    from ..msg import vocab as msg_vocab

    try:
        canonical_to = msg_vocab.parse_recipient(to)
    except msg_vocab.InvalidRecipient as err:
        raise StateRefused("invalid_argument", str(err)) from None
    if sender is None:
        pass
    elif isinstance(sender, str) and sender in _SYSTEM_SENDERS:
        pass
    elif isinstance(sender, str) and sender.startswith("job:"):
        try:
            actors = identity.load_non_session_actors()
        except IdentityRefused as err:
            raise StateRefused("invalid_argument", f"unverified job ring sender {sender!r}: {err.message}") from None
        if not any(row["id"] == sender for row in actors.values()):
            raise StateRefused("invalid_argument", f"unlisted job ring sender {sender!r}")
    elif isinstance(sender, str) and sender.strip() and sender == sender.strip():
        if tx.execute("SELECT 1 FROM sessions WHERE id = ?", (sender,)).fetchone() is None:
            raise StateRefused("invalid_argument", f"unrecognized or forged ring sender {sender!r}")
    else:
        raise StateRefused("invalid_argument", f"invalid ring sender {sender!r}")

    return _insert_message_impl(
        tx,
        key=key,
        kind="ring",
        sender=sender,
        to=canonical_to,
        body=body,
        delivery="steer",
        supersedes=supersedes,
        wake=wake,
        door=None,
        now=now,
        _allow_null_sender=True,
    )


def _parse_wake_at(raw: str) -> float | None:
    if not raw:
        return None
    try:
        numeric = float(raw)
    except ValueError:
        iso = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
        try:
            moment = datetime.fromisoformat(iso)
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        numeric = moment.timestamp()
    return numeric if math.isfinite(numeric) else None


def _gone_reason(
    stored_boot_id: Any,
    *,
    boot_id_path: Path | None = None,
) -> str:
    eff_boot_path = (
        state_process.BOOT_ID_PATH
        if boot_id_path is None or boot_id_path is state_process._DEFAULT_BOOT_ID_PATH
        else Path(boot_id_path)
    )
    current = state_process._read_boot_id(eff_boot_path)
    if current and isinstance(stored_boot_id, str) and stored_boot_id.strip() and stored_boot_id.strip() != current:
        return "host rebooted"
    return "process gone"


def _call_read_proc(
    read_proc: Callable[..., str],
    pid: Any,
    pid_start: Any,
    boot_id: Any,
    boot_id_path: Path,
) -> str:
    if read_proc is state_process.read_process:
        return read_proc(pid, pid_start, boot_id, boot_id_path=boot_id_path)
    try:
        sig = inspect.signature(read_proc)
    except (TypeError, ValueError):
        return read_proc(pid, pid_start, boot_id)
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or (
            param.name == "boot_id_path"
            and param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        ):
            return read_proc(pid, pid_start, boot_id, boot_id_path=boot_id_path)
    return read_proc(pid, pid_start, boot_id)


# @beacon[
#   id=engine.state.messages@evaluate_wake,
#   slice_labels=opc-data-map,opc-mail,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=One wake evaluator preserves time, carry, returned and purge precedence. Waiting covers remain pending; later outcome coverage releases them. Within the current-generation act-ended branch, affirmative explicit close releases closed only for the selected target's recorded pass to that session, never a queued or passing resume input. Other act stops hold and unknown process state is never gone.,
# ]
def evaluate_wake(
    tx: Any,
    row: Mapping[str, Any],
    *,
    now: float,
    read_proc: Callable[..., str] | None = None,
    boot_id_path: Path | None = None,
) -> tuple[bool, str | None, str | None]:
    """Evaluate a message's wake condition on core facts and I-9 alone.

    Returns ``(is_due, rang_on, gone_detail)``. Waiting covers remain pending.
    Administrative close needs the selected input's recorded pass and current
    act-ended evidence. Never fires on I-9 ``'not known'``.
    """
    wake = row["wake"]
    is_ring = row["kind"] == "ring"
    if wake == "now":
        return True, None, None
    if wake.startswith("at:"):
        due_at = _parse_wake_at(wake[3:].strip())
        if due_at is not None and due_at <= now:
            return True, ("time" if is_ring else None), None
        return False, None, None
    eff_read_proc = state_process.read_process if read_proc is None else read_proc
    eff_boot_path = (
        state_process.BOOT_ID_PATH
        if boot_id_path is None or boot_id_path is state_process._DEFAULT_BOOT_ID_PATH
        else Path(boot_id_path)
    )
    mid = covered_target_message_id(wake)
    if mid is not None:
        origin = tx.execute(
            'SELECT id, "to", state, passed_to, passed_seq, carry_of FROM messages WHERE id = ?',
            (mid,),
        ).fetchone()
        if origin is None:
            return False, None, None
        root_id = int(origin["carry_of"]) if origin["carry_of"] is not None else int(origin["id"])
        # A later cover cannot release an input whose newest carry is still waiting.
        carry_row = tx.execute(
            'SELECT id, "to", state, passed_to, passed_seq FROM messages '
            "WHERE carry_of = ? ORDER BY id DESC LIMIT 1",
            (root_id,),
        ).fetchone()
        if carry_row is not None and int(carry_row["id"]) >= root_id:
            target = carry_row
        elif origin["carry_of"] is None:
            target = origin
        else:
            target = tx.execute(
                'SELECT id, "to", state, passed_to, passed_seq FROM messages WHERE id = ?',
                (root_id,),
            ).fetchone()
            if target is None:
                return False, None, None
        if target["state"] == "returned":
            return True, ("returned" if is_ring else None), None

        sess = None
        if target["passed_to"] is not None:
            sess = tx.execute(
                "SELECT id, engine, generation, live_state, stop_act_generation, pid, pid_start, boot_id, covered_seq, stop_kind, explicit_closed "
                "FROM sessions WHERE id = ?",
                (target["passed_to"],),
            ).fetchone()
        else:
            target_to = target["to"]
            if isinstance(target_to, str) and target_to:
                sess = tx.execute(
                    "SELECT id, engine, generation, live_state, stop_act_generation, pid, pid_start, boot_id, covered_seq, stop_kind, explicit_closed "
                    "FROM sessions WHERE id = ?",
                    (target_to,),
                ).fetchone()
                if sess is None:
                    sess = tx.execute(
                        "SELECT id, engine, generation, live_state, stop_act_generation, pid, pid_start, boot_id, covered_seq, stop_kind, explicit_closed "
                        "FROM sessions WHERE seat = ? AND holds_seat = 1",
                        (target_to,),
                    ).fetchone()
        if sess is None:
            return False, None, None
        if (
            target["state"] == "passed"
            and target["passed_to"] is not None
            and target["passed_seq"] is not None
            and sess["covered_seq"] >= target["passed_seq"]
            and sess["stop_kind"] != "waiting"
        ):
            stop_kind = sess["stop_kind"] if sess["stop_kind"] in _VALID_STOP_KINDS else "done"
            return True, (f"covered:{stop_kind}" if is_ring else None), None
        from ..room import Room

        purge_ans = Room.over(tx.store).purge(sess["id"], tx=tx)
        if not purge_ans["ok"] and purge_ans["code"] != "not_found":
            raise StateRefused(purge_ans["code"], purge_ans["message"])
        if purge_ans["ok"] and purge_ans["data"]["state"] == "purged":
            return True, ("deleted" if is_ring else None), None
        if ended_by_act(sess):
            if (
                sess["explicit_closed"] == 1
                and target["state"] == "passed"
                and target["passed_to"] == sess["id"]
                and target["passed_seq"] is not None
            ):
                return True, ("closed" if is_ring else None), None
            return False, None, None
        if sess["engine"] in ("claude", "antigravity"):
            pstate = _call_read_proc(
                eff_read_proc, sess["pid"], sess["pid_start"], sess["boot_id"], eff_boot_path
            )
            if pstate == "gone":
                detail = _gone_reason(sess["boot_id"], boot_id_path=eff_boot_path)
                return True, ("gone" if is_ring else None), detail
        return False, None, None
    if wake.startswith("gone:"):
        target_sid = wake[len("gone:") :].strip()
        if not target_sid:
            return False, None, None
        sess = tx.execute(
            "SELECT id, engine, generation, live_state, stop_act_generation, pid, pid_start, boot_id FROM sessions WHERE id = ?",
            (target_sid,),
        ).fetchone()
        if sess is None:
            return False, None, None
        from ..room import Room

        purge_ans = Room.over(tx.store).purge(target_sid, tx=tx)
        if not purge_ans["ok"] and purge_ans["code"] != "not_found":
            raise StateRefused(purge_ans["code"], purge_ans["message"])
        if purge_ans["ok"] and purge_ans["data"]["state"] == "purged":
            return True, ("deleted" if is_ring else None), None
        if ended_by_act(sess):
            return False, None, None
        if sess["engine"] in ("claude", "antigravity"):
            pstate = _call_read_proc(
                eff_read_proc, sess["pid"], sess["pid_start"], sess["boot_id"], eff_boot_path
            )
            if pstate == "gone":
                detail = _gone_reason(sess["boot_id"], boot_id_path=eff_boot_path)
                return True, ("gone" if is_ring else None), detail
        return False, None, None
    return False, None, None


def _wake_is_due(
    tx: Any,
    wake: str,
    now: float,
    *,
    read_proc: Callable[..., str] | None = None,
    boot_id_path: Path | None = None,
) -> bool:
    """Boolean projection of the single authoritative `evaluate_wake` evaluator."""
    is_due, _rang_on, _gone_detail = evaluate_wake(
        tx,
        {"wake": wake, "kind": "steer"},
        now=now,
        read_proc=read_proc,
        boot_id_path=boot_id_path,
    )
    return is_due


# @beacon[
#   id=engine.state.messages@due_waiting_messages,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=ONE due-waiting scanner for recovery and the Neon stop guard: always excludes kind away, optionally excludes ManagerAway delivery holds and O(1) FloodGuard.delivery_hold rows, preserves address/kind/warm filters and open-program and supersession checks, and delegates due-ness to the shared wake authority.,
# ]
def due_waiting_messages(
    tx: Any,
    addresses: Sequence[str],
    *,
    now: float,
    kinds: Sequence[str] | None = None,
    exclude_warm: bool = True,
    exclude_away_held: bool = False,
    exclude_flood_held: bool = False,
    limit: int | None = None,
    read_proc: Callable[..., str] | None = None,
    boot_id_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Return due non-internal rows; recovery/stop-guard may exclude explicit away and flood holds."""
    if limit is not None and limit <= 0:
        return []
    allowed_kinds: frozenset[str] | None = None
    if kinds is not None:
        allowed_kinds = frozenset(kinds)
        if not allowed_kinds:
            return []

    unique_addrs: list[str] = []
    seen_addrs: set[str] = set()
    for addr in addresses:
        if isinstance(addr, str) and addr and addr not in seen_addrs:
            seen_addrs.add(addr)
            unique_addrs.append(addr)
    if not unique_addrs:
        return []

    candidates: list[Any] = []
    for addr in unique_addrs:
        if exclude_warm:
            rows = tx.execute(
                """SELECT id, key, kind, sender, "to", wake, carry_of, author_kind FROM messages
                   WHERE "to" = ? AND state = 'waiting' AND kind != 'away'
                     AND (sender IS NULL OR sender != 'job:oc-base-warm')
                   ORDER BY id ASC""",
                (addr,),
            ).fetchall()
        else:
            rows = tx.execute(
                """SELECT id, key, kind, sender, "to", wake, carry_of, author_kind FROM messages
                   WHERE "to" = ? AND state = 'waiting' AND kind != 'away'
                   ORDER BY id ASC""",
                (addr,),
            ).fetchall()
        candidates.extend(rows)

    if not candidates:
        return []
    candidates.sort(key=lambda r: int(r["id"]))

    prog_open_cache: dict[str, bool] = {}
    ts = float(now)
    due: list[dict[str, Any]] = []
    for row in candidates:
        if allowed_kinds is not None and row["kind"] not in allowed_kinds:
            continue
        to_addr = row["to"]
        if isinstance(to_addr, str) and to_addr.startswith("program:"):
            prog_id = to_addr[len("program:") :]
            is_open = prog_open_cache.get(prog_id)
            if is_open is None:
                prow = tx.execute("SELECT lifecycle FROM programs WHERE id = ?", (prog_id,)).fetchone()
                is_open = prow is not None and prow["lifecycle"] == "open"
                prog_open_cache[prog_id] = is_open
            if not is_open:
                continue
        root_id = int(row["carry_of"]) if row["carry_of"] is not None else int(row["id"])
        if is_superseded(tx, root_id):
            continue
        if exclude_away_held:
            from ..msg.away import ManagerAway
            if ManagerAway.delivery_hold(tx, row) != "none":
                continue
        if exclude_flood_held:
            from ..msg.flood import FloodGuard
            if FloodGuard.delivery_hold(tx, row) != "none":
                continue
        if _wake_is_due(tx, row["wake"], ts, read_proc=read_proc, boot_id_path=boot_id_path):
            due.append(
                {
                    "id": int(row["id"]),
                    "kind": str(row["kind"]),
                    "to": str(row["to"]),
                    "wake": str(row["wake"]),
                    "carry_of": row["carry_of"],
                }
            )
            if limit is not None and len(due) >= limit:
                break
    return due


# @beacon[
#   id=engine.state.messages@drop_body,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Message-body retention act: requires the attested retention job and listed drop_body act, never drops kind away bodies in any state, excludes waiting/passing/not known delivery rows, preserves the five no-reselect rules and CAS-nulls only eligible delivered content.,
# ]
def drop_body(
    tx: Any,
    *,
    id: int,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> bool:
    """Drop eligible content for retention, reading the purged-recipient arm through Room.purge."""
    try:
        unit_kind, bare_unit = identity.attested_unit(environ=env)
        actors = identity.load_non_session_actors()
    except IdentityRefused as err:
        raise StateRefused(err.code, err.message) from None

    if (unit_kind, bare_unit) != ("job", "oc-engine-retention"):
        raise StateRefused(
            "no_authority",
            f"only job:oc-engine-retention may drop message bodies, got {unit_kind}:{bare_unit}",
        )
    actor_row = actors.get(f"{bare_unit}.service")
    if actor_row is None or "drop_body" not in actor_row["acts"]:
        raise StateRefused(
            "act_not_listed",
            "job:oc-engine-retention does not list act 'drop_body' in config/field_ownership.toml",
        )

    row = tx.execute("SELECT * FROM messages WHERE id = ?", (id,)).fetchone()
    if row is None or row["kind"] == "away" or row["body"] is None or row["state"] not in ("passed", "returned"):
        return False

    eligible = False
    if row["state"] == "returned":
        eligible = True
    else:
        passed_to = row["passed_to"]
        sess = (
            tx.execute(
                "SELECT covered_seq FROM sessions WHERE id = ?",
                (passed_to,),
            ).fetchone()
            if passed_to is not None
            else None
        )
        if sess is not None and row["passed_seq"] is not None and sess["covered_seq"] >= row["passed_seq"]:
            eligible = True
        else:
            root_id = row["carry_of"] if row["carry_of"] is not None else row["id"]
            if is_superseded(tx, root_id):
                eligible = True
            elif tx.execute("SELECT 1 FROM messages WHERE key = ? LIMIT 1", (f"carry:{id}",)).fetchone() is not None:
                eligible = True
            elif passed_to is not None and row["to"] == passed_to and sess is not None:
                from ..room import Room

                purge_ans = Room.over(tx.store).purge(passed_to, tx=tx)
                if not purge_ans["ok"] and purge_ans["code"] != "not_found":
                    raise StateRefused(purge_ans["code"], purge_ans["message"])
                eligible = purge_ans["ok"] and purge_ans["data"]["state"] == "purged"

    if not eligible:
        return False

    ts = time.time() if now is None else float(now)
    cur = tx.execute(
        """UPDATE messages
           SET body = NULL, body_dropped_at = ?
           WHERE id = ? AND body IS NOT NULL AND state IN ('passed', 'returned')""",
        (ts, id),
    )
    return cur.rowcount == 1


def _mark_waiting_dropped(tx: Any, ids: Sequence[int]) -> int:
    """Sole writer of the `waiting -> returned/dropped` transition in `messages`."""
    dropped = 0
    for mid in ids:
        cur = tx.execute(
            "UPDATE messages SET state = 'returned', returned_why = 'dropped' "
            "WHERE id = ? AND state = 'waiting'",
            (int(mid),),
        )
        dropped += cur.rowcount
    return dropped


def withdraw_waiting(
    tx: Any,
    *,
    id: int,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> bool:
    """Withdraw a `waiting` message as its sender or `role:primary` (`returned`, `'dropped'`)."""
    from . import sessions

    caller_row = sessions.check_caller(tx, caller, env)
    row = tx.execute("SELECT id, sender, state FROM messages WHERE id = ?", (id,)).fetchone()
    if row is None:
        raise StateRefused("not_found", f"message M-{id} not found")
    if caller_row["id"] != row["sender"] and not sessions.holds(tx, caller_row["id"], "role:primary"):
        raise StateRefused("no_authority", f"caller {caller_row['id']} may not withdraw M-{id}")
    return _mark_waiting_dropped(tx, (id,)) == 1


# @beacon[
#   id=engine.state.messages@withdraw_waiting_bulk,
#   slice_labels=opc-mail,opc-data-map,
#   kind=ast,
#   comment=Attested role:primary bulk waiting -> returned/dropped writer sharing internal _mark_waiting_dropped with withdraw_waiting, excluding away, is_flood_exempt, and dan_app roots.,
# ]
def withdraw_waiting_bulk(
    tx: Any,
    *,
    target: str | None = None,
    all_targets: bool = False,
    sender: str | None = None,
    kind: str | None = None,
    through: int | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Attested `role:primary` bulk drop (`waiting -> returned/dropped`) via `_mark_waiting_dropped`."""
    from ..msg import vocab
    from ..msg.flood import FloodGuard, GLOBAL_TARGET
    from . import sessions

    caller_row = sessions.check_caller(tx, caller, env)
    if not sessions.holds(tx, caller_row["id"], "role:primary"):
        raise StateRefused("no_authority", f"only role:primary may bulk-drop waiting mail, got {caller_row['id']}")

    if all_targets and target is not None:
        raise StateRefused("invalid_argument", "cannot pass both target and --global")
    if not all_targets and (not isinstance(target, str) or not target.strip()):
        raise StateRefused("invalid_argument", "expected target or --global")
    if all_targets:
        if through is None or isinstance(through, bool) or not isinstance(through, int) or through < 1:
            raise StateRefused("invalid_argument", "--global drop requires explicit --through M-<id> (>= 1)")
        canonical_target = GLOBAL_TARGET
    else:
        try:
            canonical_target = vocab.parse_recipient(target)  # type: ignore[arg-type]
        except vocab.InvalidRecipient as err:
            raise StateRefused("invalid_argument", str(err)) from None
        if through is not None and (isinstance(through, bool) or not isinstance(through, int) or through < 1):
            raise StateRefused("invalid_argument", f"through must be a positive int, got {through!r}")

    if sender is not None and (not isinstance(sender, str) or not sender.strip()):
        raise StateRefused("invalid_argument", f"sender must be a non-empty string, got {sender!r}")
    if kind is not None and (not isinstance(kind, str) or kind not in VALID_MESSAGE_KINDS):
        raise StateRefused("invalid_argument", f"invalid message kind: {kind!r}")

    if all_targets:
        rows = tx.execute(
            "SELECT * FROM messages INDEXED BY idx_messages_state "
            "WHERE state = 'waiting' AND kind != 'away' AND id <= ? ORDER BY id ASC",
            (through,),
        ).fetchall()
    elif through is not None:
        rows = tx.execute(
            'SELECT * FROM messages INDEXED BY idx_messages_to_state_id '
            'WHERE "to" = ? AND state = \'waiting\' AND id <= ? AND kind != \'away\' ORDER BY id ASC',
            (canonical_target, through),
        ).fetchall()
    else:
        rows = tx.execute(
            'SELECT * FROM messages INDEXED BY idx_messages_to_state_id '
            'WHERE "to" = ? AND state = \'waiting\' AND kind != \'away\' ORDER BY id ASC',
            (canonical_target,),
        ).fetchall()

    to_drop: list[int] = []
    skipped_exempt = 0
    for row in rows:
        if sender is not None and row["sender"] != sender:
            continue
        if kind is not None and row["kind"] != kind:
            continue
        if row["kind"] == "away":
            skipped_exempt += 1
            continue
        if FloodGuard.is_flood_exempt(tx, row, global_only=False):
            skipped_exempt += 1
            continue
        root = root_of(tx, row)
        if root["author_kind"] == "dan_app":
            skipped_exempt += 1
            continue
        to_drop.append(int(row["id"]))

    dropped_count = _mark_waiting_dropped(tx, to_drop)
    return {
        "scope": "global" if all_targets else "recipient",
        "target": canonical_target,
        "dropped_count": dropped_count,
        "skipped_exempt": skipped_exempt,
        "through": through,
        "sender": sender,
        "kind": kind,
    }


# @beacon[
#   id=engine.state.messages@resolve_not_known,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Resolves not known through the existing sender/primary admission, F1 X15 and Neon generation hold; refuses dropping a catch-up report while its operation is catching up. Resend preserves sealed-program handling and clears delivery/reply fields while keeping claims.,
# ]
def resolve_not_known(
    tx: Any,
    *,
    id: int,
    action: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Resolve uncertainty without stranding an active catch-up report; existing native and caller gates stand."""
    from . import sessions

    caller_row = sessions.check_caller(tx, caller, env)
    if action not in ("drop", "resend"):
        raise StateRefused("invalid_argument", f"resolve action must be 'drop' or 'resend', got {action!r}")

    row = tx.execute("SELECT * FROM messages WHERE id = ?", (id,)).fetchone()
    if row is None:
        raise StateRefused("not_found", f"message M-{id} not found")
    if row["state"] != "not known":
        raise StateRefused("invalid_state", f"message M-{id} is {row['state']!r}, expected 'not known'")
    if caller_row["id"] != row["sender"] and not sessions.holds(tx, caller_row["id"], "role:primary"):
        raise StateRefused("no_authority", f"caller {caller_row['id']} may not resolve M-{id}")

    ts = time.time() if now is None else float(now)
    if row["passed_to"] is not None:
        target_sess = tx.execute(
            "SELECT id, engine, generation FROM sessions WHERE id = ?",
            (row["passed_to"],),
        ).fetchone()
        if target_sess is not None:
            if target_sess["engine"] == "claude":
                exts = _load_extensions_requiring("F1", "X15")
                hook = require_executable_filler("F1", "X15", registry=exts)
                msg_facts = {
                    field: row[field]
                    for field in ("id", "state", "passed_to", "generation", "claims", "marked_at", "kind", "sender")
                }
                sess_facts = {
                    "id": target_sess["id"],
                    "engine": target_sess["engine"],
                    "generation": target_sess["generation"],
                }
                hook(
                    tx,
                    message=msg_facts,
                    session=sess_facts,
                    action=action,
                    caller=caller_row["id"],
                    now=ts,
                )
            elif target_sess["engine"] == "antigravity":
                if row["generation"] is not None and row["generation"] == target_sess["generation"]:
                    raise StateRefused(
                        "generation_held_neon_not_known",
                        f"Neon session {target_sess['id']} generation {target_sess['generation']} "
                        f"holds not known M-{id} until resumed",
                    )

    if action == "drop":
        from ..msg.away import ManagerAway
        root = root_of(tx, row)
        current = ManagerAway.current(tx)
        if (root["key"].startswith("catch-up:") and current is not None
                and current["mode"] == "catching_up" and current["operation"] == root["key"][9:]):
            raise StateRefused("catch_up_report_pending", "resend the report while its batch is catching up")
        tx.execute(
            "UPDATE messages SET state = 'returned', returned_why = 'dropped' WHERE id = ? AND state = 'not known'",
            (id,),
        )
        return {"id": id, "action": "drop", "state": "returned", "returned_why": "dropped"}

    to = row["to"]
    lifecycle: str | None = None
    if to.startswith("program:"):
        prog = tx.execute("SELECT lifecycle FROM programs WHERE id = ?", (to[len("program:") :],)).fetchone()
        lifecycle = prog["lifecycle"] if prog is not None else None
    elif to not in STANDING_SEATS:
        sess = tx.execute("SELECT program FROM sessions WHERE id = ?", (to,)).fetchone()
        if sess is not None and sess["program"] is not None:
            prog = tx.execute("SELECT lifecycle FROM programs WHERE id = ?", (sess["program"],)).fetchone()
            lifecycle = prog["lifecycle"] if prog is not None else None

    if lifecycle == "sealed":
        new_state = "returned"
        returned_why: str | None = "sealed"
    else:
        new_state = "waiting"
        returned_why = None

    tx.execute(
        """UPDATE messages
           SET state = ?,
               returned_why = ?,
               passed_to = NULL,
               native_id = NULL,
               generation = NULL,
               claim_pid = NULL,
               claim_start = NULL,
               claim_boot = NULL,
               rang_on = NULL,
               marked_at = NULL,
               refused_at = NULL,
               refused_why = NULL,
               replied_at = NULL,
               reply_error = NULL
           WHERE id = ? AND state = 'not known'""",
        (new_state, returned_why, id),
    )
    return {"id": id, "action": "resend", "state": new_state, "returned_why": returned_why}
