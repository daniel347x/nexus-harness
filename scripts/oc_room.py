#!/usr/bin/env python3
"""oc.sh room: read-only questions and explicit allocator set/import and close/hold commands with one complete JSON envelope."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import time
import uuid

from engine.alloc import ConflictError
from engine.meta import calling_session
from engine.msg import InvalidEnvelope, InvalidRecipient, InvalidTransition, Mail, UnauthorizedAction
from engine.prog import ProgConflict, ProgNotFound, ProgRecords
from engine.room import Room, _mail_summary, _parse_mail_id
from engine.seats import Seats
from engine.store import ProgNotMigrated, Store, StoreError


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def parser():
    common = argparse.ArgumentParser(add_help=False)
    for flag in ("json", "fresh", "index-only"):
        common.add_argument(f"--{flag}", action="store_true", default=argparse.SUPPRESS)
    common.add_argument("--limit", type=int, default=argparse.SUPPRESS)
    common.add_argument("--cursor", default=argparse.SUPPRESS)
    root = _Parser(description=__doc__, parents=[common])
    verbs = root.add_subparsers(dest="verb", required=True, parser_class=_Parser)
    for name in ("me", "resolve", "program", "holder", "tenures", "session", "sessions", "socket", "turns", "changes",
                 "programs", "holds", "health", "allocator", "close", "closes", "hold", "release-hold"):
        p = verbs.add_parser(name, parents=[common])
        if name in ("resolve", "program", "holder", "tenures", "session", "socket", "turns", "holds",
                    "close", "hold", "release-hold"):
            p.add_argument("target")
        if name == "close":
            p.add_argument("--mode", choices=("automatic", "handover", "operator", "force", "final", "setup_cleanup"),
                           default="operator")
            p.add_argument("--generation", type=int)
            why = p.add_mutually_exclusive_group()
            why.add_argument("--why")
            why.add_argument("--why-file")
        if name == "closes":
            p.add_argument("--state")
            p.add_argument("--session")
            p.add_argument("--release-stuck", action="store_true")
        if name in ("hold", "release-hold"):
            p.add_argument("--ref", required=True)
        if name == "hold":
            p.add_argument("--class", dest="hold_class", choices=("stays", "tenure", "base"), default="stays")
            p.add_argument("--expiry", type=float)
        if name == "resolve":
            p.add_argument("--fallback-program")
            p.add_argument("--as", dest="as_state", choices=("admitted", "not_admitted", "withdrawn", "send"))
            p.add_argument("--why-file", dest="why_file")
            p.add_argument("--by")
        if name == "program":
            p.add_argument("--sessions", action="store_true")
            p.add_argument("--include-history", action="store_true")
            p.add_argument("--running", action="store_true")
        if name == "programs":
            p.add_argument("--running", action="store_true")
            p.add_argument("--status")
            p.add_argument("--kind")
            p.add_argument("--include-sealed", action="store_true")
        if name == "holds":
            p.add_argument("--session")
            p.add_argument("--role", default="conductor")
        if name == "allocator":
            p.add_argument("target", nargs="?")
            p.add_argument("program", nargs="?")
            p.add_argument("--state", choices=("active", "paused", "stopped", "halted"))
            p.add_argument("--close", action="append", default=[])
            p.add_argument("--open", action="append", default=[])
            p.add_argument("--seat", action="append", default=[])
            p.add_argument("--extra-seat", action="append", default=[])
            p.add_argument("--lines-cap", type=int)
            p.add_argument("--summary")
            p.add_argument("--summary-file")
            p.add_argument("--source", default="manager",
                           choices=("allocator_loop", "allocator_seat", "manager", "dan", "seed"))
            p.add_argument("--expect-version", type=int)
            mode = p.add_mutually_exclusive_group()
            mode.add_argument("--dry-run", action="store_true")
            mode.add_argument("--apply", action="store_true")
        if name in ("program", "sessions"):
            p.add_argument("--state")
        if name == "sessions":
            p.add_argument("--running", action="store_true")
            p.add_argument("--release-stuck", action="store_true")
            for flag in ("program", "kind", "lifetime-class", "backend"):
                p.add_argument(f"--{flag}")
        if name == "turns":
            p.add_argument("--last", type=int, default=20)
            p.add_argument("--around")
            p.add_argument("--grep")
            for flag in ("body", "include-tool-bodies", "original"):
                p.add_argument(f"--{flag}", action="store_true")
            p.add_argument("--tool-name-filter")
        if name == "changes":
            p.add_argument("--since", type=int, default=0)
            p.add_argument("--kinds", nargs="*")
    mail = verbs.add_parser("mail", parents=[common])
    mail.add_argument("sub", nargs="?")
    mail.add_argument("target", nargs="?")
    mail.add_argument("--to")
    mail.add_argument("--program")
    mail.add_argument("--from", dest="sender")
    mail.add_argument("--open", action="store_true")
    mail.add_argument("--all", action="store_true")
    mail.add_argument("--body", action="store_true")
    mail.add_argument("--record-ap", dest="record_ap")
    mail.add_argument("--as", dest="as_resolution", choices=("handled", "moot"))
    mail.add_argument("--evidence-file", dest="evidence_file")
    send = verbs.add_parser("send", parents=[common])
    send.add_argument("--to", required=True)
    send.add_argument("--kind", required=True)
    send.add_argument("--when", choices=("now", "idle", "with_next"), default=None)
    send.add_argument("--at", type=float, dest="not_before")
    send.add_argument("--key")
    send.add_argument("--program")
    send.add_argument("--about")
    send.add_argument("--about-rev", type=int, dest="about_rev")
    send.add_argument("--authority", default="manager")
    send.add_argument("--actor", default="manager")
    send.add_argument("--sender-class", default="standing_role", dest="sender_class")
    send.add_argument("--author-kind", default="agent_steer", dest="author_kind")
    send.add_argument("--sender")
    send.add_argument("--policy-kind", action="append", default=[], dest="policy_kind")
    send.add_argument("--delegation-ap", dest="delegation_ap")
    send.add_argument("--follow-up", dest="follow_up_ap")
    send.add_argument("--resume-grant", default="none", dest="resume_grant")
    send.add_argument("--wake-landed", action="store_true", dest="wake_landed")
    send.add_argument("--no-redirect", action="store_true", dest="no_redirect")
    send.add_argument("--intended-session", dest="intended_session")
    send.add_argument("--intended-leg", dest="intended_leg")
    send.add_argument("--file", required=True)
    send.add_argument("--wait", action="store_true")
    withdraw = verbs.add_parser("withdraw", parents=[common])
    withdraw.add_argument("target")
    withdraw.add_argument("--why-file", required=True, dest="why_file")
    withdraw.add_argument("--by")
    answer = verbs.add_parser("answer", parents=[common])
    answer.add_argument("target")
    answer.add_argument("--decision", choices=("take", "decline"), default=None)
    answer.add_argument("--file", required=True)
    answer.add_argument("--authority")
    answer.add_argument("--actor")
    answer.add_argument("--sender-class", dest="sender_class")
    answer.add_argument("--author-kind", dest="author_kind")
    answer.add_argument("--key")
    seal = verbs.add_parser("seal", parents=[common])
    seal.add_argument("target")
    seal.add_argument("--outcome", choices=("completed", "stopped"), default="completed")
    seal.add_argument("--seal-ap", dest="seal_ap")
    seal.add_argument("--by", default="oc_room")
    seal.add_argument("--via")
    seal.add_argument("--preview", action="store_true")
    reopen = verbs.add_parser("reopen", parents=[common])
    reopen.add_argument("target")
    reopen.add_argument("--by", default="oc_room")
    reopen.add_argument("--via")
    reopen.add_argument("--strict", action="store_true")
    prog = verbs.add_parser("prog", parents=[common])
    prog.add_argument("sub", choices=("records", "seals", "seal-queue", "migrate"))
    prog.add_argument("target", nargs="?")
    prog.add_argument("--kind")
    prog.add_argument("--open", action="store_true")
    prog.add_argument("--include-reopened", action="store_true", dest="include_reopened")
    prog.add_argument("--active", action="store_true")
    mode = prog.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    return root


_MAIL_VERBS = ("mail", "send", "withdraw", "answer", "resolve")


def _read_text_arg(path_str):
    """One body or reason: the exact file's text, or standard input when the argument is ``-``."""
    return sys.stdin.read() if path_str == "-" else Path(path_str).read_text(encoding="utf-8")


