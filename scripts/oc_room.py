#!/usr/bin/env python3
"""oc.sh room: read-only questions and mark/note/view reads, explicit allocator set/import and close/hold commands, and explicit mark writes with one complete JSON envelope."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import time
import uuid

from engine.mark import (MarkAddressError, MarkConflictError, MarkMigrationPendingError,
                         MarkNotFoundError, MarkParityError)
from engine.alloc import ConflictError
from engine.meta import calling_session
from engine.msg import InvalidEnvelope, InvalidRecipient, InvalidTransition, Mail, MailNotLive, UnauthorizedAction
from engine.room import Room, _handle, _mail_summary, _parse_mail_id
from engine.seats import Seats
from engine.seats.tenures import TenureConflict, TenureNotFound
from engine.store import Store, StoreError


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
                 "programs", "holds", "health", "allocator", "policy", "close", "closes", "hold", "release-hold",
                 "marks", "notes", "views", "mark", "note", "view"):
        p = verbs.add_parser(name, parents=[common])
        if name in ("resolve", "program", "holder", "tenures", "session", "socket", "turns", "holds",
                    "close", "hold", "release-hold"):
            p.add_argument("target")
        if name == "policy":
            p.add_argument("target", nargs="?")
            p.add_argument("program", nargs="?")
            p.add_argument("--stage-config")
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
        if name == "marks":
            p.add_argument("--kind")
            p.add_argument("--subject")
            p.add_argument("--subject-prefix")
            p.add_argument("--include-cleared", action="store_true")
            p.add_argument("--include-tag-defs", action="store_true")
        if name == "notes":
            p.add_argument("subject", nargs="?")
            p.add_argument("--kind")
            p.add_argument("--state", choices=("live", "deleted", "all"), default="live")
            p.add_argument("--parts", action="store_true")
            p.add_argument("--body", action="store_true")
        if name == "views":
            p.add_argument("--saved", action="store_true")
            p.add_argument("--recent", action="store_true")
        if name == "mark":
            p.add_argument("action", choices=("set", "clear", "import-legacy", "parity"))
            p.add_argument("subject", nargs="?")
            p.add_argument("--kind")
            p.add_argument("--value", default="")
            p.add_argument("--expect-version", type=int)
            p.add_argument("--library-dir")
            p.add_argument("--lock-dir")
            p.add_argument("--dry-run", action="store_true")
            p.add_argument("--archive-legacy", action="store_true")
        if name == "note":
            p.add_argument("action", choices=("put", "delete"))
            p.add_argument("subject")
            p.add_argument("--kind", required=True)
            p.add_argument("--file")
            p.add_argument("--parts-file")
            p.add_argument("--expect-version", type=int)
        if name == "view":
            p.add_argument("action", choices=("save", "forget"))
            p.add_argument("view_id", nargs="?")
            p.add_argument("--view-id", dest="view_id_flag")
            p.add_argument("--root-kind")
            p.add_argument("--root-ref")
            p.add_argument("--spec-file")
            p.add_argument("--title")
            p.add_argument("--description")
            p.add_argument("--remove-recent", action="store_true")
            p.add_argument("--expect-version", type=int)
    for name in ("decisions", "cards"):
        p = verbs.add_parser(name, parents=[common])
        if name == "decisions":
            p.add_argument("--open", action="store_true")
            p.add_argument("--owing-resume", action="store_true", dest="owing_resume")
            p.add_argument("--program")
            p.add_argument("--decider")
        if name == "cards":
            p.add_argument("--program")
    p = verbs.add_parser("decision", parents=[common])
    p.add_argument("target")
    decide = verbs.add_parser("decide", parents=[common])
    actions = decide.add_subparsers(dest="action", required=True, parser_class=_Parser)
    opened = actions.add_parser("open", parents=[common])
    opened.add_argument("--asker", required=True)
    opened.add_argument("--decider", required=True, choices=("inbox", "desk", "primary", "dan"))
    opened.add_argument("--program")
    opened.add_argument("--message", type=int)
    opened.add_argument("--key")
    opened.add_argument("--ref", action="append", default=[], metavar="KIND=REF")
    answered = actions.add_parser("answer", parents=[common])
    answered.add_argument("target")
    answered.add_argument("--authority", required=True, choices=("dan", "manager"))
    answered.add_argument("--card")
    answered.add_argument("--when", choices=("now", "idle"), default="now")
    answered.add_argument("--file", required=True)
    answered.add_argument("--actor-ref", dest="actor_ref")
    answered.add_argument("--by-turn", dest="by_turn")
    answered.add_argument("--key")
    answered.add_argument("--ref", action="append", default=[], metavar="KIND=REF")
    applied = actions.add_parser("applied", parents=[common])
    applied.add_argument("target")
    applied.add_argument("--rev", required=True)
    applied.add_argument("--session")
    closed = actions.add_parser("close", parents=[common])
    closed.add_argument("target")
    closed.add_argument("--closing", required=True,
                        choices=("applied", "delivered", "answered", "wiped", "withdrawn", "program_sealed", "moot"))
    closed.add_argument("--why-file", dest="why_file")
    closed.add_argument("--by")
    backfill = actions.add_parser("backfill", parents=[common])
    mode = backfill.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", dest="dry_run")
    mode.add_argument("--apply", action="store_true")

    tenure = verbs.add_parser("tenure", parents=[common])
    tenure.add_argument("action_or_scope")
    tenure.add_argument("arg2", nargs="?")
    tenure.add_argument("arg3", nargs="?")
    tenure.add_argument("--role")
    tenure.add_argument("--number", type=int)
    tenure.add_argument("--sub-ordinal", dest="sub_ordinal", default="")
    tenure.add_argument("--expect", type=int)
    tenure.add_argument("--expect-session", dest="expect_session")
    tenure.add_argument("--authority")
    tenure.add_argument("--brief", action="append", default=[])
    tenure.add_argument("--entry-action", dest="entry_action")
    human = tenure.add_mutually_exclusive_group()
    human.add_argument("--human-present", dest="human_present", action="store_const", const=True)
    human.add_argument("--no-human-present", dest="human_present", action="store_const", const=False)
    tenure.add_argument("--model")
    tenure.add_argument("--variant")
    tenure.add_argument("--dock-ap", dest="dock_ap")
    tenure.add_argument("--record-dock-uuid", dest="record_dock_uuid")
    tenure.add_argument("--title")
    tenure.add_argument("--page")
    tenure.add_argument("--agent")
    tenure.add_argument("--ending")
    tenure.add_argument("--report")
    tenure.add_argument("--expected-version", dest="expected_version", type=int)
    tenure.add_argument("--overwrite", action="store_true")
    tenure_mode = tenure.add_mutually_exclusive_group()
    tenure_mode.add_argument("--dry-run", action="store_true")
    tenure_mode.add_argument("--apply", action="store_true")
    over = verbs.add_parser("hand-over", parents=[common])
    over.add_argument("role")
    over.add_argument("--to", required=True)
    over.add_argument("--expect", type=int)
    over.add_argument("--page")
    over.add_argument("--title")
    over.add_argument("--agent")
    over.add_argument("--ending", default="handover")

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
    batch_p = verbs.add_parser("batch", parents=[common])
    batch_p.add_argument("action", choices=("settle",))
    batch_p.add_argument("--role", default="inbox")
    batch_p.add_argument("--batch-id", dest="batch_id", default=None)
    return root


_MAIL_VERBS = ("mail", "send", "withdraw", "answer")
# Rendering only: a ``resolve`` may answer a mailbox message, so its data renders as mail; an ordinary address
# resolution carries no mail fields and renders as an address regardless.
_MAIL_RENDER_VERBS = (*_MAIL_VERBS, "resolve")


def _read_text_arg(path_str):
    """One body or reason: the exact file's text, or standard input when the argument is ``-``."""
    return sys.stdin.read() if path_str == "-" else Path(path_str).read_text(encoding="utf-8")


