#!/usr/bin/env python3
"""oc_card.py — the stop verb (I-7) and the program-card prose / typed Owed CLI (Unit 5 U5-P1 + U5-P2).

Two CLI modes:
1. Stop verb (I-7):
     oc.sh card (--done | --partial | --failed | --halted | --waiting [--until T] | --handoff)
                --covers M-‹n› [--note "…" | --note-file F] [--close] [--db PATH] [--json]
   Resolves caller strictly via I-3, calls engine.state.sessions.stop(...), and runs exactly one
   post-commit consumer per closed pair: oc_seal.finish when seal is set, or I-8 engine stops
   (caller's own last) when seal is null.
2. Card prose / typed Owed:
     oc.sh card "[ap:P]" [--purpose … [--why steered|discovery|backfill] | --result … (--done | --halted)
                [--report "[ap:ID]" | --no-report WHY] | --progress … | --owed none | --owed-item TEXT …
                | --owed-json JSON | --owed-close ID | --seal-request WHY | --pin HANDLE | --card-page "[ap:C]"
                | --sync | --show | --db PATH | --json]
   Writes retained card prose and typed Owed through ProgramCards, reads --show solely from Room,
   pins with --halted loudly through oc_freeze.pin_node (EXIT_PIN_FAILED = 7), and never freezes on --done.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import inspect
import json
import math
import os
import re
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from engine import identity
from engine.identity import IdentityRefused
from engine.room import Room
from engine.state import StateRefused, sessions
from engine.store import Store, StoreError
import oc_freeze
import oc_seal

EXIT_PIN_FAILED = 7

ALLOWED_PURPOSE_WHYS: tuple[str, ...] = ("steered", "discovery", "backfill")
STOP_KINDS: tuple[str, ...] = ("done", "partial", "failed", "halted", "waiting", "handoff")
_OWED_FIELDS: tuple[str, ...] = (
    "owed_id",
    "action_kind",
    "text",
    "state",
    "owners",
    "urgency",
    "source_ref",
    "version",
)

_BRACKETED_AP_RE = re.compile(r"^\[ap:([A-Z0-9]{3,16})\]$")
_COVERS_RE = re.compile(r"^(?:M-)?([1-9][0-9]*)$")
_STOP_ONLY_FLAGS: frozenset[str] = frozenset({
    "--covers",
    "--partial",
    "--failed",
    "--waiting",
    "--handoff",
    "--close",
    "--note",
    "--note-file",
    "--until",
})
_STOP_ONLY_PREFIXES: tuple[str, ...] = ("--covers=", "--note=", "--note-file=", "--until=")

clock: Callable[[], float] = time.time


def _parse_program(raw: Any) -> str:
    if not isinstance(raw, str) or _BRACKETED_AP_RE.fullmatch(raw.strip()) is None:
        raise ValueError(f'invalid_argument: program must be one bracketed [ap:CORE] handle (got {raw!r})')
    return raw.strip()


def _parse_covers(raw: Any) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return raw
    if isinstance(raw, str):
        match = _COVERS_RE.fullmatch(raw.strip())
        if match is not None:
            return int(match.group(1))
    raise ValueError(f"invalid_argument: --covers must be M-<n> or a positive integer (got {raw!r})")


def _parse_until(value: Any) -> float:
    """Parse --until for --waiting as UTC ISO-8601 or finite epoch seconds strictly later than now."""
    stamp: float | None = None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        cand = float(value)
        if math.isfinite(cand):
            stamp = cand
    elif isinstance(value, str):
        text = value.strip()
        if text:
            try:
                numeric = float(text)
            except ValueError:
                numeric = None
            if numeric is not None:
                if math.isfinite(numeric):
                    stamp = numeric
            else:
                iso = text[:-1] + "+00:00" if text[-1:] in "Zz" else text
                try:
                    moment = datetime.fromisoformat(iso)
                except ValueError:
                    moment = None
                if moment is not None and moment.tzinfo is not None:
                    stamp = moment.timestamp()
    if stamp is None:
        raise ValueError(
            f"invalid_argument: --until must be UTC ISO-8601 (…Z or explicit offset) or finite epoch seconds (got {value!r})"
        )
    if stamp <= float(clock()):
        raise ValueError("invalid_argument: --until must be strictly later than now")
    return stamp


def _check_caller_and_hold(
    store: Any,
    caller: str,
    env: Mapping[str, Any] | None,
    *,
    program: str | None = None,
    desk_run_owed_close_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Attest caller via I-3 check_caller (delegating write-authority preflight to CardsStore.check_write_authority)."""
    if program is not None:
        from engine.prog.cards import CardsStore

        return CardsStore.check_write_authority(
            store,
            program,
            caller=caller,
            env=env,
            desk_run_owed_close_ids=desk_run_owed_close_ids,
        )
    with store.read_snapshot() as snap:
        return sessions.check_caller(sessions._SnapshotTx(snap), caller, env)


