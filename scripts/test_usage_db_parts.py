"""OpenCode 2.4.2's split message parts in the usage ledger: from 2.4.2 an assistant row's parts (text, reasoning,
tool calls) live in `session_part` and the row's own `content` is `[]`. The ledger must read them back exactly as
OpenCode does (parts in ordinal order, ahead of any inline content), so a split session ingests to the same rows
and fields as its inline twin (turns and tool_calls, calls' tool names and first output, telemetry's steps for the
phase stamps); an older inline session keeps its rows and its change signature; a part added or rewritten under an
unchanged message row is seen; calls stored blind are re-read once. Fixtures are shaped like real 2.4.2 rows."""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_telemetry  # noqa: E402
import usage_db_sources  # noqa: E402
import usage_db_turns as T  # noqa: E402
from usage_db_sources import ingest_opencode, open_source  # noqa: E402
from usage_db_store import connect  # noqa: E402

T0 = 1_796_011_427_376   # ms: 2026-11-30, after the 2.4.2 upgrade
NEW, OLD = "ses_dd5607a3bffehybatEyIikToH0", "ses_dd7646878ffeJLKFUk6W0x4Kxs"

# OpenCode 2.4.2's own DDL (packages/core/src/database/migration/20261029002625_session_part.ts and the live table).
MESSAGE_SQL = ("CREATE TABLE session_message (id text PRIMARY KEY, session_id text NOT NULL, type text NOT NULL, "
               "seq integer NOT NULL, time_created integer NOT NULL, time_updated integer NOT NULL, data text NOT NULL)")
PART_SQL = ("CREATE TABLE session_part (message_id text NOT NULL, session_id text NOT NULL, ordinal integer NOT NULL, "
            "type text NOT NULL, call_id text, time_created integer NOT NULL, time_updated integer NOT NULL, "
            "data text NOT NULL, CONSTRAINT session_part_pk PRIMARY KEY(message_id, ordinal))")
PART_INDEX = "CREATE INDEX session_part_session_message_idx ON session_part (session_id, message_id, ordinal)"


def assistant(created, *, finish="tool-calls", streamed=900, completed=2_200):
    return {"time": {"created": created, "firstToken": created + 800, "streamed": created + streamed,
                     "completed": created + completed},
            "agent": "quick-ds41ollama-flash", "model": {"id": "deepseek-v4.1-flash", "providerID": "ollama-cloud",
                                                        "variant": "max"},
            "content": [], "snapshot": {"start": "792eac6f", "end": "792eac6f", "files": []},
            "finish": finish, "rawFinish": finish.replace("-", "_"), "cost": 0.0042,
            "tokens": {"input": 27652, "output": 105, "reasoning": 0, "cache": {"read": 0, "write": 0}}}


def tool(call_id, name, value, created, *, status="completed", meta=None, output="ok", native=False):
    state = {"status": status, "input": value}
    if status == "error":
        state["error"] = {"type": "tool.execution", "message": output}
    else:
        state["content"] = [{"type": "text", "text": output}]
        state["metadata"] = {"truncated": False, **(meta or {})}
    part = {"type": "tool", "id": call_id, "name": name, "executed": False, "state": state,
            "time": {"created": created, "ran": created + 50, "completed": created + 1_080}}
    if native:
        part["native"] = {"itemID": "fc_" + call_id}
    return part


def reasoning(text, created):
    return {"type": "reasoning", "text": text, "native": {"reasoningField": "reasoning_content"},
            "time": {"created": created, "completed": created + 450}}


