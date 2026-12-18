#!/usr/bin/env python3
"""I-10 ring/timer CLI and F5 check-in writer (`oc.sh ring`, `oc.sh checkin`).

Builds Unit 4 checkpoint 4d (U4-P5 / I-10):
- ``ring --on M-<n> [--note-file F] [--key K] [--json]``: arms one ``kind='ring'``
  message addressed to ``sessions.waiter_address_for(caller_row)`` (the I-3 caller's
  held seat, or raw session id when unseated — matching ``oc_seat.dispatch_two_tx`` and
  ``oc_optimizer.resume_seat`` byte-for-byte) with ``wake='covered:<n>'`` and key
  ``ring:<waiter>:<n>`` (or waiter-namespaced ``ring:<waiter>:<K>`` with ``--key K``,
  refusing ``key_envelope_mismatch`` if an existing row disagrees on
  ``(kind, to, wake, delivery)``), refusing seat-addressed target messages through core
  ``Mail.send``.
- ``ring --at <time> [--note-file F] [--key K] [--json]``: arms one timer ring with
  ``wake='at:<canonical>'`` and key ``timer:<waiter>:<canonical>`` (or waiter-namespaced
  ``timer:<waiter>:<K>`` with ``--key K``, verifying ``(kind, to, wake, delivery)``
  parity on ``created=False``), accepting strictly positive relative ``+<N><s|m|h|d>``,
  ISO-8601, or positive epoch seconds.
- ``checkin [--until T] [--json]`` (accepted as ``argv[0] == 'checkin'`` for C1's
  ``oc.sh checkin`` alias and consumed directly by O1 standing seats): renews only the
  attested caller's own live deadline and stamps ``session_supervision.last_checkin_at``
  in one ``('state', 'supervision')`` transaction via ``Deadlines.checkin`` with zero
  code defaults.
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import sys
import time
from typing import Any

from engine.identity import IdentityRefused
from engine.msg import vocab
from engine.msg.store import Mail
from engine.state import StateRefused
from engine.state import messages as state_messages
from engine.state import sessions as state_sessions
from engine.store import StaleBuildError, Store, StoreError
from engine.supervision.deadlines import Deadlines

EXIT_OK = 0
EXIT_CLI_REFUSED = 2
EXIT_ATTENTION = 4
EXIT_STALE_BUILD = 75

_REL_DURATION_RE = re.compile(r"^\+(\d+(?:\.\d+)?)([smhd])$")
_EPOCH_STR_RE = re.compile(r"^\d+(?:\.\d+)?$")
_ISO_HINT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}")
_UNIT_SECONDS: dict[str, float] = {
    "s": 1.0,
    "m": 60.0,
    "h": 3600.0,
    "d": 86400.0,
}


def _validate_finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise StateRefused("invalid_argument", f"{name} must be a finite number, got {value!r}")
    return float(value)


def _format_canonical_time(due: float) -> str:
    if not math.isfinite(due) or due <= 0.0:
        raise StateRefused("invalid_argument", f"ring time must be a finite positive timestamp, got {due!r}")
    if due == math.trunc(due):
        try:
            canonical = datetime.fromtimestamp(int(due), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OverflowError, OSError, ValueError) as exc:
            raise StateRefused("invalid_argument", f"timestamp {due!r} out of range: {exc}") from None
    else:
        canonical = repr(due)
    roundtrip = state_messages._parse_wake_at(canonical)
    if roundtrip is None or not math.isfinite(roundtrip):
        raise StateRefused("invalid_argument", f"formatted ring time {canonical!r} failed wake round-trip")
    return canonical


def parse_ring_time(spec: str | float | int, *, now: float) -> tuple[float, str]:
    """Parse a strict ring/timer time into ``(due_epoch_seconds, canonical_wake_time)``.

    Accepts strictly:
    - relative positive duration ``+<N><s|m|h|d>`` (e.g. ``+50m``);
    - ISO-8601 timestamp (e.g. ``2026-12-15T18:00:00Z`` or offset-aware);
    - finite positive epoch seconds (``int``/``float`` or unsigned numeric string).

    Malformed, empty, non-finite, or non-positive values raise ``StateRefused("invalid_argument", ...)``.
    """
    now_f = _validate_finite(now, "now")

    if isinstance(spec, bool):
        raise StateRefused("invalid_argument", f"ring time must not be bool, got {spec!r}")
    if isinstance(spec, (int, float)):
        due = float(spec)
        if not math.isfinite(due) or due <= 0.0:
            raise StateRefused("invalid_argument", f"epoch ring time must be finite and positive, got {spec!r}")
        return due, _format_canonical_time(due)

    if not isinstance(spec, str):
        raise StateRefused("invalid_argument", f"ring time must be a string or number, got {spec!r}")
    text = spec.strip()
    if not text:
        raise StateRefused("invalid_argument", "ring time must not be empty")

    rel = _REL_DURATION_RE.fullmatch(text)
    if rel is not None:
        amount = float(rel.group(1))
        unit = rel.group(2)
        if not math.isfinite(amount) or amount <= 0.0:
            raise StateRefused("invalid_argument", f"relative duration must be strictly positive, got {spec!r}")
        due = now_f + amount * _UNIT_SECONDS[unit]
        return due, _format_canonical_time(due)

    if _EPOCH_STR_RE.fullmatch(text) is not None:
        due = float(text)
        if not math.isfinite(due) or due <= 0.0:
            raise StateRefused("invalid_argument", f"epoch ring time must be finite and positive, got {spec!r}")
        return due, _format_canonical_time(due)

    if _ISO_HINT_RE.match(text) is not None:
        iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            moment = datetime.fromisoformat(iso)
        except ValueError:
            raise StateRefused("invalid_argument", f"invalid ISO-8601 ring time {spec!r}") from None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        due = moment.timestamp()
        if not math.isfinite(due) or due <= 0.0:
            raise StateRefused("invalid_argument", f"ISO-8601 ring time must be finite and positive, got {spec!r}")
        return due, _format_canonical_time(due)

    raise StateRefused(
        "invalid_argument",
        f"malformed ring time {spec!r}: expected +<N><s|m|h|d>, ISO-8601 timestamp, or positive epoch seconds",
    )


def _attest_caller(
    tx: Any,
    *,
    caller: str | None,
    env: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Attest caller strictly through I-3 ``check_caller`` with zero raw-sender bypass."""
    caller_row = state_sessions.check_caller(tx, None, env)
    if caller is not None:
        if not isinstance(caller, str) or not caller.strip() or caller.strip() != caller_row["id"]:
            raise StateRefused(
                "identity_mismatch",
                f"caller {caller!r} disagrees with attested session {caller_row['id']!r}",
            )
    return caller_row


