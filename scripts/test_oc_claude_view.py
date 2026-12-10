"""Offline contracts for Claude Code sessions in the observers (oc_claude_view, the boom, peek, search).

No Claude host, OpenCode server or Workflowy: host records and native transcript records are fixtures shaped like
the live ones (host `list` summary rows; Claude Code JSONL records, one per content block).
"""
import argparse
import asyncio
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_backend
import oc_claude_view as C
import oc_common
import oc_peek
import oc_running
import oc_search
import oc_view as V
import oc_view_reports as R
from engine.meta.rules import ViewEntries

T0 = 1_792_000_000          # epoch seconds
CONDUCTOR = "cc-11111111-1111-4111-8111-111111111111"
SUCCESSOR = "cc-22222222-2222-4222-8222-222222222222"
WORKER = "cc-33333333-3333-4333-8333-333333333333"


def stamp(seconds):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(T0 + seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def record(eid, *, role="conductor", agent="conductor", labels=None, program="[ap:PROG01]", socket=None, parent=None,
           launched=0, activity=50, **state):
    base = {"execution_id": eid, "native_uuid": eid[3:], "role": role, "agent": agent, "program": program,
            "socket": socket, "parent": parent, "owning_conductor": None, "labels": labels or {},
            "requested_model": "claude-opus-5-5", "requested_effort": "xhigh", "first_launched_at": T0 + launched,
            "last_activity_at": T0 + activity, "state": "ready", "owner": "host", "native_session_state": "idle",
            "native_state_required": True, "last_input_uuid": "u-1", "pending_message_uuids": [],
            "background_tasks": {}, "pending_escalations": []}
    base.update(state)
    return base


def assistant(mid, at, *blocks, stop="tool_use"):
    return [{"type": "assistant", "timestamp": stamp(at), "isSidechain": False,
             "message": {"id": mid, "model": "claude-opus-5-5", "stop_reason": stop, "content": [b],
                         "usage": {"input_tokens": 2, "output_tokens": 9, "cache_read_input_tokens": 100}}}
            for b in blocks]


def user(at, content, **extra):
    return {"type": "user", "timestamp": stamp(at), "isSidechain": False, "uuid": f"u{at}",
            "message": {"role": "user", "content": content}, **extra}


def result(at, tool_id, text, error=False):
    return user(at, [{"type": "tool_result", "tool_use_id": tool_id, "content": [{"type": "text", "text": text}],
                      "is_error": error}])


def notification(at):
    return user(at, "<task-notification> worker done </task-notification>", promptSource="system",
                turnOrigin="task_notification", origin={"kind": "task-notification"})


def conductor_transcript():
    """Ignition → a tool step whose two calls interleave with their results → the closing text after the
    successor's creation (t=40) → a background wake-up at t=60 with its own text."""
    return [
        {"type": "queue-operation", "operation": "enqueue", "timestamp": stamp(1)},
        user(1, "You are the CONDUCTOR. Ignition."),
        {"type": "attachment", "timestamp": stamp(1), "attachment": {"type": "date"}},
        user(1, "meta reminder", isMeta=True),
        *assistant("msg_a", 2, {"type": "thinking", "thinking": "plan"},
                   {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "date"}})[:2],
        result(3, "t1", "Fri"),
        *assistant("msg_a", 3, {"type": "tool_use", "id": "t2", "name": "mcp__workflowy__node", "input": {"verb": "read"}}),
        result(4, "t2", "boom", error=True),
        *assistant("msg_b", 30, {"type": "text", "text": "Seating the successor."},
                   {"type": "tool_use", "id": "t3", "name": "Bash", "input": {"command": "oc_launch"}}),
        result(41, "t3", "seated"),
        *assistant("msg_c", 45, {"type": "text", "text": "Handed off to -002.\nState saved."}, stop="end_turn"),
        {"type": "api-request-blob", "hash": "x"},
        notification(60),
        *assistant("msg_d", 61, {"type": "text", "text": "late wake-up text"}, stop="end_turn"),
        user(70, "Dan rules: carry on."),
    ]


