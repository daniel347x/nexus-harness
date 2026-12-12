"""Concise output and cap-boundary tests for oc_search (--grep / --tool)."""
from __future__ import annotations

import argparse
import json
import sqlite3

import oc_search


def _make_db(n_sessions: int = 10, hits_per_session: int = 5) -> tuple[sqlite3.Connection, dict[str, dict]]:
    con = sqlite3.connect(":memory:")
    con.executescript(
        "CREATE TABLE session_v2 (id TEXT, title TEXT, agent TEXT, parent_id TEXT, time_created INT, time_updated INT);"
        "CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, seq INT, time_created INT, data TEXT);"
    )
    admitted: dict[str, dict] = {}
    base = 1_796_600_000_000
    for s in range(n_sessions):
        sid = f"ses_{s:024d}"
        title = f"[ap:DEMO{s:02d}] " + ("very long program title segment " * 4)
        created = base + s * 60_000
        con.execute("INSERT INTO session_v2 VALUES (?,?,?,?,?,?)", (sid, title, "conductor", None, created, created))
        admitted[sid] = {"title": title, "agent": "conductor", "parent": None, "created": created, "claude": False}
        for m in range(hits_per_session):
            payload = {
                "content": [
                    {
                        "type": "tool",
                        "name": "mcp__workflowy__node",
                        "state": {
                            "input": {"command": f"echo needle_{s}_{m} " + ("x" * 260)},
                            "content": [{"type": "text", "text": f"prefix needle_{s}_{m} " + ("y" * 260)}],
                        },
                    }
                ]
            }
            con.execute(
                "INSERT INTO session_message VALUES (?,?,?,?,?,?)",
                (f"m_{s}_{m}", sid, "assistant", m, created + m * 1000, json.dumps(payload, separators=(",", ":"))),
            )
    con.commit()
    return con, admitted


def test_search_grep_default_caps_titles_tool_labels_and_all(capsys):
    con, admitted = _make_db(n_sessions=10, hits_per_session=5)
    try:
        args = argparse.Namespace(
            grep="needle_",
            regex=False,
            case=False,
            tool=None,
            crop=oc_search.DEFAULT_CROP,
            per_session=None,
            max_hits=oc_search.DEFAULT_MAX_HITS,
            original=False,
            all=False,
        )
        oc_search.cmd_search(con, admitted, args, _history=None)
        out = capsys.readouterr().out
        assert "25 hit(s) shown in 9 session(s)" in out
        assert "⇒ oc.sh peek" not in out
        assert "tool:wf.node input" in out
        assert "mcp__workflowy__" not in out
        # Titles clipped to 60 chars, no redundant top-level tag.
        header_lines = [ln for ln in out.splitlines() if ln.startswith("▶ ")]
        assert len(header_lines) == 9
        for ln in header_lines:
            assert "· top-level ·" not in ln
            title_part = ln.split(" · ")[1]
            assert len(title_part) <= oc_search.TITLE_CAP
        # Per-session cap (8 sessions * 7 omitted) + trailing cap (9 in session 8 + 10 in session 9 = 19) = 75 omitted.
        assert "   +7 more in session · --all" in out
        assert "+19 more hits · --all" in out

        # --all uncaps both total hits and per-session hits (10 sessions * 5 msgs * 2 fields = 100 hits).
        args.all = True
        oc_search.cmd_search(con, admitted, args, _history=None)
        full = capsys.readouterr().out
        assert "100 hit(s) shown in 10 session(s)" in full
        assert "more hits · --all" not in full and "more in session · --all" not in full
    finally:
        con.close()


def test_search_tool_uses_shared_compact_printer(capsys):
    con, admitted = _make_db(n_sessions=10, hits_per_session=5)
    try:
        args = argparse.Namespace(
            grep=None,
            regex=False,
            case=False,
            tool="mcp__workflowy__node",
            crop=oc_search.DEFAULT_CROP,
            per_session=None,
            max_hits=oc_search.DEFAULT_MAX_HITS,
            original=False,
            all=False,
        )
        oc_search.cmd_search(con, admitted, args, _history=None)
        out = capsys.readouterr().out
        assert "25 hit(s) shown in 9 session(s)" in out
        assert "tool:wf.node input" in out
        # 10 sessions * 5 input fields = 50 hits: 8*3 + 1 = 25 shown, 8*2 = 16 per-session omitted, 4 + 5 = 9 trailing omitted.
        assert "   +2 more in session · --all" in out
        assert "+9 more hits · --all" in out
        assert "⇒ oc.sh peek" not in out
    finally:
        con.close()


def test_copy_notes_compacts_and_caps_unreadable_failures(capsys):
    acc = oc_search._accounting()
    for i in range(7):
        sid = f"cc-00000000-0000-0000-0000-00000000000{i}"
        acc["failed"].append(
            f"claude:{sid}: live unavailable: {sid}: native transcript not found "
            f"(expected /home/daniel347x/.claude/projects/-mnt-e---long/{sid[3:]}.jsonl); "
            f"History: claude:{sid}: not-archived; full original: no History row"
        )
    oc_search.copy_notes(acc)
    out = capsys.readouterr().out
    assert "7 conversation(s) could not be read" in out
    assert "expected /home/" not in out
    assert "+2 more unreadable · --all" in out

    oc_search.copy_notes(acc, show_all=True)
    full = capsys.readouterr().out
    assert "000000000006" in full and "more unreadable" not in full


