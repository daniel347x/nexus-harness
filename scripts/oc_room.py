#!/usr/bin/env python3
"""oc.sh room: read-only questions and mark/note/view reads, explicit allocator set/import and close/hold commands, and explicit mark writes with one complete JSON envelope."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import time

from engine.mark import (MarkAddressError, MarkConflictError, MarkMigrationPendingError,
                         MarkNotFoundError, MarkParityError)
from engine.room import Room
from engine.alloc import ConflictError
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
                 "programs", "holds", "health", "allocator", "close", "closes", "hold", "release-hold",
                 "marks", "notes", "views", "mark", "note", "view"):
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
    return root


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
    return room.changes(since=int(page["cursor"]) if page["cursor"] is not None else a["since"],
                        limit=page["limit"], kinds=tuple(a["kinds"]) if a["kinds"] is not None else None)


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
    if code == "invalid_argument":
        return 2
    if code == "mark_migration_pending":
        return 75
    if code in ("conflict", "not_found", "mark_parity_error"):
        return 1
    if code == "unknown_coverage" or str((answer.get("data") or {}).get("status", "")).lower() == "unknown":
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
        if verb in ("programs", "marks", "notes", "views"):   # their rows are presented whole above
            continue
        if verb == "closes":
            lines.append(f"session:{row['session_id']} · generation {row['generation']} · {row['mode']}"
                         f" · {row['state']} · outstanding {row['release_outstanding']}"
                         f" · {row.get('last_error') or 'no error'} · as of {at}")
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
#   id=oc-room@main,
#   slice_labels=opc-room-api,opc-basic,
#   kind=ast,
#   comment=Route read-only Room questions (mark, note and view reads included), explicit allocator set/import and close/hold/release-hold commands, and explicit mark/note/view writes with the same nine-key envelope. Only explicit command paths open writable stores; allocator unknown coverage exits 5 with no YAML fallback, holds exit 0 on definitive refusal, closes and release-stuck inventories stay indexed reads, health keeps honest unknown or degraded state, and a pending mark migration exits 75.,
# ]
def main(argv=None):
    """Select a reader or explicit command store, dispatch once and retain the uniform envelope."""
    argv = list(sys.argv[1:] if argv is None else argv)
    room, verb, as_json = None, "room", "--json" in argv
    try:
        args = parser().parse_args(argv)
        verb, as_json = args.verb, getattr(args, "json", False)
        room = Room.open_commands() if verb in ("close", "hold", "release-hold") else Room.open()
        answer = dispatch(room, args)
    except MarkMigrationPendingError as error:
        answer = _failure("mark_migration_pending", str(error))
    except MarkConflictError as error:
        answer = _failure("conflict", str(error))
    except MarkNotFoundError as error:
        answer = _failure("not_found", str(error))
    except MarkParityError as error:
        answer = _failure("mark_parity_error", str(error))
    except ValueError as error:
        answer = _failure("invalid_argument", str(error))
    except ConflictError as error:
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