class Transcript(unittest.TestCase):
    def test_blocks_merge_by_response_and_tool_results_complete_their_calls(self):
        msgs = C.transcript_messages(conductor_transcript(), agent="conductor")
        self.assertEqual([m["type"] for m in msgs], ["user", "assistant", "assistant", "assistant", "synthetic",
                                                    "assistant", "user"])
        first = msgs[1]
        self.assertEqual([c["type"] for c in first["content"]], ["reasoning", "tool", "tool"])
        tools = V.msg_tools(first)
        self.assertEqual([(t["name"], t["status"], t["output"]) for t in tools],
                         [("Bash", "completed", "Fri"), ("mcp__workflowy__node", "error", "boom")])
        self.assertEqual(tools[1]["error"], "boom")
        self.assertEqual(first["finish"], "tool-calls")
        self.assertEqual(first["agent"], "conductor")
        self.assertEqual(oc_common.msg_created(first), (T0 + 2) * 1000)
        closing = msgs[3]
        self.assertEqual((closing["finish"], closing["time"]["completed"]), ("stop", (T0 + 45) * 1000))
        self.assertEqual(V.msg_text(closing), "Handed off to -002.\nState saved.")
        self.assertEqual(V.msg_text(msgs[4]), "<task-notification> worker done </task-notification>")
        self.assertEqual(oc_common.msg_tokens(closing)["cache"]["read"], 100)

    def test_handoff_final_and_wake_ups_read_as_for_opencode(self):
        msgs = C.transcript_messages(conductor_transcript())
        final, wakes = R.final_of_handoff_turn(msgs, (T0 + 40) * 1000)
        self.assertEqual((final, wakes), ("Handed off to -002.\nState saved.", 1))

    def test_transcript_file_found_from_the_record_or_the_projects_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "-home-x"
            folder.mkdir()
            path = folder / (CONDUCTOR[3:] + ".jsonl")
            path.write_text("\n".join(json.dumps(r) for r in conductor_transcript()) + "\n{\"partial", encoding="utf-8")
            with patch.dict(C._records, {CONDUCTOR: record(CONDUCTOR, native_transcript_path_expected=str(path))}):
                self.assertEqual(len(C.messages(CONDUCTOR)), 7)
            with patch.object(C, "PROJECTS", Path(tmp)), patch.dict(C._records, {CONDUCTOR: record(CONDUCTOR)}):
                self.assertEqual(C.transcript_path(CONDUCTOR, C._records[CONDUCTOR]), path)
            with patch.object(C, "PROJECTS", Path(tmp) / "none"), patch.dict(C._records, {WORKER: record(WORKER)}):
                with self.assertRaises(RuntimeError):
                    C.messages(WORKER)


def card_row(row):
    """Real Catalog flat card row built through card_writer.claude_card (no private phase tree)."""
    from claude_headless.card_writer import claude_card
    resident = int(row.get("owner") in ("host", "draining"))
    card1 = claude_card(row, live=(resident, None, 0, None))
    return {**row, "id": row["execution_id"], "card1": card1, "version": 1,
            "record_rowid": 1, "session_rowid": 1, "resident": resident, "settled_at": None,
            "writer": {"tick_age_ms": 1, "stalled": False}}


class CardHost:
    """Offline host fixture serving paged list summaries plus batched inventory(by='ids', fields='card')."""

    def __init__(self, rows, *, strict_list=False):
        self.rows, self.strict_list, self.calls = rows, strict_list, []

    def call(self, method, *, wait=None, **params):
        self.calls.append((method, params))
        assert wait is False                                # a view: one fast attempt, never a wait
        if method == "list":
            if self.strict_list:
                assert params == {"summary": True, "all": True, "paged": True, "cursor": None}
            return self.rows
        if method == "inventory":
            assert params.get("by") == "ids" and params.get("fields") == "card"
            wanted = set(params.get("value") or ())
            matched = [card_row(r) for r in self.rows
                       if isinstance(r, dict) and r.get("execution_id") in wanted]
            return {"rows": matched, "has_more": False, "cursor": None, "store": "fixture", "version": 1,
                    "writer": {"tick_age_ms": 1, "stalled": False}}
        raise AssertionError(f"unexpected host method: {method}")


