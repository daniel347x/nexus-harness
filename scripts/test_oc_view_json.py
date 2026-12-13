"""Boom v1: fixture-only production routing, one shared observation, text parity and honest provenance."""
from __future__ import annotations

import asyncio
import copy
import io
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_view as V
import oc_view_cache as C
import oc_view_now as N
import oc_view_summary as S
import oc_view_run as R
from test_oc_view_now import Cards, assistant, card, live, session

NOW = 1_800_000_000_000
HOUR = 3_600_000
# Claude sessions are canonical runtime ids (session_ids.parse_session_id): a fixture's own ids are UUIDs.
CC_FIXTURE = "cc-00000000-0000-4000-8000-0000000000f1"
CC_WAIT = "cc-00000000-0000-4000-8000-0000000000f2"
CC_GAMMA_SEAT = "cc-00000000-0000-4000-8000-0000000000f3"
CC_GAMMA_NEW = "cc-00000000-0000-4000-8000-0000000000f4"
CC_FORK = "cc-00000000-0000-4000-8000-0000000000f5"
CC_LIFT = "cc-00000000-0000-4000-8000-0000000000f6"
CC_LAUNCHED = "cc-00000000-0000-4000-8000-0000000000f7"
# The tool-build test's canonical program UUID, also the durable root_id its truth row is seeded under.
PROGRAM_UUID = "12345678-1234-1234-1234-123456789abc"
REAL_INVENTORY = N.window_inventory
REAL_OBSERVE = R.observe
TWINS = ("OC_VIEW_ANSWER_AGENT", "OC_VIEW_RESEARCH_AGENT", "OC_VIEW_HELPER_AGENT", "OC_VIEW_COMBINER_MODEL",
         "OC_VIEW_CHECK_MODEL", "OC_VIEW_NO_CHINESE", "OC_ASK_CHECK_MODEL")


def args(**values):
    defaults = dict(json=True, since=None, program=[], verbose=False, all=False, records=False,
                    no_workflowy=False, summary=True, summary_model=None)
    return SimpleNamespace(**(defaults | values))


@pytest.fixture
def world(monkeypatch, tmp_path):
    """Every production IO seam is inert; tests opt into fixture reads, never the user's stores or services."""
    import oc_client
    import oc_claude_view
    import oc_pins
    import oc_relay_marker
    import oc_seal_ledger
    import program_cards

    data = SimpleNamespace(sessions=[], status={}, status_ok=True, claude=[], claude_status={}, claude_ok=True,
                           agy=[], agy_status={}, agy_ok=True,
                           cards={}, pins={}, seals={}, histories={}, records=[], reads=[], writer_calls=[],
                           completed_accounts={}, summary_notes=[], summary_status=None, observations=[],
                           tool_observations=[], tool_prompts=[], history={}, roots={}, history_note=None, shells={})

    def db(where, params):
        data.reads.append((where, params))
        if where.startswith("time_updated"):
            return [copy.deepcopy(s) for s in data.sessions if s["time"]["updated"] >= params[0]]
        if where.startswith("id in"):   # a program's members, read by id (oc_view_now.program_sessions, M3)
            return [copy.deepcopy(s) for s in data.sessions if s["id"] in params]
        return [copy.deepcopy(s) for s in data.sessions if any(h in s["title"] or h == (s.get("metadata") or {}).get("program")
                                                             for h in params)]

    def newest(sid, *, types=("assistant",), limit=N.SCAN):
        found = data.histories.get(sid, [])
        if isinstance(found, Exception):
            raise found
        return list(reversed([m for m in found if not types or m["type"] in types]))[:limit]

    async def records(handles):
        data.records.append(list(handles))
        return {h: "records: SkyView [ap:SKYVW1] · Briefs none · StageConfiguration none · seal none" for h in handles}, []

    def write(system, user, model, effort, limit):
        data.writer_calls.append((system, user, model, effort, limit))
        return {"text": "FOR: Fixture purpose.\nSTATUS:\n- Waiting for Dan.", "model": model, "effort": effort,
                "seconds": 3.2, "usage": {"input_tokens": 10, "output_tokens": 5}}

    def observe(row, window, *, model, effort, hint=None, mode="summary", refresh=False, json_mode=False,
                research_agent=None, standalone=False, no_chinese=False, **tool):
        """Project pre-completed fake background work; lifecycle behavior is tested in test_oc_view_run."""
        data.observations.append((row.handle, hint, mode, refresh, json_mode, research_agent))
        if tool:  # --tools: the size's numbers and the overrides, as summarize_rows resolved them
            data.tool_observations.append({**tool, "research_agent": research_agent, "no_chinese": no_chinese})
        if data.summary_status:
            return S.summary_result(data.summary_status, model=model, effort=effort, error="Fixture account unavailable")
        effective = hint if hint and hint.strip() else None
        key = (row.handle, effective, mode, model, effort)
        if key in data.completed_accounts:
            return {**data.completed_accounts[key], "cached": True, "notes": data.summary_notes}
        prompt = S.build_prompt({"handle": row.handle, "title": row.title, "text": "Fixture source evidence", "coverage": {}},
                                card=row.card, hint=hint, now=N.time.time())
        if mode == "tools":
            # A question is a tool question ([ap:UZA2ED] §4): its answering agent is faked; the sealed writer never sees it.
            data.tool_prompts.append(prompt)
            result = {"status": "ready", "error": None, "text": "FOR: Fixture tool answer.", "at": N.time.time(),
                      "cached": False, "model": "claude-opus-5-5", "effort": "xhigh", "seconds": 60,
                      "usage": {"input_tokens": 20, "output_tokens": 7}, "mode": "tools"}
        else:
            result = S.summarize_one(prompt, model, effort)
        data.completed_accounts[key] = result
        return {**result, "notes": data.summary_notes}

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(NOW / 1000, tz)

    monkeypatch.setattr(N.time, "time", lambda: NOW / 1000)
    monkeypatch.setattr(N, "datetime", FrozenDateTime)
    monkeypatch.setattr(N, "db_sessions", db)
    monkeypatch.setattr(N, "api_window", lambda *a: (_ for _ in ()).throw(AssertionError("No live API listing")))
    monkeypatch.setattr(oc_client, "oc_status", lambda: (data.status_ok, dict(data.status)))
    monkeypatch.setattr(oc_client, "oc_running_shells", lambda: copy.deepcopy(data.shells))
    monkeypatch.setattr(oc_client, "oc_session", lambda sid: next(copy.deepcopy(s) for s in data.sessions if s["id"] == sid))
    monkeypatch.setattr(oc_claude_view, "inventory", lambda *a, **k: {"ok": data.claude_ok, "sessions": copy.deepcopy(data.claude),
                                                           "status": dict(data.claude_status),
                                                           "note": "" if data.claude_ok else "Claude sessions UNKNOWN: fixture host unavailable"})
    monkeypatch.setattr(N, "agy_inventory", lambda *a, **k: {
        "status": "ok" if data.agy_ok else "unavailable",
        "sessions": copy.deepcopy(data.agy),
        "status_map": dict(data.agy_status),
        "note": "" if data.agy_ok else "Antigravity host unavailable (fixture); Neon sessions UNKNOWN"})
    monkeypatch.setattr(program_cards, "ProgramCards", lambda: Cards(data.cards))
    monkeypatch.setattr(oc_pins.SessionPins, "all", lambda self: data.pins)
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: data.seals)
    monkeypatch.setattr(N, "history_sources", lambda: (copy.deepcopy(data.history), data.roots, data.history_note))
    monkeypatch.setattr(N, "newest_messages", newest)
    monkeypatch.setattr(N, "mark_relays", lambda rows: None)
    monkeypatch.setattr(oc_relay_marker, "relay_footer", lambda *a: [])
    monkeypatch.setattr(V, "read_program_records_bounded", records)
    monkeypatch.setattr(S, "quota_check", lambda: (None, "Fixture Max quota"))
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=write))
    monkeypatch.setattr(R, "observe", observe)
    # Fake observations and wait completion never register a durable Boom run.
    # Keep their lookup on the same test boundary; explicit receipt tests replace
    # this with their own terminal or historical run, and real Boom tests seed SQLite.
    monkeypatch.setattr(R, "find_run", lambda run_id, program=None, **kw: {
        "runId": run_id, "program": program or "program-uuid", "state": "gathering", "mode": "tools"})
    monkeypatch.setattr(V, "boom_seat_caller", lambda *a, **kw: None)  # no live identity read: not a boom seat

    def claude_card_of(session):
        """One fixture Claude session as the host's Catalog card keeps it: its relationship labels, its clocks and the
        state its fixture status names (busy, or waiting on background work)."""
        from test_engine_meta import card as claude_card
        md = session.get("metadata") or {}
        program = md.get("program")
        labels = {key: md[key] for key in ("kind", "line", "launched_by", "manager_session", "quick", "quick_program",
                                           "seat_role", "socket", "lifetime_class") if md.get(key) is not None}
        core = program[4:-1] if isinstance(program, str) and program.startswith("[ap:") and program.endswith("]") else None
        if core:
            labels["program_core"] = core
        if md.get("conductor_n") is not None:
            labels["conductor_n"] = md["conductor_n"]
        labels["title"] = session.get("title") or ""
        status = data.claude_status.get(session["id"])
        times = session.get("time") or {}
        card = claude_card(session["id"], program=program, socket=md.get("socket"), parent=session.get("parentID"),
                           title=session.get("title") or "", labels=labels, created=(times.get("created") or 0) / 1000,
                           recency=(times.get("updated") or times.get("created") or 0) / 1000,
                           role=md.get("kind") or ("worker"), busy=status == "busy", waiting=status == "bg-wait")
        card["agent"], card["model"] = session.get("agent"), md.get("model") or card["model"]
        return card

    def build_meta(**_):
        """The real Meta on in-memory adapters, holding what the keeper's index holds for this world: each fixture
        session a row with the card its status names, each program its row and tenures, OpenCode's own active set and
        shells, and the typed source coverage (meta_of's cursors, its world). NOW then reads the canonical answer a
        display reader on the live store reads, and the fixture host still answers the native questions."""
        from engine.meta import Meta
        from engine.meta.feeds import (HostAntigravity, MemoryAntigravity, MemoryClaude, MemoryHistory, MemoryJournal,
                                       MemoryOpenCode, MemoryRecords)
        from engine.seats import Seats
        from fixtures.w1_fixtures import make_card1, make_meta_store
        sessions, programs, tenures = [], {}, []
        opencode_ids = {s["id"] for s in data.sessions}
        # The server's busy list is OpenCode's status: unreadable, or naming a session the inventory cannot show,
        # leaves OpenCode's states UNKNOWN (never an idle claim). A source the host cannot inventory is a canonical
        # liveness outage for that backend, so its Room feed is unread; optional native metadata failures (the session
        # DB, the shell registry, all-age rows) never silence a readable Room feed.
        opencode_unread = not data.status_ok or any(sid not in opencode_ids for sid in data.status)
        silent = (["opencode"] if opencode_unread else []) + ([] if data.claude_ok else ["claude"])

        def index_session(s, backend):
            md, times = s.get("metadata") or {}, s.get("time") or {}
            token = (data.status if backend == "opencode" else
                     data.claude_status if backend == "claude" else data.agy_status).get(s["id"])
            phase = "running" if token == "busy" else (
                "waiting" if token == "bg-wait" or (backend == "opencode" and s["id"] in data.shells) else "done")
            program = md.get("program")
            labels = {key: md[key] for key in ("kind", "line", "launched_by", "manager_session", "quick",
                                               "quick_program", "seat_role", "socket", "lifetime_class", "row")
                      if md.get(key) is not None}
            labels["title"] = s.get("title") or ""
            if isinstance(program, str) and program.startswith("[ap:") and program.endswith("]"):
                labels.setdefault("program_core", program[4:-1])
            number = md.get("conductor_n")
            if number is not None:
                labels["conductor_n"] = number
            card = make_card1(s["id"], runtime={"opencode": "opencode", "claude": "claude", "antigravity": "neon"}[backend],
                              phase=phase, program=program, socket=md.get("socket"),
                              parent=s.get("parentID") or md.get("parent_seat"),
                              role=md.get("seat_role") or md.get("kind"), labels=labels,
                              lifetime_class="conductor" if md.get("kind") == "conductor" else "job",
                              updated_at=(times.get("updated") or 0) / 1000)
            sessions.append({"id": s["id"], "backend": backend, "program": program, "socket": md.get("socket"),
                             "parent": s.get("parentID") or md.get("parent_seat"), "kind": md.get("kind"),
                             "role": md.get("seat_role") or md.get("row") or md.get("kind"),
                             "conductor": md.get("conductor_sid"), "launched_by": md.get("launched_by"),
                             "title": s.get("title") or "", "created": (times.get("created") or 0) / 1000,
                             "recency": (times.get("updated") or 0) / 1000, "busy": 1 if token == "busy" else 0,
                             "facts": {**s, "card1": card}})
            if program:
                programs.setdefault(program, {"handle": program, "name": program, "kind": None, "status": "running",
                                              "registry": [], "updated_at": NOW / 1000})
                if number is not None and md.get("kind") == "conductor":
                    tenures.append({"program": program, "number": int(number), "session": s["id"], "state": "running"})

        for s in data.sessions:
            index_session(s, "opencode")
        if data.claude_ok:
            for s in data.claude:
                index_session(s, "claude")
        if data.agy_ok:
            for s in data.agy:
                index_session(s, "antigravity")
        store = make_meta_store(sessions=sessions, programs=list(programs.values()), tenures=tenures,
                                silent_feeds=tuple(silent), now=NOW / 1000, heartbeat_at=None)
        # The keeper's typed durable truth and cutover gate every strict reader checks (company-facing): each fixture
        # program is standard, and the tool-build test's program UUID resolves to Alpha's truth row.
        from engine.meta import records as meta_records
        from engine.prog import ProgRecords, ensure as prog_ensure
        prog_ensure(store)
        ProgRecords(store).mark_migrated(at=NOW / 1000)
        ProgRecords(store).mark_engine_typed_migrated(at=NOW / 1000)
        meta_records.ensure(store)
        with store.write("meta") as tx:
            for program in programs:
                if program.startswith("[ap:") and program.endswith("]"):
                    meta_records.put_program_truth(tx, {
                        "handle": program, "core": program[4:-1],
                        "root_id": PROGRAM_UUID if program == "[ap:AAAAAA]" else program,
                        "kind": "full", "sensitivity_class": "standard", "updated_at": NOW / 1000})
        cards = [claude_card_of(s) for s in data.claude] if data.claude_ok else []
        host = MemoryAntigravity()
        for s in data.agy if data.agy_ok else ():
            md, times = s.get("metadata") or {}, s.get("time") or {}
            host.put(s["id"], title=s.get("title") or "", program=md.get("program"), socket=md.get("socket"),
                     parent=s.get("parentID"), labels={**md, "title": s.get("title") or ""},
                     role=md.get("kind") or "worker", agent=s.get("agent"),
                     created=(times.get("created") or 0) / 1000, recency=(times.get("updated") or 0) / 1000,
                     owner="owned", phase="running" if data.agy_status.get(s["id"]) == "busy" else (
                         "waiting" if data.agy_status.get(s["id"]) == "bg-wait" else "done"))
        seats = Seats(store)
        # W5-B.6: History's batched archive answers include_history reads, so the fixture's pruned sessions follow the
        # same world the window's history source describes (no stale side count; one canonical read).
        pruned = {}
        for core, unit in (data.history or {}).items():
            if not isinstance(unit, dict):
                continue
            count = int(unit.get("trimmed") or unit.get("conversations") or 0)
            first = unit.get("first")
            if not count or not isinstance(first, (int, float)):
                continue
            pruned[f"[ap:{core}]"] = [
                {"id": f"ses_hist_{str(core).lower()}_{i:02d}", "backend": "opencode",
                 "kind": "quick" if unit.get("title") else None, "title": unit.get("title") or "",
                 "created": first / 1000.0, "pruned_at": unit.get("last") or first}
                for i in range(count)]
        meta = Meta(store, seats, clock=lambda: NOW / 1000,
                    feeds={"claude": MemoryClaude(cards), "opencode": MemoryOpenCode(copy.deepcopy(data.sessions)),
                           "journal": MemoryJournal(), "records": MemoryRecords(),
                           "history": MemoryHistory(pruned),
                           "antigravity": HostAntigravity(host)})
        meta.feeds["opencode"].busy = {sid for sid, token in data.status.items() if token == "busy"}
        meta.feeds["opencode"].running_shells = copy.deepcopy(data.shells)
        return meta

    def open_meta(**_):
        """A separately owned real reader of the fixture Meta, as oc_meta.open_room opens one (meta_of's
        ``_owned_meta_readers``): the shared fixture store is never closed by a reader."""
        from engine.meta import Meta
        from engine.store import Store
        meta = build_meta()
        store = Store.memory()
        meta.store.db.backup(store.db)
        return Meta(store, meta.seats, feeds=meta.feeds, clock=meta.clock)

    def room_open(cls, path=None):
        """``Room.open`` as the NOW readers call it (``room_inventory`` and ``_program_execution``): one canonical
        Room over this world's fixture store, so the live authority answers from its typed session cards, never a
        second status reader. The fixture store is in memory; ``oc_meta.open_meta`` above reads the same facts."""
        from engine.room import Room
        meta = build_meta()
        return Room.over(meta.store, meta=meta, seats=meta.seats, clock=meta.clock)

    import oc_meta
    from engine.room import Room as EngineRoom
    monkeypatch.setattr(EngineRoom, "open", classmethod(room_open))
    monkeypatch.setattr(oc_meta, "open_meta", open_meta)
    for twin in TWINS:
        monkeypatch.delenv(twin, raising=False)
    return data


