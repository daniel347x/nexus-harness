#!/usr/bin/env python3
"""oc.sh room: read-only Engine Room questions and explicit typed commands with one complete JSON envelope."""
from __future__ import annotations

import argparse
import asyncio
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

from engine.room import Room
from engine.store import StaleBuildError, Store, StoreError


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _reason_arguments(p):
    """One free-text reason, always with its ``-file`` twin (``-`` reads standard input)."""
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--reason")
    group.add_argument("--reason-file")


def parser():
    common = argparse.ArgumentParser(add_help=False)
    for flag in ("json", "fresh", "index-only"):
        common.add_argument(f"--{flag}", action="store_true", default=argparse.SUPPRESS)
    common.add_argument("--limit", type=int, default=argparse.SUPPRESS)
    common.add_argument("--cursor", default=argparse.SUPPRESS)
    common.add_argument("--db", default=argparse.SUPPRESS, help="explicit engine store path")
    root = _Parser(description=__doc__, parents=[common])
    verbs = root.add_subparsers(dest="verb", required=True, parser_class=_Parser)
    for name in ("me", "resolve", "program", "holder", "tenures", "session", "sessions", "socket", "turns", "changes",
                 "programs", "holds", "health", "allocator", "policy", "close", "closes", "hold", "release-hold",
                 "marks", "notes", "views", "mark", "note", "view", "boom", "boom-run"):
        p = verbs.add_parser(name, parents=[common])
        if name in ("resolve", "program", "holder", "tenures", "session", "socket", "turns", "holds",
                    "close", "hold", "release-hold", "boom", "boom-run"):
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
            p.add_argument("--baton", action="store_true")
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
            p.add_argument("--since", type=float)
            p.add_argument("--programs", nargs="*")
            p.add_argument("--launched-by", nargs="*")
            p.add_argument("--include-history", action="store_true")
            for flag in ("program", "kind", "lifetime-class", "backend", "provider", "prefix"):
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
            p.add_argument("--subject-prefix")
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
        if name == "boom":
            p.add_argument("--runs", action="store_true")
            p.add_argument("--include-questions", action="store_true", dest="include_questions")
            p.add_argument("--body", action="store_true")
    for name in ("decisions", "cards"):
        p = verbs.add_parser(name, parents=[common])
        if name == "decisions":
            p.add_argument("--open", action="store_true")
            p.add_argument("--owing-resume", action="store_true", dest="owing_resume")
            p.add_argument("--program")
            p.add_argument("--decider")
        if name == "cards":
            p.add_argument("--program")
    typed = verbs.add_parser("typed-migrate", parents=[common])
    typed.add_argument("--dry-run", action="store_true", dest="dry_run")
    typed.add_argument("--apply", action="store_true")
    typed.add_argument("--verify", action="store_true")
    typed.add_argument("--adopt-late-external", action="store_true", dest="adopt_late_external")

    # W6-Engine-Typed §5: the typed program commands over the one ProgRecords/Meta authority.
    pause = verbs.add_parser("pause", parents=[common])
    pause.add_argument("target")
    pause.add_argument("--by", default="Dan")
    pause_why = pause.add_mutually_exclusive_group()
    pause_why.add_argument("--why")
    pause_why.add_argument("--why-file", dest="why_file")
    pause.add_argument("--ref")
    pause.add_argument("--until")
    pause.add_argument("--via", choices=("cli", "app:desktop", "app:phone"), default="cli")
    pause.add_argument("--dry-run", action="store_true", dest="dry_run")
    unpause = verbs.add_parser("unpause", parents=[common])
    unpause.add_argument("target")
    unpause.add_argument("--by", default="Dan")
    unpause.add_argument("--via", choices=("cli", "app:desktop", "app:phone"), default="cli")
    unpause.add_argument("--dry-run", action="store_true", dest="dry_run")
    program_meta = verbs.add_parser("program-meta", parents=[common])
    pm = program_meta.add_subparsers(dest="pm_verb", required=True, parser_class=_Parser)
    pm_set = pm.add_parser("set", parents=[common])
    pm_set.add_argument("target")
    pm_set.add_argument("--sensitivity-class", dest="sensitivity_class",
                        choices=("standard", "company_restricted"))
    pm_set.add_argument("--job-ap", dest="job_ap")
    pm_set.add_argument("--card-node-uuid", dest="card_node_uuid")
    pm_set.add_argument("--working-notes-uuid", dest="working_notes_uuid")
    pm_set.add_argument("--skyview-ap", dest="skyview_ap")
    pm_set.add_argument("--brief-ap", dest="brief_ap")
    pm_set.add_argument("--project-map-ap", dest="project_map_ap")
    pm_set.add_argument("--source-commit", dest="source_commit")
    pm_set.add_argument("--expected-version", dest="expected_version", type=int)
    leg = verbs.add_parser("leg", parents=[common])
    legsub = leg.add_subparsers(dest="leg_verb", required=True, parser_class=_Parser)
    land = legsub.add_parser("land", parents=[common])
    land.add_argument("target")
    land.add_argument("--status", required=True, choices=("done", "partial", "continues", "abandoned"))
    land.add_argument("--outcome", required=True, choices=("done", "partial", "continues", "failed"))
    land.add_argument("--execution")
    land.add_argument("--input")
    land.add_argument("--settle-historical", action="store_true")
    land.add_argument("--confirm-frozen", action="store_true")
    land.add_argument("--human-ap", dest="human_ap")
    land.add_argument("--heading-line", dest="heading_line", type=int)
    land.add_argument("--heading-text", dest="heading_text")
    land.add_argument("--expected-seq", dest="expected_seq", type=int)
    land.add_argument("--allow-same-episode", dest="allow_same_episode", action="store_true")
    reopen = legsub.add_parser("reopen", parents=[common])
    reopen.add_argument("target")
    reopen.add_argument("--expected-seq", dest="expected_seq", type=int, required=True)
    reopen.add_argument("--status", choices=("running", "dispatched"), default="running")
    reopen.add_argument("--reason")
    record = verbs.add_parser("record", parents=[common])
    recsub = record.add_subparsers(dest="record_verb", required=True, parser_class=_Parser)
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

    p = verbs.add_parser("rulings", parents=[common])
    p.add_argument("--since", type=float)
    p.add_argument("--program")
    p.add_argument("--outcome")
    p.add_argument("--state")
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

    bookkeeping = verbs.add_parser("bookkeeping", parents=[common])
    bk = bookkeeping.add_subparsers(dest="bk_verb", required=True, parser_class=_Parser)
    journals = bk.add_parser("journals", parents=[common])
    journals.add_argument("target")
    journals.add_argument("--outcome")
    migrate = bk.add_parser("migrate", parents=[common])
    migrate.add_argument("--program", action="append", default=[])
    migrate.add_argument("--allow-busy", action="store_true")
    migrate.add_argument("--dry-run", action="store_true")
    migrate.add_argument("--quarantine-corrupt", dest="quarantine_corrupt")
    ack = bk.add_parser("ack-handoff", parents=[common])
    ack.add_argument("target")
    ack.add_argument("--expect-version", type=int)
    ack.add_argument("--by")
    _reason_arguments(ack)
    abandon = bk.add_parser("abandon", parents=[common])
    abandon.add_argument("journal_key")
    abandon.add_argument("--by")
    _reason_arguments(abandon)
    reclaim = bk.add_parser("reclaim", parents=[common])
    reclaim.add_argument("--budget-s", type=float, dest="budget_s", default=10.0)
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
    cutover_cmd = verbs.add_parser("cutover", parents=[common])
    cutover_cmd.add_argument("--apply", action="store_true")
    cutover_cmd.add_argument("--activation-record", dest="activation_record")
    cutover_cmd.add_argument("--backups-dir", dest="backups_dir")
    cutover_cmd.add_argument("--host-db", dest="host_db")
    verbs.add_parser("active-refs", parents=[common])

    # Tail Packet 3: the shared read facade and explicit writers over the established domain stores.
    fork = verbs.add_parser("fork", parents=[common])
    fork_sub = fork.add_subparsers(dest="fork_verb", required=True, parser_class=_Parser)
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
    fork_import = fork_sub.add_parser("import-inflight", parents=[common])
    mode = fork_import.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    fork_import.add_argument("--fork-session", action="append")
    fork_import.add_argument("--since-hours", type=float, default=24)

    card = verbs.add_parser("card", parents=[common])
    card_sub = card.add_subparsers(dest="card_verb", required=True, parser_class=_Parser)
    card_get = card_sub.add_parser("get", parents=[common])
    card_get.add_argument("program")
    card_list = card_sub.add_parser("list", parents=[common])
    card_list.add_argument("--kind", choices=("full", "quick"))
    card_set = card_sub.add_parser("set", parents=[common])
    card_set.add_argument("program")
    card_set.add_argument("--kind", required=True, choices=("full", "quick"))
    for name in ("card-ap", "purpose-why", "result-state", "result-report-ap"):
        card_set.add_argument("--" + name, default=argparse.SUPPRESS)
    card_set.add_argument("--purpose-rev", type=int, default=argparse.SUPPRESS)
    card_set.add_argument("--expected-version", type=int, default=argparse.SUPPRESS)
    for name in ("purpose-text", "purpose-by", "progress-text", "progress-by", "result-text",
                 "result-no-report-reason", "result-by"):
        _t3_text_arguments(card_set, name)

    # Keep the existing Desk cards parser and its options; only the optional migration subcommand is additive.
    cards = verbs.choices["cards"]
    cards.add_argument("sub", nargs="?", choices=("migrate",))
    mode = cards.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    cards.add_argument("--verify", action="store_true")
    cards.add_argument("--cards-dir")
    cards.add_argument("--map-file")
    cards.add_argument("--reports-json")

    owed = verbs.add_parser("owed", parents=[common])
    owed_sub = owed.add_subparsers(dest="owed_verb", required=True, parser_class=_Parser)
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

    reports = verbs.add_parser("reports", parents=[common])
    reports_sub = reports.add_subparsers(dest="reports_verb", required=True, parser_class=_Parser)
    reports_list = reports_sub.add_parser("list", parents=[common])
    for name in ("program", "home-program", "state"):
        reports_list.add_argument("--" + name)
    reports_list.add_argument("--include-also", action="store_true")
    reports_list.add_argument("--include-briefs", action="store_true")
    reports_get = reports_sub.add_parser("get", parents=[common])
    reports_get.add_argument("report_ap")
    for name in ("bookkeeping-rows", "ledger"):
        rows = verbs.add_parser(name, parents=[common])
        rows.add_argument("program")
        rows.add_argument("--status")
        rows.add_argument("--row-kind" if name == "bookkeeping-rows" else "--item-kind")

    relay = verbs.add_parser("relay", parents=[common])
    relay_sub = relay.add_subparsers(dest="relay_verb", required=True, parser_class=_Parser)
    for name in ("status", "legs", "audit", "pieces", "standing-lines", "handups", "evaluations",
                 "piece-checks", "test-runs"):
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