class Inventory(unittest.TestCase):
    def host(self, rows):
        return CardHost(rows, strict_list=True)

    def test_records_become_sessions_with_launch_label_links(self):
        rows = [record(CONDUCTOR, labels={"title": "[ap:PROG01]-001 · Real name", "kind": "conductor",
                                          "registry_n": 1, "program_core": "PROG01", "quick_program": False}, program=None,
                       native_session_state="running"),
                record(WORKER, role="worker", agent="quick-opus55-xhigh", socket="[ap:SOCK01]",
                       labels={"title": "[ap:PROG01]-001 ▸ ⚡ quick worker · [ap:SOCK01]", "kind": "seat", "quick": True,
                               "conductor_id": CONDUCTOR, "conductor_n": 1}, background_tasks={"b1": {}}),
                record(SUCCESSOR, pending_escalations=["inc-1"]),
                record("cc-44444444-4444-4444-8444-444444444444", role="Manager", agent=None, labels={}, program=None),
                {"execution_id": "ses_not_claude"}]
        h = self.host(rows)
        inv = C.inventory(h)
        self.assertTrue(inv["ok"])
        self.assertEqual([m for m, _ in h.calls], ["list", "inventory"])  # batched card read; zero per-row session RPCs
        by = {s["id"]: s for s in inv["sessions"]}
        self.assertEqual(set(by), {CONDUCTOR, WORKER, SUCCESSOR, "cc-44444444-4444-4444-8444-444444444444"})
        self.assertEqual(inv["status"], {CONDUCTOR: "busy", WORKER: "bg-wait"})
        c, w = by[CONDUCTOR], by[WORKER]
        self.assertEqual(c["metadata"]["program"], "[ap:PROG01]")
        self.assertIs(c["metadata"]["quick_program"], False)
        self.assertEqual((c["agent"], c["model"]), ("conductor", {"providerID": "anthropic", "id": "claude-opus-5-5",
                                                                  "variant": "xhigh"}))
        self.assertEqual((c["time"]["created"], c["time"]["updated"]), (T0 * 1000, (T0 + 50) * 1000))
        self.assertEqual((w["metadata"]["conductor_sid"], w["metadata"]["socket"], w["metadata"]["quick"]),
                         (CONDUCTOR, "[ap:SOCK01]", True))
        self.assertEqual(C.phase_note(w), "claude: 1 background task running")
        self.assertIn("needs attention", C.phase_note(by[SUCCESSOR]))
        self.assertNotIn(SUCCESSOR, inv["status"])
        manager = by["cc-44444444-4444-4444-8444-444444444444"]
        self.assertEqual(manager["agent"], "manager")
        # The shared ownership code sees the Claude worker as the program's, linked to its conductor.
        view = ViewEntries(inv["sessions"], {"[ap:PROG01]": {"validated": True, "name": "Real name",
                                                             "registry": [CONDUCTOR, SUCCESSOR]}})
        entry = view.groups[("program", "[ap:PROG01]")]
        self.assertEqual({s["id"] for s in entry.conductors}, {CONDUCTOR, SUCCESSOR})
        self.assertEqual([s["id"] for s in view.workers(entry, CONDUCTOR)], [WORKER])
        self.assertTrue(view.owners.is_manager_conversation("cc-44444444-4444-4444-8444-444444444444"))

    def test_a_missing_or_unanswering_host_is_unknown_never_empty(self):
        # conftest points OC_CLAUDE_HOST_SOCKET at a path where nothing listens and no file exists. A missing socket is
        # UNKNOWN too (§10.3): a live generation can outlive its host, so "no sessions" would be a false claim.
        missing = C.inventory()
        self.assertFalse(missing["ok"]) and self.assertEqual(missing["sessions"], [])
        self.assertIn("Claude sessions UNKNOWN", missing["note"])

        class Broken:
            def call(self, method, **params):
                raise oc_backend.SeatError("❌ Claude host list: boom", oc_backend.EXIT_ERROR)
        inv = C.inventory(Broken())
        self.assertFalse(inv["ok"])
        self.assertIn("Claude sessions UNKNOWN", inv["note"])

    def test_cc_ids_resolve_exactly_or_by_unique_prefix_never_fuzzy(self):
        sessions = [{"id": CONDUCTOR}, {"id": "cc-11111111-9999-4111-8111-111111111111"}, {"id": WORKER},
                    {"id": "ses_x"}]
        self.assertEqual(C.resolve_claude_session(WORKER, sessions)["id"], WORKER)
        self.assertEqual(C.resolve_claude_session(WORKER[3:], sessions)["id"], WORKER)
        self.assertEqual(C.resolve_claude_session("cc-33333333", sessions)["id"], WORKER)
        for bad in ("cc-1111111", "cc-11111111", "cc-33333334", "33333333"):
            with self.assertRaises(SystemExit):
                C.resolve_claude_session(bad, sessions)

    def test_short_ids_keep_the_first_uuid_segment(self):
        ids = oc_running.short_ids([CONDUCTOR, WORKER, "ses_abcdefgh12345"])
        self.assertEqual((ids[CONDUCTOR], ids[WORKER], ids["ses_abcdefgh12345"]),
                         ("cc-11111111", "cc-33333333", "ses_abcdefgh"))