def populated(world):
    # Conductors carry their launch stamp's program and conductor_n, as every live one does (Meta's members read it: M3/L5)
    world.sessions = [session("ses_old", "[ap:AAAAAA]-001 · PROGRAM · Alpha", NOW - 100 * HOUR, program="[ap:AAAAAA]", conductor_n=1, kind="conductor"),
                      session("ses_current", "[ap:AAAAAA]-002 · PROGRAM · Alpha", NOW - 60 * HOUR, program="[ap:AAAAAA]", conductor_n=2, kind="conductor"),
                      session("ses_worker", "[ap:AAAAAA]-002 ▸ worker", NOW - HOUR, parent="ses_current", program="[ap:AAAAAA]"),
                      session("ses_beta", "[ap:BBBBBB]-007 · PROGRAM · Beta", NOW - 2 * HOUR, program="[ap:BBBBBB]", conductor_n=7, kind="conductor"),
                      session("ses_job", "Manager-Session-300 ▸ ⚡ quick fork worker · Job", NOW - HOUR - 1000, quick=True, kind="seat", manager_session="300"),
                      session("ses_fork", "Manager-Session-300 ▸ ⚡ quick fork worker · Fork", NOW - 3 * HOUR, quick=True, kind="seat", manager_session="300"),
                      session("ses_fork_helper", "Fork helper", NOW - 4 * HOUR, parent="ses_fork", kind="helper"),
                      session("ses_stray", "Unclassified fixture session", NOW - 4 * HOUR)]
    world.sessions += [session(f"ses_finished{i}", f"[ap:F{i:05d}]-001 · PROGRAM · Finished {i}", NOW - (i + 1) * HOUR,
                               program=f"[ap:F{i:05d}]", conductor_n=1, kind="conductor") for i in range(12)]
    world.cards = {"AAAAAA": card("halted", ["Dan: choose Alpha"], "Alpha"),
                   "BBBBBB": card("halted", ["Dan: choose Beta"], "Beta")}
    world.cards.update({f"F{i:05d}": card("done", title=f"Finished {i}") for i in range(12)})
    world.status = {"ses_worker": "busy", "ses_job": "busy"}
    created = world.sessions[1]["time"]["created"]
    world.histories = {"ses_old": [assistant(created - 1000, "The previous handoff.")],
                       "ses_current": [assistant(NOW - 60 * HOUR, "Current words.")],
                       "ses_worker": [assistant(NOW - HOUR, "Working on the fixture.")]}
    return world


def build(**options):
    return asyncio.run(N.build_now(args(**options)))


def test_compact_default_all_and_pre_omission_counts(world):
    populated(world)
    compact = build()
    wire = N.snapshot_wire(compact)
    assert wire["schemaVersion"] == 1 and wire["mode"] == "list" and wire["since"] == "48h"
    assert wire["asOf"] == NOW and wire["all"] is False and wire["status"] == "ok" and wire["error"] is None
    assert wire["sourceStatus"] == {"opencode": "ok", "claude": "ok", "antigravity": "ok"}
    assert wire["counts"] == {"running": 1, "needs_you": 1, "finished": 12, "jobs": 3, "runningJobs": 1}
    assert wire["omitted"] == {"finishedPrograms": 2, "idleJobs": 1, "otherSessions": 1}
    assert [e["handle"] for e in wire["entries"]][:2] == ["[ap:AAAAAA]", "ses_job"]
    assert len(wire["entries"]) == 13 and all(e["detail"] is None for e in wire["entries"])
    assert wire["entries"][0]["lead"] == {"sid": "ses_current", "number": 2, "status": "idle", "updatedAt": NOW - 60 * HOUR}
    assert not world.writer_calls and not world.records
    full = N.snapshot_wire(build(all=True))
    assert full["counts"] == wire["counts"] and full["all"] is True and len(full["entries"]) == 17
    assert full["omitted"] == {"finishedPrograms": 0, "idleJobs": 0, "otherSessions": 0}
    assert not world.writer_calls


def test_program_detail_and_text_are_read_free_projections_of_one_snapshot(world, monkeypatch):
    populated(world)
    snapshot = build(verbose=True, summary=False)
    assert len(world.records) == 1 and world.records[0] == ["[ap:AAAAAA]", "[ap:BBBBBB]"]
    assert snapshot.details["[ap:AAAAAA]"].conductors[0].sid == "ses_old"
    assert snapshot.details["[ap:AAAAAA]"].conductors[1].sid == "ses_current"

    def no_collection(*a, **kw):
        raise AssertionError("A projection must not collect or independently classify anything")
    for name in ("window_inventory", "program_sessions", "program_rows", "complete_rows", "program_detail", "newest_messages"):
        monkeypatch.setattr(N, name, no_collection)
    monkeypatch.setattr(S, "summarize_rows", no_collection)
    text = "\n".join(N.render_now(snapshot))
    wire = N.snapshot_wire(snapshot)
    alpha = wire["entries"][0]
    detail = alpha["detail"]
    assert [c["role"] for c in detail["conductors"]] == ["previous", "current"]
    assert detail["conductors"][0]["messages"][0]["text"] == "The previous handoff."
    assert detail["conductors"][1]["messages"][0]["text"] == "Current words."
    assert "C-002 (ses_current) idle:" in text and "Current words." in text
    assert detail["busy"][0]["sid"] == "ses_worker" and detail["busy"][0]["latestText"] == "Working on the fixture."
    single_text = "\n".join(N.program_block(snapshot.rows[0], snapshot.window, now_ms=snapshot.as_of,
                                            detail=snapshot.details["[ap:AAAAAA]"], compact=False))
    assert "Conductor -002 · ses_current · idle" in single_text and "Conductor -001 (previous) · ses_old" in single_text
    assert "The previous handoff." in single_text and detail["records"] in single_text
    assert detail["summary"]["status"] == "disabled" and "🧭" not in text
    assert not world.writer_calls


def test_text_projection_preserves_pinned_verbose_layout(world, capsys):
    """An exact old-owner fixture covers text body order, card stamps, messages, tool and command hints."""
    world.sessions = [session("ses_old", "[ap:AAAAAA]-001 · PROGRAM · Alpha", NOW - 5 * HOUR, program="[ap:AAAAAA]", conductor_n=1, kind="conductor"),
                      session("ses_current", "[ap:AAAAAA]-002 · PROGRAM · Alpha", NOW - HOUR, program="[ap:AAAAAA]", conductor_n=2, kind="conductor")]
    world.cards = {"AAAAAA": card("halted", ["Dan: choose"], "Alpha")}
    created = world.sessions[1]["time"]["created"]
    world.histories = {"ses_old": [assistant(created - 1000, "The handoff.")],
                       "ses_current": [assistant(NOW - HOUR, "Current words."), assistant(NOW - HOUR + 1, tool="bash")]}
    code = asyncio.run(N.run_now(args(json=False, program=["AAAAAA"], verbose=True, summary=False, no_workflowy=True)))
    expected = [
        "PROGRAM VIEW · [ap:AAAAAA] · 0 running · 1 need you · 0 finished · 0 Manager jobs/sessions (0 running) · 2027-01-15 03:00 ET",
        "",
        "✋ [ap:AAAAAA] Alpha · halted · C-002 idle 60m · full · 01-14→01-15 02:00 · Dan: choose",
        "📇 Purpose · 12-31 19:00 · M", "   Purpose text.",
        "📇 Result · 12-31 19:00 · C · halted", "   Result text.",
        "📇 Owed · 12-31 19:00 · C", "   - Dan: choose",
        "Conductor -002 · ses_current · idle · its newest 1 assistant messages, oldest first:",
        "   [01-15 02:00] Current words.", "   latest tool call [01-15 02:00]: bash · completed · ls",
        "Conductor -001 (previous) · ses_old · idle · its last 1 assistant messages, ending with its handoff-turn final:",
        "   [01-15 00:59] The handoff.",
    ]
    assert code == 0 and capsys.readouterr().out == "\n".join(expected) + "\n"


def test_named_any_age_multiple_input_order_and_normalized_since(world):
    populated(world)
    world.sessions.append(session("ses_ancient", "[ap:ZZZZZZ]-009 · PROGRAM · Ancient", NOW - 1000 * HOUR,
                                  program="[ap:ZZZZZZ]"))
    world.cards["ZZZZZZ"] = card("done", title="Ancient")
    result = N.snapshot_wire(build(program=["zzzzzz", "[ap:BBBBBB]", "[ap:AAAAAA]"], verbose=True, since=" 6 H ", summary=False))
    assert result["mode"] == "program" and result["since"] == "6h" and result["all"] is False
    assert [e["handle"] for e in result["entries"]] == ["[ap:ZZZZZZ]", "[ap:BBBBBB]", "[ap:AAAAAA]"]
    assert result["entries"][0]["lead"]["sid"] == "ses_ancient"
    assert result["entries"][2]["lead"]["sid"] == "ses_current"
    assert all(e["detail"] is not None for e in result["entries"])
    assert result["omitted"] == {"finishedPrograms": 0, "idleJobs": 0, "otherSessions": 0}


def test_verbose_all_expands_finished_programs_not_jobs(world):
    populated(world)
    result = N.snapshot_wire(build(verbose=True, all=True, summary=False))
    assert all(e["detail"] is not None for e in result["entries"] if e["kind"] == "program")
    assert all(e["detail"] is None for e in result["entries"] if e["kind"] != "program")


def test_jobs_helpers_managers_and_parked_bases_keep_existing_identity(world):
    populated(world)
    manager = session("ses_manager", "Manager-Session-300", NOW)
    manager["agent"] = "manager"
    world.sessions.extend([manager, session("ses_parked", "Parked fixture base", NOW, kind="warm")])
    wire = N.snapshot_wire(build(all=True))
    entries = {entry["handle"]: entry for entry in wire["entries"]}
    assert entries["ses_job"]["kind"] == "job" and entries["ses_fork"]["kind"] == "job"
    assert entries["ses_stray"]["kind"] == "session"
    assert not {"ses_manager", "ses_parked", "ses_fork_helper"} & set(entries)
    assert wire["counts"] == {"running": 1, "needs_you": 1, "finished": 12, "jobs": 3, "runningJobs": 1}


def test_since_changes_membership_not_named_age(world):
    populated(world)
    wire = N.snapshot_wire(build(since="90m"))
    assert wire["since"] == "90m" and wire["counts"]["needs_you"] == 0
    assert all(e["handle"] != "[ap:BBBBBB]" for e in wire["entries"])
    assert wire["entries"][0]["lead"]["sid"] == "ses_current"


def test_compact_records_use_owner_lines_without_expanding_detail(world):
    populated(world)
    snapshot = build(records=True)
    wire = N.snapshot_wire(snapshot)
    assert len(world.records) == 1 and len(world.records[0]) == 12
    assert all(e["detail"] is None for e in wire["entries"])
    assert f"[ap:AAAAAA] {snapshot.records['[ap:AAAAAA]']}" in wire["notes"]
    assert snapshot.records["[ap:AAAAAA]"] in "\n".join(N.render_now(snapshot))
    assert not world.writer_calls


def test_backend_status_failure_preserves_observed_claude_busy(world):
    """Behavioral old-byte cut: OpenCode failure must not erase an observed busy Claude program."""
    s = session(CC_FIXTURE, "[ap:AAAAAA]-001 · PROGRAM · Alpha", NOW - HOUR, program="[ap:AAAAAA]")
    window = N.Window([s], {s["id"]: "busy"}, False, ["OpenCode states UNKNOWN"], "database", [s],
                      room=live(CC_FIXTURE))
    rows = N.program_rows(window, cards=Cards({"AAAAAA": card("done")}), now_ms=NOW)
    assert rows[0].group == "running", "Observed Claude busy activity was incorrectly classified as finished"
    assert len(rows[0].busy) == 1