# ----------------------------------------------------------------------------- pure Owed parser & birth helpers


# @beacon[
#   id=oc-card@owed_arguments,
#   slice_labels=opc-cards-reports,opc-basic,
#   kind=ast,
#   comment=Pure CLI argument parser for typed Owed flags (--owed-item with --owed-owners/--owed-kind/--owed-urgency, --owed-json, --owed none, and --owed-close); allocates one stable owed_id per new item and performs zero store or Workflowy I/O.,
# ]
def owed_arguments(args: argparse.Namespace):
    """Return ``(owed, owed_close)``: None preserves, [] clears, or typed Owed records."""
    from actors_vocab import normalize_owed_owners
    from engine.prog.cards import OWED_ACTION_KINDS, OWED_STATES, OWED_URGENCIES

    def owners_of(value):
        if isinstance(value, str):
            value = value.split(",")
        try:
            return list(normalize_owed_owners(value))
        except ValueError as error:
            raise ValueError(f"Owed owners: {error}") from None

    def choice(value, field, allowed):
        if not isinstance(value, str) or value not in allowed:
            raise ValueError(f"Owed {field} is one of {', '.join(allowed)}, not {value!r}")
        return value

    default_owners = owners_of(args.owed_owners)
    default_kind = choice(args.owed_kind, "kind", OWED_ACTION_KINDS)
    default_urgency = choice(args.owed_urgency, "urgency", OWED_URGENCIES)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(raw):
        if not isinstance(raw, dict):
            raise ValueError("--owed-json holds Owed item objects, not prose lines")
        unknown = sorted(set(raw) - set(_OWED_FIELDS))
        if unknown:
            raise ValueError(f"an Owed item has no {unknown[0]!r} field; it takes {', '.join(_OWED_FIELDS)}")
        body = raw.get("text")
        if not isinstance(body, str) or not body.strip():
            raise ValueError("an Owed item needs its text")
        ident = raw.get("owed_id")
        if ident is None:
            ident = uuid.uuid4().hex
        if not isinstance(ident, str) or not ident.strip():
            raise ValueError("an Owed item's owed_id is non-empty text")
        ident = ident.strip()
        if ident in seen:
            raise ValueError(f"duplicate Owed id in this call: {ident}")
        seen.add(ident)
        item: dict[str, Any] = {
            "owed_id": ident,
            "action_kind": choice(raw.get("action_kind", default_kind), "action_kind", OWED_ACTION_KINDS),
            "text": " ".join(body.split()),
            "state": choice(raw.get("state", "open"), "state", OWED_STATES),
            "owners": owners_of(raw.get("owners", default_owners)),
            "urgency": choice(raw.get("urgency", default_urgency), "urgency", OWED_URGENCIES),
        }
        if raw.get("source_ref") is not None:
            source = raw["source_ref"]
            if not isinstance(source, str) or not source.strip():
                raise ValueError("an Owed item's source_ref is non-empty text or null")
            item["source_ref"] = source.strip()
        if raw.get("version") is not None:
            version = raw["version"]
            if isinstance(version, bool) or not isinstance(version, int) or version < 1:
                raise ValueError("an Owed item's version is a positive integer")
            item["version"] = version
        items.append(item)

    for text in args.owed_item or ():
        add({"text": text})
    if args.owed_json is not None:
        try:
            payload = json.loads(args.owed_json)
        except json.JSONDecodeError as error:
            raise ValueError(f"--owed-json is not JSON ({error})") from None
        if isinstance(payload, dict):
            payload = [payload]
        if not isinstance(payload, list):
            raise ValueError("--owed-json is a JSON array of Owed items, or one item object")
        for raw in payload:
            add(raw)

    cleared = args.owed is not None
    for value in args.owed or ():
        if str(value).strip().lower() != "none":
            raise ValueError(
                "--owed takes only 'none' to clear Owed; write an item with --owed-item TEXT "
                "(owners from --owed-owners) or a structured --owed-json item"
            )
    closes = [str(value).strip() for value in (args.owed_close or ())]
    if any(not ident for ident in closes):
        raise ValueError("--owed-close takes the Owed id to close")
    if len(set(closes)) != len(closes):
        raise ValueError("--owed-close names the same Owed id twice")
    if cleared and (items or closes):
        raise ValueError(
            "--owed none clears Owed and cannot be combined with --owed-item, --owed-json or --owed-close"
        )
    if cleared:
        return [], None
    supplied = args.owed_item is not None or args.owed_json is not None
    return (items if supplied else None), (closes or None)


