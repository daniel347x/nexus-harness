#!/usr/bin/env python3
"""oc_pause.py — set, clear, or inspect a program's pause in engine.sqlite3 (Unit 5 U5-P3, I-11).

Writes programs(paused_until, pause_why, pause_ref) strictly through engine.state.programs.set_pause
with program-row existence as the sole precondition. Reads --status solely through Room.program(P).
After a committed pause mutation, refreshes the program's card page through ProgramCards.sync as a
non-fatal named warning; never reads or writes a program root note.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
from datetime import datetime, timezone
import inspect
import json
import math
import os
import re
import sys
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from engine import identity
from engine.identity import IdentityRefused
from engine.room import Room
from engine.state import StateRefused, programs, sessions
from engine.store import Store, StoreError
import oc_seal

Refusal = oc_seal.Refusal

_BRACKETED_AP_RE = re.compile(r"^\[ap:([A-Z0-9]{3,16})\]$")

EXITS: dict[str, int] = {
    "usage": 2,
    "invalid_argument": 2,
    "not_found": 3,
    "no_identity": 3,
    "several_identities": 3,
    "not_attested": 3,
    "no_authority": 3,
    "act_not_listed": 3,
    "no_session_row": 3,
    "close_requested": 3,
    "stale_generation": 3,
    "binding_mismatch": 3,
    "identity_mismatch": 3,
    "unknown_coverage": 4,
    "store_error": 4,
    "transient": 4,
    "account": 4,
    "uncertain": 5,
}

USAGE = (
    'oc.sh pause "[ap:P]" (--until T | --forever) [--why "…" | --why-file F] [--ref "[ap:…]"] [--db PATH] [--json] [--dry-run]\n'
    '       oc.sh pause "[ap:P]" --clear [--db PATH] [--json] [--dry-run]\n'
    '       oc.sh pause "[ap:P]" --status [--db PATH] [--json]'
)

clock: Callable[[], float] = time.time


class PauseReply(oc_seal.Reply):
    """Seal reply envelope carrying the program's pause projection and pause exit codes."""

    def __init__(self, action: str, core: str, via: str | None, as_json: bool, out=None) -> None:
        super().__init__(action, core, via or "", as_json, out)
        self.data["pause"] = None

    def code(self) -> int:
        if self.data["ok"]:
            return 0
        cls = (self.data["refusal"] or {}).get("class")
        return EXITS.get(cls, 4)


class _SnapshotCursor:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None


class _SnapshotTx:
    def __init__(self, snap: Any) -> None:
        self._snap = snap

    def execute(self, sql: str, args: Sequence[Any] = ()) -> _SnapshotCursor:
        return _SnapshotCursor(list(self._snap.read(sql, args)))


def _parse_program(raw: Any) -> tuple[str, str]:
    if not isinstance(raw, str):
        raise Refusal("usage", f'give one bracketed program handle, e.g. "[ap:Y3DWY2]" (got {raw!r})')
    match = _BRACKETED_AP_RE.fullmatch(raw.strip())
    if match is None:
        raise Refusal("usage", f'give one bracketed program handle, e.g. "[ap:Y3DWY2]" (got {raw!r})')
    core = match.group(1)
    return f"[ap:{core}]", core


def _parse_until(value: Any) -> str:
    """Parse --until as UTC ISO-8601 (Z or explicit offset) or finite epoch seconds strictly after now."""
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
        raise Refusal(
            "invalid_argument",
            f"--until must be a UTC ISO-8601 instant (…Z or explicit offset) or finite epoch seconds (got {value!r})",
        )
    if stamp <= float(clock()):
        raise Refusal("invalid_argument", "--until must be strictly later than now")
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace("+00:00", "Z")


def _resolve_caller(env: Mapping[str, Any] | None) -> tuple[str, bool]:
    """Return (caller_id, attested_actor): session identity first, else attested app/system unit."""
    try:
        sid = identity.session_identity(env)
        return sid, False
    except IdentityRefused as err:
        if err.code == "several_identities":
            raise Refusal(err.code, err.message) from None
    try:
        kind, bare_unit = identity.attested_unit(environ=env)
    except IdentityRefused as err:
        raise Refusal("no_identity", f"no session identity and not an attested unit ({err.message})") from None
    return f"{kind}:{bare_unit}", True