def test_missing_status_is_not_reported_as_idle(world, capsys):
    """Behavioral old-byte cut through production text routing, not a missing-API or parse failure."""
    world.sessions = [session("ses_halted", "[ap:AAAAAA]-001 · PROGRAM · Alpha", NOW - HOUR, program="[ap:AAAAAA]", conductor_n=1, kind="conductor")]
    world.cards = {"AAAAAA": card("halted")}
    world.status_ok = False
    code = asyncio.run(N.run_now(args(json=False, summary=False)))
    output = capsys.readouterr().out
    row = next(line for line in output.splitlines() if line.startswith("✋"))   # Needs you (U03: ⏸ is paused only)
    assert "UNKNOWN" in row and " idle " not in row, "Unavailable status was falsely printed as known idle"
    assert code == 2


@pytest.mark.parametrize("missing", ["opencode", "claude", "both", "inventory", "busy row", "all age"])
def test_missing_sources_return_useful_qualified_partial_json(world, monkeypatch, missing):
    populated(world)
    if missing in ("opencode", "both"):
        world.status_ok = False
    if missing in ("claude", "both"):
        world.claude_ok = False
    if missing == "inventory":
        world.claude = [session(CC_FIXTURE, "[ap:BBBBBB]-001 · PROGRAM · Beta", NOW - HOUR)]
        monkeypatch.setattr(N, "db_sessions", lambda *a: None)
    if missing == "busy row":
        world.status["ses_unreadable"] = "busy"
    if missing == "all age":
        db = N.db_sessions
        monkeypatch.setattr(N, "db_sessions", lambda where, params: db(where, params) if where.startswith("time_updated") else None)
    wire = N.snapshot_wire(build(all=True))
    assert wire["status"] == "partial" and wire["entries"] and wire["error"]
    assert any("UNKNOWN" in note for note in wire["notes"])
    source = "claude" if missing == "claude" else "opencode"
    assert wire["sourceStatus"][source] == "unavailable"
    if missing in ("inventory", "all age"):
        # Optional native metadata is unread, but the canonical Room feed is still readable: its known liveness
        # survives, and the failure remains a sourceStatus/partial-metadata qualification, never an idle rewrite.
        if missing == "all age":
            assert any("older sessions UNKNOWN" in note for note in wire["notes"])
        leads = {e["lead"]["sid"]: e["lead"]["status"] for e in wire["entries"] if e["lead"]}
        assert leads["ses_current"] == "idle" and leads["ses_job"] == "busy"
    else:
        # A canonical liveness outage (the fixture Room feed is unread for that source): its leads are UNKNOWN (None).
        assert all(e["lead"]["status"] is None for e in wire["entries"] if e["lead"] and
                   ("claude" if e["lead"]["sid"].startswith("cc-") else "opencode") == source)


def test_no_usable_observation_is_error_not_successful_empty_list(world, monkeypatch):
    world.status_ok = world.claude_ok = world.agy_ok = False
    monkeypatch.setattr(N, "db_sessions", lambda *a: None)
    wire = N.snapshot_wire(build())
    assert wire["status"] == "error" and wire["entries"] == [] and wire["error"]


def test_unavailable_antigravity_reports_antigravity_not_claude_in_reach_note(world):
    populated(world)
    world.agy_ok = False
    wire = N.snapshot_wire(build(all=True))
    assert wire["status"] == "partial" and wire["sourceStatus"] == {"opencode": "ok", "claude": "ok", "antigravity": "unavailable"}
    assert "agent counts are lower bounds (≥): Antigravity sessions unavailable" in wire["notes"]
    assert not any("Claude sessions unavailable" in n for n in wire["notes"])


def test_unavailable_liveness_is_not_evidence_of_stuck_or_idle(world):
    """Unreadable OpenCode liveness reads UNKNOWN, never a made-up idle or stuck."""
    world.sessions = [session("ses_fixture", "[ap:AAAAAA]-001 · PROGRAM · Alpha", NOW - HOUR, program="[ap:AAAAAA]", conductor_n=1, kind="conductor")]
    world.cards = {"AAAAAA": card()}
    world.status_ok = False
    wire = N.snapshot_wire(build())
    assert wire["status"] == "partial" and wire["entries"][0]["lead"]["status"] is None
    assert wire["entries"][0]["reason"] == "no result yet", "Unknown liveness must not assert a stuck program"


@pytest.mark.parametrize("hours_old", [0.5, 60])
def test_idle_opencode_own_shell_is_bg_wait_in_compact_json_and_verbose_not_stuck(world, monkeypatch, hours_old):
    """Even a Conductor older than the window joins from its own shell, without rereading it for any projection."""
    import oc_client
    world.sessions = [session("ses_wait", "[ap:AAAAAA]-189 · PROGRAM · Alpha", NOW - hours_old * HOUR, program="[ap:AAAAAA]", conductor_n=189, kind="conductor")]
    world.cards = {"AAAAAA": card("running")}
    world.shells = {"ses_wait": [{"id": "sh_wait"}]}
    reads = []
    monkeypatch.setattr(oc_client, "oc_running_shells", lambda: reads.append("shells") or {"ses_wait": [{"id": "sh_wait"}]})
    snapshot = build(verbose=True, summary=False)
    wire = N.snapshot_wire(snapshot)
    row = wire["entries"][0]
    assert wire["status"] == "ok" and wire["counts"]["running"] == 1 and wire["counts"]["needs_you"] == 0
    assert row["lead"]["status"] == "bg-wait" and row["group"] == "running" and row["reason"] != "stuck"
    assert row["busyCount"] == 1 and row["detail"]["conductors"][-1]["status"] == "bg-wait"
    text = "\n".join(N.render_now(snapshot))
    single_text = "\n".join(N.program_block(snapshot.rows[0], snapshot.window, now_ms=snapshot.as_of,
                                            detail=snapshot.details["[ap:AAAAAA]"], compact=False))
    assert "C-189 bg-wait" in text and "Conductor -189 · ses_wait · bg-wait" in single_text
    assert reads == ["shells"]


def test_opencode_own_shell_never_overwrites_busy_or_changes_claude_background_wait(world):
    world.sessions = [session("ses_busy", "[ap:AAAAAA]-001 · PROGRAM · Alpha", NOW - HOUR, program="[ap:AAAAAA]", conductor_n=1, kind="conductor")]
    world.status = {"ses_busy": "busy"}
    world.shells = {"ses_busy": [{"id": "sh_busy"}]}
    world.claude = [session(CC_WAIT, "[ap:BBBBBB]-001 · PROGRAM · Beta", NOW - HOUR, program="[ap:BBBBBB]", conductor_n=1, kind="conductor")]
    world.claude_status = {CC_WAIT: "bg-wait"}
    world.cards = {"AAAAAA": card(), "BBBBBB": card()}
    wire = N.snapshot_wire(build())
    assert {row["lead"]["sid"]: row["lead"]["status"] for row in wire["entries"]} == {
        "ses_busy": "busy", CC_WAIT: "bg-wait"}
    assert wire["counts"]["running"] == 2


def test_unreadable_shell_registry_is_unknown_coverage_and_keeps_known_room_status(world, monkeypatch):
    import oc_client
    world.sessions = [session("ses_wait", "[ap:AAAAAA]-189 · PROGRAM · Alpha", NOW, program="[ap:AAAAAA]", conductor_n=189, kind="conductor")]
    world.cards = {"AAAAAA": card("running")}

    def unavailable():
        raise TimeoutError("fixture shell registry timeout")
    monkeypatch.setattr(oc_client, "oc_running_shells", unavailable)
    snapshot = build(verbose=True, summary=False)
    wire = N.snapshot_wire(snapshot)
    row = wire["entries"][0]
    assert wire["status"] == "partial" and wire["sourceStatus"]["opencode"] == "unavailable"
    # The shell registry is optional native metadata: the canonical Room card's idle status stays known and must
    # survive, while the missing waits remain a coverage note (never bg-wait, idle-by-default or stuck).
    assert row["lead"]["status"] == "idle" and row["group"] == "running"
    assert row["busyCount"] == 0 and row["reason"] != "stuck"
    assert row["detail"]["conductors"][-1]["status"] == "idle"
    text = "\n".join(N.render_now(snapshot))
    assert "shell registry unreadable" in text and "background waits UNKNOWN" in text
    assert "C-189 idle" in text and "bg-wait" not in text and "stuck" not in text


def test_missing_history_is_per_conductor_data_and_retains_card(world):
    populated(world)
    world.histories["ses_current"] = RuntimeError("Fixture history missing")
    wire = N.snapshot_wire(build(program=["AAAAAA"], verbose=True, summary=False))
    assert wire["status"] == "partial" and wire["sourceStatus"] == {"opencode": "ok", "claude": "ok", "antigravity": "ok"}
    entry = wire["entries"][0]
    assert entry["card"]["purpose"]["text"] == "Purpose text."
    current = entry["detail"]["conductors"][-1]
    assert current["error"] == "Fixture history missing" and current["messages"] == []


def test_card_clocks_and_stale_result_wording_survive_resume(world):
    populated(world)
    world.cards["AAAAAA"]["resumed_at"] = 3.25
    world.cards["AAAAAA"]["purpose"]["at"] = 0
    snapshot = build(program=["AAAAAA"], verbose=True, summary=False)
    c = N.snapshot_wire(snapshot)["entries"][0]["card"]
    assert c["purpose"]["at"] is None and c["result"]["at"] == 2000 and c["resumedAt"] == 3250
    assert c["result"]["text"] == "Result text." and c["result"]["by"] == "C"
    assert "this Result is older than the resume" in "\n".join(N.render_now(snapshot))


def test_card_progress_wire_is_additive_and_uses_wire_time(world):
    populated(world)
    assert N.snapshot_wire(build(program=["AAAAAA"], verbose=True, summary=False))["entries"][0]["card"]["progress"] is None
    world.cards["AAAAAA"]["progress"] = {"text": "~40% · Leg 3 of 5", "at": 4.125, "by": "Conductor -001"}
    wire = N.snapshot_wire(build(program=["AAAAAA"], verbose=True, summary=False))
    assert wire["entries"][0]["card"]["progress"] == {
        "text": "~40% · Leg 3 of 5", "at": 4125, "by": "Conductor -001"}


def test_existing_crop_tool_wakes_and_busy_selection_are_shared(world):
    populated(world)
    created = world.sessions[1]["time"]["created"]
    world.histories["ses_current"] = [assistant(NOW - HOUR, "x" * 1200), assistant(NOW - HOUR + 1, tool="bash")]
    world.histories["ses_old"] = [assistant(created - 1000, "p" * 2000),
                                  {"type": "user", "time": {"created": created + 1000}, "content": "Wake"},
                                  assistant(created + 2000, "Later wake text")]
    for i in range(10):
        sid = f"ses_extra{i}"
        world.sessions.append(session(sid, f"[ap:AAAAAA]-002 ▸ worker {i}", NOW - i * 1000, parent="ses_current", program="[ap:AAAAAA]"))
        world.status[sid] = "busy"
        world.histories[sid] = [assistant(NOW, f"Worker {i}\nSecond line")]
    snapshot = build(program=["AAAAAA"], verbose=True, summary=False)
    detail = N.snapshot_wire(snapshot)["entries"][0]["detail"]
    previous, current = detail["conductors"]
    assert previous["wakeTexts"] == 1 and previous["messages"][0]["cropped"] is True
    assert current["messages"][0]["cropped"] is True and current["messages"][0]["text"] == N.crop("x" * 1200, *N.TEXT_CROP)
    assert previous["messages"][0]["text"] == N.crop("p" * 2000, *N.FINAL_CROP)
    assert current["latestTool"] == {"at": NOW - HOUR + 1, "text": "bash · completed · ls"}
    assert [s["sid"] for s in detail["busy"]] == [f"ses_extra{i}" for i in range(N.WORKER_LINES)]
    assert detail["omittedBusy"] == 3 and all(s["latestText"].startswith("Worker ") for s in detail["busy"])
    text = "\n".join(N.render_now(snapshot))
    assert "+1 later wake-up texts" in text and "+3 more busy · --all" in text
    assert current["messages"][0]["text"] in text.replace("\n      ", "\n")


def test_json_stdout_is_one_object_without_progress_relay_or_wake_pollution(world, monkeypatch, capsys):
    populated(world)

    def mark(rows):
        print("Fixture provider diagnostic, not JSON")
        rows[0].markers = ["Fixture relay marker"]
        return None
    monkeypatch.setattr(N, "mark_relays", mark)
    with pytest.raises(SystemExit) as raised:
        V.main(["--json"])
    out = capsys.readouterr()
    wire = json.loads(out.out)
    assert raised.value.code == 0 and out.out.count("\n") == 1 and wire["entries"][0]["markers"] == ["Fixture relay marker"]
    assert "Fixture provider diagnostic" in out.err and "wake" not in out.out.lower()
    assert not world.writer_calls


def test_json_core_exception_has_one_error_envelope(world, monkeypatch, capsys):
    monkeypatch.setattr(N, "window_inventory", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("Fixture core unavailable")))
    assert asyncio.run(N.run_now(args())) == 2
    wire = json.loads(capsys.readouterr().out)
    assert wire["status"] == "error" and wire["entries"] == [] and "Fixture core unavailable" in wire["error"]


@pytest.mark.parametrize("argv", [["--json", "AAAAAA"], ["--json", "--running", "--records"], ["--json", "--recent", "0"],
                                  ["--json", "--r", "2"], ["--json", "--sid", "ses_fixture"], ["--json", "--title", "Fixture"],
                                  ["--json", "--verify-programs"], ["--json", "--detail"], ["--json", "--modal", "all"],
                                  ["--json", "--since", "soon"], ["--json", "--records", "--no-workflowy"]])
def test_invalid_json_arguments_keep_argparse_stderr_and_exit_two(world, argv, capsys):
    with pytest.raises(SystemExit) as raised:
        V.main(argv)
    output = capsys.readouterr()
    assert raised.value.code == 2 and output.out == "" and "error:" in output.err
    assert not world.reads and not world.writer_calls


def test_json_named_production_route_uses_shared_builder_not_classic_or_modal(world, monkeypatch, capsys):
    populated(world)

    async def not_classic(*a, **kw):
        raise AssertionError("Machine requests cannot enter the classic/modal route")
    monkeypatch.setattr(V, "run", not_classic)
    with pytest.raises(SystemExit) as raised:
        V.main(["--json", "-v", "BBBBBB", "AAAAAA", "--no-summary"])
    assert raised.value.code == 0
    assert [e["handle"] for e in json.loads(capsys.readouterr().out)["entries"]] == ["[ap:BBBBBB]", "[ap:AAAAAA]"]