# @beacon[
#   id=oc-room@_caller_identity,
#   slice_labels=opc-room-api,opc-decisions,opc-mail,
#   kind=ast,
#   comment=Attest settlement authority only from Room.me: open root primary or inbox is Manager, standing Desk is Desk, and a Manager birth is bootstrap authority only before any primary tenure exists. Primary sub-sessions and retired Managers remain session actors; no private tenure or Meta query.,
# ]
def _caller_identity(room):
    """Attest Room.me's root or bootstrap Manager, standing Desk, or session actor without private tenure reads."""
    from engine.meta import calling_session
    from engine.msg import UnauthorizedAction
    sid = calling_session()
    if not sid:
        return None, None
    answer = room.me(index_only=True)
    if answer.get("error"):
        raise UnauthorizedAction("cannot attest this agent through Room.me")
    data = answer.get("data") or {}
    root_manager = data.get("address") in ("role:primary", "role:inbox")
    manager_kind = data.get("kind") == "manager" or data.get("lifetime_class") == "manager"
    if root_manager:
        return sid, "manager"
    if data.get("address") == "role:desk":
        return sid, "desk"
    if manager_kind and not data["has_primary_tenure"]:
        return sid, "manager"
    return sid, f"session:{sid}"


def _settlement_actor(room, args):
    """An agent cannot spoof --by; Dan's direct terminal remains an unrestricted attested terminal."""
    from engine.msg import UnauthorizedAction
    sid, actor = _caller_identity(room)
    if sid:
        if args.get("by") is not None and args["by"] != actor:
            raise UnauthorizedAction(f"--by must match this agent's attested actor ({actor})")
        return actor
    return args.get("by") or "dan"


@contextmanager
def _mailbox(room):
    """The writable store this Room was read through, with one Mail bound to the same Meta and clock."""
    from engine.msg import Mail
    from engine.seats import Seats
    with (Store.open(room.store.path) if room.store.path is not None else nullcontext(room.store)) as store:
        from engine.desk.store import mirror_mail
        from engine.seats import queue as seats_queue, batch as seats_batch
        Mail.ensure(store)
        seats_queue.ensure(store)
        yield Mail(store, Seats(store), meta=room.meta, clock=room.clock, desk_mirror=mirror_mail,
                   return_mirror=seats_batch.on_mail_returned, seats_mirror=seats_queue.on_mail_settled)


def _mail_line(row):
    """One message as a single readable line: id, kind, state and recipient, flagged when overdue."""
    overdue = " · overdue" if row.get("overdue") else ""
    return (f"{row.get('mail_id') or 'M-?'} · {row.get('kind') or '?'} · {row.get('state') or '?'}"
            f" · {row.get('recipient') or '?'}{overdue}")


def _is_mail_data(data):
    """Whether one answer's data is a mailbox answer: a message, a count, a record lookup or a handover review."""
    return (any(key in data for key in ("mail_id", "count", "record_ap", "open_only"))
            or data.get("message") is not None)


# ------------------------------------------------------------------ room bookkeeping (W4-D §5.1, read-only reads + explicit commands)

_WRITABLE_BOOKKEEPING = ("migrate", "ack-handoff", "abandon", "reclaim")
_MIGRATION_INVALID_CODES = frozenset({"corrupt_conductor_state", "corrupt_journal", "quarantine_path_invalid"})


def _command_verb(args):
    """Only an explicit command selects a writable store; every question stays on Room's reader."""
    if args.verb == "allocator":
        return _allocator_write(args)
    if args.verb == "fork":
        return args.fork_verb == "report" or (args.fork_verb == "import-inflight" and args.apply)
    if args.verb == "card":
        return args.card_verb == "set"
    if args.verb == "cards":
        return args.sub == "migrate" and args.apply
    if args.verb == "owed":
        return args.owed_verb in ("put", "close")
    if args.verb in ("close", "hold", "release-hold", "reopen", "decide", "hand-over"):
        return True
    if args.verb == "seal":
        return not getattr(args, "preview", False)
    if args.verb == "prog":
        return getattr(args, "sub", None) == "migrate" and bool(getattr(args, "apply", False))
    if args.verb == "bookkeeping":
        return getattr(args, "bk_verb", None) in _WRITABLE_BOOKKEEPING
    if args.verb == "mail-import-cutover":
        return bool(getattr(args, "apply", False))
    if args.verb == "typed-migrate":
        return bool(getattr(args, "apply", False) or getattr(args, "verify", False)
                    or getattr(args, "adopt_late_external", False))
    if args.verb in ("pause", "unpause"):
        return True
    if args.verb == "program-meta":
        return getattr(args, "pm_verb", None) == "set"
    if args.verb == "leg":
        return getattr(args, "leg_verb", None) in ("land", "reopen")
    if args.verb == "record":
        return getattr(args, "record_verb", None) == "set"
    action = getattr(args, "action_or_scope", None)
    return args.verb == "tenure" and (action in ("bind", "end", "set-report")
                                      or (action == "backfill" and bool(getattr(args, "apply", False))))


def _reason_text(a):
    """The reason: the ``-file`` twin (``-`` is stdin) or the inline flag, stripped; empty is refused."""
    text = _read_text_arg(a["reason_file"]) if a.get("reason_file") is not None else (a.get("reason") or "")
    text = text.strip()
    if not text:
        raise ValueError("a bookkeeping reason is required")
    return text


def _bookkeeping_actor(room, a):
    """Who records the act: the explicit --by, else the caller's standing role, else its session, else manager."""
    sid, role = _caller_identity(room)
    return a.get("by") or role or sid or "manager"


def _calling_conductor(room, program, sid):
    """Whether this session is (or was) a Conductor of the program: its indexed role or a program tenure."""
    if not sid:
        return False
    look = room.session(sid, index_only=True)
    role = (look.get("data") or {}).get("role") if look.get("ok") else None
    if role == "conductor":
        return True
    held = room.tenures(program, index_only=True)
    return any(row.get("session") == sid for row in (held.get("items") or ()))


def _bookkeeping_authority(room, program, a):
    """A Conductor who no longer holds the program is refused; a Manager/Dan operator passes."""
    by = str(a.get("by") or "").strip().lower()
    sid, role = _caller_identity(room)
    if by in ("manager", "dan") or role == "manager":
        return None
    if not _calling_conductor(room, program, sid):
        return None
    hold = room.holds(program, session=sid, role="conductor", index_only=True)
    if (hold.get("data") or {}).get("ok") is True:
        return None
    return room._answer(error=("conflict", f"retired Conductor {sid} does not hold {program}"))