def claude_inventory():
    rows = [record(CONDUCTOR, labels={"title": "[ap:PROG01]-001 · Real name", "kind": "conductor", "registry_n": 1},
                   launched=0, activity=50),
            record(SUCCESSOR, labels={"title": "[ap:PROG01]-002 · Real name", "kind": "conductor", "registry_n": 2},
                   launched=40, activity=90, background_tasks={"b": {}}),
            record(WORKER, role="worker", agent="quick-opus55-xhigh", socket="[ap:SOCK01]", launched=50, activity=80,
                   labels={"title": "[ap:PROG01]-002 ▸ ⚡ quick worker · [ap:SOCK01]", "kind": "seat", "quick": True,
                           "conductor_id": SUCCESSOR})]

    return C.inventory(CardHost(rows))


HISTORIES = {
    CONDUCTOR: C.transcript_messages(conductor_transcript(), agent="conductor"),
    SUCCESSOR: C.transcript_messages([user(41, "You are the CONDUCTOR. Ignition two."),
                                      *assistant("m2", 42, {"type": "text", "text": "Resumed as -002; waiting."},
                                                 stop="end_turn")]),
    WORKER: C.transcript_messages([user(51, "You are a QUICK WORKER."),
                                   *assistant("m3", 52, {"type": "text", "text": "Result written to the socket."},
                                              stop="end_turn")]),
}


class Boom(unittest.TestCase):
    def test_named_program_reports_claude_conductors_finals_status_and_workers(self):
        inv = claude_inventory()
        registry = [{"number": 1, "execution": {"backend": "claude", "id": CONDUCTOR}, "report": None},
                    {"number": 2, "execution": {"backend": "claude", "id": SUCCESSOR}, "report": None}]
        roots = {"[ap:PROG01]": {"validated": True, "name": "Real name", "registry_rows": registry,
                                 "registry": [CONDUCTOR, SUCCESSOR]}}
        view = ViewEntries(inv["sessions"], roots)
        entry = view.groups[("program", "[ap:PROG01]")]
        args = argparse.Namespace(conductors=3, finished=5, workers=None, no_workflowy=True, lines=10)
        lines, emitted = asyncio.run(R.program_reports(view, entry, {"registry": registry}, args, True, inv["status"],
                                                       HISTORIES.__getitem__, V.ago))
        out = "\n".join(lines)
        self.assertIn("  -001 · cc-11111111 · idle · handed off", out)
        self.assertIn("Handed off to -002.", out)
        self.assertIn("+1 wake-ups after handoff", out)
        self.assertNotIn("late wake-up text", out)
        self.assertIn("  -002 · cc-22222222 · bg-wait · current · claude: 1 background task running", out)
        self.assertIn("[asst] Resumed as -002; waiting.", out)
        self.assertNotIn("Ignition two", out)
        self.assertIn("cc-33333333 · finished/idle · quick-opus55-xhigh", out)
        self.assertIn("dispatched -002", out)
        self.assertIn("Result written to the socket.", out)
        self.assertEqual(emitted, {CONDUCTOR, SUCCESSOR, WORKER})

    def test_report_messages_reads_claude_transcripts_not_opencode(self):
        with patch.object(R, "claude_messages", return_value=["x"]) as claude, \
             patch.object(R, "oc_list", side_effect=AssertionError("OpenCode asked for a Claude id")):
            self.assertEqual(R.report_messages(WORKER), ["x"])
        claude.assert_called_once_with(WORKER)

    def run_view(self, **kwargs):
        args = argparse.Namespace(running=False, program=[], no_workflowy=True, no_modal=True, full=False, title=[],
                                  sid=[], recent=0, lines=10, lines_explicit=False, workers=None, bytes=5000,
                                  show_tools=False, tags=None, tab="BOOM", modal="navigator", detail=False)
        for k, v in kwargs.items():
            setattr(args, k, v)
        with patch.object(V, "oc_sessions", return_value=[]), patch.object(V, "oc_status", return_value=(True, {})), \
             patch("oc_claude_view.inventory", return_value=claude_inventory()), \
             patch.object(V, "claude_messages", side_effect=HISTORIES.__getitem__), \
             patch.object(V, "oc_messages", side_effect=AssertionError("OpenCode history for a Claude id")), \
             patch("oc_running.verify_running_roots", new_callable=AsyncMock, return_value=({}, [])), \
             contextlib.redirect_stdout(io.StringIO()) as buf:
            code = asyncio.run(V.run(args))
        return code, buf.getvalue()

    def test_recent_lean_rows_and_exact_sid_include_claude_sessions(self):
        code, out = self.run_view(recent=1)
        self.assertEqual(code, 0)
        self.assertIn("  cc-22222222 · bg-wait · conductor · anthropic/claude-opus-5-5#xhigh · "
                      "-002 · claude: 1 background task running", out)
        code, out = self.run_view(sid=["cc-33333333"])
        self.assertEqual(code, 0)
        self.assertIn(f"sid={WORKER}  status=idle", out)
        self.assertIn("[asst] Result written to the socket.", out)

    def test_running_lists_live_claude_sessions_even_with_no_opencode_activity(self):
        from test_oc_running import running_meta_opener
        with patch.object(oc_running, "oc_get", return_value={}), patch.object(oc_running, "oc_list", return_value=[]), \
             patch("oc_meta.open_meta", side_effect=running_meta_opener({}, [], claude=claude_inventory())), \
             patch("oc_client.oc_running_shells", return_value={}), \
             patch("oc_claude_view.inventory", return_value=claude_inventory()), \
             patch("oc_view_now.agy_inventory", return_value={"status": "ok", "sessions": [], "status_map": {}, "note": ""}), \
             patch.object(oc_running, "proxy_states", return_value={}), \
             contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(asyncio.run(oc_running.run_running(no_workflowy=True)), 0)
        out = buf.getvalue()
        self.assertIn("RUNNING · 1 active sessions", out)
        self.assertIn("cc-22222222 · bg-wait · conductor", out)
        self.assertNotIn("🛎️", out)
        self.assertNotIn("Peek a session:", out)