def _revision(value):
    """One applied revision: a positive integer, never a bool or a word (a bad one is an invalid argument)."""
    text = str(value).strip()
    if not text.isdigit() or int(text) < 1:
        raise ValueError(f"revision is a positive integer, not {value!r}")
    return int(text)


def _refs(values):
    """``--ref KIND=REF`` values as the docket's closed ``{kind, ref}`` items, in the order given."""
    refs = []
    for value in values or ():
        kind, sep, ref = str(value).partition("=")
        if not sep or not kind.strip() or not ref.strip():
            raise ValueError("--ref expects KIND=REF")
        refs.append({"kind": kind.strip(), "ref": ref.strip()})
    return refs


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
    if fresh and verb == "batch":
        raise ValueError("--fresh is not supported for the batch settle command")
    modes = {"fresh": fresh, "index_only": indexed}
    page = {"limit": a.get("limit", 100 if verb == "changes" else 20), "cursor": a.get("cursor")}
    if verb == "marks":
        return room.marks(kind=a.get("kind"), subject=a.get("subject"),
                          subject_prefix=a.get("subject_prefix"),
                          include_cleared=a["include_cleared"],
                          include_tag_defs=a["include_tag_defs"], **page)
    if verb == "notes":
        return _notes_page(room, a, page)
    if verb == "views":
        return room.views(saved=True if a["saved"] else None, recent=a["recent"], **page)
    if verb == "mark":
        return _mark_cli(room, a)
    if verb == "note":
        return _note_cli(room, a)
    if verb == "view":
        return _view_cli(room, a)

    if fresh and verb in ("tenure", "hand-over"):
        raise ValueError(f"--fresh is not supported for the {verb} verb")
    if verb == "tenure":
        return _tenure(room, a)
    if verb == "hand-over":
        return _hand_over(room, a)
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
    if verb == "policy":
        if a.get("target") == "set":
            return _policy_set(room, a)
        if not a.get("target") or a.get("program"):
            raise ValueError("expected policy PROGRAM or policy set PROGRAM --stage-config [ap:SC]")
        return room.policy(a["target"], fresh=fresh, index_only=indexed)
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
            if fresh:
                raise ValueError("--fresh is not supported for the resolve mailbox verb")
            return _mail_resolve(room, a)
        if a.get("why_file") is not None or a.get("by") is not None:
            if fresh:
                raise ValueError("--fresh is not supported for the resolve mailbox verb")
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
    if verb == "batch":
        return _batch_settle(room, a)
    if verb == "decisions":
        return room.decisions(open_only=a["open"], owing_resume=a["owing_resume"], program=a.get("program"),
                              decider=a.get("decider"), **page)
    if verb == "decision":
        return room.decision(a["target"])
    if verb == "cards":
        return room.cards(program=a.get("program"), **page)
    if verb == "decide":
        return _decide(room, a)
    return room.changes(since=int(page["cursor"]) if page["cursor"] is not None else a["since"],
                        limit=page["limit"], kinds=tuple(a["kinds"]) if a["kinds"] is not None else None)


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
        mail.require_live()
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