def test_summary_snapshot_age_and_messages_do_not_rewrite_cached_account(world, monkeypatch):
    populated(world)
    first = N.snapshot_wire(build(program=["AAAAAA"], verbose=True))
    s1 = first["entries"][0]["detail"]["summary"]
    monkeypatch.setattr(N.time, "time", lambda: NOW / 1000 + 600)
    again = N.snapshot_wire(build(program=["AAAAAA"], verbose=True))
    s2 = again["entries"][0]["detail"]["summary"]
    assert first["asOf"] == NOW and again["asOf"] == NOW + 600_000
    assert s1["at"] == s2["at"] == NOW and not s1["cached"] and s2["cached"]
    assert s2["model"] == "claude-opus-5-5" and s2["effort"] == "high" and s2["seconds"] == 3.2
    assert s2["usage"] == {"input_tokens": 10, "output_tokens": 5} and len(world.writer_calls) == 1
    world.histories["ses_current"].append(assistant(NOW + 1000, "A changed current context."))
    changed = N.snapshot_wire(build(program=["AAAAAA"], verbose=True))["entries"][0]["detail"]["summary"]
    assert len(world.writer_calls) == 1 and changed["cached"] and changed["at"] == NOW
    assert all(call[-1] == S.CALL_SECONDS == 180 for call in world.writer_calls)


@pytest.mark.parametrize("machine", [False, True])
@pytest.mark.parametrize("source", ["inline", "file", "stdin"])
def test_a_question_is_a_tool_question_at_the_default_size_without_changing_v1(world, capsys, monkeypatch, tmp_path,
                                                                             machine, source):
    """[ap:UZA2ED] §4, one boom, look or ask: `-v --hint` (or --hint-file) without --tools answers in tool mode at the
    default size, --json -v included (the App's future question box needs only `hint`); the sealed writer never
    sees a question, and the frozen v1 envelope is unchanged."""
    populated(world)
    hint = "Why did unit 3 change its approach?"
    if source == "inline":
        focus = ["--hint", hint]
    elif source == "file":
        path = tmp_path / "long hint.txt"
        path.write_text(hint + "\n\n", encoding="utf-8")
        focus = ["--hint-file", str(path)]
    else:
        monkeypatch.setattr(sys, "stdin", io.StringIO(hint + "\n\n"))
        focus = ["--hint-file", "-"]
    argv = (["--json"] if machine else []) + ["-v", "AAAAAA", *focus]
    with pytest.raises(SystemExit) as raised:
        V.main(argv)
    output = capsys.readouterr()
    assert raised.value.code == 0 and not world.writer_calls
    assert [(x[0], x[1], x[2]) for x in world.observations] == [("[ap:AAAAAA]", hint, "tools")]
    assert world.tool_observations[0]["tools"] == C.tool_numbers(None) == C.tool_numbers("large")
    assert {name: world.tool_observations[0][name] for name in TOOL_DEFAULTS} == TOOL_DEFAULTS
    assert '## Dan\'s summary focus (JSON string)\n"Why did unit 3 change its approach?"' in world.tool_prompts[0]
    if machine:
        wire = json.loads(output.out)
        assert wire["schemaVersion"] == 1 and output.out.count("\n") == 1
        for entry in wire["entries"]:
            if entry["detail"]:
                assert {"status", "text", "at", "cached", "model", "effort", "seconds", "usage", "error"} <= set(entry["detail"]["summary"])
                assert entry["detail"]["summary"]["status"] == "ready"
    else:
        assert "FOR: Fixture tool answer." in output.out


def test_a_question_without_tools_takes_its_overrides_and_the_standing_account_keeps_the_sealed_writer(world, capsys):
    populated(world)
    code, _err, seen, _wire = tool_view(world, capsys, "-v", "AAAAAA", "--hint", TOOL_Q, "--answer-agent",
                                        "quick-opus55-max", "--check-model", "claude-haiku-5-5:max")
    assert code == 0 and seen["tools"] == C.tool_numbers(None) and not world.writer_calls
    assert (seen["answer_agent"], seen["check_model"]) == ("quick-opus55-max", "claude-haiku-5-5:max")
    # With no question, -v is the standing account on the sealed writer, exactly as before.
    code, _err, seen, wire = tool_view(world, capsys, "-v", "AAAAAA", "--summary-model", "claude-opus-5-5:medium")
    assert code == 0 and seen is None and world.observations[-1][1:3] == (None, "summary")
    assert [(call[2], call[3]) for call in world.writer_calls] == [("claude-opus-5-5", "medium")]
    assert world.writer_calls[0][0] == S.SYSTEM and wire["entries"][0]["detail"]["summary"]["effort"] == "medium"


@pytest.mark.parametrize("source", ["file", "stdin"])
@pytest.mark.parametrize("text,expected", [
    ('Focus on 📇 Owed.\nNow: what changed?\n\n', 'Focus on 📇 Owed.\nNow: what changed?'),
    (" \t\nKeep trailing spaces \t \n\n", " \t\nKeep trailing spaces \t "),
    ("one\r\ntwo\r\n", "one\ntwo"),  # one normalization: CR line endings become LF
    ("one\rtwo\r", "one\ntwo"),
    ("Question\u2028Now: focus\u2029\n", "Question\u2028Now: focus\u2029"),
    ("", ""),
    (" \t\n\n", " \t"),
])
def test_file_and_stdin_hints_reuse_the_inline_prompt_and_cache(world, capsys, monkeypatch, tmp_path,
                                                              source, text, expected):
    populated(world)
    path = tmp_path / "hint with spaces.txt"
    path.write_bytes(text.encode("utf-8"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    summaries = []
    for focus in (["--hint", expected], ["--hint-file", "-" if source == "stdin" else str(path)]):
        with pytest.raises(SystemExit) as raised:
            V.main(["--json", "-v", "AAAAAA", *focus])
        assert raised.value.code == 0
        summaries.append(json.loads(capsys.readouterr().out)["entries"][0]["detail"]["summary"])
    first, cached = summaries
    assert not first["cached"] and cached == {**first, "cached": True}
    assert len(world.completed_accounts) == 1
    if expected.strip():  # a question: one tool question, whichever way its words arrived; never the sealed writer
        assert not world.writer_calls and len(world.tool_prompts) == 1
        assert {x[2] for x in world.observations} == {"tools"}
        prompt = world.tool_prompts[0]
        assert json.loads(prompt.rsplit("\n\n## Dan's summary focus (JSON string)\n", 1)[1]) == expected
    else:  # blank is no question: the standing account, on the sealed writer
        assert len(world.writer_calls) == 1 and not world.tool_prompts
        system, prompt, *_ = world.writer_calls[0]
        assert system == S.SYSTEM and "## Dan's summary focus" not in prompt


@pytest.mark.parametrize("options", [[], ["-v", "--no-summary"]])
def test_file_hint_does_not_enable_a_summary_or_change_other_output(world, capsys, tmp_path, options):
    populated(world)
    path = tmp_path / "hint.txt"
    path.write_text("What does Dan owe?\n", encoding="utf-8")
    outputs = []
    for focus in ([], ["--hint-file", str(path)]):
        with pytest.raises(SystemExit) as raised:
            V.main(["--json", *options, *focus])
        assert raised.value.code == 0
        outputs.append(capsys.readouterr().out)
    assert outputs[0] == outputs[1] and not world.writer_calls


@pytest.mark.parametrize("inline", ["Question", ""])
@pytest.mark.parametrize("file_first", [False, True])
def test_hint_sources_are_mutually_exclusive_usage_errors(world, capsys, monkeypatch, inline, file_first):
    # The shared argparse file type reads its source during parsing. Supply valid
    # input so this test isolates the same exclusivity check in either order.
    monkeypatch.setattr(sys, "stdin", io.StringIO("Question\n"))
    focus = [["--hint", inline], ["--hint-file", "-"]]
    if file_first:
        focus.reverse()
    with pytest.raises(SystemExit) as raised:
        V.main(["-v", *focus[0], *focus[1]])
    output = capsys.readouterr()
    assert raised.value.code == 2 and not output.out
    assert "not allowed with argument" in output.err and "--hint-file" in output.err
    assert not world.reads and not world.writer_calls


@pytest.mark.parametrize("failure", ["missing", "directory", "permission", "utf8"])
def test_unreadable_hint_file_has_one_path_error_and_exit_two(world, monkeypatch, capsys, tmp_path, failure):
    path = tmp_path / "unreadable hint.txt"
    if failure == "directory":
        path.mkdir()
    elif failure == "permission":
        def denied(*args, **kwargs):
            raise PermissionError("permission denied")
        monkeypatch.setattr(__import__("pathlib").Path, "read_text", denied)
    elif failure == "utf8":
        path.write_bytes(b"\xff")
    with pytest.raises(SystemExit) as raised:
        V.main(["-v", "--hint-file", str(path)])
    output = capsys.readouterr()
    assert raised.value.code == 2 and not output.out and len(output.err.splitlines()) == 1
    assert "error: --hint-file" in output.err and str(path) in output.err and "Traceback" not in output.err
    assert not world.reads and not world.writer_calls


@pytest.mark.parametrize("options", [["AAAAAA"], ["--running"], ["--recent", "1"], ["--sid", "ses_fixture"],
                                    ["--title", "Fixture"], ["--json", "AAAAAA"], ["-v", "--detail"]])
def test_file_hint_keeps_the_inline_flag_incompatibilities(world, capsys, tmp_path, options):
    path = tmp_path / "hint.txt"
    path.write_text("Question\n", encoding="utf-8")
    for focus in (["--hint", "Question"], ["--hint-file", str(path)]):
        with pytest.raises(SystemExit) as raised:
            V.main([*options, *focus])
        output = capsys.readouterr()
        assert raised.value.code == 2 and not output.out and "error:" in output.err
    assert not world.reads and not world.writer_calls


@pytest.mark.parametrize("text,expected", [("\n\n", ""), (" \t\n", " \t")])
def test_empty_file_hint_matches_inline_classic_compatibility(monkeypatch, capsys, tmp_path, text, expected):
    calls = []

    async def classic(args):
        calls.append(args.hint)
        return 0
    monkeypatch.setattr(V, "run", classic)
    path = tmp_path / "hint.txt"
    path.write_text(text, encoding="utf-8")
    for focus in (["--hint", expected], ["--hint-file", str(path)]):
        with pytest.raises(SystemExit) as raised:
            V.main(["AAAAAA", *focus])
        assert raised.value.code == (2 if expected else 0)
        capsys.readouterr()
    assert calls == ([] if expected else ["", ""])


@pytest.mark.parametrize("options", [{}, {"verbose": True, "summary": False}])
def test_hint_does_not_enable_a_summary_or_change_non_summary_outputs(world, options):
    populated(world)
    ordinary = build(**options)
    focused = build(**options, hint="What needs my decision?")
    assert N.snapshot_wire(ordinary) == N.snapshot_wire(focused)
    assert N.render_now(ordinary) == N.render_now(focused) and not world.writer_calls


def test_hinted_json_and_plain_json_reuse_only_their_own_summaries(world):
    populated(world)
    options = dict(program=["AAAAAA"], verbose=True)
    original = build(**options)
    hinted = build(**options, hint="Question A")
    changed_hint = build(**options, hint="Question B")
    assert len(world.writer_calls) == 1 and len(world.tool_prompts) == 2  # the standing account; two tool questions
    for extra in ({}, {"hint": "Question A"}, {"hint": "Question B"}):
        result = N.snapshot_wire(build(**options, **extra))["entries"][0]["detail"]["summary"]
        assert result["cached"] and result["at"] == NOW
    assert len(world.writer_calls) == 1 and len(world.tool_prompts) == 2
    assert original.details["[ap:AAAAAA]"].summary["cached"] is False
    assert hinted.details["[ap:AAAAAA]"].summary["cached"] is False
    assert changed_hint.details["[ap:AAAAAA]"].summary["cached"] is False


def test_summary_wire_retains_actual_writer_model_effort(world, monkeypatch):
    calls = []

    def write(system, prompt, model, effort, **kw):
        calls.append((model, effort))
        return {"text": "FOR: Fixture.\nSTATUS:\n- Waiting.", "model": "fixture-writer-model", "effort": "high",
                "seconds": 4.5, "usage": {"cache_read_input_tokens": 42}}
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=write))
    first = S.summarize_one("Now: first\nStable context", "claude-opus-5-5", "medium")
    cached = S.summarize_one("Now: later\nStable context", "claude-opus-5-5", "medium")
    S.summarize_one("Now: later\nStable context", "claude-opus-5-5", "high")
    S.summarize_one("Now: later\nStable context", "claude-sonnet-5-5", "medium")
    wire = S.summary_wire(cached)
    assert len(calls) == 4 and first["at"] == cached["at"] and cached["cached"] is False
    assert wire["model"] == "fixture-writer-model" and wire["effort"] == "high" and wire["at"] == NOW
    assert wire["seconds"] == 4.5 and wire["usage"] == {"cache_read_input_tokens": 42}


def test_summary_note_probe_warning_survives_machine_projection(world, monkeypatch):
    populated(world)
    warning = "Fixture summary notes unavailable; using card and messages"
    world.summary_notes = [warning]
    snapshot = build(program=["AAAAAA"], verbose=True)
    assert warning in N.snapshot_wire(snapshot)["notes"]
    assert "(" + warning + ")" in "\n".join(N.render_now(snapshot))


def test_frozen_v1_field_sets_are_exact_and_no_rendered_blocks_are_data(world):
    populated(world)
    wire = N.snapshot_wire(build(program=["AAAAAA"], verbose=True, summary=False))
    assert set(wire) == {"schemaVersion", "mode", "asOf", "since", "all", "status", "sourceStatus", "notes", "counts",
                         "omitted", "starredBeyond", "entries", "error"}
    entry = wire["entries"][0]
    assert set(entry) == {"kind", "handle", "title", "group", "reason", "updatedAt", "sealed", "owed", "markers", "busyCount",
                          "agentCount", "programKind", "firstAt", "lastAt", "firstAtEt", "lastAtEt", "lead", "card", "detail"}
    assert set(entry["detail"]) == {"records", "conductors", "busy", "omittedBusy", "summary"}
    assert set(entry["detail"]["conductors"][0]) == {"sid", "number", "role", "status", "messages", "latestTool", "wakeTexts", "error"}
    assert set(entry["detail"]["summary"]) == {"status", "text", "at", "cached", "model", "effort", "seconds", "usage", "error"}
    assert json.loads(json.dumps(wire, ensure_ascii=False)) == wire