def _waiter_for(caller_row: Mapping[str, Any]) -> str:
    return state_sessions.waiter_address_for(caller_row)


def _validate_optional_key(key: str | None) -> str | None:
    if key is None:
        return None
    if not isinstance(key, str) or not key.strip():
        raise StateRefused("invalid_argument", f"key must be a non-empty string, got {key!r}")
    return key.strip()


def _validate_optional_body(body: str | None) -> str | None:
    if body is None:
        return None
    if not isinstance(body, str):
        raise StateRefused("invalid_argument", f"body must be a string or None, got {body!r}")
    return body


def _verify_ring_parity(
    msg: Mapping[str, Any],
    *,
    key: str,
    expected_to: str,
    expected_wake: str,
    expected_delivery: str = "steer",
    expected_kind: str = "ring",
) -> None:
    """Refuse loudly if a deduplicated (created=False) row disagrees on (kind, to, wake, delivery)."""
    actual = (msg.get("kind"), msg.get("to"), msg.get("wake"), msg.get("delivery"))
    expected = (expected_kind, expected_to, expected_wake, expected_delivery)
    if actual != expected:
        raise StateRefused(
            "key_envelope_mismatch",
            f"existing message M-{msg.get('id')} for key {key!r} has "
            f"(kind={actual[0]!r}, to={actual[1]!r}, wake={actual[2]!r}, delivery={actual[3]!r}), "
            f"expected (kind={expected[0]!r}, to={expected[1]!r}, wake={expected[2]!r}, delivery={expected[3]!r})",
        )