def leg(t0, sid):
    """(message id, type, data, parts) of one quick worker's leg, shaped like ses_dd5607a3…'s rows."""
    stamp = {"v": 1, "kind": "launch", "sender": "cc-71ead759-70fe-445f-b6f0-43d7d18dac42", "sender_kind": "conductor",
             "leg": 1, "socket": "9f6728ac-7048-42f3-89a8-17a1bb8003cc"}
    p = sid[-6:]
    return [
        (f"msg_{p}0", "user", {"metadata": {"stamp": stamp}, "time": {"created": t0},
                               "text": f"You are a QUICK WORKER (session {sid}) in program [ap:6MU3WV]."}, None),
        (f"msg_{p}1", "assistant", assistant(t0 + 9), [
            {"type": "text", "text": "I'll start by reading my socket's note — my prompt."},
            tool(f"call_{p}read", "workflowy_node", {"verb": "read", "params": {"node_handle": "9f6728ac"}},
                 t0 + 1_031)]),
        (f"msg_{p}2", "assistant", assistant(t0 + 3_000), [
            reasoning("Now the edit.", t0 + 3_800),
            tool(f"call_{p}edit", "edit", {"filePath": "/r/static/a.js", "oldString": "x", "newString": "y"},
                 t0 + 3_900, meta={"files": ["/r/static/a.js"]}, native=True)]),
        (f"msg_{p}3", "assistant", assistant(t0 + 6_000), [
            tool(f"call_{p}test", "shell", {"command": "bash scripts/run_tests.sh scripts/test_a.py", "workdir": "/r"},
                 t0 + 6_900, meta={"exit": 1, "status": "completed"}, output="1 failed\nExit code: 1"),
            tool(f"call_{p}bg", "shell", {"command": "sleep 60 && pytest -q", "background": True},
                 t0 + 6_901, meta={"shellID": "sh_" + p, "pid": 4242}),
            tool(f"call_{p}err", "read", {"filePath": "/r/missing.txt"}, t0 + 6_902, status="error",
                 output="File not found")]),
        (f"msg_{p}4", "synthetic", {"metadata": {"source": "shell", "shellID": "sh_" + p, "state": "completed",
                                                 "exit": 0}, "time": {"created": t0 + 70_000},
                                    "text": f'<background-result kind="shell" id="sh_{p}" state="completed" '
                                            'command="sleep 60 && pytest -q">'}, None),
        (f"msg_{p}5", "assistant", assistant(t0 + 71_000, finish="stop"), [
            reasoning("All done.", t0 + 71_800), {"type": "text", "text": "Done: the Result is in the socket."}]),
        (f"msg_{p}6", "idle", {"time": {"created": t0 + 74_000}, "outcome": "succeeded"}, None),
    ]


def write_source(path, sessions, *, parts_table):
    """An opencode.db: each (sid, rows, shape) session stored 'split' (2.4.2: content [] plus session_part rows) or
    'inline' (before 2.4.2: the parts in the row's own content)."""
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE session_v2 (id text PRIMARY KEY, metadata text, agent text, time_created integer, "
                "time_updated integer)")
    con.execute(MESSAGE_SQL)
    if parts_table:
        con.execute(PART_SQL)
        con.execute(PART_INDEX)
    for sid, rows, shape in sessions:
        newest = 0
        for seq, (mid, typ, data, parts) in enumerate(rows):
            created = data["time"]["created"]
            updated = data["time"].get("completed") or created
            body = data if parts is None else {**data, "content": [] if shape == "split" else parts}
            con.execute("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)",
                        (mid, sid, typ, seq * 10 + 4, created, updated, json.dumps(body)))
            if parts is not None and shape == "split":
                for ordinal, part in enumerate(parts):
                    clock = part.get("time") or {}
                    put_part(con, mid, sid, ordinal, part, clock.get("created") or created + ordinal,
                             clock.get("completed") or created + ordinal)
            newest = max(newest, updated)
        con.execute("INSERT INTO session_v2 VALUES (?,?,?,?,?)",
                    (sid, json.dumps({"quick": True}), "quick-ds41ollama-flash", rows[0][2]["time"]["created"], newest))
    con.commit()
    con.close()


def put_part(con, mid, sid, ordinal, part, created, updated):
    con.execute("INSERT OR REPLACE INTO session_part VALUES (?,?,?,?,?,?,?,?)",
                (mid, sid, ordinal, part["type"], part.get("id") if part["type"] == "tool" else None, created, updated,
                 json.dumps(part)))


