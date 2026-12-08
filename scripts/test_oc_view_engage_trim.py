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


def test_all_program_verbose_caps_running_keeps_all_needs_you_and_uses_compact_blocks(monkeypatch):
    import oc_pins
    import oc_seal_ledger
    import program_cards

    monkeypatch.setattr(oc_pins.SessionPins, "all", lambda self: {})
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: {})
    monkeypatch.setattr(N, "VERBOSE_SHOWN", 5)
    monkeypatch.setattr(N, "VERBOSE_MIN_RUNNING", 2)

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
    monkeypatch.setattr(N, "window_inventory", lambda cut_ms, programs=(): win)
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