def _check_caller_readonly(
    store: Any,
    actor_id: str,
    attested_actor: bool,
    env: Mapping[str, Any] | None,
) -> None:
    if attested_actor:
        try:
            kind, bare_unit = identity.attested_unit(environ=env)
            actors = identity.load_non_session_actors()
        except IdentityRefused as err:
            raise Refusal(err.code, err.message) from None
        if kind != "app":
            raise Refusal("no_authority", f"only an attested app unit may pause, got {kind}:{bare_unit}")
        row = actors.get(f"{bare_unit}.service")
        if row is None or "pause" not in row["acts"]:
            raise Refusal("act_not_listed", f"app:{bare_unit} does not list act 'pause'")
        return
    try:
        with store.read_snapshot() as snap:
            sessions.check_caller(_SnapshotTx(snap), actor_id, env)
    except StateRefused as err:
        raise Refusal(err.code, err.message) from None


def _pause_projection(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "paused_until": row.get("paused_until"),
        "pause_why": row.get("pause_why"),
        "pause_ref": row.get("pause_ref"),
        "shows": row.get("shows"),
    }


def pause_words(pause: Mapping[str, Any]) -> str:
    """Format one concise line for a program's pause state."""
    until = pause.get("paused_until")
    why = pause.get("pause_why") or "not recorded"
    ref = pause.get("pause_ref") or "not recorded"
    shows = pause.get("shows") or "not recorded"
    if until is None:
        return f"not paused · shows {shows}"
    return f"paused until {until} · why: {why} · ref: {ref} · shows {shows}"


def check_args(args: argparse.Namespace) -> None:
    """Validate and normalize pause CLI arguments; raises Refusal on invalid usage."""
    prog_id, core = _parse_program(getattr(args, "program", None))
    args.program_id = prog_id
    args.core = core

    until_raw = getattr(args, "until", None)
    forever = bool(getattr(args, "forever", False))
    clear = bool(getattr(args, "clear", False))
    status = bool(getattr(args, "status", False))
    chosen = sum(bool(flag) for flag in (until_raw is not None, forever, clear, status))
    if chosen != 1:
        raise Refusal("usage", "specify exactly one of --until T, --forever, --clear, or --status")

    why = getattr(args, "why", None)
    ref = getattr(args, "ref", None)
    dry_run = bool(getattr(args, "dry_run", False))

    if status:
        extras = [
            name
            for name, present in (("--why", why is not None), ("--ref", ref is not None), ("--dry-run", dry_run))
            if present
        ]
        if extras:
            raise Refusal("usage", f"--status is read-only and does not take {', '.join(extras)}")
        return

    if clear:
        extras = [name for name, present in (("--why", why is not None), ("--ref", ref is not None)) if present]
        if extras:
            raise Refusal("usage", f"--clear takes neither --why nor --ref (got {', '.join(extras)})")
        return

    if until_raw is not None:
        args.until = _parse_until(until_raw)
    if why is not None:
        args.why = " ".join(str(why).split()) or None
    if ref is not None:
        if not isinstance(ref, str) or _BRACKETED_AP_RE.fullmatch(ref.strip()) is None:
            raise Refusal("invalid_argument", f'--ref must be one bracketed [ap:CORE] handle (got {ref!r})')
        args.ref = ref.strip()


async def _default_cards_sync(wf: Any, prog_id: str, *, caller: str, store: Any = None) -> Any:
    """Post-commit card-page sync through ProgramCards(store=store).sync (lazy import per [ap:4YELP4])."""
    from program_cards import ProgramCards

    cards = ProgramCards(store=store)
    if wf is None:
        async with oc_seal.client() as live_wf:
            return await cards.sync(live_wf, prog_id, caller=caller)
    return await cards.sync(wf, prog_id, caller=caller)


