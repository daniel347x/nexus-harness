"""HTTP Claude routes, stateless ClaudeReader, and shared tool-preview-core.js contracts (9g/9h)."""
import scratch_settings
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import server
from claude_reader import ClaudeReader, ReaderError
from test_claude_reader import SESSION, record, uid, saturation_records

EX = "cc-" + SESSION


class _RoomDouble:
    """Inert Room double supplying recorded session rows to 9h server.Handler routes."""

    def __init__(self, sessions):
        self.sessions = sessions

    def session(self, sid):
        row = self.sessions.get(sid)
        if row is None:
            return {"ok": False, "code": "not_found", "message": f"no session row for {sid!r}"}
        return {"ok": True, "data": dict(row)}

    def running_sessions(self, *, engine=None, role=None, live=True):
        """Room.running_sessions replaces retired Room.open_sessions ([ap:40QKKD] rev 4 §2.2)."""
        rows = [dict(r) for r in self.sessions.values()
                if (engine is None or r.get("engine") == engine)
                and (role is None or (r.get("role") or "").lower() == role.lower())]
        return {"ok": True, "items": rows}

    def purge(self, sid):
        return {"ok": False, "code": "not_found", "message": "no purge record"}

    def messages(self, *, passed_to=None, state=None, native_id_required=None, is_carry=None, limit=200, cursor=None):
        if passed_to is not None and state is None:  # the real Room's own rule
            raise ValueError("messages(passed_to=...) requires state")
        return {"ok": True, "items": [], "has_more": False, "next_cursor": None}