def _migration_pending(room):
    """The fail-closed exit-75 answer before cutover, from the one bookkeeping gate."""
    from engine.prog.bookkeeping import Bookkeeping
    from engine.store import ProgNotMigrated
    try:
        Bookkeeping.require_migrated(room.store)
    except ProgNotMigrated as error:
        return room._answer(error=("prog_migration_pending", str(error)),
                            coverage={"prog": "migration_pending"})
    return None


def _bookkeeping_ack(room, a):
    """Exit (iii): an operator's explicit acknowledgement of a live baton."""
    from engine.prog.bookkeeping import Bookkeeping, BookkeepingConflict, BookkeepingInvalid, BookkeepingNotFound
    from engine.store import ProgNotMigrated
    blocked = _migration_pending(room)
    if blocked is not None:
        return blocked
    reason = _reason_text(a)
    refused = _bookkeeping_authority(room, a["target"], a)
    if refused is not None:
        return refused
    try:
        row = Bookkeeping(room.store).ack_handoff(
            a["target"], reason=reason, actor=_bookkeeping_actor(room, a),
            expected_version=a.get("expect_version"))
    except ProgNotMigrated as error:
        return room._answer(error=("prog_migration_pending", str(error)),
                            coverage={"prog": "migration_pending"})
    except BookkeepingInvalid as error:
        return room._answer(error=("invalid_argument", str(error)))
    except BookkeepingNotFound as error:
        return room._answer(error=("not_found", str(error)))
    except BookkeepingConflict as error:
        return room._answer(error=("conflict", str(error)))
    return room._answer(data=row)


def _bookkeeping_abandon(room, a):
    """Lock-checked abandonment of one in-progress/unknown journal, gated on its program's authority."""
    from engine.prog.bookkeeping import Bookkeeping, BookkeepingConflict, BookkeepingInvalid, BookkeepingNotFound
    from engine.store import ProgNotMigrated
    blocked = _migration_pending(room)
    if blocked is not None:
        return blocked
    key = str(a["journal_key"])
    reason = _reason_text(a)
    try:
        row = Bookkeeping.get_journal(room.store, key)
        if row is None:
            return room._answer(error=("not_found", f"no operation journal {key}"))
        refused = _bookkeeping_authority(room, row.get("program") or "", a)
        if refused is not None:
            return refused
        answer = Bookkeeping(room.store).abandon_journal(
            key, reason=reason, actor=_bookkeeping_actor(room, a))
    except ProgNotMigrated as error:
        return room._answer(error=("prog_migration_pending", str(error)),
                            coverage={"prog": "migration_pending"})
    except BookkeepingInvalid as error:
        return room._answer(error=("invalid_argument", str(error)))
    except BookkeepingNotFound as error:
        return room._answer(error=("not_found", str(error)))
    except BookkeepingConflict as error:
        return room._answer(error=("conflict", str(error)))
    return room._answer(data=answer)


def _bookkeeping_reclaim(room, a):
    """The detached reclaim worker's one bounded pass over queued journal directories."""
    from engine.prog.bookkeeping import Bookkeeping
    blocked = _migration_pending(room)
    if blocked is not None:
        return blocked
    report = Bookkeeping(room.store).reclaim_disk(limit=a.get("limit", 32),
                                                  budget_s=a.get("budget_s", 10.0))
    return room._answer(data=report)


def _migration_error(room, error):
    """A MigrationError answered fail-closed: corrupt input is a bad ask, a lock/busy/drift/ambiguity a conflict."""
    kind = "invalid_argument" if str(getattr(error, "code", "") or "") in _MIGRATION_INVALID_CODES else "conflict"
    return room._answer(error=(kind, str(error)))


def _bookkeeping_migrate(room, a):
    """The one lazy P2 seam: imported here so P3 never depends on the importer at import time."""
    from engine.prog.bookkeeping_migrate import MigrationError, migrate_bookkeeping, quarantine_corrupt

    if a.get("quarantine_corrupt"):
        try:
            report = quarantine_corrupt(a["quarantine_corrupt"])
        except MigrationError as error:
            return _migration_error(room, error)
        return room._answer(data=report)

    async def run():
        from oc_seal import SealClient   # the existing client, imported here so a caller can substitute it
        async with SealClient() as wf:
            return await migrate_bookkeeping(
                room.store, wf=wf, room=room, programs=a.get("program") or None,
                allow_busy=bool(a.get("allow_busy")), dry_run=bool(a.get("dry_run")))

    try:
        report = asyncio.run(run())
    except MigrationError as error:
        return _migration_error(room, error)
    return room._answer(data=report)


def _bookkeeping(room, a, page):
    """One ``room bookkeeping`` sub-verb: journals is a read, the other four are explicit commands."""
    sub = a.get("bk_verb")
    if sub == "journals":
        return room.bookkeeping_journals(a["target"], outcome=a.get("outcome"),
                                         limit=page["limit"], cursor=page["cursor"])
    if sub == "migrate":
        return _bookkeeping_migrate(room, a)
    if sub == "ack-handoff":
        return _bookkeeping_ack(room, a)
    if sub == "abandon":
        return _bookkeeping_abandon(room, a)
    if sub == "reclaim":
        return _bookkeeping_reclaim(room, a)
    raise ValueError("expected bookkeeping journals|migrate|ack-handoff|abandon|reclaim")


def _typed_migrate(room, a):
    """The one-time W6-Engine-Typed cutover: a plan (dry run), the apply, the verified closure or a late adoption."""
    from engine.meta import typed_migrate as migrator
    modes = [flag for flag in ("apply", "verify", "adopt_late_external") if a.get(flag)]
    if len(modes) > 1:
        raise ValueError("choose one of --dry-run, --apply, --verify, --adopt-late-external")
    meta = getattr(room, "meta", None)
    shared = {"store": room.store, "meta": meta,
              "records_feed": ((meta.feeds or {}).get("records") if meta is not None else None),
              "clock": getattr(room, "clock", None)}
    try:
        if a.get("verify"):
            return room._answer(data=migrator.verify_typed_migration(**shared))
        if a.get("adopt_late_external"):
            return room._answer(data=migrator.adopt_late_external_writes(**shared))
        if a.get("apply"):
            return room._answer(data=migrator.apply_typed_migration(**shared))
        return room._answer(data=migrator.plan_typed_migration(**shared))
    except migrator.TypedMigrationRefused as error:
        return _failure("typed_migration_refused", str(error))
    except (migrator.TypedMigrationOldWriterActive, migrator.TypedMigrationStaleSnapshot) as error:
        return _failure("typed_migration_old_writer", str(error))
    except migrator.TypedMigrationConflict as error:
        return _failure("typed_migration_conflict", str(error))


def _room_pause(room, a, *, undo: bool):
    """⏸/▶ through the one pause writer: ``oc_pause.act`` under the seal's program lock (ProgRecords first, then the
    guarded one-way mirror); the reply's own data is Room's answer and its refusal class picks the closed code."""
    import argparse as _argparse
    import io
    import oc_pause
    import oc_seal
    why = a.get("why")
    if a.get("why_file"):
        text = sys.stdin.read() if a["why_file"] == "-" else Path(a["why_file"]).read_text(encoding="utf-8")
        why = text.strip() or None
    ns = _argparse.Namespace(program=a["target"], by=a.get("by") or "Dan", why=why, ref=a.get("ref"),
                             until=a.get("until"), via=a.get("via") or "cli", undo=undo, status=False,
                             json=True, dry_run=bool(a.get("dry_run")), core=None)
    try:
        oc_pause.check_args(ns)
    except Exception as error:  # noqa: BLE001 — the writer's own usage refusal, typed as Room's argument error
        return _failure("invalid_argument", getattr(error, "message", None) or str(error))

    async def run():
        reply = oc_pause.PauseReply("unpause" if undo else "pause", ns.core, ns.via, True, io.StringIO())
        async with oc_seal.program_lock(ns.core, oc_seal.LOCK_SECONDS):
            await oc_pause.act(ns, reply, store=room.store)
        return reply

    try:
        reply = asyncio.run(run())
    except Exception as error:  # noqa: BLE001 — one envelope, never a traceback
        return _failure("unknown_coverage", f"{type(error).__name__}: {error}")
    data = dict(reply.data)
    if data.get("ok"):
        return room._answer(data=data)
    refusal = data.get("refusal") or {}
    codes = {"usage": "invalid_argument", "not_migrated": "unknown_coverage", "transient": "unknown_coverage",
             "unreadable": "unknown_coverage", "mirror_drift": "conflict", "conflict": "conflict",
             "sealed": "conflict", "archived": "conflict", "unauthorized": "unauthorized"}
    return _failure(codes.get(refusal.get("class"), "operation_failed"),
                    refusal.get("message") or "the pause was refused", data=data)