class PeekAndSearch(unittest.TestCase):
    def test_peek_resolves_cc_ids_and_a_claude_conductors_dispatched_workers(self):
        inv = claude_inventory()
        args = argparse.Namespace(sid="cc-22222222", program=None, worker=None)
        self.assertEqual(asyncio.run(oc_peek.select_sessions(args, inv["sessions"], {}))[0]["id"], SUCCESSOR)
        self.assertEqual([s["id"] for s in oc_common.children_of(SUCCESSOR, inv["sessions"])], [WORKER])
        self.assertEqual(oc_common.children_of(SUCCESSOR, [{"id": "ses_a", "parentID": "ses_b"}]), [])

    def test_peek_index_reads_the_transcript(self):
        args = argparse.Namespace(sid=SUCCESSOR, program=None, worker=None, index=True, grep=None, regex=False,
                                  at=None, before=3, after=5, turns=None, since=None, tools=None, crop=4000, full=False)
        with patch.object(oc_peek, "oc_sessions", side_effect=AssertionError("OpenCode listed for a cc- id")), \
             patch.object(oc_peek, "claude_inventory", return_value=claude_inventory()), \
             patch.object(C, "_live_claude", side_effect=lambda sid: (HISTORIES[sid], 0)), \
             contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(asyncio.run(oc_peek.run(args)), 0)
        out = buf.getvalue()
        self.assertIn(f"sid={SUCCESSOR}  agent=conductor  status=bg-wait  messages=2", out)
        self.assertIn("claude: 1 background task running", out)
        self.assertIn('#1', out)
        self.assertIn("Resumed as -002; waiting.", out)

    def test_search_admits_claude_sessions_by_the_same_filters_and_indexes_like_peek(self):
        import oc_meta
        from test_engine_meta import card, meta_over
        inv = claude_inventory()
        meta = meta_over(claude=[card(CONDUCTOR, title="[ap:PROG01]-001 · Real name", role="conductor"),
                                 card(SUCCESSOR, title="[ap:PROG01]-002 · Real name", role="conductor"),
                                 card(WORKER, socket="[ap:SOCK01]", parent=SUCCESSOR)])
        args = argparse.Namespace(sid=None, program="[ap:PROG01]", title=None, agent="quick-opus55-xhigh", since=None)
        with patch("oc_claude_view.inventory", return_value=inv), patch.object(oc_meta, "open_meta", lambda **_: meta), \
                contextlib.redirect_stdout(io.StringIO()):
            admitted = oc_search.claude_sessions(args)
        self.assertEqual(list(admitted), [WORKER])
        self.assertTrue(admitted[WORKER]["claude"])
        with patch("oc_claude_view._live_claude", side_effect=lambda sid: (HISTORIES[sid], 0)):
            rows = list(oc_search.messages(None, [CONDUCTOR], "handed off"))
        self.assertEqual([(pos, kind) for _, pos, kind, _, _ in rows], [(3, "assistant")])
        self.assertIn(("text", "Handed off to -002.\nState saved."), list(oc_search.fields("assistant", json.loads(rows[0][4]))))

    def test_search_program_admits_metas_members_and_historys_own_program_never_a_title(self):
        """M5 (spec [ap:VXED27] §5): --program admits a live session when Meta names it the program's member (the real
        Meta on in-memory adapters), never by the handle in its title, and a History-only conversation by the program
        History archived it under (M8's adapter, its program_core)."""
        import oc_meta
        from test_engine_meta import card, meta_over
        helper, stranger = "cc-55555555-5555-4555-8555-555555555555", "cc-66666666-6666-4666-8666-666666666666"
        rows = [record(CONDUCTOR, labels={"title": "[ap:PROG01]-001 · Real name"}),
                record(helper, role="helper", agent="quick-ds41ollama-flash", labels={"title": "helper · reads logs"}),
                record(stranger, role="worker", agent="quick-opus55-max", program=None,
                       labels={"title": "notes on [ap:PROG01] for the Manager"})]

        meta = meta_over(claude=[card(CONDUCTOR, title="[ap:PROG01]-001 · Real name", role="conductor"),
                                 card(helper, title="helper · reads logs", parent=CONDUCTOR, role="helper"),
                                 card(stranger, program=None, title="notes on [ap:PROG01] for the Manager")])
        args = argparse.Namespace(sid=None, program="[ap:PROG01]", title=None, agent=None, since=None)
        with patch("oc_claude_view.inventory", return_value=C.inventory(CardHost(rows))), \
                patch.object(oc_meta, "open_meta", lambda **_: meta), contextlib.redirect_stdout(io.StringIO()):
            admitted = oc_search.claude_sessions(args)
        self.assertEqual(sorted(admitted), sorted([CONDUCTOR, helper]))
        archived = {"id": "ses_gone0000000001", "title": "a pruned worker", "history": {"program_core": "PROG01"}}
        elsewhere = {"id": "ses_gone0000000002", "title": "[ap:PROG01] named, archived under another",
                     "history": {"program_core": "OTHER1"}}
        self.assertTrue(oc_search.admits(archived, args))
        self.assertFalse(oc_search.admits(elsewhere, args))


