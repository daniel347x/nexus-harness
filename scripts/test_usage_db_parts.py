"""OpenCode's message parts in the rebuilt v7 usage ledger.

From v7 an OpenCode session is read over its HTTP API only: `opencode_records.read_usage_delta(request=...)` pages
`GET /api/session/:id/message`, and each assistant message carries its parts (text, reasoning, tool) in its own
`content` list. Three readers consume those same parts: `usage_db_sources.ingest_opencode` builds the ledger's calls,
turns and tool_calls; `usage_db_turns.opencode_facts` builds the structural facts; `oc_telemetry.load_steps` builds the
steps the phase stamps read. The on-disk reader (`open_source`, `session_part`, `has_parts`), `ingest_turns` and
`oc_telemetry.probe` are gone, so this file tests the parts through the transport and those three readers.

Fixtures are shaped like real 2.4.2 rows: a tool part carries its clock on the part and on its state, a synthetic
background-result message names its run, and an assistant's parts are ordered text → reasoning → tool."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_telemetry  # noqa: E402
import opencode_records  # noqa: E402
import usage_db_sources  # noqa: E402
import usage_db_turns as T  # noqa: E402
from usage_db_sources import ingest_opencode  # noqa: E402
from usage_db_store import connect  # noqa: E402

T0 = 1_796_011_427_376            # ms: 2026-11-30
SID = "ses_dd5607a3bffehybatEyIikToH0"


def assistant(created, *, finish="tool-calls", streamed=900, completed=2_200):
    return {"id": None, "type": "assistant",
            "time": {"created": created, "firstToken": created + 800,
                     "streamed": created + streamed, "completed": created + completed},
            "agent": "quick-ds41ollama-flash",
            "model": {"id": "deepseek-v4.1-flash", "providerID": "ollama-cloud", "variant": "max"},
            "content": [], "finish": finish, "cost": 0.0042,
            "tokens": {"input": 27652, "output": 105, "reasoning": 0, "cache": {"read": 0, "write": 0}}}


def tool(call_id, name, value, created, *, status="completed", meta=None, output="ok"):
    clock = {"created": created, "ran": created + 50, "completed": created + 1_080}
    state = {"status": status, "input": value, "time": clock}
    if status == "error":
        state["error"] = {"type": "tool.execution", "message": output}
    else:
        state["content"] = [{"type": "text", "text": output}]
        state["metadata"] = {"truncated": False, **(meta or {})}
    return {"type": "tool", "id": call_id, "name": name, "executed": False, "state": state, "time": clock}


def reasoning(text, created):
    return {"type": "reasoning", "text": text, "native": {"reasoningField": "reasoning_content"},
            "time": {"created": created, "completed": created + 450}}


def conversation(sid=SID, t0=T0):
    """One quick worker's leg: a launch, three working messages and the background receipt, then the close."""
    p = sid[-6:]
    rows = [
        {"id": f"msg_{p}0", "type": "user", "time": {"created": t0},
         "text": f"You are a QUICK WORKER (session {sid}) in program [ap:6MU3WV]."},
        {**assistant(t0 + 9), "id": f"msg_{p}1", "content": [
            {"type": "text", "text": "I'll start by reading my socket's note — my prompt.", "time": {"created": t0 + 9}},
            tool(f"call_{p}read", "workflowy_node", {"verb": "read", "params": {"node_handle": "9f6728ac"}},
                 t0 + 1_031)]},
        {**assistant(t0 + 3_000), "id": f"msg_{p}2", "content": [
            reasoning("Now the edit.", t0 + 3_800),
            tool(f"call_{p}edit", "edit", {"filePath": "/r/static/a.js", "oldString": "x", "newString": "y"},
                 t0 + 3_900, meta={"files": ["/r/static/a.js"]})]},
        {**assistant(t0 + 6_000), "id": f"msg_{p}3", "content": [
            tool(f"call_{p}test", "shell", {"command": "bash scripts/run_tests.sh scripts/test_a.py", "workdir": "/r"},
                 t0 + 6_900, meta={"exit": 1, "status": "completed"}, output="1 failed\nExit code: 1"),
            tool(f"call_{p}bg", "shell", {"command": "sleep 60 && pytest -q", "background": True},
                 t0 + 6_901, meta={"shellID": "sh_" + p, "pid": 4242}),
            tool(f"call_{p}err", "read", {"filePath": "/r/missing.txt"}, t0 + 6_902, status="error",
                 output="File not found")]},
        {"id": f"msg_{p}4", "type": "synthetic",
         "metadata": {"source": "shell", "shellID": "sh_" + p, "state": "completed", "exit": 0},
         "time": {"created": t0 + 70_000},
         "text": f'<background-result kind="shell" id="sh_{p}" state="completed" command="sleep 60 && pytest -q">'},
        {**assistant(t0 + 71_000, finish="stop"), "id": f"msg_{p}5", "content": [
            reasoning("All done.", t0 + 71_800),
            {"type": "text", "text": "Done: the Result is in the socket.", "time": {"created": t0 + 71_900}}]},
        {"id": f"msg_{p}6", "type": "idle", "time": {"created": t0 + 74_000}, "outcome": "succeeded"},
    ]
    return rows


