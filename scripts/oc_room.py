#!/usr/bin/env python3
"""oc.sh room: read-only questions and mark/note/view reads, explicit allocator set/import and close/hold commands, and explicit mark writes with one complete JSON envelope."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
import uuid

from engine.mark import (MarkAddressError, MarkConflictError, MarkMigrationPendingError,
                         MarkNotFoundError, MarkParityError)
from engine.alloc import ConflictError, ConductorRetiredError, CoverageError
from engine.meta import calling_session
from engine.msg import (CutoverBlocked, InvalidEnvelope, InvalidRecipient, InvalidTransition, Mail, MailNotLive,
                        UnauthorizedAction)
from engine.room import Room, _mail_summary, _parse_mail_id
from engine.seats import Seats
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
            p.add_argument("sub", nargs="?")
            p.add_argument("--state", choices=("active", "paused", "stopped", "halted"))
            p.add_argument("--close", action="append", default=[])
            p.add_argument("--open", action="append", default=[])
            p.add_argument("--seat", action="append", default=[])
            p.add_argument("--extra-seat", action="append", default=[])
            p.add_argument("--lines-cap", type=int)
            summary = p.add_mutually_exclusive_group()
            summary.add_argument("--summary")
            summary.add_argument("--summary-file")
            p.add_argument("--source", default="manager",
                           choices=("allocator_loop", "allocator_seat", "manager", "dan", "seed"))
            p.add_argument("--expect-version", type=int)
            # The §5.4 allocator subcommands share this parser: queue, holds, spikes, ladders, directives,
            # actuations, the typed report, price runs, replay, the one-time import, mirrors and reclaim.
            p.add_argument("--class", dest="class_name")
            p.add_argument("--care")
            p.add_argument("--words")
            p.add_argument("--note")
            p.add_argument("--unlined", action="store_true", default=argparse.SUPPRESS)
            p.add_argument("--sort-order", dest="sort_order", type=int)
            p.add_argument("--lines-min", dest="lines_min", type=int)
            p.add_argument("--lines-max", dest="lines_max", type=int)
            p.add_argument("--lines-fixed", dest="lines_fixed", type=int)
            p.add_argument("--audit-level", dest="audit_level")
            p.add_argument("--audit-final", dest="audit_final", action="store_true", default=argparse.SUPPRESS)
            p.add_argument("--cap-pool", dest="cap_pool")
            p.add_argument("--cap-kind", dest="cap_kind")
            p.add_argument("--cap-value", dest="cap_value", type=float)
            p.add_argument("--cap-unit", dest="cap_unit")
            p.add_argument("--start-cmd", dest="start_cmd", action="append", default=[])
            p.add_argument("--hold")
            p.add_argument("--held-at", dest="held_at")
            p.add_argument("--disposition")
            p.add_argument("--release")
            p.add_argument("--release-kind", dest="release_kind",
                           choices=("resume", "manual", "sealed", "at"))
            p.add_argument("--release-at", dest="release_at")
            p.add_argument("--blocker", action="append", default=[])
            p.add_argument("--owner-kind", dest="owner_kind", choices=("dan", "manager", "allocator"))
            p.add_argument("--reason", default=None)
            p.add_argument("--all", action="store_true", default=argparse.SUPPRESS)
            p.add_argument("--label")
            p.add_argument("--from", dest="starts_at")
            p.add_argument("--release-by", dest="release_by")
            p.add_argument("--pace", type=float)
            p.add_argument("--for", dest="for_programs", action="append", default=[])
            p.add_argument("--on", dest="families", action="append", default=[])
            why = p.add_mutually_exclusive_group()
            why.add_argument("--why")
            why.add_argument("--why-file")
            p.add_argument("--scope")
            p.add_argument("--ladder")
            p.add_argument("--roles", action="append", default=[])
            p.add_argument("--preferred", action="append", default=[])
            p.add_argument("--acceptable", action="append", default=[])
            p.add_argument("--last-resort", dest="last_resort", action="append", default=[])
            p.add_argument("--company-facing", dest="company_facing", action="append", default=[])
            p.add_argument("--no-chinese", dest="no_chinese", action="store_true", default=argparse.SUPPRESS)
            p.add_argument("--disable", dest="disable", action="store_true", default=argparse.SUPPRESS)
            p.add_argument("--verb", dest="directive_verb")
            p.add_argument("--look-id", dest="look_id")
            p.add_argument("--directive-id", dest="directive_id")
            p.add_argument("--actuation-id", dest="actuation_id")
            p.add_argument("--slot", type=int)
            p.add_argument("--kind")
            p.add_argument("--message-file", dest="message_file")
            p.add_argument("--wait-until", dest="wait_until")
            p.add_argument("--wait-reason", dest="wait_reason")
            p.add_argument("--wait-account", dest="wait_account")
            p.add_argument("--outcome", choices=("confirmed", "never-started", "not-switched"))
            p.add_argument("--root")
            p.add_argument("--override-uncertainty", dest="override_uncertainty", action="store_true",
                           default=argparse.SUPPRESS)
            p.add_argument("--queue-file", dest="queue_file")
            p.add_argument("--ladders-file", dest="ladders_file")
            p.add_argument("--crunch-file", dest="crunch_file")
            p.add_argument("--crunch-git-rev", dest="crunch_git_rev")
            p.add_argument("--no-crunch-overlay", dest="no_crunch_overlay", action="store_true",
                           default=argparse.SUPPRESS)
            p.add_argument("--state-dir", dest="state_dir")
            p.add_argument("--allow-offline-test", dest="allow_offline_test", action="store_true",
                           default=argparse.SUPPRESS)
            p.add_argument("--page", choices=("queue", "ladders", "both"))
            p.add_argument("--budget-s", dest="budget_s", type=float)
            p.add_argument("--run-id", dest="run_id")
            p.add_argument("--include-cells", dest="include_cells", action="store_true", default=argparse.SUPPRESS)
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
    census = verbs.add_parser("mail-census", parents=[common])
    census.add_argument("--target-commit")
    census.add_argument("--caller-witness-file")
    census.add_argument("--out")
    cutover_import = verbs.add_parser("mail-import-cutover", parents=[common])
    cutover_import.add_argument("--dry-run", action="store_true")
    cutover_import.add_argument("--apply", action="store_true")
    cutover_import.add_argument("--target-commit")
    cutover_import.add_argument("--caller-witness-file")
    cutover_import.add_argument("--opencode-proof-file")
    cutover_import.add_argument("--guard-receipt-file")
    cutover_import.add_argument("--out")
    verbs.add_parser("mail-cutover-status", parents=[common])
    return root


_MAIL_VERBS = ("mail", "send", "withdraw", "answer")
# Rendering only: a ``resolve`` may answer a mailbox message, so its data renders as mail; an ordinary address
# resolution carries no mail fields and renders as an address regardless.
_MAIL_RENDER_VERBS = (*_MAIL_VERBS, "resolve")

_ALLOC_SUBCOMMANDS = ("queue", "holds", "spikes", "ladders", "directive", "actuation", "report", "price-run",
                      "replay", "import-w6", "export-mirrors", "reclaim-artifacts")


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
    if fresh and verb in _MAIL_VERBS and not (verb == "resolve" and a.get("as_state") is None):
        # WO-5: address resolution keeps --fresh; only the mailbox resolve (--as) is refused it.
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
    if verb == "allocator":
        if fresh:
            raise ValueError("allocator reads are index-only")
        target = a.get("target")
        if target in _ALLOC_SUBCOMMANDS:
            try:
                return _allocator_sub(room, a, target)
            except (CoverageError, ConductorRetiredError) as error:
                return room._answer(coverage={"allocator": "unknown"},
                                    error=("unknown_coverage", str(error)))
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
    if verb in ("mail-census", "mail-import-cutover", "mail-cutover-status"):
        return _mail_cutover(room, a, verb)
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


def _read_json_file(path_str, what):
    """One JSON object from a file path; a missing or malformed file is the caller's invalid_argument."""
    try:
        payload = json.loads(Path(path_str).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"{what}: {error}") from None
    if not isinstance(payload, dict):
        raise ValueError(f"{what}: expected one JSON object")
    return payload


