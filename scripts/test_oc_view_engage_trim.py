"""Targeted output-trim regressions for Wave 2 piece V (program [ap:WIOHDG], contract [ap:S0CH1Y] rev 2):
`oc.sh view` status modes (-v --no-summary, classic [ap:PROG], compact, --running, --recent, --asked) and `oc.sh engage`.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

import oc_view as V
import oc_view_now as N
import oc_view_reports as R

NOW = 1_800_000_000_000
HOUR = 3_600_000


def _session(sid, title, updated, *, parent=None, program=None, conductor_n=None, kind=None):
    md = {k: v for k, v in (("program", program), ("conductor_n", conductor_n), ("kind", kind)) if v is not None}
    return {"id": sid, "title": title, "parentID": parent, "agent": "conductor" if conductor_n else "seat",
            "metadata": md, "time": {"created": updated - 600_000, "updated": updated}}


def _assistant(created, text="", tool=None):
    content = ([{"type": "text", "text": text}] if text else [])
    if tool:
        content.append({"type": "tool", "name": tool, "state": {"status": "completed", "input": {"command": "ls"}}})
    return {"type": "assistant", "time": {"created": created}, "content": content}


def _card(state=None, owed=None, title="Demo", *, purpose="Long purpose paragraph. " * 20,
          progress=None, reports=None, resumed_at=None):
    c = {"title": title, "kind": "full",
         "purpose": {"text": purpose, "at": 1, "by": "Manager-Session-376", "rev": 1},
         "result": {"text": "Long result body. " * 20, "state": state, "at": 2, "by": "Conductor -001"} if state else None,
         "owed": {"items": owed, "at": 3, "by": "Conductor -001"} if owed is not None else None}
    if progress:
        c["progress"] = {"text": progress, "at": 4, "by": "Conductor -002"}
    if reports:
        c["reports"] = {"at": 4, "by": "oc.sh html", "items": reports}
    if resumed_at is not None:
        c["resumed_at"] = resumed_at
    return c


class _Cards:
    def __init__(self, items):
        self.items = items

    def load(self, core):
        return self.items.get(core)


def _room(monkeypatch):
    """One canonical Room for build_now and program_rows (W5-B.6): a real empty indexed Meta whose every liveness
    answer is honestly absent, as these window-level fixtures expect; the shared fixture store is never closed."""
    import oc_meta
    from engine.meta import Meta
    from engine.store import Store
    from test_engine_meta import meta_indexed

    meta = meta_indexed(history={})

    def open_meta(**_):
        store = Store.memory()
        meta.store.db.backup(store.db)
        return Meta(store, meta.seats, feeds=meta.feeds, clock=meta.clock)

    monkeypatch.setattr(oc_meta, "open_meta", open_meta)


def test_all_program_verbose_caps_running_keeps_all_needs_you_and_uses_compact_blocks(monkeypatch):
    import oc_pins
    import oc_seal_ledger
    import program_cards

    monkeypatch.setattr(oc_pins.SessionPins, "all", lambda self: {})
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: {})
    monkeypatch.setattr(N, "VERBOSE_SHOWN", 5)
    monkeypatch.setattr(N, "VERBOSE_MIN_RUNNING", 2)
    _room(monkeypatch)

    sessions = []
    status = {}
    cards_map = {}
    # 2 needs_you + 6 running + 1 paused: should expand both needs_you + top 3 running (5 total), +3 more running expanded
    for i in range(2):
        core = f"NEED0{i}"
        sid = f"ses_need_{i}"
        sessions.append(_session(sid, f"[ap:{core}]-001 · PROGRAM · Need {i}", NOW - (i + 1) * HOUR,
                                 program=f"[ap:{core}]", conductor_n=1))
        cards_map[core] = _card("halted", ["Dan: decide"], f"Need {i}")
    for i in range(6):
        core = f"RUN00{i}"
        sid = f"ses_run_{i}"
        old_sid = f"ses_old_{i}"
        sessions.append(_session(old_sid, f"[ap:{core}]-001 · PROGRAM · Run {i}", NOW - 10 * HOUR,
                                 program=f"[ap:{core}]", conductor_n=1))
        sessions.append(_session(sid, f"[ap:{core}]-002 · PROGRAM · Run {i}", NOW - i * 60_000,
                                 program=f"[ap:{core}]", conductor_n=2))
        status[sid] = "busy"
        cards_map[core] = _card("done", ["none"], f"Run {i}", progress=f"50% · step {i}",
                                reports=[{"id": "RPT001", "name": "Report", "address": "https://x/r/RPT001/"}],
                                resumed_at=10)

    win = N.Window(sessions, status, True, [], "database")
    monkeypatch.setattr(N, "window_inventory", lambda cut_ms, programs=(), room=None: win)
    monkeypatch.setattr(program_cards, "ProgramCards", lambda: _Cards(cards_map))
    monkeypatch.setattr(N, "complete_rows", lambda rows, *a, **k: rows)
    monkeypatch.setattr(N, "mark_relays", lambda rows: None)
    monkeypatch.setattr(N, "history_rows", lambda rows, *a, **k: rows)
    monkeypatch.setattr(N, "program_reach", lambda rows, *a, **k: None)
    monkeypatch.setattr(N, "newest_messages",
                        lambda sid, **kw: [_assistant(NOW - j * 1000, f"msg {j} " + "x" * 400) for j in range(5)])

    args = SimpleNamespace(since="48h", program=[], verbose=True, all=False, summary=False,
                           records=False, no_workflowy=True, json=False)
    snap = asyncio.run(N.build_now(args))
    assert snap.omitted_expanded == 3
    assert set(snap.details) == {"[ap:NEED00]", "[ap:NEED01]", "[ap:RUN000]", "[ap:RUN001]", "[ap:RUN002]"}
    text = "\n".join(N.render_now(snap))
    assert "═" * 10 not in text
    assert "+3 more running expanded · --all" in text
    # All non-expanded running programs still appear as compact 1-line rows
    for core in ("RUN003", "RUN004", "RUN005"):
        assert f"[ap:{core}]" in text
    # Multi-program compact block drops previous conductor, Reports, and `- none` Owed, and uses 1-line Purpose
    assert "(previous)" not in text
    assert "📇 Reports" not in text
    assert "RPT001" not in text
    assert "📇 Owed: none" not in text
    assert "📇 Purpose: Long purpose paragraph." in text
    assert "Long purpose paragraph. " * 10 not in text
    assert "pre-resume" not in text  # stale pre-resume Result suppressed when Progress exists

    # Single-program -v keeps full card, Reports, and previous Conductor (still no ═ bars)
    single_args = SimpleNamespace(since="48h", program=["[ap:RUN000]"], verbose=True, all=False, summary=False,
                                  records=False, no_workflowy=True, json=False)
    single_snap = asyncio.run(N.build_now(single_args))
    single_text = "\n".join(N.render_now(single_snap))
    assert "═" * 10 not in single_text
    assert "📇 Reports" in single_text and "RPT001" in single_text
    assert "Conductor -001 (previous)" in single_text

    # --all lifts the all-program -v cap
    all_args = SimpleNamespace(since="48h", program=[], verbose=True, all=True, summary=False,
                               records=False, no_workflowy=True, json=False)
    all_snap = asyncio.run(N.build_now(all_args))
    assert all_snap.omitted_expanded == 0 and len(all_snap.details) == 8


def test_classic_named_program_caps_registry_drops_bars_server_totals_accounts_and_telemetry():
    registry = [
        {"number": i, "entry_action": "resume", "state": "stopped", "human_present": False,
         "opencode_session_id": f"ses_c{i:03d}", "report": f"[ap:REP{i:03d}]" if i % 2 == 0 else None}
        for i in range(1, 10)
    ]
    registry.append({"number": 10, "entry_action": "resume", "state": "running", "human_present": False,
                     "opencode_session_id": "ses_c010", "report": None})
    # Also an earlier active row (number 2) must stay visible alongside the last 3 rows
    registry[1]["state"] = "running"
    sessions = [_session(f"ses_c{i:03d}", f"[ap:PROG01]-{i:03d} · Demo", NOW - (11 - i) * HOUR,
                         program="[ap:PROG01]", conductor_n=i) for i in range(1, 11)]
    info = {"handle": "[ap:PROG01]", "ap_core": "PROG01", "root_name": "[name: not editable] [ap:PROG01] Demo",
            "quick": False, "registry": registry, "state_lines": ["stage: implementation"], "pointers": [], "error": ""}

    class WF:
        calls = 4
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass

    def _run_classic(*, show_all=False):
        args = argparse.Namespace(running=False, program=["[ap:PROG01]"], no_workflowy=False, no_modal=True,
                                  detail=False, full=False, all=show_all, title=[], sid=[], recent=0, lines=10,
                                  conductors=3, finished=5, workers=None, bytes=5000, show_tools=False,
                                  tags=None, tab="BOOM", modal="navigator", records=False)
        with patch.object(V, "oc_sessions", return_value=sessions), \
             patch.object(V, "oc_status", return_value=(True, {"ses_c010": "busy"})), \
             patch.object(V, "Workflowy", WF), \
             patch.object(V, "load_program", new_callable=AsyncMock, return_value=info), \
             patch("oc_claude_view.inventory", return_value={"ok": True, "sessions": [], "status": {}, "note": ""}), \
             patch.object(R, "fetch_accounts", new_callable=AsyncMock,
                          return_value={"accounts": {}, "calls": 8, "notes": ["account byte budget reached"]}), \
             patch.object(R, "report_messages", return_value=[]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = asyncio.run(V.run(args))
            return rc, buf.getvalue()

    rc, out = _run_classic(show_all=False)
    assert rc == 0
    assert "=" * 10 not in out
    assert "sessions total" not in out
    assert "Claude host:" not in out
    assert "Workflowy header/modal:" not in out
    assert "Workflowy accounts:" not in out
    assert "account byte budget reached" not in out
    assert "telemetry · implementer jobs" not in out
    assert "human_present=False" not in out
    assert "report=null" not in out
    assert "+6 more earlier registry rows · --all" in out
    # Active row -002 + last 3 (-008, -009, -010) shown; -001/-003..-007 omitted
    for shown in ("-002", "-008", "-009", "-010"):
        assert f"  {shown} " in out
    for omitted in ("-001", "-003", "-007"):
        assert f"  {omitted} " not in out

    # --all shows every registry row
    rc_all, out_all = _run_classic(show_all=True)
    assert rc_all == 0
    assert "+6 more earlier registry rows" not in out_all
    assert "  -001 " in out_all and "  -007 " in out_all and "  -010 " in out_all


def test_compact_now_drops_more_uses_cap_line_and_keeps_json_agent_count(monkeypatch):
    import oc_pins
    import oc_seal_ledger
    import program_cards

    monkeypatch.setattr(oc_pins.SessionPins, "all", lambda self: {})
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: {})
    monkeypatch.setattr(N, "FINISHED_SHOWN", 1)
    _room(monkeypatch)

    sessions = [
        _session("ses_r1", "[ap:RUN001]-002 · PROGRAM · Running one", NOW - 300_000,
                 program="[ap:RUN001]", conductor_n=2),
        _session("ses_f1", "[ap:FIN001]-001 · PROGRAM · Fin one", NOW - 2 * HOUR,
                 program="[ap:FIN001]", conductor_n=1),
        _session("ses_f2", "[ap:FIN002]-001 · PROGRAM · Fin two", NOW - 3 * HOUR,
                 program="[ap:FIN002]", conductor_n=1),
        {"id": "ses_j1", "title": "▸ ⚡ quick worker · Allocator-134 · under Manager-Session-377 (metadata stamp)",
         "parentID": None, "agent": "quick-sol61-high",
         "metadata": {"quick": True, "kind": "seat", "manager_session": "377"},
         "time": {"created": NOW - HOUR, "updated": NOW - 600_000}},
        {"id": "ses_s1", "title": "Stray chat", "parentID": None, "agent": "sol",
         "metadata": None, "time": {"created": NOW - HOUR, "updated": NOW - 900_000}},
    ]
    cards_map = {"RUN001": _card(None, [], "Running one"),
                 "FIN001": _card("done", [], "Fin one"),
                 "FIN002": _card("done", [], "Fin two")}
    win = N.Window(sessions, {"ses_r1": "busy"}, True, [], "database")
    rows = N.program_rows(win, cards=_Cards(cards_map), now_ms=NOW)
    for r in rows:
        if r.kind == "program":
            r.program_kind = "full"
            r.agents = 42
            r.first = NOW - 5 * HOUR

    snap = N.NowSnapshot(NOW, "48h", [], False, win, rows, N.select_rows(rows), {}, False, {}, [])
    text = "\n".join(N.render_now(snap))
    assert "More:" not in text
    assert "full program" not in text
    assert "42 agents" not in text
    assert "· full ·" in text
    assert "+1 more finished · --all" in text
    assert "+2 more idle (1 jobs, 1 sessions) · --all" in text
    # JSON schema keeps agentCount and every existing key untouched
    wire = N.snapshot_wire(snap)
    run_entry = next(e for e in wire["entries"] if e["handle"] == "[ap:RUN001]")
    assert run_entry["agentCount"] == 42 and run_entry["programKind"] == "full"


def test_running_and_recent_lean_rows_dedupe_and_recent_defaults_to_15(monkeypatch):
    import oc_running as OR

    sessions = [
        {"id": "cc-11111111-0000-4000-8000-000000000001", "backend": "claude",
         "title": "[ap:PROG01]-002 · PROGRAM · Very long program title repeated",
         "agent": "conductor", "model": "anthropic/claude-opus-5-5#xhigh",
         "metadata": {"program": "[ap:PROG01]", "kind": "conductor", "conductor_n": 2},
         "time": {"created": NOW - HOUR, "updated": NOW},
         "claude_phase": "accepted input awaiting its result; native turn running; 2 background task(s)"},
        {"id": "ses_w11111111111", "parentID": "cc-11111111-0000-4000-8000-000000000001",
         "title": "[ap:PROG01]-002 ▸ ⚡ quick worker · [ap:SOCK01] · IMPLEMENTER · trim output",
         "agent": "quick-sol61-xhigh", "model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "xhigh"},
         "metadata": {"program": "[ap:PROG01]", "kind": "seat", "quick": True, "socket": "[ap:SOCK01]"},
         "time": {"created": NOW - HOUR, "updated": NOW}},
        {"id": "ses_j11111111111", "parentID": None,
         "title": "▸ ⚡ quick worker · Allocator-134",
         "agent": "quick-sol61-high", "model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "high"},
         "metadata": {"quick": True, "kind": "seat", "manager_session": "377", "socket": "[ap:RNNWCK]"},
         "time": {"created": NOW - HOUR, "updated": NOW}},
    ]
    active = {s["id"]: {"type": "busy" if s["id"].startswith("cc-") else "running"} for s in sessions}
    with patch("oc_claude_view.phase_note", side_effect=lambda s: ("claude: " + s["claude_phase"]) if s.get("claude_phase") else ""):
        out = OR.render_running(active, sessions, pools={s["id"]: "claude:work" for s in sessions})
    assert "Peek a session:" not in out
    assert "conductor/conductor" not in out
    assert "quick-worker/quick-sol61-xhigh" not in out
    assert "accepted input awaiting its result" not in out
    assert "claude: 2 background task(s)" in out
    assert "  cc-11111111 · busy · conductor · anthropic/claude-opus-5-5#xhigh · claude:work · -002 · +1 active child/helper · claude: 2 background task(s)" in out
    assert "· -002 ▸ [ap:SOCK01] · IMPLEMENTER · trim output" in out
    assert "socket [ap:SOCK01]" not in out  # already in title
    assert "socket [ap:RNNWCK]" not in out.splitlines()[2]  # already in Quick job header

    # run_running emits no pure-read doorbell footer
    fake_data = {"active": active, "sessions": sessions, "roots": {}, "proxy": None, "notes": [], "empty": False, "exit": 0}
    buf = io.StringIO()
    with patch.object(OR, "collect_running", new_callable=AsyncMock, return_value=fake_data), \
         patch.object(OR, "running_pool_labels", return_value={}), \
         contextlib.redirect_stdout(buf):
        rc = asyncio.run(OR.run_running(no_workflowy=True))
    assert rc == 0 and "🛎️" not in buf.getvalue() and "Peek a session:" not in buf.getvalue()

    # Bare --recent defaults to 15 and appends cap_line when more exist; --recent N still works
    seen = []
    async def fake_run(args):
        seen.append(args.recent)
        return 0
    with patch.object(V, "run", fake_run):
        for argv in (["--recent"], ["--r"], ["--recent", "--no-workflowy"], ["--recent", "7"]):
            with pytest.raises(SystemExit) as ex:
                V.main(argv)
            assert ex.value.code == 0
    assert seen == [15, 15, 15, 7]

    # run_selected prints cap_line for omitted recent entries
    many = [_session(f"ses_p{i:02d}", f"[ap:P{i:05d}]-001 · Demo {i}", NOW - i * 1000,
                     program=f"[ap:P{i:05d}]", conductor_n=1) for i in range(20)]
    args = argparse.Namespace(running=False, program=[], no_workflowy=True, no_modal=True, detail=False, full=False,
                              all=False, title=[], sid=[], recent=15, lines=10, conductors=3, finished=5,
                              workers=None, bytes=5000, show_tools=False, tags=None, tab="BOOM", modal="navigator",
                              records=False)
    buf = io.StringIO()
    with patch.object(V, "oc_sessions", return_value=many), \
         patch.object(V, "oc_status", return_value=(True, {})), \
         patch("oc_claude_view.inventory", return_value={"ok": True, "sessions": [], "status": {}, "note": ""}), \
         patch("oc_running.proxy_states", return_value=None), \
         contextlib.redirect_stdout(buf):
        rc = asyncio.run(V.run(args))
    out_recent = buf.getvalue()
    assert rc == 0 and "RECENT · 15 of 20 logical entries" in out_recent
    assert "+5 more older entries · --recent N" in out_recent


def test_asked_defaults_to_10_uses_cap_line_and_preserves_json_and_limit_zero(tmp_path, capsys):
    import oc_view_cache as C
    import oc_view_run as VR

    prog_uuid = "11111111-2222-4333-8444-555555555555"
    handle = "[ap:ASK001]"
    cache = C.Cache(prog_uuid, tmp_path / "v2", tmp_path / "scratch")
    cache.save_program({"handle": handle, "aliases": [handle]})
    long_q = "How does the bounded question history work across deltas and refreshes? " * 4
    for i in range(15):
        rec = C.question_record(
            record=f"run{i:05d}", program=prog_uuid, key=f"k{i}",
            question=f"Q{i:02d}: {long_q}", answer=f"Answer {i}",
            asked_at=1_790_000_000 + i * 60, answered_at=1_790_000_030 + i * 60,
            asker={"kind": "conductor", "session": "cc-d8def216-1888-4cb8-ad8b", "own": True},
        )
        cache.save_question(rec)

    assert VR.show_asked(handle, root=tmp_path / "v2") == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"15 stored questions about {handle}, newest first (the newest 10):"
    assert len(lines) == 12  # header + 10 rows + cap_line
    assert lines[1].startswith("run00014 · ")
    assert lines[10].startswith("run00005 · ")
    assert "cc-d8def216" not in lines[1]
    assert "· conductor own ·" in lines[1]
    # Question preview is capped at 100 chars (+ quotes + ellipsis)
    quoted = lines[1].split(' · "')[1].split('" · ')[0]
    assert quoted.endswith("…") and len(quoted) == 101
    assert lines[-1] == "+5 more older · --all"

    # --limit 0 / --all shows all 15 without cap_line
    assert VR.show_asked(handle, limit=0, root=tmp_path / "v2") == 0
    all_lines = capsys.readouterr().out.splitlines()
    assert len(all_lines) == 16 and "+5 more" not in "\n".join(all_lines)

    # --limit 0 --json (boom_bridge.py contract) keeps all 15 records with full asker.session untouched
    assert VR.show_asked(handle, limit=0, json_mode=True, root=tmp_path / "v2") == 0
    wire = json.loads(capsys.readouterr().out)
    assert len(wire) == 15 and wire[0]["runId"] == "run00014"
    assert wire[0]["asker"]["session"] == "cc-d8def216-1888-4cb8-ad8b"
    assert all("answer" not in r for r in wire)


def test_engage_trims_text_caps_workers_and_asked_keeps_json_and_every_short_command_parses(monkeypatch, tmp_path):
    import re
    import oc_engage as E
    import test_oc_engage as TE

    monkeypatch.chdir(tmp_path)
    for name in ("A", "P", "T"):
        (tmp_path / name).write_text("A literal phrase", encoding="utf-8")

    # 7 workers + 5 asked + long Purpose/Result + empty Owed
    records = {TE.COND: dict(TE.IDLE)}
    worker_sessions = []
    for i in range(7):
        sid = f"cc-00000000-0000-4000-8000-0000000001{i:02d}"
        records[sid] = dict(TE.IDLE, role="worker")
        worker_sessions.append(TE.session(sid, f"worker {i}", socket=f"[ap:WK000{i}]", updated=20 - i))
    monkeypatch.setattr(TE.oc_claude_view, "host_record", lambda sid: records.get(sid))
    win = TE.window(TE.session(TE.COND, f"{TE.PROG}-003 · Demo", updated=30), *worker_sessions)
    lk = TE.look(card={"parts": {
        "purpose": TE.stamp(text="Long purpose sentence. " * 20),
        "result": TE.stamp(text="Long result body. " * 20, state="running"),
        "owed": TE.stamp(items=["none"]),
    }, "source": "workflowy", "error": None})
    asked = [{"runId": f"r{i:031d}", "answeredAt": 1795600000 + i,
              "asker": {"kind": "fork", "session": "cc-abcdef123456"},
              "question": f"Question {i}?", "answer": "Ans.", "size": 4, "nodes": []} for i in range(5)]

    card = TE.card_for(lk, win, asked=asked)
    # build_card / --json schema untouched: still 7 workers (up to 8), 5 asked, all 9 moves with full OC_SH
    assert len(card["workers"]) == 7 and len(card["asked"]) == 5 and len(card["moves"]) == 9
    assert all(m["command"].startswith(E.OC_SH) for m in card["moves"] if m["open"])

    lines = E.card_lines(card)
    text = "\n".join(lines)
    assert "closed · " not in text
    assert f"  oc.sh = {E.OC_SH}" in lines
    assert text.count(E.OC_SH) == 1
    assert "+2 more workers · --all" in text
    assert "+2 more asked · --all" in text
    assert "Owed:" not in text  # empty Owed: none omitted
    assert "Long purpose sentence. " * 10 not in text
    assert "Long result body. " * 15 not in text

    # Every short `oc.sh ...` command printed in card_lines expands with the launcher line and parses cleanly
    launcher = next(l.split("oc.sh = ", 1)[1] for l in lines if l.startswith("  oc.sh = "))
    cmds = [m.group(1) for l in lines if " · `oc.sh " in l for m in [re.search(r"`(oc\.sh [^`]+)`", l)] if m]
    assert len(cmds) == 7
    for cmd in cmds:
        TE.parse(cmd.replace("oc.sh ", launcher + " ", 1), monkeypatch)

    # --all lifts worker and asked caps
    all_text = "\n".join(E.card_lines(card, show_all=True))
    assert "+2 more workers" not in all_text and "+2 more asked" not in all_text
    assert all(f"[ap:WK000{i}]" in all_text for i in range(7))

    # Multi-program: show_launcher=False suppresses repeated launcher line on 2nd+ programs
    second = "\n".join(E.card_lines(card, show_launcher=False))
    assert E.OC_SH not in second and "  oc.sh = " not in second