def validate_birth(purpose: str | None, owed: Any = None, *, by: str) -> dict[str, Any]:
    """Validate birth card arguments with a required I-3 caller; never defaults caller."""
    if not isinstance(by, str) or not by.strip():
        raise ValueError("by is required (I-3 caller)")
    if purpose is None:
        raise ValueError("--purpose is required at program birth")
    from program_cards import replace_parts

    return replace_parts({}, by=by.strip(), at=float(clock()), purpose=purpose, owed=owed)


async def write_birth(
    wf: Any,
    root: str,
    *,
    purpose: str,
    owed: Any = None,
    by: str,
    cards: Any = None,
) -> Any:
    """Write a program's birth card through ProgramCards.write with required I-3 caller and zero swallows."""
    if not isinstance(by, str) or not by.strip():
        raise ValueError("by is required (I-3 caller)")
    if purpose is None:
        raise ValueError("--purpose is required at program birth")
    writer = cards
    if writer is None:
        from program_cards import ProgramCards

        writer = ProgramCards()
    return await writer.write(wf, root, by=by.strip(), purpose=purpose, owed=owed)


# ----------------------------------------------------------------------------- stop verb (I-7)

STOP_ROLE_HELP = (
    "A program lead uses --waiting to cover an input while the program continues, and --done only when the "
    "whole program is finished. A lead's --done writes programs.stance='done' and emits stop-done to role:inbox "
    "even without --close. It auto-seals an open, unpaused quick program with no Keep mark. "
    "Non-lead workers retain ordinary --done input coverage and their normal --close."
)


def stop_parser() -> argparse.ArgumentParser:
    from oc_common import prose_flag

    p = argparse.ArgumentParser(
        prog="oc.sh card",
        description="Declare a session stop covering M-<n> (I-7). " + STOP_ROLE_HELP,
    )
    kind_group = p.add_mutually_exclusive_group(required=True)
    for kind in STOP_KINDS:
        kind_group.add_argument(
            f"--{kind}", dest="stop_kind", action="store_const", const=kind,
            help={
                "done": "program lead: finish the whole program; non-lead worker: finish the handled input",
                "waiting": "cover the input while the program continues",
            }.get(kind),
        )
    p.add_argument(
        "--covers", required=True, metavar="M-N",
        help="delivered input covered (e.g. M-42); coverage alone is not program completion: a continuing lead uses --waiting",
    )
    p.add_argument(
        "--until",
        help=(
            "with --waiting: program stance timestamp only (UTC ISO-8601 instant or finite epoch seconds later "
            "than now); does not set your supervision check-in promise (run `oc.sh checkin --until T` before "
            "this covering stop for an intended check-in time)"
        ),
    )
    prose_flag(p, "--note", help="current last-stop explanation on sessions.stop_note for every session; also programs.stance_note for leads")
    p.add_argument("--close", action="store_true", help="request this session's own close in the same transaction")
    p.add_argument("--db", help="explicit engine store path")
    p.add_argument("--json", action="store_true", help="print one JSON object on stdout")
    return p