def _batch_settle(room, args):
    """Settle replied inbox batches through batch._settle with an injected Mail over one writable Store.

    The mailbox is the one authority: ``Mail`` is bound to the same Meta and clock as the Room, its return mirror is
    the batch module's own hook, and the seat role's queue is read on the same store, so every settlement's rows and
    its messages commit in one place. ``--role`` names the role's queue (default ``inbox``); ``--batch-id`` settles
    exactly one replied batch."""
    from engine import desk as engine_desk
    from engine.seats import batch as seats_batch, queue as seats_queue
    role = args.get("role") or "inbox"
    wanted = args.get("batch_id")
    with (Store.open(room.store.path) if room.store.path is not None else nullcontext(room.store)) as store:
        Mail.ensure(store)
        seats = Seats(store)
        mail = Mail(store, seats, meta=room.meta, clock=room.clock,
                    desk_mirror=getattr(engine_desk, "mirror_mail", None),
                    return_mirror=getattr(seats_batch, "on_mail_returned", None))
        mail.require_live()
        seats.mail = mail
        seats_queue.ensure(store)
        doc = seats_queue.read(store, role)
        replied = sorted(
            (b for b in (doc.get("batches") or {}).values()
             if b.get("state") == "replied" and (wanted is None or b.get("id") == wanted)),
            key=lambda b: str(b.get("id") or ""),
        )
        settled = []
        now = float(room.clock())
        for b in replied:
            said = seats_batch._settle(seats, role, b, now=now,
                                       log=lambda *a, **kw: None, publisher=lambda: None)
            settled.append({"batch_id": b["id"], "result": said})
    return room._answer(data={"role": role, "count": len(settled), "settled": settled})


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


def _decide(room, args):
    """One docket command on this Room's writable store: open, answer, applied, close or the activation backfill."""
    from engine.desk import Desk
    from engine.dk import (DecisionConflict, DecisionNotFound, Docket, StaleHolderOrRevError,
                           UnknownAuthorityError)
    action = args["action"]
    rev = _revision(args["rev"]) if action == "applied" else None   # a word is a bad ask before any write
    store = room.store
    Mail.ensure(store)
    Docket.ensure(store)
    mail = Mail(store, room.seats, meta=room.meta, door=room.door, clock=room.clock)
    docket = Docket(store, mail=mail, desk=Desk(store), meta=room.meta, seats=room.seats, clock=room.clock,
                    holds_fn=lambda scope, **kw: room.holds(scope, **kw)["data"])
    try:
        if action == "open":
            program = _handle(args["program"]) if args.get("program") else None
            decider = args["decider"]
            decision = docket.open(asker=args["asker"], decider=decider, program=program,
                                   message=args.get("message"), key=args.get("key"), refs=_refs(args.get("ref")))
            return room._answer(data={"decision": decision})
        if action == "answer":
            body = _read_text_arg(args["file"])
            answered = docket.answer(args["target"], authority=args["authority"], body=body,
                                     actor_ref=args.get("actor_ref"), by_turn=args.get("by_turn"),
                                     card_ruling_id=args.get("card"), when=args["when"],
                                     key=args.get("key"), refs=_refs(args.get("ref")))
            return room._answer(data=answered)
        if action == "applied":
            caller = args.get("session") or calling_session()
            return room._answer(data=docket.applied(args["target"], rev=rev, caller_session=caller))
        if action == "close":
            why = _read_text_arg(args["why_file"]).strip() if args.get("why_file") else ""
            caller, role = _caller_identity(room)
            by = args.get("by") or role or caller or "manager"
            return room._answer(data=docket.close(args["target"], closing=args["closing"], by=by, why=why))
        applied_mode = bool(args.get("apply"))
        return room._answer(data=docket.backfill_cohort(dry_run=not applied_mode))
    except StaleHolderOrRevError as error:
        code = "superseded_rev" if "revision" in str(error).lower() else "stale_holder"
        return _failure(code, str(error), data={"effective_rev": error.effective_rev,
                                                "effective": error.effective})
    except UnknownAuthorityError as error:
        return _failure("unknown_authority", str(error))
    except DecisionNotFound as error:
        return _failure("not_found", str(error))
    except DecisionConflict as error:
        return _failure("conflict", str(error))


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


# @beacon[
#   id=oc-room@cmd_policy,
#   slice_labels=opc-room-api,opc-program-core,
#   kind=ast,
#   comment=The explicit policy-adoption command: hold-fence the caller, validate the live StageConfiguration with zero writes on doubt, update ConductorState through oc_policy, cache the resolved policy through Meta, then remove only the superseded root stub; reads return the same Room.policy envelope.,
# ]
def _policy_set(room, args):
    """`oc.sh room policy set PROGRAM --stage-config [ap:SC]`: one hold-fenced, validated adoption."""
    import asyncio
    from conductor_fence import require_conductor_hold
    from engine.meta import calling_session
    from engine.store import Store
    from oc_common import WorkflowyHTTP
    from oc_policy import adopt_stage_configuration

    program, stage_config = args.get("program"), args.get("stage_config")
    if not program or not stage_config:
        raise ValueError("policy set requires PROGRAM and --stage-config [ap:SC]")
    require_conductor_hold(program)

    async def adopt():
        async with WorkflowyHTTP() as wf:
            with (Store.open(room.store.path) if room.store.path is not None
                  else nullcontext(room.store)) as store:
                return await adopt_stage_configuration(store, wf, program, stage_config,
                                                       caller=calling_session())

    asyncio.run(adopt())
    return room.policy(program)