def _caller_identity(room):
    """The calling session and the standing role it holds now (primary and inbox read as ``manager``)."""
    sid = calling_session()
    if sid:
        held = next((row for row in room._standing(session=sid) if row["ended_at"] is None), None)
        if held is not None:
            if held["role"] in ("primary", "inbox"):
                return sid, "manager"
            return sid, held["role"]
    return sid, None


@contextmanager
def _mailbox(room):
    """The writable store this Room was read through, with one Mail bound to the same Meta and clock."""
    with (Store.open(room.store.path) if room.store.path is not None else nullcontext(room.store)) as store:
        Mail.ensure(store)
        yield Mail(store, Seats(store), meta=room.meta, clock=room.clock)


def _mail_line(row):
    """One message as a single readable line: id, kind, state and recipient, flagged when overdue."""
    overdue = " · overdue" if row.get("overdue") else ""
    return (f"{row.get('mail_id') or 'M-?'} · {row.get('kind') or '?'} · {row.get('state') or '?'}"
            f" · {row.get('recipient') or '?'}{overdue}")


def _is_mail_data(data):
    """Whether one answer's data is a mailbox answer: a message, a count, a record lookup or a handover review."""
    return (any(key in data for key in ("mail_id", "count", "record_ap", "open_only"))
            or data.get("message") is not None)


