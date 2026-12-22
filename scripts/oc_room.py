#!/usr/bin/env python3
"""oc.sh room: Destination 2 Engine Room reads and I-3 attested acts with one complete JSON envelope."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import io
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import sys
import time
import uuid

from engine.room import Room
from engine.store import StaleBuildError, Store, StoreError

_T3_VERBS = ("fork", "card", "owed", "reports", "relay")
_ALLOC_SUBCOMMANDS = ("queue", "holds", "spikes", "ladders", "directive", "export-mirrors")
_MAIL_VERBS = ("mail", "send", "withdraw", "answer")


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _t3_text_arguments(p, name: str, *, required: bool = False) -> None:
    """A prose option and its file twin; omitted options stay absent so store fields retain their values."""
    group = p.add_mutually_exclusive_group(required=required)
    group.add_argument("--" + name, default=argparse.SUPPRESS)
    group.add_argument("--" + name + "-file", default=argparse.SUPPRESS)


def _read_text_arg(path: str) -> str:
    return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")


def _t3_text_values(args: dict, names: tuple[str, ...]) -> dict:
    """Only supplied prose fields, resolving file twins without losing explicit empty strings."""
    values = {}
    for name in names:
        if name + "_file" in args:
            values[name] = _read_text_arg(args[name + "_file"])
        elif name in args:
            values[name] = args[name]
    return values


def _parse_mail_id(value) -> int:
    """Parse ``M-<n>`` or a positive integer string to its integer message id."""
    text = str(value or "").strip()
    if text.upper().startswith("M-"):
        text = text[2:].strip()
    if not text.isdigit() or int(text) <= 0:
        raise ValueError(f"invalid message id: {value!r}")
    return int(text)


def _canonical_program(value: str) -> str:
    import anchor_ids

    canon = anchor_ids.canonical_ap(value)
    if canon is None:
        raise ValueError(f"expected a program handle like [ap:ABC123], got {value!r}")
    return canon


def _parse_exclusions_csv(raw: str) -> list[str]:
    text = str(raw).strip()
    if not text:
        return []
    parts = [part.strip() for part in text.split(",")]
    if any(not part for part in parts):
        raise ValueError(f"invalid --exclusions list: {raw!r}")
    return parts


def parser():
    common = argparse.ArgumentParser(add_help=False)
    for flag in ("json", "fresh", "index-only"):
        common.add_argument(f"--{flag}", action="store_true", default=argparse.SUPPRESS)
    common.add_argument("--limit", type=int, default=argparse.SUPPRESS)
    common.add_argument("--cursor", default=argparse.SUPPRESS)
    common.add_argument("--db", default=argparse.SUPPRESS, help="explicit engine store path")
    root = _Parser(description=__doc__, parents=[common])
    verbs = root.add_subparsers(dest="verb", required=True, parser_class=_Parser)

    # Core program / session / seat reads and acts
    p_prog = verbs.add_parser("program", parents=[common])
    p_prog.add_argument("target")
    p_prog.add_argument("--tree", action="store_true", help="include parent-child agents tree")

    p_progs = verbs.add_parser("programs", parents=[common])
    p_progs.add_argument("--lifecycle", choices=("open", "sealed"))
    p_progs.add_argument("--running", action="store_true")
    p_progs.add_argument("--kind", choices=("quick", "full"))
    p_progs.add_argument("--include-sealed", action="store_true")

    p_sess = verbs.add_parser("session", parents=[common])
    p_sess.add_argument("target")

    p_sessions = verbs.add_parser("sessions", parents=[common])
    p_sessions.add_argument("--parent")
    p_sessions.add_argument("--role")
    p_sessions.add_argument("--program")
    p_sessions.add_argument("--closed", action="store_true")

    p_seat = verbs.add_parser("seat", parents=[common])
    p_seat.add_argument("action_or_seat")
    p_seat.add_argument("seat_arg", nargs="?")
    p_seat.add_argument("--session")
    p_seat.add_argument("--number", type=int)
    p_seat.add_argument("--expect-holder", dest="expect_holder")
    p_seat.add_argument("--file")

    p_policy = verbs.add_parser("policy", parents=[common])
    p_policy.add_argument("target")

    p_purge = verbs.add_parser("purge", parents=[common])
    p_purge.add_argument("target")

    p_close = verbs.add_parser("close", parents=[common])
    p_close.add_argument("target")

    verbs.add_parser("report-turn-failure", parents=[common])

    p_pause = verbs.add_parser("pause", parents=[common])
    p_pause.add_argument("target")
    p_pause.add_argument("--until")
    pause_why = p_pause.add_mutually_exclusive_group()
    pause_why.add_argument("--why")
    pause_why.add_argument("--why-file", dest="why_file")
    p_pause.add_argument("--ref")

    p_unpause = verbs.add_parser("unpause", parents=[common])
    p_unpause.add_argument("target")

    p_seal = verbs.add_parser("seal", parents=[common])
    p_seal.add_argument("target")

    p_reopen = verbs.add_parser("reopen", parents=[common])
    p_reopen.add_argument("target")

    p_pm = verbs.add_parser("program-meta", parents=[common])
    pm_sub = p_pm.add_subparsers(dest="pm_verb", required=True, parser_class=_Parser)
    pm_set = pm_sub.add_parser("set", parents=[common])
    pm_set.add_argument("target")
    pm_attr = pm_set.add_mutually_exclusive_group(required=True)
    pm_attr.add_argument("--kind", choices=("quick", "full"))
    pm_attr.add_argument("--exclusions")
    pm_attr.add_argument("--export-opt-out", dest="export_opt_out", choices=("true", "false"))
    pm_attr.add_argument("--title")
    pm_attr.add_argument("--title-file", dest="title_file")

    p_sm = verbs.add_parser("session-meta", parents=[common])
    sm_sub = p_sm.add_subparsers(dest="sm_verb", required=True, parser_class=_Parser)
    sm_set = sm_sub.add_parser("set", parents=[common])
    sm_set.add_argument("target")
    sm_attr = sm_set.add_mutually_exclusive_group(required=True)
    sm_attr.add_argument("--socket")
    sm_attr.add_argument("--program-kind", dest="program_kind", choices=("freestanding",))
    sm_attr.add_argument("--transcript-path", dest="transcript_path")

    # Mail verbs
    p_mail = verbs.add_parser("mail", parents=[common])
    p_mail.add_argument("sub", nargs="?")
    p_mail.add_argument("target", nargs="?")
    p_mail.add_argument("resolve_action", nargs="?", choices=("drop", "resend"))
    p_mail.add_argument("--action", choices=("drop", "resend"))
    p_mail.add_argument("--key")
    p_mail.add_argument("--to")
    p_mail.add_argument("--state")
    p_mail.add_argument("--kind")
    p_mail.add_argument("--from", "--sender", dest="sender")
    p_mail.add_argument("--wake")
    p_mail.add_argument("--newest", action="store_true")
    p_mail.add_argument("--all", action="store_true")
    p_mail.add_argument("--unanswered", action="store_true")
    p_mail.add_argument("--body", action="store_true")

    p_send = verbs.add_parser("send", parents=[common])
    p_send.add_argument("--to", required=True)
    p_send.add_argument("--kind", required=True)
    p_send.add_argument("--file", required=True)
    p_send.add_argument("--key")
    p_send.add_argument("--at", dest="at")
    p_send.add_argument("--about")
    p_send.add_argument("--delivery", choices=("steer", "queue"), default="steer")

    p_withdraw = verbs.add_parser("withdraw", parents=[common])
    p_withdraw.add_argument("target")

    # U2-P18:142 exact 2 arguments only (positional message id + --file)
    p_answer = verbs.add_parser("answer", parents=[common])
    p_answer.add_argument("target")
    p_answer.add_argument("--file", required=True)

    # Keeper flood guard verbs ([ap:0PMKJE] rev 2; no --release flag on drop)
    p_flood = verbs.add_parser("flood", parents=[common])
    flood_sub = p_flood.add_subparsers(dest="flood_verb", required=True, parser_class=_Parser)
    flood_sub.add_parser("status", parents=[common])
    fl_drop = flood_sub.add_parser("drop", parents=[common])
    fl_drop.add_argument("target", nargs="?")
    fl_drop.add_argument("--global", dest="all_targets", action="store_true")
    fl_drop.add_argument("--sender")
    fl_drop.add_argument("--kind")
    fl_drop.add_argument("--through")
    fl_rel = flood_sub.add_parser("release", parents=[common])
    fl_rel.add_argument("target", nargs="?")
    fl_rel.add_argument("--global", dest="all_targets", action="store_true")
    fl_rel.add_argument("--deliver-waiting", action="store_true")
    fl_rel.add_argument("--through")

    # Retained subsystem verbs: allocator
    p_alloc = verbs.add_parser("allocator", parents=[common])
    p_alloc.add_argument("target", nargs="?")
    p_alloc.add_argument("program", nargs="?")
    p_alloc.add_argument("sub", nargs="?")
    p_alloc.add_argument("--state", choices=("active", "paused", "stopped", "halted"))
    p_alloc.add_argument("--close", action="append", default=[])
    p_alloc.add_argument("--seat", action="append", default=[])
    p_alloc.add_argument("--lines-cap", type=int)
    alloc_summary = p_alloc.add_mutually_exclusive_group()
    alloc_summary.add_argument("--summary")
    alloc_summary.add_argument("--summary-file")
    p_alloc.add_argument("--expect-version", type=int)
    p_alloc.add_argument("--class", dest="class_name")
    p_alloc.add_argument("--care")
    p_alloc.add_argument("--words")
    p_alloc.add_argument("--note")
    p_alloc.add_argument("--unlined", action="store_true", default=argparse.SUPPRESS)
    p_alloc.add_argument("--sort-order", dest="sort_order", type=int)
    p_alloc.add_argument("--lines-min", dest="lines_min", type=int)
    p_alloc.add_argument("--lines-max", dest="lines_max", type=int)
    p_alloc.add_argument("--lines-fixed", dest="lines_fixed", type=int)
    p_alloc.add_argument("--audit-level", dest="audit_level")
    p_alloc.add_argument("--audit-final", dest="audit_final", action="store_true", default=argparse.SUPPRESS)
    p_alloc.add_argument("--cap-pool", dest="cap_pool")
    p_alloc.add_argument("--cap-kind", dest="cap_kind")
    p_alloc.add_argument("--cap-value", dest="cap_value", type=float)
    p_alloc.add_argument("--cap-unit", dest="cap_unit")
    p_alloc.add_argument("--start-cmd", dest="start_cmd", action="append", default=[])
    p_alloc.add_argument("--hold")
    p_alloc.add_argument("--held-at", dest="held_at")
    p_alloc.add_argument("--disposition")
    p_alloc.add_argument("--release-kind", dest="release_kind", choices=("resume", "manual", "sealed", "at"))
    p_alloc.add_argument("--release-at", dest="release_at")
    p_alloc.add_argument("--blocker", action="append", default=[])
    p_alloc.add_argument("--reason", default=None)
    p_alloc.add_argument("--all", action="store_true", default=argparse.SUPPRESS)
    p_alloc.add_argument("--label")
    p_alloc.add_argument("--from", dest="starts_at")
    p_alloc.add_argument("--release-by", dest="release_by")
    p_alloc.add_argument("--pace", type=float)
    p_alloc.add_argument("--for", dest="for_programs", action="append", default=[])
    p_alloc.add_argument("--on", dest="families", action="append", default=[])
    alloc_why = p_alloc.add_mutually_exclusive_group()
    alloc_why.add_argument("--why")
    alloc_why.add_argument("--why-file")
    p_alloc.add_argument("--scope")
    p_alloc.add_argument("--ladder")
    p_alloc.add_argument("--roles", action="append", default=[])
    p_alloc.add_argument("--preferred", action="append", default=[])
    p_alloc.add_argument("--acceptable", action="append", default=[])
    p_alloc.add_argument("--last-resort", dest="last_resort", action="append", default=[])
    p_alloc.add_argument("--disable", dest="disable", action="store_true", default=argparse.SUPPRESS)
    p_alloc.add_argument("--verb", dest="directive_verb")
    p_alloc.add_argument("--message-file", dest="message_file")
    p_alloc.add_argument("--wait-until", dest="wait_until")
    p_alloc.add_argument("--wait-reason", dest="wait_reason")
    p_alloc.add_argument("--page", choices=("queue", "ladders", "both"))
    p_alloc.add_argument("--dry-run", action="store_true")

    # Retained subsystem verbs: marks / notes / views
    p_marks = verbs.add_parser("marks", parents=[common])
    p_marks.add_argument("--kind")
    p_marks.add_argument("--subject")
    p_marks.add_argument("--subject-prefix")
    p_marks.add_argument("--include-cleared", action="store_true")
    p_marks.add_argument("--include-tag-defs", action="store_true")

    p_notes = verbs.add_parser("notes", parents=[common])
    p_notes.add_argument("subject", nargs="?")
    p_notes.add_argument("--kind")
    p_notes.add_argument("--subject-prefix")
    p_notes.add_argument("--state", choices=("live", "deleted", "all"), default="live")
    p_notes.add_argument("--parts", action="store_true")
    p_notes.add_argument("--body", action="store_true")

    p_views = verbs.add_parser("views", parents=[common])
    p_views.add_argument("--saved", action="store_true")
    p_views.add_argument("--recent", action="store_true")

    p_mark = verbs.add_parser("mark", parents=[common])
    p_mark.add_argument("action", choices=("set", "clear"))
    p_mark.add_argument("subject")
    p_mark.add_argument("--kind", required=True)
    p_mark.add_argument("--value", default="")
    p_mark.add_argument("--expect-version", type=int)

    p_note = verbs.add_parser("note", parents=[common])
    p_note.add_argument("action", choices=("put", "delete"))
    p_note.add_argument("subject")
    p_note.add_argument("--kind", required=True)
    p_note.add_argument("--file")
    p_note.add_argument("--parts-file")
    p_note.add_argument("--expect-version", type=int)

    p_view = verbs.add_parser("view", parents=[common])
    p_view.add_argument("action", choices=("save", "forget"))
    p_view.add_argument("view_id", nargs="?")
    p_view.add_argument("--view-id", dest="view_id_flag")
    p_view.add_argument("--root-kind")
    p_view.add_argument("--root-ref")
    p_view.add_argument("--spec-file")
    p_view.add_argument("--title")
    p_view.add_argument("--description")
    p_view.add_argument("--remove-recent", action="store_true")
    p_view.add_argument("--expect-version", type=int)

    # Retained subsystem verbs: boom, prog, record, rulings, cards, card, owed, fork, reports, relay, cutover
    p_boom = verbs.add_parser("boom", parents=[common])
    p_boom.add_argument("target")
    p_boom.add_argument("--runs", action="store_true")
    p_boom.add_argument("--body", action="store_true")

    p_boom_run = verbs.add_parser("boom-run", parents=[common])
    p_boom_run.add_argument("target")

    p_prog_cmd = verbs.add_parser("prog", parents=[common])
    p_prog_cmd.add_argument("sub", choices=("records",))
    p_prog_cmd.add_argument("target")
    p_prog_cmd.add_argument("--kind")
    p_prog_cmd.add_argument("--open", action="store_true")

    p_record = verbs.add_parser("record", parents=[common])
    recsub = p_record.add_subparsers(dest="record_verb", required=True, parser_class=_Parser)
    rec_get = recsub.add_parser("get", parents=[common])
    rec_get.add_argument("target")
    rec_get.add_argument("--kind", required=True)
    rec_get.add_argument("--id", default="current")
    rec_list = recsub.add_parser("list", parents=[common])
    rec_list.add_argument("target")
    rec_list.add_argument("--kind", required=True)
    rec_list.add_argument("--open-only", dest="open_only", action="store_true")
    rec_set = recsub.add_parser("set", parents=[common])
    rec_set.add_argument("target")
    rec_set.add_argument("--kind", required=True)
    rec_set.add_argument("--id", default="current")
    rec_set.add_argument("--body-file", dest="body_file", required=True)
    rec_set.add_argument("--expect-version", dest="expect_version", type=int)

    p_rulings = verbs.add_parser("rulings", parents=[common])
    p_rulings.add_argument("--since", type=float)
    p_rulings.add_argument("--program")
    p_rulings.add_argument("--outcome")
    p_rulings.add_argument("--state")

    p_cards = verbs.add_parser("cards", parents=[common])
    p_cards.add_argument("--program")

    p_card = verbs.add_parser("card", parents=[common])
    card_sub = p_card.add_subparsers(dest="card_verb", required=True, parser_class=_Parser)
    card_get = card_sub.add_parser("get", parents=[common])
    card_get.add_argument("program")
    card_sub.add_parser("list", parents=[common])
    card_set = card_sub.add_parser("set", parents=[common])
    card_set.add_argument("program")
    for name in ("card-ap", "purpose-why", "result-state", "result-report-ap"):
        card_set.add_argument("--" + name, default=argparse.SUPPRESS)
    card_set.add_argument("--purpose-rev", type=int, default=argparse.SUPPRESS)
    card_set.add_argument("--expected-version", type=int, default=argparse.SUPPRESS)
    for name in (
        "purpose-text", "purpose-by", "progress-text", "progress-by", "result-text",
        "result-no-report-reason", "result-by",
    ):
        _t3_text_arguments(card_set, name)

    p_owed = verbs.add_parser("owed", parents=[common])
    owed_sub = p_owed.add_subparsers(dest="owed_verb", required=True, parser_class=_Parser)
    owed_list = owed_sub.add_parser("list", parents=[common])
    for name in ("program", "state", "actor"):
        owed_list.add_argument("--" + name)
    owed_list.add_argument("--exclude-action-kind", action="append", default=[])
    owed_put = owed_sub.add_parser("put", parents=[common])
    owed_put.add_argument("program")
    owed_put.add_argument("owed_id")
    owed_put.add_argument("--action-kind", required=True)
    _t3_text_arguments(owed_put, "text", required=True)
    owed_put.add_argument("--owners", required=True)
    owed_put.add_argument("--state", default="open")
    owed_put.add_argument("--urgency", default="batch")
    owed_put.add_argument("--source-ref")
    owed_put.add_argument("--expected-version", type=int)
    owed_close = owed_sub.add_parser("close", parents=[common])
    owed_close.add_argument("program")
    owed_close.add_argument("owed_id")
    owed_close.add_argument("--state", choices=("done", "withdrawn"), default="done")
    owed_close.add_argument("--expected-version", type=int)

    p_fork = verbs.add_parser("fork", parents=[common])
    fork_sub = p_fork.add_subparsers(dest="fork_verb", required=True, parser_class=_Parser)
    fork_get = fork_sub.add_parser("get", parents=[common])
    fork_get.add_argument("fork_session")
    fork_list = fork_sub.add_parser("list", parents=[common])
    fork_list.add_argument("--manager-session", type=int)
    fork_list.add_argument("--program")
    fork_report = fork_sub.add_parser("report", parents=[common])
    fork_report.add_argument("--fork-session", required=True)
    fork_report.add_argument("--manager-session", type=int, required=True)
    fork_report.add_argument("--manager-session-sub", default="")
    fork_report.add_argument("--manager-session-id", required=True)
    fork_report.add_argument("--fork-kind", required=True)
    fork_report.add_argument("--route-kind", required=True)
    fork_report.add_argument("--ring-mode", choices=("now", "at_end"))
    for name in ("route-summary", "ring-reason", "pending-reason"):
        _t3_text_arguments(fork_report, name)
    for name in ("receipt-ap", "human-page-ap", "pending-program-ap"):
        fork_report.add_argument("--" + name)
    fork_report.add_argument("--program-item", action="append", default=[],
                             help="JSON object or DISPOSITION=AP[=NOTE]; repeat for each program")
    fork_report.add_argument("--program-json", help="path to a JSON array of reported programs; - reads stdin")
    fork_report.add_argument("--expected-version", type=int)

    p_reports = verbs.add_parser("reports", parents=[common])
    reports_sub = p_reports.add_subparsers(dest="reports_verb", required=True, parser_class=_Parser)
    reports_list = reports_sub.add_parser("list", parents=[common])
    for name in ("program", "home-program", "state", "kind"):
        reports_list.add_argument("--" + name)
    reports_list.add_argument("--include-also", action="store_true")
    reports_list.add_argument("--include-briefs", action="store_true")
    reports_get = reports_sub.add_parser("get", parents=[common])
    reports_get.add_argument("report_ap")

    p_relay = verbs.add_parser("relay", parents=[common])
    relay_sub = p_relay.add_subparsers(dest="relay_verb", required=True, parser_class=_Parser)
    for name in (
        "status", "legs", "audit", "pieces", "standing-lines", "handups",
        "evaluations", "piece-checks", "test-runs",
    ):
        read = relay_sub.add_parser(name, parents=[common])
        read.add_argument("series_ap")
        if name in ("handups", "evaluations", "piece-checks", "test-runs"):
            read.add_argument("--leg", type=int)
        if name == "piece-checks":
            read.add_argument("--piece")
        if name == "test-runs":
            read.add_argument("--scope-kind", choices=("landing", "piece_check", "prescreen", "resume"))
    roots = relay_sub.add_parser("roots", parents=[common])
    roots.add_argument("--chain", required=True)
    series = relay_sub.add_parser("series", parents=[common])
    series.add_argument("--program")
    series.add_argument("--state")

    p_cutover = verbs.add_parser("cutover", parents=[common])
    p_cutover.add_argument("--apply", action="store_true")
    p_cutover.add_argument("--activation-record", dest="activation_record")
    p_cutover.add_argument("--backups-dir", dest="backups_dir")
    p_cutover.add_argument("--host-db", dest="host_db")

    return root


def _require_i3_caller(store: Store, *, env=None) -> dict:
    """Attest caller strictly through I-3 (`sessions.check_caller`) inside a read snapshot."""
    from engine.state import sessions as state_sessions

    class _SnapCursor:
        def __init__(self, rows):
            self._rows = list(rows)

        def fetchone(self):
            return self._rows[0] if self._rows else None

        def fetchall(self):
            return list(self._rows)

    class _SnapTx:
        def __init__(self, snap):
            self._snap = snap

        def execute(self, sql, params=()):
            return _SnapCursor(self._snap.read(sql, params))

    with store.read_snapshot() as snap:
        return state_sessions.check_caller(_SnapTx(snap), None, env)


def _load_admission_catalog():
    import oc_seat

    return oc_seat.load_provider_catalog()


def _command_verb(args) -> bool:
    """Whether this CLI invocation needs a writable Store.open(..., create=False)."""
    verb = getattr(args, "verb", None)
    if verb == "mail":
        return getattr(args, "sub", None) == "resolve"
    if verb == "flood":
        return getattr(args, "flood_verb", None) in ("drop", "release")
    if verb in (
        "program-meta", "session-meta", "close", "report-turn-failure",
        "pause", "unpause", "seal", "reopen", "send", "withdraw", "answer",
    ):
        return True
    if verb == "seat":
        return getattr(args, "action_or_seat", None) == "bind"
    if verb == "record":
        return getattr(args, "record_verb", None) == "set"
    if verb == "fork":
        return getattr(args, "fork_verb", None) == "report"
    if verb == "card":
        return getattr(args, "card_verb", None) == "set"
    if verb == "owed":
        return getattr(args, "owed_verb", None) in ("put", "close")
    if verb in ("mark", "note", "view"):
        return True
    if verb == "allocator":
        return _allocator_write(args)
    return False


# @beacon[
#   id=oc-room@allocator_write,
#   slice_labels=opc-allocator,opc-room-api,
#   kind=ast,
#   comment=Select writable Store.open(create=False) only for explicit surviving allocator mutations (queue set/remove, holds set/lift, spikes set/expire, ladders set/remove, directive commit); reads, dry-runs and export-mirrors stay on the strict read-only Room.,
# ]
def _allocator_write(args) -> bool:
    """Whether an allocator invocation writes SQLite; reads, dry-runs and export-mirrors use strict read-only Room."""
    if getattr(args, "dry_run", False):
        return False
    target = getattr(args, "target", None)
    action = getattr(args, "program", None)
    writes = {
        "queue": {"set", "remove"},
        "holds": {"set", "lift"},
        "spikes": {"set", "expire"},
        "ladders": {"set", "remove"},
        "directive": {"commit"},
    }
    return action in writes.get(target, ())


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


# ------------------------------------------------------------------ Core CLI handlers


def _program_with_tree(room: Room, a: dict, *, live: bool) -> dict:
    """Read one program; when --tree is passed, attach its parent-child agents tree over Room.sessions + Room.sessions_by_parent."""
    ans = room.program(a["target"], live=live)
    if not ans.get("ok") or not a.get("tree"):
        return ans

    pid = ans["data"]["id"]
    by_id: dict[str, dict] = {}
    cursor = None
    while True:
        page = room.sessions(program=pid, limit=500, cursor=cursor, live=live)
        if not page.get("ok"):
            return page
        for row in page.get("items") or ():
            by_id[row["id"]] = row
        if not page.get("has_more") or not page.get("next_cursor"):
            break
        cursor = page["next_cursor"]

    # Expand every discovered session's children via C0's indexed Room.sessions_by_parent with a plain visited set.
    visited: set[str] = set()
    queue = sorted(by_id.keys())
    while queue:
        sid = queue.pop(0)
        if sid in visited:
            continue
        visited.add(sid)
        cursor = None
        while True:
            kids = room.sessions_by_parent(sid, limit=500, cursor=cursor, live=live)
            if not kids.get("ok"):
                return kids
            for row in kids.get("items") or ():
                cid = row["id"]
                if cid not in by_id:
                    by_id[cid] = row
                if cid not in visited:
                    queue.append(cid)
            if not kids.get("has_more") or not kids.get("next_cursor"):
                break
            cursor = kids["next_cursor"]

    children_of: dict[str, list[str]] = {}
    roots: list[str] = []
    for sid in sorted(by_id.keys()):
        parent_id = by_id[sid].get("parent")
        if parent_id and parent_id in by_id and parent_id != sid:
            children_of.setdefault(parent_id, []).append(sid)
        else:
            roots.append(sid)

    emitted: set[str] = set()

    def _build(sid: str) -> dict:
        emitted.add(sid)
        node_children = []
        for cid in sorted(children_of.get(sid, ())):
            if cid not in emitted:
                node_children.append(_build(cid))
        return {"session": by_id[sid], "children": node_children}

    tree = [_build(rid) for rid in roots if rid not in emitted]
    for sid in sorted(by_id.keys()):
        if sid not in emitted:
            tree.append(_build(sid))

    data = dict(ans["data"])
    data["agents_tree"] = tree
    return {**ans, "data": data}


def _seat_cli(room: Room, a: dict, *, env=None) -> dict:
    """`oc.sh room seat <seat>` read or `oc.sh room seat bind <seat> --session <S> [--number N] [--expect-holder H] [--file F]`."""
    first = a["action_or_seat"]
    if first == "get":
        seat_name = a.get("seat_arg")
        if not seat_name:
            raise ValueError("seat get requires a seat name (e.g. role:primary or program:[ap:P])")
        return room.seat(seat_name)
    if first != "bind":
        if a.get("seat_arg") or a.get("session") or a.get("number") is not None or a.get("expect_holder") or a.get("file"):
            raise ValueError("expected `seat <seat>`, `seat get <seat>`, or `seat bind <seat> --session <S>`")
        return room.seat(first)

    from engine import state as state_pkg
    from engine.state import StateRefused, sessions as state_sessions

    seat_name = a.get("seat_arg")
    sid = a.get("session")
    if not seat_name:
        raise ValueError("seat bind requires a seat name")
    if not sid:
        raise ValueError("seat bind requires --session <SID>")
    expect_holder = a.get("expect_holder")
    explicit_num = a.get("number")
    notice_body = _read_text_arg(a["file"]) if a.get("file") is not None else None
    catalog = _load_admission_catalog() if seat_name.startswith("program:") else None

    try:
        with room.store.write(state_pkg.seat_write_modules()) as tx:
            caller_row = state_sessions.check_caller(tx, None, env)
            caller_id = caller_row["id"]
            if explicit_num is not None:
                eff_number = explicit_num
            else:
                prior = tx.execute(
                    "SELECT seat_number FROM sessions WHERE seat = ? AND seat IS NOT NULL "
                    "ORDER BY seat_number DESC LIMIT 1",
                    (seat_name,),
                ).fetchone()
                eff_number = (int(prior["seat_number"]) + 1) if prior is not None else 0
            body = notice_body if notice_body is not None else f"Bound {sid} to {seat_name} (seat number {eff_number})."
            res = state_sessions.seat(
                tx,
                seat=seat_name,
                session=sid,
                expect_holder=expect_holder,
                number=explicit_num,
                first_input={
                    "key": f"bind:{seat_name}:{eff_number}",
                    "kind": "notice",
                    "sender": caller_id,
                    "body": body,
                    "delivery": "steer",
                },
                env=env,
                catalog=catalog,
            )
    except StateRefused as err:
        if expect_holder is None and err.code == "holder_changed" and (err.details or {}).get("holder") is not None:
            return _failure("seat_occupied", err.message, data=err.details)
        raise

    return room._answer(data={"seat": seat_name, "session": sid, **res})


# @beacon[
#   id=oc-room@_program_meta_set,
#   slice_labels=opc-room-api,opc-program-core,opc-data-map,
#   kind=ast,
#   comment=Single-act CLI dispatcher for oc.sh room program-meta set: routes mutually exclusive --kind (declare_kind), --exclusions (set_exclusions), --export-opt-out (set_export_opt_out), or --title/--title-file (declare_title; file/stdin read outside tx with OSError/UnicodeError mapped to invalid_argument) inside one Store.write('state') transaction.,
# ]
def _program_meta_set(room: Room, a: dict, *, env=None) -> dict:
    """Single-act program metadata setters: --kind, --exclusions, --export-opt-out, --title, or --title-file (mutually exclusive)."""
    from engine.state import programs as state_programs

    pid = _canonical_program(a["target"])
    raw_title: str | None = None
    if a.get("title_file") is not None:
        try:
            raw_title = _read_text_arg(a["title_file"]).strip()
        except (OSError, UnicodeError) as err:
            raise ValueError(f"cannot read --title-file {a['title_file']!r}: {err}") from None
    elif a.get("title") is not None:
        raw_title = str(a["title"]).strip()

    with room.store.write("state") as tx:
        if a.get("kind") is not None:
            res = state_programs.declare_kind(tx, id=pid, kind=a["kind"], env=env)
        elif a.get("exclusions") is not None:
            families = _parse_exclusions_csv(a["exclusions"])
            res = state_programs.set_exclusions(tx, id=pid, excluded_families=families, env=env)
        elif a.get("export_opt_out") is not None:
            res = state_programs.set_export_opt_out(
                tx, id=pid, opt_out=(a["export_opt_out"] == "true"), env=env
            )
        elif raw_title is not None:
            res = state_programs.declare_title(tx, id=pid, title=raw_title, env=env)
        else:
            raise ValueError(
                "program-meta set requires one of --kind, --exclusions, --export-opt-out, --title, or --title-file"
            )
    return room._answer(data=res)


# @beacon[
#   id=oc-room@_session_meta_set,
#   slice_labels=opc-room-api,opc-program-core,opc-data-map,
#   kind=ast,
#   comment=Single-act CLI dispatcher for oc.sh room session-meta set: routes mutually exclusive --socket (sessions.declare_socket), --program-kind freestanding (sessions.declare_program_kind), or --transcript-path PATH (pre-tx path/stat sanity check then sessions.declare_transcript_path) inside one Store.write('state') transaction.,
# ]
def _session_meta_set(room: Room, a: dict, *, env=None) -> dict:
    """Single-act session metadata setters: --socket, --program-kind, or --transcript-path (mutually exclusive)."""
    from engine.msg import vocab
    from engine.state import StateRefused, sessions as state_sessions

    sid = (a.get("target") or "").strip()
    if not sid:
        raise ValueError("session-meta set requires a non-empty session id")

    if a.get("socket") is not None:
        raw_socket = a.get("socket")
        if not isinstance(raw_socket, str) or not raw_socket.strip():
            raise ValueError("session-meta set --socket must not be empty")
        socket_ap = vocab.parse_record_ap(raw_socket.strip())
        with room.store.write("state") as tx:
            written = state_sessions.declare_socket(tx, session=sid, socket=socket_ap, env=env)
            if written:
                res = {"id": sid, "socket": socket_ap, "declared": True}
            else:
                row = tx.execute("SELECT socket FROM sessions WHERE id = ?", (sid,)).fetchone()
                stored = row["socket"] if row is not None else None
                if stored == socket_ap:
                    res = {"id": sid, "socket": socket_ap, "declared": False}
                else:
                    raise StateRefused(
                        "conflict",
                        f"the socket of {sid} is already recorded as {stored}: the declaring act never changes a recorded socket",
                        details={"id": sid, "socket": stored, "requested_socket": socket_ap},
                    )
        return room._answer(data=res)

    if a.get("program_kind") is not None:
        with room.store.write("state") as tx:
            res = state_sessions.declare_program_kind(
                tx, session=sid, program_kind=a["program_kind"], env=env
            )
        return room._answer(data=res)

    if a.get("transcript_path") is not None:
        raw_path = a.get("transcript_path")
        if (
            not isinstance(raw_path, str)
            or not raw_path.strip()
            or raw_path != raw_path.strip()
            or any(ch in raw_path for ch in ("\r", "\n", "\0"))
            or not os.path.isabs(raw_path)
            or ".." in Path(raw_path).parts
        ):
            raise ValueError(
                "session-meta set --transcript-path must be a non-empty trimmed absolute path without control characters or '..'"
            )
        try:
            st = os.lstat(raw_path)
        except OSError as err:
            raise ValueError(f"session-meta set --transcript-path is not readable on disk: {err}") from None
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise ValueError(
                f"session-meta set --transcript-path must be a regular non-symlink file: {raw_path!r}"
            )
        with room.store.write("state") as tx:
            res = state_sessions.declare_transcript_path(
                tx, session=sid, transcript_path=raw_path, env=env
            )
        return room._answer(data=res)

    raise ValueError("session-meta set requires one of --socket, --program-kind, or --transcript-path")


def _validate_turn_failure_payload(raw_text: str) -> dict:
    """Validate stdin JSON payload for `oc.sh room report-turn-failure` (fail closed on malformed fields)."""
    if not raw_text or not raw_text.strip():
        raise ValueError("report-turn-failure requires a JSON object on stdin")
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"report-turn-failure stdin is not valid JSON: {exc}") from None
    if not isinstance(payload, dict):
        raise ValueError("report-turn-failure stdin must be a JSON object")

    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id.strip() or any(ch.isspace() for ch in session_id):
        raise ValueError(f"invalid session_id: {session_id!r}")
    session_id = session_id.strip()

    event_id = payload.get("event_id")
    if (
        not isinstance(event_id, str)
        or not event_id.startswith("evt_")
        or len(event_id) <= 4
        or any(ch.isspace() for ch in event_id)
    ):
        raise ValueError(f"invalid event_id (must start with 'evt_'): {event_id!r}")

    created_ms = payload.get("created_ms")
    if isinstance(created_ms, bool) or not isinstance(created_ms, (int, float)) or not math.isfinite(float(created_ms)):
        raise ValueError(f"invalid created_ms: {created_ms!r}")

    err = payload.get("error")
    if not isinstance(err, dict):
        raise ValueError("report-turn-failure error must be a JSON object")
    err_type = err.get("type")
    if not isinstance(err_type, str) or not err_type.strip():
        raise ValueError(f"invalid error.type: {err_type!r}")
    err_message = err.get("message")
    if not isinstance(err_message, str):
        raise ValueError(f"invalid error.message: {err_message!r}")

    err_status = err.get("status")
    if err_status is not None:
        if isinstance(err_status, bool) or not isinstance(err_status, int) or not (100 <= err_status <= 599):
            raise ValueError(f"invalid error.status: {err_status!r}")

    err_retry_after_ms = err.get("retry_after_ms")
    if err_retry_after_ms is not None:
        if (
            isinstance(err_retry_after_ms, bool)
            or not isinstance(err_retry_after_ms, (int, float))
            or not math.isfinite(float(err_retry_after_ms))
            or float(err_retry_after_ms) < 0
        ):
            raise ValueError(f"invalid error.retry_after_ms: {err_retry_after_ms!r}")

    return {
        "session_id": session_id,
        "event_id": event_id,
        "created_ms": int(created_ms) if isinstance(created_ms, int) else float(created_ms),
        "error": {
            "type": err_type.strip(),
            "message": err_message,
            "status": err_status,
            "retry_after_ms": err_retry_after_ms,
        },
    }


# @beacon[
#   id=oc-room@_report_turn_failure,
#   slice_labels=opc-room-api,opc-session-lifecycle,opc-opencode-sessions,
#   kind=ast,
#   comment=CLI door for oc.sh room report-turn-failure: validates OpenCode session.execution.failed stdin JSON, attests OPENCODE_SESSION_ID == session_id off-tx and pre-checks Room.session(live=False) to skip foreign, act-stopped or purged rows cleanly, enriches the factual notice body off-tx via Room.opencode_live_context (falling back to honest not-known on absence/failure without blocking notice emission), and delegates in one Store.write('state') tx to sessions.report_native_turn_failure.,
# ]
def _report_turn_failure(room: Room, a: dict, *, env=None) -> dict:
    """Validate OpenCode turn-failure stdin JSON, pre-check Room and enrich live context off-tx via `Room.opencode_live_context`, and emit via `sessions.report_native_turn_failure`."""
    from engine import identity
    from engine.state import StateRefused, sessions as state_sessions

    _ = a
    parsed = _validate_turn_failure_payload(sys.stdin.read())
    sid = parsed["session_id"]
    event_id = parsed["event_id"]
    created_ms = parsed["created_ms"]
    err = parsed["error"]

    # Off-transaction caller identity attestation (I-3) and existence/close pre-check.
    check_env = os.environ if env is None else env
    caller_sid = identity.session_identity(check_env)
    if caller_sid != sid:
        raise StateRefused(
            "identity_mismatch",
            f"caller {caller_sid!r} disagrees with payload session_id {sid!r}",
        )

    sess_ans = room.session(sid, live=False)
    if not sess_ans.get("ok"):
        if sess_ans.get("code") == "not_found":
            return room._answer(data={"emitted": False, "skipped": "no_session_row", "notices": []})
        return sess_ans

    sess_data = sess_ans["data"]
    if sess_data.get("purge_state") == "purged" or sess_data.get("ended_by_act"):
        return room._answer(data={"emitted": False, "skipped": "session_stopped", "notices": []})
    if sess_data.get("engine") != "opencode":
        raise StateRefused(
            "invalid_argument",
            f"report-turn-failure admits only engine='opencode', got {sess_data.get('engine')!r}",
        )

    # Off-transaction live context enrichment via Room's single OpenCode reader (never blocks notice emission).
    try:
        lc_ans = room.opencode_live_context(sid)
    except Exception as exc:  # noqa: BLE001
        detail = str(exc).strip() or type(exc).__name__
        context_summary = f"not known (Room.opencode_live_context failed: {detail})"
    else:
        if not isinstance(lc_ans, dict) or not lc_ans.get("ok"):
            err_obj = lc_ans.get("error") if isinstance(lc_ans, dict) and isinstance(lc_ans.get("error"), dict) else {}
            err_code = (lc_ans.get("code") if isinstance(lc_ans, dict) else None) or err_obj.get("code") or "room_error"
            err_msg = (lc_ans.get("message") if isinstance(lc_ans, dict) else None) or err_obj.get("message") or ""
            reason = f"{err_code}: {err_msg}".strip(": ") if err_msg else str(err_code)
            context_summary = f"not known ({reason})"
        else:
            lc = lc_ans.get("data")
            if not isinstance(lc, dict):
                context_summary = "not known (Room.opencode_live_context returned malformed data)"
            elif lc.get("state") == "measured":
                tokens = lc.get("tokens")
                window = lc.get("window")
                model = lc.get("model")
                if (
                    isinstance(tokens, int)
                    and not isinstance(tokens, bool)
                    and tokens >= 0
                    and isinstance(window, int)
                    and not isinstance(window, bool)
                    and window > 0
                    and isinstance(model, str)
                    and model.strip()
                ):
                    pct = (tokens / window) * 100.0
                    context_summary = f"{tokens} / {window} ({pct:.1f}%) · model: {model.strip()}"
                else:
                    context_summary = "not known (Room.opencode_live_context returned incomplete measured payload)"
            else:
                raw_reason = lc.get("reason")
                reason = (
                    raw_reason.strip()
                    if isinstance(raw_reason, str) and raw_reason.strip()
                    else "opencode live_context is not known"
                )
                context_summary = f"not known ({reason})"

    role_txt = sess_data.get("role") or "not recorded"
    scope_parts: list[str] = []
    if sess_data.get("seat"):
        scope_parts.append(f"seat={sess_data['seat']}")
    if sess_data.get("program"):
        scope_parts.append(f"program={sess_data['program']}")
    scope_txt = ", ".join(scope_parts) if scope_parts else "standalone"
    status_txt = str(err["status"]) if err["status"] is not None else "none"
    retry_txt = f" · retry_after_ms: {err['retry_after_ms']}" if err["retry_after_ms"] is not None else ""
    msg_excerpt = err["message"].strip()[:500] or "(no error message)"
    body = (
        "NATIVE TURN FAILURE (OpenCode session.execution.failed observation, not authored by the agent)\n"
        f"session_id: {sid} · role: {role_txt} · {scope_txt}\n"
        f"event_id: {event_id} · created_ms: {created_ms}\n"
        f"error: {err['type']} (status={status_txt}{retry_txt}): {msg_excerpt}\n"
        f"last measured context: {context_summary}\n"
        "Observed native turn failure; does not prove permanent incapacity and did not auto-close the session. "
        f"Inspect via: oc.sh room session {sid}."
    )

    try:
        with room.store.write("state") as tx:
            notices = state_sessions.report_native_turn_failure(
                tx,
                session_id=sid,
                event_id=event_id,
                body=body,
                env=env,
            )
    except StateRefused as exc:
        if exc.code == "no_session_row":
            return room._answer(data={"emitted": False, "skipped": exc.code, "notices": []})
        raise

    return room._answer(
        data={
            "emitted": any(item["created"] for item in notices),
            "skipped": None,
            "notices": notices,
        }
    )


class _LazyFactoryWF:
    """Open an injected async wf_factory lazily on call so store commits land before any Workflowy I/O."""

    def __init__(self, factory):
        self._factory = factory

    async def call(self, family: str, verb: str, params: dict):
        async with self._factory() as client:
            return await client.call(family, verb, params)


def _room_close(room: Room, a: dict, *, env=None, host=None) -> dict:
    """Declare administrative close through the shared Core stop door with its oc_room.close origin, never direct SQL."""
    import oc_backend
    import oc_seat

    try:
        # This explicit CLI act opts in; automatic callers keep the door's false default.
        res = oc_seat.stop_session(
            a["target"],
            store=room.store,
            room=room,
            host=host,
            env=env,
            explicit_close=True,
            entry_point="oc_room.close",
        )
    except RuntimeError as exc:
        raise oc_backend.SeatError(
            f"engine_stop_failed: {exc}",
            oc_backend.EXIT_ERROR,
            code="engine_stop_failed",
        ) from exc
    return room._answer(data=res)


def _room_pause(
    room: Room,
    a: dict,
    *,
    undo: bool,
    env=None,
    wf=None,
    wf_factory=None,
    cards_sync=None,
) -> dict:
    import oc_pause

    pid = _canonical_program(a["target"])
    if undo:
        ns = argparse.Namespace(
            program=pid,
            until=None,
            forever=False,
            clear=True,
            status=False,
            why=None,
            ref=None,
            db=None,
            json=True,
            dry_run=False,
        )
    else:
        raw_until = a.get("until")
        is_forever = raw_until is None or (isinstance(raw_until, str) and raw_until.strip().lower() == "forever")
        if a.get("why_file") is not None:
            pause_why = _read_text_arg(a["why_file"]).strip() or None
        else:
            pause_why = a.get("why")
        pause_ref = _canonical_program(a["ref"]) if a.get("ref") else None
        ns = argparse.Namespace(
            program=pid,
            until=None if is_forever else raw_until,
            forever=is_forever,
            clear=False,
            status=False,
            why=pause_why,
            ref=pause_ref,
            db=None,
            json=True,
            dry_run=False,
        )
    oc_pause.check_args(ns)
    reply = oc_pause.PauseReply("clear" if undo else "pause", ns.core, None, True, out=io.StringIO())
    eff_wf = wf if wf is not None else (_LazyFactoryWF(wf_factory) if wf_factory is not None else None)
    asyncio.run(
        oc_pause.act(
            ns,
            reply,
            store=room.store,
            env=env,
            wf=eff_wf,
            cards_sync=cards_sync,
        )
    )
    pause_data = dict(reply.data.get("pause") or {})
    return room._answer(data={"id": pid, **pause_data, "warnings": list(reply.data.get("warnings") or ())})


def _seal_program(
    room: Room,
    a: dict,
    *,
    env=None,
    wf=None,
    wf_factory=None,
    engine_stop=None,
) -> dict:
    import oc_seal

    pid = _canonical_program(a["target"])
    eff_wf = wf if wf is not None else (_LazyFactoryWF(wf_factory) if wf_factory is not None else None)
    res = asyncio.run(
        oc_seal.seal(
            program=pid,
            env=env,
            store=room.store,
            room=room,
            wf=eff_wf,
            engine_stop=engine_stop,
        )
    )
    return room._answer(data=res)


def _reopen_program(room: Room, a: dict, *, env=None) -> dict:
    from engine import state as state_pkg
    from engine.state import programs as state_programs

    pid = _canonical_program(a["target"])
    with room.store.write(state_pkg.reopen_write_modules()) as tx:
        res = state_programs.reopen(tx, id=pid, env=env)
    return room._answer(data=res)


# ------------------------------------------------------------------ Mail handlers


def _mail_read(room: Room, a: dict, page: dict) -> dict:
    if a.get("key") is not None:
        return room.message_by_key(a["key"])
    sub = a.get("sub")
    if sub == "pending":
        return room.messages(
            to=a.get("to"),
            state=a.get("state") or "waiting",
            kind=a.get("kind"),
            sender=a.get("sender"),
            wake=a.get("wake"),
            newest=bool(a.get("newest")),
            limit=page["limit"],
            cursor=page["cursor"],
        )
    if sub == "asks":
        if a.get("unanswered"):
            return _mail_asks_unanswered(room, a, page)
        return room.messages(
            to=a.get("to"),
            state=a.get("state") or (None if a.get("all") else "waiting"),
            kind="ask",
            sender=a.get("sender"),
            wake=a.get("wake"),
            newest=bool(a.get("newest")),
            limit=page["limit"],
            cursor=page["cursor"],
        )
    if sub is not None:
        return room.message(_parse_mail_id(sub))
    if any(a.get(k) is not None for k in ("to", "state", "kind", "sender", "wake")):
        return room.messages(
            to=a.get("to"),
            state=a.get("state"),
            kind=a.get("kind"),
            sender=a.get("sender"),
            wake=a.get("wake"),
            newest=bool(a.get("newest")),
            limit=page["limit"],
            cursor=page["cursor"],
        )
    raise ValueError("expected mail pending|asks|obligation M-<n>|M-<n>|--key K")


def _mail_asks_unanswered(room: Room, a: dict, page: dict) -> dict:
    """Delegate the existing ask page and derived obligation question to its one snapshot owner."""
    return room.unanswered_asks(
        to=a.get("to"), state=a.get("state"), sender=a.get("sender"), wake=a.get("wake"),
        newest=bool(a.get("newest")), limit=page["limit"], cursor=page["cursor"],
    )


def _attach_delivery_disposition(room: Room, msg: dict, data: dict) -> None:
    """Attach read-only Room.recipient_disposition and stderr notice (only when non-None) to send/answer data."""
    from engine.msg import worker as msg_worker

    to_addr = msg.get("to")
    delivery = msg.get("delivery")
    if not isinstance(to_addr, str) or not to_addr or not isinstance(delivery, str) or not delivery:
        return
    disp_ans = room.recipient_disposition(to_addr, delivery=delivery, live=True)
    if not isinstance(disp_ans, dict) or not disp_ans.get("ok"):
        return
    disp = disp_ans.get("data")
    if not isinstance(disp, dict):
        return
    data["recipient_disposition"] = disp
    visibility = msg_worker.format_delivery_disposition(disp, msg)
    if visibility is not None:
        print(visibility["message"], file=sys.stderr)
        data["delivery_notice"] = visibility


def _mail_send(room: Room, a: dict, *, env=None) -> dict:
    from engine.msg import Mail

    body = _read_text_arg(a["file"])
    key = a.get("key") or f"cli:{uuid.uuid4()}"
    wake = f"at:{a['at']}" if a.get("at") is not None else None
    msg, created = Mail(room.store, clock=room.clock).send(
        kind=a["kind"],
        body=body,
        key=key,
        to=a["to"],
        delivery=a.get("delivery") or "steer",
        record=a.get("about"),
        wake=wake,
        env=env,
    )
    data = {**msg, "created": created}
    _attach_delivery_disposition(room, msg, data)
    return room._answer(data=data)


def _mail_withdraw(room: Room, a: dict, *, env=None) -> dict:
    from engine.state import messages as state_messages

    mid = _parse_mail_id(a["target"])
    with room.store.write("state") as tx:
        changed = state_messages.withdraw_waiting(tx, id=mid, env=env)
    return room._answer(data={"id": mid, "mail_id": f"M-{mid}", "withdrawn": changed})


def _flood_cli(room: Room, a: dict, *, env=None) -> dict:
    """Dispatch `oc.sh room flood status|drop|release` through Room, state.messages, and FloodGuard."""
    from engine.msg.flood import FloodGuard, GLOBAL_TARGET
    from engine.room import _SnapshotTx
    from engine.state import messages as state_messages

    sub = a.get("flood_verb")
    if sub == "status":
        return room.flood_status()
    if sub == "drop":
        through = _parse_mail_id(a["through"]) if a.get("through") is not None else None
        with room.store.write("state") as tx:
            res = state_messages.withdraw_waiting_bulk(
                tx,
                target=a.get("target"),
                all_targets=bool(a.get("all_targets")),
                sender=a.get("sender"),
                kind=a.get("kind"),
                through=through,
                env=env,
            )
        with room.store.read_snapshot() as snap:
            view = _SnapshotTx(snap)
            summary = FloodGuard.active_hold_summary(view, res["target"])
            if summary is not None:
                hold_state = summary["state"]
                episode = summary["episode"]
                remaining_waiting = summary["remaining_waiting"]
                release_command = summary["release_command"]
            else:
                hold_state = "clear"
                episode = None
                if res["scope"] == "global":
                    remaining_waiting = int(
                        snap.read(
                            "SELECT COUNT(*) AS c FROM messages INDEXED BY idx_messages_state "
                            "WHERE state = 'waiting' AND kind != 'away'"
                        )[0]["c"]
                    )
                else:
                    remaining_waiting = int(
                        snap.read(
                            'SELECT COUNT(*) AS c FROM messages INDEXED BY idx_messages_to_state_id '
                            'WHERE "to" = ? AND state = \'waiting\' AND kind != \'away\'',
                            (res["target"],),
                        )[0]["c"]
                    )
                release_command = None
        return room._answer(
            data={
                **res,
                "hold_state": hold_state,
                "episode": episode,
                "remaining_waiting": remaining_waiting,
                "release_command": release_command,
            }
        )
    if sub == "release":
        all_targets = bool(a.get("all_targets"))
        raw_target = a.get("target")
        if all_targets and raw_target is not None:
            raise ValueError("cannot pass both target and --global")
        if not all_targets and not raw_target:
            raise ValueError("expected <target> or --global")
        target = GLOBAL_TARGET if all_targets else raw_target
        through = _parse_mail_id(a["through"]) if a.get("through") is not None else None
        res = FloodGuard.release(
            room.store,
            target=target,
            deliver_waiting=bool(a.get("deliver_waiting")),
            through=through,
            env=env,
        )
        return room._answer(data=res)
    raise ValueError(f"unknown flood subcommand: {sub!r}")


# @beacon[
#   id=oc-room@resolve_mail,
#   slice_labels=opc-room-api,opc-mail,
#   kind=ast,
#   comment=Public mail resolution producer for room mail resolve and steer --resend: invokes the sole core resolve_not_known writer once inside Store.write("state"), preserving I-3 authority and Neon generation holds and returning the canonical Room answer.,
# ]
def resolve_mail(room: Room, target: int | str, action: str, *, env=None) -> dict:
    """Resolve one not known message through the core owner and return its Room answer."""
    from engine.state import messages as state_messages

    mid = _parse_mail_id(target)
    with room.store.write("state") as tx:
        res = state_messages.resolve_not_known(tx, id=mid, action=action, env=env)
    return room._answer(data={"mail_id": f"M-{mid}", **res})


def _mail_resolve(room: Room, a: dict, *, env=None) -> dict:
    """Validate the resolve operands; all state and authority rules belong to the core."""
    positional, option = a.get("resolve_action"), a.get("action")
    if not a.get("target") or not (positional or option):
        raise ValueError("expected mail resolve M-<n> drop|resend or M-<n> --action drop|resend")
    if positional is not None and option is not None and positional != option:
        raise ValueError("positional action and --action contradict each other")
    return resolve_mail(room, a["target"], positional or option, env=env)


def _append_answer_display(record_ap: str, msg: dict, body: str, *, wf_factory=None) -> dict:
    """Post-commit Workflowy display append for a committed answer whose root ask carries a record AP."""
    from oc_common import WorkflowyHTTP

    factory = WorkflowyHTTP if wf_factory is None else wf_factory
    text = f"## Answer (M-{msg['id']})\n\n{body}"

    async def _push():
        async with factory() as wf:
            return await wf.call(
                "node",
                "append_note",
                {"node_handle": record_ap, "text": text, "separator": "\n\n"},
            )

    reply = asyncio.run(_push())
    if isinstance(reply, dict) and reply.get("success") is False:
        raise RuntimeError(str(reply.get("error") or reply))
    return {"record": record_ap, "appended": True}


# @beacon[
#   id=oc-room@_mail_answer,
#   slice_labels=opc-room-api,opc-mail,
#   kind=ast,
#   comment=Answer one ask M-<n> with --file F via I-3 attested Mail.send(kind='answer', reply_to=n, body=body) using steering delivery; append the answer to its record AP after commit when set, and attach delivery-aware Room.recipient_disposition and formatted stderr notice without a second deliverer or close_on_done refusal.,
# ]
def _mail_answer(room: Room, a: dict, *, env=None, wf_factory=None) -> dict:
    """Answer one ask (exact 2 CLI args: M-<n> and --file F); post-commit record append never rolls back."""
    from engine.msg import Mail

    mid = _parse_mail_id(a["target"])
    body = _read_text_arg(a["file"])
    msg, created = Mail(room.store, clock=room.clock).send(
        kind="answer",
        reply_to=mid,
        body=body,
        env=env,
    )
    data = {**msg, "created": created}

    # Resolve root ask's record AP from the committed store (never roll back on display failure).
    root_id = msg.get("reply_to") or mid
    root_ans = room.message(root_id)
    record_ap = (root_ans.get("data") or {}).get("record") if root_ans.get("ok") else None
    if record_ap:
        try:
            data["display"] = _append_answer_display(record_ap, msg, body, wf_factory=wf_factory)
        except Exception as error:  # noqa: BLE001 — post-commit display failure is loud and never rolls back
            err_text = f"{type(error).__name__}: {error}"
            print(f"warning: answer M-{msg['id']} committed, but display append to {record_ap} failed: {err_text}", file=sys.stderr)
            data["display"] = {"record": record_ap, "appended": False, "error": err_text}

    _attach_delivery_disposition(room, msg, data)
    return room._answer(data=data)


# ------------------------------------------------------------------ Retained subsystem CLI handlers


def _room_record(room: Room, a: dict, *, env=None) -> dict:
    from engine.prog import ProgRecords

    sub = a["record_verb"]
    program = _canonical_program(a["target"])
    if sub == "get":
        record = ProgRecords.get(room.store, program, a["kind"], a.get("id") or "current")
        if record is None:
            return _failure("not_found", f"no {a['kind']} record holds {a.get('id') or 'current'}")
        return room._answer(data=record.to_dict())
    if sub == "list":
        rows = ProgRecords.list_typed_records(
            room.store, a["kind"], program=program, open_only=bool(a.get("open_only"))
        )
        return room._answer(items=[row.to_dict() for row in rows])
    _require_i3_caller(room.store, env=env)
    body = json.loads(Path(a["body_file"]).read_text(encoding="utf-8"))
    if not isinstance(body, dict):
        raise ValueError("a record body is one JSON object")
    record = ProgRecords(room.store).put_typed_record(
        program,
        a["kind"],
        a.get("id") or "current",
        body,
        expected_version=a.get("expect_version"),
    )
    return room._answer(data=record.to_dict())


def _prog_command(room: Room, a: dict, page: dict) -> dict:
    return room.prog_records(
        a["target"],
        kind=a.get("kind"),
        open_only=bool(a.get("open")),
        limit=page["limit"],
        cursor=page["cursor"],
    )


def _fork_program_items(args: dict) -> list[dict]:
    items = []
    if args.get("program_json") is not None:
        items = json.loads(_read_text_arg(args["program_json"]))
        if not isinstance(items, list):
            raise ValueError("--program-json must contain a JSON array")
    for spec in args.get("program_item") or ():
        if spec.lstrip().startswith("{"):
            item = json.loads(spec)
        else:
            disposition, sep, tail = spec.partition("=")
            if not sep:
                raise ValueError("--program-item is a JSON object or DISPOSITION=AP[=NOTE]")
            program, note_sep, note = tail.partition("=")
            item = {"disposition": disposition, "program_ap": program or None}
            if note_sep:
                item["note"] = note
        if not isinstance(item, dict):
            raise ValueError("--program-item must describe one JSON object")
        items.append(item)
    return items


def _fork_cli(room: Room, args: dict, *, env=None) -> dict:
    from engine.seats.forks import ForkReports

    sub = args["fork_verb"]
    if sub == "get":
        return room.fork_report(args["fork_session"])
    if sub == "list":
        return room.fork_reports(
            manager_session_num=args.get("manager_session"),
            program_ap=args.get("program"),
            limit=args.get("limit", 20),
            cursor=args.get("cursor"),
        )
    _require_i3_caller(room.store, env=env)
    values = {
        key: args.get(key)
        for key in (
            "manager_session_sub", "manager_session_id", "fork_kind", "route_kind", "ring_mode",
            "receipt_ap", "human_page_ap", "pending_program_ap", "expected_version",
        )
    }
    values.update(_t3_text_values(args, ("route_summary", "ring_reason", "pending_reason")))
    report = ForkReports(room.store, clock=room.clock).record(
        args["fork_session"],
        manager_session_num=args["manager_session"],
        programs=_fork_program_items(args),
        **values,
    )
    return room._answer(data=report)


def _card_cli(room: Room, args: dict, *, env=None) -> dict:
    """Typed card read or partial upsert over `prog_cards` (no --kind; kind lives on Room.program_kind)."""
    from engine.prog.cards import CardsStore

    sub = args["card_verb"]
    if sub == "get":
        return room.card(args["program"])
    if sub == "list":
        return room.program_cards(limit=args.get("limit", 20), cursor=args.get("cursor"))
    names = ("card_ap", "purpose_rev", "purpose_why", "result_state", "result_report_ap", "expected_version")
    values = {key: args[key] for key in names if key in args}
    values.update(
        _t3_text_values(
            args,
            (
                "purpose_text", "purpose_by", "progress_text", "progress_by",
                "result_text", "result_no_report_reason", "result_by",
            ),
        )
    )
    return room._answer(
        data=CardsStore(room.store, clock=room.clock).upsert_card(
            args["program"], caller=None, env=env, **values
        )
    )


def _owed_cli(room: Room, args: dict, *, env=None) -> dict:
    from engine.prog.cards import CardsStore

    sub = args["owed_verb"]
    if sub == "list":
        return room.owed(
            program=args.get("program"),
            state=args.get("state"),
            actor=args.get("actor"),
            exclude_action_kinds=args["exclude_action_kind"],
            limit=args.get("limit", 20),
            cursor=args.get("cursor"),
        )
    cards = CardsStore(room.store, clock=room.clock)
    values = {"state": args["state"], "expected_version": args.get("expected_version")}
    if sub == "close":
        item = cards.close_owed(args["program"], args["owed_id"], caller=None, env=env, **values)
    else:
        values.update(_t3_text_values(args, ("text",)))
        item = cards.put_owed(
            args["program"],
            args["owed_id"],
            caller=None,
            env=env,
            action_kind=args["action_kind"],
            owners=args["owners"].split(","),
            urgency=args["urgency"],
            source_ref=args.get("source_ref"),
            **values,
        )
    return room._answer(data=item)


def _notes_page(room: Room, args: dict, page: dict) -> dict:
    answer = room.notes(
        subject=args.get("subject"),
        subject_kind=args.get("kind"),
        subject_prefix=args.get("subject_prefix"),
        state=args["state"],
        include_parts=args["parts"],
        **page,
    )
    if args["body"] and answer.get("ok"):
        for item in answer.get("items") or ():
            single = room.note(
                item["subject_kind"],
                item["subject_id"],
                include_parts=False,
                include_captured=True,
            )
            if single.get("ok") and single.get("data") is not None:
                item["captured"] = single["data"].get("captured")
    return answer


def _subject_id(subject: str, kind: str) -> str:
    prefix = {
        "turn": "turn:",
        "session": "session:",
        "view_saved": "view:",
        "view_recent": "view:",
        "program": "program:",
    }.get(kind)
    if prefix is None:
        raise ValueError(f"not a note subject kind: {kind!r}")
    return subject[len(prefix):] if subject.startswith(prefix) else subject


def _read_parts(path: str) -> list:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError("--parts-file is a JSON array of note parts")
    return data


def _mark_data(row):
    if row is None:
        return None
    return {
        "id": row.id, "subject": row.subject, "kind": row.kind, "value": row.value,
        "meta": row.meta, "set_at": row.set_at, "cleared_at": row.cleared_at, "version": row.version,
    }


def _note_data(row):
    if row is None:
        return None
    return {
        "id": row.id, "subject": row.subject, "subject_kind": row.subject_kind,
        "subject_id": row.subject_id, "text": row.text, "captured_sha256": row.captured_sha256,
        "created_at": row.created_at, "updated_at": row.updated_at, "noted_at": row.noted_at,
        "state": row.state, "version": row.version,
        "parts": [
            {
                "seq": part.seq, "kind": part.kind,
                "authorship_source": part.authorship_source,
                "text": part.text, "source_refs": part.source_refs,
            }
            for part in row.parts
        ],
    }


def _view_data(row):
    if row is None:
        return None
    return {
        "view_id": row.view_id, "root_kind": row.root_kind, "root_ref": row.root_ref,
        "render_spec": row.render_spec, "root_title": row.root_title,
        "root_description": row.root_description, "saved": row.saved, "saved_at": row.saved_at,
        "saved_device": row.saved_device, "last_opened_at": row.last_opened_at,
        "last_device": row.last_device, "created_at": row.created_at,
        "updated_at": row.updated_at, "cleared_at": row.cleared_at, "version": row.version,
    }


def _mark_cli(room: Room, args: dict, *, env=None) -> dict:
    from engine.mark import MarkStore

    _require_i3_caller(room.store, env=env)
    marks = MarkStore(room.store)
    if args["action"] == "set":
        row = marks.set_mark(
            args["subject"], args["kind"], value=args["value"], expected_version=args.get("expect_version")
        )
    else:
        row = marks.clear_mark(
            args["subject"], args["kind"], value=args["value"], expected_version=args.get("expect_version")
        )
    return room._answer(data=_mark_data(row))


def _note_cli(room: Room, args: dict, *, env=None) -> dict:
    from engine.mark import MarkNotFoundError, MarkStore

    _require_i3_caller(room.store, env=env)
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
        note, outcome = MarkStore(room.store).put_note(
            kind, subject_id, text=text, parts=parts, expected_version=args.get("expect_version")
        )
        return room._answer(data={**_note_data(note), "outcome": outcome.outcome})
    note = MarkStore(room.store).delete_note(kind, subject_id, expected_version=args.get("expect_version"))
    if note is None:
        raise MarkNotFoundError(f"no note for {kind}:{subject_id}")
    return room._answer(data=_note_data(note))


def _view_cli(room: Room, args: dict, *, env=None) -> dict:
    from engine.mark import MarkNotFoundError, MarkStore

    _require_i3_caller(room.store, env=env)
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
        row = MarkStore(room.store).save_view(
            view_id=view_id,
            root_kind=args.get("root_kind"),
            root_ref=args.get("root_ref"),
            render_spec=spec,
            root_title=args.get("title"),
            root_description=args.get("description"),
            expected_version=args.get("expect_version"),
        )
        return room._answer(data=_view_data(row))
    if not view_id:
        raise ValueError("view forget needs a view id")
    row = MarkStore(room.store).forget_view(
        view_id, remove_recent=args["remove_recent"], expected_version=args.get("expect_version")
    )
    if row is None:
        raise MarkNotFoundError(f"no view {view_id}")
    return room._answer(data=_view_data(row))


# ------------------------------------------------------------------ Relay roots (I-15)


def _parse_chain(value: str) -> list[str]:
    """Validate a nearest-first comma-separated chain without changing its entries."""
    if not isinstance(value, str) or not value:
        raise ValueError("--chain requires a non-empty comma-separated session chain")
    parts = value.split(",")
    if any(not part.strip() for part in parts):
        raise ValueError("--chain entries must not be empty")
    return parts


def _i15_error(code: str, message: str, *, as_of: float | None = None) -> dict:
    """Keep named I-4/I-15 failures false and identical in JSON, text and exit selection."""
    return {
        "ok": False,
        "code": code,
        "message": message,
        "as_of": time.time() if as_of is None else as_of,
        "data": None,
        "items": None,
        "has_more": False,
        "next_cursor": None,
        "error": {"code": code, "message": message},
    }


# @beacon[
#   id=oc-room@_relay_roots,
#   slice_labels=opc-room-api,opc-relay-series,
#   kind=ast,
#   comment=Adapt the caller's nearest-first chain through Room.session_chain once; separate relay-leg scope from exact series roots and preserve named read failures.,
# ]
def _relay_roots(room: Room, args) -> dict:
    """Read relay-leg scope once, then exact series roots for that matched leg only."""
    raw_chain = args.get("chain") if isinstance(args, dict) else getattr(args, "chain", None)
    chain = _parse_chain(raw_chain)
    chain_ans = room.session_chain(chain)
    if not chain_ans.get("ok"):
        code = chain_ans.get("code") or (chain_ans.get("error") or {}).get("code")
        message = (
            chain_ans.get("message")
            if chain_ans.get("message") is not None
            else (chain_ans.get("error") or {}).get("message")
        )
        if not code or not isinstance(message, str):
            raise StoreError("Room.session_chain returned a malformed error answer")
        return _i15_error(code, message, as_of=chain_ans.get("as_of"))
    row = chain_ans.get("data") or {}
    if not row.get("found") or row.get("role") != "relay-leg":
        return room._answer(data={"found": False})
    leg_id, socket = row["id"], row["socket"]
    roots_ans = room.relay_roots(leg_id)
    if not roots_ans.get("ok"):
        code = roots_ans.get("code") or (roots_ans.get("error") or {}).get("code")
        message = (
            roots_ans.get("message")
            if roots_ans.get("message") is not None
            else (roots_ans.get("error") or {}).get("message")
        )
        if not code or not isinstance(message, str):
            raise StoreError("Room.relay_roots returned a malformed error answer")
        return _i15_error(code, message, as_of=roots_ans.get("as_of"))
    roots_data = roots_ans.get("data") or {}
    if roots_data.get("found") is True:
        roots_found, worktree, scratch = True, roots_data["worktree"], roots_data["scratch"]
    else:
        roots_found, worktree, scratch = False, None, None
    return room._answer(
        data={
            "found": True,
            "leg": leg_id,
            "socket": socket,
            "roots_found": roots_found,
            "worktree": worktree,
            "scratch": scratch,
        }
    )


# ------------------------------------------------------------------ Allocator CLI (C1c + CQ-2a/b)


def _queue_fields(args: dict) -> dict:
    fields = {}
    for source, column in (
        ("care", "care"), ("words", "words"), ("note", "note"), ("state", "state"),
        ("sort_order", "sort_order"), ("lines_min", "lines_min"), ("lines_max", "lines_max"),
        ("lines_fixed", "lines_fixed"), ("audit_level", "audit_level"),
        ("cap_pool", "cap_pool"), ("cap_kind", "cap_kind"), ("cap_value", "cap_value"),
        ("cap_unit", "cap_unit"),
    ):
        if args.get(source) is not None:
            fields[column] = args[source]
    if args.get("class_name"):
        fields["class"] = args["class_name"]
    if args.get("unlined"):
        fields["unlined"] = 1
    if args.get("audit_final"):
        fields["audit_final"] = 1
    if args.get("start_cmd"):
        fields["start_cmd_json"] = list(args["start_cmd"])
    return fields


def _ladder_scope(text: str | None) -> tuple[str, str]:
    raw = str(text or "global").strip()
    if raw == "global":
        return "global", "*"
    if raw.startswith("crunch_overlay:"):
        key = raw.split(":", 1)[1].strip()
        if not key:
            raise ValueError("--scope crunch_overlay needs its caller scope, e.g. crunch_overlay:boom")
        return "crunch_overlay", key
    if raw.startswith("program:"):
        from engine.alloc import canonical_program

        return "program", canonical_program(raw.split(":", 1)[1])
    raise ValueError("--scope expects global|crunch_overlay:boom|program:[ap:CORE]")


def _ladder_rungs(ladder_id: str, args: dict) -> list[dict]:
    """Three-tier ladder rungs only (preferred, acceptable, last_resort); no company_facing.

    Each flag value may be a comma-separated list; agents are trimmed, ordered as given, and empty or
    duplicate agents within one tier are rejected as ValueError (invalid_argument).
    """
    rungs = []
    for tier, key in (("preferred", "preferred"), ("acceptable", "acceptable"), ("last_resort", "last_resort")):
        seen: set[str] = set()
        ordinal = 0
        for raw in args.get(key) or []:
            for part in str(raw).split(","):
                agent = part.strip()
                if not agent:
                    raise ValueError(f"invalid --{key.replace('_', '-')} rung list: {raw!r}")
                if agent in seen:
                    raise ValueError(f"duplicate --{key.replace('_', '-')} rung agent: {agent!r}")
                seen.add(agent)
                rungs.append({"ladder_id": ladder_id, "tier": tier, "ordinal": ordinal, "agent": agent})
                ordinal += 1
    return rungs


def _export_mirrors(room: Room, args: dict, *, wf_factory=None) -> dict:
    """Thin display verb over engine.alloc.render for queue [ap:153CP4] and ladders [ap:UM3CSW] (CQ-2b)."""
    from engine.alloc import render as alloc_render
    from engine.store import StoreError

    room.store.check_reader_floors()
    pages = args.get("page") or "both"
    wanted = ["queue", "ladders"] if pages == "both" else [pages]
    if args.get("dry_run"):
        texts = {}
        try:
            if "queue" in wanted:
                texts["queue"] = alloc_render.render_queue_mirror(alloc_render.queue_snapshot(room))
            if "ladders" in wanted:
                texts["ladders"] = alloc_render.render_ladders_mirror(alloc_render.ladders_snapshot(room))
        except (StoreError, ValueError) as error:
            return _failure(getattr(error, "code", None) or "unknown_coverage", str(error))
        return room._answer(data={"dry_run": True, "pages": wanted, "texts": texts})

    if wf_factory is None:
        from oc_common import WorkflowyHTTP

        wf_factory = WorkflowyHTTP

    # Pre-verify Room snapshot readability and mirror rendering before opening Workflowy client.
    try:
        if "queue" in wanted:
            alloc_render.render_queue_mirror(alloc_render.queue_snapshot(room))
        if "ladders" in wanted:
            alloc_render.render_ladders_mirror(alloc_render.ladders_snapshot(room))
    except (StoreError, ValueError) as error:
        return _failure(getattr(error, "code", None) or "unknown_coverage", str(error))

    async def _run_sync():
        pushed = {}
        try:
            async with wf_factory() as wf:
                for kind in wanted:
                    sync = (
                        alloc_render.sync_queue_mirror
                        if kind == "queue"
                        else alloc_render.sync_ladders_mirror
                    )
                    try:
                        pushed[kind] = await sync(room, wf)
                    except Exception as error:  # noqa: BLE001 — report every page failure explicitly
                        pushed[kind] = {
                            "mirror_synced": False,
                            "handle": alloc_render.MIRROR_HANDLES[kind],
                            "error": f"{type(error).__name__}: {error}",
                        }
        except Exception as error:  # noqa: BLE001 — client open failure fails every requested page
            for kind in wanted:
                pushed.setdefault(
                    kind,
                    {
                        "mirror_synced": False,
                        "handle": alloc_render.MIRROR_HANDLES[kind],
                        "error": f"{type(error).__name__}: {error}",
                    },
                )
        return pushed

    pushed = asyncio.run(_run_sync())
    failed = {
        kind: info for kind, info in pushed.items() if not (isinstance(info, dict) and info.get("mirror_synced") is True)
    }
    if failed:
        parts = [f"{kind} ({info.get('handle') or '?'}): {info.get('error') or 'failed'}" for kind, info in failed.items()]
        return _failure(
            "mirror_sync_failed",
            f"allocator export-mirrors failed for {', '.join(failed)}: {'; '.join(parts)}",
            data={"pages": wanted, "pushed": pushed, "failed": list(failed.keys())},
        )
    return room._answer(data={"pages": wanted, "pushed": pushed})


# @beacon[
#   id=oc-room@allocator_sub,
#   slice_labels=opc-allocator,opc-room-api,opc-mail,
#   kind=ast,
#   comment=Route surviving allocator subcommands (queue, holds, spikes, ladders, directive, export-mirrors) over Room.allocator*, I-3 fenced Allocator, allocator_actuation.send_steer (zero second admission check), and engine.alloc.render mirrors (reporting per-page failures loudly), using exact stored ladder/directive selectors where one identity is requested; zero table-existence probes, actor defaults, or retired subcommands.,
# ]
def _allocator_sub(room: Room, args: dict, target: str, *, env=None, wf_factory=None) -> dict:
    """Thin adapter for surviving allocator reads, I-3 fenced acts, and one-way mirror export."""
    action, entity = args.get("program") or None, args.get("sub")
    limit = args.get("limit")

    if target == "queue":
        if action in (None, "list", "get"):
            answer = room.allocator_queue(
                program=entity if action == "get" else None,
                class_name=args.get("class_name"),
                include_removed=bool(args.get("all")),
            )
            if answer.get("error") or not answer.get("ok"):
                return answer
            if action == "get" and not answer.get("items"):
                return _failure("not_found", f"no queue entry for {entity}")
            return answer
        from engine.alloc import Allocator, UNSET, canonical_program

        if not entity:
            raise ValueError(f"allocator queue {action} needs a program")
        key = canonical_program(entity)
        expect_ver = UNSET if args.get("expect_version") is None else args["expect_version"]
        if action == "set":
            fields = _queue_fields(args)
            existing = room.allocator_queue(program=key, include_removed=True)
            if not existing.get("ok"):
                return existing
            rows = existing.get("items") or []
            if rows:
                Allocator(room.store).set_queue_entry(
                    queue_key=rows[0]["queue_key"],
                    expected_version=expect_ver,
                    env=env,
                    **fields,
                )
            else:
                Allocator(room.store).create_queue_entry(
                    queue_key=key,
                    program=key,
                    env=env,
                    **fields,
                )
            return room.allocator_queue(program=key)
        if action == "remove":
            Allocator(room.store).remove_queue_entry(queue_key=key, expected_version=expect_ver, env=env)
            return room._answer(data={"queue_key": key, "removed": 1})
        raise ValueError("expected allocator queue list|get|set|remove")

    if target == "holds":
        if action in (None, "list", "get", "check"):
            if action == "check" and args.get("all"):
                raise ValueError("--all is not valid with allocator holds check")
            answer = room.allocator_holds(
                program=entity,
                active_only=True if action == "check" else not bool(args.get("all")),
            )
            if answer.get("error") or not answer.get("ok"):
                return answer
            if action == "check":
                held = bool(answer.get("items"))
                return room._answer(data={"program": entity, "held": held, "hold": (answer.get("items") or [None])[0]})
            return answer
        from engine.alloc import Allocator, UNSET, canonical_program

        if action == "set":
            if not entity:
                raise ValueError("allocator holds set needs a program")
            release_kind = args.get("release_kind")
            if not release_kind:
                raise ValueError("allocator holds set requires typed --release-kind resume|manual|sealed|at")
            key = canonical_program(entity)
            release_at = _when(args.get("release_at")) if args.get("release_at") is not None else None
            blockers = list(args.get("blocker") or [])
            queue_key = key
            existing_q = room.allocator_queue(program=key, include_removed=True)
            if not existing_q.get("ok"):
                return existing_q
            if existing_q.get("items"):
                queue_key = existing_q["items"][0]["queue_key"]
            Allocator(room.store).create_hold(
                hold_id=f"hold:{key}:{uuid.uuid4().hex[:12]}",
                queue_key=queue_key,
                program=key,
                held_at=_when(args.get("held_at")),
                release_kind=release_kind,
                release_at=release_at,
                reason_text=str(args.get("hold") or args.get("reason") or ""),
                blockers=blockers,
                env=env,
            )
            return room.allocator_holds(program=key)
        if action == "lift":
            if not entity:
                raise ValueError("allocator holds lift needs a hold id or a program")
            expect_ver = UNSET if args.get("expect_version") is None else args["expect_version"]
            hold_id = entity
            if entity.strip().lower().startswith("[ap:"):
                holds_ans = room.allocator_holds(program=canonical_program(entity), active_only=True)
                if not holds_ans.get("ok"):
                    return holds_ans
                items = holds_ans.get("items") or []
                if not items:
                    return _failure("not_found", f"no active hold for {entity}")
                if len(items) > 1:
                    raise ValueError(f"multiple active holds for {entity}; pass an explicit hold_id")
                hold_id = items[0]["hold_id"]
            lifted = Allocator(room.store).lift_hold(
                hold_id=hold_id,
                reason=str(args.get("reason") or ""),
                expected_version=expect_ver,
                env=env,
            )
            return room._answer(data=lifted)
        raise ValueError("expected allocator holds list|get|set|lift|check")

    if target == "spikes":
        if action in (None, "list", "get"):
            return room.allocator_spikes(active_only=not bool(args.get("all")), family=(entity or None))
        from engine.alloc import Allocator, UNSET

        expect_ver = UNSET if args.get("expect_version") is None else args["expect_version"]
        if action == "set":
            starts = _when(args.get("starts_at"))
            release_by = _when(args.get("release_by"))
            if starts is None or release_by is None:
                raise ValueError("allocator spikes set requires --from and --release-by")
            if args.get("pace") is None:
                raise ValueError("allocator spikes set requires explicit --pace")
            why = _read_text_arg(args["why_file"]) if args.get("why_file") is not None else str(args.get("why") or "")
            label = str(args.get("label") or entity or "").strip()
            if not label:
                raise ValueError("allocator spikes set requires --label or a spike id")
            Allocator(room.store).create_spike(
                spike_id=entity or f"spike:{label}:{int(starts)}",
                label=label,
                starts_at=starts,
                release_by=release_by,
                pace=float(args["pace"]),
                state=args.get("state") or "pending",
                note=why,
                programs=list(args.get("for_programs") or ()),
                families=list(args.get("families") or ()),
                env=env,
            )
            return room.allocator_spikes()
        if action == "expire":
            if not entity:
                raise ValueError("allocator spikes expire needs a spike id")
            expired = Allocator(room.store).set_spike(
                spike_id=entity,
                state="expired",
                cancelled_at=time.time(),
                expected_version=expect_ver,
                env=env,
            )
            return room._answer(data=expired)
        raise ValueError("expected allocator spikes list|get|set|expire")

    if target == "ladders":
        if action in (None, "list", "get"):
            return room.allocator_ladders(program=entity, resolved=False)
        if action == "resolve":
            scope = str(args.get("scope") or "")
            overlay = scope.split(":", 1)[1] if scope.startswith("crunch_overlay:") else None
            program = entity or (scope.split(":", 1)[1] if scope.startswith("program:") else None)
            return room.allocator_ladders(program=program, overlay_scope=overlay, resolved=True)
        from engine.alloc import Allocator, ConflictError, UNSET, canonical_program

        scope_kind, scope_key = _ladder_scope(args.get("scope"))
        name = args.get("ladder") or entity
        expect_ver = UNSET if args.get("expect_version") is None else args["expect_version"]
        has_rungs = any(args.get(k) for k in ("preferred", "acceptable", "last_resort"))
        if action == "set":
            if not name:
                raise ValueError("allocator ladders set needs a ladder name")
            ladder_id = f"{scope_kind}:{scope_key}:{name}"
            existing = room.allocator_ladders(
                ladder_id=ladder_id,
                program=canonical_program(scope_key) if scope_kind == "program" else None,
                overlay_scope=scope_key if scope_kind == "crunch_overlay" else None,
                resolved=False,
            )
            if not existing.get("ok"):
                return existing
            found_row = next(
                (row for row in (existing.get("items") or ()) if row.get("ladder_id") == ladder_id), None
            )
            found = found_row is not None
            rungs = _ladder_rungs(ladder_id, args) if has_rungs else []
            if args.get("dry_run"):
                if found:
                    header_fields = {}
                    if args.get("roles"):
                        header_fields["roles_json"] = list(args["roles"])
                    if "disable" in args:
                        header_fields["enabled"] = 0
                    planned = {
                        "operation": "update" if (header_fields or has_rungs) else "unchanged",
                        "header_fields": header_fields,
                        "replace_rungs": has_rungs,
                        "rungs": rungs,
                    }
                else:
                    planned = {
                        "operation": "create",
                        "header_fields": {
                            "roles_json": list(args.get("roles") or []),
                            "enabled": 0 if args.get("disable") else 1,
                        },
                        "replace_rungs": has_rungs,
                        "rungs": rungs,
                    }
                return room._answer(data={
                    "dry_run": True,
                    "action": "set",
                    "ladder_id": ladder_id,
                    "scope_kind": scope_kind,
                    "scope_key": scope_key,
                    "ladder_name": name,
                    "planned": planned,
                })
            allocator = Allocator(room.store)
            if found:
                header_fields = {}
                if args.get("roles"):
                    header_fields["roles_json"] = list(args["roles"])
                if "disable" in args:
                    header_fields["enabled"] = 0
                if header_fields or not has_rungs:
                    allocator.set_ladder(
                        ladder_id=ladder_id,
                        expected_version=expect_ver,
                        env=env,
                        **header_fields,
                    )
                if has_rungs:
                    allocator.set_ladder_rungs(
                        ladder_id=ladder_id,
                        rungs=rungs,
                        expected_version=UNSET if header_fields else expect_ver,
                        env=env,
                    )
            else:
                allocator.create_ladder(
                    ladder_id=ladder_id,
                    scope_kind=scope_kind,
                    scope_key=scope_key,
                    ladder_name=name,
                    roles_json=list(args.get("roles") or []),
                    enabled=0 if args.get("disable") else 1,
                    rungs=rungs if has_rungs else (),
                    env=env,
                )
            return room.allocator_ladders(program=canonical_program(scope_key) if scope_kind == "program" else None)
        if action == "remove":
            if args.get("dry_run"):
                if bool(args.get("all")):
                    existing = room.allocator_ladders(
                        scope_kind=scope_kind,
                        program=canonical_program(scope_key) if scope_kind == "program" else None,
                        overlay_scope=scope_key if scope_kind == "crunch_overlay" else None,
                        resolved=False,
                    )
                    if not existing.get("ok"):
                        return existing
                    targets = [
                        row["ladder_id"]
                        for row in (existing.get("items") or ())
                        if row.get("scope_kind") == scope_kind and row.get("scope_key") == scope_key
                    ]
                    return room._answer(data={
                        "dry_run": True,
                        "action": "remove",
                        "ladder_id": None,
                        "planned": {"all": True, "ladder_ids": targets, "removed": len(targets)},
                    })
                if not name:
                    raise ValueError("allocator ladders remove needs a ladder name or --all")
                ladder_id = f"{scope_kind}:{scope_key}:{name}"
                existing = room.allocator_ladders(
                    ladder_id=ladder_id,
                    program=canonical_program(scope_key) if scope_kind == "program" else None,
                    overlay_scope=scope_key if scope_kind == "crunch_overlay" else None,
                    resolved=False,
                )
                if not existing.get("ok"):
                    return existing
                row = next(
                    (row for row in (existing.get("items") or ()) if row.get("ladder_id") == ladder_id), None
                )
                if row is None or (expect_ver is not UNSET and row.get("version") != expect_ver):
                    raise ConflictError("alloc_ladders: stale version or missing row")
                return room._answer(data={
                    "dry_run": True,
                    "action": "remove",
                    "ladder_id": ladder_id,
                    "planned": {"ladder_id": ladder_id, "removed": 1},
                })
            allocator = Allocator(room.store)
            if bool(args.get("all")):
                existing = room.allocator_ladders(
                    scope_kind=scope_kind,
                    program=canonical_program(scope_key) if scope_kind == "program" else None,
                    overlay_scope=scope_key if scope_kind == "crunch_overlay" else None,
                    resolved=False,
                )
                if not existing.get("ok"):
                    return existing
                targets = [
                    row["ladder_id"]
                    for row in (existing.get("items") or ())
                    if row.get("scope_kind") == scope_kind and row.get("scope_key") == scope_key
                ]
                for lid in targets:
                    allocator.remove_ladder(ladder_id=lid, expected_version=UNSET, env=env)
                return room._answer(data={"removed": len(targets)})
            if not name:
                raise ValueError("allocator ladders remove needs a ladder name or --all")
            removed = allocator.remove_ladder(
                ladder_id=f"{scope_kind}:{scope_key}:{name}",
                expected_version=expect_ver,
                env=env,
            )
            return room._answer(data={"removed": removed})
        raise ValueError("expected allocator ladders list|get|set|remove|resolve")

    if target == "directive":
        if action in (None, "list"):
            return room.allocator_directives(
                program=entity,
                disposition=args.get("disposition"),
                limit=20 if limit is None else limit,
                cursor=args.get("cursor"),
            )
        if action == "get":
            if not entity:
                raise ValueError("allocator directive get needs a directive id")
            answer = room.allocator_directives(directive_id=entity)
            if answer.get("error") or not answer.get("ok"):
                return answer
            found = [row for row in answer.get("items") or () if row.get("directive_id") == entity]
            if not found:
                return _failure("not_found", f"directive not found: {entity}")
            return room._answer(data=found[0])
        if action == "commit":
            import allocator_actuation
            from engine.alloc import canonical_program

            if args.get("dry_run"):
                raise ValueError("allocator directive commit does not support --dry-run")
            if not entity:
                raise ValueError("allocator directive commit needs a program")
            verb = args.get("directive_verb")
            if verb not in ("run", "pause", "halt", "stop"):
                raise ValueError("allocator directive commit needs --verb run|pause|halt|stop")
            expect_ver = args.get("expect_version")
            if expect_ver is None:
                raise ValueError("allocator directive commit requires explicit --expect-version")
            why = _read_text_arg(args["why_file"]) if args.get("why_file") is not None else str(args.get("why") or "")
            if not why.strip():
                raise ValueError("allocator directive commit requires --why or --why-file")

            decision: dict = {"action": verb, "why": why}
            if args.get("lines_cap") is not None:
                decision["lines"] = args["lines_cap"]
            if args.get("audit_level") is not None:
                decision["audit_level"] = args["audit_level"]
            if args.get("close"):
                decision["closed_families"] = [str(f).strip() for f in args["close"] if str(f).strip()]
            if args.get("seat"):
                seats_map: dict[str, list[dict]] = {}
                for value in args["seat"]:
                    role, sep, agent = str(value).partition("=")
                    role, agent = " ".join(role.lower().split()), agent.strip()
                    if not sep or not role or not agent:
                        raise ValueError("--seat expects ROLE=AGENT")
                    seats_map.setdefault(role, []).append({"agent": agent})
                decision["seats"] = seats_map
            if args.get("wait_until") is not None or args.get("wait_reason"):
                decision["until"] = args.get("wait_reason") or str(args.get("wait_until"))
            if args.get("summary_file") is not None:
                decision["line_summary"] = _read_text_arg(args["summary_file"])
            elif args.get("summary") is not None:
                decision["line_summary"] = args["summary"]
            if args.get("message_file") is not None:
                decision["message_body"] = _read_text_arg(args["message_file"])

            result = allocator_actuation.send_steer(
                canonical_program(entity),
                decision,
                expected_version=expect_ver,
                store=room.store,
                env=env,
            )
            return room._answer(data=result)
        raise ValueError("expected allocator directive list|get|commit")

    if target == "export-mirrors":
        return _export_mirrors(room, args, wf_factory=wf_factory)

    raise ValueError(f"unknown allocator subcommand: {target}")


# ------------------------------------------------------------------ Central dispatch


def dispatch(room: Room, args, *, env=None, wf_factory=None) -> dict:
    a = vars(args)
    verb = a["verb"]
    fresh, indexed = a.get("fresh", False), a.get("index_only", False)
    if fresh and indexed:
        raise ValueError("fresh and index_only are mutually exclusive")
    if fresh and verb in ("session", "sessions", "programs", "allocator", "purge", "report-turn-failure", *_MAIL_VERBS):
        raise ValueError(f"--fresh is not supported for {verb}")
    live = not indexed
    page = {"limit": a.get("limit", 20), "cursor": a.get("cursor")}

    if verb == "program":
        return _program_with_tree(room, a, live=live)
    if verb == "programs":
        return room.programs(
            lifecycle=a.get("lifecycle"),
            running=bool(a.get("running")),
            kind=a.get("kind"),
            include_sealed=bool(a.get("include_sealed")),
            limit=page["limit"],
            cursor=page["cursor"],
            live=live,
        )
    if verb == "session":
        ans = room.session(a["target"], live=live)
        err = ans.get("error") if isinstance(ans, dict) else None
        if isinstance(err, dict) and err.get("code") == "not_found":
            pref = room.session_by_prefix(a["target"])
            if (
                isinstance(pref, dict)
                and pref.get("ok")
                and isinstance(pref.get("data"), dict)
                and pref["data"].get("id")
            ):
                return room.session(pref["data"]["id"], live=live)
            perr = pref.get("error") if isinstance(pref, dict) else None
            if isinstance(perr, dict) and perr.get("code") == "ambiguous_prefix":
                return pref
        return ans
    if verb == "sessions":
        has_parent = a.get("parent") is not None
        has_program = a.get("program") is not None
        if has_parent == has_program:
            raise ValueError("sessions requires exactly one of --parent or --program")
        if has_parent:
            if a.get("closed"):
                raise ValueError("--closed is only valid with --program")
            return room.sessions_by_parent(
                a["parent"],
                role=a.get("role"),
                limit=page["limit"],
                cursor=page["cursor"],
                live=live,
            )
        if a.get("role") is not None:
            raise ValueError("--role is only valid with --parent")
        return room.sessions(
            program=a["program"],
            live_state="stopped" if a.get("closed") else "running",
            limit=page["limit"],
            cursor=page["cursor"],
            live=live,
        )
    if verb == "seat":
        return _seat_cli(room, a, env=env)
    if verb == "program-meta":
        return _program_meta_set(room, a, env=env)
    if verb == "session-meta":
        return _session_meta_set(room, a, env=env)
    if verb == "policy":
        return room.program_kind(a["target"])
    if verb == "purge":
        return room.purge(a["target"])
    if verb == "close":
        return _room_close(room, a, env=env)
    if verb == "report-turn-failure":
        return _report_turn_failure(room, a, env=env)
    if verb in ("pause", "unpause"):
        return _room_pause(room, a, undo=(verb == "unpause"), env=env, wf_factory=wf_factory)
    if verb == "seal":
        return _seal_program(room, a, env=env, wf_factory=wf_factory)
    if verb == "reopen":
        return _reopen_program(room, a, env=env)
    if verb == "mail":
        if a.get("sub") == "resolve":
            return _mail_resolve(room, a, env=env)
        if a.get("sub") == "obligation":
            if any(a.get(key) is not None for key in ("resolve_action", "action")):
                raise ValueError("resolve actions are only valid with mail resolve")
            if not a.get("target"):
                raise ValueError("expected mail obligation M-<n>")
            return room.ask_obligation(_parse_mail_id(a["target"]))
        if any(a.get(key) is not None for key in ("target", "resolve_action", "action")):
            raise ValueError("extra operands and --action are only valid with mail resolve or mail obligation")
        return _mail_read(room, a, page)
    if verb == "send":
        return _mail_send(room, a, env=env)
    if verb == "withdraw":
        return _mail_withdraw(room, a, env=env)
    if verb == "answer":
        return _mail_answer(room, a, env=env, wf_factory=wf_factory)
    if verb == "flood":
        return _flood_cli(room, a, env=env)
    if verb == "allocator":
        from engine.alloc import ConductorRetiredError, CoverageError

        target = a.get("target")
        if target in _ALLOC_SUBCOMMANDS:
            try:
                return _allocator_sub(room, a, target, env=env, wf_factory=wf_factory)
            except (CoverageError, ConductorRetiredError) as error:
                return _failure("unknown_coverage", str(error))
        if not target or a.get("program"):
            raise ValueError("expected allocator <PROGRAM> or allocator queue|holds|spikes|ladders|directive|export-mirrors")
        return room.allocator(target)
    if verb == "marks":
        return room.marks(
            kind=a.get("kind"),
            subject=a.get("subject"),
            subject_prefix=a.get("subject_prefix"),
            include_cleared=a["include_cleared"],
            include_tag_defs=a["include_tag_defs"],
            **page,
        )
    if verb == "notes":
        return _notes_page(room, a, page)
    if verb == "views":
        return room.views(saved=True if a["saved"] else None, recent=a["recent"], **page)
    if verb == "mark":
        return _mark_cli(room, a, env=env)
    if verb == "note":
        return _note_cli(room, a, env=env)
    if verb == "view":
        return _view_cli(room, a, env=env)
    if verb == "boom":
        return room.boom(a["target"], include_runs=a["runs"], body=a["body"])
    if verb == "boom-run":
        return room.boom_run(a["target"])
    if verb == "prog":
        return _prog_command(room, a, page)
    if verb == "record":
        return _room_record(room, a, env=env)
    if verb == "rulings":
        return room.rulings(
            since=a.get("since"),
            program=a.get("program"),
            outcome=a.get("outcome"),
            state=a.get("state"),
            **page,
        )
    if verb == "cards":
        return room.cards(program=a.get("program"), **page)
    if verb == "card":
        return _card_cli(room, a, env=env)
    if verb == "owed":
        return _owed_cli(room, a, env=env)
    if verb == "fork":
        return _fork_cli(room, a, env=env)
    if verb == "reports":
        if a["reports_verb"] == "get":
            return room.report(a["report_ap"])
        return room.reports(
            home_program=a.get("home_program"),
            program=a.get("program"),
            include_also=a.get("include_also", False),
            include_briefs=a.get("include_briefs", False),
            state=a.get("state"),
            report_kind=a.get("kind"),
            limit=page["limit"],
            cursor=page["cursor"],
        )
    if verb == "relay":
        sub = a["relay_verb"]
        if sub == "roots":
            return _relay_roots(room, a)
        if sub == "series":
            return room.relay_series(
                program_ap=a.get("program"),
                state=a.get("state"),
                limit=page["limit"],
                cursor=page["cursor"],
            )
        if sub == "handups":
            return room.relay_handups(a["series_ap"], leg_num=a.get("leg"))
        if sub == "evaluations":
            return room.relay_evaluations(a["series_ap"], leg_num=a.get("leg"))
        if sub == "piece-checks":
            return room.relay_piece_checks(a["series_ap"], piece_id=a.get("piece"), leg_num=a.get("leg"))
        if sub == "test-runs":
            return room.relay_test_runs(
                a["series_ap"],
                leg_num=a.get("leg"),
                scope_kind=a.get("scope_kind"),
                limit=page["limit"],
                cursor=page["cursor"],
            )
        return {
            "status": room.relay_status,
            "legs": room.relay_legs,
            "audit": room.relay_audit,
            "pieces": room.relay_pieces,
            "standing-lines": room.relay_standing_lines,
        }[sub](a["series_ap"])
    raise ValueError(f"unknown verb: {verb!r}")


# ------------------------------------------------------------------ Presentation & exit codes


def _at(ts) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _render_tree_lines(nodes: list[dict], depth: int = 0) -> list[str]:
    out: list[str] = []
    indent = "  " * (depth + 1)
    for node in nodes:
        row = node.get("session") or {}
        proc = row.get("live_state") or row.get("process") or "not known"
        out.append(
            f"{indent}{row.get('id') or '?'} · {row.get('role') or '?'} · {row.get('engine') or '?'} · {proc}"
        )
        out.extend(_render_tree_lines(node.get("children") or [], depth + 1))
    return out


def _t3_lines(answer: dict, verb: str, at: str) -> list[str]:
    data = answer.get("data") or {}
    items = answer.get("items")
    if items is not None:
        lines = [f"{verb} · {len(items)} listed · as of {at}"]
        for row in items:
            ident = next(
                (
                    row[key]
                    for key in (
                        "fork_session", "owed_id", "report_ap", "ap", "item_id", "audit_id",
                        "check_id", "run_id", "evaluation_num", "piece_id", "line_id",
                        "leg_num", "series_ap", "program",
                    )
                    if row.get(key) is not None
                ),
                "—",
            )
            detail = " · ".join(
                str(row[key])
                for key in (
                    "kind", "route_kind", "state", "status", "action_kind", "title", "text",
                    "risk", "route", "phase", "verdict", "landing", "confidence", "scope_kind",
                    "test_selector", "exit_code",
                )
                if row.get(key) is not None
            )
            owners = f" · owners {', '.join(row['owners'])}" if "owners" in row else ""
            lines.append(f"{ident}" + (f" · {detail}" if detail else "") + owners)
        return lines
    if not data:
        return []
    if verb == "reports":
        return [
            f"{data.get('report_ap')} · {data.get('title')} · {data.get('state')}"
            f" · briefs {len(data.get('briefs') or [])} · as of {at}"
        ]
    if verb == "relay" and "found" in data:
        if not data["found"]:
            return [f"relay roots · no row or not a relay leg · as of {at}"]
        socket_text = data["socket"] if data.get("socket") is not None else "not recorded"
        if data.get("roots_found"):
            scratch_text = data["scratch"] if data.get("scratch") is not None else "none"
            return [
                f"relay roots · {data['leg']} · socket {socket_text} · worktree {data['worktree']}"
                f" · scratch {scratch_text} · as of {at}"
            ]
        return [f"relay roots · {data['leg']} · socket {socket_text} · roots not found · as of {at}"]
    if verb == "relay":
        owner = data.get("owner_process")
        lines = [
            f"{data.get('series')} · {data.get('state')} · owner {owner if owner is not None else '?'}"
            f" · stop generation {data.get('stop_generation')} · as of {at}"
        ]
        if data.get("cancel_requested"):
            lines.append("cancel requested")
        for key, label in (
            ("ruling_ap", "ruling"),
            ("audit_status", "audit"),
            ("credited_head_sha", "credited head"),
        ):
            if data.get(key) is not None:
                lines.append(f"{label}: {data[key]}")
        if data.get("outcome"):
            outcome = data["outcome"]
            lines.append(f"outcome {outcome['code']} · {outcome['reason']} · {outcome['detail']}")
        if data.get("interim_return"):
            interim = data["interim_return"]
            lines.append(f"interim report {interim['report'] or 'none'} · consumed {interim['consumed']}")
        if data.get("report_error"):
            lines.append(f"report error: {data['report_error']}")
        return lines
    ident = data.get("fork_session") or data.get("program") or verb
    detail = data.get("route_kind") or data.get("state") or data.get("kind") or "recorded"
    lines = [f"{ident} · {detail} · version {data.get('version')} · as of {at}"]
    for key, label in (
        ("purpose_text", "Purpose"),
        ("progress_text", "Progress"),
        ("result_text", "Result"),
        ("text", "Owed"),
        ("route_summary", "Route"),
    ):
        if data.get(key):
            lines.append(f"{label}: {data[key]}")
    if "owners" in data:
        lines.append(f"Owners: {', '.join(data['owners'])}")
    return lines


def _format_mail_row(row: dict) -> str:
    mid = f"M-{row['id']}" if row.get("id") is not None else (row.get("mail_id") or "M-?")
    reply_part = f" · reply_to M-{row['reply_to']}" if row.get("reply_to") is not None else ""
    return (
        f"{mid} · {row.get('kind') or '?'} · {row.get('state') or '?'}{reply_part}"
        f" · to {row.get('to') or '?'} · from {row.get('sender') or 'not recorded'}"
    )


def present(answer: dict, verb: str) -> str:
    """Render one Room answer or typed refusal into concise human text."""
    at = _at(answer.get("as_of") if answer.get("as_of") is not None else time.time())
    data = answer.get("data") or {}
    lines: list[str] = []

    if verb in _T3_VERBS:
        lines.extend(_t3_lines(answer, verb, at))
    elif verb == "boom" and data:
        lines.append(
            f"{data.get('program') or '?'} · {data.get('program_uuid') or '?'}"
            f" · via {data.get('source') or '?'} · as of {at}"
        )
        account = data.get("account") or {}
        run = data.get("latest_run") or {}
        lines.append(
            f"standing · {account.get('last_attempt_state') or 'none'}"
            f" · published {account.get('published_run_id') or 'none'}"
            f" · run {run.get('run_id') or 'none'} · {run.get('state') or 'none'}"
        )
        if "runs" in data:
            lines.append(f"runs · {len(data.get('runs') or [])} listed")
        if data.get("body") is not None:
            lines.append(f"body · {len(data['body'])} chars")
    elif verb == "boom-run" and data:
        owner = data.get("owner_process")
        counts = data.get("waiter_process_counts") or {}
        a = "?" if counts.get("alive") is None else counts.get("alive")
        g = "?" if counts.get("gone") is None else counts.get("gone")
        u = "?" if counts.get("not known") is None else counts.get("not known")
        lines.append(
            f"{data.get('run_id') or '?'} · {data.get('program') or '?'}"
            f" · {data.get('state') or 'unknown'} · publication {data.get('publication_state') or '?'}"
            f" · owner {owner if owner is not None else '?'}"
            f" · waiters alive {a} · gone {g} · not known {u} · as of {at}"
        )
        lines.append(
            f"gatherer {data.get('gatherer_state') or 'none'} · writer {data.get('writer_state') or 'none'}"
            f" · {data.get('config_model') or '?'}/{data.get('config_effort') or '?'}"
        )
        if data.get("failed_stage") or data.get("error_code"):
            detail = f" · {data['error_detail']}" if data.get("error_detail") else ""
            lines.append(f"failure · {data.get('failed_stage') or '?'} · {data.get('error_code') or '?'}{detail}")
        if data.get("operation_id"):
            lines.append(f"operation {data['operation_id']}")
    elif verb == "session" and data:
        lines.append(
            f"session:{data.get('id')} · {data.get('shows') or 'not known'}"
            f" · process {data.get('process') or 'not known'}"
            f" · turn {data.get('turn') or 'not known'} · as of {at}"
        )
        shown = " · ".join(
            part
            for part in (
                f"engine {data['engine']}" if data.get("engine") is not None else "",
                f"role {data['role']}" if data.get("role") is not None else "",
                f"row {data['row']}" if data.get("row") is not None else "",
                f"model {data['model']}" if data.get("model") is not None else "",
                f"generation {data['generation']}" if data.get("generation") is not None else "",
                f"login {data['login']}" if data.get("login") is not None else "",
                f"live_state {data['live_state']}" if data.get("live_state") else "",
            )
            if part
        )
        if shown:
            lines.append(shown)
        # The stored-column context line uses the one format_context_status sentence for a non-OpenCode row; live_context is printed separately.
        if str(data.get("engine") or "").strip().lower() != "opencode":
            import oc_claude
            lines.append(oc_claude.format_context_status(data)["text"])
        lc = data.get("live_context")
        if isinstance(lc, dict):
            if (
                lc.get("state") == "measured"
                and isinstance(lc.get("tokens"), int)
                and not isinstance(lc.get("tokens"), bool)
                and isinstance(lc.get("window"), int)
                and not isinstance(lc.get("window"), bool)
                and lc["window"] > 0
            ):
                pct = (lc["tokens"] / lc["window"]) * 100.0
                basis = f" ({lc['window_basis']})" if lc.get("window_basis") else ""
                model_part = f" · model {lc['model']}" if lc.get("model") else ""
                lines.append(f"live_context {lc['tokens']}/{lc['window']} ({pct:.1f}%){basis}{model_part}")
            else:
                why = f" ({lc['reason']})" if lc.get("reason") else ""
                lines.append(f"live_context not known{why}")
        lto = data.get("last_turn_outcome")
        if isinstance(lto, dict):
            if lto.get("state") == "observed":
                outcome = lto.get("outcome") or "unknown"
                source = lto.get("source") or "unknown"
                err_obj = lto.get("error") if isinstance(lto.get("error"), dict) else None
                err_part = ""
                if err_obj:
                    etype = err_obj.get("type") or "error"
                    emsg = err_obj.get("message") or ""
                    err_part = f" · {etype}: {emsg}" if emsg else f" · {etype}"
                lines.append(f"last_turn_outcome {outcome} ({source}){err_part}")
            else:
                why = f" ({lto['reason']})" if lto.get("reason") else ""
                lines.append(f"last_turn_outcome not known{why}")
    elif verb == "sessions" and answer.get("items") is not None:
        for row in answer["items"]:
            proc = row.get("live_state") or row.get("process") or "not known"
            lines.append(
                f"session:{row.get('id') or '?'} · {row.get('role') or '?'} · {row.get('engine') or '?'}"
                f" · {proc} · parent {row.get('parent') or 'none'} · as of {at}"
            )
        if not answer["items"]:
            lines.append(f"no matching sessions · as of {at}")
    elif verb == "purge" and data:
        extra = f" · ended {data['ended_at']}" if data.get("ended_at") else ""
        why = f" · why {data['why']}" if data.get("why") else ""
        lines.append(
            f"purge:{data.get('target') or '?'} · {data.get('engine') or '?'}"
            f" · {data.get('state') or '?'}{extra}{why} · as of {at}"
        )
    elif verb == "report-turn-failure" and data:
        if data.get("skipped"):
            lines.append(f"report-turn-failure · skipped ({data['skipped']}) · as of {at}")
        else:
            targets = ", ".join(item.get("to") or "?" for item in (data.get("notices") or ())) or "none"
            state_lbl = "emitted" if data.get("emitted") else "unchanged"
            lines.append(f"report-turn-failure · {state_lbl} -> {targets} · as of {at}")
    elif verb == "program" and data:
        kind = data.get("kind") or "not recorded"
        lifecycle = data.get("lifecycle") or "not recorded"
        lead_id = data.get("lead")
        lead_state = data.get("lead_state") if isinstance(data.get("lead_state"), dict) else {}
        seat_num = lead_state.get("seat_number")
        who = (
            f"Conductor -{seat_num:03d} ({lead_id})"
            if seat_num is not None and lead_id
            else (f"session:{lead_id}" if lead_id else "unheld")
        )
        lines.append(
            f"{data.get('id') or '?'} · {data.get('title') or 'unnamed'} · {kind}"
            f" · {lifecycle} · {data.get('shows') or 'not known'} · {who} · as of {at}"
        )
        if data.get("agents_tree") is not None:
            if data["agents_tree"]:
                lines.append("agents:")
                lines.extend(_render_tree_lines(data["agents_tree"]))
            else:
                lines.append("agents: none")
    elif verb == "programs" and answer.get("items") is not None:
        for row in answer["items"]:
            kind = row.get("kind") or "not recorded"
            lifecycle = row.get("lifecycle") or "not recorded"
            lead_id = row.get("lead")
            who = f"session:{lead_id}" if lead_id else "unheld"
            lines.append(
                f"{row.get('id') or '?'} · {row.get('title') or 'unnamed'} · {kind}"
                f" · {lifecycle} · {row.get('shows') or 'not known'} · {who} · as of {at}"
            )
        if not answer["items"]:
            lines.append(f"no matching programs · as of {at}")
    elif verb == "seat" and data:
        if "seat_number" in data and "session" in data:
            lines.append(
                f"seat {data['seat']} · bound {data['session']} · #{data['seat_number']}"
                f" · M-{data.get('seat_input')} · as of {at}"
            )
        else:
            holder = data.get("holder") or "none"
            num = f" · #{data['seat_number']}" if data.get("seat_number") is not None else ""
            lines.append(f"seat {data.get('seat') or '?'} · {data.get('status') or '?'} · holder {holder}{num} · as of {at}")
    elif verb == "policy":
        if answer.get("ok") and data:
            lines.append(f"{data.get('program') or '?'} · {data.get('kind') or 'not recorded'} · as of {at}")
        elif (answer.get("error") or {}).get("code") == "not_recorded":
            lines.append(f"policy · not recorded · as of {at}")
    elif verb == "program-meta" and answer.get("ok") and data:
        detail = (
            f"kind={data['kind']}"
            if "kind" in data
            else (
                f"title={data['title']} · {'declared' if data.get('declared') else 'already recorded'}"
                if "title" in data
                else (
                    f"excluded_families={data['excluded_families']}"
                    if "excluded_families" in data
                    else f"export_opt_out={data.get('export_opt_out')}"
                )
            )
        )
        lines.append(f"{data.get('id') or '?'} · {detail} · as of {at}")
    elif verb == "session-meta" and answer.get("ok") and data:
        if "program_kind" in data:
            attr_txt = f"program_kind={data['program_kind']}"
        elif "transcript_path" in data:
            attr_txt = f"transcript_path={data['transcript_path']}"
        else:
            attr_txt = f"socket={data.get('socket') or 'none'}"
        lines.append(
            f"session:{data.get('id') or '?'} · {attr_txt}"
            f" · {'declared' if data.get('declared') else 'already recorded'} · as of {at}"
        )
    elif verb in ("pause", "unpause") and data:
        lines.append(
            f"{data.get('id') or '?'} · {'paused until ' + str(data['paused_until']) if data.get('paused_until') else 'unpaused'}"
            f" · as of {at}"
        )
    elif verb == "seal" and data:
        lines.append(
            f"{data.get('id') or data.get('program') or '?'} · {'sealed' if data.get('sealed') else 'already sealed'}"
            f" · closed {len(data.get('closed') or ())} · returned {len(data.get('returned') or ())} · as of {at}"
        )
    elif verb == "reopen" and data:
        lines.append(
            f"{data.get('id') or '?'} · {'reopened' if data.get('reopened') else 'already open'} · as of {at}"
        )
    elif verb == "close" and data:
        status_txt = str(data.get("status") or ("stopped" if data.get("changed") else "already_stopped"))
        stop_res = data.get("stop_result") if isinstance(data.get("stop_result"), dict) else {}
        stop_status = stop_res.get("status")
        desk_item = data.get("desk_item")
        unsettled = ""
        if desk_item is not None or stop_status in ("close_stuck", "scope_stop_failed", "not_known"):
            unsettled = (
                f" · unsettled {stop_status} (code={stop_res.get('code')}, pids={stop_res.get('pids')}, "
                f"detail={stop_res.get('detail')})"
            )
            if desk_item is not None:
                unsettled += f" · desk {desk_item}"
        lines.append(
            f"session:{data.get('session') or '?'} · {status_txt}{unsettled} · as of {at}"
        )
    elif verb in _MAIL_VERBS:
        if data.get("action") in ("drop", "resend"):
            lines.append(
                f"{data['mail_id']} · {data['action']} · {data['state']}"
                f" · returned why {data['returned_why'] or 'none'}"
            )
        elif "obligation_state" in data and data.get("root_id") is not None:
            ms = data.get("mail_state") or {}
            m_state = ms.get("state") or "?"
            m_latest = ms.get("latest_message_id")
            m_why = f" ({ms['returned_why']})" if ms.get("returned_why") else ""
            cov = "not known" if data.get("covered") is None else ("yes" if data["covered"] else "no")
            ans_id = data.get("answer_id")
            ans_state = data.get("answer_state")
            ans_why = f" ({data['answer_returned_why']})" if data.get("answer_returned_why") else ""
            ans_txt = f"M-{ans_id} ({ans_state}{ans_why})" if ans_id is not None else "none"
            rec_txt = data.get("recorded_ruling_id") or "none"
            sdisp = data.get("sender_disposition") or "none"
            lines.append(
                f"M-{data['root_id']} · obligation {data['obligation_state']}"
                f" · delivery {data.get('delivery') or '?'}"
                f" · custodian {data.get('custodian') or '?'}"
                f" · as of {at}"
            )
            lines.append(
                f"mail_state {m_state}{m_why} (latest M-{m_latest}) · covered {cov}"
                f" · sender_disposition {sdisp}"
            )
            lines.append(f"answer {ans_txt} · recorded_ruling {rec_txt}")
        elif answer.get("items") is not None:
            for row in answer["items"]:
                line = _format_mail_row(row)
                if isinstance(row.get("obligation"), dict):
                    line += f" · obligation {row['obligation'].get('obligation_state') or '?'}"
                lines.append(line)
            if not answer["items"]:
                lines.append(f"no matching messages · as of {at}")
        elif data:
            lines.append(_format_mail_row(data))
            if data.get("body"):
                lines.append(str(data["body"]))
    elif verb == "flood" and answer.get("ok") and data:
        if "dropped_count" in data:
            ep_txt = f" · episode {data['episode']}" if data.get("episode") is not None else ""
            rel_txt = f" · next: {data['release_command']}" if data.get("release_command") else ""
            lines.append(
                f"flood drop {data['target']} · dropped={data['dropped_count']} "
                f"· skipped_exempt={data.get('skipped_exempt', 0)} "
                f"· hold_state={data.get('hold_state')}{ep_txt} "
                f"· remaining_waiting={data.get('remaining_waiting')}{rel_txt} · as of {at}"
            )
        elif "released_by" in data and data.get("state") == "clear":
            extra = ""
            if data.get("cleared_recipients"):
                extra += f" · cleared={len(data['cleared_recipients'])}"
            if data.get("still_held_recipients"):
                extra += f" · still_held={', '.join(data['still_held_recipients'])}"
            lines.append(
                f"flood release {data['target']} · state=clear · episode {data.get('episode')} "
                f"· released_through=M-{data.get('released_through', 0)}{extra} · as of {at}"
            )
        else:
            gh = data.get("global_hold")
            gh_state = gh["state"] if isinstance(gh, dict) else "none"
            gh_ep = f" (episode {gh['episode']})" if isinstance(gh, dict) else ""
            held_recs = data.get("held_recipients") or []
            lines.append(
                f"flood status · global={gh_state}{gh_ep} · held_recipients={len(held_recs)} · as of {at}"
            )
            for rec in held_recs:
                lines.append(
                    f"  held {rec['target']} · episode {rec['episode']} · remaining_waiting={rec['remaining_waiting']} "
                    f"· release: oc.sh room flood release {rec['target']}"
                )
            for tr in data.get("top_waiting_recipients") or []:
                lines.append(
                    f"  waiting {tr['target']} · count={tr['waiting_count']} "
                    f"· M-{tr.get('min_message_id')}..M-{tr.get('max_message_id')}"
                )
    elif verb == "allocator":
        if answer.get("error") or not answer.get("ok"):
            error = answer.get("error") or {}
            lines.append(
                f"allocator · {error.get('code') or 'error'}: {error.get('message') or 'allocator request failed'}"
            )
            return "\n".join(lines)
        if data.get("dry_run") and "texts" in data:
            for page_name, text in (data.get("texts") or {}).items():
                lines.append(f"--- {page_name} ---")
                lines.append(text.rstrip("\n"))
        elif "pushed" in data:
            for page_name, info in (data.get("pushed") or {}).items():
                status = "ok" if info.get("mirror_synced") else f"failed: {info.get('error')}"
                lines.append(f"mirror {page_name} ({info.get('handle') or '?'}) · {status}")
        elif "state" in data and "policy_version" not in data and "program" in data:
            closed = data.get("closed_families")
            closed_txt = "not recorded" if closed is None else (", ".join(closed) or "none")
            lines.append(
                f"{data['program']} · {data['state']} · closed: {closed_txt}"
                f" · policy version {data.get('version')} · as of {at}"
            )
        elif data:
            lines.append(f"allocator · {json.dumps(data, ensure_ascii=False, sort_keys=True)} · as of {at}")
        for row in answer.get("items") or ():
            lines.append(f"allocator · {json.dumps(row, ensure_ascii=False, sort_keys=True)} · as of {at}")
        if not lines and answer.get("items") == []:
            lines.append(f"no matching rows · as of {at}")
        if answer.get("next_cursor") is not None:
            lines.append(f"next cursor: {answer['next_cursor']}")
        return "\n".join(lines)
    elif verb == "marks" and answer.get("items") is not None:
        for row in answer["items"]:
            state = f"cleared {_at(row['cleared_at'])}" if row.get("cleared_at") else "active"
            lines.append(
                f"{row['subject']} · {row['kind']}"
                + (f" · {row['value']}" if row.get("value") else "")
                + f" · {state} · v{row['version']}"
            )
        if not answer["items"]:
            lines.append(f"no matching marks · as of {at}")
        if data.get("tag_defs"):
            lines.append(
                "tag definitions · "
                + ", ".join(f"{tag['tag_id']} {tag['name']} ({tag['color']})" for tag in data["tag_defs"])
            )
    elif verb == "notes" and answer.get("items") is not None:
        for row in answer["items"]:
            text = " ".join((row.get("text") or "").split())[:100]
            lines.append(f"{row['subject_kind']}:{row['subject_id']} · {row['state']} · v{row['version']} · {text or '—'}")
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
        ident = data.get("subject") or data.get("view_id") or "—"
        detail = data.get("kind") or data.get("subject_kind") or data.get("root_ref") or ""
        state = (
            ("cleared" if data.get("cleared_at") else "active")
            if verb == "mark"
            else (data.get("state") or ("saved" if data.get("saved") else "ok"))
        )
        lines.append(f"{ident} · {detail} · {state}" if detail else f"{ident} · {state}")
    elif verb == "record" and data and answer.get("items") is None:
        lines.append(
            f"{data.get('kind') or '?'} {data.get('id') or '?'} · {data.get('program') or '?'}"
            f" · v{data.get('version')} · as of {at}"
        )
    elif verb == "cards" and answer.get("items") is not None:
        for row in answer["items"]:
            lines.append(f"{row.get('program') or '?'} · v{row.get('version')} · {row.get('result_state') or 'open'}")
        if not answer["items"]:
            lines.append(f"no cards · as of {at}")
    elif verb == "rulings" and answer.get("items") is not None:
        for row in answer["items"]:
            lines.append(
                f"{row['id']} · {row.get('outcome')} · {row.get('state')}"
                f" · {(row.get('item') or {}).get('program') or 'no program'}"
            )
        if not answer["items"]:
            lines.append(f"no rulings · as of {at}")
    elif answer.get("items") is not None:
        for row in answer["items"]:
            lines.append(json.dumps(row, ensure_ascii=False, sort_keys=True))
        if not answer["items"]:
            lines.append(f"no matching rows · as of {at}")

    if answer.get("error"):
        lines.append(f"{answer['error']['code']}: {answer['error']['message']}")
    if answer.get("next_cursor") is not None:
        lines.append(f"next cursor: {answer['next_cursor']}")
    return "\n".join(lines)


def _failure(code: str, message: str, *, data=None, coverage=None) -> dict:
    out = {
        "ok": False,
        "code": code,
        "message": message,
        "as_of": time.time(),
        "data": data,
        "items": None,
        "has_more": False,
        "next_cursor": None,
        "error": {"code": code, "message": message},
    }
    if coverage is not None:
        out["coverage"] = coverage
    return out


def exit_code(answer: dict, verb=None) -> int:
    """Typed exit codes: 0 ok, 2 invalid_argument, 3 auth/identity refusal, 4 conflict/store_missing/not_found(entity), 5 unknown_coverage/not_known, 75 stale_build, else 1."""
    code = answer.get("code") or (answer.get("error") or {}).get("code")
    if (answer.get("coverage") or {}).get("store") == "stale_build":
        return 75
    if code in (
        "stale_build", "mail_not_live", "mark_migration_pending", "prog_migration_pending",
        "boom_migration_pending", "relay_migration_pending",
    ):
        return 75
    if code == "invalid_argument":
        return 2
    if code in (
        "unauthorized", "no_authority", "not_holder", "act_not_listed",
        "no_identity", "several_identities", "identity_mismatch",
        "stale_generation", "binding_mismatch", "unknown_authority",
    ):
        return 3
    if code in ("unknown_coverage", "not_known"):
        return 5
    if code == "not_found":
        if verb is None or verb in (*_T3_VERBS, "cards", "seal", "reopen", "prog", "boom", "boom-run", "record", "purge"):
            return 4
        return 1
    if code in ("store_missing", "store_maintenance", "cutover_blocked"):
        return 4
    if code in (
        "conflict", "holder_changed", "seat_occupied", "already_exists",
        "number_required", "number_refused", "ladder_role_taken",
        "all_blockers_already_sealed", "lines_fixed",
        "not_held", "pile_still_waiting", "flood_still_active",
    ):
        if verb in (
            *_T3_VERBS, "cards", "seal", "reopen", "prog", "boom", "boom-run",
            "pause", "unpause", "program-meta", "session-meta", "record",
        ):
            return 5
        return 4
    return 0 if answer.get("ok") else 1


def _format_cutover(answer: dict) -> str:
    """Concise text summary for one-time C7 ``oc.sh room cutover --apply``."""
    if not answer.get("ok"):
        err = answer.get("error") or {}
        return f"cutover refused · {err.get('code') or 'error'}: {err.get('message') or 'cutover failed'}"
    data = answer.get("data") or {}
    r7a = data.get("7a") or {}
    r7b = data.get("7b") or {}
    r7c = data.get("7c") or {}
    b_status = r7b.get("status") or f"published={len(r7b.get('published') or ())}"
    return (
        f"cutover applied · 7a kept={len(r7a.get('kept_schemas') or ())} · 7b {b_status}"
        f" · 7c programs={r7c.get('programs_carried', 0)} sessions={r7c.get('sessions_carried', 0)}"
        f" messages={r7c.get('messages_carried', 0)} dropped={len(r7c.get('dropped_tables') or ())}"
        f" schemas_deleted={len(r7c.get('deleted_schema_rows') or ())}"
    )


# @beacon[
#   id=oc-room@main,
#   slice_labels=opc-room-api,opc-basic,opc-mail,
#   kind=ast,
#   comment=Room CLI keeps strict read-only queries, including Room.purge and Room.flood_status (flood status), and I-3 attested writes through their owners (including role:primary flood drop reporting hold state/remaining count with no --release flag and flood release). Close delegates to oc_seat.stop_session; metadata, native-failure reporting, Mail resolution, seal and pause retain their typed error and ownership boundaries.,
# ]
def main(argv=None, *, env=None, wf_factory=None) -> int:
    """Dispatch once through Room or an existing writable Store, using current domain errors and typed JSON/text."""
    argv = list(sys.argv[1:] if argv is None else argv)
    room, verb, as_json = None, "room", "--json" in argv
    try:
        args = parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 1
    except ValueError as error:
        answer = _i15_error("invalid_argument", str(error))
        print(json.dumps(answer, ensure_ascii=False) if as_json else present(answer, verb))
        return exit_code(answer, verb)

    verb, as_json = args.verb, getattr(args, "json", False)

    if verb == "relay" and getattr(args, "relay_verb", None) == "roots":
        try:
            _parse_chain(args.chain)
            db_path = getattr(args, "db", None)
            room = Room.open(db_path) if db_path else Room.open()
            answer = dispatch(room, args, env=env, wf_factory=wf_factory)
        except ValueError as error:
            answer = _i15_error("invalid_argument", str(error))
        except StaleBuildError as error:
            answer = _i15_error("stale_build", str(error))
        except (OSError, sqlite3.Error, StoreError) as error:
            answer = _i15_error("unknown_coverage", str(error))
        finally:
            if room is not None:
                room.store.close()
        print(json.dumps(answer, ensure_ascii=False) if as_json else present(answer, verb))
        return exit_code(answer, verb)

    if verb == "session":
        try:
            db_path = getattr(args, "db", None)
            room = Room.open(db_path) if db_path else Room.open()
            answer = dispatch(room, args, env=env, wf_factory=wf_factory)
        except ValueError as error:
            answer = _failure("invalid_argument", str(error))
        except StaleBuildError as error:
            answer = _failure("stale_build", str(error), coverage={"store": "stale_build"})
        except (OSError, RuntimeError, sqlite3.Error, StoreError) as error:
            answer = _failure("unknown_coverage", str(error))
        finally:
            if room is not None:
                room.store.close()
        print(json.dumps(answer, ensure_ascii=False) if as_json else present(answer, verb))
        return exit_code(answer, verb)

    if verb == "cutover":
        from engine.state.cohort import CutoverRefused
        from engine.state.cutover import apply as cutover_apply, default_host_db_path
        from engine.store import default_path as default_engine_db_path
        from oc_baton_publish import BatonPublishRefused

        try:
            if not getattr(args, "apply", False):
                raise CutoverRefused("apply_required", "cutover requires --apply (no dry-run mode)")
            db_arg = getattr(args, "db", None)
            host_arg = getattr(args, "host_db", None)
            act_arg = getattr(args, "activation_record", None)
            bkp_arg = getattr(args, "backups_dir", None)
            summary = cutover_apply(
                db_path=Path(db_arg).expanduser() if db_arg else default_engine_db_path(),
                host_db_path=Path(host_arg).expanduser() if host_arg else default_host_db_path(),
                activation_record=Path(act_arg).expanduser() if act_arg else None,
                backups_dir=Path(bkp_arg).expanduser() if bkp_arg else None,
            )
            answer = {"ok": True, "as_of": time.time(), "data": summary, "error": None}
        except StaleBuildError as error:
            answer = _i15_error("stale_build", str(error))
        except (CutoverRefused, BatonPublishRefused) as error:
            answer = _i15_error(error.code, error.message)
        except (ValueError, OSError, sqlite3.Error, StoreError) as error:
            answer = _i15_error("cutover_failed", str(error))
        print(json.dumps(answer, ensure_ascii=False) if as_json else _format_cutover(answer))
        if answer.get("ok"):
            return 0
        err_code = (answer.get("error") or {}).get("code")
        if err_code == "stale_build":
            return 75
        if err_code == "invalid_argument":
            return 2
        return 5

    from actors_vocab import InvalidActorsConfig
    from engine.alloc import ConflictError
    from engine.identity import IdentityRefused
    from engine.mark import MarkConflictError, MarkMigrationPendingError, MarkNotFoundError
    from engine.msg import (
        InvalidEnvelope, InvalidRecipient, InvalidTransition, UnauthorizedAction,
    )
    from engine.prog import ProgConflict, ProgNotFound
    from engine.relay.store import RelayConflict, RelayInvalidRecord, RelayNotFound
    from engine.seats.forks import SeatsConflict, SeatsInvalidForkReport
    from engine.state import StateRefused
    from engine.store import ProgNotMigrated
    from oc_backend import SeatError
    from oc_seal import Refusal as SealRefusal

    try:
        db_path = getattr(args, "db", None)
        if _command_verb(args):
            store = Store.open(db_path, create=False) if db_path else Store.open(create=False)
            room = Room.over(store)
        else:
            room = Room.open(db_path) if db_path else Room.open()
        answer = dispatch(room, args, env=env, wf_factory=wf_factory)
    except StaleBuildError as error:
        answer = _failure("stale_build", str(error), coverage={"store": "stale_build"})
    except (StateRefused, IdentityRefused) as error:
        answer = _failure(error.code, error.message, data=getattr(error, "details", None))
    except SealRefusal as error:
        code = "invalid_argument" if error.cls == "usage" else error.cls
        answer = _failure(code, error.message, data=error.details or None)
    except SeatError as error:
        answer = _failure(error.code or "invalid_argument", str(error))
    except RelayNotFound as error:
        answer = _failure("not_found", str(error))
    except (RelayConflict, SeatsConflict) as error:
        answer = _failure("conflict", str(error))
    except (RelayInvalidRecord, SeatsInvalidForkReport, InvalidActorsConfig) as error:
        answer = _failure("invalid_argument", str(error))
    except ProgNotMigrated as error:
        answer = _failure("prog_migration_pending", str(error), coverage={"prog": "migration_pending"})
    except ProgNotFound as error:
        answer = _failure("not_found", str(error))
    except ProgConflict as error:
        answer = _failure("conflict", str(error))
    except MarkMigrationPendingError as error:
        answer = _failure("mark_migration_pending", str(error))
    except MarkConflictError as error:
        answer = _failure("conflict", str(error))
    except MarkNotFoundError as error:
        answer = _failure("not_found", str(error))
    except (ValueError, InvalidRecipient, InvalidEnvelope) as error:
        answer = _failure("invalid_argument", str(error))
    except UnauthorizedAction as error:
        answer = _failure("unauthorized", str(error))
    except (ConflictError, InvalidTransition) as error:
        answer = _failure("conflict", str(error))
    except StoreError as error:
        code = getattr(error, "code", None)
        if code in ("store_missing", "store_maintenance"):
            answer = _failure(code, str(error))
        else:
            answer = _failure("unknown_coverage", str(error))
    except (OSError, RuntimeError, sqlite3.Error) as error:
        answer = _failure("unknown_coverage", str(error))
    finally:
        if room is not None:
            room.store.close()
    print(json.dumps(answer, ensure_ascii=False) if as_json else present(answer, verb))
    return exit_code(answer, verb)


if __name__ == "__main__":
    sys.exit(main())