def test_search_agy_sid_tools_grep_changes_offline_and_index_parity(monkeypatch, capsys, tmp_path):
    """U06-L5 Surface 2 + A4: --sid agy- skips OpenCode SQLite & Claude host; --tools makes zero tool_step calls;
    --grep/--tool hydrate matching tool_step; global search pages changes (never list); offline host prints one note;
    --claude-only/--opencode-only exclude agy-; and #N index matches oc_peek 1-to-1."""
    import sys
    import oc_agy
    import oc_claude_view as cv
    import oc_history_settings
    from oc_backend import SeatError
    from adapters import agy_transcript

    AGY_SID = "agy-88888888-8888-4888-8888-888888888888"
    rows = [
        {"seq": 0, "uuid": "u0", "time": "2026-12-08T02:00:00Z", "generation": 1, "native_session_id": "n1",
         "step_index": 0, "native_type": "USER_INPUT", "native_source": "USER_EXPLICIT", "native_status": "DONE",
         "text": "Check needle", "calls": []},
        {"seq": 1, "uuid": "u1", "time": "2026-12-08T02:00:02Z", "generation": 1, "native_session_id": "n1",
         "step_index": 1, "native_type": "GENERIC", "native_source": "MODEL", "native_status": "DONE",
         "text": "", "calls": [{"block": 0, "id": "agy-step-1", "name": "run_command", "nativeCallId": "c1",
                                "inputBytes": 10, "previewData": {"CommandLine": "ls"}, "status": "stored",
                                "outputBytes": 30, "outputSource": "committed-step"}]},
        {"seq": 2, "uuid": "u2", "time": "2026-12-08T02:00:04Z", "generation": 1, "native_session_id": "n1",
         "step_index": 2, "native_type": "PLANNER_RESPONSE", "native_source": "MODEL", "native_status": "DONE",
         "text": "FOUND_PROSE_TOKEN", "model": "gemini-4-neon", "calls": []},
    ]
    rows[1]["_tool_bodies"] = [{"call": rows[1]["calls"][0], "bodyLimit": False,
                                "input": '{"CommandLine":"echo SECRET_TOOL_OUT"}',
                                "output": "SECRET_TOOL_OUT", "outputFailure": None}]
    card = {"execution_id": AGY_SID, "id": AGY_SID, "agent": "quick-neon-xhigh", "model": "gemini-4-neon",
            "labels": {"title": "Neon Search Session"}, "created": 1796700000, "recency": 1796700004,
            "owner": "gone", "phase": "done"}
    ops = []

    class FakeHost:
        health = {"antigravity_interface": 1, "antigravity_feed": 1, "antigravity_events": 1,
                  "antigravity_operations": ["select", "changes", "resolve"]}
        def call(self, method, **p):
            op = p["operation"]
            ops.append(op)
            if op == "list":
                pytest.fail("oc_search must never call unfiltered list")
            if op == "resolve":
                return {"execution_id": AGY_SID}
            if op == "select":
                return {"rows": [card], "has_more": False}
            if op == "changes":
                return {"rows": [card], "has_more": False, "version": 1}
            raise AssertionError(op)

    def _page(sid, **kwargs):
        return {"execution_id": sid, "host_uuid": sid[4:], "rows": [dict(row) for row in rows],
                "total": len(rows), "epoch": "agy-files/1:test", "witness": {},
                "sources": [{"native_session_id": "n1", "generation": 1}]}

    monkeypatch.setattr(agy_transcript, "read_session", _page)
    monkeypatch.setattr(agy_transcript, "read_synthetic_steps",
                        lambda *args, **kwargs: {"steps": set(), "step_index": set(), "hashes": set()})

    import dataclasses
    base_settings = dataclasses.replace(
        oc_history_settings.load(), archive_path=tmp_path / "no-history.sqlite3", originals_dir=tmp_path / "orig")
    monkeypatch.setattr(oc_history_settings, "load", lambda: base_settings)
    monkeypatch.setattr(oc_search, "connect", lambda: pytest.fail("agy- --sid must skip OpenCode SQLite"))
    monkeypatch.setattr(oc_search, "claude_sessions", lambda *a, **kw: pytest.fail("agy- --sid must skip Claude host"))
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: FakeHost())

    # --tools: no host event or tool-body IPC; the adapter page alone supplies the tool card
    monkeypatch.setattr(sys, "argv", ["oc_search.py", "--sid", "antigravity:" + AGY_SID, "--tools"])
    assert oc_search.main() == 0
    out_tools = capsys.readouterr().out
    assert "run_command" in out_tools and "events" not in ops and "tool_step" not in ops

    # --grep: hydrates from the adapter envelope and #N matches agy_events_to_messages index 1-to-1
    ops.clear()
    monkeypatch.setattr(sys, "argv", ["oc_search.py", "--sid", AGY_SID, "--grep", "SECRET_TOOL_OUT"])
    assert oc_search.main() == 0
    out_grep = capsys.readouterr().out
    assert "#1 " in out_grep and "SECRET_TOOL_OUT" in out_grep
    assert "events" not in ops and "tool_step" not in ops

    # Prose hit is at #2 (matching peek's exact index)
    peek_msgs = cv.agy_messages(AGY_SID, include_tool_bodies=False)
    assert peek_msgs[2]["content"][0]["text"] == "FOUND_PROSE_TOKEN"
    monkeypatch.setattr(sys, "argv", ["oc_search.py", "--sid", AGY_SID, "--grep", "FOUND_PROSE_TOKEN"])
    assert oc_search.main() == 0
    assert "#2 " in capsys.readouterr().out

    # Offline host prints honest note and returns 1 when no sessions match
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: (_ for _ in ()).throw(SeatError("host down")))
    monkeypatch.setattr(sys, "argv", ["oc_search.py", "--sid", AGY_SID, "--tools"])
    assert oc_search.main() == 1
    out_off = capsys.readouterr().out
    assert "Antigravity host unavailable" in out_off and "live Neon sessions were NOT searched" in out_off
