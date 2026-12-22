"""Retained live D2 tests for History readonly WAL/mmap snapshots, oc_claude_view malformed-record
and prefix-filter metadata reads, oc_peek.render_window, and oc.sh reader launcher fast-path.

Pre-D2 engine.meta / oc_meta / test_oc_claude_view / oc_search SQLite-pipeline / adapters.agy_transcript /
live-failure-falls-back-to-History tests are retired; D2 Room-first reader and History coverage lives in
test_oc_search.py, test_oc_search_live_display_only.py, test_oc_history.py, test_history_restore.py,
and test_claude_transcript_path_only.py.
"""
from __future__ import annotations

import os
from pathlib import Path
import shlex
import sqlite3
import subprocess

import pytest

import oc_claude_view as C
import oc_history as h
import oc_history_settings
import oc_peek as peek

UUID = "11111111-2222-4333-8444-555555555555"
EID = "cc-" + UUID
CC = "claude:" + EID
SID = "ses_test_oc_copies"
OC = "opencode:" + SID
MS = 1_790_858_096_789


@pytest.fixture
def archived_pair():
    settings = oc_history_settings.load()
    con = h.open_archive(settings.archive_path)
    try:
        claude_reduced = h.Reduced(
            turns=[
                h.turn("user", MS, "Initial prompt", "u-1"),
                h.turn("assistant", MS + 1, "Reply text.", "a-1"),
            ],
            created_at=MS,
            last_at=MS + 1,
            witness=h.compact({"kind": "claude-transcript", "ino": 1, "mtime_ns": 1, "size": 1, "last_uuid": "a-1"}),
        )
        claude_row = h._archive_row(
            CC, "claude", EID, None, claude_reduced,
            title="[ap:ABC123]-001 Claude fixture",
            source_json=h.compact({"kind": "claude_transcript"}),
        )
        h.write_session(con, claude_row, claude_reduced, settings=settings)

        oc_info = {"id": SID, "title": "[ap:ABC123]-001 OC fixture", "time": {"created": MS, "updated": MS + 3}}
        oc_reduced = h.reduce_opencode(oc_info, [
            {"id": "ask-1", "type": "user", "text": "Dan rules: uniquely archived steer", "time": {"created": MS}},
            {"id": "answer-1", "type": "assistant", "content": [
                {"type": "text", "text": "answer from History"},
                {"type": "tool", "name": "shell", "callID": "call-1", "state": {
                    "status": "completed", "input": {"command": "uniquely archived command"},
                    "content": [{"type": "text", "text": "SECRET OUTPUT"}]}}], "time": {"created": MS + 1}},
            {"id": "idle-1", "type": "idle", "outcome": "succeeded", "time": {"created": MS + 2}},
            {"id": "notice-1", "type": "synthetic", "text": '<shell id="s">\nSECRET NOTICE OUTPUT',
             "time": {"created": MS + 3}},
        ])
        oc_row = h._archive_row(
            OC, "opencode", SID, None, oc_reduced,
            title="[ap:ABC123]-001 OC fixture",
            source_json=h.compact({"kind": "opencode_api"}),
        )
        h.write_session(con, oc_row, oc_reduced, settings=settings)
        con.execute("UPDATE sessions SET pruned_at=?", (MS,))
        con.commit()
        yield con, settings
    finally:
        con.close()


def test_f15_malformed_records_and_metadata_stay_readable(archived_pair):
    con, _settings = archived_pair
    for record in (None, [], {"type": "attachment", "attachment": {"type": "queued_command", "prompt": 2}},
                   {"type": "attachment", "attachment": {"type": "queued_command", "prompt": ""}}):
        assert C.transcript_messages([record]) == []
    con.execute("UPDATE sessions SET source_json='[]'")
    con.commit()
    rows = C.archived_sessions(set())
    assert {r["id"] for r in rows} == {SID, EID}
    assert all(r["title"] and r["time"]["created"] for r in rows)


def test_history_window_has_no_fabricated_tokens_and_preserves_finish(archived_pair, capsys):
    con, _settings = archived_pair
    _row, turns = h.stored_turns(con, OC)
    messages = C.history_messages(turns)
    peek.render_window(messages, list(range(len(messages))), "io", None)
    out = capsys.readouterr().out
    assert "tokens in=" not in out and "cost=" not in out and "finish=succeeded" in out
    assert "SECRET OUTPUT" not in out and "<shell id=" in out


def test_readonly_archive_preserves_wal_and_snapshot_isolation(archived_pair):
    """Readonly archive opens preserve WAL mode, snapshot isolation, and the write refusal boundary."""
    writer, settings = archived_pair
    path = Path(settings.archive_path)
    assert Path(str(path) + "-wal").stat().st_size > 0
    con = h.open_archive(path, readonly=True)
    try:
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        con.execute("BEGIN")
        old = con.execute("SELECT title FROM sessions WHERE key=?", (OC,)).fetchone()[0]
        assert h.stored_turns(con, OC)[1][0]["id"] == "ask-1"
        writer.execute("UPDATE sessions SET title=? WHERE key=?", ("new committed title", OC))
        writer.commit()
        assert con.execute("SELECT title FROM sessions WHERE key=?", (OC,)).fetchone()[0] == old
        con.execute("ROLLBACK")
        assert con.execute("SELECT title FROM sessions WHERE key=?", (OC,)).fetchone()[0] == "new committed title"
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            con.execute("UPDATE sessions SET title=? WHERE key=?", ("must not write", OC))
        assert con.execute("PRAGMA table_info(sessions)").fetchall()
    finally:
        con.close()


