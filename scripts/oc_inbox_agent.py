#!/usr/bin/env python3
"""Destination 2 inbox agent CLI (`oc.sh inbox_agent`, Unit 4 checkpoint 4d: U4-P8, U4-P17).

Replaces the legacy private-queue inbox agent whole onto Destination 2's single-store
producers with zero module-level live filesystem paths and zero compatibility shims:
- ``status``: ``Room.seat('role:inbox')`` + ``Room.session(holder)`` I-9 ``process`` +
  optional display-only ``Room.deadline(holder)`` (exit 0 alive, 3 not known, 4 gone or
  close_requested, 5 no holder).
- ``beat``: I-3 caller attestation (`check_caller` + `holds(..., 'role:inbox')`),
  rejecting ``--session``.
- ``show <M-n|n>``: ``Room.message(n)``.
- ``queue``: bounded keyset ``Room.messages(to='role:inbox', state=..., after_id=..., limit=50)``
  loop over ``('waiting', 'passed', 'not known')`` in one read snapshot.
- ``log``: bounded newest-first ``Room.messages(to='role:inbox', ...)`` across all
  five recorded message states (or indexed ``Room.messages(to='role:inbox', wake=...)`` when ``--window T``
  is given) in one read snapshot; ``--publish --parent AP`` captures the exact Room answer
  via ``oc_view.WorkflowyHTTP``.
- ``relay``: delegates strictly to F6 ``Desk.record_inbox_relay`` in one ``('desk', 'state')``
  transaction.
"""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import sys
import time
from typing import Any

import anchor_ids
from engine.desk.store import Desk
from engine.identity import IdentityRefused
from engine.msg import vocab
from engine.room import Room
from engine.state import StateRefused
from engine.state import messages as state_messages
from engine.state import sessions as state_sessions
from engine.store import StaleBuildError, Store, StoreError

INBOX_SEAT = "role:inbox"
QUEUE_STATES: tuple[str, ...] = ("waiting", "passed", "not known")
LOG_STATES: tuple[str, ...] = ("waiting", "passing", "passed", "not known", "returned")
DEFAULT_QUEUE_PAGE_SIZE = 50
DEFAULT_LOG_LIMIT = 50
MAX_LOG_LIMIT = 500

EXIT_OK = 0
EXIT_CLI_REFUSED = 2
EXIT_NOT_KNOWN = 3
EXIT_ATTENTION = 4
EXIT_NO_HOLDER = 5
EXIT_STALE_BUILD = 75

_DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?)([smhd])$")
_EPOCH_STR_RE = re.compile(r"^\d+(?:\.\d+)?$")
_ISO_HINT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}")
_UNIT_SECONDS: dict[str, float] = {
    "s": 1.0,
    "m": 60.0,
    "h": 3600.0,
    "d": 86400.0,
}
_RELAY_TARGET_MAP: dict[str, str] = {
    "desk": "role:desk",
    "role:desk": "role:desk",
    "primary": "role:primary",
    "role:primary": "role:primary",
}


class _ReadOnlyCursor:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[Any]:
        return list(self._rows)


class _ReadOnlyTx:
    """Minimal read-only adapter exposing ``execute(...)`` over ``Store.read_snapshot()``."""

    def __init__(self, snap: Any) -> None:
        self._snap = snap

    def execute(self, sql: str, args: Any = ()) -> _ReadOnlyCursor:
        return _ReadOnlyCursor(list(self._snap.read(sql, args)))


def _validate_finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    return float(value)


def _parse_since(spec: str, *, now: float) -> float:
    """Parse ``--since`` strictly as ``<N><s|m|h|d>`` ago, ISO-8601, or positive epoch seconds."""
    now_f = _validate_finite(now, "now")
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError("--since must be a non-empty duration (<N><s|m|h|d>), ISO-8601 timestamp, or epoch")
    text = spec.strip()

    dur = _DURATION_RE.fullmatch(text)
    if dur is not None:
        amount = float(dur.group(1))
        unit = dur.group(2)
        if not math.isfinite(amount) or amount <= 0.0:
            raise ValueError(f"--since duration must be strictly positive, got {spec!r}")
        return now_f - amount * _UNIT_SECONDS[unit]

    if _EPOCH_STR_RE.fullmatch(text) is not None:
        val = float(text)
        if not math.isfinite(val) or val <= 0.0:
            raise ValueError(f"--since epoch must be finite and positive, got {spec!r}")
        return val

    if _ISO_HINT_RE.match(text) is not None:
        iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            moment = datetime.fromisoformat(iso)
        except ValueError:
            raise ValueError(f"invalid ISO-8601 --since value {spec!r}") from None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        val = moment.timestamp()
        if not math.isfinite(val) or val <= 0.0:
            raise ValueError(f"--since ISO-8601 timestamp must be positive, got {spec!r}")
        return val

    raise ValueError(
        f"malformed --since {spec!r}: expected <N><s|m|h|d>, ISO-8601 timestamp, or positive epoch seconds"
    )