def dispatch(room, args):
    a = vars(args)
    verb = a["verb"]
    fresh, indexed = a.get("fresh", False), a.get("index_only", False)
    if fresh and indexed:
        raise ValueError("fresh and index_only are mutually exclusive")
    if fresh and verb in ("sessions", "tenures", "changes", "programs"):
        raise ValueError(f"--fresh is not supported for the index-only {verb} query")
    if fresh and verb == "health":
        raise ValueError("--fresh is not supported for the read-only health query")
    if fresh and verb in _MAIL_VERBS:
        raise ValueError(f"--fresh is not supported for the {verb} mailbox verb")
    modes = {"fresh": fresh, "index_only": indexed}
    page = {"limit": a.get("limit", 100 if verb == "changes" else 20), "cursor": a.get("cursor")}
    if verb == "allocator":
        if fresh:
            raise ValueError("allocator reads are index-only")
        if a.get("target") == "set":
            return _allocator_set(room, a)
        if a.get("target") == "import-legacy":
            return _allocator_import(room, a)
        if not a.get("target") or a.get("program"):
            raise ValueError("expected allocator PROGRAM, allocator set PROGRAM, or allocator import-legacy")
        return room.allocator(a["target"])
    if verb == "close":
        why = a.get("why")
        if a.get("why_file"):
            why = sys.stdin.read() if a["why_file"] == "-" else Path(a["why_file"]).read_text(encoding="utf-8")
            why = why.strip()
        return room.close(a["target"], mode=a["mode"], why=why, generation=a.get("generation"))
    if verb == "closes":
        return room.closes(state=a.get("state"), session=a.get("session"),
                           release_stuck=a["release_stuck"], **page)
    if verb == "hold":
        return room.hold(a["target"], ref=a["ref"], hold_class=a["hold_class"], expiry=a.get("expiry"))
    if verb == "release-hold":
        return room.release_hold(a["target"], ref=a["ref"])
    if verb == "me":
        return room.me(fresh=fresh, index_only=not fresh)
    if verb == "programs":
        return room.programs(running=a["running"], status=a.get("status"), kind=a.get("kind"),
                             include_sealed=a["include_sealed"], **page)
    if verb == "holds":
        return room.holds(a["target"], session=a.get("session"), role=a.get("role") or "conductor", **modes)
    if verb == "health":
        return room.health()
    if verb == "resolve":
        if a.get("as_state") is not None:
            return _mail_resolve(room, a)
        if a.get("why_file") is not None or a.get("by") is not None:
            raise ValueError("resolving a message needs --as admitted|not_admitted|withdrawn|send")
        return room.resolve(a["target"], fallback_program=a["fallback_program"], **modes)
    if verb == "program":
        return room.program(a["target"], sessions=a["sessions"], running=a["running"], state=a["state"],
                            include_history=a["include_history"], **page, **modes)
    if verb == "holder":
        return room.holder(a["target"], **modes)
    if verb == "tenures":
        return room.tenures(a["target"], index_only=indexed, **page)
    if verb == "session":
        return room.session(a["target"], **modes)
    if verb == "sessions":
        return room.sessions(**{k: a[k] for k in (
            "running", "program", "kind", "state", "lifetime_class", "backend", "release_stuck")},
                             **page)
    if verb == "socket":
        return room.socket(a["target"], **page, **modes)
    if verb == "turns":
        return room.turns(a["target"], **{k: a[k] for k in (
            "last", "around", "grep", "body", "include_tool_bodies", "tool_name_filter", "original")}, **page)
    if verb == "mail":
        if a.get("record_ap"):
            return room.mail_by_record(a["record_ap"], **page)
        sub = a.get("sub")
        if sub == "pending":
            return room.mail_pending(to=a.get("to"), program=a.get("program"), sender=a.get("sender"), **page)
        if sub == "asks":
            return room.mail_asks(open_only=not a.get("all", False), program=a.get("program"), **page)
        if sub == "inherited":
            return room.mail_inherited(open_only=not a.get("all", False), to=a.get("to"),
                                       program=a.get("program"), **page)
        if sub == "resolve-handover":
            return _mail_resolve_handover(room, a)
        if sub:
            return room.mail_get(sub, body=bool(a.get("body")))
        raise ValueError("expected mail pending|asks|inherited|M-<n>|--record-ap|resolve-handover")
    if verb == "send":
        return _mail_send(room, a)
    if verb == "withdraw":
        return _mail_withdraw(room, a)
    if verb == "answer":
        return _mail_answer(room, a)
    if verb == "seal":
        if a.get("preview"):
            return room.seal_preview(a["target"])
        return _seal_program(room, a)
    if verb == "reopen":
        return _reopen_program(room, a)
    if verb == "prog":
        return _prog_command(room, a, page)
    return room.changes(since=int(page["cursor"]) if page["cursor"] is not None else a["since"],
                        limit=page["limit"], kinds=tuple(a["kinds"]) if a["kinds"] is not None else None)


