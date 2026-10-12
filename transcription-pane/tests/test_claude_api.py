import http.client
import json
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
from claude_reader import ClaudeReader
from test_claude_reader import SESSION, record


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        path = Path(self.temp.name) / (SESSION + ".jsonl")
        path.write_text(json.dumps(record(1)) + "\n")
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.claude_reader = ClaudeReader([{"id": "test", "root": self.temp.name}])
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_port

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, path, method="GET", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, headers=headers or {})
        response = conn.getresponse()
        body = response.read()
        result = response.status, dict(response.getheaders()), json.loads(body)
        conn.close()
        return result

    def test_real_routes_and_schema_echo(self):
        status, headers, result = self.request("/api/claude/sessions")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        row = result["sessions"][0]
        status, _, page = self.request("/api/claude/events?" + urlencode({"sessionRef": row["sessionRef"], "scopeRef": row["scopes"][0]["scopeRef"]}))
        self.assertEqual(status, 200)
        status, _, context = self.request("/api/claude/context?" + urlencode({"targetRef": page["targetRef"], "targetRevision": 7}))
        self.assertEqual(status, 200)
        self.assertEqual(context["targetRevision"], 7)
        self.assertEqual(context["text"], "[USER]\nhello")
        self.assertEqual(context["backend"], "claude")
        self.assertEqual(context["schemaVersion"], 1)

    def test_origin_host_site_and_no_cors(self):
        for headers in ({"Host": "evil:9911"}, {"Host": "127.0.0.1:9911"},
                        {"Origin": "http://127.0.0.1:9899"}, {"Sec-Fetch-Site": "cross-site"},
                        {"Origin": "https://example.com"}):
            status, response_headers, _ = self.request("/api/claude/sessions", headers=headers)
            self.assertEqual(status, 403)
            self.assertNotIn("Access-Control-Allow-Origin", response_headers)
        self.assertEqual(self.request("/api/claude/sessions", headers={"Origin": f"http://127.0.0.1:{self.port}"})[0], 200)
        self.assertEqual(self.request("/api/claude/sessions", "OPTIONS")[0], 403)

    def test_unknown_duplicate_empty_path_fields_and_methods(self):
        for suffix in ("?path=/etc/passwd", "?cursor=x&cursor=y", "?cursor=", "?workspace=x&unknown=x"):
            self.assertEqual(self.request("/api/claude/sessions" + suffix)[0], 400)
        self.assertEqual(self.request("/api/claude/context")[0], 400)
        self.assertEqual(self.request("/api/claude/sessions", "POST")[0], 405)
        self.assertEqual(self.request("/api/claude/not-real")[0], 404)

    def test_binding_unqualified_mutations_disabled(self):
        binding = self.request("/api/claude/binding")[2]
        self.assertEqual(binding["binding"], "unbound")
        self.assertFalse(binding["capabilities"]["nativeInput"])
        for route in ("arm", "release", "send", "delivery", "control"):
            self.assertNotEqual(self.request("/api/claude/" + route, "POST")[0], 200)
            self.assertNotEqual(self.request("/api/claude/" + route)[0], 200)

    def test_http_diagnostics_delta_and_stale_epoch(self):
        path = Path(self.temp.name) / (SESSION + ".jsonl")
        path.write_text("not-json\n" * 205 + json.dumps(record(1)) + "\n")
        row = self.request("/api/claude/sessions")[2]["sessions"][0]
        address = {"sessionRef": row["sessionRef"], "scopeRef": row["scopes"][0]["scopeRef"]}
        page = self.request("/api/claude/events?" + urlencode(address))[2]
        target = page["targetRef"]
        count = len(page["diagnostics"])
        while page["hasMore"]:
            status, headers, page = self.request("/api/claude/events?" + urlencode({"targetRef": target, "cursor": page["nextCursor"]}))
            self.assertEqual(status, 200)
            self.assertEqual(headers["Cache-Control"], "no-store")
            count += len(page["diagnostics"])
        self.assertEqual(count, 205)
        with path.open("a") as f:
            f.write(json.dumps(record(2, 1, content="new 🌈")) + "\n")
        status, _, delta = self.request("/api/claude/events?" + urlencode({"targetRef": target, "cursor": page["deltaCursor"]}))
        self.assertEqual(status, 200)
        self.assertEqual(delta["change"], "append")
        self.assertEqual(delta["events"][0]["text"], "new 🌈")
        path.write_text(json.dumps(record(3, content="replacement")) + "\n")
        self.assertEqual(self.request("/api/claude/events?" + urlencode({"targetRef": target}))[0], 409)

    def test_actual_http_full_envelope_bound_and_outage(self):
        reader = self.httpd.claude_reader
        with patch.object(reader, "sessions", return_value={"text": "x" * (8 * 1024 * 1024)}):
            status, _, body = self.request("/api/claude/sessions")
            self.assertEqual(status, 413)
            self.assertEqual(body["status"], "response-limit")
            self.assertNotIn("text", body)
        with patch.object(reader, "sessions", side_effect=OSError("temporary outage")):
            status, _, body = self.request("/api/claude/sessions")
            self.assertEqual(status, 502)
            self.assertEqual(body["status"], "read-failure")

    def test_binding_authority_conflict_is_explicit_http_failure(self):
        self.httpd.claude_controller = Mock()
        self.httpd.claude_controller.state.side_effect = server.ControllerError("managed operation owns authority")
        try:
            status, headers, body = self.request("/api/claude/binding")
        except http.client.RemoteDisconnected:
            self.fail("native authority refusal must not close the HTTP connection without a bounded error")
        self.assertEqual(status, 502)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(body["status"], "read-failure")
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_http_exact_envelope_limit_and_over_no_prefix(self):
        limit = 8 * 1024 * 1024
        for length, expected in ((limit - len(b'{"text":""}'), 200), (limit - len(b'{"text":""}') + 1, 413)):
            with self.subTest(length=length), patch.object(self.httpd.claude_reader, "sessions", return_value={"text": "x" * length}):
                status, headers, body = self.request("/api/claude/sessions")
                self.assertEqual(status, expected)
                self.assertEqual(headers["Cache-Control"], "no-store")
                if expected == 200:
                    self.assertEqual(body["text"], "x" * length)
                else:
                    self.assertNotIn("text", body)

    def test_http_branch_choice_scope_mismatch_and_index_eviction(self):
        path = Path(self.temp.name) / (SESSION + ".jsonl")
        path.write_text("".join(json.dumps(r) + "\n" for r in (record(1), record(2, 1, content="A"), record(3, 1, content="B"))))
        row = self.request("/api/claude/sessions")[2]["sessions"][0]
        address = {"sessionRef": row["sessionRef"], "scopeRef": row["scopes"][0]["scopeRef"]}
        status, _, choices = self.request("/api/claude/events?" + urlencode(address))
        self.assertEqual(status, 200)
        self.assertEqual(choices["status"], "ambiguous")
        self.assertIsNone(choices["targetRef"])
        self.assertEqual(len(choices["branches"]), 2)
        status, _, chosen = self.request("/api/claude/events?" + urlencode({**address, "leafRef": choices["branches"][0]["leafRef"]}))
        self.assertEqual(status, 200)
        self.assertEqual([e["text"] for e in chosen["events"]], ["hello", "A"])
        self.assertEqual(self.request("/api/claude/events?" + urlencode({**address, "targetRef": chosen["targetRef"]}))[0], 400)
        self.httpd.claude_reader.files.clear()
        status, _, stale = self.request("/api/claude/events?" + urlencode({"targetRef": chosen["targetRef"]}))
        self.assertEqual(status, 409)
        self.assertEqual(stale["status"], "stale-epoch")


if __name__ == "__main__":
    unittest.main()