def _notes_page(room, args, page):
    """The notes list; --body attaches each listed note's captured body through the single-note read."""
    answer = room.notes(subject=args.get("subject"), subject_kind=args.get("kind"),
                        state=args["state"], include_parts=args["parts"], **page)
    if args["body"] and answer.get("ok"):
        for item in answer.get("items") or ():
            single = room.note(item["subject_kind"], item["subject_id"], include_parts=False,
                               include_captured=True)
            if single.get("ok") and single.get("data") is not None:
                item["captured"] = single["data"].get("captured")
    return answer


def _subject_id(subject, kind):
    """One note subject with its canonical prefix stripped, so the store keeps the bare id."""
    prefix = {"turn": "turn:", "session": "session:", "view_saved": "view:",
              "view_recent": "view:", "program": "program:"}.get(kind)
    if prefix is None:
        raise ValueError(f"not a note subject kind: {kind!r}")
    return subject[len(prefix):] if subject.startswith(prefix) else subject


def _read_parts(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError("--parts-file is a JSON array of note parts")
    return data


def _mark_data(row):
    if row is None:
        return None
    return {"id": row.id, "subject": row.subject, "kind": row.kind, "value": row.value,
            "meta": row.meta, "set_at": row.set_at, "cleared_at": row.cleared_at,
            "version": row.version}


def _note_data(row):
    if row is None:
        return None
    return {"id": row.id, "subject": row.subject, "subject_kind": row.subject_kind,
            "subject_id": row.subject_id, "text": row.text, "captured_sha256": row.captured_sha256,
            "created_at": row.created_at, "updated_at": row.updated_at, "noted_at": row.noted_at,
            "state": row.state, "version": row.version,
            "parts": [{"seq": part.seq, "kind": part.kind,
                       "authorship_source": part.authorship_source, "text": part.text,
                       "source_refs": part.source_refs} for part in row.parts]}


def _view_data(row):
    if row is None:
        return None
    return {"view_id": row.view_id, "root_kind": row.root_kind, "root_ref": row.root_ref,
            "render_spec": row.render_spec, "root_title": row.root_title,
            "root_description": row.root_description, "saved": row.saved, "saved_at": row.saved_at,
            "saved_device": row.saved_device, "last_opened_at": row.last_opened_at,
            "last_device": row.last_device, "created_at": row.created_at,
            "updated_at": row.updated_at, "cleared_at": row.cleared_at, "version": row.version}


def _mark_cli(room, args):
    """mark set|clear|import-legacy|parity: read-only parity, explicit writable writes."""
    from engine.mark import MarkStore
    action = args["action"]
    if action == "parity":
        from engine.mark import migrate
        report = migrate.verify_parity(room.store, library_dir=args.get("library_dir"))
        if report.ok:
            return room._answer(data={"ok": True, "mismatches": [], "counts": report.counts},
                                coverage={"store": "ok"})
        return room._answer(data={"ok": False, "mismatches": list(report.mismatches),
                                  "counts": report.counts}, coverage={"store": "ok"},
                            error=("mark_parity_error",
                                   f"parity mismatch: {'; '.join(report.mismatches[:5])}"))
    if action == "import-legacy":
        from engine.mark import migrate
        dry_run = args["dry_run"]
        with (nullcontext(room.store) if dry_run else Store.open(room.store.path)) as store:
            summary = migrate.import_legacy(store, library_dir=args.get("library_dir"),
                                            lock_dir=args.get("lock_dir"), dry_run=dry_run)
            data = dict(asdict(summary))
            if args["archive_legacy"] and not dry_run:
                data["archive"] = migrate.archive_legacy(store, library_dir=args.get("library_dir"))
        return room._answer(data=data, coverage={"store": "ok"})
    subject, kind = args.get("subject"), args.get("kind")
    if not subject:
        raise ValueError(f"mark {action} needs a subject")
    if not kind:
        raise ValueError(f"mark {action} needs --kind")
    with Store.open(room.store.path) as store:
        marks = MarkStore(store)
        if action == "set":
            row = marks.set_mark(subject, kind, value=args["value"],
                                 expected_version=args.get("expect_version"))
        else:
            row = marks.clear_mark(subject, kind, value=args["value"],
                                   expected_version=args.get("expect_version"))
    return room._answer(data=_mark_data(row), coverage={"store": "ok"})


def _note_cli(room, args):
    """note put|delete: an explicit writable note write with the prefix stripped from the subject."""
    from engine.mark import MarkStore
    action, kind = args["action"], args["kind"]
    subject_id = _subject_id(args["subject"], kind)
    if action == "put":
        if args.get("parts_file"):
            parts = _read_parts(args["parts_file"])
            text = "".join(part.get("text") or "" for part in parts if isinstance(part, dict))
        else:
            source = args.get("file")
            if not source:
                raise ValueError("note put needs --file or --parts-file")
            text, parts = Path(source).read_text(encoding="utf-8"), None
        with Store.open(room.store.path) as store:
            note, outcome = MarkStore(store).put_note(kind, subject_id, text=text, parts=parts,
                                                      expected_version=args.get("expect_version"))
        return room._answer(data={**_note_data(note), "outcome": outcome.outcome},
                            coverage={"store": "ok"})
    with Store.open(room.store.path) as store:
        note = MarkStore(store).delete_note(kind, subject_id,
                                            expected_version=args.get("expect_version"))
    if note is None:
        raise MarkNotFoundError(f"no note for {kind}:{subject_id}")
    return room._answer(data=_note_data(note), coverage={"store": "ok"})


def _view_cli(room, args):
    """view save|forget: an explicit writable view write."""
    from engine.mark import MarkStore
    action = args["action"]
    view_id = args.get("view_id_flag") or args.get("view_id")
    if action == "save":
        spec = None
        if args.get("spec_file"):
            spec = json.loads(Path(args["spec_file"]).read_text(encoding="utf-8"))
            if not isinstance(spec, dict):
                raise ValueError("--spec-file is a JSON object")
        if view_id is None and not (args.get("root_kind") and args.get("root_ref")):
            raise ValueError("view save needs --view-id or --root-kind and --root-ref")
        if view_id is None and spec is None:
            raise ValueError("saving a new view needs --spec-file")
        with Store.open(room.store.path) as store:
            row = MarkStore(store).save_view(view_id=view_id, root_kind=args.get("root_kind"),
                                             root_ref=args.get("root_ref"), render_spec=spec,
                                             root_title=args.get("title"),
                                             root_description=args.get("description"),
                                             expected_version=args.get("expect_version"))
        return room._answer(data=_view_data(row), coverage={"store": "ok"})
    if not view_id:
        raise ValueError("view forget needs a view id")
    with Store.open(room.store.path) as store:
        row = MarkStore(store).forget_view(view_id, remove_recent=args["remove_recent"],
                                           expected_version=args.get("expect_version"))
    if row is None:
        raise MarkNotFoundError(f"no view {view_id}")
    return room._answer(data=_view_data(row), coverage={"store": "ok"})
def _has_table(store, name: str) -> bool:
    """Whether an established table exists, without any admission step."""
    return bool(store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)))