def _program_handle(value):
    """A program handle from ``[ap:CORE]`` or a bare core; ProgInvalidRecord owns the final validation."""
    text = str(value or "").strip()
    if not text:
        raise ValueError("expected a program handle like [ap:ABC123]")
    return text if text.startswith("[ap:") else f"[ap:{text}]"


def _prog_records(store, clock):
    """The one ProgRecords a command seals through: schemas ensured, the live Mail, the W3-A Docket and roles.

    ``engine.dk`` is W3-A's package: its absence is a loud refusal (the caller reports it), never a seal that
    silently leaves an open Docket decision behind.
    """
    import engine.prog as prog
    from engine.dk import Docket
    from engine.seats import load as load_roles, tenures
    mail = Mail(store)
    prog.ensure(store)
    Mail.ensure(store)
    tenures.ensure(store)
    Docket.ensure(store)
    return ProgRecords(store, mail=mail, docket=Docket(store, mail=mail), roles=load_roles(), clock=clock)


def _seal_program(room, args):
    """Seal one program through the atomic four-module transaction, after the cutover gate and the hold guard."""
    p = _program_handle(args["target"])
    ProgRecords.require_migrated(room.store)   # exit 75 before any write or the W3-A import below
    sid = calling_session()
    if sid:
        held = room.holds(f"program:{p}", session=sid, role="conductor")
        if (held.get("data") or {}).get("ok") is False:
            raise ValueError(f"{p}: this session holds no active Conductor tenure; only the acting Conductor "
                             "seals a program through the CLI")
    summary = _prog_records(room.store, room.clock).seal(
        p, outcome=args.get("outcome") or "completed", seal_ap=args.get("seal_ap"),
        by=args.get("by") or "oc_room", via=args.get("via"))
    return room._answer(data=summary.to_dict())


def _reopen_program(room, args):
    """Unseal one program in one prog transaction; a raise is reported for the CLI's exit code."""
    p = _program_handle(args["target"])
    result = ProgRecords(room.store, clock=room.clock).reopen(
        p, by=args.get("by") or "oc_room", via=args.get("via"), strict=bool(args.get("strict")))
    return room._answer(data=result)


def _prog_command(room, args, page):
    """``room prog records|seals|seal-queue|migrate``: the read-only queries and the one-time cutover importer."""
    sub = args.get("sub")
    if sub == "records":
        if not args.get("target"):
            raise ValueError("room prog records needs a program handle")
        return room.prog_records(args["target"], kind=args.get("kind"), open_only=bool(args.get("open")),
                                 limit=page["limit"], cursor=page["cursor"])
    if sub == "seals":
        return room.seals(include_reopened=bool(args.get("include_reopened")), limit=page["limit"],
                          cursor=page["cursor"])
    if sub == "seal-queue":
        return room.seal_queue(active_only=bool(args.get("active")), limit=page["limit"], cursor=page["cursor"])
    import oc_history_settings
    from engine.prog import migrate
    settings = oc_history_settings.load()
    if args.get("apply"):
        import engine.prog as prog
        prog.ensure(room.store)
        return room._answer(data=migrate.apply_migration(room.store, settings))
    return room._answer(data=migrate.summarize_plan(migrate.plan_migration(room.store, settings)))


def _command_verb(args):
    """Only an explicit command selects a writable store; every question stays on Room's reader."""
    if args.verb in ("close", "hold", "release-hold", "reopen"):
        return True
    if args.verb == "seal":
        return not getattr(args, "preview", False)
    if args.verb == "prog":
        return getattr(args, "sub", None) == "migrate" and bool(getattr(args, "apply", False))
    return False


