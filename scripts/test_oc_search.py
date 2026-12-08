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
