"""Stateless D2 Claude subagent reader and HTTP route tests (B1-SUBAGENT-1 & B1-SUBAGENT-2).

Uses ONLY a real 0-arg ClaudeReader(), private JSONL transcripts under a TemporaryDirectory,
and an inert Room double + ephemeral ThreadingHTTPServer; never opens live engine.sqlite3,
live History archive, live transcripts, or host sockets.
"""
import scratch_settings
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import item_keys
import server
from claude_glance import ClaudeGlance
from claude_reader import ClaudeReader, ReaderError
from test_claude_reader import SESSION, uid, record

EX = "cc-" + SESSION
AGENT = "a123456789abcdef0"
CHILD_ID = f"{EX}/agent-{AGENT}"


def child_record(n, agent=AGENT, **extra):
    row = record(n, n - 1 if n > 1 else None, version="2.1.299", isSidechain=True,
                 agentId=agent, **extra)
    row.pop("origin", None)
    return row


def session_facts(path, *, sid=EX, native_uuid=SESSION, copy="live", label=None, title=None):
    facts = {
        "id": sid,
        "engine_session_id": native_uuid,
        "transcript_path": str(path) if path is not None else None,
        "copy": copy,
        "sender": None,
    }
    if label is not None:
        facts["label"] = label
    if title is not None:
        facts["title"] = title
    return facts


class _RoomDouble:
    """Inert Room double supplying recorded session rows to server.Handler routes."""

    def __init__(self, sessions, *, purges=None):
        self.sessions = dict(sessions)
        self.purges = dict(purges or {})

    def session(self, sid):
        row = self.sessions.get(sid)
        if row is None:
            return {"ok": False, "code": "not_found", "message": f"no session row for {sid!r}"}
        return {"ok": True, "data": dict(row)}

    def open_sessions(self, *, engine=None, role=None, live=True):
        rows = [
            dict(r) for r in self.sessions.values()
            if (engine is None or r.get("engine") == engine)
            and (role is None or (r.get("role") or "").lower() == role.lower())
        ]
        return {"ok": True, "items": rows}

    def purge(self, sid):
        row = self.purges.get(sid)
        if row is None:
            return {"ok": False, "code": "not_found", "message": "no purge record"}
        return {"ok": True, "data": dict(row)}

    def messages(self, *, passed_to=None, state=None, native_id_required=None, is_carry=None, limit=200, cursor=None):
        if passed_to is not None and state is None:  # the real Room's own rule
            raise ValueError("messages(passed_to=...) requires state")
        return {"ok": True, "items": [], "has_more": False, "next_cursor": None}


class _TrapHistoryArchive:
    """Private History archive stub that records queries and explodes on unauthorized fallback."""

    def __init__(self, keys=()):
        self.keys = set(keys)
        self.events_calls = 0

    def key_for_id(self, sid):
        return f"claude:{sid}" if f"claude:{sid}" in self.keys else None

    def has(self, key):
        return key in self.keys

    def events(self, *args, **kwargs):
        self.events_calls += 1
        raise AssertionError("live subagent/session failure must never silently fall back to History")


class SubagentReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.main = self.root / "project" / (SESSION + ".jsonl")
        self.main.parent.mkdir()
        self.main.write_text(json.dumps(record(1, content="parent only")) + "\n", encoding="utf-8")
        self.reader = ClaudeReader()

    def tearDown(self):
        self.temp.cleanup()

    def parent_facts(self, **kwargs):
        return session_facts(self.main, **kwargs)

    def child_facts(self, path, agent=AGENT, **kwargs):
        return session_facts(path, sid=f"{EX}/agent-{agent}", **kwargs)

    def write_child(self, agent=AGENT, rows=None, meta=None, *, write_meta=True):
        path = self.main.with_suffix("") / "subagents" / ("agent-" + agent + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in (rows or [child_record(1, agent)])),
            encoding="utf-8",
        )
        if write_meta:
            payload = {"agentType": "manager-quick", "description": "fixture job"} if meta is None else meta
            path.with_suffix(".meta.json").write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_subagent_discovery_empty_missing_and_recorded_session_normalization(self):
        # Empty when subagents dir is absent or transcript_path is null.
        empty = self.reader.subagents(self.parent_facts())
        self.assertEqual(empty["sessions"], [])
        self.assertEqual(empty["copy"], "live")
        self.assertEqual(empty["status"], "complete")
        self.assertFalse(empty["hasMore"])
        self.assertIsNone(empty["nextCursor"])
        self.assertEqual(self.reader.subagents(session_facts(None))["sessions"], [])

        # B1-SUBAGENT-1: listing >= 1 subagent normalizes child facts via recorded_session (no KeyError: 'native_id').
        child_path = self.write_child()
        listed = self.reader.subagents(self.parent_facts(), parent_title="Manager-Session-181")
        self.assertEqual(len(listed["sessions"]), 1)
        row = listed["sessions"][0]
        self.assertEqual(row["id"], CHILD_ID)
        self.assertEqual(row["uuid"], SESSION)
        self.assertEqual(row["copy"], "live")
        self.assertEqual(row["title"], "Manager-Session-181 ▸ manager-quick · fixture job")
        self.assertEqual(row["agentId"], AGENT)
        self.assertEqual(row["agentType"], "manager-quick")
        self.assertEqual(row["description"], "fixture job")
        self.assertEqual(row["labelStatus"], "ok")
        self.assertIsNone(row["labelError"])
        self.assertEqual(
            row["capabilities"],
            {
                "history": True, "live": True, "inspect": True,
                "nativeInput": False, "controls": False, "context": False, "subagents": False,
            },
        )
        # Child identity ref matches ClaudeReader.events on the child facts identically.
        child_page = self.reader.events(self.child_facts(child_path))
        self.assertEqual(row["sessionRef"], child_page["sessionRef"])
        self.assertEqual(row["scopeRef"], child_page["scopeRef"])

        # Recorded parent label/title on the Room row is honored when parent_title is not passed explicitly.
        by_label = self.reader.subagents(self.parent_facts(label="Manager-Session-200"))["sessions"][0]
        self.assertEqual(by_label["title"], "Manager-Session-200 ▸ manager-quick · fixture job")
        by_title = self.reader.subagents(self.parent_facts(title="Manager-Session-201"))["sessions"][0]
        self.assertEqual(by_title["title"], "Manager-Session-201 ▸ manager-quick · fixture job")
        by_uuid = self.reader.subagents(self.parent_facts())["sessions"][0]
        self.assertEqual(by_uuid["title"], f"{SESSION} ▸ manager-quick · fixture job")

        # Calling subagents() on a subagent returns [] cleanly (capabilities.subagents is False).
        self.assertEqual(self.reader.subagents(self.child_facts(child_path))["sessions"], [])

        # Historical copy is refused cleanly (zero silent fallback).
        with self.assertRaises(ReaderError) as hist:
            self.reader.subagents(self.parent_facts(copy="historical"))
        self.assertEqual((hist.exception.code, hist.exception.status), (409, "historical_copy"))

        # Malformed subagent session ids are refused loudly with 400 schema.
        for bad_id in (f"{EX}/agent-", "/agent-abc", f"{EX}/agent-a/b", f"{EX}/agent-bad space"):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(ReaderError) as bad:
                    self.reader.events(session_facts(child_path, sid=bad_id))
                self.assertEqual((bad.exception.code, bad.exception.status), (400, "schema"))

    def test_subagent_events_include_sidechain_thinking_append_isolated_tools_and_no_target_ref(self):
        path = self.write_child(rows=[
            child_record(1, content="Manager delegated task"),
            child_record(2, kind="assistant", content=[
                {"type": "thinking", "thinking": "Private thinking", "signature": "opaque"},
                {"type": "tool_use", "id": "same", "name": "Read", "input": {"path": "child"}},
            ]),
        ])
        facts = self.child_facts(path)
        page = self.reader.events(facts)
        # B1-SUBAGENT-2: isSidechain=True records are decoded and returned, never dropped to [].
        self.assertEqual(page["status"], "complete")
        self.assertEqual(page["copy"], "live")
        self.assertIsNone(page["targetRef"])
        self.assertEqual(len(page["events"]), 2)
        self.assertEqual(page["events"][0]["text"], "Manager delegated task")
        self.assertEqual(page["events"][1]["thinking"][0]["text"], "Private thinking")
        # Item star keys carry the canonical /agent-<id> subagent session key, never the parent's.
        expected_session_key = item_keys.claude_session(SESSION, AGENT)
        self.assertEqual(page["events"][0]["star"]["key"], item_keys.message_key(expected_session_key, uid(1)))
        call = page["events"][1]["calls"][0]
        self.assertEqual(call["star"]["key"], item_keys.call_key(expected_session_key, uid(2), "same"))
        self.assertEqual(self.reader.snapshot(call["callRef"], page["fileEpoch"])["status"], "pending-or-missing")

        # Appending sidechain tool_result and final assistant reply updates the transcript and invalidates old epoch.
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(child_record(3, content=[
                {"type": "tool_result", "tool_use_id": "same", "content": "child result"}
            ])) + "\n")
            stream.write(json.dumps(child_record(4, kind="assistant", content=[
                {"type": "text", "text": "child final"}
            ])) + "\n")
        with self.assertRaises(ReaderError) as stale_cursor:
            self.reader.events(facts, cursor=page["deltaCursor"])
        self.assertEqual((stale_cursor.exception.code, stale_cursor.exception.status), (409, "stale-epoch"))
        with self.assertRaises(ReaderError) as stale_snap:
            self.reader.snapshot(call["callRef"], page["fileEpoch"])
        self.assertEqual((stale_snap.exception.code, stale_snap.exception.status), (409, "stale-epoch"))

        updated = self.reader.events(facts)
        self.assertIsNone(updated["targetRef"])
        self.assertEqual(updated["events"][-1]["text"], "child final")
        updated_call = updated["events"][1]["calls"][0]
        snap = self.reader.snapshot(updated_call["callRef"], updated["fileEpoch"])
        self.assertEqual(snap["status"], "stored")
        self.assertEqual(snap["output"], "child result")
        tail = self.reader.events(facts, from_seq=2)
        self.assertEqual([row["text"] for row in tail["events"]], ["child final"])

        # Sibling subagent reusing the exact same tool_use_id stays completely isolated.
        other_path = self.write_child("aOTHER", [
            child_record(1, "aOTHER", kind="assistant", content=[
                {"type": "tool_use", "id": "same", "name": "Read", "input": {"path": "other"}}
            ])
        ])
        other_page = self.reader.events(self.child_facts(other_path, agent="aOTHER"))
        other_call = other_page["events"][0]["calls"][0]
        other_snap = self.reader.snapshot(other_call["callRef"], other_page["fileEpoch"])
        self.assertEqual(other_snap["status"], "pending-or-missing")
        self.assertEqual(json.loads(other_snap["input"]), {"path": "other"})

        # A forged targetRef for a subagent is refused by context() and validate_target(); parent context stays intact.
        forged = self.reader._ref("target", ((CHILD_ID, SESSION, str(path)), updated["fileEpoch"], uid(2)))
        with self.assertRaises(ReaderError) as bad_ctx:
            self.reader.context(forged, 0)
        self.assertEqual((bad_ctx.exception.code, bad_ctx.exception.status), (409, "ambiguous"))
        with self.assertRaises(ReaderError) as bad_val:
            self.reader.validate_target(forged)
        self.assertEqual((bad_val.exception.code, bad_val.exception.status), (409, "ambiguous"))
        main = self.reader.events(self.parent_facts())
        self.assertIsNotNone(main["targetRef"])
        self.assertEqual(self.reader.context(main["targetRef"], 0)["text"], "[USER]\nparent only")

    def test_subagent_turn_facts_counts_own_sidechain_calls_independently_of_parent(self):
        # Parent has its own model/effort plus a stray sidechain record that must NOT enter parent turn_facts.
        parent_rows = [
            record(1, content="parent prompt", timestamp="2026-10-15T07:40:00.000Z"),
            record(2, 1, kind="assistant", timestamp="2026-10-15T07:41:00.000Z", effort="low",
                   message={"id": "msg_p1", "role": "assistant", "model": "claude-sonnet-4-5",
                            "content": [{"type": "text", "text": "parent reply"}]}),
            child_record(9, AGENT, kind="assistant", timestamp="2026-10-15T07:42:00.000Z", effort="xhigh",
                         message={"id": "msg_side_in_parent", "role": "assistant", "model": "claude-opus-5-5",
                                  "content": [{"type": "text", "text": "parent sidechain"}]}),
        ]
        self.main.write_text("".join(json.dumps(r) + "\n" for r in parent_rows), encoding="utf-8")

        def child_call(n, at):
            return child_record(
                n, AGENT, kind="assistant", timestamp=at, effort="xhigh",
                message={"id": f"msg_c{n}", "role": "assistant", "model": "claude-opus-5-5",
                         "stop_reason": "tool_use", "content": [{"type": "text", "text": "work"}]},
            )

        child_path = self.write_child(rows=[
            child_record(1, content="task", timestamp="2026-10-15T07:42:30.000Z"),
            child_call(2, "2026-10-15T07:43:00.000Z"),
            child_call(3, "2026-10-15T07:44:23.880Z"),
        ])

        parent_tf = self.reader.turn_facts(self.parent_facts())
        self.assertEqual((parent_tf["records"], parent_tf["models"], parent_tf["levels"]),
                         (1, ["claude-sonnet-4-5"], ["low"]))

        child_tf = self.reader.turn_facts(self.child_facts(child_path))
        self.assertEqual((child_tf["records"], child_tf["models"], child_tf["levels"]),
                         (2, ["claude-opus-5-5"], ["xhigh"]))
        self.assertTrue(child_tf["modelsComplete"])
        self.assertTrue(child_tf["levelsComplete"])
        self.assertGreater(child_tf["lastAt"], child_tf["firstAt"])

    def test_many_children_sorted_and_native_progress_is_not_a_second_conversation_leaf(self):
        for n in range(12):
            self.write_child("a" + str(n), [child_record(1, "a" + str(n))])
        listed = self.reader.subagents(self.parent_facts())
        self.assertEqual(len(listed["sessions"]), 12)
        self.assertFalse(listed["hasMore"])
        self.assertIsNone(listed["nextCursor"])
        self.assertEqual(len({r["sessionRef"] for r in listed["sessions"]}), 12)
        self.assertEqual(len({r["id"] for r in listed["sessions"]}), 12)

        progress = {**child_record(2, "a0"), "type": "progress", "data": {"type": "tool_heartbeat"}}
        progress.pop("message", None)
        path = self.write_child("a0", [
            child_record(1, "a0"),
            progress,
            child_record(3, "a0", kind="assistant", content=[{"type": "text", "text": "done"}], parentUuid=uid(1)),
        ])
        page = self.reader.events(self.child_facts(path, agent="a0"))
        self.assertEqual(page["status"], "complete")
        self.assertEqual(page["diagnostics"], [])
        self.assertEqual([r["text"] for r in page["events"]], ["hello", "done"])

    def test_task_prompt_and_progress_rules_hold_on_any_claude_code_version(self):
        for version in ("2.1.299", "2.1.300", "2.2.0", "3.0.0-beta.1"):
            with self.subTest(version=version):
                agent = "a" + version.replace(".", "").replace("-", "")
                progress = {**child_record(2, agent), "type": "progress", "data": {"type": "tool_heartbeat"}}
                progress.pop("message", None)
                rows = [
                    child_record(1, agent, content="Manager delegated task"),
                    progress,
                    child_record(3, agent, kind="assistant", content=[{"type": "text", "text": "done"}], parentUuid=uid(1)),
                ]
                path = self.write_child(agent, [{**row, "version": version} for row in rows])
                found = self.reader.subagents(self.parent_facts())["sessions"]
                child = next(r for r in found if r["agentId"] == agent)
                self.assertEqual(child["id"], f"{EX}/agent-{agent}")
                page = self.reader.events(self.child_facts(path, agent=agent))
                self.assertEqual(page["status"], "complete")
                self.assertEqual(page["diagnostics"], [])
                self.assertEqual([r["text"] for r in page["events"]], ["Manager delegated task", "done"])
                self.assertEqual([r["status"] for r in page["events"]], ["stored", "stored"])

    def test_sidecar_labels_missing_corrupt_symlink_and_symlink_children_never_open(self):
        # Missing sidecar -> labelStatus="label not known", explicit labelError, still listed.
        self.write_child("aMissing", write_meta=False)
        # Corrupt JSON sidecar -> labelStatus="label not known", explicit labelError.
        corrupt = self.write_child("aCorrupt", write_meta=False)
        corrupt.with_suffix(".meta.json").write_text("{broken json", encoding="utf-8")
        # Symlink sidecar pointing at non-meta transcript -> labelStatus="label not known".
        sym_meta = self.write_child(AGENT)
        sym_meta.with_suffix(".meta.json").unlink()
        sym_meta.with_suffix(".meta.json").symlink_to(self.main)
        # Symlink subagent transcript -> skipped, never listed or opened.
        (sym_meta.parent / "agent-symlink.jsonl").symlink_to(self.main)

        rows = self.reader.subagents(self.parent_facts())["sessions"]
        by_agent = {r["agentId"]: r for r in rows}
        self.assertEqual(set(by_agent), {AGENT, "aMissing", "aCorrupt"})
        self.assertNotIn("symlink", by_agent)
        for aid in (AGENT, "aMissing", "aCorrupt"):
            with self.subTest(agent=aid):
                self.assertEqual(by_agent[aid]["labelStatus"], "label not known")
                self.assertTrue(by_agent[aid]["title"].endswith("▸ label not known"))
                self.assertTrue(by_agent[aid]["labelError"])

    def test_claude_glance_includes_subagent_sidechain_and_excludes_parent_sidechain(self):
        # Parent transcript carries main prose plus a stray sidechain assistant record that must stay excluded.
        self.main.write_text("".join(json.dumps(r) + "\n" for r in [
            record(1, content="parent prompt", timestamp="2026-10-15T07:40:00.000Z"),
            record(2, 1, kind="assistant", timestamp="2026-10-15T07:41:00.000Z",
                   message={"id": "msg_parent_gl", "role": "assistant", "model": "claude-sonnet-4-5",
                            "content": [{"type": "text", "text": "parent reply"}]}),
            child_record(3, AGENT, kind="assistant", timestamp="2026-10-15T07:42:00.000Z",
                         message={"id": "msg_parent_side", "role": "assistant", "model": "claude-opus-5-5",
                                  "content": [
                                      {"type": "text", "text": "stray sidechain secret"},
                                      {"type": "tool_use", "id": "side-call", "name": "Bash",
                                       "input": {"command": "echo secret"}},
                                  ]}),
        ]), encoding="utf-8")
        child_path = self.write_child(rows=[
            child_record(1, content="subagent glance prompt", timestamp="2026-10-15T07:43:00.000Z"),
            child_record(2, kind="assistant", timestamp="2026-10-15T07:43:30.000Z",
                         message={"id": "msg_sub_gl", "role": "assistant", "model": "claude-opus-5-5",
                                  "content": [
                                      {"type": "text", "text": "subagent glance reply"},
                                      {"type": "tool_use", "id": "sub-gl-call", "name": "Read",
                                       "input": {"file_path": "/sub/glance.py"}},
                                  ]}),
            child_record(3, timestamp="2026-10-15T07:43:45.000Z", content=[
                {"type": "tool_result", "tool_use_id": "sub-gl-call", "content": "subagent file body"}
            ]),
        ])

        glance = ClaudeGlance()
        sub = glance.glance(self.child_facts(child_path))
        self.assertEqual((sub["schemaVersion"], sub["backend"], sub["status"], sub["copy"], sub["uuid"]),
                         (1, "claude", "complete", "live", SESSION))
        self.assertEqual([m["text"] for m in sub["messages"]], ["subagent glance prompt", "subagent glance reply"])
        self.assertEqual(sub["model"], "claude-opus-5-5")
        self.assertIsNotNone(sub["lastAt"])
        self.assertFalse(sub["partial"])
        self.assertIsNotNone(sub["call"])
        self.assertEqual((sub["call"]["name"], sub["call"]["status"]), ("Read", "stored"))

        parent = glance.glance(self.parent_facts())
        self.assertEqual([m["text"] for m in parent["messages"]], ["parent prompt", "parent reply"])
        self.assertEqual(parent["model"], "claude-sonnet-4-5")
        self.assertIsNone(parent["call"])