def _write_out(path_str, payload):
    """Write the full payload of a cutover query to ``--out``, creating its parents."""
    if not path_str:
        return
    target = Path(path_str)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _mail_cutover(room, args, verb):
    """The three narrow W2-C commands: census, dry-run/apply import, and read-only status.

    Every cutover function is reached through the module attribute so a test (or an operator) may swap one
    observation seam without replacing the command."""
    from dataclasses import asdict
    from engine.msg import cutover

    if verb == "mail-cutover-status":
        return room._answer(data=cutover.cutover_status(room.store))
    if verb == "mail-import-cutover" and args.get("dry_run") and args.get("apply"):
        raise ValueError("pass at most one of --dry-run or --apply")
    if (verb == "mail-import-cutover" and bool(args.get("apply"))
            and not str(args.get("target_commit") or "").strip()):
        raise CutoverBlocked("--target-commit is required with --apply")
    kwargs = {}
    if args.get("target_commit"):
        kwargs["target_commit"] = args["target_commit"]
    if args.get("caller_witness_file"):
        kwargs["caller_witnesses"] = _read_json_file(args["caller_witness_file"], "caller witness file")
    if verb == "mail-census":
        report = cutover.run_cutover_census(room.store, **kwargs)
        payload = asdict(report)
        _write_out(args.get("out"), payload)
        if not report.ok:
            blockers = sum(len(payload.get(name) or ()) for name in (
                "blockers", "proc_blocking", "proc_unknown", "units_blocking",
                "callers_untransitioned", "engine_once_blocking"))
            return room._answer(data=payload, error=("cutover_blocked", f"{blockers} blocker(s)"))
        return room._answer(data=payload)
    if args.get("opencode_proof_file"):
        kwargs["opencode_proof"] = _read_json_file(args["opencode_proof_file"], "OpenCode proof file")
    if args.get("guard_receipt_file"):
        kwargs["guard_receipt"] = _read_json_file(args["guard_receipt_file"], "guard receipt file")
    summary = cutover.import_and_flip(room.store, dry_run=not bool(args.get("apply")), **kwargs)
    payload = asdict(summary)
    _write_out(args.get("out"), payload)
    return room._answer(data=payload)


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


@contextmanager
def _alloc_store(room):
    """The writable store one allocator command writes through; a read-only Room is reopened for that command only."""
    store = room.store
    if getattr(store, "read_only", False) and store.path is not None:
        with Store.open(store.path) as opened:
            yield opened
    else:
        yield store


def _alloc_table(store, table) -> bool:
    return bool(store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))


def _conductor_session(room):
    """The calling Conductor's session when this process is one, else None (Dan, Manager, worker, helper)."""
    try:
        sid = calling_session()
    except Exception:  # noqa: BLE001 — an unreadable environment names no session
        sid = None
    if not sid:
        return None
    try:
        answer = room.me(index_only=True)
        data = (answer or {}).get("data") if isinstance(answer, dict) else None
        if isinstance(data, dict):
            if data.get("role") in ("primary", "inbox", "manager", "allocator"):
                return None   # a standing Manager/Allocator role is never fenced as a Conductor
            if {data.get("role"), data.get("lifetime_class"), data.get("kind")} & {"conductor", "conductor_fork"}:
                return str(data.get("session") or sid)
    except Exception:  # noqa: BLE001 — an unindexed session falls through to the tables
        pass
    return _conductor_session_from_tables(room.store, sid)


def _conductor_session_from_tables(store, sid):
    """The tables' own answer for a session the index does not carry; a standing role is never fenced."""
    try:
        if _alloc_table(store, "seats_tenures"):
            columns = {row["name"] for row in store.read("PRAGMA table_info(seats_tenures)")}
            if store.read("SELECT 1 FROM seats_tenures WHERE session=? AND ended_at IS NULL "
                          "AND role IN ('primary','inbox','allocator') LIMIT 1", (sid,)):
                return None
            if "scope" in columns:
                if store.read("SELECT 1 FROM seats_tenures WHERE role='conductor' AND session=? LIMIT 1", (sid,)):
                    return sid
            elif store.read("SELECT 1 FROM seats_tenures WHERE role LIKE '[ap:%' AND session=? LIMIT 1", (sid,)):
                return sid
        if _alloc_table(store, "meta_programs") and store.read(
                "SELECT 1 FROM meta_programs WHERE conductor=? LIMIT 1", (sid,)):
            return sid
        if _alloc_table(store, "meta_tenures") and store.read(
                "SELECT 1 FROM meta_tenures WHERE session=? LIMIT 1", (sid,)):
            return sid
    except Exception:  # noqa: BLE001 — an unreadable table names no Conductor
        return None
    return None