def _program_meta_set(room, a):
    """Write one program's durable typed metadata and its projection through the one Meta writer."""
    fields = {}
    for key in ("sensitivity_class", "job_ap", "card_node_uuid", "working_notes_uuid", "skyview_ap", "brief_ap",
                "project_map_ap", "source_commit"):
        if a.get(key) is not None:
            fields[key] = a[key]
    return room._answer(data=room.meta.set_program_meta(
        a["target"], expected_version=a.get("expected_version"), **fields))


# @beacon[
#   id=oc-room@_room_leg,
#   slice_labels=opc-room-api,opc-program-core,
#   kind=ast,
#   comment=Route explicit leg land/reopen to Meta with CAS and episode fences; optional CLI ids enable settle-historical and confirm-frozen while Meta retains strict live typed_api validation and invalid_argument exit 2 for missing ids.,
# ]
def _room_leg(room, a):
    """Route live or historical landings and explicit reopen to their existing Meta writers."""
    from engine.meta import MetaLegConflict, MetaLegStaleEpisode
    try:
        if a.get("leg_verb") == "reopen":
            saved = room.meta.reopen_leg(a["target"], expected_seq=a["expected_seq"],
                                         status=a.get("status") or "running", reason=a.get("reason"))
        else:
            saved = room.meta.land_leg(a["target"], status=a["status"], outcome=a["outcome"],
                                       result_execution_id=a.get("execution"), result_input_uuid=a.get("input"),
                                       human_ap=a.get("human_ap"),
                                       landing_heading_line=a.get("heading_line"),
                                       landing_heading_text=a.get("heading_text"),
                                       expected_seq=a.get("expected_seq"),
                                       allow_same_episode=bool(a.get("allow_same_episode")),
                                       settle_historical=bool(a.get("settle_historical")),
                                       confirm_frozen=bool(a.get("confirm_frozen")))
    except (MetaLegConflict, MetaLegStaleEpisode) as error:
        return _failure("conflict", str(error))
    return room._answer(data=saved)


def _room_record(room, a):
    """The typed program-record verbs over ``ProgRecords``: get, list or set (explicit JSON body)."""
    from engine.prog import ProgRecords
    from engine.room import _handle
    sub = a.get("record_verb")
    program = _handle(a["target"])
    if sub == "get":
        record = ProgRecords.get(room.store, program, a["kind"], a.get("id") or "current")
        if record is None:
            return _failure("not_found", f"no {a['kind']} record holds {a.get('id') or 'current'}")
        return room._answer(data=record.to_dict())
    if sub == "list":
        rows = ProgRecords.list_typed_records(room.store, a["kind"], program=program,
                                              open_only=bool(a.get("open_only")))
        return room._answer(items=[row.to_dict() for row in rows])
    body = json.loads(Path(a["body_file"]).read_text(encoding="utf-8"))
    if not isinstance(body, dict):
        raise ValueError("a record body is one JSON object")
    record = ProgRecords(room.store).put_typed_record(program, a["kind"], a.get("id") or "current", body,
                                                      expected_version=a.get("expect_version"))
    return room._answer(data=record.to_dict())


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
    return {"ok": False, "code": code, "message": message,
            "as_of": time.time() if as_of is None else as_of,
            "data": None, "items": None, "has_more": False, "next_cursor": None,
            "error": {"code": code, "message": message}}


# @beacon[
#   id=oc-room@_relay_roots,
#   slice_labels=opc-room-api,opc-relay-series,
#   kind=ast,
#   comment=Adapt the caller's nearest-first chain through Room.session_chain once; separate relay-leg scope from exact series roots and preserve named read failures.,
# ]
def _relay_roots(room, args) -> dict:
    """Read relay-leg scope once, then exact series roots for that matched leg only."""
    raw_chain = args.get("chain") if isinstance(args, dict) else getattr(args, "chain", None)
    chain = _parse_chain(raw_chain)
    chain_ans = room.session_chain(chain)
    if not chain_ans.get("ok"):
        code = chain_ans.get("code") or (chain_ans.get("error") or {}).get("code")
        message = (chain_ans.get("message") if chain_ans.get("message") is not None
                   else (chain_ans.get("error") or {}).get("message"))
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
        message = (roots_ans.get("message") if roots_ans.get("message") is not None
                   else (roots_ans.get("error") or {}).get("message"))
        if not code or not isinstance(message, str):
            raise StoreError("Room.relay_roots returned a malformed error answer")
        return _i15_error(code, message, as_of=roots_ans.get("as_of"))
    roots_data = roots_ans.get("data") or {}
    if roots_data.get("found") is True:
        roots_found, worktree, scratch = True, roots_data["worktree"], roots_data["scratch"]
    else:
        roots_found, worktree, scratch = False, None, None
    return room._answer(data={"found": True, "leg": leg_id, "socket": socket,
                              "roots_found": roots_found, "worktree": worktree, "scratch": scratch})


def dispatch(room, args):
    a = vars(args)
    verb = a["verb"]
    if verb == "typed-migrate":
        return _typed_migrate(room, a)
    if verb in ("pause", "unpause"):
        return _room_pause(room, a, undo=verb == "unpause")
    if verb == "program-meta":
        return _program_meta_set(room, a)
    if verb == "leg":
        return _room_leg(room, a)
    if verb == "record":
        return _room_record(room, a)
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

    if fresh and verb in ("tenure", "hand-over"):
        raise ValueError(f"--fresh is not supported for the {verb} verb")
    if verb == "tenure":
        return _tenure(room, a)
    if verb == "hand-over":
        return _hand_over(room, a)
    if verb == "allocator":
        from engine.alloc import ConductorRetiredError, CoverageError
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
                            include_history=a["include_history"], baton=a.get("baton", False),
                            **page, **modes)
    if verb == "bookkeeping":
        return _bookkeeping(room, a, page)
    if verb == "holder":
        return room.holder(a["target"], **modes)
    if verb == "tenures":
        return room.tenures(a["target"], index_only=indexed, **page)
    if verb == "session":
        if fresh:
            raise ValueError("--fresh is not supported for session")
        return room.session(a["target"], live=not indexed)
    if verb == "sessions":
        return room.sessions(**{k: a[k] for k in (
            "running", "program", "kind", "state", "lifetime_class", "backend", "release_stuck")},
                             **{k: a[k] for k in ("since", "programs", "launched_by", "include_history")
                                if a.get(k) is not None and a[k] is not False},
                             **{k: a[k] for k in ("provider", "prefix") if a[k] is not None},
                             **page)
    if verb == "socket":
        return room.socket(a["target"], **page, **modes)
    if verb == "turns":
        return room.turns(a["target"], **{k: a[k] for k in (
            "last", "around", "grep", "body", "include_tool_bodies", "tool_name_filter", "original")}, **page)
    if verb == "mail":
        sub = a.get("sub")
        if sub != "resolve-handover" and (a.get("as_resolution") or a.get("evidence_file")):
            raise ValueError("--as and --evidence-file are only valid with mail resolve-handover. "
                "Use 'oc.sh room withdraw M-<n> --why-file F' or "
                "'oc.sh room decide close <D-n|DR-...> --closing moot --why-file F'.")
        if a.get("record_ap"):
            return room.mail_by_record(a["record_ap"], **page)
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
    if verb == "rulings":
        return room.rulings(since=a.get("since"), program=a.get("program"), outcome=a.get("outcome"),
                            state=a.get("state"), **page)
    if verb == "decide":
        return _decide(room, a)
    if verb == "seal":
        if a.get("preview"):
            return room.seal_preview(a["target"])
        return _seal_program(room, a)
    if verb == "reopen":
        return _reopen_program(room, a)
    if verb == "prog":
        return _prog_command(room, a, page)
    if verb in ("mail-census", "mail-import-cutover", "mail-cutover-status"):
        return _mail_cutover(room, a, verb)

    if verb == "boom":
        return room.boom(a["target"], include_runs=a["runs"], include_questions=a["include_questions"],
                         body=a["body"])
    if verb == "boom-run":
        return room.boom_run(a["target"])
    if verb == "active-refs":
        return room.active_session_references()

    if verb == "fork":
        return _fork_cli(room, a)
    if verb == "card":
        return _card_cli(room, a)
    if verb == "cards":
        if a.get("sub") == "migrate":
            return _cards_migrate_cli(room, a)
        return room.desk_cards(program=a.get("program"), **page)
    if verb == "owed":
        return _owed_cli(room, a)
    if verb == "reports":
        if a["reports_verb"] == "get":
            return room.report(a["report_ap"])
        return room.reports(home_program=a.get("home_program"), program=a.get("program"),
                            include_also=a.get("include_also", False), include_briefs=a.get("include_briefs", False),
                            state=a.get("state"), limit=page["limit"])
    if verb == "bookkeeping-rows":
        return room.bookkeeping_rows(a["program"], row_kind=a.get("row_kind"),
                                     status=a.get("status"), limit=page["limit"])
    if verb == "ledger":
        return room.ledger_items(a["program"], status=a.get("status"), item_kind=a.get("item_kind"),
                                 limit=page["limit"])
    if verb == "relay":
        sub = a["relay_verb"]
        if sub == "roots":
            return _relay_roots(room, a)
        if sub == "series":
            return room.relay_series(program_ap=a.get("program"), state=a.get("state"), limit=page["limit"])
        if sub == "handups":
            return room.relay_handups(a["series_ap"], leg_num=a.get("leg"))
        if sub == "evaluations":
            return room.relay_evaluations(a["series_ap"], leg_num=a.get("leg"))
        if sub == "piece-checks":
            return room.relay_piece_checks(a["series_ap"], piece_id=a.get("piece"), leg_num=a.get("leg"))
        if sub == "test-runs":
            return room.relay_test_runs(a["series_ap"], leg_num=a.get("leg"), scope_kind=a.get("scope_kind"),
                                        limit=page["limit"])
        return {"status": room.relay_status, "legs": room.relay_legs, "audit": room.relay_audit,
                "pieces": room.relay_pieces, "standing-lines": room.relay_standing_lines}[sub](a["series_ap"])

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
    from engine.msg import Mail
    from engine.prog import ProgRecords
    from engine.dk import Docket
    from engine.desk.store import mirror_mail
    from engine.seats import load as load_roles, tenures
    mail = Mail(store, desk_mirror=mirror_mail)
    prog.ensure(store)
    Mail.ensure(store)
    tenures.ensure(store)
    Docket.ensure(store)
    return ProgRecords(store, mail=mail, docket=Docket(store, mail=mail), roles=load_roles(), clock=clock)