def _plain(value):
    """A dataclass or to_dict() result as JSON-ready data."""
    from dataclasses import asdict, is_dataclass
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if hasattr(value, "to_dict"):
        return value.to_dict()
    return value


def _handover_snapshot(store, scope: str, program: str) -> str | None:
    """The open obligations one program handover inherits, or None when nothing is open; the one shared read-only
    snapshot every binding path uses (WO-6)."""
    from engine.msg.handover import handover_snapshot
    return handover_snapshot(store, scope, program)


def _tenure(room, args):
    """`room tenure`: explicit bind/end/set-report/backfill commands, or one exact-tenure read."""
    action = args["action_or_scope"]
    if action == "bind":
        return _tenure_bind(room, args)
    if action == "end":
        return _tenure_end(room, args)
    if action == "set-report":
        return _tenure_set_report(room, args)
    if action == "backfill":
        return _tenure_backfill(room, args)
    if args.get("arg2") is None:
        raise ValueError("tenure needs a subverb (bind|end|set-report|backfill) or SCOPE NUMBER")
    return room.tenure(action, int(args["arg2"]), sub_ordinal=args.get("sub_ordinal") or "",
                       role=args.get("role"), index_only=bool(args.get("index_only")))


def _tenure_bind(room, args):
    """Bind one tenure, committing any program handover notice in the same transaction and closing the predecessor."""
    from engine.seats import tenures as tenure_crud
    scope, to = args.get("arg2"), args.get("arg3")
    if not scope or not to:
        raise ValueError("tenure bind needs SCOPE SESSION")
    canon = tenure_crud._canon_scope(scope)
    program = canon.startswith("program:")
    role = "conductor" if program else (args.get("role") or None)
    if role is None:
        raise ValueError("tenure bind needs --role for a standing scope")
    notice = _handover_snapshot(room.store, canon, canon[len("program:"):]) if program else None
    previous = tenure_crud.holder(room.store, room.seats.roles, role, scope=canon)
    inputs = {"scope": canon, "role": role, "to": to, "briefs": tuple(args.get("brief") or ()),
              "now": room.clock()}
    for name in ("number", "sub_ordinal", "title", "page", "dock_ap", "record_dock_uuid", "agent", "expect",
                 "expect_session", "ending", "report_ap", "authority", "entry_action", "human_present",
                 "model", "variant"):
        value = args.get(name)
        if value is not None and not (name == "sub_ordinal" and value == ""):
            inputs[name] = value
    if program:
        mail = Mail(room.store, room.seats, meta=room.meta, clock=room.clock)
        inputs["mail_send"] = mail.send
        inputs["handover_notice"] = notice
    bound = tenure_crud.bind(room.store, room.seats.roles, **inputs)
    if previous is not None and previous.session != bound.session:
        try:
            room.door.retire_session(previous.session)
        except Exception:  # noqa: BLE001 — an offline door never undoes the committed bind
            pass
        room.close(previous.session, mode="handover", why=f"handed off to -{bound.number:03d}")
    return room._answer(data=bound.to_dict())


def _tenure_end(room, args):
    """End one open tenure under its compare-and-set, then best-effort rewrite the program root's one-way mirror."""
    from engine.seats import tenures as tenure_crud
    scope = args.get("arg2")
    if not scope:
        raise ValueError("tenure end needs SCOPE")
    canon = tenure_crud._canon_scope(scope)
    role = args.get("role") or ("conductor" if canon.startswith("program:") else None)
    if role is None:
        raise ValueError("tenure end needs --role for a standing scope")
    ended = tenure_crud.end(room.store, room.seats.roles, scope=canon, role=role,
                            expect=args.get("expect"), expect_session=args.get("expect_session"),
                            ending=args.get("ending") or "ended", now=room.clock())
    if canon.startswith("program:"):
        program_handle = canon[len("program:"):]
        try:
            import oc_common
            from engine.seats import mirror as _seats_mirror
            rows = tenure_crud.history(room.store, canon, role="conductor")

            async def _sync():
                async with oc_common.WorkflowyHTTP() as wf:
                    return await _seats_mirror._sync_root_mirror_async(
                        wf, program_handle, rows, store=room.store, scope=canon, now=room.clock()
                    )

            _seats_mirror._run(_sync())
        except Exception:  # noqa: BLE001 — a committed SQLite end never rolls back; the Keeper repairs the mirror
            pass
    return room._answer(data=ended.to_dict())