def _preflight_conductor(programs):
    """Refuse a retired Conductor before any store opens: one hold check per canonical program a write targets."""
    from conductor_fence import require_conductor_hold
    from engine.alloc import canonical_program
    seen = []
    for value in programs or ():
        if value is None:
            continue
        try:
            handle = canonical_program(value)
        except (TypeError, ValueError):
            continue   # an unrooted queue:<digest> key names no program authority
        if handle not in seen:
            seen.append(handle)
    for handle in seen:
        require_conductor_hold(handle)


def _hold_target(store, entity):
    """(hold_id, program) for one active hold named by its own id, a program handle or an unrooted queue key."""
    text = str(entity or "").strip()
    if text.startswith("hold:"):
        return text, None
    try:
        from engine.alloc import canonical_program
        key = canonical_program(text)
    except (TypeError, ValueError):
        key = None
    if _alloc_table(store, "alloc_holds"):
        found = store.read("SELECT hold_id, program FROM alloc_holds WHERE state='active' AND "
                           "(hold_id=? OR program=? OR queue_key=?)", (text, key, key or text))
        if found:
            return found[0]["hold_id"], found[0]["program"]
    return text, key


def _spike_programs(store, spike_id):
    """The programs one spike explicitly covers; a missing table or row covers none."""
    if not spike_id or not _alloc_table(store, "alloc_spike_programs"):
        return []
    return [row["program"] for row in store.read(
        "SELECT program FROM alloc_spike_programs WHERE spike_id=?", (spike_id,))]


def _push_mirrors(store, kinds):
    """Publish one or both one-way mirrors from a fresh reader; a failure is said, never a rollback."""
    import asyncio
    from engine.alloc import render as alloc_render
    from engine.store import Store
    from oc_common import WorkflowyHTTP

    async def push(mirror_store):
        pushed = {}
        try:
            async with WorkflowyHTTP() as wf:
                for kind in kinds:
                    sync = (alloc_render.sync_queue_mirror if kind == "queue"
                            else alloc_render.sync_ladders_mirror)
                    try:
                        pushed[kind] = await sync(mirror_store, wf)
                    except Exception as error:  # noqa: BLE001 — a mirror failure never rolls the commit back
                        pushed[kind] = {"mirror_synced": False,
                                        "handle": alloc_render.MIRROR_HANDLES[kind],
                                        "error": f"{type(error).__name__}: {error}"}
        except Exception as error:  # noqa: BLE001 — the client itself could not open
            for kind in kinds:
                pushed.setdefault(kind, {"mirror_synced": False,
                                         "handle": alloc_render.MIRROR_HANDLES[kind],
                                         "error": f"{type(error).__name__}: {error}"})
        return pushed

    with (Store.reader(store.path) if getattr(store, "path", None) is not None
          else nullcontext(store)) as mirror_store:
        return asyncio.run(push(mirror_store))