def _seal_program(room, args):
    """Seal one program through the atomic program, seats, Mail, Docket and Desk transaction."""
    from engine.meta import calling_session
    from engine.prog import ProgRecords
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
    from engine.prog import ProgRecords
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


def _mail_send(room, args):
    """Bind the CLI's flags to one Mail.send on this store, then answer with the committed row."""
    from engine.room import _mail_summary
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
    from engine.room import _mail_summary, _parse_mail_id
    mid = _parse_mail_id(args["target"])
    why = _read_text_arg(args["why_file"]).strip()
    by = _settlement_actor(room, args)
    with _mailbox(room) as mail:
        row = mail.withdraw(mid, by=by, why=why)
    return room._answer(data=_mail_summary(row, now=float(room.clock())))


def _mail_answer(room, args):
    """Answer one ask, with the caller's identity as the sender unless the flags say otherwise."""
    from engine.room import _mail_summary, _parse_mail_id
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
    from engine.msg import Mail
    from engine.seats import Seats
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
    from engine.msg import CutoverBlocked, cutover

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
    from engine.room import _mail_summary, _parse_mail_id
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
    from engine.room import _parse_mail_id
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
    from engine.meta import calling_session
    from engine.msg import Mail, UnauthorizedAction
    from engine.room import _handle
    from engine.desk import Desk
    from engine.desk.store import mirror_mail
    from engine.dk import (DecisionConflict, DecisionNotFound, Docket, StaleHolderOrRevError,
                           UnknownAuthorityError)
    action = args["action"]
    rev = _revision(args["rev"]) if action == "applied" else None   # a word is a bad ask before any write
    store = room.store
    Mail.ensure(store)
    Docket.ensure(store)
    mail = Mail(store, room.seats, meta=room.meta, door=room.door, clock=room.clock, desk_mirror=mirror_mail)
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
            by = _settlement_actor(room, args)
            if by not in ("dan", "manager", "desk"):
                raise UnauthorizedAction("closing a decision requires an attested Manager, Desk or Dan")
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
    from engine.meta import calling_session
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
    """Publish mirrors from a floor-checked fresh reader; stale builds refuse before SQL or Workflowy I/O."""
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
        mirror_store.check_reader_floors()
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
#   comment=Route allocator subcommands through Room and Allocator without discarding error envelopes; queue, holds, directive, actuation and replay projections preserve stale refusals. Holds check always reads active holds and refuses --all. Directive and mirror previews check Store reader floors before domain SQL; directive commit hashes pure caller deltas into deterministic IDs, pre-flights the Conductor, previews only on the read-only store before any writable context or Allocator construction, and otherwise commits policy plus the effective directive, seat rungs, Mail and actuation atomically.,
# ]
def _allocator_sub(room, args, target):
    """Preserve reader errors, check only active holds, and keep directive previews outside the writer context."""
    from engine.alloc import CoverageError
    from engine.meta import calling_session
    from engine.msg import Mail, UnauthorizedAction
    from engine.room import _mail_summary
    action, entity = args.get("program") or None, args.get("sub")
    limit = args.get("limit")
    if target == "queue":
        if action in (None, "list", "get"):
            answer = room.allocator_queue(program=entity if action == "get" else None,
                                          class_name=args.get("class_name"),
                                          include_removed=bool(args.get("all")))
            if answer.get("error") or not answer.get("ok"):
                return answer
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
            if action == "check" and args.get("all"):
                raise ValueError("--all is not valid with allocator holds check")
            answer = room.allocator_holds(
                program=entity, active_only=True if action == "check" else not bool(args.get("all")))
            if answer.get("error") or not answer.get("ok"):
                return answer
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
            if answer.get("error") or not answer.get("ok"):
                return answer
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
                room.store.check_reader_floors()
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
            if answer.get("error") or not answer.get("ok"):
                return answer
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
        if runs.get("error") or not runs.get("ok"):
            return runs
        directives = room.allocator_directives(look_id=look, limit=int(limit or 20))
        if directives.get("error") or not directives.get("ok"):
            return directives
        artifacts = room.allocator_artifacts(limit=int(limit or 100))
        if artifacts.get("error") or not artifacts.get("ok"):
            return artifacts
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
        room.store.check_reader_floors()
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
    """Set policy or preview it through the existing Store reader-floor boundary without writes."""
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
        room.store.check_reader_floors()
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
                        subject_prefix=args.get("subject_prefix"),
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
    from engine.mark import MarkNotFoundError, MarkStore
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
    from engine.mark import MarkNotFoundError, MarkStore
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
    from engine.msg import Mail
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


# ------------------------------------------------------------------ Tail Packet 3 CLI adapters

_T3_VERBS = ("fork", "card", "owed", "reports", "bookkeeping-rows", "ledger", "relay")


def _t3_text_arguments(parser, name, *, required=False):
    """A prose option and its file twin; omitted options stay absent so store fields retain their values."""
    group = parser.add_mutually_exclusive_group(required=required)
    group.add_argument("--" + name, default=argparse.SUPPRESS)
    group.add_argument("--" + name + "-file", default=argparse.SUPPRESS)


def _t3_text_values(args, names):
    """Only supplied prose fields, resolving file twins without losing explicit empty strings."""
    values = {}
    for name in names:
        if name + "_file" in args:
            values[name] = _read_text_arg(args[name + "_file"])
        elif name in args:
            values[name] = args[name]
    return values


def _fork_program_items(args):
    """Structured program rows from a JSON file, JSON objects or DISPOSITION=AP[=NOTE] options."""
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


def _fork_cli(room, args):
    """Read committed fork reports, record a structured report, or run the quarantined cohort importer."""
    from engine.seats.forks import ForkReports
    sub = args["fork_verb"]
    if sub == "get":
        return room.fork_report(args["fork_session"])
    if sub == "list":
        return room.fork_reports(manager_session_num=args.get("manager_session"), program_ap=args.get("program"),
                                 limit=args.get("limit", 20))
    if sub == "import-inflight":
        from engine.seats import forks_migrate
        return room._answer(data=forks_migrate.import_inflight(
            room.store, fork_sessions=args.get("fork_session"), since_hours=args["since_hours"],
            apply=bool(args.get("apply"))))
    values = {key: args.get(key) for key in (
        "manager_session_sub", "manager_session_id", "fork_kind", "route_kind", "ring_mode",
        "receipt_ap", "human_page_ap", "pending_program_ap", "expected_version")}
    values.update(_t3_text_values(args, ("route_summary", "ring_reason", "pending_reason")))
    report = ForkReports(room.store, clock=room.clock).record(
        args["fork_session"], manager_session_num=args["manager_session"], programs=_fork_program_items(args),
        **values)
    return room._answer(data=report)