def rows_of(db, table, sid):
    return [tuple(r) for r in db.execute(f"SELECT * FROM {table} WHERE session_id=? ORDER BY id", (sid,))]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.split_path, self.inline_path = self.root / "oc-2.4.2.db", self.root / "oc-2.3.db"
        # The 2.4.2 database holds a split session and an older inline one; its twin holds both inline, no table.
        write_source(self.split_path, [(NEW, leg(T0, NEW), "split"), (OLD, leg(T0 - 40_000_000, OLD), "inline")],
                     parts_table=True)
        write_source(self.inline_path, [(NEW, leg(T0, NEW), "inline"), (OLD, leg(T0 - 40_000_000, OLD), "inline")],
                     parts_table=False)
        self.ledgers = []

    def tearDown(self):
        for db in self.ledgers:
            db.close()
        self.tmp.cleanup()

    def ledger(self, name):
        db = connect(self.root / f"{name}.sqlite")
        self.ledgers.append(db)
        return db

    def turns(self, db, path, since=T0 / 1000 - 86400):
        with open_source(path) as source:
            receipt = T.ingest_turns(db, source, {}, self.root / "no-projects", None, since, T0 / 1000 + 3600)
        db.commit()
        return receipt


class TurnsAndToolCalls(Base):
    def test_a_split_session_ingests_to_exactly_its_inline_twin_s_rows(self):
        split, inline = self.ledger("split"), self.ledger("inline")
        self.turns(split, self.split_path)
        self.turns(inline, self.inline_path)
        for table in ("tool_calls", "turns"):
            self.assertEqual(rows_of(split, table, NEW), rows_of(inline, table, NEW), table)
        calls = {r[2]: dict(zip(T.TOOL_COLUMNS, r)) for r in rows_of(split, "tool_calls", NEW)}
        p = NEW[-6:]
        self.assertEqual(len(calls), 5)
        self.assertEqual(json.loads(calls[f"call_{p}test"]["input"])["command"], "bash scripts/run_tests.sh scripts/test_a.py")
        self.assertEqual((calls[f"call_{p}test"]["exit_status"], calls[f"call_{p}test"]["exit_code"]), ("ok", 1))
        self.assertEqual(calls[f"call_{p}err"]["exit_status"], "error")
        self.assertEqual(json.loads(calls[f"call_{p}edit"]["edited_paths"]), ["/r/static/a.js"])
        bg = calls[f"call_{p}bg"]
        self.assertEqual((bg["background"], bg["run_id"], bg["notice_at"]), (1, "sh_" + p, (T0 + 70_000) / 1000))
        self.assertTrue(all(c["started_at"] and c["ended_at"] for c in calls.values()))
        state = split.execute("SELECT turns, tool_calls FROM turns_ingest_state WHERE session_id=?", (NEW,)).fetchone()
        self.assertEqual(tuple(state), (len(rows_of(inline, "turns", NEW)), 5))

    def test_an_inline_session_keeps_its_rows_and_its_signature_beside_split_ones(self):
        split, inline = self.ledger("split"), self.ledger("inline")
        self.turns(split, self.split_path)
        self.turns(inline, self.inline_path)
        for table in ("tool_calls", "turns"):
            self.assertEqual(rows_of(split, table, OLD), rows_of(inline, table, OLD), table)
        signatures = [db.execute("SELECT signature FROM turns_ingest_state WHERE session_id=?", (OLD,)).fetchone()[0]
                      for db in (split, inline)]
        self.assertEqual(signatures[0], signatures[1])
        self.assertRegex(signatures[0], r"^opencode:\d+:\d+:\d+$")

    def test_a_part_added_or_rewritten_under_an_unchanged_row_re_ingests_the_session(self):
        db = self.ledger("split")
        self.turns(db, self.split_path)
        self.assertEqual(self.turns(db, self.split_path), {})            # nothing changed: nothing rebuilt
        p, mid = NEW[-6:], f"msg_{NEW[-6:]}5"
        con = sqlite3.connect(self.split_path)
        late = tool(f"call_{p}late", "shell", {"command": "git push origin usage-parts-299"}, T0 + 72_000,
                    status="error", output="rejected")
        put_part(con, mid, NEW, 2, late, T0 + 72_000, T0 + 72_100)       # a part added; the message row untouched
        con.commit()
        again = self.turns(db, self.split_path)
        self.assertEqual((again["opencode_sessions"], again["tool_calls"]), (1, 6))
        self.assertEqual(db.execute("SELECT exit_status FROM tool_calls WHERE call_id=?", (f"call_{p}late",)).fetchone()[0],
                         "error")
        late["state"] = {"status": "completed", "input": late["state"]["input"],
                         "content": [{"type": "text", "text": "pushed"}], "metadata": {"exit": 0, "truncated": False}}
        put_part(con, mid, NEW, 2, late, T0 + 72_000, T0 + 72_900)       # the same part rewritten
        con.commit()
        con.close()
        self.assertEqual(self.turns(db, self.split_path)["opencode_sessions"], 1)
        row = db.execute("SELECT exit_status, exit_code FROM tool_calls WHERE call_id=?", (f"call_{p}late",)).fetchone()
        self.assertEqual(tuple(row), ("ok", 0))