# @beacon[
#   id=oc-card@run_stop,
#   slice_labels=opc-session-lifecycle,opc-program-core,
#   kind=ast,
#   comment=Execute genuine covering stops and pass each closed member's original Core receipt to its one post-commit consumer. Quick seal keeps its own cohort; exact self-close returns deferred or OpenCode no abort so final native prose is not synchronously cut off. When Core changed nothing, the text line names the stop Room still records instead of echoing the request.,
# ]
async def run_stop(
    args: argparse.Namespace,
    *,
    store: Any = None,
    db_path: str | os.PathLike[str] | None = None,
    env: Mapping[str, Any] | None = None,
    wf: Any = None,
    stop_fn: Callable[..., dict[str, Any]] | None = None,
    finish_fn: Callable[..., Any] | None = None,
    engine_stop: Callable[[str, int | None], Any] | None = None,
    room: Any = None,
) -> int:
    """Execute I-7 and carry original stop receipts without signalling the current own turn."""
    kind = getattr(args, "stop_kind", None)
    if kind not in STOP_KINDS:
        raise ValueError(f"invalid_argument: stop kind must be one of {', '.join(STOP_KINDS)} (got {kind!r})")
    covers_id = _parse_covers(getattr(args, "covers", None))
    until_raw = getattr(args, "until", None)
    if until_raw is not None and kind != "waiting":
        raise ValueError("invalid_argument: --until is allowed only with --waiting")
    until_ts = _parse_until(until_raw) if until_raw is not None else None
    note = getattr(args, "note", None)
    close_flag = bool(getattr(args, "close", False))
    as_json = bool(getattr(args, "json", False))

    try:
        caller = identity.session_identity(env)
    except IdentityRefused as err:
        _emit_stop_error(err.code, err.message, as_json=as_json)
        return 1

    target_db = db_path if db_path is not None else getattr(args, "db", None)
    owned = store is None
    active_store = Store.open(target_db) if owned else store
    active_stop = sessions.stop if stop_fn is None else stop_fn
    try:
        try:
            res = active_stop(
                active_store,
                caller=caller,
                covers=covers_id,
                kind=kind,
                stance_note=note,
                stance_until=until_ts,
                close=close_flag,
                env=env,
            )
        except (IdentityRefused, StateRefused) as err:
            msg = err.message
            details = getattr(err, "details", {}) or {}
            if err.code == "waiting_mail_pending":
                if "--waiting --covers" not in msg:
                    msg = (
                        f"{msg}; run `oc.sh card --waiting --covers M-{covers_id}` "
                        "(without --close) and end this turn before closing"
                    )
            elif details.get("state") == "not known" or "not known" in msg:
                msg = f"{msg} — leave your Result and end your turn."
            _emit_stop_error(err.code, msg, as_json=as_json, details=details)
            return 1

        # Locked packet-u5e I-7 stop return shape (CQ-U5-2): no presence check, no default, no shim.
        covered_seq = res["covered_seq"]
        changed = res["changed"]
        closes = res["closes"]
        seal_answer = res["seal"]

        recorded_kind = kind
        if not changed:
            stored = (room if room is not None else Room.over(active_store)).session(caller, live=False)
            if not stored.get("ok"):
                raise RuntimeError(f"could not read caller {caller}'s recorded stop from Room: {stored}")
            recorded_kind = stored["data"]["stop_kind"]

        warnings: list[str] = []
        if seal_answer is not None:
            active_room = room if room is not None else Room.over(active_store)
            sess_res = active_room.session(caller, live=False)
            if not sess_res.get("ok") or not sess_res["data"].get("program"):
                raise RuntimeError(
                    f"sealed quick stop could not read caller {caller}'s program from Room: {sess_res}"
                )
            prog_id = sess_res["data"]["program"]
            active_finish = oc_seal.finish if finish_fn is None else finish_fn
            outcome = active_finish(
                seal_answer,
                program=prog_id,
                caller=caller,
                wf=wf,
                store=active_store,
                room=active_room,
                engine_stop=engine_stop,
            )
            if inspect.isawaitable(outcome):
                outcome = await outcome
            warnings = list(outcome or ())
        elif closes:
            oc_seal.stop_cohort(
                active_store, closes, caller=caller, engine_stop=engine_stop, room=room,
                stop_receipts=res.get("stop_receipts", ()),
            )
    finally:
        if owned:
            active_store.close()

    payload = {
        "ok": True,
        "caller": caller,
        "covers": covers_id,
        "kind": kind,
        "covered_seq": covered_seq,
        "changed": changed,
        "closes": closes,
        "seal": seal_answer,
        "stop_receipts": (
            seal_answer.get("stop_receipts", []) if seal_answer is not None
            else res.get("stop_receipts", [])
        ),
        "warnings": warnings,
    }
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
    elif changed:
        print(f"stop · {caller} · --{kind} · covers M-{covers_id} · seq {covered_seq}")
    else:
        line = (
            f"stop · {caller} · nothing changed: seq {covered_seq} is already covered, "
            f"recorded as --{recorded_kind} (asked: --{kind} for M-{covers_id})"
        )
        if recorded_kind == "waiting" and kind != "waiting":
            line += " · to record it, cover the newest message delivered to you"
        print(line)
    return 0