@pytest.mark.parametrize("state", ["disabled", "skipped", "unavailable", "context unavailable"])
def test_nonready_summary_is_explicit_without_destroying_usable_core(world, monkeypatch, state):
    populated(world)
    options = {"summary": state != "disabled"}
    if state == "skipped":
        world.summary_status = "skipped"
    if state == "unavailable":
        world.summary_status = "unavailable"
    if state == "context unavailable":
        world.summary_status = "unavailable"
    wire = N.snapshot_wire(build(program=["AAAAAA"], verbose=True, **options))
    summary = wire["entries"][0]["detail"]["summary"]
    assert wire["status"] == "ok" and wire["error"] is None and wire["entries"][0]["card"]
    assert summary["status"] == ("unavailable" if state == "context unavailable" else state)
    assert summary["text"] is None and summary["at"] is None and summary["cached"] is False
    assert summary["model"] == "claude-opus-5-5" and summary["effort"] == "high"
    assert (summary["error"] is not None) == (state != "disabled") and not world.writer_calls


def test_empty_writer_answer_is_unavailable_not_blank_success(world, monkeypatch):
    """Behavioral old-byte cut: empty model output must carry a failure, not an empty ready/cache entry."""
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=lambda *a, **kw: {"text": "  ", "seconds": 1, "usage": {}}))
    result = S.summarize_one("Fixture prompt", "claude-opus-5-5", "medium")
    assert result.get("error"), "An empty writer answer was incorrectly accepted as successful summary data"
    assert not world.completed_accounts


def test_help_advertises_the_summary_default(capsys):
    with pytest.raises(SystemExit) as raised:
        V.main(["--help"])
    output = capsys.readouterr()
    assert raised.value.code == 0 and S.DEFAULT_MODEL == "claude-opus-5-5:high"
    assert S.DEFAULT_MODEL in output.out and not output.err
    assert "--hint-file PATH" in output.out and "UTF-8" in output.out and "stdin" in output.out
    words = " ".join(output.out.split()).replace("quick- ", "quick-").replace("claude- ", "claude-")  # argparse wraps at -
    assert "--research-agent" in output.out and "boom_gatherers" in words and "quick-grok47sub-xhigh" in words
    assert not re.search(r"--research(?!-agent)", output.out)  # [ap:GMOCN3] §12: --research is gone
    assert "--tools [SIZE]" in output.out and "small (60K), medium (150K), large (250K, default)" in words
    for flag in ("--answer-agent AGENT", "--helper-agent AGENT", "--combiner-model MODEL[:EFFORT]",
                 "--check-model MODEL[:EFFORT]"):
        assert flag in output.out
    assert "quick-opus55-xhigh" in words and "claude-opus-5-5:xhigh" in words and "claude-haiku-5-5:xhigh" in words
    assert "--wait SECONDS" in output.out and "--wait-on RUN" in output.out
    assert "--refresh" in output.out and "1h retry wait" in words
    assert "--standalone" in output.out and "accepted and ignored" in words
    for flag in ("--asked", "--answer RUN", "--limit N", "--keep-under HANDLE"):  # B1: the boom's history
        assert flag in output.out
    # H4: concise --help names the question selector and --prompt-author, never "follow-up"; full prose lives in docs/REFERENCE.md
    assert "question selector" in words and "--prompt-author" in output.out
    assert "docs/REFERENCE.md" in output.out
    assert "follow-up" not in words and "follow- up" not in words  # argparse may wrap at the hyphen


def test_research_is_an_ordinary_argparse_error_never_a_research_agent(world, capsys):
    """[ap:GMOCN3] §12: no alias and no warning; argparse's own prefix rule would have read it as --research-agent."""
    populated(world)
    for argv in (["AAAAAA", "--research"], ["--research", "AAAAAA", "-v", "--hint", "A question"]):
        with pytest.raises(SystemExit) as raised:
            V.main(argv)
        output = capsys.readouterr()
        assert raised.value.code == 2 and "error: unrecognized arguments: --research" in output.err and not output.out
    assert not world.observations and not world.writer_calls


@pytest.mark.parametrize("argv", [["--json", "--refresh"], ["--json", "AAAAAA", "--tools", "--no-summary"],
                                  ["--json", "-v", "--tools", "--no-summary"]])
def test_refresh_compact_and_disabled_tools_start_no_hidden_account_work(world, capsys, argv):
    populated(world)  # --no-summary wins over --tools: nothing runs, and nothing is refused
    with pytest.raises(SystemExit) as raised:
        V.main(argv)
    json.loads(capsys.readouterr().out)
    assert raised.value.code == 0 and not world.observations and not world.writer_calls


@pytest.mark.parametrize("argv", [["--tools", "--running"], ["--tools", "--sid", "ses_old"],
                                  ["AAAAAA", "--tools", "--hint", "Q", "--running"],
                                  ["--refresh", "--recent", "1"], ["--refresh", "AAAAAA"],
                                  ["--prompt-author", "AAAAAA"], ["--keep-under", "[ap:SOCKET]", "AAAAAA"]])
def test_new_summary_options_do_not_extend_classic_selectors(world, capsys, argv):
    with pytest.raises(SystemExit) as raised:
        V.main(argv)
    output = capsys.readouterr()
    assert raised.value.code == 2 and output.err and not output.out
    assert not world.observations and not world.writer_calls


def test_cold_pending_and_common_update_are_additive_one_object_with_no_json_wait_ap(world, monkeypatch, capsys):
    populated(world)
    def pending(*a, **kw):
        return {**S.summary_result("skipped", model="claude-opus-5-5", effort="high", error="First account is being prepared"),
                "mode": "summary", "_json": True, "cache": {"focusMatched": None, "displayed": None},
                "live": {"asOf": NOW / 1000, "since": NOW / 1000 - 3600, "text": "Recent native words", "messages": []},
                "update": {"runId": "a" * 32, "mode": "summary", "kind": "full", "state": "gathering", "startedAt": NOW / 1000,
                           "markers": ["[ap:TEXTWT]"]}}
    monkeypatch.setattr(R, "observe", pending)
    with pytest.raises(SystemExit) as raised:
        V.main(["--json", "-v", "AAAAAA"])
    output = capsys.readouterr()
    wire = json.loads(output.out)
    summary = wire["entries"][0]["detail"]["summary"]
    assert raised.value.code == 0 and output.out.count("\n") == 1
    assert wire["status"] == "ok" and summary["status"] == "skipped" and summary["text"] is None
    assert summary["update"]["state"] == "gathering" and summary["update"]["result"] is None and summary["update"]["doorbell"] is None
    assert summary["live"]["text"] == "Recent native words" and summary["at"] is None


def test_default_high_does_not_reuse_medium_and_explicit_override_still_wins(world):
    populated(world)
    options = dict(program=["AAAAAA"], verbose=True)
    medium = build(**options, summary_model="claude-opus-5-5:medium")
    high = build(**options)
    assert len(world.writer_calls) == 2
    assert medium.details["[ap:AAAAAA]"].summary["effort"] == "medium"
    assert high.details["[ap:AAAAAA]"].summary["effort"] == "high"
    assert build(**options).details["[ap:AAAAAA]"].summary["cached"]
    assert build(**options, summary_model="claude-opus-5-5:medium").details["[ap:AAAAAA]"].summary["cached"]
    assert len(world.writer_calls) == 2


def test_starred_beyond_order_is_preserved_and_not_promoted_into_entries(world):
    import oc_pins
    world.cards = {"OLDER1": card("halted"), "OLDER2": card("halted")}
    world.pins = {"program:OLDER2": {"pinned_at": 2}, "program:OLDER1": {"pinned_at": 1}}
    wire = N.snapshot_wire(build())
    assert wire["starredBeyond"] == ["[ap:OLDER1]", "[ap:OLDER2]"] and wire["entries"] == []


@pytest.mark.parametrize("value", [None, 0, -1, float("nan"), float("inf"), True])
def test_unknown_wire_clocks_are_null(world, value):
    assert N.wire_time(value) is None and N.wire_time(value, seconds=True) is None


def _pending_then_ready(calls):
    def observe(row, window, *, model, effort, hint=None, mode="summary", refresh=False, json_mode=False,
                research_agent=None, standalone=False, no_chinese=False, **tool):
        calls.append({"hint": hint, "json_mode": json_mode, "refresh": refresh, "standalone": standalone,
                      **({"no_chinese": True} if no_chinese else {}),
                      **({"mode": mode, "research_agent": research_agent, "tool": tool} if tool else {})})
        if len(calls) == 1:
            return {**S.summary_result("skipped", model=model, effort=effort,
                                       error="The first account is being prepared in the background."),
                    "update": {"runId": "run-1", "program": "program-uuid", "state": "gathering", "kind": "focus"},
                    "cache": {"focusMatched": None}}
        return {"status": "ready", "text": "FOR: The finished answer.", "at": NOW / 1000, "cached": True,
                "model": model, "effort": effort, "seconds": 1, "usage": {}, "error": None,
                "cache": {"focusMatched": True}}
    return observe


@pytest.mark.parametrize("finished", [True, False])
def test_wait_returns_the_finished_account_or_exits_2_with_one_wait_on_line(world, capsys, monkeypatch, finished):
    populated(world)
    calls, waited = [], []
    monkeypatch.setattr(R, "observe", _pending_then_ready(calls))
    monkeypatch.setattr(R, "wait_runs", lambda pending, seconds, **kw: waited.append((pending, seconds)) or
                        ([] if finished else pending))
    with pytest.raises(SystemExit) as raised:
        V.main(["-v", "AAAAAA", "--hint", "What now?", "--wait", "30"])
    out = capsys.readouterr().out
    assert waited == [([("program-uuid", "run-1")], 30)]
    assert {name: calls[0][name] for name in ("hint", "json_mode", "refresh", "standalone")} == {
        "hint": "What now?", "json_mode": True, "refresh": False, "standalone": False}  # a waiting caller needs no marker AP
    assert calls[0]["mode"] == "tools" and calls[0]["tool"]["tools"] == C.tool_numbers(None)  # a question: tool mode
    if finished:
        assert raised.value.code == 0 and len(calls) == 2 and "The finished answer." in out
        assert "--wait-on" not in out
    else:
        assert raised.value.code == 2 and len(calls) == 1
        lines = [line for line in out.splitlines() if "--wait-on run-1 --wait 30" in line]
        assert len(lines) == 1 and "never resending the question" in lines[0]


def test_wait_on_resumes_the_build_without_resending_the_question(world, capsys, monkeypatch):
    populated(world)
    calls = [None]  # the first observation already happened in the earlier call
    monkeypatch.setattr(R, "observe", _pending_then_ready(calls))
    monkeypatch.setattr(R, "find_run", lambda run_id, **kw: {"runId": run_id, "program": "program-uuid",
                                                            "target": "AAAAAA", "hint": "What now?"})
    monkeypatch.setattr(R, "wait_runs", lambda pending, seconds, **kw: [])
    with pytest.raises(SystemExit) as raised:
        V.main(["--wait-on", "run-1"])
    # A sealed question's receipt from before (no tool numbers): its second look asks the words in tool mode.
    assert raised.value.code == 0 and calls[1]["hint"] == "What now?" and calls[1]["mode"] == "tools"
    assert "The finished answer." in capsys.readouterr().out
    with pytest.raises(SystemExit):
        V.main(["--wait-on", "run-1", "AAAAAA"])
    assert "give no program, question or --refresh" in capsys.readouterr().err


def test_standalone_is_accepted_and_ignored_and_wait_on_restores_a_legacy_receipt_s_mark(world, capsys, monkeypatch):
    """B1 ([ap:NO3P6I] §1.1): --standalone is accepted, noted in one line and ignored (never refused); a legacy
    standalone receipt still keeps its key on --wait-on's second look."""
    populated(world)
    calls = []
    monkeypatch.setattr(R, "observe", _pending_then_ready(calls))
    monkeypatch.setattr(R, "wait_runs", lambda pending, seconds, **kw: [])
    with pytest.raises(SystemExit) as raised:
        V.main(["-v", "AAAAAA", "--standalone", "--hint", "An agent's question", "--wait", "30"])
    assert raised.value.code == 0 and [call["standalone"] for call in calls] == [False, False]
    assert capsys.readouterr().err.count(
        "--standalone is ignored: every question joins the program's shared history.") == 1
    classic = []

    async def named_view(args):  # the classic named view, faked: no live OpenCode server is reached
        classic.append((list(args.program), args.standalone))
        return 0
    monkeypatch.setattr(V, "run", named_view)
    with pytest.raises(SystemExit) as raised:
        V.main(["--standalone", "AAAAAA"])  # with a classic selector too: accepted, ignored, never refused
    assert raised.value.code == 0 and "--standalone is ignored" in capsys.readouterr().err
    assert classic == [(["AAAAAA"], False)]
    calls[:] = [None]
    monkeypatch.setattr(R, "find_run", lambda run_id, **kw: {"runId": run_id, "program": "program-uuid", "target": "AAAAAA",
                                                            "hint": "An agent's question", "standalone": True})
    with pytest.raises(SystemExit) as raised:
        V.main(["--wait-on", "run-1"])
    assert raised.value.code == 0 and calls[1]["standalone"] is True
    capsys.readouterr()


def test_prompt_author_reaches_observe_and_wait_on_restores_it_from_the_receipt(world, capsys, monkeypatch):
    """K2: --prompt-author rides to observe only when set (every other call is as it was), and a --wait-on takes it
    from the receipt, so the second look is still the author's and claims nothing for Dan; an old receipt has none."""
    populated(world)
    calls = []
    monkeypatch.setattr(R, "observe", _pending_then_ready(calls))
    monkeypatch.setattr(R, "wait_runs", lambda pending, seconds, **kw: [])
    monkeypatch.setattr(N, "manager_call", lambda *a, **k: None)
    with pytest.raises(SystemExit) as raised:
        V.main(["--json", "-v", "AAAAAA", "--prompt-author", "--hint", "For Leg 5's prompt: what binds?", "--wait", "30"])
    assert raised.value.code == 0 and [call["tool"].get("prompt_author") for call in calls] == [True, True]
    assert all(call["standalone"] is False for call in calls)  # an ordinary question in the history
    capsys.readouterr()
    for receipt, expected in (({"promptAuthor": True}, True), ({}, None)):
        calls[:] = [None]
        monkeypatch.setattr(R, "find_run", lambda run_id, **kw: {"runId": run_id, "program": "program-uuid",
                                                                "target": "AAAAAA", "hint": "For Leg 5's prompt?",
                                                                "tools": C.tool_numbers(None), **receipt})
        with pytest.raises(SystemExit) as raised:
            V.main(["--wait-on", "run-1"])
        assert raised.value.code == 0 and calls[1]["tool"].get("prompt_author") is expected
        capsys.readouterr()
    calls[:] = []
    with pytest.raises(SystemExit):
        V.main(["-v", "AAAAAA", "--hint", "Dan's own question", "--wait", "30"])
    assert all("prompt_author" not in call["tool"] for call in calls)
    capsys.readouterr()