class Transport:
    """OpenCode's message API over one append-only conversation: ordered pages behind opaque cursors, single-message
    reads.

    A page answers `cursor.next`, the id of its last message (None on an empty page), so a saved mark's cursor resumes
    the conversation after that message and a message appended later is still seen."""

    def __init__(self, messages, *, sid=SID, session=None):
        self.messages = list(messages)
        self.sid = sid
        self.session = session if session is not None else {"id": sid, "fork": None,
                                                            "time": {"created": self.messages[0]["time"]["created"]}}
        self.paths: list[str] = []
        self.status = None
        self.vanish: set[str] = set()

    def __call__(self, path):
        self.paths.append(path)
        if self.status is not None:
            return self.status, {"error": {"message": f"HTTP {self.status}"}}
        parsed = urlparse(path)
        parts = parsed.path.strip("/").split("/")
        if parts == ["api", "session", unquote(self.sid)]:
            return 200, {"data": self.session}
        if parts[:4] != ["api", "session", unquote(self.sid), "message"]:
            raise AssertionError(f"unexpected transport path {path}")
        if len(parts) > 4:
            mid = unquote(parts[4])
            found = next((m for m in self.messages if m["id"] == mid), None)
            if found is None or mid in self.vanish:
                return 404, {"error": {"message": f"message not found: {mid}"}}
            return 200, {"data": found}
        query = parse_qs(parsed.query)
        limit = int(query.get("limit", [str(opencode_records.DEFAULT_PAGE_LIMIT)])[0])
        if "cursor" in query:
            after = query["cursor"][0]
            start = next((n + 1 for n, m in enumerate(self.messages) if m["id"] == after), len(self.messages))
        else:
            start = 0
        page = self.messages[start:start + limit]
        return 200, {"data": page, "cursor": {"next": page[-1]["id"] if page else None}}


class Room:
    """A Room answering this file's two reads in the strict `_answer` shape: `purge` and `proxy_exchanges`."""

    def __init__(self, *, purged=False):
        self.purged = purged

    def purge(self, sid):
        return {"ok": True, "as_of": 1_800_000_000.0, "data": {"session_id": sid,
                                                             "state": "purged" if self.purged else "live"},
                "error": None}

    def proxy_exchanges(self, sid, *, wire_account_kind=None, states=None, refusal_statuses=None, tx=None):
        del wire_account_kind, states, refusal_statuses, tx
        return {"ok": True, "as_of": 1_800_000_000.0, "items": [], "has_more": False, "next_cursor": None,
                "data": {"count": 0, "items": []}, "error": None}


def _row(db, table, id_):
    found = db.execute(f"SELECT * FROM {table} WHERE id=?", (id_,)).fetchone()
    return dict(found) if found is not None else None


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.messages = conversation()
        self.transport = Transport(self.messages)
        self.db = connect(self.root / "usage.sqlite")
        self.db.execute("INSERT INTO ingest_sessions(session_id, engine, discovered_at) VALUES (?,?,?)",
                        (SID, "opencode", T0 / 1000 - 60))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def ingest(self, transport=None, room=None):
        receipt = ingest_opencode(self.db, room or Room(), request=transport or self.transport)
        self.db.commit()
        return receipt

    def paths(self):
        return [urlparse(p).path + ("?" + urlparse(p).query if urlparse(p).query else "") for p in self.transport.paths]