def _tenure_set_report(room, args):
    """Attach, replace or clear one tenure's Report Anchor Point under version compare-and-set."""
    from engine.seats import tenures as tenure_crud
    scope = args.get("arg2")
    if not scope:
        raise ValueError("tenure set-report needs SCOPE")
    if args.get("number") is None or args.get("report") is None:
        raise ValueError("tenure set-report needs --number N and --report AP")
    canon = tenure_crud._canon_scope(scope)
    role = args.get("role") or ("conductor" if canon.startswith("program:") else None)
    if role is None:
        raise ValueError("tenure set-report needs --role for a standing scope")
    changed = tenure_crud.set_report(room.store, canon, role, int(args["number"]), args["report"],
                                     sub_ordinal=args.get("sub_ordinal") or "",
                                     expected_version=args.get("expected_version"),
                                     overwrite=bool(args.get("overwrite")))
    return room._answer(data=changed.to_dict())


def _call_backfill(function, room, wf, **inputs):
    """Call one P2 backfill operation by the parameter names it declares, binding only real dependencies."""
    import inspect
    offered = {"store": room.store, "roles": room.seats.roles, "seats": room.seats, "meta": room.meta,
               "wf": wf, "workflowy": wf, "client": wf, "now": room.clock(), **inputs}
    positional, keywords = [], {}
    for name, parameter in inspect.signature(function).parameters.items():
        if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            continue
        if name not in offered:
            if parameter.default is parameter.empty:
                raise ValueError(f"tenure backfill: {function.__name__} needs {name!r}")
            continue
        if parameter.kind is parameter.POSITIONAL_ONLY:
            positional.append(offered[name])
        else:
            keywords[name] = offered[name]
    return function(*positional, **keywords)


def _tenure_backfill(room, args):
    """Plan (or apply) P2's one-time root + archive backfill; the module is imported only when this verb runs."""
    try:
        from engine.seats import tenures_backfill
    except ImportError as error:
        raise ValueError(f"tenure backfill needs engine.seats.tenures_backfill (W4-A P2): {error}") from None
    import asyncio
    import inspect
    import oc_common

    async def go():
        async with oc_common.WorkflowyHTTP() as wf:
            plan = _call_backfill(tenures_backfill.plan_backfill, room, wf)
            if inspect.isawaitable(plan):
                plan = await plan
            if not args.get("apply"):
                return plan
            result = _call_backfill(tenures_backfill.apply_backfill, room, wf, plan=plan)
            return await result if inspect.isawaitable(result) else result

    return room._answer(data=_plain(asyncio.run(go())))


def _hand_over(room, args):
    """Hand a standing role to its next holder."""
    from engine.seats import tenures as tenure_crud
    handed = tenure_crud.hand_over(room.store, room.seats.roles, args["role"], to=args["to"],
                                   page=args.get("page"), title=args.get("title"), agent=args.get("agent"),
                                   expect=args.get("expect"), ending=args.get("ending") or "handover",
                                   now=room.clock())
    return room._answer(data=handed.to_dict())