def _mail_send(room, args):
    """Bind the CLI's flags to one Mail.send on this store, then answer with the committed row."""
    body = _read_text_arg(args["file"])
    key = args.get("key") or f"cli:{uuid.uuid4()}"
    caller_sid, _role = _caller_identity(room)
    target = args["to"]
    actor = args["actor"]
    sender = args.get("sender") or (
        actor if actor in ("manager", "dan", "engine", "desk") else (
            f"role:{actor}" if actor in ("primary", "inbox", "allocator", "watch") else actor))
    program = args.get("program")
    if program is None and str(target).strip().lower().startswith("program:"):
        core = str(target).strip().split(":", 1)[1].strip()
        # The envelope grammar accepts only the lower-case '[ap:' prefix: the core is upper-cased, never the prefix.
        program = f"[ap:{core[4:-1].upper()}]" if core.lower().startswith("[ap:") and core.endswith("]") else core
    resume_grant = args.get("resume_grant") or "none"
    if args.get("follow_up_ap") and resume_grant == "none" and args["authority"] == "dan":
        resume_grant = "dan_follow_up"
    with _mailbox(room) as mail:
        row = mail.send(key=key, kind=args["kind"], sender=sender, sender_session=caller_sid, recipient=target,
                        body=body, authority=args["authority"], sender_actor=actor,
                        sender_class=args["sender_class"], author_kind=args["author_kind"], when=args.get("when"),
                        program=program, not_before=args.get("not_before"), about=args.get("about"),
                        about_rev=args.get("about_rev"), policy_kinds=tuple(args.get("policy_kind") or ()),
                        delegation_ap=args.get("delegation_ap"), resume_grant=resume_grant,
                        follow_up_ap=args.get("follow_up_ap"), wake_landed=bool(args.get("wake_landed")),
                        no_redirect=bool(args.get("no_redirect")), intended_session=args.get("intended_session"),
                        intended_leg=args.get("intended_leg"))
        data = _mail_summary(row, now=float(room.clock()))
        if args.get("wait"):   # the message is committed already: a bounded pass only names what picked it up
            try:
                data = {**data, "wait": mail.step(float(room.clock()))}
            except Exception as error:  # noqa: BLE001 — a failed courtesy pass never fails a committed send
                data = {**data, "wait": {"errors": [f"{type(error).__name__}: {error}"]}}
    return room._answer(data=data)


def _mail_withdraw(room, args):
    """Withdraw one message, by the caller's role when --by is not given."""
    mid = _parse_mail_id(args["target"])
    why = _read_text_arg(args["why_file"]).strip()
    caller_sid, caller_role = _caller_identity(room)
    by = args.get("by") or caller_role or caller_sid or "manager"
    with _mailbox(room) as mail:
        row = mail.withdraw(mid, by=by, why=why)
    return room._answer(data=_mail_summary(row, now=float(room.clock())))


def _mail_answer(room, args):
    """Answer one ask, with the caller's identity as the sender unless the flags say otherwise."""
    mid = _parse_mail_id(args["target"])
    body = _read_text_arg(args["file"])
    caller_sid, caller_role = _caller_identity(room)
    sender = caller_role or (f"session:{caller_sid}" if caller_sid else "manager")
    authority = args.get("authority") or ("manager" if caller_role == "manager" else "worker")
    actor = args.get("actor") or (caller_role or "worker")
    sender_class = args.get("sender_class") or ("standing_role" if caller_role else "worker")
    author_kind = args.get("author_kind") or "agent_steer"
    with _mailbox(room) as mail:
        row = mail.answer(mid, body=body, sender=sender, authority=authority, sender_actor=actor,
                          sender_class=sender_class, author_kind=author_kind, sender_session=caller_sid,
                          disposition=args.get("decision"), key=args.get("key"))
    return room._answer(data=_mail_summary(row, now=float(room.clock())))


def _mail_resolve(room, args):
    """Resolve one held or uncertain message (``room resolve M-<n> --as … --why-file F``)."""
    mid = _parse_mail_id(args["target"])
    if args.get("why_file") is None:
        raise ValueError("resolving a message needs --why-file F")
    why = _read_text_arg(args["why_file"]).strip()
    caller_sid, caller_role = _caller_identity(room)
    by = args.get("by") or caller_role or caller_sid or "manager"
    with _mailbox(room) as mail:
        row = mail.resolve(mid, as_state=args["as_state"], by=by, why=why)
    return room._answer(data=_mail_summary(row, now=float(room.clock())))


def _mail_resolve_handover(room, args):
    """Resolve one open handover review from the live qualified holder (or a proved-unheld Manager)."""
    target, resolution, evidence_file = args.get("target"), args.get("as_resolution"), args.get("evidence_file")
    if not (target and resolution and evidence_file):
        raise ValueError("mail resolve-handover needs M-<n>, --as handled|moot and --evidence-file F")
    mid = _parse_mail_id(target)
    evidence = _read_text_arg(evidence_file).strip()
    caller_sid, caller_role = _caller_identity(room)
    with _mailbox(room) as mail:
        obligation = mail.resolve_handover(mid, resolution=resolution, caller_session=caller_sid,
                                           caller_role=caller_role, evidence=evidence)
    return room._answer(data=obligation)