QUEUED_TEXT = "Dan's queued words, uniquely findable.\nRead the second line too."


def queued_transcript():
    """T1: delivery, bookkeeping and an attachment interleaved between response blocks."""
    def delivered(n, text, **extra):
        return {"type": "attachment", "uuid": f"attachment-{n}", "timestamp": stamp(n),
                "attachment": {"type": "queued_command", "source_uuid": f"input-{n}",
                               "prompt": text, "commandMode": "prompt", **extra}}
    return [user(1, "start"),
            *assistant("split", 2, {"type": "text", "text": "first block"}),
            delivered(3, QUEUED_TEXT),
            *assistant("split", 4, {"type": "text", "text": "second block"}, stop="end_turn"),
            {"type": "queue-operation", "operation": "enqueue", "text": QUEUED_TEXT},
            {"type": "queue-operation", "operation": "remove", "reason": "absorbed_mid_turn", "text": QUEUED_TEXT},
            {"type": "api-request-blob", "messages": [{"role": "system", "content": QUEUED_TEXT}]},
            delivered(5, "Dan rules: keep the words"),
            delivered(6, "<task-notification>done</task-notification>", commandMode="task-notification",
                      origin={"kind": "task-notification"}),
            {"type": "attachment", "attachment": {"type": "total_tokens_reminder", "text": QUEUED_TEXT}},
            *assistant("last", 7, {"type": "text", "text": "reply"}, stop="end_turn")]