def exit_code(answer, verb=None):
    """One exit code: 2 invalid argument, 4 a missing tenure query, 5 conflict/unread/unauthorized, else 0/1."""

    code = (answer.get("error") or {}).get("code")
    if code == "mail_not_live":
        return 75
    if code == "invalid_argument":
        return 2
    if code == "mark_migration_pending":
        return 75
    if code == "not_found" and verb == "tenure":
        return 4
    if code in ("conflict", "not_found", "mark_parity_error"):
        return 1
    if code in ("unknown_coverage", "unauthorized", "stale_holder", "superseded_rev",
                "unknown_authority", "conflict") or \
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
    elif verb == "batch" and data:
        lines.append(f"batch settle ({data.get('role') or 'inbox'}) · {data.get('count', 0)} settled · as of {at}")
    elif verb == "allocator" and data:
        if "dry_run" in data:
            lines.append(f"allocator import · {'dry run' if data['dry_run'] else 'applied'}"
                         f" · {len(data['policies'])} policies · {len(data['looks'])} looks"
                         f" · {len(data['errors'])} errors")
        else:
            lines.append(f"{data.get('program') or 'global'} · {data['state']}"
                         f" · closed: {', '.join(data['closed_families']) or 'none'}"
                         f" · policy version {data.get('policy_version')} · as of {at}")
    elif verb == "policy" and data:
        obs = data.get("observation") or {}
        lines.append(f"{data.get('program')} · {data.get('kind')} · {data.get('policy_source') or 'no source'}"
                     f" · stage {data.get('stage_config_handle') or 'none'}"
                     f" · {obs.get('status') or 'unknown'} · {data.get('policy_coverage')} · as of {at}")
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
    elif verb == "marks" and answer.get("items") is not None:
        for row in answer["items"]:
            state = f"cleared {_at(row['cleared_at'])}" if row.get("cleared_at") else "active"
            lines.append(f"{row['subject']} · {row['kind']}"
                         + (f" · {row['value']}" if row.get("value") else "")
                         + f" · {state} · v{row['version']}")
        if not answer["items"]:
            lines.append(f"no matching marks · as of {at}")
        if data.get("tag_defs"):
            lines.append("tag definitions · " + ", ".join(
                f"{tag['tag_id']} {tag['name']} ({tag['color']})" for tag in data["tag_defs"]))
    elif verb == "notes" and answer.get("items") is not None:
        for row in answer["items"]:
            text = " ".join((row.get("text") or "").split())[:100]
            lines.append(f"{row['subject_kind']}:{row['subject_id']} · {row['state']}"
                         f" · v{row['version']} · {text or '—'}")
            if row.get("captured") is not None:
                lines.append(f"captured · {len(row['captured'])} chars")
        if not answer["items"]:
            lines.append(f"no matching notes · as of {at}")
    elif verb == "views" and answer.get("items") is not None:
        for row in answer["items"]:
            state = "saved" if row["saved"] else "recent"
            opened = f" · opened {_at(row['last_opened_at'])}" if row.get("last_opened_at") else ""
            lines.append(f"{row['view_id']} · {row['root_kind']}:{row['root_ref']} · {state}{opened}")
        if not answer["items"]:
            lines.append(f"no matching views · as of {at}")
    elif verb in ("mark", "note", "view") and data:
        identity = data.get("subject") or data.get("view_id") or "—"
        detail = data.get("kind") or data.get("subject_kind") or data.get("root_ref") or ""
        state = ("cleared" if data.get("cleared_at") else "active") if verb == "mark" else (
            data.get("state") or ("saved" if data.get("saved") else "ok"))
        lines.append(f"{identity} · {detail} · {state}" if detail else f"{identity} · {state}")
    elif verb == "decisions":
        for row in answer.get("items") or ():
            eff = (f" · effective rev {row['effective_rev']} ({row['effective_authority']})"
                   if row.get("effective_rev") else " · no effective instruction")
            lines.append(f"{row['id']} · {row.get('program') or 'no program'} · decider {row['decider']}"
                         f" · {row['state']}{' · ' + row['closing'] if row.get('closing') else ''}{eff}")
        if answer.get("items") == []:
            lines.append(f"no decisions · as of {at}")
    elif verb == "decision":
        decision = data.get("decision") if isinstance(data, dict) else None
        if decision:
            lines.append(f"{decision['id']} · {decision.get('program') or 'no program'}"
                         f" · decider {decision['decider']} · {_state(decision)} · as of {at}")
        else:
            lines.append(f"ruling not bound to a decision (historical) · as of {at}")
        effective = (data or {}).get("effective")
        if effective:
            lines.append(f"effective revision {effective['about_rev']} · {effective['authority']}")
        for card in (data or {}).get("rulings") or ():
            lines.append(f"  card {card['id']} · {card['outcome']} · {card['state']}")
    elif verb == "cards":
        for row in answer.get("items") or ():
            lines.append(f"{row['id']} · {row.get('outcome')} · {(row.get('item') or {}).get('program') or 'no program'}"
                         f" · decision {row.get('decision_id') or 'none'} · decider {row.get('decider') or '?'}")
        if answer.get("items") == []:
            lines.append(f"no open cards · as of {at}")
    elif verb == "decide" and data:
        decision = data.get("decision") if isinstance(data.get("decision"), dict) else None
        if decision is not None:
            lines.append(f"{decision.get('id')} · decider {decision.get('decider')} · {_state(decision)} · as of {at}")
        message = data.get("message") if isinstance(data.get("message"), dict) else None
        if message is not None and message.get("about_rev") is not None:
            lines.append(f"revision {message['about_rev']}"
                         + (" · fenced: a higher authority stands, nothing was sent" if data.get("fenced") else ""))
        if data.get("restatement"):
            lines.append("restatement: this revision was already applied")
        if "resume_paid" in data:   # the applied answer carries both flags
            lines.append(f"resume owed: {str(bool(data.get('resume_owed'))).lower()}"
                         f" · paid: {str(bool(data['resume_paid'])).lower()}"
                         + (f" · {data['why']}" if data.get("why") else ""))
        if "dry_run" in data:
            lines.append(f"backfill · {'dry run' if data['dry_run'] else 'applied'}"
                         f" · cards {data.get('cards_created')}/{data.get('cards_found')}"
                         f" · waits {data.get('waits_created')}/{data.get('waits_found')}")
    elif holder is not None:
        number = holder.get("number")
        name = f"Conductor -{number:03d}" if number is not None and (
            verb == "program" or str(data.get("canonical") or "").startswith("program:")) else (
                data.get("canonical") or data.get("target") or "holder")
        lines.append(f"holder session:{holder.get('session') or 'none'} · {name} · {_state(holder)} · as of {at}")
        if holder.get("unknown_reason"):
            lines.append(f"unknown_reason={holder['unknown_reason']}")
    elif data and verb in _MAIL_RENDER_VERBS and _is_mail_data(data):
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
    elif verb in ("tenure", "hand-over") and data:
        lines.append(f"tenure {data.get('scope') or 'standing'} · -{int(data.get('number') or 0):03d}"
                     f"{data.get('sub_ordinal') or ''} · session:{data.get('session') or 'none'}"
                     f" · {_state(data)} · as of {at}")
    elif data and verb not in ("socket", "turns", "changes"):
        identity = data.get("canonical") or data.get("address") or (
            f"session:{data.get('id') or data.get('session')}" if data.get("id") or data.get("session") else verb)
        lines.append(f"{identity} · {_state(data)} · {data.get('phase') or 'unknown'} · as of {at}")
    if verb == "session" and data:   # P3b: the card's projected facts, compact and additive beside the summary line
        shown = " · ".join(part for part in (
            f"generation {data['generation']}" if data.get("generation") is not None else "",
            f"account {data['account'].get('label')}" if isinstance(data.get("account"), dict)
            and data["account"].get("label") else "",
            f"manager {data['manager_session']}" if data.get("manager_session") else "",
            f"model {data['display'].get('actual_model')}" if isinstance(data.get("display"), dict)
            and data["display"].get("actual_model") else "") if part)
        if shown:
            lines.append(shown)
        ctx = data.get("context")
        if isinstance(ctx, dict):
            used, window = ctx.get("occupancy_tokens"), ctx.get("window_tokens")
            tokens = f" · {used}/{window}" if isinstance(used, int) and isinstance(window, int) else ""
            lines.append(f"context {ctx.get('state') or 'unknown'}{tokens}")
        drift = data.get("prompt_drift")
        if drift:
            lines.append(f"prompt drift: {', '.join(str(mark) for mark in drift)}")
    if verb == "socket":
        lines.append(f"socket:{data.get('socket') or '?'} · {data.get('program') or 'no program'}"
                     f" · {data.get('status') or 'unknown'} · as of {at}")
    if verb == "turns" and data:
        lines.append(f"session:{data.get('session')} · {data.get('label') or data.get('copy') or 'copy unavailable'}"
                     f" · as of {at}")
    if verb == "changes" and data:
        lines.append(f"changes · head {data.get('head')} · reset {str(data.get('reset')).lower()} · as of {at}")
    for row in answer.get("items") or ():
        if verb in ("programs", "marks", "notes", "views", "decisions", "cards"):
            # their rows are presented whole above, never as session rows
            continue
        if verb == "closes":
            lines.append(f"session:{row['session_id']} · generation {row['generation']} · {row['mode']}"
                         f" · {row['state']} · outstanding {row['release_outstanding']}"
                         f" · {row.get('last_error') or 'no error'} · as of {at}")
            continue
        if verb in _MAIL_RENDER_VERBS:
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
        if answer["error"]["code"] in ("stale_holder", "superseded_rev"):
            effective_rev = (answer.get("data") or {}).get("effective_rev")
            lines.append(f"effective revision: {effective_rev if effective_rev is not None else 'none'}")
    if data.get("redirect"):
        lines.append(data["redirect"])
    lines.extend(f"stale: {reason}" for reason in answer.get("stale") or ())
    if answer.get("next_cursor") is not None:
        lines.append(f"next cursor: {answer['next_cursor']}")
    return "\n".join(lines)