# @beacon[
#   id=oc_pause@show_status,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Read-only pause status strictly from Room.program(P) (paused_until, pause_why, pause_ref, shows); fails loudly by name on not_found or unknown_coverage with zero Workflowy I/O.,
# ]
def show_status(
    args: argparse.Namespace,
    reply: PauseReply,
    *,
    store: Any = None,
    db_path: str | os.PathLike[str] | None = None,
) -> int:
    """Read-only --status strictly from Room.program(P)."""
    prog_id = args.program_id
    target_db = db_path if db_path is not None else getattr(args, "db", None)
    owned = store is None
    try:
        reader = Store.reader(target_db) if owned else store
    except StoreError as err:
        raise Refusal("store_error", f"engine store unreadable: {err}") from None
    try:
        answer = Room.over(reader, clock=clock).program(prog_id, live=False)
    finally:
        if owned:
            reader.close()

    if not answer.get("ok"):
        raise Refusal(
            str(answer.get("code") or "unknown_coverage"),
            str(answer.get("message") or f"Room.program refused for {prog_id}"),
        )
    proj = _pause_projection(answer["data"])
    reply.data["pause"] = proj
    reply.say(f"PAUSE STATUS · {prog_id}")
    reply.note(f"paused_until: {proj['paused_until'] if proj['paused_until'] is not None else 'not paused'}")
    reply.note(f"pause_why: {proj['pause_why'] or 'not recorded'}")
    reply.note(f"pause_ref: {proj['pause_ref'] or 'not recorded'}")
    reply.note(f"shows: {proj['shows']}")
    return reply.done("status", pause_words(proj))


# @beacon[
#   id=oc_pause@act,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Commit programs(paused_until, pause_why, pause_ref) solely via engine.state.programs.set_pause (I-3 session or attested app:<unit>; row existence is the sole precondition), then refresh the program card page via ProgramCards(store=active_store).sync outside the transaction as a non-fatal named warning with zero root-note reads or writes.,
# ]
async def act(
    args: argparse.Namespace,
    reply: PauseReply,
    *,
    store: Any = None,
    db_path: str | os.PathLike[str] | None = None,
    env: Mapping[str, Any] | None = None,
    wf: Any = None,
    cards_sync: Callable[..., Any] | None = None,
) -> int:
    """Set or clear a program pause via programs.set_pause, then refresh the card page one way."""
    prog_id = args.program_id
    clearing = bool(args.clear)
    paused_until = None if clearing else ("forever" if args.forever else args.until)
    pause_why = None if clearing else getattr(args, "why", None)
    pause_ref = None if clearing else getattr(args, "ref", None)

    actor_id, attested_actor = _resolve_caller(env)
    reply.data["via"] = actor_id

    target_db = db_path if db_path is not None else getattr(args, "db", None)
    owned = store is None
    try:
        active_store = (Store.reader(target_db) if args.dry_run else Store.open(target_db)) if owned else store
    except StoreError as err:
        raise Refusal("store_error", f"engine store unreadable: {err}") from None

    try:
        if args.dry_run:
            _check_caller_readonly(active_store, actor_id, attested_actor, env)
            current = Room.over(active_store, clock=clock).program(prog_id, live=False)
            if not current.get("ok"):
                raise Refusal(
                    str(current.get("code") or "unknown_coverage"),
                    str(current.get("message") or f"Room.program refused for {prog_id}"),
                )
            preview = {
                "paused_until": paused_until,
                "pause_why": pause_why,
                "pause_ref": pause_ref,
                "shows": current["data"]["shows"],
            }
            reply.data["pause"] = preview
            result_word = "would_clear" if clearing else "would_pause"
            detail = (
                f"DRY RUN — would clear pause on {prog_id}; nothing written."
                if clearing
                else f"DRY RUN — would pause {prog_id} until {paused_until}; nothing written."
            )
            return reply.done(result_word, detail)

        try:
            with active_store.write("state") as tx:
                programs.set_pause(
                    tx,
                    id=prog_id,
                    paused_until=paused_until,
                    pause_why=pause_why,
                    pause_ref=pause_ref,
                    caller=None if attested_actor else actor_id,
                    env=env,
                    attested_actor=attested_actor,
                )
        except StateRefused as err:
            raise Refusal(err.code, err.message) from None
        except StoreError as err:
            raise Refusal("store_error", f"engine store write failed: {err}") from None

        reply.wrote("programs.set_pause")
        after = Room.over(active_store, clock=clock).program(prog_id, live=False)
        if not after.get("ok"):
            raise Refusal(
                str(after.get("code") or "unknown_coverage"),
                str(after.get("message") or f"Room.program refused after commit for {prog_id}"),
            )
        proj = _pause_projection(after["data"])
        reply.data["pause"] = proj

        # Post-commit one-way card-page refresh, strictly outside the store transaction.
        try:
            if cards_sync is None:
                await _default_cards_sync(wf, prog_id, caller=actor_id, store=active_store)
            else:
                outcome = cards_sync(wf, prog_id, caller=actor_id)
                if inspect.isawaitable(outcome):
                    await outcome
        except (OSError, RuntimeError, StoreError, Refusal) as err:
            reply.warn(f"card page sync failed ({type(err).__name__}: {err}); committed pause stands")
    finally:
        if owned:
            active_store.close()

    if clearing:
        return reply.done("cleared", f"Cleared pause on {prog_id} · shows {proj['shows']}")
    return reply.done("paused", f"Paused {prog_id} until {paused_until} · shows {proj['shows']}")


