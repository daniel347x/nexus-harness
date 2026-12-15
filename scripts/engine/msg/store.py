"""Mail.send: the single Destination 2 sending door over Unit 2's core `messages` table (U4-P1).

Resolves callers strictly via I-3 (session identity + check_caller, kernel-attested listed unit +
act, or system sender in {'engine', 'claude-host'}) with zero caller-supplied raw sender override,
validates closed sendable kinds, locked §5.5 wakes, explicit delivery, root-only supersedes, and
session-sender reply addresses for answers, and delegates once to engine.state.messages.send_message.
"""
from __future__ import annotations

import time
from typing import Any, Mapping

from ..state import StateRefused
from ..state import messages as state_messages
from ..store import Store, Tx
from .vocab import (
    DELIVERIES,
    SENDABLE_KINDS,
    InvalidEnvelope,
    parse_recipient,
    parse_record_ap,
    parse_wake,
)


# @beacon[
#   id=msg@Mail,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=Destination 2 Mail facade over Unit 2's core state.messages table and Store.write('state'): holds only store and clock, with Mail.send as the single sending door.,
# ]
class Mail:
    """Single Destination 2 sending door over the core `messages` table."""

    def __init__(self, store: Store, *, clock=time.time) -> None:
        self.store = store
        self.clock = clock

    # @beacon[
    #   id=msg@Mail.send,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Validate closed SENDABLE_KINDS, locked §5.5 wakes, delivery, record handle, §5.4 recipient, root-only supersedes, and session-sender answer address, then delegate once to engine.state.messages.send_message under I-3 attestation with zero raw sender override.,
    # ]
    def send(
        self,
        *,
        kind: str,
        body: str | None,
        key: str | None = None,
        to: str | None = None,
        delivery: str | None = None,
        record: str | None = None,
        reply_to: int | None = None,
        supersedes: int | None = None,
        wake: str | None = None,
        door: str | None = None,
        act: str | None = None,
        env: Mapping[str, Any] | None = None,
        attested_actor: bool = False,
        system_sender: str | None = None,
        now: float | None = None,
        tx: Tx | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Validate envelope and commit one message row through core `engine.state.messages.send_message`."""
        if not isinstance(kind, str) or kind not in SENDABLE_KINDS:
            raise InvalidEnvelope(
                f"kind {kind!r} is not sendable through Mail.send; allowed: {', '.join(sorted(SENDABLE_KINDS))}"
            )
        norm_wake = parse_wake(wake)
        if delivery is not None and (not isinstance(delivery, str) or delivery not in DELIVERIES):
            raise InvalidEnvelope(f"delivery must be 'steer' or 'queue', got {delivery!r}")
        norm_record = parse_record_ap(record)
        if supersedes is not None and (type(supersedes) is not int or supersedes <= 0):
            raise InvalidEnvelope(f"supersedes must be a positive integer message id, got {supersedes!r}")

        if kind == "answer":
            if to is not None:
                raise InvalidEnvelope("kind='answer' addresses the root ask's session sender; omit 'to'")
            if type(reply_to) is not int or reply_to <= 0:
                raise StateRefused("invalid_argument", "kind='answer' requires a positive integer reply_to")
            norm_to: str | None = None
            norm_key: str | None = key
        else:
            if not isinstance(key, str) or not key.strip():
                raise InvalidEnvelope("key must be a non-empty string")
            norm_key = key.strip()
            norm_to = parse_recipient(to)  # type: ignore[arg-type]

        ts = float(self.clock()) if now is None else float(now)

        def _commit(cur_tx: Tx) -> tuple[dict[str, Any], bool]:
            if supersedes is not None:
                sup_row = cur_tx.execute(
                    "SELECT id, carry_of FROM messages WHERE id = ?",
                    (supersedes,),
                ).fetchone()
                if sup_row is None:
                    raise StateRefused("not_found", f"supersedes target M-{supersedes} not found")
                if sup_row["carry_of"] is not None:
                    raise InvalidEnvelope(
                        f"supersedes M-{supersedes} is a carry; must name a root message"
                    )

            if kind == "answer":
                root = state_messages.root_of(cur_tx, reply_to)
                if root["kind"] != "ask":
                    raise StateRefused(
                        "invalid_argument",
                        f"answer target M-{root['id']} has kind {root['kind']!r}, expected 'ask'",
                    )
                root_sender = root["sender"]
                if (
                    not isinstance(root_sender, str)
                    or not root_sender
                    or cur_tx.execute(
                        "SELECT 1 FROM sessions WHERE id = ?",
                        (root_sender,),
                    ).fetchone()
                    is None
                ):
                    raise StateRefused(
                        "no_reply_address",
                        f"ask M-{root['id']} has no session sender",
                    )

            return state_messages.send_message(
                cur_tx,
                kind=kind,
                body=body,
                key=norm_key,
                to=norm_to,
                delivery=delivery,
                sender=None,
                record=norm_record,
                reply_to=reply_to,
                supersedes=supersedes,
                wake=norm_wake,
                door=door,
                act=act,
                env=env,
                attested_actor=attested_actor,
                system_sender=system_sender,
                now=ts,
            )

        if tx is not None:
            return _commit(tx)
        with self.store.write("state") as cur_tx:
            return _commit(cur_tx)


# -----------------------------------------------------------------------------
# Q1 Option A import-only shims so untouched forbidden engine/msg/__init__.py and
# engine/msg/worker.py still import cleanly in checkpoint 4a. Unreachable on all
# 4a paths; deleted in checkpoints 4b/4e with worker.py and __init__.py.

_RETIRED_STUB_MSG = "retired; deleted in 4b/4e"


class WorkerWitness:
    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        raise NotImplementedError(_RETIRED_STUB_MSG)


def ensure_seats_read_schemas(*_args: Any, **_kwargs: Any) -> Any:
    raise NotImplementedError(_RETIRED_STUB_MSG)


def _should_return_unlive(*_args: Any, **_kwargs: Any) -> Any:
    raise NotImplementedError(_RETIRED_STUB_MSG)


def _checker_takes_tx(*_args: Any, **_kwargs: Any) -> Any:
    raise NotImplementedError(_RETIRED_STUB_MSG)


def _call_validity_checker(*_args: Any, **_kwargs: Any) -> Any:
    raise NotImplementedError(_RETIRED_STUB_MSG)


def _validity_checkers(*_args: Any, **_kwargs: Any) -> Any:
    raise NotImplementedError(_RETIRED_STUB_MSG)
