"""Expanded sidebar rows' glances: byte-bounded Claude tail reads through claude_records.read_tail_records,
shared message projection (opencode_programs.glance_messages), OpenCode glance call projection, and the
read-only GET /api/claude/glance route."""
from __future__ import annotations

import scratch_settings  # noqa: F401
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import uuid
from http.server import ThreadingHTTPServer
from unittest.mock import patch

PANE_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PANE_DIR.parent / "scripts"
for _p in (str(PANE_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import claude_glance  # noqa: E402
import claude_reader  # noqa: E402
import claude_records  # noqa: E402
import opencode_records  # noqa: E402
import server  # noqa: E402
from claude_glance import ClaudeGlance  # noqa: E402
from opencode_programs import GLANCE_MESSAGES, GLANCE_TEXT, OpenCodePrograms, Unavailable, glance_messages  # noqa: E402

NOW = 1800000000.0
SESSION = "00000000-0000-4000-8000-0000000000a1"


def uid(n: int) -> str:
    return str(uuid.UUID(int=n))


def stamp(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)) + ".000Z"


def prompt(n: int, text: str, **extra) -> dict:
    return {
        "sessionId": SESSION, "uuid": uid(n), "parentUuid": None, "type": "user", "version": "2.1.300",
        "isSidechain": False, "timestamp": stamp(NOW + n), "origin": {"kind": "human"},
        "message": {"role": "user", "content": text}, **extra,
    }


def said(n: int, blocks: list[dict], step: str | None = None, **extra) -> dict:
    return {
        "sessionId": SESSION, "uuid": uid(n), "parentUuid": uid(n - 1), "type": "assistant", "version": "2.1.300",
        "isSidechain": False, "timestamp": stamp(NOW + n),
        "message": {"role": "assistant", "id": step or f"msg_{n}", "model": "claude-opus-5-5", "content": blocks},
        **extra,
    }


def text_row(n: int, words: str, step: str | None = None, **extra) -> dict:
    return said(n, [{"type": "text", "text": words}], step, **extra)


def call_row(n: int, call_id: str, name: str = "Bash", inp: dict | None = None, step: str | None = None) -> dict:
    return said(n, [{"type": "tool_use", "id": call_id, "name": name, "input": inp or {"command": "ls -la"}}], step)


def result_row(n: int, call_id: str, error: bool = False, body: str = "ok") -> dict:
    return {
        "sessionId": SESSION, "uuid": uid(n), "parentUuid": uid(n - 1), "type": "user", "version": "2.1.300",
        "isSidechain": False, "timestamp": stamp(NOW + n), "sourceToolAssistantUUID": uid(n - 1),
        "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call_id, "is_error": error,
                                                 "content": body}]},
    }


def session_facts(path: Path | str | None, *, native_id: str = SESSION, copy: str = "live") -> dict:
    return {
        "id": f"cc-{native_id}",
        "engine_session_id": native_id,
        "transcript_path": str(path) if path is not None else None,
        "copy": copy,
    }


class ClaudeGlanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / (SESSION + ".jsonl")
        self.glance = ClaudeGlance()

    def write(self, rows: list[dict], mode: str = "w") -> None:
        with self.path.open(mode, encoding="utf-8") as out:
            for row in rows:
                out.write(json.dumps(row, ensure_ascii=False) + "\n")

    def test_messages_match_merged_prose_under_glance_rule(self):
        rows = [
            prompt(1, "the job: build the glance"),
            said(2, [{"type": "thinking", "thinking": "private", "signature": "s"}]),
            text_row(3, "first answer"),
        ]
        rows += [text_row(4 + i, f"answer {i}") for i in range(6)]
        rows += [
            text_row(10, "part one", step="msg_split"),
            text_row(11, "part two", step="msg_split"),
            prompt(12, "meta text", isMeta=True),
            text_row(13, "a subagent's words", isSidechain=True, agentId="a1b2"),
            result_row(14, "toolu_x"),
            prompt(15, "a later prompt from Dan"),
            text_row(16, "y" * 2000),
        ]
        self.write(rows)
        with self.path.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"type": "api-request-blob", "message": {"content": [{"type": "text", "text": "copy"}]}}) + "\n")

        got = self.glance.glance(session_facts(self.path))
        self.assertEqual((got["status"], got["copy"], got["backend"]), ("complete", "live", "claude"))
        texts = [m["text"] for m in got["messages"]]
        self.assertEqual(len(texts), GLANCE_MESSAGES)
        self.assertEqual(texts, [
            "answer 4", "answer 5", "part one\n\npart two", "a later prompt from Dan",
            "y" * GLANCE_TEXT + "…",
        ])
        self.assertEqual([m["role"] for m in got["messages"]][-2:], ["user", "assistant"])
        self.assertEqual(got["messages"][-1]["chars"], 2000)
        self.assertEqual((got["model"], got["lastAt"]), ("claude-opus-5-5", NOW + 16))
        self.assertIsNone(got["call"])
        self.assertFalse(got["partial"])
        self.assertEqual(got["read"]["mode"], "tail")
        self.assertEqual(got["messages"], glance_messages(
            (m["role"], m["time"], m["text"], m["chars"]) for m in reversed(got["messages"])))

    def test_latest_call_status_and_preview_from_transcript_records(self):
        self.write([prompt(1, "go"), text_row(2, "running ls"), call_row(3, "toolu_a", inp={"command": "ls -la /tmp"})])
        got = self.glance.glance(session_facts(self.path))
        c = got["call"]
        self.assertEqual((c["name"], c["status"], c["time"], c["resultTime"]),
                         ("Bash", "pending-or-missing", NOW + 3, None))
        self.assertEqual(c["previewData"]["status"], "available")
        self.assertEqual(dict(c["previewData"]["value"]["entries"])["command"]["head"], "ls -la /tmp")

        self.write([result_row(4, "toolu_a")], mode="a")
        got2 = self.glance.glance(session_facts(self.path))
        self.assertEqual(got2["read"]["mode"], "tail")
        c2 = got2["call"]
        self.assertEqual((c2["status"], c2["time"], c2["resultTime"]), ("stored", NOW + 3, NOW + 4))

        self.write([call_row(5, "toolu_d", name="Edit", inp={"file_path": "/z"}), result_row(6, "toolu_d", error=True)], mode="a")
        c3 = self.glance.glance(session_facts(self.path))["call"]
        self.assertEqual((c3["name"], c3["status"], c3["resultTime"]), ("Edit", "error", NOW + 6))

    def test_only_the_bounded_tail_is_read_without_reading_whole_file(self):
        filler = "z" * 3000
        rows = [prompt(1, "early prompt"), text_row(2, "early answer")]
        for i in range(40):
            rows += [call_row(3 + 2 * i, f"toolu_{i}"), result_row(4 + 2 * i, f"toolu_{i}", body=filler)]
        rows += [text_row(100, "the latest answer")]
        self.write(rows)
        size = self.path.stat().st_size
        self.assertGreater(size, 65536)

        with patch.object(claude_glance, "TAIL_LIMIT", 32768), \
                patch.object(claude_records, "read_records", side_effect=AssertionError("must not read whole file")):
            got = self.glance.glance(session_facts(self.path))
        self.assertEqual(got["read"]["mode"], "tail")
        self.assertEqual(got["read"]["size"], size)
        self.assertLessEqual(got["read"]["bytes"], 32768)
        self.assertLess(got["read"]["bytes"], size)
        self.assertEqual([m["text"] for m in got["messages"]], ["the latest answer"])
        self.assertTrue(got["partial"])
        self.assertEqual(got["call"]["name"], "Bash")

        # Within the default 8 MiB tail bound, this ~130 KiB file reaches BOF and is not partial.
        full = self.glance.glance(session_facts(self.path))
        self.assertEqual([m["text"] for m in full["messages"]], ["early prompt", "early answer", "the latest answer"])
        self.assertFalse(full["partial"])
        self.assertEqual(full["read"]["bytes"], size)

    def test_missing_or_corrupt_transcript_and_invalid_facts_fail_loudly(self):
        with self.assertRaises(claude_records.CopyUnavailableError):
            self.glance.glance(session_facts(self.path.with_name("missing.jsonl")))

        self.path.write_text('{"uuid":"u1"}\n{not-json\n', encoding="utf-8")
        with self.assertRaises(claude_records.ClaudeReadError):
            self.glance.glance(session_facts(self.path))

        for bad in (None, "bare-uuid", {"copy": "historical", "id": "cc-1", "engine_session_id": SESSION},
                    {"copy": "live", "id": "cc-1", "engine_session_id": "not-a-uuid"}):
            with self.assertRaises(claude_reader.ReaderError):
                self.glance.glance(bad)


