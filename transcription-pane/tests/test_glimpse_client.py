"""Offline Streamable HTTP contract; the only HTTP destination is our ephemeral stub."""
import scratch_settings
import copy
import json
import pathlib
import queue
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "transcription-pane"), str(ROOT / "scripts")]
from glimpse_client import GlimpseClient, GlimpseError, normalize_view_resolution, validate_render_request
import glimpse_client

# The daemon's real include_rows replies (S1's code, in-process MCP) and the pre-S1 daemon's refusal payloads.
ROWS_FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "glimpse-rows"
ENVELOPES = json.loads((ROWS_FIXTURES / "envelopes.json").read_text(encoding="utf-8"))["records"]
PRE_S1 = json.loads((ROWS_FIXTURES / "pre_s1_forbidden.json").read_text(encoding="utf-8"))
REFRESH_SAMPLE = json.loads((ROWS_FIXTURES.parent / "refresh-activity.json").read_text(encoding="utf-8"))


def mcp_result(record):
    """A captured FastMCP reply as it travels: structuredContent, its text twin and isError."""
    result = {"content": [{"type": "text", "text": text} for text in record["text"]]}
    if record["structuredContent"] is not None:
        result["structuredContent"] = record["structuredContent"]
    if record["isError"]:
        result["isError"] = True
    return result


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.seen.append(({"method": "GET", "path": self.path}, dict(self.headers)))
        raw = getattr(self.server, "refresh_raw", None)
        raw = json.dumps(getattr(self.server, "refresh_payload", REFRESH_SAMPLE)).encode() if raw is None else raw
        self.send_response(getattr(self.server, "refresh_status", 200))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((body, dict(self.headers)))
        method = body["method"]
        if method == "notifications/initialized":
            self.send_response(202)
            self.end_headers()
            return
        mode = self.server.mode
        if method == "initialize":
            if getattr(self.server, "hold_initialize", None):
                self.server.hold_initialize.set()
                assert self.server.release_initialize.wait(10), "The fixture initialize was not released"
            result = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "stub", "version": "1"}}
            if mode == "init-error":
                return self.reply({"id": body["id"], "error": {"message": "initialize refused"}})
        else:
            if mode in ("lost", "always-lost") and (mode == "always-lost" or not self.server.lost):
                self.server.lost = True
                self.send_response(404)
                self.end_headers()
                return
            if mode == "timeout":
                time.sleep(.1)
            if mode == "rpc-error":
                return self.reply({"id": body["id"], "error": {"message": "bad secret-stub"}})
            result = {"content": [{"type": "text", "text": self.server.markdown}]}
            if mode == "tool-error":
                result["isError"] = True
                result["content"][0]["text"] = "failed secret-stub"
            if mode == "structured":
                result = {"structuredContent": {"result": self.server.markdown}}
            if mode == "catalog":
                result = {"structuredContent": {"groups": [{"id": "grp-1", "name": "One"}]}}
            if mode == "structured-error":
                result = {"structuredContent": {"success": False, "error": "failed secret-stub"}}
            if mode == "malformed-content":
                result = {"content": None}
            if self.server.result is not None:
                result = self.server.result
        message = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        if method == "tools/call" and mode.startswith("sse"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            data = (': heartbeat\n\nevent: message\ndata: {"jsonrpc":"2.0","method":"notice"}\n\n'
                    'data: {"id":999,"result":{}}\n\n'
                    'data: ' + json.dumps(message)[:1] + '\n'
                    'data: ' + json.dumps(message)[1:] + '\n\n')
            if mode == "sse-short":
                data = 'data: {"jsonrpc":"2.0","method":"notice"}\n\n'
            self.wfile.write(data.encode())
            self.wfile.flush()
            # Socket remains open beyond the client's timeout. Matching event must return first.
            if mode == "sse-open":
                time.sleep(.15)
            return
        return self.reply(message, malformed=mode == "malformed" and method == "tools/call",
                          short=mode == "short" and method == "tools/call")

    def reply(self, message, malformed=False, short=False):
        data = b'{"id":' if malformed else json.dumps(message).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Mcp-Session-Id", "stub-session")
        self.send_header("Content-Length", str(len(data) + (20 if short else 0)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except BrokenPipeError:
            pass


class TimingWriterTests(unittest.TestCase):
    def test_slow_diagnostic_storage_cannot_hold_a_read(self):
        rows = queue.SimpleQueue()
        entered, release = threading.Event(), threading.Event()
        written = []

        class HeldSink:
            def __init__(self, path):
                self.path = path

            def write(self, line):
                entered.set()
                assert release.wait(5), "The test did not release its diagnostic sink"
                written.append(json.loads(line))

        worker = threading.Thread(target=glimpse_client._write_view_timings, args=(rows,), daemon=True)
        try:
            with patch("diagnostic_log.DiagnosticLog", HeldSink), \
                    patch.object(glimpse_client, "_VIEW_TIMINGS", rows), \
                    patch.object(glimpse_client, "_VIEW_TIMING_THREAD", worker):
                worker.start()
                with glimpse_client.view_timing("/api/glimpse/render"):
                    self.assertTrue(entered.wait(2))
                    glimpse_client._view_timing_event("the read continues")
                    self.assertGreater(rows.qsize(), 0)
                    self.assertFalse(release.is_set())
                release.set()
                rows.put(None)
                worker.join(5)
        finally:
            release.set()
            rows.put(None)
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual([row["phase"] for row in written],
                         ["route start", "the read continues", "route end"])

    def test_diagnostic_enqueue_failure_does_not_change_the_read(self):
        with patch.object(glimpse_client, "_VIEW_TIMING_THREAD", object()), \
                patch.object(glimpse_client, "_VIEW_TIMINGS") as rows:
            rows.put.side_effect = OSError("A diagnostic sink is unavailable")
            with glimpse_client.view_timing("/api/glimpse/render"):
                glimpse_client._view_timing_event("the read continues")
        self.assertIsNone(glimpse_client._VIEW_TRACE.get())


class RenderContractTests(unittest.TestCase):
    """The discriminated render_request and the typed view_resolution built for one resolved render."""

    def test_closed_kinds_and_their_exact_fields(self):
        for kind in ("node", "subtree", "dock", "group", "estate"):
            with self.subTest(kind=kind):
                self.assertEqual(validate_render_request({"kind": kind, "ref": " [ap:ABC123] "}),
                                 {"kind": kind, "ref": "[ap:ABC123]"})
        for kind in ("tags", "symbols"):
            with self.subTest(kind=kind):
                self.assertEqual(validate_render_request({"kind": kind, kind: [" one ", "two"], "root": "25a49a99"}),
                                 {"kind": kind, kind: ["one", "two"], "root": "25a49a99"})
                self.assertEqual(validate_render_request({"kind": kind, kind: [], "root": "25a49a99"}),
                                 {"kind": kind, kind: [], "root": "25a49a99"})
        self.assertEqual(validate_render_request({"kind": "modal"}), {"kind": "modal"})
        self.assertEqual(validate_render_request({"kind": "node", "ref": "x", "options": {"include_archives": True}}),
                         {"kind": "node", "ref": "x", "options": {"include_archives": True}})

    def test_malformed_shapes_raise_value_error(self):
        for request in (None, [], "node", {}, {"kind": "bogus"}, {"ref": "x"}, {"kind": "node"},
                        {"kind": "node", "ref": ""}, {"kind": "node", "ref": 3},
                        {"kind": "tags", "tags": ["t"], "root": ""},
                        {"kind": "tags", "tags": "t", "root": "r"},
                        {"kind": "tags", "tags": ["t", 3], "root": "r"},
                        {"kind": "symbols", "symbols": ["s"], "root": "r", "ref": "x"},
                        {"kind": "modal", "ref": "x"},
                        {"kind": "node", "ref": "x", "tags": ["t"]},
                        {"kind": "node", "ref": "x", "options": []},
                        {"kind": "node", "ref": "x", "extra": 1}):
            with self.subTest(request=request):
                with self.assertRaises(ValueError):
                    validate_render_request(request)

    def test_client_staticmethod_is_the_same_contract(self):
        self.assertEqual(GlimpseClient.validate_render_request({"kind": "modal"}), {"kind": "modal"})
        with self.assertRaises(ValueError):
            GlimpseClient.validate_render_request({"kind": "bogus"})

    def test_view_resolution_from_the_real_node_envelope(self):
        reply = ENVELOPES["node_parcel"]["structuredContent"]
        resolution = normalize_view_resolution(
            {"kind": "node", "ref": "10000000-0000-4000-8000-000000000003"}, reply)
        self.assertEqual(resolution["kind"], "node")
        self.assertEqual(resolution["canonical_handle"], "10000000-0000-4000-8000-000000000003")
        self.assertEqual(resolution["title"], "Resolver")
        self.assertEqual(resolution["description"], "Resolver body")
        self.assertEqual(resolution["render_scope"], reply["render_spec"])

    def test_view_resolution_from_group_render_uses_the_group_identity(self):
        reply = ENVELOPES["slice_group"]["structuredContent"]
        resolution = normalize_view_resolution({"kind": "group", "ref": "Architecture"}, reply)
        self.assertEqual(resolution["canonical_handle"], "grp-arch")
        self.assertEqual(resolution["title"], "Project Root")
        self.assertEqual(resolution["description"], "Root body")

    def test_view_resolution_never_rewrites_the_reply(self):
        reply = copy.deepcopy(ENVELOPES["anchor_dock"]["structuredContent"])
        before = copy.deepcopy(reply)
        resolution = normalize_view_resolution({"kind": "dock", "ref": "20000000-0000-4000-8000-000000000001"}, reply)
        self.assertEqual(reply, before)
        self.assertEqual((resolution["title"], resolution["description"]), ("Project Dock #wfy-ns", "Dock body"))

    def test_view_resolution_leaves_a_root_with_no_body_line_undescribed(self):
        reply = ENVELOPES["raw_root_created_asc"]["structuredContent"]
        resolution = normalize_view_resolution(
            {"kind": "subtree", "ref": "10000000-0000-4000-8000-000000000001"}, reply)
        self.assertEqual((resolution["title"], resolution["description"]), ("Project Root", None))

    def test_view_resolution_reads_plain_markdown_and_an_empty_request(self):
        resolution = normalize_view_resolution({"kind": "estate", "ref": "[ap:EST001]"},
                                              "# Alias One\n\nAlias body\n\n## Child\n")
        self.assertEqual(resolution, {"kind": "estate", "canonical_handle": "[ap:EST001]", "title": "Alias One",
                                      "description": "Alias body",
                                      "render_scope": {"kind": "estate", "ref": "[ap:EST001]"}})
        moved = normalize_view_resolution({"kind": "estate", "ref": "e"},
                                          "# Alias\n\n↩ moved from origin (abc12345) · 2026-12-11\n\nReal line\n")
        self.assertEqual((moved["title"], moved["description"]), ("Alias", "Real line"))
        self.assertEqual(normalize_view_resolution({"kind": "modal"}),
                         {"kind": "modal", "canonical_handle": None, "title": None, "description": None,
                          "render_scope": {"kind": "modal"}})

    def test_view_resolution_refuses_a_reply_that_is_not_a_render(self):
        for reply in (42, {"markdown": "# x"}, {"rows": []}, [1]):
            with self.subTest(reply=reply):
                with self.assertRaises(ValueError):
                    normalize_view_resolution({"kind": "modal"}, reply)


class ClientTests(unittest.TestCase):
    def test_refresh_activity_direct_get_without_any_mcp_initialization(self):
        with patch.dict("os.environ", {"WORKFLOWY_BROKER_PORT": str(self.stub.server_port),
                                      "WORKFLOWY_BROKER_DIAL_HOST": "127.0.0.1"}), \
                patch.object(self.client, "_initialize", side_effect=AssertionError("MCP initialization is forbidden")):
            data, point = self.client.read_refresh_activity()
        self.assertEqual(data["source"], REFRESH_SAMPLE["source"])
        self.assertEqual(data["receivedAt"], REFRESH_SAMPLE["receivedAt"])
        self.assertGreaterEqual(data["ageMsUpperBound"], 100)
        self.assertEqual(len(point), 2)
        self.assertEqual([row[0] for row in self.stub.seen],
                         [{"method": "GET", "path": "/_nexus/refresh-activity"}])
        self.assertEqual(self.stub.seen[0][1]["Authorization"], "Bearer secret-stub")
        self.assertFalse(self.client._ready)

    def test_refresh_activity_full_hop_delay_and_route_handling_advance_original_age(self):
        with patch.dict("os.environ", {"WORKFLOWY_BROKER_PORT": str(self.stub.server_port),
                                      "WORKFLOWY_BROKER_DIAL_HOST": "127.0.0.1"}), \
                patch.object(glimpse_client, "_refresh_clock_point", side_effect=[(100, 100), (120, 120), (125, 125)]):
            data, point = self.client.read_refresh_activity()
            self.assertEqual(data["ageMsUpperBound"], 20100)
            data, point = glimpse_client.advance_refresh_activity(data, point)
            self.assertEqual(data["ageMsUpperBound"], 25100)
        self.assertEqual(data["availability"], "old")
        self.assertEqual(data["source"], REFRESH_SAMPLE["source"])

    def test_refresh_activity_invalid_clock_is_unavailable(self):
        with patch.dict("os.environ", {"WORKFLOWY_BROKER_PORT": str(self.stub.server_port),
                                      "WORKFLOWY_BROKER_DIAL_HOST": "127.0.0.1"}), \
                patch.object(glimpse_client, "_refresh_clock_point", side_effect=[(100, 100), (99, 101)]):
            data, _ = self.client.read_refresh_activity()
        self.assertEqual(data["availability"], "unavailable")
        self.assertEqual(data["reason"], "clock_unknown")
        self.assertIsNone(data["facts"])

    def test_refresh_activity_failures_are_unavailable_and_never_expose_errors(self):
        with patch.dict("os.environ", {"WORKFLOWY_BROKER_PORT": str(self.stub.server_port),
                                      "WORKFLOWY_BROKER_DIAL_HOST": "127.0.0.1"}):
            for status in (404, 401, 500):
                self.stub.refresh_status = status
                data, _ = self.client.read_refresh_activity()
                self.assertEqual(data["availability"], "unavailable")
                self.assertNotIn("secret-stub", json.dumps(data))
            self.stub.refresh_status = 200
            for raw in (b"broken", b"null", json.dumps({**REFRESH_SAMPLE, "ageMsUpperBound": -1}).encode(),
                        json.dumps({**REFRESH_SAMPLE, "source": None}).encode()):
                self.stub.refresh_raw = raw
                data, _ = self.client.read_refresh_activity()
                self.assertEqual(data["reason"], "bad_payload")
                self.assertIsNone(data["facts"])
            with patch.object(glimpse_client.urllib.request, "urlopen", side_effect=OSError("secret-stub")):
                self.assertEqual(self.client.read_refresh_activity()[0]["reason"], "read_failed")

    def test_refresh_activity_endpoint_uses_existing_dial_inputs_and_ipv6(self):
        with patch.dict("os.environ", {"WORKFLOWY_BROKER_DIAL_HOST": "::1", "WORKFLOWY_BROKER_PORT": "8765"}):
            self.assertEqual(glimpse_client._refresh_activity_url(self.client.url), "http://[::1]:8765/_nexus/refresh-activity")
        with patch.dict("os.environ", {"WORKFLOWY_BROKER_DIAL_HOST": "", "WORKFLOWY_BROKER_PORT": ""}):
            self.assertEqual(glimpse_client._refresh_activity_url("http://fixture.invalid:8766/mcp"),
                             "http://fixture.invalid:8765/_nexus/refresh-activity")

    def setUp(self):
        self.stub = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        self.stub.mode, self.stub.seen, self.stub.lost, self.stub.result = "json", [], False, None
        self.stub.markdown = ' \n# é\n<html> raw </html>\n"quoted"\n(empty)\n '
        self.thread = threading.Thread(target=self.stub.serve_forever, daemon=True)
        self.thread.start()
        self.client = GlimpseClient(url=f"http://127.0.0.1:{self.stub.server_port}/mcp", token="secret-stub", timeout=.05)

    def tearDown(self):
        self.stub.shutdown()
        self.stub.server_close()
        self.thread.join()

    def call(self):
        return self.client.call("glimpse", "run", {"render_spec": {"node": "abcd1234"}, "as_markdown": True})

    def test_json_envelopes_and_exact_markdown(self):
        self.assertEqual(self.call(), self.stub.markdown)
        seen = self.stub.seen
        self.assertEqual([x[0]["method"] for x in seen], ["initialize", "notifications/initialized", "tools/call"])
        self.assertNotIn("id", seen[1][0])
        self.assertEqual(seen[0][0]["params"]["protocolVersion"], "2025-11-25")
        self.assertEqual(seen[2][0]["params"], {"name": "glimpse", "arguments": {"verb": "run", "params": {"render_spec": {"node": "abcd1234"}, "as_markdown": True}}})
        headers = {k.lower(): v for k, v in seen[2][1].items()}
        self.assertEqual(headers["mcp-session-id"], "stub-session")
        self.assertEqual(headers["mcp-protocol-version"], "2025-06-18")
        self.assertEqual(headers["authorization"], "Bearer secret-stub")
        self.assertEqual(self.client.timeout, .05)
        self.assertEqual(GlimpseClient(url="http://unused", token="x").timeout, 30)

    def test_real_transport_timing_covers_handshake_notification_and_body_without_content(self):
        events = []

        def record(phase, **fields):
            events.append({**glimpse_client._VIEW_TRACE.get(), "phase": phase, **fields})

        self.stub.mode = "sse-open"
        with patch.object(glimpse_client, "_view_timing_event", side_effect=record):
            with glimpse_client.view_timing("/api/glimpse/render") as trace:
                client = GlimpseClient(url=self.client.url, token="secret-stub", timeout=.05)
                self.assertEqual(client.call("glimpse", "run", {
                    "render_spec": {"node": "[ap:AB1234]"}, "as_markdown": True,
                }), self.stub.markdown)
        self.assertIsNone(glimpse_client._VIEW_TRACE.get())
        self.assertEqual({row["trace"] for row in events}, {trace})
        self.assertEqual([row["method"] for row in events if row["phase"] == "RPC start"],
                         ["initialize", "notifications/initialized", "tools/call"])
        self.assertEqual(sum(row["phase"] == "response headers" for row in events), 3)
        self.assertEqual(sum(row["phase"] == "first SSE line received" for row in events), 1)
        self.assertEqual(sum(row["phase"] == "response body received" for row in events), 2)
        self.assertEqual([row["target"] for row in events if row["phase"] == "RPC start"],
                         [None, None, "[ap:AB1234]"])
        serialized = json.dumps(events)
        self.assertNotIn("secret-stub", serialized)
        self.assertNotIn(self.stub.markdown, serialized)
        self.assertEqual(events[0]["phase"], "route start")
        self.assertEqual(events[-1]["phase"], "route end")

    def test_sse_multiline_unrelated_and_open_stream(self):
        for mode in ("sse", "sse-open"):
            with self.subTest(mode=mode):
                self.stub.mode = mode
                self.assertEqual(self.call(), self.stub.markdown)

    def test_structured_string_not_json_quoted(self):
        self.stub.mode = "structured"
        self.assertEqual(self.call(), self.stub.markdown)

    def test_structured_catalog(self):
        self.stub.mode = "catalog"
        self.assertEqual(self.client.call("slice_group", "list", {"detail": "full"}), {"groups": [{"id": "grp-1", "name": "One"}]})

    def test_errors_and_secret_redaction(self):
        for mode in ("init-error", "rpc-error", "tool-error", "structured-error", "malformed-content", "malformed", "short", "sse-short", "timeout"):
            with self.subTest(mode=mode):
                self.stub.mode = mode
                self.client._ready = False
                with self.assertRaises(GlimpseError) as caught:
                    self.call()
                self.assertNotIn("secret-stub", str(caught.exception))

    def test_session_loss_reinitializes_only_once(self):
        self.stub.mode = "lost"
        self.assertEqual(self.call(), self.stub.markdown)
        self.assertEqual(sum(b["method"] == "initialize" for b, h in self.stub.seen), 2)
        self.stub.mode = "always-lost"
        before = len(self.stub.seen)
        with self.assertRaisesRegex(GlimpseError, "one reinitialization"):
            self.call()
        self.assertEqual(sum(b["method"] == "tools/call" for b, h in self.stub.seen[before:]), 2)

    def test_cache_refresh_never_replayed(self):
        for mode in ("always-lost", "short", "timeout"):
            with self.subTest(mode=mode):
                self.stub.mode = mode
                before = len(self.stub.seen)
                with self.assertRaises(GlimpseError):
                    self.client.call("system", "cache.refresh", {})
                self.assertEqual(sum(b["method"] == "tools/call" for b, h in self.stub.seen[before:]), 1)

    # ---- include_rows (UnitSpec S §6.3): the envelope as each transport carries it, faults keep their code

    def rows_call(self, include_rows=True):
        params = {"render_spec": {"node": "abcd1234"}, "as_markdown": True}
        if include_rows is not None:
            params["include_rows"] = include_rows
        return self.client.call("glimpse", "run", params)

    def test_envelope_from_structured_content_or_its_text_twin(self):
        for name in ("anchor_dock", "node_parcel", "raw_root_created_asc_tap"):
            record = ENVELOPES[name]
            envelope = record["structuredContent"]
            for form in ("structured", "text-twin"):
                with self.subTest(name=name, form=form):
                    result = mcp_result(record)
                    if form == "text-twin":
                        del result["structuredContent"]
                    self.stub.result = result
                    self.assertEqual(self.rows_call(), envelope)

    def test_envelope_only_when_rows_were_asked(self):
        record = ENVELOPES["node_parcel"]
        self.stub.result = mcp_result(record)
        for flag in (None, False):
            with self.subTest(include_rows=flag):
                self.assertEqual(self.rows_call(flag), record["text"][0])  # the legacy text path, unchanged

    def test_json_looking_markdown_stays_literal(self):
        for text in ('{"markdown": "x"}', '{"markdown": "x", "rows": "no"}', '[1, 2]', '"quoted"', '{"rows": []}', "# plain"):
            with self.subTest(text=text):
                self.stub.result = {"content": [{"type": "text", "text": text}]}
                self.assertEqual(self.rows_call(), text)
        self.stub.result = None
        self.assertEqual(self.rows_call(), self.stub.markdown)

    def test_structured_fault_keeps_code_and_message(self):
        refusal = PRE_S1["forbidden_run"]
        for form in ("structured", "text-twin", "is-error", "is-error-structured"):
            with self.subTest(form=form):
                text = json.dumps(refusal, separators=(",", ":"))
                self.stub.result = {"content": [{"type": "text", "text": text}]}
                if form in ("structured", "is-error-structured"):
                    self.stub.result["structuredContent"] = refusal
                if form.startswith("is-error"):
                    self.stub.result["isError"] = True
                with self.assertRaises(GlimpseError) as caught:
                    self.rows_call()
                self.assertEqual(caught.exception.error, {"code": "forbidden_parameter", "message": refusal["error"]["message"]})
                self.assertEqual(str(caught.exception), refusal["error"]["message"])
                self.assertTrue(caught.exception.error["message"].startswith("forbidden parameter 'include_rows'; allowed parameters:"))

    def test_real_fault_transports_and_unchanged_messages(self):
        stale = ENVELOPES["stale_focus"]
        self.stub.result = mcp_result(stale)
        with self.assertRaises(GlimpseError) as caught:
            self.rows_call()
        self.assertEqual(caught.exception.error["code"], "glimpse_request_failed")
        # The fault's own message, once: never the dict's repr (which repeats it inside its legacy result).
        self.assertEqual(str(caught.exception), stale["structuredContent"]["error"]["message"])
        # Without include_rows the structured fault still raises, and keeps its code; a text-only JSON fault stays text.
        self.stub.result = mcp_result(ENVELOPES["unknown_parameter"])
        with self.assertRaises(GlimpseError) as caught:
            self.rows_call(None)
        self.assertEqual(caught.exception.error["code"], "forbidden_parameter")
        self.stub.result = {"content": [{"type": "text", "text": json.dumps(PRE_S1["forbidden_run"])}]}
        self.assertEqual(self.rows_call(None), json.dumps(PRE_S1["forbidden_run"]))
        # An isError reply's JSON text preserves both message and typed code/extra even without include_rows.
        self.stub.result["isError"] = True
        with self.assertRaises(GlimpseError) as caught:
            self.rows_call(None)
        self.assertEqual(str(caught.exception), PRE_S1["forbidden_run"]["error"]["message"])
        self.assertEqual(caught.exception.error["code"], "forbidden_parameter")
        # Contract C tab/broker codes and extra survive text-only isError replies with redaction.
        broker_fault = {"success": False, "error": {"code": "unknown_target_tab",
                        "message": "missing target secret-stub", "extra": {"available_endpoints": ["tab-1"]}}}
        self.stub.result = {"isError": True, "content": [{"type": "text", "text": json.dumps(broker_fault)}]}
        with self.assertRaises(GlimpseError) as caught:
            self.rows_call(None)
        self.assertEqual(caught.exception.error, {"code": "unknown_target_tab", "message": "missing target [redacted]",
                                                  "extra": {"available_endpoints": ["tab-1"]}})
        # String errors carry no structured code, and the bearer value is redacted inside a structured message.
        self.stub.result = {"structuredContent": {"success": False, "error": {"code": "x", "message": "bad secret-stub"}}}
        with self.assertRaises(GlimpseError) as caught:
            self.rows_call()
        self.assertEqual(caught.exception.error, {"code": "x", "message": "bad [redacted]"})
        self.assertNotIn("secret-stub", str(caught.exception))
        self.stub.result = None
        self.stub.mode = "structured-error"
        with self.assertRaises(GlimpseError) as caught:
            self.rows_call()
        self.assertIsNone(caught.exception.error)

    def test_missing_credentials_and_lookup_reuse(self):
        with patch("glimpse_client._token", return_value=None), patch("glimpse_client._mcp_url", return_value="http://unused"):
            with self.assertRaisesRegex(GlimpseError, "token missing"):
                GlimpseClient()
        with patch("glimpse_client._token", return_value="stub"), patch("glimpse_client._mcp_url", return_value="http://unused"):
            client = GlimpseClient()
            self.assertEqual(client.url, "http://unused")


if __name__ == "__main__":
    unittest.main()