@pytest.mark.parametrize("state, unfinished, code, line", [("ready", False, 0, None),
                                                           ("failed", False, 4, "⚠️ boom needs attention: run-1"),
                                                           ("gathering", True, 2, "--wait-on run-1 --wait 30")])
def test_wait_on_with_no_summary_only_waits_on_the_receipt(world, capsys, monkeypatch, state, unfinished, code, line):
    """The capture's wait ([ap:6F1AJP]): `--wait-on RUN --no-summary` waits on that receipt and looks no further, so no
    follow-up selector call, no second build and no fallback can follow; its exit says ready (0), failed (4) or still
    building (2, with the one line to run again)."""
    populated(world)
    monkeypatch.setattr(R, "observe", lambda *a, **k: pytest.fail("a pure wait never observes the question again"))
    monkeypatch.setattr(R, "find_run", lambda run_id, **kw: {"runId": run_id, "program": "program-uuid", "target": "AAAAAA",
                                                            "hint": "For Leg 5's prompt?", "tools": C.tool_numbers(None),
                                                            "promptAuthor": True, "state": state,
                                                            "error": "Fixture failure" if state == "failed" else None})
    monkeypatch.setattr(R, "wait_runs", lambda pending, seconds, **kw: list(pending) if unfinished else [])
    monkeypatch.setattr(N, "manager_call", lambda *a, **k: None)
    with pytest.raises(SystemExit) as raised:
        V.main(["--wait-on", "run-1", "--no-summary", "--wait", "30"])
    out = capsys.readouterr().out
    assert raised.value.code == code and not world.writer_calls
    if line:
        assert line in out
    assert "Summary" not in out and "Fixture purpose" not in out


def test_no_chinese_reaches_observe_and_wait_on_restores_it_from_the_receipt(world, capsys, monkeypatch):
    populated(world)
    calls = []
    monkeypatch.delenv("OC_VIEW_NO_CHINESE", raising=False)
    monkeypatch.setattr(R, "observe", _pending_then_ready(calls))
    monkeypatch.setattr(R, "wait_runs", lambda pending, seconds, **kw: [])
    with pytest.raises(SystemExit) as raised:
        V.main(["-v", "AAAAAA", "--no-chinese", "--hint", "A question", "--wait", "30"])
    assert raised.value.code == 0 and [call.get("no_chinese") for call in calls] == [True, True]
    calls[:] = [None]
    monkeypatch.setattr(R, "find_run", lambda run_id, **kw: {"runId": run_id, "program": "program-uuid", "target": "AAAAAA",
                                                            "hint": "A question", "noChinese": True})
    with pytest.raises(SystemExit) as raised:
        V.main(["--wait-on", "run-1"])
    assert raised.value.code == 0 and calls[1]["no_chinese"] is True
    capsys.readouterr()


def test_a_ready_requested_account_returns_at_once_with_wait(world, capsys, monkeypatch):
    populated(world)
    monkeypatch.setattr(R, "wait_runs", lambda *a, **kw: pytest.fail("A cached answer needs no wait"))
    with pytest.raises(SystemExit) as raised:
        V.main(["--json", "-v", "AAAAAA", "--wait", "540"])
    assert raised.value.code == 0


@pytest.mark.parametrize("outcome", ["ready", "pending", "failed"])
def test_wait_includes_a_cached_standing_accounts_probe(world, capsys, monkeypatch, outcome):
    populated(world)
    calls, waited = [], []
    receipt = {"runId": "run-1", "program": "program-uuid", "mode": "summary", "hint": None,
               "kind": "probe", "state": "launching"}

    def observe(*args, **kw):
        calls.append(kw)
        return {**S.summary_result("ready", model=kw["model"], effort=kw["effort"]),
                "at": NOW / 1000, "cached": True, "mode": "summary", "cache": {"focusMatched": True},
                "update": receipt.copy(),
                "text": "Rebuilt standing account." if receipt["state"] == "ready" else "Old standing account."}

    def wait(pending, seconds):
        waited.append((pending, seconds))
        if outcome == "pending":
            return pending
        receipt.update(state=outcome, error="Fixture writer failed." if outcome == "failed" else None)
        return []

    monkeypatch.setattr(R, "observe", observe)
    monkeypatch.setattr(R, "find_run", lambda *a, **kw: receipt)
    monkeypatch.setattr(R, "wait_runs", wait)
    with pytest.raises(SystemExit) as raised:
        V.main(["-v", "AAAAAA", "--wait", "30"])
    out = capsys.readouterr().out
    assert waited == [([("program-uuid", "run-1")], 30)]
    assert "collected" not in calls[0]
    assert raised.value.code == {"ready": 0, "pending": 2, "failed": 4}[outcome]
    if outcome == "pending":
        assert len(calls) == 1 and "--wait-on run-1" in out
    else:
        assert calls[1]["collected"] == {"program-uuid": "run-1"} and not calls[1]["refresh"]
    assert ("Rebuilt standing account." in out) is (outcome == "ready")
    assert ("Old standing account." in out) is (outcome != "ready")


def test_timed_out_standing_wait_on_can_still_recover_an_active_owner(world, capsys, monkeypatch):
    populated(world)
    calls = []
    receipt = {"runId": "run-1", "program": "program-uuid", "target": "AAAAAA", "mode": "summary",
               "hint": None, "kind": "probe", "state": "gathering"}
    monkeypatch.setattr(R, "find_run", lambda *a, **kw: receipt)
    monkeypatch.setattr(R, "wait_runs", lambda pending, seconds: pending)
    monkeypatch.setattr(R, "observe", lambda *a, **kw: calls.append(kw) or S.summary_result("skipped"))
    with pytest.raises(SystemExit) as raised:
        V.main(["--wait-on", "run-1", "--wait", "0"])
    assert raised.value.code == 2 and "--wait-on run-1" in capsys.readouterr().out
    assert len(calls) == 1 and "collected" not in calls[0]


def _transcript(directory, *entries):
    path = directory / "manager.jsonl"
    path.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")
    return path


def _bash(call_id, command, background=None, *, sidechain=False):
    inputs = {"command": command, **({"run_in_background": background} if background is not None else {})}
    return {"type": "assistant", "isSidechain": sidechain,
            "message": {"content": [{"type": "tool_use", "id": call_id, "name": "Bash", "input": inputs}]}}


def _answered(call_id):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": call_id, "content": "…"}]}}


BOOM = "bash /x/oc.sh view \"[ap:PROG]\" -v --hint-file - --wait 540 <<'EOF'\nWhat's left for me?\nEOF"
BOOM_ARGV = ["[ap:PROG]", "-v", "--hint-file", "-", "--wait", "540"]


def test_own_call_background_reads_the_managers_own_unanswered_call(tmp_path):
    def seen(*entries, argv=BOOM_ARGV):
        return N.own_call_background(_transcript(tmp_path, *entries), argv)
    assert seen(_bash("a", BOOM, True)) is True
    assert seen(_bash("a", BOOM)) is False               # the heredoc's apostrophe line is skipped, not fatal
    assert seen(_bash("a", BOOM), _answered("a")) is None   # an earlier foreground call: this one is not written yet
    assert seen(_bash("a", BOOM, True), _answered("a"), _bash("b", BOOM)) is False   # the newest is this call
    assert seen(_bash("a", BOOM, sidechain=True)) is None   # a native subagent's call is not the Manager's
    assert seen(_bash("a", BOOM), argv=["[ap:OTHER]", "-v"]) is None


MANAGER_ENV = {"CC_CONTEXT_EXECUTION_ID": "cc-00000000-0000-0000-0000-000000000000"}


def test_manager_call_flags_only_a_managers_own_foreground_wait(tmp_path):
    def call(wait, transcript, role="Manager", **kw):
        state = lambda eid: {"role": role, "first_launched_at": 1.0,  # noqa: E731
                             "native_transcript_path_expected": str(transcript)}
        return N.manager_call(wait, argv=BOOM_ARGV, env=MANAGER_ENV, runtime="claude", claude_state=state,
                              sleep=lambda s: None, **kw)
    foreground = _transcript(tmp_path, _bash("a", BOOM))
    assert call(540, foreground) == {"runtime": "claude", "foreground": True}
    assert call(30, foreground) == {"runtime": "claude", "foreground": False}   # already short: nothing to look up
    assert call(540, foreground, role="worker") is None                         # a fork boom, a Conductor, a worker
    (tmp_path / "bg").mkdir()
    assert call(540, _transcript(tmp_path / "bg", _bash("a", BOOM, True)))["foreground"] is False
    (tmp_path / "unseen").mkdir()
    assert call(540, _transcript(tmp_path / "unseen"), seen_s=0)["foreground"] is False
    assert call(540, tmp_path / "missing.jsonl")["foreground"] is False         # unreadable: the wait as asked
    assert N.manager_call(540, env={}, runtime="claude", claude_state=lambda e: pytest.fail("not a host launch")) is None


def test_manager_call_reads_an_opencode_managers_shell():
    session = lambda sid: {"id": sid, "agent": "manager", "time": {"created": 1000}}  # noqa: E731
    env = {"OPENCODE_SESSION_ID": "ses_manager"}
    for seen, foreground in ((False, True), (True, False), (None, False)):
        assert N.manager_call(540, env=env, runtime="opencode", opencode_session=session, seen_s=0,
                              opencode_shell=lambda s: seen, sleep=lambda s: None) == {"runtime": "opencode",
                                                                                       "foreground": foreground}

    def down(session):
        raise RuntimeError("OpenCode is restarting")
    assert N.manager_call(540, env=env, runtime="opencode", opencode_session=session,
                          opencode_shell=down)["foreground"] is False


def test_rewait_line_tells_a_manager_to_wait_again_in_the_background():
    plain = N.rewait_line("Still building", "bash oc.sh view --wait-on run-1", 540)
    assert "`bash oc.sh view --wait-on run-1 --wait 540` (exit 2 again: rerun the same line)" in plain
    assert "never resending the question" in plain and "A Manager never waits in its foreground" in plain
    assert "--wait 3000" in plain
    capped = N.rewait_line("Still building", "bash oc.sh view --wait-on run-1", 30, {"runtime": "claude", "foreground": True})
    assert "start `bash oc.sh view --wait-on run-1 --wait 3000` in bg (Bash run_in_background: true, timeout: 3600000)" in capped
    assert "stops at 30 s" in capped and "answer Dan meanwhile" in capped and "again in the background" in capped
    shell = N.rewait_line("Still searching", "bash oc.sh view --wait-on find-1", 3000, {"runtime": "opencode", "foreground": False})
    assert "in bg (shell background: true)" in shell and "stops at" not in shell


def test_a_managers_foreground_wait_stops_early_and_says_background(world, capsys, monkeypatch):
    populated(world)
    calls, waited, asked = [], [], []
    monkeypatch.setattr(R, "observe", _pending_then_ready(calls))
    monkeypatch.setattr(R, "wait_runs", lambda pending, seconds, **kw: waited.append(seconds) or pending)
    monkeypatch.setattr(N, "manager_call", lambda wait, **kw: asked.append(wait) or {"runtime": "claude", "foreground": True})
    with pytest.raises(SystemExit) as raised:
        V.main(["-v", "AAAAAA", "--hint", "What now?", "--wait", "540"])
    line = next(line for line in capsys.readouterr().out.splitlines() if "--wait-on run-1" in line)
    assert raised.value.code == 0 and asked == [540] and waited == [30]
    assert "--wait-on run-1 --wait 3000` in bg (Bash run_in_background: true" in line and "stops at 30 s" in line


def test_a_managers_background_wait_and_rewait_are_clean_but_machine_pending_stays_2(world, capsys, monkeypatch):
    populated(world)
    monkeypatch.setattr(R, "observe", _pending_then_ready([]))
    monkeypatch.setattr(R, "wait_runs", lambda pending, seconds, **kw: pending)
    monkeypatch.setattr(N, "manager_call", lambda *a, **k: {"runtime": "claude", "foreground": False})
    monkeypatch.setattr(R, "find_run", lambda run_id, **kw: {"runId": run_id, "program": "program-uuid",
                                                            "target": "AAAAAA", "hint": "What now?"})
    for argv in (["-v", "AAAAAA", "--hint", "What now?", "--wait", "0"], ["--wait-on", "run-1", "--wait", "0"]):
        monkeypatch.setattr(R, "observe", _pending_then_ready([]))
        with pytest.raises(SystemExit) as raised:
            V.main(argv)
        out = capsys.readouterr().out
        assert raised.value.code == 0 and out.startswith("⏳ Still building")
        assert "--wait-on run-1 --wait 3000" in out and "exit 2 again" not in out


def test_manager_boom_errors_and_incomplete_observations_stay_loud(world, capsys, monkeypatch):
    populated(world)
    monkeypatch.setattr(R, "observe", _pending_then_ready([]))
    monkeypatch.setattr(R, "wait_runs", lambda pending, seconds, **kw: [])
    monkeypatch.setattr(R, "find_run", lambda *a, **k: {"runId": "run-1", "state": "failed", "error": "The writer stopped."})
    monkeypatch.setattr(N, "manager_call", lambda *a, **k: {"runtime": "claude", "foreground": False})
    with pytest.raises(SystemExit) as raised:
        V.main(["-v", "AAAAAA", "--hint", "What now?", "--wait", "0"])
    assert raised.value.code == 4 and capsys.readouterr().out.startswith("⚠️ boom needs attention:")
    monkeypatch.setattr(R, "observe", _pending_then_ready([]))
    monkeypatch.setattr(R, "wait_runs", lambda pending, seconds, **kw: pending)
    monkeypatch.setattr(R, "find_run", lambda *a, **k: None)
    original = N.snapshot_wire
    monkeypatch.setattr(N, "snapshot_wire", lambda snapshot: {**original(snapshot), "status": "partial"})
    with pytest.raises(SystemExit) as raised:
        V.main(["-v", "AAAAAA", "--hint", "What now?", "--wait", "0"])
    assert raised.value.code == 2


def test_json_callers_are_never_checked_for_a_manager(world, capsys, monkeypatch):
    populated(world)
    monkeypatch.setattr(R, "observe", _pending_then_ready([]))
    monkeypatch.setattr(R, "wait_runs", lambda pending, seconds, **kw: pending)
    monkeypatch.setattr(N, "manager_call", lambda *a, **kw: pytest.fail("the App's JSON contract is unchanged"))
    with pytest.raises(SystemExit) as raised:
        V.main(["--json", "-v", "AAAAAA", "--hint", "What now?", "--wait", "540"])
    assert raised.value.code == 2 and "--wait-on run-1 --wait 540" in capsys.readouterr().err