def ring_on(
    store: Store,
    message_id: int | str,
    *,
    body: str | None = None,
    key: str | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Arm one ``kind='ring'`` message with ``wake='covered:<mid>'`` via ``Mail.send``."""
    mid = vocab.parse_message_id(message_id)
    norm_key = _validate_optional_key(key)
    norm_body = _validate_optional_body(body)
    ts = None if now is None else _validate_finite(now, "now")

    with store.write("state") as tx:
        caller_row = _attest_caller(tx, caller=caller, env=env)
        waiter = _waiter_for(caller_row)
        eff_key = f"ring:{waiter}:{mid}" if norm_key is None else vocab.namespace_key("ring", waiter, norm_key)
        expected_wake = f"covered:{mid}"
        eff_body = norm_body if norm_body is not None else f"Ring on M-{mid} for {waiter}"
        msg, created = Mail(store).send(
            kind="ring",
            delivery="steer",
            key=eff_key,
            to=waiter,
            wake=expected_wake,
            body=eff_body,
            env=env,
            now=ts,
            tx=tx,
        )
        if not created:
            _verify_ring_parity(
                msg,
                key=eff_key,
                expected_to=waiter,
                expected_wake=expected_wake,
                expected_delivery="steer",
                expected_kind="ring",
            )

    return {
        "id": int(msg["id"]),
        "key": msg["key"],
        "to": msg["to"],
        "wake": msg["wake"],
        "state": msg["state"],
        "created": bool(created),
        "waiter": waiter,
        "target_message_id": mid,
    }


def ring_at(
    store: Store,
    at_spec: str | float | int,
    *,
    body: str | None = None,
    key: str | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Arm one timer ``kind='ring'`` message with ``wake='at:<canonical>'`` via ``Mail.send``."""
    ts = time.time() if now is None else _validate_finite(now, "now")
    due_at, canonical_time = parse_ring_time(at_spec, now=ts)
    norm_key = _validate_optional_key(key)
    norm_body = _validate_optional_body(body)

    with store.write("state") as tx:
        caller_row = _attest_caller(tx, caller=caller, env=env)
        waiter = _waiter_for(caller_row)
        eff_key = (
            f"timer:{waiter}:{canonical_time}"
            if norm_key is None
            else vocab.namespace_key("timer", waiter, norm_key)
        )
        expected_wake = f"at:{canonical_time}"
        eff_body = norm_body if norm_body is not None else f"Timer ring at {canonical_time} for {waiter}"
        msg, created = Mail(store).send(
            kind="ring",
            delivery="steer",
            key=eff_key,
            to=waiter,
            wake=expected_wake,
            body=eff_body,
            env=env,
            now=ts,
            tx=tx,
        )
        if not created:
            _verify_ring_parity(
                msg,
                key=eff_key,
                expected_to=waiter,
                expected_wake=expected_wake,
                expected_delivery="steer",
                expected_kind="ring",
            )

    return {
        "id": int(msg["id"]),
        "key": msg["key"],
        "to": msg["to"],
        "wake": msg["wake"],
        "state": msg["state"],
        "due_at": due_at,
        "created": bool(created),
        "waiter": waiter,
    }


# @beacon[
#   id=oc-ring@checkin,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=Atomic ('state', 'supervision') check-in writer consumed by O1 standing seats and oc.sh checkin: parses optional string --until via parse_ring_time and delegates strictly to Deadlines.checkin with zero SQL or check_in_s code defaults.,
# ]
def checkin(
    store: Store,
    *,
    until: float | str | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    seat_roles_path: Path | str | None = None,
) -> dict[str, Any]:
    """Renew only the attested caller's own live deadline and stamp ``last_checkin_at``."""
    ts = time.time() if now is None else _validate_finite(now, "now")
    eff_until: float | None
    if until is None:
        eff_until = None
    elif isinstance(until, str):
        eff_until, _ = parse_ring_time(until, now=ts)
    else:
        eff_until = until

    with store.write(("state", "supervision")) as tx:
        return Deadlines.checkin(
            tx,
            caller=caller,
            until=eff_until,
            env=env,
            now=ts,
            seat_roles_path=seat_roles_path,
        )


def _read_note_file(path_arg: str) -> str:
    if not isinstance(path_arg, str) or not path_arg.strip():
        raise ValueError("--note-file path must not be empty")
    if path_arg == "-":
        raw = sys.stdin.read()
    else:
        try:
            raw = Path(path_arg).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise ValueError(f"cannot read --note-file {path_arg!r}: {exc}") from None
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("--note-file must not be empty")
    return cleaned


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser for ``oc.sh ring`` (``checkin`` is dispatched when ``argv[0] == 'checkin'``)."""
    parser = argparse.ArgumentParser(
        prog="oc.sh ring",
        description=(
            "Arm a covered:<M> ring or at:<time> timer through Mail.send, "
            "or run 'oc.sh checkin [--until T]' to renew your deadline."
        ),
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--on", metavar="M-<n>", help="Message id to ring when covered, gone, closed, or returned.")
    target.add_argument("--at", metavar="TIME", help="Timer due time (+<N><s|m|h|d>, ISO-8601, or epoch seconds).")
    parser.add_argument("--note-file", metavar="PATH", help="UTF-8 file ('-' for stdin) supplying the ring body.")
    parser.add_argument(
        "--key",
        metavar="KEY",
        help="Waiter-scoped idempotency key (namespaced as ring:<waiter>:<KEY> or timer:<waiter>:<KEY>).",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    return parser


def _build_checkin_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oc.sh checkin",
        description="Renew the attested caller's own live deadline and stamp session_supervision.last_checkin_at.",
    )
    parser.add_argument("--until", metavar="TIME", default=None, help="Explicit deadline (+<N><s|m|h|d>, ISO-8601, or epoch).")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    return parser


def _err(msg: str) -> None:
    print(msg, file=sys.stderr)


# @beacon[
#   id=oc-ring@main,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=CLI entry point for oc.sh ring (--on M-<n>, --at <time>) and oc.sh checkin (dispatched when argv[0] == 'checkin'): enforces I-3 caller attestation, strict time parsing, waiter-namespaced --key K (ring:<waiter>:<K> / timer:<waiter>:<K>) with created=False (kind, to, wake, delivery) parity check (key_envelope_mismatch), Mail.send ring creation, and Deadlines.checkin renewal.,
# ]
def main(
    argv: list[str] | None = None,
    *,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    seat_roles_path: Path | str | None = None,
) -> int:
    """Execute ``oc.sh ring`` or ``oc.sh checkin`` and return its process exit code."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    is_checkin = bool(raw_argv and raw_argv[0] == "checkin")

    try:
        if is_checkin:
            args = _build_checkin_parser().parse_args(raw_argv[1:])
        else:
            args = build_parser().parse_args(raw_argv)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else EXIT_CLI_REFUSED

    note_body: str | None = None
    if not is_checkin and args.note_file is not None:
        try:
            note_body = _read_note_file(args.note_file)
        except ValueError as exc:
            _err(f"ERROR: {exc}")
            return EXIT_CLI_REFUSED

    owned_store: Store | None = None
    try:
        if store is None:
            owned_store = Store.open()
            cur_store = owned_store
        else:
            cur_store = store

        if is_checkin:
            res = checkin(
                cur_store,
                until=args.until,
                env=env,
                now=now,
                seat_roles_path=seat_roles_path,
            )
            if args.json:
                print(json.dumps(res, sort_keys=True))
            else:
                sup = f" · supersedes M-{res['supersedes']}" if res["supersedes"] is not None else ""
                print(
                    f"M-{res['deadline_id']} · deadline #{res['deadline_n']} · to {res['to']} "
                    f"· until {res['until']} · last_checkin_at {res['last_checkin_at']}{sup}"
                )
            return EXIT_OK

        if args.on is not None:
            res = ring_on(
                cur_store,
                args.on,
                body=note_body,
                key=args.key,
                env=env,
                now=now,
            )
        else:
            res = ring_at(
                cur_store,
                args.at,
                body=note_body,
                key=args.key,
                env=env,
                now=now,
            )

        if args.json:
            print(json.dumps(res, sort_keys=True))
        else:
            dup = "" if res["created"] else " (existing)"
            print(
                f"M-{res['id']} · {res['state']} · to {res['to']} · wake {res['wake']} · key {res['key']}{dup}"
            )
        return EXIT_OK
    except (IdentityRefused, StateRefused) as exc:
        _err(f"REFUSED: {exc.code}: {exc.message}")
        return EXIT_ATTENTION
    except vocab.MailError as exc:
        _err(f"REFUSED: invalid_envelope: {exc}")
        return EXIT_ATTENTION
    except StaleBuildError as exc:
        _err(f"REFUSED: stale_build: {exc}")
        return EXIT_STALE_BUILD
    except StoreError as exc:
        _err(f"REFUSED: store_error: {exc}")
        return EXIT_ATTENTION
    finally:
        if owned_store is not None:
            owned_store.close()


if __name__ == "__main__":
    sys.exit(main())