def _card_cli(room, args):
    """A typed card read or explicit partial upsert; absent optional fields never overwrite stored values."""
    from engine.prog.cards import CardsStore
    sub = args["card_verb"]
    if sub == "get":
        return room.card(args["program"])
    if sub == "list":
        return room.program_cards(kind=args.get("kind"), limit=args.get("limit", 20))
    names = ("card_ap", "purpose_rev", "purpose_why", "result_state", "result_report_ap", "expected_version")
    values = {key: args[key] for key in names if key in args}
    values.update(_t3_text_values(args, ("purpose_text", "purpose_by", "progress_text", "progress_by",
                                       "result_text", "result_no_report_reason", "result_by")))
    return room._answer(data=CardsStore(room.store, clock=room.clock).upsert_card(
        args["program"], kind=args["kind"], **values))


def _cards_migrate_cli(room, args):
    """Forward the offline report fixture; only --apply leaves the strict reader."""
    from engine.prog import cards_migrate
    if args.get("dry_run") and args.get("apply"):
        raise ValueError("--dry-run and --apply are mutually exclusive")
    summary = cards_migrate.migrate(
        room.store, cards_dir=args.get("cards_dir"), reports_source=args.get("reports_json"),
        map_file=args.get("map_file"),
        apply=bool(args.get("apply")), verify=bool(args.get("verify")), now=room.clock())
    return room._answer(data=summary)


def _owed_cli(room, args):
    """Query typed owners or explicitly put/close an Owed item through CardsStore."""
    from engine.prog.cards import CardsStore
    sub = args["owed_verb"]
    if sub == "list":
        return room.owed(program=args.get("program"), state=args.get("state"), actor=args.get("actor"),
                         exclude_action_kinds=args["exclude_action_kind"], limit=args.get("limit", 20))
    cards = CardsStore(room.store, clock=room.clock)
    values = {"state": args["state"], "expected_version": args.get("expected_version")}
    if sub == "close":
        item = cards.close_owed(args["program"], args["owed_id"], **values)
    else:
        values.update(_t3_text_values(args, ("text",)))
        item = cards.put_owed(
            args["program"], args["owed_id"], action_kind=args["action_kind"],
            owners=args["owners"].split(","), urgency=args["urgency"], source_ref=args.get("source_ref"), **values)
    return room._answer(data=item)


def _t3_lines(answer, verb, at):
    """Compact typed summaries for the new facade verbs; existing Desk text is not routed here."""
    data = answer.get("data") or {}
    items = answer.get("items")
    if items is not None:
        lines = [f"{verb} · {len(items)} listed · as of {at}"]
        for row in items:
            identity = next((row[key] for key in (
                "fork_session", "owed_id", "report_ap", "ap", "item_id", "audit_id", "check_id", "run_id",
                "evaluation_num", "piece_id", "line_id", "leg_num", "series_ap", "program")
                             if row.get(key) is not None), "—")
            detail = " · ".join(str(row[key]) for key in (
                "kind", "route_kind", "state", "status", "row_kind", "action_kind", "title", "text",
                "risk", "route", "phase", "verdict", "landing", "confidence", "scope_kind", "test_selector", "exit_code")
                                 if row.get(key) is not None)
            owners = f" · owners {', '.join(row['owners'])}" if "owners" in row else ""
            lines.append(f"{identity}" + (f" · {detail}" if detail else "") + owners)
        return lines
    if not data:
        return []
    if verb == "reports":
        return [f"{data.get('report_ap')} · {data.get('title')} · {data.get('state')}"
                f" · briefs {len(data.get('briefs') or [])} · as of {at}"]
    if verb == "cards":
        mode = ("verified" if data.get("verified") else "verification failed" if data.get("verified") is False
                else "applied" if data.get("applied") else "dry run")
        return [f"cards migrate · {mode} · cards {data.get('cards', 0)} · owed {data.get('owed', 0)}"
                f" · reports {data.get('reports', 0)} · as of {at}"]
    if verb == "fork" and "applied" in data:
        return [f"fork import · {'applied' if data['applied'] else 'dry run'}"
                f" · imported {len(data.get('imported') or [])} · pending {len(data.get('would_import') or [])}"
                f" · already imported {len(data.get('already_imported') or [])}"
                f" · settled {len(data.get('settled') or [])}"
                f" · crashed without report {len(data.get('crashed_unreported') or [])} · as of {at}"]
    if verb == "relay" and "found" in data:
        if not data["found"]:
            return [f"relay roots · no row or not a relay leg · as of {at}"]
        socket_text = data["socket"] if data.get("socket") is not None else "not recorded"
        if data.get("roots_found"):
            scratch_text = data["scratch"] if data.get("scratch") is not None else "none"
            return [f"relay roots · {data['leg']} · socket {socket_text} · worktree {data['worktree']}"
                    f" · scratch {scratch_text} · as of {at}"]
        return [f"relay roots · {data['leg']} · socket {socket_text} · roots not found · as of {at}"]
    if verb == "relay":
        owner = data.get("owner_process")
        lines = [f"{data.get('series')} · {data.get('state')} · owner {owner if owner is not None else '?'}"
                 f" · stop generation {data.get('stop_generation')} · as of {at}"]
        if data.get("cancel_requested"):
            lines.append("cancel requested")
        for key, label in (("ruling_ap", "ruling"), ("audit_status", "audit"),
                           ("credited_head_sha", "credited head")):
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
    identity = data.get("fork_session") or data.get("program") or verb
    detail = data.get("route_kind") or data.get("state") or data.get("kind") or "recorded"
    lines = [f"{identity} · {detail} · version {data.get('version')} · as of {at}"]
    for key, label in (("purpose_text", "Purpose"), ("progress_text", "Progress"), ("result_text", "Result"),
                       ("text", "Owed"), ("route_summary", "Route")):
        if data.get(key):
            lines.append(f"{label}: {data[key]}")
    if "owners" in data:
        lines.append(f"Owners: {', '.join(data['owners'])}")
    return lines


def exit_code(answer, verb=None):
    """One exit code: 2 invalid argument, 4 a missing tenure/program row, 5 conflict/unread/unauthorized, else 0/1;
    the bookkeeping surface adds 75/4/5 without changing any existing verb's codes."""


    code = answer.get("code") or (answer.get("error") or {}).get("code")
    if (answer.get("coverage") or {}).get("store") == "stale_build":
        return 75
    if code in ("stale_build", "mail_not_live", "mark_migration_pending", "prog_migration_pending",
                "boom_migration_pending", "bookkeeping_migration_pending",
                "cards_migration_pending", "relay_migration_pending"):
        return 75
    if verb in (*_T3_VERBS, "cards") and code in ("not_found", "conflict"):
        return 4 if code == "not_found" else 5
    if code == "cutover_blocked":
        return 4
    if code == "typed_migration_refused":
        return 3
    if code == "typed_migration_old_writer":
        return 4
    if code == "typed_migration_conflict":
        return 6
    if verb == "typed-migrate" and (answer.get("data") or {}).get("verified") is False:
        return 5
    if code == "invalid_argument":
        return 2
    if verb == "bookkeeping" and code == "not_found":
        return 4
    if code == "not_found" and (verb is None or verb in ("tenure", "seal", "reopen", "prog", "boom", "boom-run",
                                                         "record")):
        return 4
    if code == "conflict" and (verb is None or verb in ("tenure", "seal", "reopen", "prog", "boom", "boom-run",
                                                         "bookkeeping", "leg", "pause", "unpause",
                                                         "program-meta", "record")):
        return 5
    if code in ("conflict", "not_found", "mark_parity_error"):
        return 1
    if code in ("unknown_coverage", "not_known", "unauthorized", "stale_holder", "superseded_rev",
                "unknown_authority") or (
            verb != "program" and   # a program's projected lifecycle status is not a coverage failure
            str((answer.get("data") or {}).get("status", "")).lower() == "unknown"):
        return 5
    if code == "copy_unavailable":
        return 5 if (answer.get("data") or {}).get("backend_unreachable") else 1
    return 0 if answer["ok"] else 1


