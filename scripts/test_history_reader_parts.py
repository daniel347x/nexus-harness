"""The search, NOW and story database readers see OpenCode 2.4.2 parts just like inline content."""
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_search as search
import oc_view_now as now
import oc_view_story as story

SID = "ses_parts"
T0 = 1_796_011_427_000


@pytest.fixture(params=["split", "inline", "inline_without_table"])
def history_db(request, tmp_path, monkeypatch):
    """The same conversation stored in split or old inline form, including an empty parts table."""
    path = tmp_path / "opencode.db"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE session_message (id text PRIMARY KEY, session_id text NOT NULL, "
                       "type text NOT NULL, seq integer NOT NULL, time_created integer NOT NULL, "
                       "time_updated integer NOT NULL, data text NOT NULL)")
    if request.param != "inline_without_table":
        connection.execute("CREATE TABLE session_part (message_id text NOT NULL, session_id text NOT NULL, "
                           "ordinal integer NOT NULL, type text NOT NULL, call_id text, time_created integer NOT NULL, "
                           "time_updated integer NOT NULL, data text NOT NULL, PRIMARY KEY (message_id, ordinal))")
    tool = {"type": "tool", "id": "call_shell", "name": "shell", "executed": False,
            "state": {"status": "completed", "input": {"command": "echo split input"},
                      "content": [{"type": "text", "text": "split output"}], "metadata": {"exit": 0}},
            "time": {"created": T0 + 1100, "ran": T0 + 1150, "completed": T0 + 1200}}
    opening = [{"type": "text", "text": "The split opening."},
               {"type": "reasoning", "text": "The split reasoning."}, tool]
    rows = [
        ("ask", "user", T0, {"text": "Read the history."}, []),
        ("opening", "assistant", T0 + 1000, {"content": []}, opening),
        ("shell_done", "synthetic", T0 + 1500, {"text": "Shell completed."}, []),
        ("final", "assistant", T0 + 2000, {"content": [{"type": "text", "text": "Inline tail."}]},
         [{"type": "text", "text": "The split final."}]),
    ]
    expected, raw = [], []
    for seq, (mid, kind, created, data, parts) in enumerate(rows):
        value = {"id": mid, "time": {"created": created}, **data}
        full = {**value, "content": [*parts, *value.get("content", [])]} if parts else value
        stored = value if request.param == "split" else full
        encoded = json.dumps(stored, separators=(",", ":"))
        connection.execute("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)",
                           (mid, SID, kind, seq, created, created, encoded))
        if request.param == "split":
            # Deliberately insert out of order: the stored ordinal owns the order.
            for ordinal, part in reversed(list(enumerate(parts))):
                payload = {**part, "type": "wrong"}  # The row's type wins over data.type.
                connection.execute("INSERT INTO session_part VALUES (?,?,?,?,?,?,?,?)",
                                   (mid, SID, ordinal, part["type"], part.get("id"), created, created,
                                    json.dumps(payload)))
        expected.append({**full, "type": kind})
        raw.append(encoded)
    connection.commit()
    monkeypatch.setattr(now, "_connect", lambda: connection)
    import oc_history_settings
    monkeypatch.setattr(oc_history_settings, "load", lambda: SimpleNamespace(archive_path=tmp_path / "missing.db"))
    yield connection, expected, raw, request.param
    connection.close()


def test_search_reads_parts_before_literal_prefilter_and_counts_tools(history_db, capsys):
    connection, expected, raw, shape = history_db
    admitted = {SID: {"title": "Parts fixture", "agent": "worker", "parent": None, "created": T0}}
    search.cmd_tools(connection, admitted, False, _history=None)
    tools = capsys.readouterr().out
    assert "shell" in tools and "1 calls" in tools
    rows = list(search.messages(connection, [SID], None, _history=None))
    assert [{**json.loads(row[4]), "type": row[2]} for row in rows] == expected
    if shape != "split":
        assert [row[4] for row in rows] == raw  # No-parts callers retain the exact stored JSON bytes.
    args = SimpleNamespace(grep="split output", regex=False, case=False, tool=None,
                           crop=220, per_session=5, max_hits=60, original=False)
    search.cmd_search(connection, admitted, args, _history=None)
    hits = capsys.readouterr().out
    assert "#1 " in hits and "[assistant/tool:shell output]" in hits and "split output" in hits
    # Reasoning, text and compact tool-name prefilters must also see the reconstructed content.
    for needle in ("split reasoning", "split opening"):
        assert list(search.messages(connection, [SID], needle, _history=None))
    args.grep, args.tool = None, "shell"
    search.cmd_search(connection, admitted, args, _history=None)
    assert "split input" in capsys.readouterr().out


def test_now_reads_newest_parts_with_existing_type_filter_and_limit(history_db):
    _, expected, _, _ = history_db
    assert now._db_messages(SID, ("assistant",), 2) == [expected[3], expected[1]]
    assert now._db_messages(SID, ("assistant",), 1) == [expected[3]]
    assert now._db_messages(SID, None, 4) == list(reversed(expected))


@pytest.mark.parametrize("mode", ["full", "hour", "lead"])
def test_story_reads_parts_in_full_hour_and_round_lead_in(history_db, mode):
    _, expected, _, _ = history_db
    since = (T0 + 1700) / 1000
    if mode == "lead":
        messages, complete = story._round_lead_in(SID, since)
        assert complete
        assert messages == expected[:3]
    elif mode == "hour":
        assert story._native_messages(SID, since=since) == expected[3:]
    else:
        assert story._native_messages(SID) == expected