def _format_utc(epoch: Any) -> str:
    if isinstance(epoch, bool) or not isinstance(epoch, (int, float)) or not math.isfinite(float(epoch)):
        return "not recorded"
    return datetime.fromtimestamp(float(epoch), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _room_ok(res: Mapping[str, Any], label: str) -> Mapping[str, Any]:
    if not res.get("ok"):
        raise StateRefused(
            str(res.get("code", "room_error")),
            str(res.get("message", f"{label} failed")),
        )
    return res


def _read_text_file(path_arg: str, *, label: str) -> str:
    if not isinstance(path_arg, str) or not path_arg.strip():
        raise ValueError(f"{label} path must not be empty")
    if path_arg == "-":
        raw = sys.stdin.read()
    else:
        try:
            raw = Path(path_arg).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise ValueError(f"cannot read {label} {path_arg!r}: {exc}") from None
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError(f"{label} must not be empty")
    return cleaned


# @beacon[
#   id=oc-inbox-agent@status,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=Read role:inbox seat holder, I-9 session process state, and display-only deadline strictly via Room: exit 0 alive, 3 not known (including OpenCode), 4 gone or close_requested, 5 no holder.,
# ]
def status(store: Store, *, live: bool = True) -> tuple[int, dict[str, Any]]:
    """Read ``role:inbox`` status strictly from ``Room.seat``, ``Room.session``, and ``Room.deadline``."""
    room = Room.over(store)
    seat_data = _room_ok(room.seat(INBOX_SEAT), "Room.seat(role:inbox)")["data"]
    if seat_data.get("status") == "no_holder" or seat_data.get("holder") is None:
        return (
            EXIT_NO_HOLDER,
            {
                "seat": INBOX_SEAT,
                "status": "no_holder",
                "holder": None,
                "seat_number": None,
                "engine": None,
                "process": None,
                "close_requested_at": None,
                "deadline": "not recorded",
            },
        )

    holder = str(seat_data["holder"])
    sess = _room_ok(room.session(holder, live=live), f"Room.session({holder})")["data"]
    dl_res = room.deadline(holder)
    if dl_res.get("ok"):
        deadline_info: Any = dl_res["data"]
    elif dl_res.get("code") == "not_found":
        deadline_info = "not recorded"
    else:
        raise StateRefused(
            str(dl_res.get("code", "room_error")),
            str(dl_res.get("message", f"Room.deadline({holder}) failed")),
        )

    close_requested_at = sess.get("close_requested_at")
    process = sess.get("process")
    if close_requested_at is not None or process == "gone":
        rc = EXIT_ATTENTION
    elif process == "alive":
        rc = EXIT_OK
    elif process == "not known":
        rc = EXIT_NOT_KNOWN
    else:
        raise StateRefused("invalid_process_state", f"unexpected process state {process!r} for {holder!r}")

    return (
        rc,
        {
            "seat": INBOX_SEAT,
            "status": "held",
            "holder": holder,
            "seat_number": seat_data.get("seat_number"),
            "engine": sess.get("engine"),
            "process": process,
            "close_requested_at": close_requested_at,
            "deadline": deadline_info,
        },
    )


def beat(store: Store, *, env: Mapping[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    """Verify through I-3 ``check_caller`` + ``holds`` that the attested caller holds ``role:inbox``."""
    with store.read_snapshot() as snap:
        rtx = _ReadOnlyTx(snap)
        caller_row = state_sessions.check_caller(rtx, None, env)
        caller_id = str(caller_row["id"])
        holding = state_sessions.holds(rtx, caller_id, INBOX_SEAT)
    if not holding:
        raise StateRefused("not_inbox_holder", f"caller {caller_id!r} does not hold {INBOX_SEAT}")
    return EXIT_OK, {"seat": INBOX_SEAT, "holder": caller_id, "holds": True}


def show(store: Store, message_id: int | str) -> tuple[int, dict[str, Any]]:
    """Read one message by id strictly via ``Room.message``."""
    mid = vocab.parse_message_id(message_id)
    data = _room_ok(Room.over(store).message(mid), f"Room.message(M-{mid})")["data"]
    return EXIT_OK, dict(data)


def queue(store: Store, *, page_size: int = DEFAULT_QUEUE_PAGE_SIZE) -> list[dict[str, Any]]:
    """Exhaust ``role:inbox`` ``waiting``, ``passed``, and ``not known`` items via bounded ``after_id`` paging."""
    if isinstance(page_size, bool) or not isinstance(page_size, int) or not (1 <= page_size <= MAX_LOG_LIMIT):
        raise ValueError(f"page_size must be an integer between 1 and {MAX_LOG_LIMIT}, got {page_size!r}")
    room = Room.over(store)
    items: list[dict[str, Any]] = []
    with store.read_snapshot() as snap:
        for st in QUEUE_STATES:
            after_id: int | None = None
            while True:
                res = _room_ok(
                    room.messages(
                        to=INBOX_SEAT,
                        state=st,
                        after_id=after_id,
                        limit=page_size,
                        tx=snap,
                    ),
                    f"Room.messages(to={INBOX_SEAT}, state={st})",
                )
                page_items = list(res["items"])
                items.extend(page_items)
                if not res.get("has_more") or not page_items:
                    break
                after_id = int(page_items[-1]["id"])
    items.sort(key=lambda row: int(row["id"]))
    return items


# @beacon[
#   id=oc-inbox-agent@log_messages,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=Bounded newest-first Room.messages log across all five recorded message states, or one exact recorded at:T wake for --window T, in one read snapshot; --since filters creation time and --limit caps returned rows.,
# ]
def log_messages(
    store: Store,
    *,
    since: str | None = None,
    limit: int = DEFAULT_LOG_LIMIT,
    window: str | None = None,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Read newest inbox messages across five recorded states, or one exact recorded ``at:`` wake, in one snapshot."""
    wake_val: str | None = None
    if window is not None:
        if not isinstance(window, str) or not window.strip():
            raise ValueError("--window must be a non-empty timestamp or at:<timestamp>")
        raw_window = window.strip()
        spec = raw_window[3:].strip() if raw_window.startswith("at:") else raw_window
        if not spec or state_messages._parse_wake_at(spec) is None:
            raise ValueError(
                f"invalid --window {window!r}: expected epoch seconds or ISO-8601 timestamp"
            )
        wake_val = f"at:{spec}"
    if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= MAX_LOG_LIMIT):
        raise ValueError(f"--limit must be an integer between 1 and {MAX_LOG_LIMIT}, got {limit!r}")
    ts = time.time() if now is None else _validate_finite(now, "now")
    created_after = _parse_since(since, now=ts) if since is not None else None

    room = Room.over(store)
    if wake_val is not None:
        with store.read_snapshot() as snap:
            res = _room_ok(
                room.messages(
                    to=INBOX_SEAT,
                    wake=wake_val,
                    created_after=created_after,
                    newest=True,
                    limit=limit,
                    tx=snap,
                ),
                f"Room.messages(to={INBOX_SEAT}, wake={wake_val}, newest=True)",
            )
        return list(res["items"])

    merged: list[dict[str, Any]] = []
    with store.read_snapshot() as snap:
        for st in LOG_STATES:
            res = _room_ok(
                room.messages(
                    to=INBOX_SEAT,
                    state=st,
                    created_after=created_after,
                    newest=True,
                    limit=limit,
                    tx=snap,
                ),
                f"Room.messages(to={INBOX_SEAT}, state={st}, newest=True)",
            )
            merged.extend(res["items"])
    merged.sort(key=lambda row: int(row["id"]), reverse=True)
    return merged[:limit]


def render_log(items: Sequence[Mapping[str, Any]], *, verbose: bool = False) -> str:
    """Render Room inbox log rows into deterministic Markdown/text."""
    if not items:
        return "No role:inbox messages matched."
    lines: list[str] = []
    for row in items:
        sender = row.get("sender") if row.get("sender") is not None else "not recorded"
        wake = row.get("wake") if row.get("wake") is not None else "not recorded"
        created = _format_utc(row.get("created_at"))
        header = f"- M-{row['id']} · {row['state']} · {row['kind']} · from {sender} · wake {wake} · {created}"
        if not verbose:
            lines.append(header)
            continue
        lines.append(header)
        lines.append(f"  delivery: {row.get('delivery')} · key: {row.get('key')}")
        if row.get("passed_to") is not None:
            lines.append(f"  passed_to: {row.get('passed_to')} · passed_seq: {row.get('passed_seq')}")
        if row.get("record") is not None:
            lines.append(f"  record: {row.get('record')}")
        if row.get("reply_to") is not None:
            lines.append(f"  reply_to: M-{row.get('reply_to')}")
        if row.get("supersedes") is not None:
            lines.append(f"  supersedes: M-{row.get('supersedes')}")
        if row.get("carry_of") is not None:
            lines.append(f"  carry_of: M-{row.get('carry_of')}")
        if row.get("returned_why") is not None:
            lines.append(f"  returned_why: {row.get('returned_why')}")
        if row.get("refused_why") is not None:
            lines.append(f"  refused_why: {row.get('refused_why')}")
        body = row.get("body") or ""
        if body:
            for b_line in str(body).splitlines():
                lines.append(f"  | {b_line}")
    return "\n".join(lines)


def _extract_captured_ap(raw: str) -> str:
    text = raw or ""
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            decoded = json.loads(stripped)
        except ValueError:
            decoded = None
        if isinstance(decoded, dict):
            if decoded.get("success") is False or decoded.get("error"):
                raise RuntimeError(f"Workflowy point.capture failed: {text}")
    cites = anchor_ids.find_ap_citations(text)
    if not cites:
        raise RuntimeError(f"Workflowy point.capture did not return an Anchor Point handle ({text!r})")
    return cites[0]


def _capture_workflowy_log(
    parent_ap: str,
    title: str,
    content: str,
    *,
    config_path: Path | str | None = None,
) -> str:
    import workflowy_endpoint
    from oc_view import WorkflowyHTTP

    # Fail closed immediately on undeclared/unreadable endpoint or token before entering
    # WorkflowyHTTP.__aenter__ (whose connect_with_retry treats chained FileNotFoundError as transport loss).
    workflowy_endpoint.endpoint(config_path)

    async def _do() -> str:
        async with WorkflowyHTTP(config_path=config_path) as wf:
            return await wf.call(
                "anchor",
                "point.capture",
                {
                    "parent_handle": parent_ap,
                    "name": title,
                    "content": content,
                    "ap_id": "auto",
                },
            )

    raw = asyncio.run(_do())
    return _extract_captured_ap(raw)


def publish_log(
    items: Sequence[Mapping[str, Any]],
    *,
    parent: str,
    verbose: bool = False,
    title: str | None = None,
    config_path: Path | str | None = None,
    capture: Callable[[str, str, str], str] | None = None,
    now: float | None = None,
) -> str:
    """Capture the exact rendered Room log under an explicit ``[ap:CORE]`` parent via ``WorkflowyHTTP``."""
    if not isinstance(parent, str) or not parent.strip():
        raise ValueError("--parent must be an explicit [ap:CORE] Anchor Point handle")
    try:
        parsed = anchor_ids.parse_handle(parent.strip())
    except ValueError:
        raise ValueError(f"--parent must be a valid [ap:CORE] Anchor Point handle, got {parent!r}") from None
    if parsed.kind != "ap":
        raise ValueError(f"--parent must be an [ap:CORE] Anchor Point handle, got {parent!r}")
    canonical_parent = parsed.canonical

    rendered = render_log(items, verbose=verbose)
    ts = time.time() if now is None else _validate_finite(now, "now")
    eff_title = title if title is not None else f"Inbox log · {len(items)} items · {_format_utc(ts)}"

    if capture is not None:
        return _extract_captured_ap(capture(canonical_parent, eff_title, rendered))
    return _capture_workflowy_log(canonical_parent, eff_title, rendered, config_path=config_path)


def _normalize_relay_target(to: str) -> str:
    if not isinstance(to, str) or to.strip() not in _RELAY_TARGET_MAP:
        raise ValueError(f"--to must be 'desk' or 'primary' (or 'role:desk'/'role:primary'), got {to!r}")
    return _RELAY_TARGET_MAP[to.strip()]


def _parse_relay_items(items: Sequence[int | str]) -> list[int]:
    if not items:
        raise ValueError("--items must name at least one message id")
    parsed: list[int] = []
    for entry in items:
        if isinstance(entry, str):
            parts = entry.split(",")
            for part in parts:
                token = part.strip()
                if not token:
                    raise ValueError(f"empty item entry in --items {entry!r}")
                parsed.append(vocab.parse_message_id(token))
        else:
            parsed.append(vocab.parse_message_id(entry))
    if not parsed:
        raise ValueError("--items must name at least one message id")
    return parsed


# @beacon[
#   id=oc-inbox-agent@relay,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=Delegate role:inbox relay strictly to F6 Desk.record_inbox_relay in one ('desk', 'state') transaction: maps desk|primary, parses M-<n> item ids, and writes structured desk_relays rows with zero direct SQL or prose-id parsing.,
# ]
def relay(
    store: Store,
    *,
    to: str,
    items: Sequence[int | str],
    key: str,
    body: str | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Relay passed ``role:inbox`` items to ``role:desk`` or ``role:primary`` via ``Desk.record_inbox_relay``."""
    to_seat = _normalize_relay_target(to)
    parsed_items = _parse_relay_items(items)
    if not isinstance(key, str) or not key.strip():
        raise ValueError("--key must be a non-empty string")
    return Desk(store).record_inbox_relay(
        to_seat,
        parsed_items,
        key=key.strip(),
        body=body,
        caller=caller,
        env=env,
        now=now,
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the Destination 2 CLI parser exposing only the 6 kept inbox verbs."""
    parser = argparse.ArgumentParser(
        prog="oc.sh inbox_agent",
        description="Destination 2 inbox agent CLI over Room, I-3, F6 Desk.record_inbox_relay, and WorkflowyHTTP.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Show role:inbox holder, I-9 process state, and deadline.")
    p_status.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_beat = sub.add_parser("beat", help="Verify via I-3 that the attested caller holds role:inbox.")
    p_beat.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_show = sub.add_parser("show", help="Show one message row by id via Room.message.")
    p_show.add_argument("message_id", metavar="M-<n>", help="Message id (M-<n> or <n>).")
    p_show.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_queue = sub.add_parser("queue", help="List role:inbox waiting, passed, and not known items via bounded paging.")
    p_queue.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_log = sub.add_parser("log", help="List newest role:inbox messages across all 5 states, or publish to Workflowy.")
    p_log.add_argument("--since", metavar="SPEC", default=None, help="Lower bound (<N><s|m|h|d>, ISO-8601, or epoch).")
    p_log.add_argument("--limit", type=int, default=DEFAULT_LOG_LIMIT, help=f"Max rows (1..{MAX_LOG_LIMIT}).")
    p_log.add_argument("--window", metavar="T", default=None, help="Filter by exact recorded at:T wake (epoch seconds or ISO-8601; optional at: prefix).")
    p_log.add_argument("--publish", action="store_true", help="Capture rendered Room answer under --parent [ap:CORE].")
    p_log.add_argument("--parent", metavar="[ap:CORE]", default=None, help="Explicit Workflowy parent for --publish.")
    p_log.add_argument("-v", "--verbose", action="store_true", help="Include full message bodies and metadata.")
    p_log.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_relay = sub.add_parser("relay", help="Relay passed role:inbox items to role:desk or role:primary.")
    p_relay.add_argument("--to", required=True, metavar="desk|primary", help="Destination seat (desk or primary).")
    p_relay.add_argument(
        "--items",
        required=True,
        action="append",
        metavar="M-<a>[,M-<b>...]",
        help="Comma-separated or repeated passed role:inbox message ids.",
    )
    p_relay.add_argument("--file", metavar="PATH", default=None, help="UTF-8 file ('-' for stdin) for relay body.")
    p_relay.add_argument("--key", required=True, metavar="KEY", help="Idempotency key.")
    p_relay.add_argument("--json", action="store_true", help="Emit JSON output.")

    return parser


def _err(msg: str) -> None:
    print(msg, file=sys.stderr)


# @beacon[
#   id=oc-inbox-agent@main,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=Destination 2 CLI entry point for oc.sh inbox_agent (status, beat, show, queue, log, relay): opens Store.reader for read-only verbs and Store.open for relay, rejects cut verbs and --session on beat, wires log --window onto indexed Room.messages(to=..., wake=...), and publishes log --publish strictly through oc_view.WorkflowyHTTP.,
# ]
def main(
    argv: list[str] | None = None,
    *,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    live: bool = True,
    capture: Callable[[str, str, str], str] | None = None,
    config_path: Path | str | None = None,
) -> int:
    """Execute one Destination 2 ``oc.sh inbox_agent`` verb and return its exit code."""
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else EXIT_CLI_REFUSED

    relay_body: str | None = None
    if args.command == "relay" and args.file is not None:
        try:
            relay_body = _read_text_file(args.file, label="--file")
        except ValueError as exc:
            _err(f"ERROR: {exc}")
            return EXIT_CLI_REFUSED

    if args.command == "log":
        if args.publish and not args.parent:
            _err("ERROR: --publish requires an explicit --parent [ap:CORE] handle")
            return EXIT_CLI_REFUSED
        if args.parent and not args.publish:
            _err("ERROR: --parent is only valid with --publish")
            return EXIT_CLI_REFUSED

    owned_store: Store | None = None
    try:
        if store is None:
            owned_store = Store.open() if args.command == "relay" else Store.reader()
            cur_store = owned_store
        else:
            cur_store = store

        if args.command == "status":
            rc, data = status(cur_store, live=live)
            if args.json:
                print(json.dumps(data, sort_keys=True))
            elif data["status"] == "no_holder":
                print(f"{INBOX_SEAT} · no_holder")
            else:
                close_part = (
                    f" · close_requested_at {data['close_requested_at']}"
                    if data["close_requested_at"] is not None
                    else ""
                )
                print(
                    f"holder {data['holder']} · seat_number {data['seat_number']} "
                    f"· engine {data['engine']} · process {data['process']}{close_part}"
                )
            return rc

        if args.command == "beat":
            rc, data = beat(cur_store, env=env)
            if args.json:
                print(json.dumps(data, sort_keys=True))
            else:
                print(f"{data['seat']} · holder {data['holder']} · holds=true")
            return rc

        if args.command == "show":
            rc, data = show(cur_store, args.message_id)
            if args.json:
                print(json.dumps(data, sort_keys=True))
            else:
                print(render_log([data], verbose=True))
            return rc

        if args.command == "queue":
            items = queue(cur_store)
            if args.json:
                print(json.dumps({"seat": INBOX_SEAT, "count": len(items), "items": items}, sort_keys=True))
            else:
                print(render_log(items, verbose=False))
            return EXIT_OK

        if args.command == "log":
            items = log_messages(
                cur_store,
                since=args.since,
                limit=args.limit,
                window=args.window,
                now=now,
            )
            if args.publish:
                try:
                    captured_ap = publish_log(
                        items,
                        parent=args.parent,
                        verbose=bool(args.verbose),
                        config_path=config_path,
                        capture=capture,
                        now=now,
                    )
                except ValueError as exc:
                    _err(f"ERROR: {exc}")
                    return EXIT_CLI_REFUSED
                except (RuntimeError, OSError) as exc:
                    _err(f"REFUSED: publish_failed: {exc}")
                    return EXIT_ATTENTION
                if args.json:
                    print(
                        json.dumps(
                            {
                                "seat": INBOX_SEAT,
                                "count": len(items),
                                "parent": anchor_ids.parse_handle(args.parent.strip()).canonical,
                                "anchor": captured_ap,
                                "items": items,
                            },
                            sort_keys=True,
                        )
                    )
                else:
                    print(f"Published {len(items)} items → {captured_ap}")
                return EXIT_OK

            if args.json:
                print(json.dumps({"seat": INBOX_SEAT, "count": len(items), "items": items}, sort_keys=True))
            else:
                print(render_log(items, verbose=bool(args.verbose)))
            return EXIT_OK

        if args.command == "relay":
            res = relay(
                cur_store,
                to=args.to,
                items=args.items,
                key=args.key,
                body=relay_body,
                env=env,
                now=now,
            )
            if args.json:
                print(json.dumps(res, sort_keys=True))
            else:
                dup = "" if res["created"] else " (existing)"
                roots_s = ", ".join(f"M-{r}" for r in res["roots"])
                print(f"M-{res['relay_message_id']} · relayed [{roots_s}]{dup}")
            return EXIT_OK

        _err(f"ERROR: unsupported command {args.command!r}")
        return EXIT_CLI_REFUSED
    except ValueError as exc:
        _err(f"ERROR: {exc}")
        return EXIT_CLI_REFUSED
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