def test_t1_queued_delivery_is_one_message_at_its_record_position():
    msgs = C.transcript_messages(queued_transcript())
    assert [m["type"] for m in msgs] == ["user", "assistant", "user", "user", "synthetic", "assistant"]
    assert V.msg_text(msgs[1]) == "first block\nsecond block"
    assert msgs[2] == {"id": "input-3", "type": "user", "time": {"created": (T0 + 3) * 1000},
                       "text": QUEUED_TEXT, "origin": "queued"}
    assert msgs[3]["origin"] == "steer" and msgs[4]["origin"] == "task-notification"
    assert sum(V.msg_text(m) == QUEUED_TEXT for m in msgs) == 1


def test_t2_queued_words_have_matching_peek_and_search_indexes(capsys, monkeypatch):
    msgs = C.transcript_messages(queued_transcript())
    assert oc_peek.render_grep(msgs, "uniquely findable", False) == 1
    assert "#2" in capsys.readouterr().out
    oc_peek.render_index(msgs)
    assert "user (queued)" in capsys.readouterr().out
    monkeypatch.setattr(C, "_live_claude", lambda sid: (msgs, 0))
    args = argparse.Namespace(grep="uniquely findable", regex=False, case=False, tool=None,
                              crop=220, per_session=5, max_hits=60, original=False)
    oc_search.cmd_search(None, {CONDUCTOR: {"title": "fixture", "agent": "conductor", "parent": None,
                                          "created": 0, "claude": True}}, args)
    out = capsys.readouterr().out
    assert "#2" in out and "[user (queued)/user]" in out


def test_t3_only_the_shared_owner_recognises_queued_commands():
    import ast
    for path in Path(__file__).resolve().parent.glob("*.py"):
        if path.name.startswith("test_"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        comparisons = [n for n in ast.walk(tree) if isinstance(n, ast.Compare) and any(
            isinstance(c, ast.Constant) and c.value == "queued_command" for c in (n.left, *n.comparators))]
        if comparisons:
            assert path.name == "oc_claude_view.py", path.name
        assert not any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "queued_origin"
                       for n in ast.walk(tree)), path.name


def test_only_a_delivered_attachment_can_settle_a_forklift_receipt(tmp_path, monkeypatch):
    import oc_call_receipt as rc

    marker = "its program stopped (📥7)"
    transcript = tmp_path / "manager.jsonl"
    frame = {"type": "attachment", "uuid": "report", "isSidechain": False,
             "attachment": {"type": "total_tokens_reminder", "prompt": marker}}
    call = {"runtime": "claude", "task_id": "fixture", "transcript": str(transcript),
            "manager_pid": 123, "manager_start": "fixture-start"}
    monkeypatch.setattr(rc, "_proc_start", lambda pid: "fixture-start" if pid == 123 else None)

    transcript.write_text(json.dumps(frame) + "\n", encoding="utf-8")
    unseen = rc.receipt(call, marker=marker, ended_for=rc.NOTICE_GRACE)
    assert unseen["verdict"] == "lost" and "no notice was queued" in unseen["why"]

    frame["attachment"]["type"] = "queued_command"
    transcript.write_text(json.dumps(frame) + "\n", encoding="utf-8")
    delivered = rc.receipt(call, marker=marker, ended_for=rc.NOTICE_GRACE)
    assert delivered["verdict"] == "received" and delivered["evidence"]["uuid"] == "report"


def test_status_token_uses_typed_phase_and_busy_kinds_not_reason_words():
    assert C.status_token("running", ["completely reworded text"], busy_kinds=["background_tasks"]) == "bg-wait"
    assert C.status_token("running", ["completely reworded text"], busy_kinds=["watches"]) == "bg-wait"
    assert C.status_token("waiting", ["anything"]) == "bg-wait"
    assert C.status_token("running", ["claude: background task"], busy_kinds=["turn"]) == "busy"
    assert C.status_token("running", ["claude: background task"], busy_kinds=[]) == "busy"


if __name__ == "__main__":
    unittest.main()