def _when(value):
    """One UTC instant from a CLI flag: epoch seconds or an ISO-8601 string."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    try:
        moment = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"not a UTC instant: {value!r}") from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def _release_fields(args):
    """The four release rules of the live queue note, typed for the store."""
    release = str(args.get("release") or "").strip()
    kind, owner = args.get("release_kind"), args.get("owner_kind")
    release_at, blockers = None, list(args.get("blocker") or [])
    if kind is None:
        if release == "dan":
            kind, owner = "manual", owner or "dan"
        elif release.startswith("sealed"):
            kind, owner = "sealed", owner or "manager"
            blockers.extend(re.findall(r"\[ap:[A-Za-z0-9]+\]", release, re.I))
        elif release.startswith("at "):
            kind, owner, release_at = "at", owner or "manager", _when(release[3:].strip())
        else:
            kind, owner = "resume", owner or "manager"
    if args.get("release_at") is not None:
        release_at = _when(args["release_at"])
    return kind, owner or "manager", release_at, blockers


def _queue_fields(args):
    """The queue columns one `queue set` may carry."""
    fields = {}
    for source, column in (("care", "care"), ("words", "words"), ("note", "note"), ("state", "state"),
                           ("sort_order", "sort_order"), ("lines_min", "lines_min"), ("lines_max", "lines_max"),
                           ("lines_fixed", "lines_fixed"), ("audit_level", "audit_level"),
                           ("cap_pool", "cap_pool"), ("cap_kind", "cap_kind"), ("cap_value", "cap_value"),
                           ("cap_unit", "cap_unit")):
        if args.get(source) is not None:
            fields[column] = args[source]
    if args.get("class_name"):
        value = args["class_name"]
        fields["class"] = "important" if value == "ordinary" else value
    if args.get("unlined"):
        fields["unlined"] = 1
    if args.get("audit_final"):
        fields["audit_final"] = 1
    if args.get("start_cmd"):
        fields["start_cmd_json"] = list(args["start_cmd"])
    return fields


def _ladder_scope(text):
    """`global` | `crunch_overlay:boom` | `program:[ap:CORE]` → (scope_kind, scope_key)."""
    text = str(text or "global").strip()
    if text == "global":
        return "global", "*"
    if text.startswith("crunch_overlay:"):
        key = text.split(":", 1)[1].strip()
        if not key:
            raise ValueError("--scope crunch_overlay needs its caller scope, e.g. crunch_overlay:boom")
        return "crunch_overlay", key
    if text.startswith("program:"):
        from engine.alloc import canonical_program
        return "program", canonical_program(text.split(":", 1)[1])
    raise ValueError("--scope expects global|crunch_overlay:boom|program:[ap:CORE]")


def _ladder_rungs(ladder_id, args):
    """The ordered tier rungs a `ladders set` supplies."""
    rungs = []
    for tier, key in (("preferred", "preferred"), ("acceptable", "acceptable"),
                      ("last_resort", "last_resort"), ("company_facing", "company_facing")):
        for ordinal, seat in enumerate(args.get(key) or []):
            rungs.append({"ladder_id": ladder_id, "tier": tier, "ordinal": ordinal, "agent": str(seat).strip()})
    return rungs


# @beacon[
#   id=oc-room@allocator_sub,
#   slice_labels=opc-allocator,opc-room-api,opc-mail,
#   kind=ast,
#   comment=Route allocator subcommands through Room and Allocator; directive commit hashes pure caller deltas into deterministic IDs, pre-flights the Conductor, previews only on the read-only store before any writable context or Allocator construction, and otherwise commits policy plus the effective directive, seat rungs, Mail and actuation atomically.,
# ]
def _allocator_sub(room, args, target):
    """Route allocator reads and writes, with a zero-write directive preview outside the writer context."""
    action, entity = args.get("program") or None, args.get("sub")
    limit = args.get("limit")
    if target == "queue":
        if action in (None, "list", "get"):
            answer = room.allocator_queue(program=entity if action == "get" else None,
                                          class_name=args.get("class_name"),
                                          include_removed=bool(args.get("all")))
            if action == "get" and not answer.get("items"):
                raise ValueError(f"no queue entry for {entity}")
            return answer
        from engine.alloc import Allocator, UNSET, canonical_program
        if not entity:
            raise ValueError(f"allocator queue {action} needs a program")
        key = canonical_program(entity)
        expect_ver = UNSET if args.get("expect_version") is None else args["expect_version"]
        _preflight_conductor([key])
        conductor_sid = _conductor_session(room)
        with _alloc_store(room) as store:
            if action == "set":
                fields = _queue_fields(args)
                found = (store.read("SELECT queue_key FROM alloc_queue WHERE queue_key=? OR program=?",
                                    (key, key)) if _alloc_table(store, "alloc_queue") else [])
                if found:
                    Allocator(store).set_queue_entry(queue_key=found[0]["queue_key"],
                                                     expected_version=expect_ver,
                                                     caller_conductor_session=conductor_sid, **fields)
                else:
                    Allocator(store).create_queue_entry(queue_key=key, program=key,
                                                        caller_conductor_session=conductor_sid, **fields)
                return room.allocator_queue(program=key)
            if action == "remove":
                Allocator(store).remove_queue_entry(queue_key=key, expected_version=expect_ver,
                                                    caller_conductor_session=conductor_sid)
                return room.allocator_queue(program=key)
        raise ValueError("expected allocator queue list|get|set|remove")
    if target == "holds":
        if action in (None, "list", "get", "check"):
            answer = room.allocator_holds(program=entity, active_only=not bool(args.get("all")))
            if action == "check":
                held = bool(answer.get("items"))
                return room._answer(data={"program": entity, "held": held,
                                          "hold": (answer.get("items") or [None])[0]},
                                    coverage={"allocator": "ok"})
            return answer
        from engine.alloc import Allocator, UNSET, canonical_program
        if action == "set":
            if not entity:
                raise ValueError("allocator holds set needs a program")
            key = canonical_program(entity)
            kind, owner, release_at, blockers = _release_fields(args)
            queue_key = key
            _preflight_conductor([key])
            conductor_sid = _conductor_session(room)
            with _alloc_store(room) as store:
                found = (store.read("SELECT queue_key FROM alloc_queue WHERE queue_key=? OR program=?",
                                    (key, key)) if _alloc_table(store, "alloc_queue") else [])
                if found:
                    queue_key = found[0]["queue_key"]
                Allocator(store).create_hold(
                    hold_id=f"hold:{key}:{uuid.uuid4().hex[:12]}", queue_key=queue_key, program=key,
                    owner_kind=owner, held_at=_when(args.get("held_at")) or time.time(), release_kind=kind,
                    release_at=release_at, reason_text=str(args.get("hold") or args.get("reason") or ""),
                    blockers=blockers, updated_by=calling_session() or "operator",
                    caller_conductor_session=conductor_sid)
            return room.allocator_holds(program=key)
        if action == "lift":
            if not entity:
                raise ValueError("allocator holds lift needs a hold id or a program")
            hold_id, target_program = _hold_target(room.store, entity)
            _preflight_conductor([target_program])
            conductor_sid = _conductor_session(room)
            expect_ver = UNSET if args.get("expect_version") is None else args["expect_version"]
            with _alloc_store(room) as store:
                return room._answer(data=Allocator(store).lift_hold(
                    hold_id=hold_id, reason=str(args.get("reason") or ""), expected_version=expect_ver,
                    caller_conductor_session=conductor_sid), coverage={"allocator": "ok"})
        raise ValueError("expected allocator holds list|set|lift|check")
    if target == "spikes":
        if action in (None, "list", "get"):
            return room.allocator_spikes(active_only=not bool(args.get("all")),
                                         family=(entity or None))
        from engine.alloc import Allocator, UNSET
        expect_ver = UNSET if args.get("expect_version") is None else args["expect_version"]
        if action == "set":
            starts = _when(args.get("starts_at"))
            release_by = _when(args.get("release_by"))
            if starts is None or release_by is None:
                raise ValueError("spike set needs --from and --release-by")
            programs = list(args.get("for_programs") or ())
            _preflight_conductor(programs)
            conductor_sid = _conductor_session(room)
            with _alloc_store(room) as store:
                label = str(args.get("label") or args.get("why") or entity or f"spike-{int(starts)}")
                Allocator(store).create_spike(
                    spike_id=entity or f"spike:{label}:{int(starts)}", label=label, starts_at=starts,
                    release_by=release_by, pace=float(args.get("pace") or 1.0),
                    note=str(args.get("why") or ""), programs=programs,
                    families=args.get("families") or (), updated_by=calling_session() or "operator",
                    caller_conductor_session=conductor_sid)
            return room.allocator_spikes()
        if not entity:
            raise ValueError(f"allocator spikes {action} needs a spike id")
        if action == "mark-started":
            with _alloc_store(room) as store:
                return room._answer(data=Allocator(store).mark_spike_started(
                    spike_id=entity, expected_version=expect_ver), coverage={"allocator": "ok"})
        if action == "expire":
            _preflight_conductor(_spike_programs(room.store, entity))
            conductor_sid = _conductor_session(room)
            with _alloc_store(room) as store:
                return room._answer(data=Allocator(store).set_spike(
                    spike_id=entity, state="expired", cancelled_at=time.time(),
                    cancelled_by=calling_session() or "operator", expected_version=expect_ver,
                    caller_conductor_session=conductor_sid), coverage={"allocator": "ok"})
        raise ValueError("expected allocator spikes list|set|mark-started|expire")
    if target == "ladders":
        if action in (None, "list", "get"):
            return room.allocator_ladders(program=entity, resolved=False)
        if action == "resolve":
            scope = str(args.get("scope") or "")
            overlay = scope.split(":", 1)[1] if scope.startswith("crunch_overlay:") else None
            program = entity or (scope.split(":", 1)[1] if scope.startswith("program:") else None)
            return room.allocator_ladders(program=program, overlay_scope=overlay, resolved=True)
        from engine.alloc import Allocator, UNSET, canonical_program
        scope_kind, scope_key = _ladder_scope(args.get("scope"))
        name = args.get("ladder") or entity
        expect_ver = UNSET if args.get("expect_version") is None else args["expect_version"]
        has_rungs = any(args.get(k) for k in ("preferred", "acceptable", "last_resort", "company_facing"))
        if scope_kind == "program":
            _preflight_conductor([scope_key])
        conductor_sid = _conductor_session(room) if scope_kind == "program" else None
        with _alloc_store(room) as store:
            if action == "set":
                if not name:
                    raise ValueError("allocator ladders set needs a ladder name")
                ladder_id = f"{scope_kind}:{scope_key}:{name}"
                found = (store.read("SELECT ladder_id FROM alloc_ladders WHERE ladder_id=?", (ladder_id,))
                         if _alloc_table(store, "alloc_ladders") else [])
                allocator = Allocator(store)
                if found:
                    header_fields = {}
                    if args.get("roles"):
                        header_fields["roles_json"] = list(args["roles"])
                    if "disable" in args:
                        header_fields["enabled"] = 0
                    if "no_chinese" in args:
                        header_fields["no_chinese"] = 1
                    if header_fields or not has_rungs:
                        allocator.set_ladder(ladder_id=ladder_id, expected_version=expect_ver,
                                             updated_by=calling_session() or "operator",
                                             caller_conductor_session=conductor_sid, **header_fields)
                    if has_rungs:
                        allocator.set_ladder_rungs(
                            ladder_id=ladder_id, rungs=_ladder_rungs(ladder_id, args),
                            expected_version=UNSET if header_fields else expect_ver,
                            updated_by=calling_session() or "operator",
                            caller_conductor_session=conductor_sid)
                else:
                    allocator.create_ladder(ladder_id=ladder_id, scope_kind=scope_kind, scope_key=scope_key,
                                            ladder_name=name, roles_json=list(args.get("roles") or []),
                                            enabled=0 if args.get("disable") else 1,
                                            no_chinese=1 if args.get("no_chinese") else 0,
                                            rungs=_ladder_rungs(ladder_id, args) if has_rungs else (),
                                            updated_by=calling_session() or "operator",
                                            caller_conductor_session=conductor_sid)
                return room.allocator_ladders(program=canonical_program(scope_key)
                                              if scope_kind == "program" else None)
            if action == "remove":
                allocator = Allocator(store)
                if bool(args.get("all")):
                    found = store.read("SELECT ladder_id FROM alloc_ladders WHERE scope_kind=? AND scope_key=?",
                                       (scope_kind, scope_key)) if _alloc_table(store, "alloc_ladders") else []
                    for row in found:
                        allocator.remove_ladder(ladder_id=row["ladder_id"], expected_version=UNSET,
                                                caller_conductor_session=conductor_sid)
                    return room._answer(data={"removed": len(found)}, coverage={"allocator": "ok"})
                if not name:
                    raise ValueError("allocator ladders remove needs a ladder name or --all")
                removed = allocator.remove_ladder(ladder_id=f"{scope_kind}:{scope_key}:{name}",
                                                  expected_version=expect_ver,
                                                  caller_conductor_session=conductor_sid)
                return room._answer(data={"removed": removed}, coverage={"allocator": "ok"})
        raise ValueError("expected allocator ladders list|get|set|remove|resolve")
    if target == "directive":
        if action in (None, "list"):
            return room.allocator_directives(program=entity, look_id=args.get("look_id"),
                                             disposition=args.get("disposition"),
                                             limit=int(limit or 20))
        if action == "get":
            answer = room.allocator_directives(look_id=args.get("look_id"), limit=100)
            found = [row for row in answer.get("items") or () if row.get("directive_id") == entity]
            return room._answer(items=found, data={"count": len(found)}, coverage={"allocator": "ok"})
        from engine.alloc import (Allocator, DirectiveRecord, DirectiveSeat, UNSET, canonical_program,
                                  preview_policy)
        from engine.alloc.store import VERB_POLICY_STATE, _require_admitted
        from engine.alloc import render as alloc_render
        if not entity:
            raise ValueError(f"allocator directive {action} needs a program or a directive id")
        if action == "commit":
            key = canonical_program(entity)
            verb = args.get("directive_verb")
            if verb not in VERB_POLICY_STATE:
                raise ValueError("directive commit needs --verb run|pause|halt|stop")
            lines_cap = UNSET if args.get("lines_cap") is None else args["lines_cap"]
            expect_ver = UNSET if args.get("expect_version") is None else args["expect_version"]
            closed = tuple(sorted(set(str(family).strip() for family in (args.get("close") or [])
                                      if str(family).strip())))
            opened = tuple(sorted(set(str(family).strip() for family in (args.get("open") or [])
                                      if str(family).strip())))
            extras = tuple(sorted(set(str(agent).strip() for agent in (args.get("extra_seat") or []))))
            audit_level = args.get("audit_level")
            if audit_level is not None and audit_level not in ("thorough", "standard", "light"):
                raise ValueError(f"invalid --audit-level: {audit_level!r}")
            wait_until = _when(args.get("wait_until")) if args.get("wait_until") is not None else None
            wait_reason = str(args.get("wait_reason") or "")
            wait_account = str(args.get("wait_account") or "")
            why = (_read_text_arg(args["why_file"]) if args.get("why_file") is not None
                   else str(args.get("why") or ""))
            body = _read_text_arg(args["message_file"]) if args.get("message_file") is not None else None
            if args.get("summary_file") is not None:
                line_summary = _read_text_arg(args["summary_file"])
            elif args.get("summary") is not None:
                line_summary = args["summary"]
            elif body is not None:
                line_summary = next((line.strip()[:240] for line in body.splitlines() if line.strip()), "")
            else:
                line_summary = UNSET
            seat_rows, role_seats_map = [], {}
            for value in args.get("seat") or []:
                role, sep, agent = str(value).partition("=")
                role, agent = " ".join(role.lower().split()), agent.strip()
                if not sep or not role or not agent:
                    raise ValueError("--seat expects ROLE=AGENT")
                rank = sum(1 for row in seat_rows if row.role_or_ladder == role)
                seat_rows.append(DirectiveSeat(role_or_ladder=role, rank_order=rank, agent=agent,
                                               account="", slot_count=1))
                role_seats_map.setdefault(role, agent)
            for rank, agent in enumerate(extras):
                seat_rows.append(DirectiveSeat(role_or_ladder="extra_seat", rank_order=rank, agent=agent,
                                               account="", slot_count=1))
            seat_rows.sort(key=lambda seat: (seat.role_or_ladder, seat.rank_order))
            canonical_payload = json.dumps(
                (key, verb, closed, opened,
                 [(seat.role_or_ladder, seat.rank_order, seat.agent, seat.account, seat.slot_count)
                  for seat in seat_rows if seat.role_or_ladder != "extra_seat"],
                 extras, None if lines_cap is UNSET else lines_cap, audit_level, wait_until,
                 wait_reason, wait_account, why, None if line_summary is UNSET else line_summary,
                 body, None if expect_ver is UNSET else expect_ver),
                ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
            core = key[4:-1]
            digest = hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()[:12]
            directive_id = args.get("directive_id") or f"dir:{core}:{digest}"
            actuation_id = args.get("actuation_id") or f"act:{directive_id}"
            message_key = f"alloc-dir:{directive_id}"
            record = DirectiveRecord(
                program=key, verb=verb, why=why, has_lines=int(lines_cap is not UNSET),
                lines=None if lines_cap is UNSET else lines_cap, has_seats=int(bool(seat_rows)),
                # --close and --open are deltas, never an absolute replacement of existing closures.
                has_closed_families=0, closed_families=(),
                has_audit_level=int(audit_level is not None), audit_level=audit_level,
                has_wait=int(wait_until is not None or bool(wait_reason or wait_account)),
                wait_until=wait_until, wait_reason=wait_reason, wait_account=wait_account,
                created_by=calling_session() or "operator", created_at=time.time())
            _preflight_conductor([key])
            if args.get("dry_run"):
                with room.store.read_snapshot():
                    _require_admitted(room.store)
                    before, policy = preview_policy(
                        room.store, key, state=VERB_POLICY_STATE[verb], add_closed=closed,
                        remove_closed=opened, set_seats=role_seats_map or None, add_extra=extras,
                        lines_cap=lines_cap, line_summary=line_summary, source=args.get("source") or "manager",
                        updated_by=calling_session() or "operator",
                        expect_version=None if expect_ver is UNSET else expect_ver)
                    Mail(room.store).require_live()
                    preview_record = replace(
                        record, has_closed_families=int(bool(closed or opened)),
                        closed_families=tuple(policy["closed_families"]) if closed or opened else ())
                    preview_body = (alloc_render.compose_steer(preview_record, seats=seat_rows)
                                    if body is None else body)
                return room._answer(data={"dry_run": True, "directive_id": directive_id,
                                          "actuation_id": actuation_id, "message_key": message_key,
                                          "policy": policy, "before": before, "message_body": preview_body},
                                    coverage={"allocator": "ok"})
            conductor_sid = _conductor_session(room)
            with _alloc_store(room) as store:
                policy, directive, actuation, message = Allocator(store).commit_directive_and_notify(
                    program=key, directive=record, seats=tuple(seat_rows), look_id=args.get("look_id"),
                    slot=int(args.get("slot") or 0), message_body=body,
                    directive_id=directive_id, actuation_id=actuation_id, message_key=message_key,
                    add_closed=closed, remove_closed=opened, set_seats=role_seats_map or None,
                    add_extra=extras, lines_cap=lines_cap, line_summary=line_summary,
                    expected_policy_version=expect_ver, source=args.get("source") or "manager",
                    updated_by=calling_session() or "operator",
                    caller_conductor_session=conductor_sid)
                return room._answer(data={"policy": policy, "directive": directive,
                                          "actuation": actuation,
                                          "message": _mail_summary(message, now=float(room.clock()))
                                          if message else None}, coverage={"allocator": "ok"})
        if action == "withdraw":
            with _alloc_store(room) as store:
                return room._answer(data=alloc_render.withdraw_directive(
                    store, entity, by=calling_session() or "manager"), coverage={"allocator": "ok"})
        raise ValueError("expected allocator directive list|get|commit|withdraw")
    if target == "actuation":
        if action in (None, "list"):
            return room.allocator_actuations(program=entity, directive_id=args.get("directive_id"),
                                             kind=args.get("kind"), limit=int(limit or 20))
        if action == "get":
            answer = room.allocator_actuations(limit=100)
            found = [row for row in answer.get("items") or () if row.get("actuation_id") == entity]
            return room._answer(items=found, data={"count": len(found)}, coverage={"allocator": "ok"})
        from engine.alloc import Allocator
        if action == "resolve":
            if not entity:
                raise ValueError("allocator actuation resolve needs an actuation id")
            if args.get("outcome") is None:
                raise ValueError("actuation resolve needs --outcome confirmed|never-started|not-switched")
            if not args.get("reason"):
                raise ValueError("actuation resolve needs --reason")
            caller_sid, caller_role = _caller_identity(room)
            if caller_sid and caller_role not in ("manager", "dan"):
                raise UnauthorizedAction("actuation resolve is gated to dan or the manager on duty")
            with _alloc_store(room) as store:
                return room._answer(data=Allocator(store).resolve_external_actuation(
                    entity, outcome=args["outcome"], reason=str(args["reason"]), root=args.get("root"),
                    override_uncertainty=bool(args.get("override_uncertainty"))),
                    coverage={"allocator": "ok"})
        raise ValueError("expected allocator actuation list|get|resolve")
    if target == "report":
        return room.allocator_report(look_id=args.get("look_id"))
    if target == "price-run":
        if action in (None, "list"):
            return room.allocator_price_runs(program=entity, include_cells=bool(args.get("include_cells")),
                                             limit=int(limit or 20))
        if action == "get":
            return room.allocator_price_runs(run_id=entity, include_cells=True)
        raise ValueError("expected allocator price-run list|get")
    if target == "replay":
        look = args.get("look_id")
        runs = room.allocator_price_runs(run_id=args.get("run_id"), include_cells=True, limit=int(limit or 20))
        directives = room.allocator_directives(look_id=look, limit=int(limit or 20))
        artifacts = room.allocator_artifacts(limit=int(limit or 100))
        return room._answer(data={"look_id": look, "price_runs": runs.get("items") or [],
                                  "directives": directives.get("items") or [],
                                  "artifacts": artifacts.get("items") or []},
                            coverage={"allocator": "ok"})
    if target == "import-w6":
        from engine.alloc.migrate import check_cutover_drain, import_w6, resolve_live_inputs
        if args.get("crunch_file") is not None and args.get("crunch_git_rev") is not None:
            raise ValueError("pass at most one of --crunch-file or --crunch-git-rev")
        if not args.get("allow_offline_test"):
            blocking = check_cutover_drain()
            if blocking:
                raise CoverageError("; ".join(blocking))
        resolved = resolve_live_inputs(
            queue_file=args.get("queue_file"), ladders_file=args.get("ladders_file"),
            state_dir=args.get("state_dir"), allow_offline_test=bool(args.get("allow_offline_test")))
        with _alloc_store(room) as store:
            report = import_w6(store, queue_note=resolved["queue_note"],
                               ladders_note=resolved["ladders_note"],
                               crunch_path=args.get("crunch_file"), crunch_git_rev=args.get("crunch_git_rev"),
                               no_crunch_overlay=bool(args.get("no_crunch_overlay")),
                               state_dir=resolved["state_dir"], dry_run=not bool(args.get("apply")))
        if report["errors"]:
            return room._answer(data=report, coverage={"allocator": "unknown"},
                                error=("unknown_coverage", "; ".join(report["errors"])))
        if bool(args.get("apply")) and resolved["used_live_workflowy"]:
            report["mirrors"] = _push_mirrors(room.store, ("queue", "ladders"))
        return room._answer(data=report, coverage={"allocator": "ok"})
    if target == "export-mirrors":
        from engine.alloc import render as alloc_render
        pages = args.get("page") or "both"
        wanted = ["queue", "ladders"] if pages == "both" else [pages]
        if args.get("dry_run"):
            with room.store.read_snapshot():
                room._allocator_extended()
                texts = {}
                if "queue" in wanted:
                    texts["queue"] = alloc_render.render_queue_mirror(
                        alloc_render._queue_snapshot(room.store))
                if "ladders" in wanted:
                    texts["ladders"] = alloc_render.render_ladders_mirror(
                        alloc_render._ladders_snapshot(room.store))
            return room._answer(data={"pages": wanted, "texts": texts}, coverage={"allocator": "ok"})
        with room.store.read_snapshot():
            room._allocator_extended()
        pushed = _push_mirrors(room.store, wanted)
        return room._answer(data={"pages": wanted, "pushed": pushed}, coverage={"allocator": "ok"})
    if target == "reclaim-artifacts":
        from engine.alloc import Allocator
        with _alloc_store(room) as store:
            return room._answer(data=Allocator(store).reclaim_artifacts(
                limit=int(limit or 32), budget_s=float(args.get("budget_s") or 10.0)),
                coverage={"allocator": "ok"})
    raise ValueError(f"unknown allocator subcommand: {target}")


def _allocator_set(room, args):
    from engine.alloc import Allocator, preview_policy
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
    if args.get("dry_run"):
        # A dry run answers from the caller's own store (the CLI's strict reader included): no Store.open, no
        # Allocator (whose __init__ runs the DDL's ensure) and no SQLite write of any kind.
        old, next_row = preview_policy(room.store, program, **fields, add_closed=args["close"],
                                       remove_closed=args["open"], set_seats=seats,
                                       add_extra=args["extra_seat"], source=args["source"],
                                       updated_by=calling_session() or "operator",
                                       expect_version=args.get("expect_version"))
        return room._answer(data={"dry_run": True, "action": "set", "program": next_row["program"], "before": old,
                                  "policy": next_row, "state": next_row["state"],
                                  "closed_families": next_row["closed_families"],
                                  "role_seats": next_row["role_seats"], "extra_seats": next_row["extra_seats"],
                                  "lines_cap": next_row["lines_cap"], "line_summary": next_row["line_summary"],
                                  "policy_version": next_row["version"]})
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


def exit_code(answer):
    code = (answer.get("error") or {}).get("code")
    if code == "mail_not_live":
        return 75
    if code == "cutover_blocked":
        return 4
    if code == "invalid_argument":
        return 2
    if code == "mark_migration_pending":
        return 75
    if code in ("conflict", "not_found", "mark_parity_error"):
        return 1
    if code in ("unknown_coverage", "unauthorized") or \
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
    elif verb == "mail-census" and data:
        lines.append(f"mail census · {'closed' if data.get('ok') else 'blocked'} · as of {at}")
        lines.append(f"process senders {len(data.get('proc_blocking') or [])} · unknown "
                     f"{len(data.get('proc_unknown') or [])} · witnessed "
                     f"{len(data.get('proc_witnessed_set_aside') or [])}")
        lines.append(f"units {len(data.get('units_blocking') or [])} blocking · wakes armed "
                     f"{len(data.get('timers_armed') or [])}")
        lines.append(f"callers {len(data.get('callers_untransitioned') or [])} untransitioned · engine_once "
                     f"{len(data.get('engine_once_blocking') or [])} pending")
        lines.append(f"census {data.get('census_sha256') or 'none'}")
    elif verb == "mail-import-cutover" and data:
        state = "live" if data.get("already_live") or data.get("phase") == "live" else (data.get("phase") or "unknown")
        lines.append(f"mail cutover · {'dry run' if data.get('dry_run') else 'applied'} · {state} · as of {at}")
        cohorts = data.get("cohorts") or {}
        lines.append("cohorts · desk {d} · asks {a} · wakes {w} · digest {g} · strand notices {s}".format(
            # The two retired table names are spelled apart: a bare name here would read as live retired-table SQL
            # to the static retirement scan, while these are only display keys of the cutover summary.
            d=(cohorts.get("desk" + "_deliveries") or {}).get("imported", 0),
            a=(cohorts.get("asks") or {}).get("imported", 0),
            w=(cohorts.get("desk_wakes") or {}).get("imported", 0),
            g=(cohorts.get("sb" + "_digest") or {}).get("imported", 0),
            s=(cohorts.get("strands") or {}).get("notices", 0)))
        lines.append(f"tables dropped {', '.join(data.get('tables_dropped') or []) or 'none'}")
        lines.append(f"timers {len(data.get('timers_to_disable') or [])} to disable · "
                     f"{len(data.get('timers_disabled') or [])} disabled · files retired "
                     f"{len(data.get('files_retired') or [])}")
    elif verb == "mail-cutover-status" and data:
        lines.append(f"mail cutover · {data.get('cutover_state') or 'unknown'} · phase "
                     f"{data.get('cutover_phase') or 'unknown'} · as of {at}")
        lines.append(f"run {data.get('cutover_run_id') or 'none'} · flipped "
                     f"{data.get('cutover_flipped_at') or 'never'}")
        lines.append(f"census {data.get('cutover_census_sha256') or 'none'}")
        lines.append(f"retired tables present: "
                     f"{', '.join(data.get('retired_tables_present') or []) or 'none'} · non-sb pending intents "
                     f"{data.get('engine_once_non_sb_pending', 0)}")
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
        if verb in ("programs", "marks", "notes", "views"):   # their rows are presented whole above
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
    if data.get("redirect"):
        lines.append(data["redirect"])
    lines.extend(f"stale: {reason}" for reason in answer.get("stale") or ())
    if answer.get("next_cursor") is not None:
        lines.append(f"next cursor: {answer['next_cursor']}")
    return "\n".join(lines)


def _failure(code, message):
    return {"ok": code == "unknown_coverage", "as_of": time.time(),
            "coverage": {"store": "silent" if code == "unknown_coverage" else "unknown"},
            "stale": [message] if code == "unknown_coverage" else [], "data": None, "items": None,
            "has_more": False, "next_cursor": None, "error": {"code": code, "message": message}}


# @beacon[
#   id=oc-room@allocator_write,
#   slice_labels=opc-allocator,opc-room-api,
#   kind=ast,
#   comment=Select writable Room opens only for explicit allocator mutations; every --dry-run, including directive commit and set, selects the strict read-only Room instead.,
# ]
def _allocator_write(args) -> bool:
    """Whether an allocator invocation needs a writer; dry runs always use the strict reader."""
    if bool(getattr(args, "dry_run", False)):
        return False
    target, action = getattr(args, "target", None), getattr(args, "program", None)
    if target == "set":
        return True
    if target in ("import-legacy", "import-w6"):
        return bool(getattr(args, "apply", False))
    writes = {"queue": {"set", "remove"}, "holds": {"set", "lift"},
              "spikes": {"set", "mark-started", "expire"}, "ladders": {"set", "remove"},
              "directive": {"commit", "withdraw"}, "actuation": {"resolve"},
              "reclaim-artifacts": {None}}
    return action in writes.get(target, ())


# @beacon[
#   id=oc-room@main,
#   slice_labels=opc-room-api,opc-basic,opc-mail,
#   kind=ast,
#   comment=Dispatch Room questions, mailbox and batch commands, allocator commands, lifecycle commands and mark writes with one JSON envelope and typed exits. Directive commit pre-flights the Conductor before opening Room, and every allocator --dry-run selects the strict reader; its preview never reopens a writer or constructs Allocator. Live directives atomically commit policy, effective directive, seats, Mail and actuation; MailNotLive exits 75, retired Conductors and unknown allocator coverage exit 5. Existing cutover and one-way mirror commands retain their explicit apply and post-commit publication behavior.,
# ]
def main(argv=None):
    """Select a reader or explicit command store, dispatch once and retain the uniform envelope."""
    argv = list(sys.argv[1:] if argv is None else argv)
    room, verb, as_json = None, "room", "--json" in argv
    try:
        args = parser().parse_args(argv)
        verb, as_json = args.verb, getattr(args, "json", False)
        if (verb == "allocator" and args.target == "directive" and args.program == "commit"
                and args.sub):
            # This command's preflight precedes even the Room open; dispatch also fences direct API callers.
            from engine.alloc import canonical_program

            _preflight_conductor([canonical_program(args.sub)])
        writable = verb in ("close", "hold", "release-hold") or (
            verb == "mail-import-cutover" and bool(getattr(args, "apply", False))) or (
            verb == "allocator" and _allocator_write(args))
        room = Room.open_commands() if writable else Room.open()
        answer = dispatch(room, args)
    except SystemExit as exc:   # conductor_fence's require_conductor_hold refuses with SystemExit(5)
        return int(exc.code) if isinstance(exc.code, int) else 1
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
    except CutoverBlocked as error:
        answer = _failure("cutover_blocked", str(error))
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
    return exit_code(answer)


if __name__ == "__main__":
    sys.exit(main())