class LedgerRows(Base):
    """usage_db_sources.ingest_opencode: calls, turns and tool_calls from the parts the API returns."""

    def test_a_sessions_parts_ingest_into_calls_turns_and_tool_calls(self):
        receipt = self.ingest()
        self.assertEqual(receipt["errors"], [])
        self.assertEqual((receipt["sessions"], receipt["calls"]), (1, 4))
        p = SID[-6:]
        calls = {r["id"]: dict(r) for r in self.db.execute("SELECT * FROM calls WHERE session_id=?", (SID,))}
        self.assertEqual(set(calls), {f"opencode:msg_{p}{n}" for n in (1, 2, 3, 5)})
        first = calls[f"opencode:msg_{p}1"]
        # A call's row is the assistant message's own accounting, never its parts' bodies.
        self.assertEqual((first["provider"], first["model"], first["thinking_level"]),
                         ("ollama-cloud", "deepseek-v4.1-flash", "max"))
        self.assertEqual((first["input_uncached"], first["cache_read"], first["output"], first["context_tokens"]),
                         (27652, 0, 105, 27652))
        self.assertEqual((first["duration_ms"], first["streamed_duration_ms"], first["first_output_ms"]),
                         (2_200, 900, 800))
        self.assertEqual((first["call_kind"], first["is_final"], first["order_closed"]), ("assistant", 1, 1))

        turns = {r["id"]: dict(r) for r in self.db.execute("SELECT * FROM turns WHERE session_id=?", (SID,))}
        self.assertEqual(set(turns), {f"opencode:{SID}:msg_{p}0", f"opencode:{SID}:msg_{p}4"})
        self.assertEqual((turns[f"opencode:{SID}:msg_{p}0"]["kind"], turns[f"opencode:{SID}:msg_{p}0"]["at"]),
                         ("user", T0 / 1000))
        receipt_turn = turns[f"opencode:{SID}:msg_{p}4"]
        self.assertEqual(receipt_turn["kind"], "synthetic")
        self.assertIn('background-result kind="shell"', receipt_turn["text"])

        tool_rows = {r["call_id"]: dict(r) for r in
                     self.db.execute("SELECT * FROM tool_calls WHERE session_id=?", (SID,))}
        self.assertEqual(set(tool_rows), {f"call_{p}{n}" for n in ("read", "edit", "test", "bg", "err")})
        self.assertEqual(tool_rows[f"call_{p}edit"]["started_at"], (T0 + 3_950) / 1000)
        self.assertEqual(tool_rows[f"call_{p}edit"]["ended_at"], (T0 + 4_980) / 1000)
        self.assertEqual(json.loads(tool_rows[f"call_{p}edit"]["edited_paths"]), ["/r/static/a.js"])
        self.assertEqual((tool_rows[f"call_{p}edit"]["call_row"], tool_rows[f"call_{p}edit"]["exit_status"]),
                         (f"opencode:msg_{p}2", "ok"))

    def test_a_failing_tool_and_a_missing_file_are_stored_as_error_rows(self):
        self.ingest()
        p = SID[-6:]
        rows = {r["call_id"]: dict(r) for r in self.db.execute("SELECT * FROM tool_calls")}
        self.assertEqual((rows[f"call_{p}test"]["exit_status"], rows[f"call_{p}test"]["exit_code"]), ("ok", 1))
        self.assertEqual(rows[f"call_{p}err"]["exit_status"], "error")
        self.assertIsNone(rows[f"call_{p}err"]["exit_code"])
        self.assertEqual(rows[f"call_{p}err"]["tool"], "read")

    def test_a_background_shell_is_settled_by_the_notice_that_names_its_run(self):
        self.ingest()
        p = SID[-6:]
        bg = dict(self.db.execute("SELECT * FROM tool_calls WHERE call_id=?", (f"call_{p}bg",)).fetchone())
        self.assertEqual((bg["background"], bg["run_id"], bg["notice_at"]), (1, "sh_" + p, (T0 + 70_000) / 1000))
        self.assertEqual((bg["exit_status"], bg["exit_code"]), ("ok", 0))
        # OpenCode's shell notice names the run; a subagent notice never settles a tool call.
        self.assertEqual(T.OC_NOTICE_ID.match('<background-result kind="shell" id="sh_x" state="failed">').groups(),
                         ("sh_x", "failed"))
        self.assertIsNone(T.OC_NOTICE_ID.match('<background-result kind="subagent" sessionID="ses_C" state="x">'))
        self.assertEqual(opencode_records.OC_NOTICE_ID.match('<shell id="sh_y" state="completed">').groups(),
                         ("sh_y", "completed"))

    def test_turns_ingest_state_is_gone_and_the_mark_is_the_only_read_position(self):
        self.ingest()
        names = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn("turns_ingest_state", names)
        mark = dict(self.db.execute("SELECT * FROM ingest_sessions WHERE session_id=?", (SID,)).fetchone())
        self.assertEqual((mark["fork_checked"], mark["mark_message_id"]),
                         (1, f"msg_{SID[-6:]}6"))
        self.assertEqual(mark["mark_cursor_next"], self.messages[-1]["id"])
        self.assertIsNone(mark["fold_anchor_id"])