class Calls(Base):
    def calls(self, db, path, since, until):
        with open_source(path) as source:
            receipt = ingest_opencode(db, source, since, until)
        db.commit()
        return receipt

    def fields(self, db, sid):
        return [tuple(r) for r in db.execute(
            "SELECT id, tool_count, tool_names, first_output_ms, timestamp, duration_ms, streamed_duration_ms FROM calls "
            "WHERE session_id=? ORDER BY id", (sid,))]

    def test_tool_names_and_first_output_come_from_the_parts_as_from_inline_content(self):
        split, inline = self.ledger("split"), self.ledger("inline")
        window = (T0 / 1000 - 86400 * 2, T0 / 1000 + 3600)
        self.calls(split, self.split_path, *window)
        self.calls(inline, self.inline_path, *window)
        for sid in (NEW, OLD):
            self.assertEqual(self.fields(split, sid), self.fields(inline, sid), sid)
        by_id = {r[0]: r for r in self.fields(split, NEW)}
        p = NEW[-6:]
        self.assertEqual(json.loads(by_id[f"opencode:msg_{p}3"][2]), ["shell", "shell", "read"])
        self.assertEqual(by_id[f"opencode:msg_{p}2"][3], 800)            # the reasoning part's start
        self.assertIsNone(by_id[f"opencode:msg_{p}1"][3])                # a text part first: no clock, never a guess

    def test_parts_come_before_any_inline_content_as_opencode_reads_them(self):
        con = sqlite3.connect(self.split_path)
        mid = f"msg_{NEW[-6:]}1"
        data = json.loads(con.execute("SELECT data FROM session_message WHERE id=?", (mid,)).fetchone()[0])
        data["content"] = [tool("call_inline", "glob", {"pattern": "*.py"}, T0 + 2_000)]
        con.execute("UPDATE session_message SET data=? WHERE id=?", (json.dumps(data), mid))
        con.commit()
        con.close()
        db = self.ledger("split")
        self.calls(db, self.split_path, T0 / 1000 - 60, T0 / 1000 + 3600)
        names = db.execute("SELECT tool_names FROM calls WHERE id=?", ("opencode:" + mid,)).fetchone()[0]
        self.assertEqual(json.loads(names), ["workflowy_node", "glob"])

    def test_calls_stored_without_their_parts_are_re_read_once(self):
        db = self.ledger("split")
        # The build before this reader saw parts stored every split call with no tools (the parts table ignored).
        with mock.patch.object(usage_db_sources, "has_parts", return_value=False, create=True):
            self.calls(db, self.split_path, T0 / 1000 - 60, T0 / 1000 + 3600)
        blind = db.execute("SELECT count(*) FROM calls WHERE session_id=? AND tool_count=0", (NEW,)).fetchone()[0]
        self.assertEqual(blind, 4)                                       # what OpenCode 2.4.2 cost the ledger
        later = (T0 / 1000 + 3 * 3600, T0 / 1000 + 5 * 3600)            # a window long past those calls
        self.calls(db, self.split_path, *later)
        p = NEW[-6:]
        names = dict(db.execute("SELECT id, tool_names FROM calls WHERE session_id=?", (NEW,)).fetchall())
        self.assertEqual(json.loads(names[f"opencode:msg_{p}3"]), ["shell", "shell", "read"])
        self.assertEqual(json.loads(names[f"opencode:msg_{p}5"]), [])
        before = [tuple(r) for r in db.execute("SELECT * FROM calls ORDER BY id")]
        third = self.calls(db, self.split_path, T0 / 1000 + 5 * 3600, T0 / 1000 + 7 * 3600)
        self.assertNotIn("parts_reread_since", third)                    # once only
        self.assertEqual([tuple(r) for r in db.execute("SELECT * FROM calls ORDER BY id")], before)