class OpenCodeGlanceCallTests(unittest.TestCase):
    def _messages(self, status: str, *, settled: bool = False) -> list[dict]:
        ms = lambda s: int(s * 1000)
        tool = {
            "id": "prt_tool1", "type": "tool", "name": "bash",
            "state": {"status": status, "input": {"command": "pytest -q", "description": "tests"},
                      **({"output": "ok"} if status == "completed" else {})},
            "time": {"created": ms(NOW - 30), **({"completed": ms(NOW - 5)} if status == "completed" else {})},
        }
        older = {
            "id": "msg_old", "type": "assistant", "time": {"created": ms(NOW - 90), "completed": ms(NOW - 80)},
            "content": [{"id": "prt_old", "type": "tool", "name": "read",
                         "state": {"status": "completed", "input": {"filePath": "/a"}, "output": "x"},
                         "time": {"created": ms(NOW - 89), "completed": ms(NOW - 85)}}],
        }
        step = {
            "id": "msg_new", "type": "assistant",
            "time": {"created": ms(NOW - 31), **({"completed": ms(NOW - 4)} if settled else {})},
            "content": [{"type": "text", "text": "running the tests"}, tool],
        }
        return [older, step]

    def test_opencode_glance_carries_messages_and_latest_call(self):
        sid = "ses_seat0000001"
        session_obj = {"id": sid, "title": "Worker", "time": {"updated": int(NOW * 1000)}}

        def fake_request(path: str):
            if path == f"/api/session/{sid}":
                return session_obj
            raise Unavailable(f"unexpected {path}")

        with patch.object(opencode_records, "read_conversation", return_value={"messages": self._messages("running")}):
            got = OpenCodePrograms(request=fake_request).glance(sid)
        self.assertEqual((got["status"], got["copy"], got["id"]), ("complete", "live", sid))
        self.assertEqual([m["text"] for m in got["messages"]], ["running the tests"])
        self.assertEqual((got["call"]["name"], got["call"]["time"], got["call"]["resultTime"]), ("bash", NOW - 30, None))
        self.assertEqual(dict(got["call"]["previewData"]["value"]["entries"])["command"]["head"], "pytest -q")

        with patch.object(opencode_records, "read_conversation", return_value={"messages": self._messages("completed", settled=True)}):
            c = OpenCodePrograms(request=fake_request).glance(sid)["call"]
        self.assertEqual((c["status"], c["time"], c["resultTime"]), ("stored", NOW - 30, NOW - 5))

        with patch.object(opencode_records, "read_conversation",
                          return_value={"messages": [{"id": "msg_u", "type": "user", "text": "hi", "time": {"created": int(NOW * 1000)}}]}):
            self.assertIsNone(OpenCodePrograms(request=fake_request).glance(sid)["call"])


class GlanceRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / (SESSION + ".jsonl")
        self.path.write_text(json.dumps(prompt(1, "hello glance")) + "\n", encoding="utf-8")
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()

    def _request(self, route: str, method: str = "GET"):
        conn = http.client.HTTPConnection(*self.httpd.server_address, timeout=5)
        try:
            conn.request(method, route)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    def test_claude_glance_route_serves_bounded_tail_and_refuses_wrong_engine_or_missing_copy(self):
        live_facts = session_facts(self.path)
        with patch.object(server.Handler, "_source", return_value=("claude", (live_facts["id"],), live_facts)):
            status, reply = self._request(f"/api/claude/glance?session={live_facts['id']}")
        self.assertEqual((status, reply["uuid"], reply["backend"], reply["read"]["mode"]),
                         (200, SESSION, "claude", "tail"))
        self.assertEqual([m["text"] for m in reply["messages"]], ["hello glance"])

        with patch.object(server.Handler, "_source", return_value=("opencode", ("ses_seat0000001",), {"copy": "live"})):
            wrong_code, wrong_body = self._request("/api/claude/glance?session=ses_seat0000001")
        self.assertEqual((wrong_code, wrong_body["status"]), (409, "wrong_engine"))

        missing_facts = session_facts(self.path.with_name("gone.jsonl"))
        with patch.object(server.Handler, "_source", return_value=("claude", (missing_facts["id"],), missing_facts)):
            gone_code, gone_body = self._request(f"/api/claude/glance?session={missing_facts['id']}")
        self.assertEqual((gone_code, gone_body["status"]), (404, "copy_unavailable"))


if __name__ == "__main__":
    unittest.main()