def _emit_stop_error(
    code: str,
    message: str,
    *,
    as_json: bool,
    details: Mapping[str, Any] | None = None,
) -> None:
    if as_json:
        err_obj: dict[str, Any] = {"code": code, "message": message}
        if details:
            err_obj["details"] = dict(details)
        print(json.dumps({"ok": False, "error": err_obj}, ensure_ascii=False))
    else:
        print(f"card: {code}: {message}", file=sys.stderr)
        if code == "waiting_mail_pending" and details:
            detail_parts: list[str] = []
            uncovered_ids = details.get("uncovered_message_ids") or ()
            waiting_ids = details.get("waiting_message_ids") or ()
            msg_ids = details.get("message_ids") or ()
            if uncovered_ids:
                detail_parts.append("uncovered=" + ",".join(f"M-{mid}" for mid in uncovered_ids))
            if waiting_ids:
                detail_parts.append("waiting=" + ",".join(f"M-{mid}" for mid in waiting_ids))
            if not detail_parts and msg_ids:
                detail_parts.append("messages=" + ",".join(f"M-{mid}" for mid in msg_ids))
            kinds = details.get("kinds") or ()
            if kinds:
                detail_parts.append("kinds=" + ",".join(str(k) for k in kinds))
            addrs = details.get("addresses") or ()
            if addrs:
                detail_parts.append("addresses=" + ",".join(str(a) for a in addrs))
            if detail_parts:
                print(f"card: waiting_mail_pending details: {' · '.join(detail_parts)}", file=sys.stderr)


# ----------------------------------------------------------------------------- card text / typed Owed mode