class Telemetry(Base):
    """The phase stamps' steps (oc_telemetry.load_opencode) and the panes' change probe."""

    def steps(self, path, sid, cached=None):
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return oc_telemetry.load_opencode(con, sid, cached)
        finally:
            con.close()

    def test_split_steps_equal_the_inline_twin_s(self):
        for sid in (NEW, OLD):
            split, _how = self.steps(self.split_path, sid)
            inline, _how = self.steps(self.inline_path, sid)
            self.assertEqual(split["steps"], inline["steps"], sid)
        calls = [c["tool"] for s in split["steps"] for c in s.get("calls") or ()]
        self.assertTrue(calls)

    def test_a_rewritten_part_invalidates_the_cached_parse_and_the_probe(self):
        first, how = self.steps(self.split_path, NEW)
        self.assertEqual(how, "read")
        cached = json.loads(json.dumps(first))                           # the cache's JSON round trip
        self.assertEqual(self.steps(self.split_path, NEW, cached)[1], "cached")
        con = sqlite3.connect(self.split_path)
        inv = SimpleNamespace(con=con)
        probe = oc_telemetry.probe(inv, {"sid": NEW, "backend": "opencode"})
        p, mid = NEW[-6:], f"msg_{NEW[-6:]}3"
        part = json.loads(con.execute("SELECT data FROM session_part WHERE message_id=? AND ordinal=0", (mid,)).fetchone()[0])
        part["state"]["metadata"]["exit"] = 0
        put_part(con, mid, NEW, 0, part, T0 + 6_900, T0 + 80_000)       # the message row untouched
        con.commit()
        self.assertNotEqual(oc_telemetry.probe(inv, {"sid": NEW, "backend": "opencode"}), probe)
        old_probe = oc_telemetry.probe(inv, {"sid": OLD, "backend": "opencode"})
        con.close()
        self.assertEqual(len(old_probe), 3)                              # an inline session's probe is unchanged
        again, how = self.steps(self.split_path, NEW, cached)
        self.assertNotEqual(how, "cached")
        self.assertEqual(again["steps"], self.steps(self.split_path, NEW)[0]["steps"])
        test_call = next(c for s in again["steps"] for c in s.get("calls") or () if c.get("cmd", "").startswith("bash"))
        self.assertNotIn("shell_exit", test_call)                        # the rewritten exit 0, not the cached 1
        old, _how = self.steps(self.split_path, OLD)
        self.assertNotIn("parts", old)
        self.assertEqual(self.steps(self.split_path, OLD, json.loads(json.dumps(old)))[1], "cached")


if __name__ == "__main__":
    unittest.main()