class _DoorVerifier:
    """Inert Cloudflare Access verifier for Dan-door write-refusal checks in HTTP tests."""

    def verify(self, token):
        if token == "fixture-dan-door":
            return {"email": "dan@example.test"}
        raise server.AccessDenied("bad fixture token")


class SubagentHttpTests(unittest.TestCase):
    def _session_row(self, path, *, sid=EX, engine="claude", native_uuid=SESSION,
                     role="Manager", label="Manager-Session-181", close_requested_at=None):
        return {
            "id": sid,
            "engine": engine,
            "engine_session_id": native_uuid,
            "transcript_path": str(path) if path is not None else None,
            "role": role,
            "program": None,
            "label": label,
            "generation": 1,
            "process": "alive",
            "close_requested_at": close_requested_at,
            "cwd": "/fixture",
            "started_at": 1792000000.0,
        }

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.main = self.root / "project" / (SESSION + ".jsonl")
        self.main.parent.mkdir()
        self.main.write_text(json.dumps(record(1, content="parent prose")) + "\n", encoding="utf-8")
        self.reader = ClaudeReader()
        self.native_patch = patch.object(server, "_claude_native_reader", self.reader)
        self.native_patch.start()
        self.archive = _TrapHistoryArchive(keys={f"claude:{EX}", f"claude:{CHILD_ID}"})
        self.room = _RoomDouble({EX: self._session_row(self.main)})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.claude_reader = self.reader
        self.httpd.room = self.room
        self.httpd.history_archive = self.archive
        self.httpd.access_verifier = _DoorVerifier()
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_port

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        self.native_patch.stop()
        self.temp.cleanup()

    def request(self, path, method="GET", body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        req_headers = dict(headers or {})
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=payload, headers=req_headers)
        response = conn.getresponse()
        raw = response.read()
        ctype = response.getheader("Content-Type", "")
        parsed = json.loads(raw) if "application/json" in ctype else raw
        result = response.status, dict(response.getheaders()), parsed
        conn.close()
        return result

    def write_child(self, agent=AGENT, rows=None, meta=None):
        path = self.main.with_suffix("") / "subagents" / ("agent-" + agent + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in (rows or [child_record(1, agent)])),
            encoding="utf-8",
        )
        payload = {"agentType": "manager-quick", "description": "fixture job"} if meta is None else meta
        path.with_suffix(".meta.json").write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_http_subagents_list_and_events_end_to_end_with_inspect_and_parent_isolation(self):
        # Parent transcript carries main prose plus a sidechain record that must stay excluded from parent views.
        self.main.write_text("".join(json.dumps(r) + "\n" for r in [
            record(1, content="parent prose"),
            child_record(2, AGENT, kind="assistant", content=[{"type": "text", "text": "sidechain secret"}]),
        ]), encoding="utf-8")
        self.write_child(rows=[
            child_record(1, content="child prompt"),
            child_record(2, kind="assistant", content=[
                {"type": "text", "text": "child body"},
                {"type": "tool_use", "id": "sub-call-1", "name": "Read", "input": {"path": "/sub/file.py"}},
            ]),
            child_record(3, content=[
                {"type": "tool_result", "tool_use_id": "sub-call-1", "content": "child tool output"}
            ]),
        ])

        # B1-SUBAGENT-1 end-to-end: GET /api/claude/subagents?session=<EX> returns HTTP 200 (never 503 KeyError).
        code, headers, data = self.request("/api/claude/subagents?" + urlencode({"session": EX}))
        self.assertEqual(code, 200, data)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(data["schemaVersion"], 1)
        self.assertEqual(data["backend"], "claude")
        self.assertEqual(data["copy"], "live")
        self.assertEqual(len(data["sessions"]), 1)
        row = data["sessions"][0]
        self.assertEqual(row["id"], CHILD_ID)
        self.assertEqual(row["title"], "Manager-Session-181 ▸ manager-quick · fixture job")
        self.assertEqual(row["agentId"], AGENT)
        self.assertEqual(row["agentType"], "manager-quick")
        self.assertEqual(row["description"], "fixture job")
        self.assertEqual(row["labelStatus"], "ok")
        self.assertFalse(row["capabilities"]["nativeInput"])
        self.assertFalse(row["capabilities"]["context"])
        self.assertFalse(row["capabilities"]["controls"])

        # B1-SUBAGENT-2 end-to-end: GET /api/claude/events?session=<EX>/agent-<id> decodes isSidechain=True records.
        code, headers, page = self.request("/api/claude/events?" + urlencode({"session": row["id"]}))
        self.assertEqual(code, 200, page)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(page["copy"], "live")
        self.assertEqual(page["status"], "complete")
        self.assertIsNone(page["targetRef"])
        self.assertEqual([e["text"] for e in page["events"]], ["child prompt", "child body"])
        self.assertEqual(page["events"][0]["star"]["key"], f"item:claude:{CHILD_ID}@{uid(1)}")
        self.assertEqual(item_keys.read_ref(page["events"][0]["star"]["ref"]), ("claude", [CHILD_ID], 0))

        # POST /api/claude/inspect reads the subagent tool call snapshot end-to-end.
        call = page["events"][1]["calls"][0]
        code, _, inspected = self.request("/api/claude/inspect", "POST", {
            "callRef": call["callRef"], "fileEpoch": page["fileEpoch"],
        })
        self.assertEqual(code, 200, inspected)
        self.assertEqual(json.loads(inspected["input"]), {"path": "/sub/file.py"})
        self.assertEqual(inspected["output"], "child tool output")
        self.assertEqual(inspected["status"], "stored")

        # Parent events and Refine context keep strict isolation (no child or sidechain text leaks in).
        code, _, main_page = self.request("/api/claude/events?" + urlencode({"session": EX}))
        self.assertEqual(code, 200, main_page)
        self.assertEqual([e["text"] for e in main_page["events"]], ["parent prose"])
        code, _, main_ctx = self.request("/api/claude/context?" + urlencode({"session": EX}))
        self.assertEqual(code, 200, main_ctx)
        self.assertIn("parent prose", main_ctx["history"])
        self.assertNotIn("child", main_ctx["history"])
        self.assertNotIn("sidechain secret", main_ctx["history"])

        # Subagents stay read-only: retired /api/claude/send is 404, and /api/claude/control refuses subagent ids
        # both without a Dan door (403 dan_door_required) and behind a verified Dan door (404 not_found).
        code, _, _ = self.request("/api/claude/send", "POST", {"targetRef": row["id"], "text": "never"})
        self.assertEqual(code, 404)
        code, _, no_door = self.request("/api/claude/control", "POST", {
            "targetRef": row["id"], "generation": 1, "operation": "interrupt",
        })
        self.assertEqual(code, 403, no_door)
        self.assertEqual(no_door["status"], "dan_door_required")
        code, _, ctrl = self.request(
            "/api/claude/control", "POST",
            {"targetRef": row["id"], "generation": 1, "operation": "interrupt"},
            headers={"Cf-Access-Jwt-Assertion": "fixture-dan-door"},
        )
        self.assertEqual(code, 404, ctrl)
        self.assertEqual(self.archive.events_calls, 0)

    def test_http_empty_missing_deleted_non_claude_and_zero_silent_history_fallback(self):
        # Empty subagent list returns 200 sessions=[] without error.
        code, _, empty = self.request("/api/claude/subagents?" + urlencode({"session": EX}))
        self.assertEqual(code, 200, empty)
        self.assertEqual(empty["sessions"], [])

        # Missing subagent refuses 404 copy_unavailable (never falls back to parent or History).
        code, _, missing_sub = self.request("/api/claude/events?" + urlencode({"session": f"{EX}/agent-not-there"}))
        self.assertEqual(code, 404, missing_sub)
        self.assertEqual(missing_sub["status"], "copy_unavailable")

        # Blank agent id in query also refuses 404 copy_unavailable (never reads parent).
        code, _, blank_sub = self.request("/api/claude/events?" + urlencode({"session": f"{EX}/agent-"}))
        self.assertEqual(code, 404, blank_sub)
        self.assertEqual(blank_sub["status"], "copy_unavailable")

        # Unknown parent with no archived copy refuses 404 no_session_row.
        missing_parent = "cc-99999999-2222-4333-8444-555555555555"
        code, _, no_row = self.request("/api/claude/events?" + urlencode({"session": missing_parent}))
        self.assertEqual(code, 404, no_row)
        self.assertEqual(no_row["status"], "no_session_row")

        # Subagent queried on /api/claude/subagents returns 200 sessions=[].
        child_path = self.write_child()
        code, _, sub_of_sub = self.request("/api/claude/subagents?" + urlencode({"session": CHILD_ID}))
        self.assertEqual(code, 200, sub_of_sub)
        self.assertEqual(sub_of_sub["sessions"], [])

        # Deleting the subagent file or parent file refuses 404 copy_unavailable (zero silent History fallback).
        child_path.unlink()
        code, _, gone_child = self.request("/api/claude/events?" + urlencode({"session": CHILD_ID}))
        self.assertEqual(code, 404, gone_child)
        self.assertEqual(gone_child["status"], "copy_unavailable")
        self.main.unlink()
        code, _, gone_main = self.request("/api/claude/events?" + urlencode({"session": EX}))
        self.assertEqual(code, 404, gone_main)
        self.assertEqual(gone_main["status"], "copy_unavailable")

        # Non-Claude parent refuses subagent events with 400 schema and /api/claude/subagents with 404 copy_unavailable.
        agy_id = "agy-" + SESSION
        self.room.sessions[agy_id] = self._session_row(self.main, sid=agy_id, engine="antigravity")
        code, _, non_claude_ev = self.request("/api/claude/events?" + urlencode({"session": f"{agy_id}/agent-{AGENT}"}))
        self.assertEqual(code, 400, non_claude_ev)
        self.assertEqual(non_claude_ev["status"], "schema")
        code, _, non_claude_list = self.request("/api/claude/subagents?" + urlencode({"session": agy_id}))
        self.assertEqual(code, 404, non_claude_list)
        self.assertEqual(non_claude_list["status"], "copy_unavailable")

        # Purged (historical) parent refuses /api/claude/subagents with 404 copy_unavailable.
        purged_id = "cc-22222222-2222-4222-8222-222222222222"
        self.room.sessions[purged_id] = self._session_row(
            None, sid=purged_id, native_uuid="22222222-2222-4222-8222-222222222222", close_requested_at=1792000100.0
        )
        self.room.purges[purged_id] = {"state": "purged"}
        code, _, purged_list = self.request("/api/claude/subagents?" + urlencode({"session": purged_id}))
        self.assertEqual(code, 404, purged_list)
        self.assertEqual(purged_list["status"], "copy_unavailable")
        self.assertEqual(self.archive.events_calls, 0)

    def test_http_subagent_incremental_after_uuid_and_glance_end_to_end(self):
        # Parent has main prose + stray sidechain record + later main reply.
        self.main.write_text("".join(json.dumps(r) + "\n" for r in [
            record(1, content="parent first", timestamp="2026-10-15T08:00:00.000Z"),
            child_record(2, AGENT, kind="assistant", timestamp="2026-10-15T08:00:30.000Z",
                         message={"id": "msg_parent_side_inc", "role": "assistant", "model": "claude-opus-5-5",
                                  "content": [{"type": "text", "text": "parent sidechain secret"}]}),
            record(3, 1, kind="assistant", timestamp="2026-10-15T08:01:00.000Z",
                   message={"id": "msg_parent_main_inc", "role": "assistant", "model": "claude-sonnet-4-5",
                            "content": [{"type": "text", "text": "parent main reply"}]}),
        ]), encoding="utf-8")

        # Subagent has sidechain prompt, assistant tool_use, and tool_result.
        child_path = self.write_child(rows=[
            child_record(1, content="child first prompt", timestamp="2026-10-15T08:02:00.000Z"),
            child_record(2, kind="assistant", timestamp="2026-10-15T08:02:10.000Z",
                         message={"id": "msg_sub_inc_1", "role": "assistant", "model": "claude-opus-5-5",
                                  "content": [
                                      {"type": "text", "text": "child working"},
                                      {"type": "tool_use", "id": "sub-inc-call", "name": "Read",
                                       "input": {"file_path": "/sub/inc.py"}},
                                  ]}),
            child_record(3, timestamp="2026-10-15T08:02:20.000Z", content=[
                {"type": "tool_result", "tool_use_id": "sub-inc-call", "content": "inc tool output"}
            ]),
        ])

        # Proposal 1 (_item_read_page): incremental after_uuid on /api/claude/events and /api/claude/turns
        # must include sidechain subagent items and stamp canonical /agent-<id> item star keys.
        for route in ("/api/claude/events", "/api/claude/turns"):
            with self.subTest(route=route):
                code, headers, inc = self.request(route + "?" + urlencode({"session": CHILD_ID, "after_uuid": uid(1)}))
                self.assertEqual(code, 200, inc)
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertEqual((inc["backend"], inc["copy"], inc["status"], inc["position"]),
                                 ("claude", "live", "complete", uid(3)))
                self.assertEqual([e["text"] for e in inc["events"]], ["child working"])
                self.assertEqual(inc["events"][0]["calls"][0]["status"], "stored")
                self.assertEqual(inc["events"][0]["star"]["key"], f"item:claude:{CHILD_ID}@msg_sub_inc_1")

        # Appending a new sidechain reply returns only that new reply after uid(3).
        with child_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(child_record(
                4, kind="assistant", timestamp="2026-10-15T08:02:30.000Z",
                message={"id": "msg_sub_inc_2", "role": "assistant", "model": "claude-opus-5-5",
                         "content": [{"type": "text", "text": "child final answer"}]},
            )) + "\n")
        code, _, inc2 = self.request("/api/claude/events?" + urlencode({"session": CHILD_ID, "after_uuid": uid(3)}))
        self.assertEqual(code, 200, inc2)
        self.assertEqual(inc2["position"], uid(4))
        self.assertEqual([e["text"] for e in inc2["events"]], ["child final answer"])
        self.assertEqual(inc2["events"][0]["star"]["key"], f"item:claude:{CHILD_ID}@msg_sub_inc_2")

        # Parent incremental read still excludes the stray sidechain record at uid(2).
        code, _, parent_inc = self.request("/api/claude/events?" + urlencode({"session": EX, "after_uuid": uid(1)}))
        self.assertEqual(code, 200, parent_inc)
        self.assertEqual([e["text"] for e in parent_inc["events"]], ["parent main reply"])

        # Proposal 2 (ClaudeGlance.glance): GET /api/claude/glance on a subagent decodes sidechain messages & calls,
        # while parent glance excludes stray sidechain prose.
        code, headers, sub_glance = self.request("/api/claude/glance?" + urlencode({"session": CHILD_ID}))
        self.assertEqual(code, 200, sub_glance)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual((sub_glance["backend"], sub_glance["copy"], sub_glance["status"], sub_glance["uuid"]),
                         ("claude", "live", "complete", SESSION))
        self.assertEqual([m["text"] for m in sub_glance["messages"]],
                         ["child first prompt", "child working", "child final answer"])
        self.assertEqual(sub_glance["model"], "claude-opus-5-5")
        self.assertIsNotNone(sub_glance["lastAt"])
        self.assertEqual((sub_glance["call"]["name"], sub_glance["call"]["status"]), ("Read", "stored"))

        code, _, parent_glance = self.request("/api/claude/glance?" + urlencode({"session": EX}))
        self.assertEqual(code, 200, parent_glance)
        self.assertEqual([m["text"] for m in parent_glance["messages"]], ["parent first", "parent main reply"])
        self.assertEqual(parent_glance["model"], "claude-sonnet-4-5")
        self.assertIsNone(parent_glance["call"])
        self.assertEqual(self.archive.events_calls, 0)


if __name__ == "__main__":
    unittest.main()