def parser() -> argparse.ArgumentParser:
    from engine.prog.cards import OWED_ACTION_KINDS, OWED_URGENCIES
    from oc_common import prose_flag

    p = argparse.ArgumentParser(
        prog="oc.sh card",
        description=(
            "Write or read a program's card prose and typed Owed items. "
            "With no program handle, `oc.sh card` is instead every session's covering stop: "
            "oc.sh card (--done | --partial | --failed | --halted | --waiting [--until T] | --handoff) "
            "--covers M-<n> [--note …] [--close]; it marks your inputs through M-<n> handled, so they are "
            "never carried to your successor (`oc.sh card --covers M-1 --help` shows its options). "
            + STOP_ROLE_HELP
        ),
    )
    p.add_argument("program", help='bracketed program handle, e.g. "[ap:Y3DWY2]"')
    part = p.add_mutually_exclusive_group()
    prose_flag(p, "--purpose", group=part, help="what the program is for and why Dan wants it")
    prose_flag(p, "--result", group=part, help="what came out and what it means for Dan")
    prose_flag(p, "--progress", help="rough progress line")
    prose_flag(p, "--owed", action="append", help="only 'none' (clears Owed)")
    prose_flag(p, "--seal-request", metavar="WHY", help="passive seal-request prose line, or none to withdraw")
    prose_flag(p, "--owed-item", action="append", metavar="TEXT", help="repeatable typed Owed item text")
    prose_flag(p, "--owed-json", metavar="JSON", help="structured Owed JSON array or object")
    p.add_argument("--owed-owners", metavar="dan,manager", default="dan", help="comma-separated Owed owners")
    p.add_argument("--owed-kind", choices=OWED_ACTION_KINDS, default="action", help="action kind for new Owed items")
    p.add_argument("--owed-urgency", choices=OWED_URGENCIES, default="batch", help="urgency for new Owed items")
    p.add_argument("--owed-close", action="append", metavar="ID", help="repeatable: close that Owed item")
    report = p.add_mutually_exclusive_group()
    report.add_argument("--report", metavar='"[ap:ID]"', help="with --result: this stop's HTML report handle")
    prose_flag(p, "--no-report", group=report, metavar="WHY", help="with --result: why this stop has no HTML report")
    state = p.add_mutually_exclusive_group()
    state.add_argument("--done", dest="state", action="store_const", const="done")
    state.add_argument("--halted", dest="state", action="store_const", const="halted")
    p.add_argument("--pin", action="append", metavar="HANDLE", help="with --halted, repeatable: loud pin via oc_freeze")
    prose_flag(p, "--why", default=None, help="Purpose revision reason: steered | discovery | backfill")
    p.add_argument("--card-page", metavar='"[ap:C]"', help="record an existing card page handle once")
    p.add_argument("--sync", action="store_true", help="refresh the card page from Room without writing card prose")
    p.add_argument("--show", action="store_true", help="read and print the card from Room")
    p.add_argument("--db", help="explicit engine store path")
    p.add_argument("--json", action="store_true", help="print JSON on stdout")
    return p


def _card_show_header(card: Any, prog_id: str) -> str:
    """Format the --show header honestly without inventing a title or program lifecycle."""
    title = card.get("title") if isinstance(card, Mapping) else None
    if title:
        return f"📇 Card · {title} · {prog_id}"
    if isinstance(card, Mapping) and card.get("program_row_present") is False:
        return f"📇 Card · {prog_id} (no current program row)"
    return f"📇 Card · {prog_id}"