def _allocator_set(room, args):
    from engine.alloc import Allocator
    from engine.meta import calling_session
    from engine.store import Store
    from conductor_fence import require_conductor_hold
    from pathlib import Path
    program = args.get("program")
    if not program:
        raise ValueError("allocator set requires a program")
    require_conductor_hold(program)
    seats = {}
    for value in args["seat"]:
        role, sep, seat = value.partition("=")
        if not sep or not role.strip() or not seat.strip():
            raise ValueError("--seat expects ROLE=SEAT")
        seats[role] = seat
    fields = {k: args[k] for k in ("state", "lines_cap") if args.get(k) is not None}
    if args.get("summary_file") is not None:
        fields["line_summary"] = Path(args["summary_file"]).read_text(encoding="utf-8")
    elif args.get("summary") is not None:
        fields["line_summary"] = args["summary"]
    with (Store.open(room.store.path) if room.store.path is not None else nullcontext(room.store)) as store:
        Allocator(store).set_policy(program, **fields, add_closed=args["close"], remove_closed=args["open"],
                                   set_seats=seats, add_extra=args["extra_seat"], source=args["source"],
                                   updated_by=calling_session() or "operator",
                                   expect_version=args.get("expect_version"))
    return room.allocator(program)


def _allocator_import(room, args):
    """Explicit cutover only; steady-state allocator reads never enter this source-reading path."""
    import asyncio
    import html
    from engine.alloc import import_legacy
    from engine.alloc.store import _legacy_block
    from engine.store import Store
    from oc_allocator_compile import state_dir
    from oc_common import WorkflowyHTTP
    programs, cursor = [], None
    while True:
        page = room.programs(limit=100, cursor=cursor)
        if not page.get("ok") or page.get("error"):
            return page
        programs.extend(page.get("items") or [])
        if not page.get("has_more"):
            break
        cursor = page["next_cursor"]

    async def notes():
        out = []
        async with WorkflowyHTTP() as wf:
            for row in programs:
                item = {"program": row["program"], "status": row.get("status")}
                try:
                    item["note"] = html.unescape((await wf.read_note(row["program"]))[1] or "")
                    interface = _legacy_block(item["note"], "program_interface") or {}
                    if interface.get("state"):
                        item["state_note"] = html.unescape((await wf.read_note(interface["state"]))[1] or "")
                        if _legacy_block(item["state_note"], "conductor_state") is None:
                            raise ValueError("active ConductorState does not parse")
                except Exception as error:
                    item["error"] = str(error)
                out.append(item)
        return out

    entries = asyncio.run(notes())
    if args.get("apply"):
        from conductor_fence import require_conductor_hold
        for row in entries:
            require_conductor_hold(row["program"])
        with (Store.open(room.store.path) if room.store.path is not None else nullcontext(room.store)) as store:
            report = import_legacy(store, programs=entries, state_json_path=state_dir() / "state.json", dry_run=False)
    else:
        report = import_legacy(room.store, programs=entries, state_json_path=state_dir() / "state.json", dry_run=True)
    return room._answer(data=report, coverage={"allocator": "unknown" if report["errors"] else "ok"},
                        error=("invalid_argument", "; ".join(report["errors"])) if report["errors"] else None)


def exit_code(answer, verb=None):
    code = (answer.get("error") or {}).get("code")
    if code == "prog_migration_pending":
        return 75
    if code == "invalid_argument":
        return 2
    if code == "not_found" and verb in (None, "tenure", "seal", "reopen", "prog"):
        return 4
    if code in ("unknown_coverage", "conflict", "unauthorized") or \
            str((answer.get("data") or {}).get("status", "")).lower() == "unknown":
        return 5
    if code == "copy_unavailable":
        return 5 if (answer.get("data") or {}).get("backend_unreachable") else 1
    return 0 if answer["ok"] else 1