@pytest.mark.parametrize("prefix,expected", [("ses_test", [SID]), ("SES_", []), ("ses_%", []), ("ses_[t]", [])])
def test_history_metadata_prefix_is_literal_case_sensitive_and_live_excluding(archived_pair, prefix, expected):
    assert [s["id"] for s in C.archived_sessions(set(), _sid=prefix, _prefix=True)] == expected
    assert C.archived_sessions({SID}, _sid=prefix, _prefix=True) == []


@pytest.mark.parametrize("name,args,setup", [
    ("search", ["--grep", "needle"], False),
    ("peek", ["--sid", EID, "--index"], False),
    ("peek", ["--index", "--sid=" + EID, "--original"], False),
    ("peek", ["--grep=--sid", "--sid=" + EID], False),
    ("peek", ["[ap:ABC123]", "--worker", "all"], True),
    ("peek", ["--sid", EID, "[ap:ABC123]"], True),
    ("peek", ["--grep", "--sid", "--index"], True),
    ("peek", ["--grep=--sid", "--index"], True),
    ("peek", ["--sid", EID, "--sid", EID], True),
    ("peek", ["--sid=", "--index"], True),
    ("peek", ["--unknown", "--sid", EID], True),
])
def test_reader_launcher_fast_path_preserves_args_cwd_exit_and_program_setup(tmp_path, name, args, setup):
    """Run exact launcher bytes on synthetic siblings/interpreters, never a host or real Python script."""
    from test_published_source_fixture import write_bound_snapshot_manifest

    snap, caller = tmp_path / "snap", tmp_path / "caller"
    root = snap / "scripts"
    root.mkdir(parents=True)
    caller.mkdir()
    write_bound_snapshot_manifest(snap)
    launcher = root / "oc.sh"
    launcher.write_bytes(Path(peek.__file__).with_name("oc.sh").read_bytes())
    (root / ("oc_" + name + ".py")).write_text("synthetic script placeholder\n", encoding="utf-8")
    fake = root / "python"
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$U5_ARGV"\n'
                    'printf "%s" "$PWD" > "$U5_CWD"\n'
                    'printf "%s" "${U5_SETUP_RAN:-no}" > "$U5_SETUP"\nexit 23\n',
                    encoding="utf-8")
    fake.chmod(0o700)
    (root / "_oc_wsl_env.sh").write_text("export PY=" + shlex.quote(str(fake)) + "\n"
                                         "export U5_SETUP_RAN=yes\ncd " + shlex.quote(str(root)) + "\n",
                                         encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("WORKFLOWY_")}
    env.update(OC_PY=str(fake), U5_ARGV=str(tmp_path / "argv"), U5_CWD=str(tmp_path / "cwd"),
               U5_SETUP=str(tmp_path / "setup"))
    run = subprocess.run(["bash", str(launcher), name, *args], cwd=caller, env=env, capture_output=True, timeout=10)
    assert run.returncode == 23 and not run.stdout and not run.stderr
    assert (tmp_path / "argv").read_text().splitlines() == [
        "-X", "utf8", str(root / "_oc_cli_run.py"), str(root / ("oc_" + name + ".py")), *args]
    assert (tmp_path / "cwd").read_text() == str(caller)
    assert (tmp_path / "setup").read_text() == ("yes" if setup else "no")


def test_transcript_messages_carries_claude_persisted_output_path_into_metadata():
    import oc_claude_view

    records = [
        {
            "type": "assistant",
            "uuid": "a1",
            "timestamp": "2026-12-22T10:00:00Z",
            "message": {
                "id": "msg1",
                "model": "claude-opus-5-6",
                "content": [
                    {"type": "tool_use", "id": "tu1", "name": "mcp__workflowy__node", "input": {"verb": "read"}},
                ],
            },
        },
        {
            "type": "user",
            "uuid": "u1",
            "timestamp": "2026-12-22T10:00:01Z",
            "toolUseResult": {
                "persistedOutputPath": "/home/u/.claude/tool-results/tu1.txt",
                "persistedOutputSize": 91234,
            },
            "message": {
                "content": [{"type": "tool_result", "tool_use_id": "tu1", "content": "preview", "is_error": False}],
            },
        },
    ]
    msgs = oc_claude_view.transcript_messages(records)
    tool_parts = [p for p in msgs[0]["content"] if p["type"] == "tool"]
    assert tool_parts[0]["state"]["metadata"] == {
        "truncated": True,
        "outputPath": "/home/u/.claude/tool-results/tu1.txt",
        "stubTotalBytes": 91234,
    }