class Reads(Base):
    """The transport is the only source: pages, cursors, the saved mark, and a reverted mark."""

    def test_a_second_read_resumes_from_the_saved_mark_and_changes_nothing(self):
        self.ingest()
        before = [tuple(r) for r in self.db.execute("SELECT * FROM calls ORDER BY id")]
        self.transport.paths.clear()
        again = self.ingest()
        self.assertEqual((again["calls"], again["calls_changed"], again["turns_changed"],
                          again["tool_calls_changed"]), (0, 0, 0, 0))
        self.assertEqual(again["http_calls"], 2)          # the mark and the page after it
        self.assertEqual([urlparse(p).path for p in self.transport.paths],
                         [f"/api/session/{SID}/message/msg_{SID[-6:]}6",
                          f"/api/session/{SID}/message"])
        self.assertEqual(parse_qs(urlparse(self.transport.paths[1]).query)["cursor"],
                         [self.messages[-1]["id"]])
        self.assertNotIn("order", parse_qs(urlparse(self.transport.paths[1]).query))
        self.assertEqual([tuple(r) for r in self.db.execute("SELECT * FROM calls ORDER BY id")], before)

    def test_a_message_added_after_the_mark_is_the_only_one_ingested(self):
        self.ingest()
        late = assistant(T0 + 100_000, finish="stop")
        late["id"] = f"msg_{SID[-6:]}7"
        late["content"] = [{"type": "text", "text": "one more", "time": {"created": T0 + 100_000}}]
        self.transport.messages.append(late)
        again = self.ingest()
        self.assertEqual((again["calls"], again["calls_changed"]), (1, 1))
        self.assertEqual(_row(self.db, "calls", f"opencode:msg_{SID[-6:]}7")["timestamp"], (T0 + 100_000) / 1000)

    def test_a_vanished_mark_rescans_the_whole_conversation(self):
        self.ingest()
        self.transport.vanish.add(f"msg_{SID[-6:]}6")          # the mark itself is gone: a revert
        receipt = self.ingest()
        self.assertEqual(receipt["errors"], [])
        # The rescan re-reads every message and keeps the rows it can still see.
        self.assertEqual(receipt["calls"], 4)
        self.assertEqual(self.db.execute("SELECT count(*) FROM calls WHERE session_id=?", (SID,)).fetchone()[0], 4)
        self.assertEqual(self.db.execute("SELECT count(*) FROM tool_calls WHERE session_id=?", (SID,)).fetchone()[0], 5)

    def test_a_purged_session_settles_its_rows_and_says_so(self):
        self.ingest(room=Room(purged=True))
        rows = [dict(r) for r in self.db.execute("SELECT final_reason, is_final FROM calls WHERE session_id=?", (SID,))]
        self.assertEqual({(r["final_reason"], r["is_final"]) for r in rows}, {("purged", 1)})

    def test_a_transport_failure_is_named_and_writes_nothing(self):
        self.transport.status = 500
        receipt = self.ingest()
        self.assertEqual(receipt["sessions"], 0)
        self.assertEqual(len(receipt["errors"]), 1)
        self.assertIn("opencode_read_failed", receipt["errors"][0]["error"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM calls").fetchone()[0], 0)
        mark = dict(self.db.execute("SELECT * FROM ingest_sessions WHERE session_id=?", (SID,)).fetchone())
        self.assertIsNone(mark["mark_message_id"])


class FactsAndSteps(Base):
    """The same parts through usage_db_turns.opencode_facts and oc_telemetry.load_steps."""

    def steps(self):
        inv = oc_telemetry.Inventory(room=Room(), request=self.transport)
        try:
            return oc_telemetry.load_steps(inv, {"sid": SID, "engine": "opencode"})
        finally:
            inv.close()

    def test_opencode_facts_read_the_same_parts_as_the_ledger(self):
        facts = T.opencode_facts(SID, {"metadata": {}, "time": {"created": T0}}, self.messages)
        self.assertEqual([(r["kind"], r["input_id"]) for r in facts["turns"]],
                         [("launch", f"msg_{SID[-6:]}0"), ("notice", f"msg_{SID[-6:]}4")])
        p = SID[-6:]
        calls = {c["call_id"]: c for c in facts["tool_calls"]}
        self.assertEqual(set(calls), {f"call_{p}{n}" for n in ("read", "edit", "test", "bg", "err")})
        self.assertEqual((calls[f"call_{p}edit"]["started_at"], calls[f"call_{p}edit"]["ended_at"]),
                         (T0 + 3_950, T0 + 4_980))
        self.assertEqual(calls[f"call_{p}edit"]["edited_paths"], json.dumps(["/r/static/a.js"]))
        bg = calls[f"call_{p}bg"]
        self.assertEqual((bg["background"], bg["run_id"], bg["notice_at"], bg["exit_code"]),
                         (1, "sh_" + p, T0 + 70_000, 0))
        self.assertEqual((calls[f"call_{p}test"]["exit_status"], calls[f"call_{p}test"]["exit_code"]), ("ok", 1))
        self.assertEqual(calls[f"call_{p}err"]["exit_status"], "error")
        self.assertEqual(facts["warnings"], {})

    def test_the_facts_write_into_the_v7_ledger_as_idempotent_rows(self):
        facts = T.opencode_facts(SID, {"metadata": {}, "time": {"created": T0}}, self.messages)
        first = T.write_rows(self.db, SID, facts, "live")
        self.assertEqual((first["turns"], first["tool_calls"]), (2, 5))
        rows = {r["id"]: dict(r) for r in self.db.execute("SELECT id, kind, input_id, source FROM turns")}
        self.assertEqual(rows[f"{SID}:turn:0"]["kind"], "launch")
        self.assertEqual(rows[f"{SID}:turn:0"]["input_id"], f"msg_{SID[-6:]}0")
        self.assertEqual({r["source"] for r in rows.values()}, {"live"})
        self.assertEqual(T.write_rows(self.db, SID, facts, "live")["changed"], 0)

    def test_load_steps_carries_the_parts_into_the_stamp_clocks(self):
        steps, how = self.steps()
        self.assertEqual(how, "read")
        self.assertEqual([s["k"] for s in steps],
                         ["user", "assistant", "assistant", "assistant", "synthetic", "assistant", "idle"])
        edit_step = steps[2]
        self.assertEqual([p["type"] for p in edit_step["clock"]["parts"]], ["reasoning", "tool"])
        reasoning_part = edit_step["clock"]["parts"][0]
        self.assertEqual(reasoning_part["completed"] - reasoning_part["created"], 450)
        # A reasoning part is a clock, never a body in the steps.
        self.assertNotIn("reasoning_content", json.dumps(edit_step))
        tests, background, missing = steps[3]["calls"]
        self.assertEqual([c["tool"] for c in steps[3]["calls"]], ["shell", "shell", "read"])
        self.assertEqual((tests["shell_exit"], tests["wd"]), (1, "/r"))
        self.assertEqual(tests["cmd"], "bash scripts/run_tests.sh scripts/test_a.py")
        self.assertEqual(background["background_job"], "sh_" + SID[-6:])
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["path"], "/r/missing.txt")

    def test_the_synthetic_receipt_is_a_wake_with_its_run_state_and_exit(self):
        steps, _how = self.steps()
        wake = steps[4]
        self.assertEqual(wake["k"], "synthetic")
        self.assertEqual(wake["wake"], {"shellID": "sh_" + SID[-6:], "state": "completed", "exit": 0})
        # The close message's text parts are clocks and prose, never tool calls.
        self.assertEqual(steps[5]["calls"], [])
        self.assertEqual(sum(len(s.get("calls") or ()) for s in steps), 5)

    def test_the_rebuilt_readers_are_the_only_source(self):
        for gone in ("open_source", "has_parts", "ingest_turns", "backfill_turns", "host_receipts"):
            self.assertFalse(hasattr(usage_db_sources, gone), gone)
            self.assertFalse(hasattr(T, gone), gone)
        for gone in ("load_opencode", "probe", "load_claude"):
            self.assertFalse(hasattr(oc_telemetry, gone), gone)


if __name__ == "__main__":
    unittest.main()