DAY = 24 * HOUR


def trimmed_history(world):
    """History's units: Claude-visible GGGGGG and OpenCode-only DDDDDD trimmed inside 30 days, EEEEEE trimmed
    before it, HHHHHH active with live conversations; root titles from --find's cache for DDDDDD only."""
    def unit(last, conversations, trimmed, title):
        return {"first": last - DAY, "last": last, "conversations": conversations, "trimmed": trimmed,
                "sealedAt": last + HOUR, "seal": "[ap:SEAL01]", "title": title, "ms": "250"}
    world.history = {"GGGGGG": unit(NOW - 20 * DAY, 2, 2, "Gamma, the Conductor's title"),
                     "DDDDDD": unit(NOW - 10 * DAY, 3, 3, "PROGRAM · Delta, cropped Conductor ti"),
                     "EEEEEE": unit(NOW - 40 * DAY, 4, 4, "Epsilon"),
                     "HHHHHH": unit(NOW - 5 * DAY, 2, 0, "Eta, live but quiet")}
    world.roots = {"DDDDDD": {"title": "Delta: the whole root title", "kind": "quick", "archived": True, "ms": "250"}}
    world.claude = [session(CC_GAMMA_SEAT, "worker seat", NOW - 20 * DAY + 5 * HOUR, program="[ap:GGGGGG]", kind="seat")]
    world.claude[0]["time"]["created"] = NOW - 20 * DAY - HOUR
    return world


def test_trimmed_programs_keep_their_rows_and_real_names_in_any_window(world):
    trimmed_history(populated(world))
    assert "[ap:DDDDDD]" not in [e["handle"] for e in N.snapshot_wire(build(all=True))["entries"]]
    snapshot = build(since="30d", all=True)
    wire = N.snapshot_wire(snapshot)
    entries = {e["handle"]: e for e in wire["entries"]}
    assert "[ap:EEEEEE]" not in entries and "[ap:HHHHHH]" not in entries   # outside the window · not trimmed
    delta, gamma = entries["[ap:DDDDDD]"], entries["[ap:GGGGGG]"]
    assert (delta["title"], delta["group"], delta["reason"], delta["sealed"]) == (
        "Delta: the whole root title", "finished", "sealed completed", "completed")
    assert delta["updatedAt"] == NOW - 10 * DAY and delta["lead"] is None and delta["markers"] == [N.TRIMMED]
    assert (gamma["title"], gamma["markers"]) == ("Gamma, the Conductor's title", [N.TRIMMED])
    assert entries["[ap:AAAAAA]"]["markers"] == [] and wire["status"] == "ok"
    assert set(delta) == {"kind", "handle", "title", "group", "reason", "updatedAt", "sealed", "owed", "markers",
                          "busyCount", "agentCount", "programKind", "firstAt", "lastAt", "firstAtEt", "lastAtEt", "lead", "card", "detail"}
    assert delta["programKind"] is None and delta["lastAt"] == delta["updatedAt"]   # no card, Meta lacks it: unknown
    assert (delta["firstAtEt"], delta["lastAtEt"]) == ("2027-01-04 03:00 ET", "2027-01-05 03:00 ET")
    assert wire["counts"]["finished"] == 14 and not world.writer_calls
    handles = [e["handle"] for e in wire["entries"]]
    assert handles.index("[ap:DDDDDD]") < handles.index("[ap:GGGGGG]")   # newest activity first among the finished
    line = next(l for l in N.render_now(snapshot) if "[ap:DDDDDD]" in l)
    assert line.startswith("✓ [ap:DDDDDD] Delta: the whole root title · sealed completed · 10d ago · " + N.TRIMMED)


def test_a_busy_or_resumed_program_is_never_marked_trimmed(world):
    trimmed_history(populated(world))
    world.claude.append(session(CC_GAMMA_NEW, "worker seat", NOW - HOUR, program="[ap:GGGGGG]", kind="seat"))
    gamma = next(e for e in N.snapshot_wire(build(since="30d", all=True))["entries"] if e["handle"] == "[ap:GGGGGG]")
    assert gamma["markers"] == [] and gamma["title"] == "Gamma, the Conductor's title"
    world.claude.pop()
    world.claude_status = {CC_GAMMA_SEAT: "busy"}
    gamma = next(e for e in N.snapshot_wire(build(since="30d", all=True))["entries"] if e["handle"] == "[ap:GGGGGG]")
    assert gamma["group"] == "running" and gamma["markers"] == []


def test_a_named_trimmed_program_gets_its_name_mark_and_last_activity(world):
    trimmed_history(populated(world))
    snapshot = build(program=["DDDDDD"], verbose=True, summary=False)
    entry = N.snapshot_wire(snapshot)["entries"][0]
    assert (entry["title"], entry["markers"], entry["updatedAt"]) == ("Delta: the whole root title", [N.TRIMMED], NOW - 10 * DAY)
    assert N.TRIMMED in "\n".join(N.render_now(snapshot))


def test_unreadable_history_is_one_note_never_a_failure(world):
    populated(world)
    world.history_note = "History unavailable (fixture): trimmed programs left out"
    wire = N.snapshot_wire(build(since="30d"))
    assert world.history_note in wire["notes"] and wire["status"] == "ok" and wire["counts"]["finished"] == 12


def test_a_tool_answer_s_json_carries_its_provenance_beside_the_frozen_fields():
    """Specification [ap:GMOCN3] §2.4: mode and build.request tools, build.route and build.tools, the gatherer's job,
    asks and hand-off on investigator, answerer beside it, thread.offered and thread.selectedBy; the sealed boom's
    projection gains nothing."""
    answerer = {"agent": "quick-opus55-xhigh", "model": "claude-opus-5-5", "effort": "xhigh", "sessionId": "cc-answer",
                "socket": "[ap:ANSWR1]", "toolCalls": 9, "asks": 2, "messages": 3, "completionTurn": False,
                "seconds": 660, "usage": {"input": 2_000_000, "cacheRead": 0, "cacheWrite": 0, "output": 9_000},
                "noChinese": False}
    investigator = {"agent": "quick-grok47sub-xhigh", "model": "xai/grok-4.7", "effort": "xhigh", "job": "select",
                    "asks": 3, "handoffTokens": 120_000}
    tools = {"size": "large", "budget": 250_000, "selection": 200_000, "ceiling": 375_000, "handoff": 118_000}
    result = {"status": "ready", "text": "THE ANSWER.", "at": 1_800_000_000, "cached": True, "model": "claude-opus-5-5",
              "effort": "xhigh", "seconds": 660, "usage": {"input_tokens": 2_000_000}, "error": None, "mode": "tools",
              "answerer": answerer, "investigator": investigator,
              "build": {"route": "gathered", "request": "tools", "tools": tools, "answerer": answerer,
                        "investigator": investigator},
              "thread": {"attached": [{"key": "k2", "hint": "Then?", "at": 1_799_990_000}], "dropped": [],
                         "offered": [{"n": 1, "key": "k1", "question": "First?", "at": 1_799_980_000, "characters": 12},
                                     {"n": 2, "key": "k2", "question": "Then?", "at": 1_799_990_000, "characters": 34}],
                         "selectedBy": "gatherer"},
              "update": {"runId": "r" * 32, "mode": "tools", "state": "summarizing", "kind": "full",
                         "markers": ["[ap:WAITAP]"]}, "_json": True}
    wire = S.summary_wire(result)
    assert (wire["mode"], wire["build"]["request"], wire["build"]["route"]) == ("tools", "tools", "gathered")
    assert wire["build"]["tools"] == tools and wire["build"]["answerer"] == answerer
    assert wire["investigator"] == investigator and wire["answerer"] == answerer
    assert set(wire["answerer"]) == {"agent", "model", "effort", "sessionId", "socket", "toolCalls", "asks", "messages",
                                     "completionTurn", "seconds", "usage", "noChinese"}
    assert wire["thread"]["selectedBy"] == "gatherer" and wire["thread"]["offered"] == [
        {"n": 1, "key": "k1", "question": "First?", "answeredAt": 1_799_980_000_000, "characters": 12},
        {"n": 2, "key": "k2", "question": "Then?", "answeredAt": 1_799_990_000_000, "characters": 34}]
    assert wire["thread"]["attached"] == [{"key": "k2", "question": "Then?", "answeredAt": 1_799_990_000_000}]
    assert wire["update"]["state"] == "summarizing" and wire["update"]["result"] is None  # JSON never names a marker
    sealed = S.summary_wire({**result, "mode": "summary", "answerer": None, "build": {"route": "direct"},
                             "thread": {"attached": [], "dropped": []}})
    assert "answerer" not in sealed and set(sealed["thread"]) == {"attached", "dropped"}


# ------------------------------------------------------------------------- tool mode: the command (piece 10)

TOOL_Q = "Why did unit 3 change its approach, and what does the code do now?"
TOOL_DEFAULTS = {"answer_agent": None, "research_agent": None,
                 "helper_agent": "quick-ds41go-flash", "combiner_model": "claude-opus-5-5:xhigh",
                 "check_model": "claude-haiku-5-5:xhigh"}


def tool_view(world, capsys, *argv):
    """One tool-mode `oc.sh view --json` call: (exit code, stderr, what observe saw, the parsed envelope or None)."""
    world.tool_observations.clear()
    with pytest.raises(SystemExit) as raised:
        V.main(["--json", *argv])
    output = capsys.readouterr()
    return (raised.value.code, output.err, world.tool_observations[0] if world.tool_observations else None,
            json.loads(output.out) if output.out else None)


@pytest.mark.parametrize("size,expected", [([], "large"), (["small"], "small"), (["180K"], "180K"), (["180000"], "180K")])
def test_tools_reads_its_size_and_leaves_seat_defaults_to_the_owner(world, capsys, size, expected):
    populated(world)
    code, _err, seen, wire = tool_view(world, capsys, "AAAAAA", "--tools", *size, "--hint", TOOL_Q)
    assert code == 0 and wire["mode"] == "program" and [e["handle"] for e in wire["entries"]] == ["[ap:AAAAAA]"]
    assert [(x[0], x[1], x[2]) for x in world.observations] == [("[ap:AAAAAA]", TOOL_Q, "tools")]  # -v implied
    assert seen["tools"] == C.tool_numbers(expected)
    assert {name: seen[name] for name in TOOL_DEFAULTS} == TOOL_DEFAULTS and seen["no_chinese"] is False


ONE_PROGRAM = "a question goes to one program: name it; with no question, -v shows every program's standing account"
STANDING_WRITER = ("--summary-model names the standing account's writer, which a question never calls: the combiner "
                   "has --combiner-model")


@pytest.mark.parametrize("argv,message", [
    (["-v", "--tools", "--hint", "Q"], ONE_PROGRAM),
    (["AAAAAA", "BBBBBB", "--tools", "--hint", "Q"], ONE_PROGRAM),
    (["-v", "--hint", "Q"], ONE_PROGRAM),  # [ap:UZA2ED] §4: a question across every program, or several, refuses
    (["--json", "-v", "AAAAAA", "BBBBBB", "--hint", "Q"], ONE_PROGRAM),
    (["AAAAAA", "--tools"], "--tools answers a question: the standing account needs no tools"),
    (["AAAAAA", "--tools", "--hint", " \t"], "--tools answers a question: the standing account needs no tools"),
    (["--tools", "AAAAAA", "--hint", "Q"], "argument --tools: invalid size 'AAAAAA': use small (60K)"),
    (["-v", "--tools", "[ap:AAAAAA]", "--hint", "Q"], "argument --tools: invalid size '[ap:AAAAAA]'"),
    (["AAAAAA", "--tools", "400K", "--hint", "Q"], "argument --tools: invalid size '400K'"),
    (["AAAAAA", "--tools", "--hint", "Q", "--summary-model", "claude-opus-5-5:high"], STANDING_WRITER),
    (["AAAAAA", "-v", "--hint", "Q", "--summary-model", "claude-opus-5-5:high"], STANDING_WRITER),  # with a question
    (["AAAAAA", "--tools", "--hint", "Q", "--combiner-model", "openai/gpt-6.1-sol"],
     "argument --combiner-model: invalid combiner model"),
    (["AAAAAA", "--tools", "--hint", "Q", "--check-model", "deepseek-v4:max"], "is not a Claude model id"),
    (["AAAAAA", "-v", "--answer-agent", "quick-opus55-high"], "--answer-agent belongs to a question (tool mode)"),
    (["AAAAAA", "-v", "--check-model", "claude-haiku-5-5"], "--check-model belongs to a question (tool mode)"),
])
def test_tools_refusals_are_one_line_and_start_nothing(world, capsys, argv, message):
    populated(world)
    with pytest.raises(SystemExit) as raised:
        V.main(argv)
    output = capsys.readouterr()
    assert raised.value.code == 2 and message in output.err and not output.out
    assert not world.observations and not world.writer_calls


def test_each_override_beats_its_environment_twin_and_the_twin_beats_the_default(world, capsys, monkeypatch):
    populated(world)
    for twin, value in (("OC_VIEW_ANSWER_AGENT", "quick-opus55-high"), ("OC_VIEW_RESEARCH_AGENT", "quick-sol61-high"),
                        ("OC_VIEW_HELPER_AGENT", "quick-haiku55-high"), ("OC_VIEW_COMBINER_MODEL", "claude-opus-5-5:low"),
                        ("OC_VIEW_CHECK_MODEL", "claude-haiku-5-5")):
        monkeypatch.setenv(twin, value)
    _code, _err, twins, _wire = tool_view(world, capsys, "AAAAAA", "--tools", "--hint", "Q")
    assert {name: twins[name] for name in TOOL_DEFAULTS} == {
        "answer_agent": None, "research_agent": None, "helper_agent": "quick-haiku55-high",
        "combiner_model": "claude-opus-5-5:low", "check_model": "claude-haiku-5-5:xhigh"}  # unsuffixed: xhigh
    _code, _err, flags, _wire = tool_view(
        world, capsys, "AAAAAA", "--tools", "--hint", "Q", "--answer-agent", "quick-opus55-max", "--research-agent",
        "quick-grok47sub-high", "--helper-agent", "quick-ds41-flash", "--combiner-model", "claude-sonnet-5-5:high",
        "--check-model", "claude-haiku-5-5:max")
    assert {name: flags[name] for name in TOOL_DEFAULTS} == {
        "answer_agent": "quick-opus55-max", "research_agent": "quick-grok47sub-high", "helper_agent": "quick-ds41-flash",
        "combiner_model": "claude-sonnet-5-5:high", "check_model": "claude-haiku-5-5:max"}
    # The owner, not a cached foreground view, validates and resolves an agent request.
    code, err, unknown, _wire = tool_view(world, capsys, "AAAAAA", "--tools", "--hint", "Q", "--answer-agent", "quick-nonesuch")
    assert code == 0 and unknown["answer_agent"] == "quick-nonesuch" and err == ""
    # A model twin that is not a Claude id refuses, as its flag would; the flag, when given, is all that is read.
    monkeypatch.setenv("OC_VIEW_COMBINER_MODEL", "openai/gpt-6.1-sol")
    code, err, _seen, wire = tool_view(world, capsys, "AAAAAA", "--tools", "--hint", "Q")
    assert code == 2 and wire is None and "OC_VIEW_COMBINER_MODEL='openai/gpt-6.1-sol': invalid combiner model" in err
    code, _err, seen, _wire = tool_view(world, capsys, "AAAAAA", "--tools", "--hint", "Q", "--combiner-model", "claude-opus-5-5")
    assert code == 0 and seen["combiner_model"] == "claude-opus-5-5:xhigh"