def _at(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _state(row):
    return "closed (resumable)" if row.get("state") == "closed" else row.get("state") or row.get("status") or "unknown"


def present(answer, verb):
    """One compact line per entity or turn; neither a closed holder nor stale evidence is called running."""
    at, data = _at(answer["as_of"]), answer.get("data") or {}
    lines = []
    holder = data.get("holder") if verb == "program" else data if verb == "holder" else None
    if verb == "programs" and answer.get("items") is not None:
        for row in answer["items"]:
            head = row.get("holder") or {}
            who = (f"Conductor -{head['number']:03d}" if head.get("number") is not None else
                   f"session:{head['session']}" if head.get("session") else "unheld")
            turn = {True: "live", False: "quiet", None: "unknown"}.get(row.get("turn_live"), "unknown")
            lines.append(f"{row['program']} · {row.get('name') or 'unnamed'} · {row.get('kind')}"
                         f" · {row.get('status')} · turn {turn} · {who}"
                         f" · {(row.get('counts') or {}).get('active_sessions', 0)} active · as of {at}")
        if not answer["items"]:
            lines.append(f"no matching programs · as of {at}")
    elif verb == "allocator" and data:
        if "dry_run" in data:
            lines.append(f"allocator import · {'dry run' if data['dry_run'] else 'applied'}"
                         f" · {len(data['policies'])} policies · {len(data['looks'])} looks"
                         f" · {len(data['errors'])} errors")
        else:
            lines.append(f"{data.get('program') or 'global'} · {data['state']}"
                         f" · closed: {', '.join(data['closed_families']) or 'none'}"
                         f" · policy version {data.get('policy_version')} · as of {at}")
    elif verb == "holds" and data:
        verdict = {True: "holds", False: "does not hold", None: "unknown"}.get(data.get("ok"), "unknown")
        lines.append(f"{data.get('scope') or 'unknown scope'} · {data.get('role') or 'conductor'}"
                     f" · session:{data.get('session') or 'none'} · {verdict} · as of {at}")
        if data.get("holder_session"):
            number = data.get("holder_number")
            who = (f"Conductor -{number:03d}" if data.get("role") == "conductor" and number is not None else
                   f"{data.get('role')} tenure {number}" if number is not None else f"session:{data['holder_session']}")
            lines.append(f"holder {who} · {data.get('ended_reason') or 'holds'}")
        if data.get("refusal"):
            lines.append(data["refusal"])
    elif verb == "health" and data:
        lines.append(f"health {data.get('status') or 'unknown'} · as of {at}")
        keeper = data.get("keeper") or {}
        lines.append(f"keeper · {'present' if keeper.get('present') else 'absent'} · pass {keeper.get('pass')}"
                     f" · age {keeper.get('age_s')} s" + (" · stale" if keeper.get("stale") else ""))
        for role in (data.get("roles") or {}).values():
            late = f" · {role['overdue_kind']}" if role.get("overdue_kind") else ""
            lines.append(f"role:{role.get('role')} · {role.get('state')}{late} · {role.get('reason') or '—'}")
        backlog = data.get("watch_backlog") or {}
        lines.append(f"watch backlog · {backlog.get('items_open', 0)} open")
        closes = data.get("closes") or {}
        lines.append(f"closes · {closes.get('populated_by') or 'unpopulated'} · in flight {closes.get('closes_in_flight') or {}}")
        lines.append(f"close stuck · {len(closes.get('close_stuck') or [])}"
                     f" · release stuck · {len(closes.get('release_stuck') or [])}"
                     f" · host durability · {(closes.get('host_durability') or {}).get('status', 'unknown')}")
    elif holder is not None:
        number = holder.get("number")
        name = f"Conductor -{number:03d}" if number is not None and (
            verb == "program" or str(data.get("canonical") or "").startswith("program:")) else (
                data.get("canonical") or data.get("target") or "holder")
        lines.append(f"holder session:{holder.get('session') or 'none'} · {name} · {_state(holder)} · as of {at}")
    elif data and verb in _MAIL_VERBS and _is_mail_data(data):
        if data.get("mail_id"):
            lines.append(_mail_line(data))
            if data.get("body") is not None:
                lines.append(data["body"])
            wait = data.get("wait")
            if isinstance(wait, dict):
                for runtime in wait.get("launched") or ():
                    lines.append(f"mailbox pass · launched {runtime}")
                lines.extend(str(error) for error in (wait.get("errors") or ()))
        elif "count" in data:
            lines.append(f"{data['count']} waiting · {data['overdue']} overdue · as of {at}")
        elif "record_ap" in data:
            lines.append(f"record {data['record_ap']} · as of {at}")
        elif "open_only" in data:
            lines.append(f"{'open only' if data['open_only'] else 'all'} · as of {at}")
        elif data.get("message") is not None:
            lines.append(f"M-{data['message']} handover · {data.get('state') or '?'}"
                         f" · {data.get('resolution') or 'unresolved'} · as of {at}")
    elif data and verb not in ("socket", "turns", "changes"):
        identity = data.get("canonical") or data.get("address") or (
            f"session:{data.get('id') or data.get('session')}" if data.get("id") or data.get("session") else verb)
        lines.append(f"{identity} · {_state(data)} · {data.get('phase') or 'unknown'} · as of {at}")
    if verb == "socket":
        lines.append(f"socket:{data.get('socket') or '?'} · {data.get('program') or 'no program'}"
                     f" · {data.get('status') or 'unknown'} · as of {at}")
    if verb == "turns" and data:
        lines.append(f"session:{data.get('session')} · {data.get('label') or data.get('copy') or 'copy unavailable'}"
                     f" · as of {at}")
    if verb == "changes" and data:
        lines.append(f"changes · head {data.get('head')} · reset {str(data.get('reset')).lower()} · as of {at}")
    for row in answer.get("items") or ():
        if verb == "programs":   # its rows are presented whole, never as session rows
            continue
        if verb == "closes":
            lines.append(f"session:{row['session_id']} · generation {row['generation']} · {row['mode']}"
                         f" · {row['state']} · outstanding {row['release_outstanding']}"
                         f" · {row.get('last_error') or 'no error'} · as of {at}")
            continue
        if verb in _MAIL_VERBS:
            lines.append(_mail_line(row))
            continue
        if verb == "turns":
            lines.append(f"{row['address']} · {row['role']} · {row['preview']}")
            if "text" in row:
                lines.append(row["text"])
                if row.get("tools"):
                    lines.append(json.dumps(row["tools"], ensure_ascii=False))
        elif verb == "changes":
            lines.append(f"{row['id']} · {row['kind']} · {row.get('program') or row.get('session') or row.get('subject') or '—'}")
        else:
            identity = row.get("id") or row.get("session") or "unbound"
            label = f" · tenure {row['number']}" if row.get("number") is not None else ""
            lines.append(f"session:{identity}{label} · {_state(row)} · {row.get('phase') or 'unknown'} · as of {at}")
    if not lines and answer.get("items") == []:
        lines.append(f"no matching rows · as of {at}")
    if answer.get("error"):
        lines.append(f"{answer['error']['code']}: {answer['error']['message']}")
    if data.get("redirect"):
        lines.append(data["redirect"])
    lines.extend(f"stale: {reason}" for reason in answer.get("stale") or ())
    if answer.get("next_cursor") is not None:
        lines.append(f"next cursor: {answer['next_cursor']}")
    return "\n".join(lines)


def _failure(code, message, coverage=None):
    return {"ok": code == "unknown_coverage", "as_of": time.time(),
            "coverage": coverage or {"store": "silent" if code == "unknown_coverage" else "unknown"},
            "stale": [message] if code == "unknown_coverage" else [], "data": None, "items": None,
            "has_more": False, "next_cursor": None, "error": {"code": code, "message": message}}


# @beacon[
#   id=oc-room@main,
#   slice_labels=opc-room-api,opc-basic,opc-mail,
#   kind=ast,
#   comment=Route read-only Room questions, mailbox verbs (mail pending|asks|inherited|M-‹n›|--record-ap|resolve-handover, send, withdraw, answer, resolve), the program-record verbs (seal with --preview, reopen, prog records|seals|seal-queue|migrate with a JSON-safe dry-run plan summary) and explicit allocator set/import and close/hold/release-hold commands with the same nine-key envelope. Only explicit command paths open writable stores (mailbox writers bind one writable store to this Room's own Meta and clock); allocator unknown coverage exits 5 with no YAML fallback, typed mailbox errors keep exit codes (2 invalid_argument, 5 unauthorized) ahead of the generic store clause, prog_migration_pending exits 75, not_found exits 4 for the program verbs only, holds exit 0 on definitive refusal, closes and release-stuck inventories stay indexed reads, and health keeps honest unknown or degraded state.,
# ]
def main(argv=None):
    """Select a reader or explicit command store, dispatch once and retain the uniform envelope."""
    argv = list(sys.argv[1:] if argv is None else argv)
    room, verb, as_json = None, "room", "--json" in argv
    try:
        args = parser().parse_args(argv)
        verb, as_json = args.verb, getattr(args, "json", False)
        room = Room.open_commands() if _command_verb(args) else Room.open()
        answer = dispatch(room, args)
    except ProgNotMigrated as error:
        answer = _failure("prog_migration_pending", str(error), coverage={"prog": "migration_pending"})
    except ProgNotFound as error:
        answer = _failure("not_found", str(error))
    except ProgConflict as error:
        answer = _failure("conflict", str(error))
    except (ValueError, InvalidRecipient, InvalidEnvelope) as error:
        answer = _failure("invalid_argument", str(error))
    except UnauthorizedAction as error:
        answer = _failure("unauthorized", str(error))
    except (ConflictError, InvalidTransition) as error:
        answer = _failure("conflict", str(error))
    except (OSError, RuntimeError, sqlite3.Error, StoreError) as error:
        answer = _failure("unknown_coverage", str(error))
    finally:
        if room is not None:
            room.store.close()
    print(json.dumps(answer, ensure_ascii=False) if as_json else present(answer, verb))
    return exit_code(answer, verb)


if __name__ == "__main__":
    sys.exit(main())