# @beacon[
#   id=oc-card@run,
#   slice_labels=opc-basic,opc-cards-reports,
#   kind=ast,
#   comment=Card prose and typed Owed executor: enforces strict --why (steered|discovery|backfill, default None), explicit --done/--halted on --result, unifies --show and post---sync/--card-page --show onto ProgramCards(store=active_store).load (rendering historical cards cleanly with '(no current program row)' when program_row_present is False without inventing a title or lifecycle), delegates write-authority preflight to CardsStore.check_write_authority and threads env into ProgramCards.set_card_page/write/sync, loud --pin through oc_freeze.pin_node returning EXIT_PIN_FAILED=7 after card commit, and zero freezing on --done.,
# ]
async def run(
    args: argparse.Namespace,
    *,
    store: Any = None,
    db_path: str | os.PathLike[str] | None = None,
    env: Mapping[str, Any] | None = None,
    wf: Any = None,
    cards_factory: Callable[[], Any] | None = None,
    pin_fn: Callable[..., Any] | None = None,
) -> int:
    """Execute card prose / typed Owed / --sync / --card-page / --show."""
    prog_id = _parse_program(args.program)
    owed, owed_close = owed_arguments(args)

    why = getattr(args, "why", None)
    if why is not None:
        if args.purpose is None:
            raise ValueError("invalid_argument: --why accompanies --purpose")
        if why not in ALLOWED_PURPOSE_WHYS:
            raise ValueError(
                f"invalid_argument: --why must be one of {', '.join(ALLOWED_PURPOSE_WHYS)}, got {why!r}"
            )

    if args.result is not None and args.state not in ("done", "halted"):
        raise ValueError("invalid_argument: --result requires explicit --done or --halted")
    if args.state is not None and args.result is None:
        raise ValueError("invalid_argument: --done/--halted accompanies --result")
    if (args.report is not None or args.no_report is not None) and args.result is None:
        raise ValueError("invalid_argument: --report and --no-report accompany --result")
    if args.pin and args.state != "halted":
        raise ValueError("invalid_argument: --pin accompanies --halted")

    card_page = getattr(args, "card_page", None)
    if card_page is not None:
        if not isinstance(card_page, str) or _BRACKETED_AP_RE.fullmatch(card_page.strip()) is None:
            raise ValueError(f"invalid_argument: --card-page must be one bracketed [ap:CORE] handle (got {card_page!r})")
        card_page = card_page.strip()

    writing = (
        any(
            value is not None
            for value in (
                args.purpose,
                args.progress,
                args.result,
                args.owed,
                args.owed_item,
                args.owed_json,
                args.seal_request,
            )
        )
        or owed_close is not None
    )
    syncing = bool(getattr(args, "sync", False))
    setting_page = card_page is not None

    target_db = db_path if db_path is not None else getattr(args, "db", None)
    owned = store is None

    if not writing and not syncing and not setting_page:
        from program_cards import ProgramCards, render_note

        active_store = Store.reader(target_db) if owned else store
        try:
            cards = cards_factory() if cards_factory is not None else ProgramCards(store=active_store)
            card = cards.load(prog_id)
        finally:
            if owned:
                active_store.close()
        if card is None:
            print(f"card: not_found: No card for {prog_id}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(card, ensure_ascii=False, indent=2))
        else:
            print(f"{_card_show_header(card, prog_id)}\n\n{render_note(card)}")
        return 0

    caller = identity.session_identity(env)
    active_store = Store.open(target_db) if owned else store
    try:
        is_owed_close_only = (
            writing
            and not setting_page
            and owed_close is not None
            and bool(owed_close)
            and all(
                value is None
                for value in (
                    args.purpose,
                    args.progress,
                    args.result,
                    args.owed,
                    args.owed_item,
                    args.owed_json,
                    args.seal_request,
                )
            )
        )
        desk_run_owed_close_ids = (
            [item["owed_id"] if isinstance(item, Mapping) else str(item) for item in owed_close]
            if is_owed_close_only
            else None
        )
        _check_caller_and_hold(
            active_store,
            caller,
            env,
            program=prog_id if (writing or setting_page) else None,
            desk_run_owed_close_ids=desk_run_owed_close_ids,
        )

        if cards_factory is not None:
            cards = cards_factory()
        else:
            from program_cards import ProgramCards

            cards = ProgramCards(store=active_store)

        async def _execute(active_wf: Any) -> tuple[Any, list[tuple[str, str]]]:
            card_out: Any = None
            pin_failures: list[tuple[str, str]] = []
            if setting_page:
                res = cards.set_card_page(prog_id, card_page, caller=caller, env=env)
                if inspect.isawaitable(res):
                    res = await res
                card_out = res
            if writing:
                card_out = await cards.write(
                    active_wf,
                    prog_id,
                    by=caller,
                    env=env,
                    purpose=args.purpose,
                    progress=args.progress,
                    result=args.result,
                    owed=owed,
                    owed_close=owed_close,
                    state=args.state,
                    why=why,
                    report=args.report,
                    no_report=args.no_report,
                    seal_request=args.seal_request,
                )
                if args.pin:
                    active_pin = oc_freeze.pin_node if pin_fn is None else pin_fn
                    for handle in args.pin:
                        try:
                            await active_pin(
                                active_wf,
                                handle,
                                actor=caller,
                                reason="halted: written when the program resumes",
                            )
                        except (oc_freeze.FreezeRefused, oc_freeze.FreezeUnavailable, OSError, RuntimeError, ValueError) as err:
                            pin_failures.append((handle, str(err)))
            elif syncing:
                card_out = await cards.sync(active_wf, prog_id, caller=caller, env=env)
            return card_out, pin_failures

        if wf is not None or (setting_page and not writing and not syncing):
            card, pin_failures = await _execute(wf)
        else:
            from oc_common import WorkflowyHTTP

            async with WorkflowyHTTP() as live_wf:
                card, pin_failures = await _execute(live_wf)

        if pin_failures:
            failed_summary = "; ".join(f"{h}: {msg}" for h, msg in pin_failures)
            if args.json:
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "card": card,
                            "pin_failed": [{"handle": h, "error": msg} for h, msg in pin_failures],
                        },
                        ensure_ascii=False,
                    )
                )
            else:
                print(f"card: pin failed ({failed_summary}); committed card stands", file=sys.stderr)
            return EXIT_PIN_FAILED

        if card is None:
            print(f"No card for {prog_id}; write --purpose to create it.", file=sys.stderr)
            return 1

        if isinstance(card, str):
            page_handle = card
            if args.show:
                display = cards.load(prog_id)
                if display is None:
                    print(f"card: not_found: No card for {prog_id}", file=sys.stderr)
                    return 1
                if args.json:
                    print(json.dumps(display, ensure_ascii=False, indent=2))
                else:
                    from program_cards import render_note

                    print(f"{_card_show_header(display, prog_id)}\n\n{render_note(display)}")
            elif args.json:
                print(json.dumps({"program": prog_id, "card_ap": page_handle}, ensure_ascii=False, indent=2))
            else:
                verb = "synced" if syncing else "page recorded"
                print(f"📇 Card {verb} · {prog_id} · {page_handle}")
            return 0

        if args.json:
            print(json.dumps(card, ensure_ascii=False, indent=2))
        elif args.show:
            from program_cards import render_note

            print(f"{_card_show_header(card, prog_id)}\n\n{render_note(card)}")
        else:
            label = (card.get("title") if isinstance(card, Mapping) else None) or prog_id
            print(f"📇 Card updated · {prog_id} · {label}")
        return 0
    finally:
        if owned:
            active_store.close()