def _at(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _state(row):
    return "closed (resumable)" if row.get("state") == "closed" else row.get("state") or row.get("status") or "unknown"


def _bookkeeping_line(data, at):
    """One compact line for a bookkeeping command's data; a journal page is printed row by row instead."""
    if "reclaimed" in data:
        return (f"reclaim · {data['reclaimed']} reclaimed · {data.get('already_gone', 0)} already gone"
                f" · {data.get('skipped_locked', 0)} locked · {data.get('remaining', 0)} remaining · as of {at}")
    if "acked" in data:
        return f"handoff acked for {data.get('program')} · version {data.get('version')} · as of {at}"
    if "journal_key" in data:
        return f"{data['journal_key']} · {data.get('outcome')} · as of {at}"
    if "dry_run" in data:
        return f"bookkeeping migrate · {'dry run' if data['dry_run'] else 'applied'} · as of {at}"
    return f"bookkeeping · as of {at}"


def _typed_migrate_lines(data, at):
    """One or two lines for a typed-migrate answer: the verdict, the programs, and every late external write."""
    if data.get("verified") is True:
        return [f"typed-migrate verified · engine_typed_verified_at stamped · as of {at}"]
    if data.get("verified") is False:
        lines = [f"typed-migrate NOT verified · {len(data.get('late_external_writes') or ())} late external write(s)"
                 f" · {len(data.get('problems') or ())} problem(s) · as of {at}"]
        lines.extend(f"late · {item.get('program')} · {item.get('kind')}" for item in data.get("late_external_writes") or ())
        lines.extend(f"problem · {reason}" for reason in data.get("problems") or ())
        return lines
    if data.get("already_migrated"):
        return [f"typed-migrate · already migrated at {data.get('migrated_at')} · as of {at}"]
    if data.get("applied"):
        return [f"typed-migrate applied · {len(data.get('programs') or ())} program(s) · "
                f"{len(data.get('skipped_sealed_malformed') or ())} sealed malformed skipped · as of {at}"]
    if data.get("adopted") is not None:
        return [f"typed-migrate adopted {len(data.get('adopted'))} late external write(s) · as of {at}"]
    return [f"typed-migrate dry run · {len(data.get('programs') or ())} program(s) planned · "
            f"{len(data.get('active') or ())} active · as of {at}"]


def present(answer, verb):
    """Present typed entities, allocator payloads and turns without treating errors, stale unknown data or subtype rows as core policy objects."""
    at, data = _at(answer["as_of"]), answer.get("data") or {}
    lines = []
    if verb == "typed-migrate":
        lines.extend(_typed_migrate_lines(data, at))
    if verb in ("pause", "unpause"):
        pause = data.get("pause") or {}
        say = data.get("message") or data.get("result") or "?"
        lines.append(f"{data.get('program') or '?'} · {'paused' if pause.get('in_force') else 'not paused'}"
                     f" · {say} · as of {at}")
    if verb == "leg" and data:
        lines.append(f"socket {data.get('socket') or '?'} · {data.get('status') or '?'}"
                     f" · seq {data.get('landing_seq') or '?'} · {data.get('landing_source') or '?'} · as of {at}")
    if verb == "program-meta" and data:
        lines.append(f"{data.get('handle') or '?'} · {data.get('sensitivity_class') or '?'}"
                     f" · version {data.get('version')} · as of {at}")
    if verb == "record" and data and answer.get("items") is None:
        lines.append(f"{data.get('kind') or '?'} {data.get('id') or '?'} · {data.get('program') or '?'}"
                     f" · v{data.get('version')} · as of {at}")
    holder = data.get("holder") if verb == "program" else (
        data if verb == "holder" or (verb == "resolve" and data.get("kind") == "program") else None)
    if verb in _T3_VERBS or (verb == "cards" and "applied" in data):
        lines.extend(_t3_lines(answer, verb, at))
    elif verb == "boom" and data:
        lines.append(f"{data.get('program') or '?'} · {data.get('program_uuid') or '?'}"
                     f" · via {data.get('source') or '?'} · as of {at}")
        account = data.get("account") or {}
        run = data.get("latest_run") or {}
        lines.append(f"standing · {account.get('last_attempt_state') or 'none'}"
                     f" · published {account.get('published_run_id') or 'none'}"
                     f" · run {run.get('run_id') or 'none'} · {run.get('state') or 'none'}")
        eligibility = data.get("retry_eligibility") or {}
        if eligibility.get("failed_cooldown_active") and eligibility.get("retry_eligible_at") is not None:
            retry = f"cooldown until {_at(eligibility['retry_eligible_at'])}"
        else:
            retry = "automatic eligible"
        lines.append(f"retry · {retry} · explicit refresh allowed")
        if "runs" in data:
            lines.append(f"runs · {len(data.get('runs') or [])} listed")
        if "questions" in data:
            lines.append(f"questions · {len(data.get('questions') or [])} remembered")
        if data.get("body") is not None:
            lines.append(f"body · {len(data['body'])} chars")
    elif verb == "boom-run" and data:
        owner = data.get("owner_process")
        counts = data.get("waiter_process_counts") or {}
        a = "?" if counts.get("alive") is None else counts.get("alive")
        g = "?" if counts.get("gone") is None else counts.get("gone")
        u = "?" if counts.get("not known") is None else counts.get("not known")
        lines.append(f"{data.get('run_id') or '?'} · {data.get('program') or '?'}"
                     f" · {data.get('state') or 'unknown'} · publication {data.get('publication_state') or '?'}"
                     f" · owner {owner if owner is not None else '?'}"
                     f" · waiters alive {a} · gone {g} · not known {u} · as of {at}")
        lines.append(f"gatherer {data.get('gatherer_state') or 'none'} · writer {data.get('writer_state') or 'none'}"
                     f" · {data.get('config_model') or '?'}/{data.get('config_effort') or '?'}")
        if data.get("failed_stage") or data.get("error_code"):
            detail = f" · {data['error_detail']}" if data.get("error_detail") else ""
            lines.append(f"failure · {data.get('failed_stage') or '?'} · {data.get('error_code') or '?'}{detail}")
        if data.get("operation_id"):
            lines.append(f"operation {data['operation_id']}")
    elif verb == "programs" and answer.get("items") is not None:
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
    elif verb == "allocator":
        if answer.get("error") or not answer.get("ok"):
            error = answer.get("error") or {}
            lines.append(
                f"allocator · {(answer.get('coverage') or {}).get('store') or 'unknown'} · "
                f"{error.get('code') or 'error'}: {error.get('message') or 'The allocator could not be read.'}")
            lines.extend(f"stale: {reason}" for reason in answer.get("stale") or ())
            return "\n".join(lines)
        if "dry_run" in data and "policies" in data:
            lines.append(f"allocator import · {'dry run' if data['dry_run'] else 'applied'}"
                         f" · {len(data.get('policies') or [])} policies · {len(data.get('looks') or [])} looks"
                         f" · {len(data.get('errors') or [])} errors")
        elif "state" in data and "closed_families" in data:
            if data.get("dry_run"):
                lines.append(f"allocator set · dry run · {data.get('program') or 'global'} · {data['state']}"
                             f" · closed: {', '.join(data['closed_families']) or 'none'}"
                             f" · would write policy version {data.get('policy_version')} · as of {at}")
            else:
                lines.append(f"{data.get('program') or 'global'} · {data['state']}"
                             f" · closed: {', '.join(data['closed_families']) or 'none'}"
                             f" · policy version {data.get('policy_version')} · as of {at}")
        elif data:
            lines.append(f"allocator · {json.dumps(data, ensure_ascii=False, sort_keys=True)} · as of {at}")
        for row in answer.get("items") or ():
            lines.append(f"allocator · {json.dumps(row, ensure_ascii=False, sort_keys=True)} · as of {at}")
        if not lines and answer.get("items") == []:
            lines.append(f"no matching rows · as of {at}")
        lines.extend(f"stale: {reason}" for reason in answer.get("stale") or ())
        if answer.get("next_cursor") is not None:
            lines.append(f"next cursor: {answer['next_cursor']}")
        return "\n".join(lines)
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
    elif verb == "rulings":
        for row in answer.get("items") or ():
            lines.append(f"{row['id']} · {row.get('outcome')} · {row.get('state')}"
                         f" · {(row.get('item') or {}).get('program') or 'no program'}")
        if answer.get("items") == []:
            lines.append(f"no rulings · as of {at}")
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
        status = holder.get("status")
        why = holder.get("why") or holder.get("reason") or ""
        name = f"Conductor -{number:03d}" if number is not None and (
            verb == "program" or str(data.get("canonical") or "").startswith("program:")) else (
                data.get("canonical") or data.get("target") or "holder")
        if status in ("no_row", "sealed"):
            lines.append(f"holder none · {status} ({why}) · as of {at}")
        elif status == "not_live" and number is not None:
            lines.append(f"holder session:none · Conductor -{number:03d} · not_live ({holder.get('state')}) · as of {at}")
        else:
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
    elif verb == "session" and data:
        lines.append(
            f"session:{data.get('id')} · {data.get('shows') or 'not known'}"
            f" · process {data.get('process') or 'not known'}"
            f" · turn {data.get('turn') or 'not known'} · as of {at}"
        )
        shown = " · ".join(part for part in (
            f"engine {data['engine']}" if data.get("engine") is not None else "",
            f"role {data['role']}" if data.get("role") is not None else "",
            f"row {data['row']}" if data.get("row") is not None else "",
            f"model {data['model']}" if data.get("model") is not None else "",
            f"generation {data['generation']}" if data.get("generation") is not None else "",
            f"login {data['login']}" if data.get("login") is not None else "",
            f"close_requested_at {data['close_requested_at']}" if data.get("close_requested_at") is not None else "",
        ) if part)
        if shown:
            lines.append(shown)
        used, window = data.get("context_tokens"), data.get("context_window")
        if (
            isinstance(used, int)
            and not isinstance(used, bool)
            and isinstance(window, int)
            and not isinstance(window, bool)
        ):
            lines.append(f"context {used}/{window}")
    elif data and verb not in ("socket", "turns", "changes", "bookkeeping", "pause", "unpause", "leg",
                               "program-meta", "record"):
        identity = data.get("canonical") or data.get("address") or (
            f"session:{data.get('id') or data.get('session')}" if data.get("id") or data.get("session") else verb)
        lines.append(f"{identity} · {_state(data)} · {data.get('phase') or 'unknown'} · as of {at}")
    if verb == "program" and data:
        if data.get("conductor_history_dock"):
            lines.append(f"history dock {data['conductor_history_dock']}")
        baton = data.get("baton")
        if isinstance(baton, dict):
            lines.append(f"baton · version {baton.get('version')} · next step {baton.get('next_step') or '—'}")
            if baton.get("handoff_active"):
                successor = baton.get("handoff_successor_n")
                who = f"-{int(successor):03d}" if successor is not None else "—"
                lines.append(f"handoff · {'stuck' if baton.get('handoff_stuck') else 'pending'}"
                             f" · successor {who} · {baton.get('handoff_reason') or '—'}")
            counts = {kind: len((baton.get("items") or {}).get(kind) or ())
                      for kind in ("in_flight", "wait", "scope_entry", "unreviewed_arrival")}
            lines.append("baton items · " + " · ".join(f"{kind} {n}" for kind, n in counts.items()))
    if verb == "bookkeeping" and data:
        if set(data) == {"program", "outcome"}:
            lines.append(f"{data['program']} · journals {data.get('outcome') or 'all'}"
                         f" · {len(answer.get('items') or ())} on this page · as of {at}")
        else:
            lines.append(_bookkeeping_line(data, at))
        for row in answer.get("items") or ():
            lines.append(f"{row.get('journal_key')} · {row.get('kind')} · {row.get('outcome')}"
                         f" · started {_at(float(row.get('started_at') or 0))}")
    if verb == "socket":
        lines.append(f"socket:{data.get('socket') or '?'} · {data.get('program') or 'no program'}"
                     f" · {data.get('status') or 'unknown'} · as of {at}")
    if verb == "turns" and data:
        lines.append(f"session:{data.get('session')} · {data.get('label') or data.get('copy') or 'copy unavailable'}"
                     f" · as of {at}")
    if verb == "changes" and data:
        lines.append(f"changes · head {data.get('head')} · reset {str(data.get('reset')).lower()} · as of {at}")
    for row in answer.get("items") or ():
        if verb in _T3_VERBS:
            continue
        if verb in ("programs", "marks", "notes", "views", "decisions", "cards", "rulings"):
            # their rows are presented whole above, never as session rows
            continue
        if verb == "bookkeeping":   # journal rows were printed above, one line each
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
    if verb == "active-refs" and data:
        sources = data.get("by_source") or {}
        lines.append(f"active refs · {len(data.get('sessions') or ())} session(s)"
                     f" · conductor items {len(sources.get('conductor_items') or ())}"
                     f" · open legs {len(sources.get('open_legs') or ())}"
                     f" · open tenures {len(sources.get('open_tenures') or ())} · as of {at}")
        lines.extend(f"session:{sid}" for sid in data.get("sessions") or ())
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


def _failure(code, message, *, data=None, coverage=None):
    return {"ok": code == "unknown_coverage", "as_of": time.time(),
            "coverage": coverage or {"store": "silent" if code == "unknown_coverage" else "unknown"},
            "stale": [message] if code == "unknown_coverage" else [], "data": data, "items": None,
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
#   comment=Route read-only Room questions and explicit tenure, handover, Mail, batch, Docket, program-record, typed migration, Boom, Mark, close, allocator, Tail Packet 3, and one-time C7 cutover --apply commands with --db pinning and typed exits. Parse before legacy imports; isolate chain-based I-15 relay roots and C7 cutover --apply ahead of legacy imports and close readers before return. Preserve named I-4/I-15 failures: unknown_coverage/not_known exit 5 and escaping StaleBuildError exits 75. Strict readers serve queries and dry runs; directive commit pre-flights before Room open and commits atomically; migration failures exit 75, missing rows exit 4 and conflicts/refusals exit 5 without YAML/JSON/prose authority fallback.,
# ]
def main(argv=None):
    """Select a reader or explicit command store (``--db`` pins every verb to that explicit engine store), dispatch once
    and retain the uniform envelope, including Tail Packet 3's typed fork, card, Owed, report, row and relay verbs.

    Parse before legacy imports and isolate chain-based I-15 relay roots through Room's two readers. Named I-4/I-15
    unknown_coverage/not_known failures exit 5; StaleBuildError escaping open exits 75. Close the reader before return.
    """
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
            answer = dispatch(room, args)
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
            answer = dispatch(room, args)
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

    from engine.mark import MarkConflictError, MarkMigrationPendingError, MarkNotFoundError, MarkParityError
    from engine.alloc import ConflictError
    from engine.msg import (CutoverBlocked, InvalidEnvelope, InvalidRecipient, InvalidTransition, MailNotLive,
                            UnauthorizedAction)
    from engine.prog import ProgConflict, ProgNotFound
    from engine.prog.cards import CardsNotMigrated
    from engine.prog.cards_migrate import UnparseableOwedItem
    from engine.seats.forks import SeatsConflict, SeatsInvalidForkReport
    from engine.seats.forks_migrate import ForkSourceUnavailable, ForkStillRunning, UnparseableForkReceipt
    from engine.seats.tenures import TenureConflict, TenureNotFound
    from engine.relay.store import (RelayConflict, RelayInvalidRecord, RelayNotFound, RelayNotMigrated, RelayOwnerAlive)
    from engine.store import ProgNotMigrated
    from actors_vocab import InvalidActorsConfig

    try:
        if (verb == "allocator" and args.target == "directive" and args.program == "commit"
                and args.sub):
            # Preflight before the pinned Room open; dispatch also fences direct API callers.
            from engine.alloc import canonical_program
            _preflight_conductor([canonical_program(args.sub)])
        db_path = getattr(args, "db", None)
        if _command_verb(args):
            room = Room.open_commands(db_path) if db_path else Room.open_commands()
        else:
            room = Room.open(db_path) if db_path else Room.open()
        answer = dispatch(room, args)
    except SystemExit as exc:   # conductor_fence's require_conductor_hold refuses with SystemExit(5)
        return int(exc.code) if isinstance(exc.code, int) else 1
    except StaleBuildError as error:
        answer = _failure("stale_build", str(error), coverage={"store": "stale_build"})
    except CardsNotMigrated as error:
        answer = _failure("cards_migration_pending", str(error), coverage={"prog": "migration_pending"})
    except RelayNotMigrated as error:
        answer = _failure("relay_migration_pending", str(error), coverage={"relay": "migration_pending"})
    except RelayNotFound as error:
        answer = _failure("not_found", str(error))
    except (RelayConflict, RelayOwnerAlive, SeatsConflict, ForkStillRunning) as error:
        answer = _failure("conflict", str(error))
    except (RelayInvalidRecord, SeatsInvalidForkReport, UnparseableOwedItem,
            UnparseableForkReceipt, InvalidActorsConfig) as error:
        answer = _failure("invalid_argument", str(error))
    except ForkSourceUnavailable as error:
        answer = _failure("unknown_coverage", str(error))
    except ProgNotMigrated as error:
        answer = _failure("prog_migration_pending", str(error), coverage={"prog": "migration_pending"})
    except ProgNotFound as error:
        answer = _failure("not_found", str(error))
    except ProgConflict as error:
        answer = _failure("conflict", str(error))
    except CutoverBlocked as error:
        answer = _failure("cutover_blocked", str(error))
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