def _failure(code, message, *, data=None):
    return {"ok": code == "unknown_coverage", "as_of": time.time(),
            "coverage": {"store": "silent" if code == "unknown_coverage" else "unknown"},
            "stale": [message] if code == "unknown_coverage" else [], "data": data, "items": None,
            "has_more": False, "next_cursor": None, "error": {"code": code, "message": message}}


# @beacon[
#   id=oc-room@main,
#   slice_labels=opc-room-api,opc-basic,opc-mail,
#   kind=ast,
#   comment=Route read-only Room questions (mark, note and view reads included), the tenure verbs (bind|end|set-report|backfill and one exact tenure read), hand-over, mailbox verbs (mail pending|asks|inherited|M-‹n›|--record-ap|resolve-handover, send, withdraw, answer, resolve), docket reads (decisions, decision D-‹n›|DR-…, cards) and writes (decide open|answer|applied|close|backfill), and room batch settle (every replied batch through batch._settle with one injected Mail over this Room's own writable store), explicit allocator set/import and close/hold/release-hold commands, and explicit mark/note/view writes with the same nine-key envelope. Only explicit command paths open writable stores (mailbox writers and the decide docket bind one writable store to this Room's own Meta, clock and holder reads; tenure bind commits its handover notice in the bind transaction and admits the predecessor's handover close), and every mailbox write is fail-closed on Mail.require_live: mail_not_live exits 75 with nothing queued. Allocator unknown coverage exits 5 with no YAML fallback, typed tenure and mailbox errors keep exit codes (2 invalid_argument, 4 missing tenure, 5 conflict/unauthorized) ahead of the generic store clause, a stale holder, superseded revision or unknown authority exits 5 with the effective revision printed, holds exit 0 on definitive refusal, closes and release-stuck inventories stay indexed reads, health keeps honest unknown or degraded state, and a pending mark migration exits 75.,
# ]
def main(argv=None):
    """Select a reader or explicit command store, dispatch once and retain the uniform envelope."""
    argv = list(sys.argv[1:] if argv is None else argv)
    room, verb, as_json = None, "room", "--json" in argv
    try:
        args = parser().parse_args(argv)
        verb, as_json = args.verb, getattr(args, "json", False)
        action = getattr(args, "action_or_scope", None)
        mutating = verb in ("close", "hold", "release-hold", "decide", "hand-over") or (
            verb == "tenure" and (action in ("bind", "end", "set-report")
                                  or (action == "backfill" and bool(getattr(args, "apply", False)))))
        room = Room.open_commands() if mutating else Room.open()
        answer = dispatch(room, args)
    except MarkMigrationPendingError as error:
        answer = _failure("mark_migration_pending", str(error))
    except MarkConflictError as error:
        answer = _failure("conflict", str(error))
    except MarkNotFoundError as error:
        answer = _failure("not_found", str(error))
    except MarkParityError as error:
        answer = _failure("mark_parity_error", str(error))
    except MailNotLive as error:
        answer = _failure("mail_not_live", str(error))
    except (ValueError, InvalidRecipient, InvalidEnvelope) as error:
        answer = _failure("invalid_argument", str(error))
    except UnauthorizedAction as error:
        answer = _failure("unauthorized", str(error))
    except TenureNotFound as error:
        answer = _failure("not_found", str(error))
    except TenureConflict as error:
        answer = _failure("conflict", str(error))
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