def _is_stop_invocation(argv: Sequence[str]) -> bool:
    """True when argv targets the I-7 stop verb rather than card prose/typed Owed mode."""
    has_positional = False
    skip_next = False
    for token in argv:
        if skip_next:
            skip_next = False
            continue
        if token == "--":
            break
        if token in _STOP_ONLY_FLAGS or token.startswith(_STOP_ONLY_PREFIXES):
            return True
        if token in ("--db", "--purpose", "--purpose-file", "--result", "--result-file", "--progress",
                     "--progress-file", "--owed", "--owed-file", "--seal-request", "--seal-request-file",
                     "--owed-item", "--owed-item-file", "--owed-json", "--owed-json-file", "--owed-owners",
                     "--owed-kind", "--owed-urgency", "--owed-close", "--report", "--no-report",
                     "--no-report-file", "--pin", "--why", "--why-file", "--card-page"):
            skip_next = True
            continue
        if not token.startswith("-"):
            has_positional = True
    if not has_positional and any(token in ("--done", "--halted") for token in argv):
        return True
    return False


# @beacon[
#   id=oc-card@main,
#   slice_labels=opc-basic,opc-cards-reports,opc-program-core,
#   kind=ast,
#   comment=CLI entry dispatching oc.sh card between I-7 stops and card prose/typed Owed mode; help distinguishes a continuing lead's waiting coverage from whole-program done (stance and inbox notice, with conditional quick auto-seal), preserving ordinary non-lead done closes and one post-commit consumer per closed pair. Loud pin failures remain EXIT_PIN_FAILED=7; retired wait, --running, and --by are rejected.,
# ]
def main(
    argv: Sequence[str] | None = None,
    *,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
    wf: Any = None,
) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    try:
        if _is_stop_invocation(args_list):
            args = stop_parser().parse_args(args_list)
            return asyncio.run(run_stop(args, store=store, env=env, wf=wf))
        args = parser().parse_args(args_list)
        return asyncio.run(run(args, store=store, env=env, wf=wf))
    except (IdentityRefused, StateRefused) as err:
        print(f"card: {err.code}: {err.message}", file=sys.stderr)
        return 1
    except (ValueError, StoreError) as err:
        print(f"card: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