def test_the_no_chinese_rule_and_explicit_seat_requests_reach_the_owner_unchanged(world, capsys):
    populated(world)
    code, err, seen, _wire = tool_view(world, capsys, "AAAAAA", "--tools", "--hint", "Q", "--no-chinese",
                                       "--answer-agent", "quick-glm53sub-max", "--helper-agent", "quick-ds41go-flash",
                                       "--research-agent", "quick-glm53sub-high")
    assert code == 0 and seen["no_chinese"] is True and err == ""
    assert (seen["answer_agent"], seen["helper_agent"], seen["research_agent"]) == (
        "quick-glm53sub-max", "quick-haiku55-high", "quick-glm53sub-high")


def test_cached_views_never_read_posture_or_ladders(world, capsys, monkeypatch):
    import oc_seat_posture
    populated(world)
    monkeypatch.setattr(oc_seat_posture, "read_bands", lambda: pytest.fail("A view is not a new seat."))
    monkeypatch.setattr(oc_seat_posture, "read_ladders", lambda: pytest.fail("The owner resolves ladders."))
    code, err, seen, wire = tool_view(world, capsys, "AAAAAA", "-v")
    assert code == 0 and err == "" and wire["entries"]


def test_wait_on_a_tool_build_keeps_its_size_and_every_override(world, capsys, monkeypatch):
    populated(world)
    calls = [None]  # the first observation already happened in the earlier call
    monkeypatch.setattr(R, "observe", _pending_then_ready(calls))
    receipt = {"runId": "run-1", "program": "program-uuid", "target": "AAAAAA", "hint": "Q", "mode": "tools",
               "tools": C.tool_numbers("medium"), "answerAgent": "quick-opus55-max", "helperAgent": "quick-haiku55-high",
               "checkModel": "claude-haiku-5-5:max", "combinerModel": "claude-opus-5-5:low",
               "researchAgent": "quick-grok47sub-high"}
    runs = {"run-1": receipt, "run-2": {**receipt, "runId": "run-2", "mode": "summary", "tools": None}}
    monkeypatch.setattr(R, "find_run", lambda run_id, **kw: runs[run_id])
    monkeypatch.setattr(R, "wait_runs", lambda pending, seconds, **kw: [])
    with pytest.raises(SystemExit) as raised:
        V.main(["--wait-on", "run-1"])
    assert raised.value.code == 0 and "The finished answer." in capsys.readouterr().out
    assert (calls[1]["hint"], calls[1]["mode"], calls[1]["research_agent"]) == ("Q", "tools", "quick-grok47sub-high")
    assert calls[1]["tool"] == {"tools": C.tool_numbers("medium"), "answer_agent": "quick-opus55-max",
                                "helper_agent": "quick-haiku55-high", "check_model": "claude-haiku-5-5:max",
                                "combiner_model": "claude-opus-5-5:low"}
    with pytest.raises(SystemExit) as raised:  # a tool build and an ordinary one answer different questions
        V.main(["--wait-on", "run-1", "--wait-on", "run-2"])
    assert raised.value.code == 2 and "different questions" in capsys.readouterr().err


def test_a_boom_seat_never_starts_a_summary_build_but_may_look(world, capsys, monkeypatch):
    populated(world)
    monkeypatch.setattr(V, "boom_seat_caller", lambda *a, **kw: "oc_view.answer")
    for argv in (["-v", "AAAAAA"], ["--json", "-v", "AAAAAA", "--hint", "Q"], ["AAAAAA", "--tools", "--hint", "Q"],
                 ["-v", "AAAAAA", "--refresh"]):
        with pytest.raises(SystemExit) as raised:
            V.main(argv)
        output = capsys.readouterr()
        assert raised.value.code == 2 and "the boom's own seat (oc_view.answer)" in output.err and not output.out
        assert "-v --no-summary" in output.err
    assert not world.observations and not world.writer_calls
    with pytest.raises(SystemExit) as raised:  # looking stays allowed
        V.main(["--json", "-v", "AAAAAA", "--no-summary"])
    assert raised.value.code == 0 and json.loads(capsys.readouterr().out)["entries"][0]["handle"] == "[ap:AAAAAA]"
    with pytest.raises(SystemExit) as raised:
        V.main(["--json"])
    assert raised.value.code == 0 and json.loads(capsys.readouterr().out)["mode"] == "list" and not world.observations


def test_boom_seat_caller_reads_the_callers_own_launch_stamp():
    def stamp(launcher):
        return {"stamp_v": 1, "row": "MGR_TOOL.boom", "launcher": launcher}
    claude = {"CC_CONTEXT_EXECUTION_ID": "cc-00000000-0000-0000-0000-000000000000"}
    opencode = {"OPENCODE_SESSION_ID": "ses_gatherer"}
    def own(backend, cid):
        return {"labels": stamp("oc_view.answer")} if backend == "claude" else {"metadata": stamp("oc_view.research")}
    assert V.boom_seat_caller(claude, read=own, runtime="claude") == "oc_view.answer"
    assert V.boom_seat_caller(opencode, read=own, runtime="opencode") == "oc_view.research"
    for record in ({"labels": stamp("oc_seat.quick")}, {"labels": {"kind": "seat"}}, None):  # another seat · unstamped · unread
        assert V.boom_seat_caller(claude, read=lambda b, c, record=record: record, runtime="claude") is None
    def down(backend, cid):
        raise RuntimeError("the host is restarting")
    assert V.boom_seat_caller(claude, read=down, runtime="claude") is None
    assert V.boom_seat_caller({}, read=lambda b, c: pytest.fail("no session id: nothing to read"), runtime="claude") is None


def test_a_tool_question_claims_one_tool_build_and_json_reports_it_beside_the_fallback(world, capsys, monkeypatch, tmp_path):
    """The command end to end through the real observe and request: one tool build claimed (never an owner started
    here), its receipt carrying the size and every choice, the JSON naming mode tools with the labelled fallback."""
    import oc_view_story as T
    populated(world)
    program = PROGRAM_UUID
    monkeypatch.setattr(R, "observe", REAL_OBSERVE)
    monkeypatch.setattr(C, "ROOT", tmp_path / "cache")
    monkeypatch.setattr(C, "SCRATCH", tmp_path / "scratch")
    monkeypatch.setattr(R, "canonical_program", lambda handle, **kw: program)
    monkeypatch.setattr(T, "recent_messages", lambda *a, **kw: {"text": "", "messages": []})
    spawned = []
    monkeypatch.setattr(R, "spawn_owner", lambda cache, run, **kw: spawned.append(run["runId"]) or (
        os.getpid(), R.process_start(os.getpid())))
    # The standing account lives in Boom's SQLite authority (the one owner), not a retired JSON cache entry.
    from engine.prog import Boom, ProgRecords, ensure
    from engine.store import Store
    account = {"status": "ready", "text": "THE STANDING ACCOUNT.", "at": NOW / 1000 - 600,
               "model": "claude-opus-5-5", "effort": "high", "seconds": 1, "usage": {}}
    seeded_run = "f" * 32
    with Store.open() as authority:
        ensure(authority)
        boom = Boom(authority)
        boom.mark_migrated()
        ProgRecords(authority).mark_migrated()
        ProgRecords(authority).mark_engine_typed_migrated()
        boom.register_program(program, "[ap:AAAAAA]")
        boom.claim_run(program_uuid=program, program="[ap:AAAAAA]", account_key=C.account_key(program, None),
                       is_standing=True, mode="summary", kind="full", config_model="claude-opus-5-5",
                       config_effort="high", config_policy=C.POLICY, hint=None, run_id=seeded_run,
                       detail={"mode": "summary", "hint": None, "fixture": True}, now=account["at"] - 1)
    store = C.Cache(program)
    body_path, body_sha = store.write_body_blob(seeded_run, account["text"])
    with Store.open() as authority:
        Boom(authority).publish_account(
            seeded_run, body_path=body_path, body_sha256=body_sha, last_full_at=account["at"], delta_count=0,
            published_model=account["model"], published_effort=account["effort"], published_policy=C.POLICY,
            published_seconds=account["seconds"], coverage_status="complete",
            account_detail_patch={"mode": "summary", "hint": None, "fixture": True,
                                  "account_meta": {k: v for k, v in account.items() if k != "text"}},
            now=account["at"] + 1)
    monkeypatch.setattr(sys, "stdin", io.StringIO(TOOL_Q + "\n"))
    code, _err, _seen, wire = tool_view(world, capsys, "AAAAAA", "--tools", "small", "--hint-file", "-")
    summary = wire["entries"][0]["detail"]["summary"]
    assert code == 0 and summary["mode"] == "tools" and summary["status"] == "ready"
    assert summary["text"].startswith("Showing the standing account; the tool answer to this question is not ready yet.")
    assert "THE STANDING ACCOUNT." in summary["text"] and summary["cache"]["action"] == "fallback"
    assert summary["update"]["state"] == "launching" and summary["update"]["result"] is None
    run = R._run_get(store, summary["update"]["runId"])
    assert spawned == [run["runId"]] and run["key"] == C.account_key(program, TOOL_Q, tools=True)
    assert (run["mode"], run["configuration"], run["tools"], run["hint"]) == (
        "tools", {"mode": "tools", "policy": C.POLICY}, C.tool_numbers("small"), TOOL_Q)
    assert (run["answerAgent"], run["researchAgent"], run["helperAgent"], run["combinerModel"], run["checkModel"]) == (
        None, None, "quick-ds41go-flash", "claude-opus-5-5:xhigh", "claude-haiku-5-5:xhigh")
    # The same question at another size joins that one build: the size is a cost knob, never part of the key.
    code, _err, _seen, wire = tool_view(world, capsys, "AAAAAA", "--tools", "--hint", TOOL_Q)
    assert code == 0 and wire["entries"][0]["detail"]["summary"]["update"]["runId"] == run["runId"]
    assert spawned == [run["runId"]]


def test_entries_carry_the_programs_kind_agent_count_and_activity_in_both_projections(world):
    """The last clock is the whole row's update, not the idle Conductor's."""
    populated(world)
    snapshot = build(all=True)
    alpha = next(e for e in N.snapshot_wire(snapshot)["entries"] if e["handle"] == "[ap:AAAAAA]")
    assert alpha["agentCount"] == 3 and alpha["firstAt"] == NOW - 101 * HOUR
    assert alpha["lastAt"] == alpha["updatedAt"] == NOW - HOUR
    assert alpha["lead"]["updatedAt"] != alpha["lastAt"]
    assert (alpha["programKind"], alpha["firstAtEt"], alpha["lastAtEt"]) == (
        "full", "2027-01-10 22:00 ET", "2027-01-15 02:00 ET")
    assert "full · 01-10→01-15 02:00" in "\n".join(N.render_now(snapshot))


def test_kinds_are_the_cards_else_metas_never_a_title_stamp_or_root_heading_without_reading_records(world):
    """Quick or full ([ap:72T3YU]): the 📇 card's recorded kind, else Meta's (this world's Meta holds no program index),
    else unknown: a Conductor's ⚡ title, its quick_program stamp and a cached root heading's title words decide
    nothing; a job's kind (forklift, quick worker) is its own."""
    world.roots = {"CACHED": {"kind": "full"}, "POLICY": {"kind": "quick"}}
    world.cards = {"POLICY": card(title="Promoted program")}
    world.sessions = [session("ses_stamp", "[ap:STAMPS]-001 · Renamed", NOW - HOUR, program="[ap:STAMPS]", conductor_n=1, kind="conductor", quick_program=True),
                      session("ses_title", "[ap:LEGACY]-001 · ⚡ Old quick program", NOW - HOUR, program="[ap:LEGACY]", conductor_n=1, kind="conductor"),
                      session("ses_cache", "[ap:CACHED]-001 · ⚡ Promoted", NOW - HOUR, program="[ap:CACHED]", conductor_n=1, kind="conductor", quick_program=True),
                      session("ses_policy", "[ap:POLICY]-002 · ⚡ Old name", NOW - HOUR, program="[ap:POLICY]", conductor_n=2, kind="conductor", quick_program=True)]
    # A fork is a forklift when it launched (a Conductor's launched_by names it, [ap:NO3P6I] §2.2), never by its title:
    # the plain-titled fork launched a quick program; the hinted one launched nothing.
    world.claude = [
        session(CC_FORK, "Manager-Session-300-b ▸ ⚡ quick fork worker · A job",
                NOW - 2 * HOUR, quick=True, manager_session="300", kind="fork"),
        session(CC_LIFT, "Manager-Session-300-b ▸ 🚜 forklift · A launch",
                NOW - 3 * HOUR, quick=True, manager_session="300", kind="fork"),
        session(CC_LAUNCHED, "[ap:LAUNCH]-001 · ⚡ Launched by the fork", NOW - HOUR, kind="conductor",
                program="[ap:LAUNCH]", quick_program=True, launched_by=CC_FORK),
    ]
    snapshot = build(all=True)
    entries = {e["handle"]: e for e in N.snapshot_wire(snapshot)["entries"]}
    assert {h: e["programKind"] for h, e in entries.items()} == {
        "[ap:STAMPS]": None, "[ap:LEGACY]": None, "[ap:CACHED]": None, "[ap:POLICY]": "full",
        "[ap:LAUNCH]": None, CC_FORK: "forklift", CC_LIFT: "quick worker",
    }
    assert entries[CC_FORK]["kind"] == "job" and entries[CC_FORK]["agentCount"] is None
    assert entries[CC_LIFT]["firstAtEt"] == "2027-01-14 23:00 ET"
    assert not world.records