class ApiTests(unittest.TestCase):
    def _session_row(self, path, *, sid=EX, native_uuid=SESSION, role="Manager", program=None, title="Fixture"):
        return {
            "id": sid, "engine": "claude", "engine_session_id": native_uuid,
            "transcript_path": str(path), "role": role, "program": program,
            "title": title, "generation": 1, "process": "alive",
            "close_requested_at": None, "cwd": "/fixture", "started_at": 1792000000.0,
        }

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / (SESSION + ".jsonl")
        self.path.write_text(json.dumps(record(1)) + "\n", encoding="utf-8")
        self.reader = ClaudeReader()
        self.native_patch = patch.object(server, "_claude_native_reader", self.reader)
        self.native_patch.start()
        self.room = _RoomDouble({EX: self._session_row(self.path)})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.claude_reader = self.reader
        self.httpd.room = self.room
        self.companion_commit = "a" * 40
        self.nexus_commit = "b" * 40
        self.httpd.companion_source = {"schema": 1, "repository": "opencode-companion",
                                       "commit": self.companion_commit, "root": self.temp.name}
        self.httpd.nexus_source = {"schema": 1, "repository": "workflowy-nexus-mcp-tools",
                                   "commit": self.nexus_commit, "root": self.temp.name}
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_port

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        self.native_patch.stop()
        self.temp.cleanup()

    def request(self, path, method="GET", headers=None, data=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        conn.request(method, path, body=data, headers=headers or {})
        response = conn.getresponse()
        body = response.read()
        ctype = response.getheader("Content-Type", "")
        parsed = json.loads(body) if "application/json" in ctype else body
        result = response.status, dict(response.getheaders()), parsed
        conn.close()
        return result

    def test_audit_saturation_defaults_are_whole_exact_http_pages(self):
        rows = saturation_records()
        raw = "".join(json.dumps(r) + "\n" for r in rows).encode("utf-8")
        self.assertGreater(len(raw), 5 * 1024 * 1024)
        self.assertLess(len(raw), 6 * 1024 * 1024)
        self.path.write_bytes(raw)
        address = {"session": EX}
        seen, calls = [], []
        for _ in range(10):
            code, headers, page = self.request("/api/claude/events?" + urlencode(address))
            self.assertEqual(code, 200, page)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(page["status"], "complete")
            self.assertEqual(page["copy"], "live")
            self.assertTrue(page["events"])
            self.assertLessEqual(len(page["events"]), 100)
            for event in page["events"]:
                seen.append(event["uuid"])
                calls.extend(event["calls"])
                expected_in = json.dumps(rows[len(seen) - 1]["message"]["content"][0]["input"],
                                         ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                self.assertEqual(event["calls"][0]["inputBytes"], len(expected_in))
            if not page["hasMore"]:
                self.assertIsNone(page["nextCursor"])
                break
            self.assertIsNotNone(page["nextCursor"])
            address["cursor"] = page["nextCursor"]
        self.assertEqual(seen, [uid(n) for n in range(1, 401)])
        self.assertEqual([c["id"] for c in calls], ["call-" + str(n) for n in range(1, 401)])
        for n in (0, 228, 399):
            snap = self.reader.snapshot(calls[n]["callRef"], page["fileEpoch"])
            expected = json.dumps(rows[n]["message"]["content"][0]["input"], ensure_ascii=False)
            self.assertEqual(snap["input"], expected)
            self.assertEqual(snap["inputBytes"], len(expected.encode("utf-8")))

    def test_native_refine_context_full_witness_exact_prose_large_transcription_separate(self):
        text = "native prose 🌈\n\n" * 12000 + "TAIL"
        rows = [
            record(1, content=text),
            record(2, 1, kind="assistant", content=[
                {"type": "thinking", "thinking": "NEVER THINKING"},
                {"type": "text", "text": "assistant prose"},
                {"type": "tool_use", "id": "c", "name": "Read", "input": {"secret": "NEVER INPUT"}},
            ]),
            record(3, 2, content=[{"type": "tool_result", "tool_use_id": "c", "content": "NEVER OUTPUT"}],
                   sourceToolAssistantUUID=uid(2)),
        ]
        self.path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
        page = self.request("/api/claude/events?" + urlencode({"session": EX}))[2]
        ctx = self.reader.context(page["targetRef"], 17, budget_bytes=400 * 1024)
        self.assertEqual(ctx["targetRevision"], 17)
        for key in ("targetRef", "sessionRef", "scopeRef", "leafRef", "fileEpoch", "leafUuid"):
            self.assertEqual(ctx[key], page[key] if key != "leafUuid" else page["events"][-1]["uuid"], key)
        self.assertEqual(ctx["text"], "[USER]\n" + text + "\n\n---\n\n[ASSISTANT]\nassistant prose")
        self.assertEqual(ctx["bytes"], len(ctx["text"].encode("utf-8")))
        for excluded in ("NEVER THINKING", "NEVER INPUT", "NEVER OUTPUT"):
            self.assertNotIn(excluded, ctx["text"])
        # HTTP /api/claude/context serves the same prose cleanly without leaking thinking/tools.
        code, headers, http_ctx = self.request("/api/claude/context?" + urlencode({
            "session": EX, "historyMode": "budgeted", "budgetBytes": 400 * 1024,
        }))
        self.assertEqual(code, 200, http_ctx)
        self.assertEqual(headers["Cache-Control"], "no-store")
        for excluded in ("NEVER THINKING", "NEVER INPUT", "NEVER OUTPUT"):
            self.assertNotIn(excluded, http_ctx["history"])
        self.assertIn("assistant prose", http_ctx["history"])
        # Rewriting the transcript invalidates the pinned targetRef with 409 stale-epoch.
        self.path.write_text(json.dumps(record(1, content="replacement")) + "\n", encoding="utf-8")
        with self.assertRaises(ReaderError) as stale:
            self.reader.context(page["targetRef"], 17)
        self.assertEqual((stale.exception.code, stale.exception.status), (409, "stale-epoch"))

    def test_fixed_sessions_page_actual_assets_and_no_preflight(self):
        code, headers, body = self.request("/sessions")
        self.assertEqual(code, 200, body)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
        self.assertIn(f"/src/companion/{self.companion_commit}/tool-preview-core.js".encode(), body)
        self.assertNotIn(b"tool-previews.js", body)
        self.assertEqual(self.request("/sessions", "POST")[0], 404)
        code, opt_headers, _ = self.request("/sessions", "OPTIONS")
        self.assertEqual(code, 403)
        self.assertIsNone(opt_headers.get("Access-Control-Allow-Origin"))

    def test_real_api_shared_core_different_tail_unicode_order_and_raw_authority(self):
        previews = []
        core = Path(__file__).resolve().parents[2] / "transcription-pane/static/tool-preview-core.js"
        program = ("require('vm').runInThisContext(require('fs').readFileSync(process.argv[1],'utf8')); "
                   "const data=JSON.parse(require('fs').readFileSync(0,'utf8')); "
                   "console.log(opcToolPreview.preview(data,'mcp__workflowy__anchor',{descriptor:true}));")
        for tail in ("TAIL-A😀", "TAIL-B😀"):
            content = "🌈" * 200000 + tail
            inp = {"params": {"content": content, "middle": "x" * 500, "tieFirst": "aa", "tieSecond": "bb", "target": 1,
                              "nested": {"long": "q" * 129, "small": 0}}, "verb": "point.capture"}
            self.path.write_text(json.dumps(record(1, kind="assistant", content=[
                {"type": "tool_use", "id": "call", "name": "mcp__workflowy__anchor", "input": inp}
            ]), ensure_ascii=False) + "\n", encoding="utf-8")
            status, headers, page = self.request("/api/claude/events?" + urlencode({"session": EX}))
            self.assertEqual(status, 200, page)
            self.assertEqual(headers["Cache-Control"], "no-store")
            call = page["events"][0]["calls"][0]
            original = json.dumps(call["previewData"])
            output = subprocess.run(["node", "-e", program, str(core)], input=original, text=True,
                                    capture_output=True, timeout=15, check=True).stdout.strip()
            parsed = json.loads(output)
            self.assertEqual(list(parsed)[0], "verb")
            self.assertEqual(list(parsed["params"])[:3], ["target", "tieFirst", "tieSecond"])
            self.assertLess(list(parsed["params"]).index("middle"), list(parsed["params"]).index("content"))
            self.assertEqual(list(parsed["params"]["nested"]), ["long", "small"])
            self.assertEqual(parsed["params"]["content"], content[:64] + "…" + content[-64:])
            self.assertEqual(json.dumps(call["previewData"]), original)
            snapshot = self.reader.snapshot(call["callRef"], page["fileEpoch"])
            self.assertEqual(json.loads(snapshot["input"]), inp)
            self.assertIsNone(call["outputBytes"])
            previews.append(output)
        self.assertNotEqual(previews[0], previews[1])

    def test_unversioned_preview_core_route_is_retired_and_static_asset_exists(self):
        core = Path(__file__).resolve().parents[2] / "transcription-pane/static/tool-preview-core.js"
        self.assertTrue(core.is_file())
        self.assertIn(b"opcToolPreview", core.read_bytes())
        self.assertEqual(self.request("/tool-preview-core.js")[0], 404)
        self.assertEqual(self.request("/tool-previews.js")[0], 404)
        status, headers, _ = self.request("/tool-preview-core.js", "OPTIONS", {"Origin": "https://foreign.example"})
        self.assertEqual(status, 403)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_real_routes_and_schema_echo(self):
        status, headers, result = self.request("/api/claude/sessions")
        self.assertEqual(status, 200, result)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(result["schemaVersion"], 1)
        self.assertEqual([r["id"] for r in result["sessions"]], [EX])
        status, _, page = self.request("/api/claude/events?" + urlencode({"session": EX}))
        self.assertEqual(status, 200, page)
        self.assertEqual(page["backend"], "claude")
        self.assertEqual(page["schemaVersion"], 1)
        status, _, context = self.request("/api/claude/context?" + urlencode({"session": EX}))
        self.assertEqual(status, 200, context)
        self.assertEqual(context["schemaVersion"], 1)
        self.assertEqual(context["history"], "[USER]\nhello")

    def test_removed_cockpit_routes_absent_and_never_reach_opencode(self):
        for route in ("arm", "release", "binding", "delivery", "send"):
            with self.subTest(route=route):
                self.assertEqual(self.request("/api/claude/" + route)[0], 404)
                with patch.object(server, "opencode_json", side_effect=AssertionError("reached OpenCode")) as oc:
                    self.assertEqual(self.request("/api/claude/" + route, "POST",
                                                  {"Content-Type": "application/json"}, json.dumps({"schemaVersion": 1}))[0], 404)
                    self.assertEqual(oc.call_count, 0)
        self.assertEqual(self.request("/api/claude/not-real")[0], 404)

    def test_artifact_exact_witness_and_context_budget_schema(self):
        rows = [
            record(1, kind="assistant", content=[{"type": "tool_use", "id": "call", "name": "Read", "input": {}}]),
            record(2, 1, content=[{"type": "tool_result", "tool_use_id": "call", "content": "stub",
                                   "savedArtifact": {"relativePath": "out.txt", "completeness": "limited"}}],
                   sourceToolAssistantUUID=uid(1)),
        ]
        self.path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        saved = self.path.parent / "tool-results" / "out.txt"
        saved.parent.mkdir()
        saved.write_text("saved 🌈\nfull text", encoding="utf-8")
        page = self.request("/api/claude/events?" + urlencode({"session": EX}))[2]
        snap = self.reader.snapshot(page["events"][0]["calls"][0]["callRef"], page["fileEpoch"])
        args = (snap["artifactRef"], snap["callRef"], snap["fileEpoch"])
        artifact = self.reader.artifact(*args)
        self.assertEqual(artifact["text"], saved.read_text(encoding="utf-8"))
        self.assertEqual(artifact["completeness"], "limited")
        with self.assertRaises(ReaderError) as mismatch:
            self.reader.artifact(snap["artifactRef"], "wrong", snap["fileEpoch"])
        self.assertEqual(mismatch.exception.code, 409)
        saved.unlink()
        with self.assertRaises(ReaderError) as missing:
            self.reader.artifact(*args)
        self.assertEqual(missing.exception.code, 404)
        self.assertEqual(self.reader.snapshot(snap["callRef"], snap["fileEpoch"])["output"], "stub")
        for bad in (-1, 0, 5119, 409601, 1.5, True):
            with self.assertRaises(ReaderError) as bad_budget:
                self.reader.context(page["targetRef"], 1, budget_bytes=bad)
            self.assertEqual(bad_budget.exception.code, 400)
        self.path.write_text(json.dumps(record(3)) + "\n", encoding="utf-8")
        with self.assertRaises(ReaderError) as stale:
            self.reader.artifact(*args)
        self.assertEqual(stale.exception.code, 409)

    def test_u13_binding_on_this_servers_room(self):
        uid_str = "11111111-1111-1111-1111-111111111111"
        key = "claude:cc-" + uid_str
        execution = "cc-" + uid_str
        self.room.sessions[execution] = self._session_row(
            self.path, sid=execution, native_uuid=uid_str, role="conductor", program="[ap:6MU3WV]", title="Fixture",
        )
        status, _, data = self.request("/api/conversation/binding?" + urlencode({"projection": "host", "sessionKey": key}))
        self.assertEqual(status, 200, data)
        self.assertEqual(data["outcome"], "ok")
        self.assertEqual(data["descriptor"]["sessionKey"], key)
        self.assertEqual(data["descriptor"]["roleFacts"]["role"], "conductor")
        self.assertIs(data["descriptor"]["roleFacts"]["isManager"], False)
        self.assertEqual(data["descriptor"]["program"], "6MU3WV")
        self.assertEqual(data["binding"]["sessionRef"], execution)
        status, _, crossed = self.request("/api/conversation/binding?" + urlencode({"projection": "opencode", "sessionKey": key}))
        self.assertEqual(status, 400, crossed)
        self.assertNotIn("sessionRef", crossed.get("binding") or {})


if __name__ == "__main__":
    unittest.main()