# @beacon[
#   id=oc_pause@run,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=CLI runner for oc.sh pause: validates arguments, dispatches --status to Room.program(P) and --until/--forever/--clear to programs.set_pause plus non-fatal post-commit card-page sync, formatting one JSON or human reply.,
# ]
async def run(
    args: argparse.Namespace,
    *,
    store: Any = None,
    db_path: str | os.PathLike[str] | None = None,
    env: Mapping[str, Any] | None = None,
    wf: Any = None,
    cards_sync: Callable[..., Any] | None = None,
    out=None,
) -> int:
    """Execute one pause, clear, or status command with structured JSON or text output."""
    dest = sys.stdout if out is None else out
    with contextlib.redirect_stdout(sys.stderr) if args.json else contextlib.nullcontext():
        action = "status" if args.status else ("clear" if args.clear else "pause")
        reply = PauseReply(action, "", None, bool(args.json), dest)
        try:
            check_args(args)
            reply.data.update(core=args.core, program=args.program_id)
            if args.status:
                return show_status(args, reply, store=store, db_path=db_path)
            return await act(args, reply, store=store, db_path=db_path, env=env, wf=wf, cards_sync=cards_sync)
        except Refusal as refusal:
            return reply.refuse(refusal)
        except Exception as error:  # noqa: BLE001 — surface unexpected failure in reply envelope
            if isinstance(error, (AttributeError, TypeError, ModuleNotFoundError)):
                raise
            traceback.print_exc(file=sys.stderr)
            return reply.refuse(oc_seal.unexpected(error, reply))


def parser() -> argparse.ArgumentParser:
    from oc_common import prose_flag

    ap = argparse.ArgumentParser(
        prog="oc.sh pause",
        usage=USAGE,
        description="Set, clear, or inspect a program's pause in engine.sqlite3.",
    )
    ap.add_argument("program", help='bracketed program handle, e.g. "[ap:Y3DWY2]"')
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--until", help="pause expiry: UTC ISO-8601 (…Z or offset) or finite epoch seconds")
    mode.add_argument("--forever", action="store_true", help="pause until explicitly cleared")
    mode.add_argument("--clear", action="store_true", help="clear the program's pause, why, and ref")
    mode.add_argument("--status", action="store_true", help="read pause state from Room; writes nothing")
    prose_flag(ap, "--why", help="why the program is paused, one line")
    ap.add_argument("--ref", help='one bracketed "[ap:CORE]" handle for Dan\'s word')
    ap.add_argument("--db", help="explicit engine store path")
    ap.add_argument("--json", action="store_true", help="print one JSON object on stdout; transcript on stderr")
    ap.add_argument("--dry-run", action="store_true", help="validate arguments, caller, and row; write nothing")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(run(parser().parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
