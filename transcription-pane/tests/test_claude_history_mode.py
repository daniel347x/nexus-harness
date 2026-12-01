"""Whole-history Refine mode: uncropped eligible prose and JS-parity block boundaries."""
import scratch_settings
import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import conversation_rows
import server
from claude_reader import BODY_LIMIT, ClaudeReader, ReaderError
from claude_live import ClaudeFacade
from test_claude_live import InertHost
from test_claude_reader import SESSION, record, uid
from test_claude_rows_pane import RowsHost, CheckedClient

SEPARATOR = "\n\n---\n\n"


def context_prose(event):
    """U31 P1's one admission rule. Absent at the pinned base: every parity test is red on this name."""
    return conversation_rows.context_prose(event)


def sdk_user_record(number, parent, text):
    """A headless stream-json SDK user input: no origin key at all (the reader refuses an origin: null)."""
    row = record(number, parent, content=text, promptSource="sdk", turnOrigin="sdk",
                 entrypoint="sdk-cli", userType="external")
    row.pop("origin")
    return row


def utf16_len(text):
    """JavaScript String.length: UTF-16 code units, not Python code points."""
    return len(text.encode("utf-16-le")) // 2


def js_slice(text, start, end):
    """JavaScript text.slice(start, end) over the same UTF-16 code units."""
    return text.encode("utf-16-le")[2 * start:2 * end].decode("utf-16-le")


def bulk(prefix, repeats=1200):
    # 68,000 bytes per message; six of them exceed the retired 400 KiB context ceiling.
    return prefix + " " + ("x" * 64 + "🌈") * repeats


def native_rows(count=6):
    rows, parent = [], None
    for number in range(1, count + 1):
        kind = "user" if number % 2 else "assistant"
        body = bulk("PART-" + str(number))
        rows.append(record(number, parent, kind, body if kind == "user" else [{"type": "text", "text": body}]))
        parent = number
    return rows


class NativeHistoryModeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "project" / (SESSION + ".jsonl")
        self.path.parent.mkdir()
        self.reader = ClaudeReader([{"id": "test", "root": str(self.root), "native": False}])

    def tearDown(self):
        self.temp.cleanup()

    def write(self, rows):
        self.path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                             encoding="utf-8")

    def page(self):
        for _ in range(30):
            sessions = self.reader.sessions()["sessions"]
            if sessions and sessions[0]["status"] in ("complete", "incomplete-tail"):
                main = next(s for s in sessions[0]["scopes"] if s["label"] == "main")
                page = self.reader.events(sessionRef=sessions[0]["sessionRef"], scopeRef=main["scopeRef"])
                self.assertIsNotNone(page["targetRef"])
                return page
        self.fail("index did not finish")

    def test_whole_history_uncropped_beyond_400kib_with_utf16_boundaries(self):
        rows = native_rows()
        self.write(rows)
        page = self.page()
        whole = self.reader.context(page["targetRef"], 1, historyMode="whole")
        self.assertEqual(whole["historyMode"], "whole")
        self.assertGreater(whole["bytes"], 400 * 1024)
        self.assertEqual((whole["turns"], whole["users"], len(whole["historyBoundaries"])), (6, 3, 6))
        expected = []
        for number in range(1, 7):
            label = "[USER]" if number % 2 else "[ASSISTANT]"
            expected.append(label + "\n" + bulk("PART-" + str(number)))
        self.assertEqual(whole["text"], SEPARATOR.join(expected))
        self.assertEqual([b["id"] for b in whole["historyBoundaries"]],
                         [uid(number) for number in range(1, 7)])
        self.assertEqual([b["end"] for b in whole["historyBoundaries"]],
                         [utf16_len(SEPARATOR.join(expected[:number])) for number in range(1, 7)])
        # The lead's core consumes text.slice(previousEnd, end): exactly one block each time.
        previous = 0
        for index, boundary in enumerate(whole["historyBoundaries"]):
            self.assertEqual(js_slice(whole["text"], previous, boundary["end"]),
                             (SEPARATOR if index else "") + expected[index])
            previous = boundary["end"]
        self.assertEqual(previous, utf16_len(whole["text"]))  # JS text.length parity
        self.assertNotEqual(previous, len(whole["text"]))  # astral chars prove UTF-16, not code points

    def test_budgeted_default_and_explicit_keep_current_crop_and_boundary(self):
        self.write(native_rows())
        page = self.page()
        default = self.reader.context(page["targetRef"], 1)
        explicit = self.reader.context(page["targetRef"], 1, historyMode="budgeted")
        fields = ("text", "bytes", "turns", "users", "historyBoundaries", "historyMode", "exclusions")
        self.assertEqual({key: default[key] for key in fields}, {key: explicit[key] for key in fields})
        self.assertEqual((default["historyMode"], default["turns"]), ("budgeted", 1))
        self.assertLessEqual(default["bytes"], 50 * 1024)
        self.assertEqual(default["historyBoundaries"], [{"id": uid(6), "end": utf16_len(default["text"])}])
        self.assertTrue(default["text"].startswith("[ASSISTANT]\n…"))
        # A larger budget still crops the oldest included block; its id names its record.
        cropped = self.reader.context(page["targetRef"], 1, 200 * 1024)
        self.assertLessEqual(cropped["bytes"], 200 * 1024)
        self.assertEqual(cropped["turns"], 3)
        self.assertEqual(cropped["historyBoundaries"][0]["id"], uid(4))
        self.assertTrue(js_slice(cropped["text"], 0, cropped["historyBoundaries"][0]["end"]).startswith("[ASSISTANT]\n…"))
        self.assertEqual(cropped["historyBoundaries"][-1]["end"], utf16_len(cropped["text"]))

    def test_whole_and_budgeted_extract_the_same_eligible_rows_under_budget(self):
        self.write([record(1, content="alpha 🌈"),
                    record(2, 1, kind="assistant", content=[{"type": "text", "text": "beta\n\ngamma"}]),
                    record(3, 2, content=[{"type": "tool_result", "tool_use_id": "t", "content": "TOOL"}]),
                    record(4, 3, kind="assistant", content=[{"type": "thinking", "thinking": "SECRET"},
                                                            {"type": "text", "text": "delta"}])])
        page = self.page()
        whole = self.reader.context(page["targetRef"], 1, historyMode="whole")
        budgeted = self.reader.context(page["targetRef"], 1)
        self.assertEqual(whole["text"], SEPARATOR.join(["[USER]\nalpha 🌈",
                                                       "[ASSISTANT]\nbeta\n\ngamma", "[ASSISTANT]\ndelta"]))
        self.assertEqual(whole["text"], budgeted["text"])
        self.assertEqual(whole["historyBoundaries"], budgeted["historyBoundaries"])
        self.assertEqual([b["id"] for b in whole["historyBoundaries"]], [uid(1), uid(2), uid(4)])
        self.assertNotIn("TOOL", whole["text"])
        self.assertNotIn("SECRET", whole["text"])
        self.assertEqual(whole["exclusions"], budgeted["exclusions"])
        self.assertIn(uid(3), str(whole["exclusions"]))

    def test_empty_history_has_no_boundaries(self):
        self.write([record(1, version="future")])  # one excluded record: no eligible prose
        page = self.page()
        for mode in ("budgeted", "whole"):
            with self.subTest(mode=mode):
                context = self.reader.context(page["targetRef"], 1, historyMode=mode)
                self.assertEqual((context["text"], context["turns"], context["historyBoundaries"]), ("", 0, []))
                self.assertEqual(context["historyMode"], mode)

    def test_whole_mode_does_not_consult_the_budget_value(self):
        self.write([record(1, content="whole 🌈")])
        page = self.page()
        expected = self.reader.context(page["targetRef"], 1, historyMode="whole")
        for budget in (None, 0, 1, 401 * 1024):
            with self.subTest(budget=budget):
                result = self.reader.context(page["targetRef"], 1, budget, historyMode="whole")
                self.assertEqual(result["text"], expected["text"])
                self.assertEqual(result["historyBoundaries"], expected["historyBoundaries"])

    def test_invalid_history_mode_is_a_schema_error(self):
        self.write([record(1)])
        page = self.page()
        for value in ("all", "", None, 1, ("whole",)):
            with self.subTest(value=value):
                with self.assertRaises(ReaderError) as error:
                    self.reader.context(page["targetRef"], 1, historyMode=value)
                self.assertEqual((error.exception.code, error.exception.status), (400, "schema"))

    def test_u31_p4_native_event_page_admission_parity(self):
        """P4-B: the real native page and the real context; an incomplete tail writes no row and no block."""
        rows = [
            record(1, content="Question one"),
            record(2, 1, kind="assistant", content=[{"type": "text", "text": "Answer one"}]),
            record(3, 2, content="META-SECRET", isMeta=True),
            record(4, 3, content="<command-name>/compact</command-name>"),
            record(5, 4, content=[{"type": "tool_result", "tool_use_id": "t", "content": "TOOL-RESULT-SECRET"}]),
            record(6, 5, kind="assistant", content=[{"type": "thinking", "thinking": "THINK-SECRET"}]),
            record(7, 6, content="FUTURE-SECRET", version="future"),
            record(8, 7, content="AGENT-SECRET", origin={"kind": "agent"}),
            sdk_user_record(9, 8, "SDK admitted words"),
            record(10, 9, kind="assistant", content=[{"type": "text", "text": "Answer two"}]),
        ]
        self.write(rows)
        with self.path.open("a", encoding="utf-8") as tail:
            # The native source's still-streaming representation: a half-written final JSONL record.
            tail.write('{"sessionId": "%s", "uuid": "00000000-0000-4000-8000-000000000099", '
                       '"type": "assistant", "message": {"role": "assistant", '
                       '"content": [{"type": "text", "text": "TAIL-SECRET' % SESSION)
        self.assertEqual(self.reader.sessions()["sessions"][0]["status"], "incomplete-tail")
        page = self.page()
        context = self.reader.context(page["targetRef"], 1, historyMode="whole")
        self.assertNotIn("TAIL-SECRET", json.dumps(page["events"]))
        self.assertTrue(all(event["partial"] is False for event in page["events"]),
                        "native writes no still-streaming row")
        self.assertNotIn("TAIL-SECRET", context["text"])
        admitted = [boundary["id"] for boundary in context["historyBoundaries"]]
        expected_ids, expected = [], []
        for event in page["events"]:
            # T2's population: the rows this source's own extraction and diagnostics admit first.
            if event["kind"] not in ("user", "assistant") or event["status"] != "stored":
                continue
            if event["textBytes"] > BODY_LIMIT or not (event["text"] or "").strip():
                continue
            prose = context_prose({key: event.get(key) for key in
                                   ("kind", "isMeta", "text", "textBytes", "partial")})
            if prose:
                expected_ids.append(event["uuid"])
                expected.append(prose[0] + "\n" + prose[1])
        self.assertEqual(admitted, expected_ids)
        self.assertEqual(context["text"], SEPARATOR.join(expected))
        self.assertEqual(admitted, [uid(1), uid(2), uid(9), uid(10)])
        for absent in ("META-SECRET", "TOOL-RESULT-SECRET", "THINK-SECRET", "FUTURE-SECRET",
                       "AGENT-SECRET", "TAIL-SECRET"):
            self.assertNotIn(absent, context["text"])
        # The source's own diagnostic still excludes its unsupported-version record (a preserved control).
        self.assertTrue(any(entry["uuid"] == uid(7) and "unsupported-version" in entry["reason"]
                            for entry in context["exclusions"]), context["exclusions"])
        self.assertTrue(any(entry["uuid"] == uid(8) for entry in context["exclusions"]),
                        "a non-human origin record stays excluded by the native extraction")

    def test_u31_p4_native_history_goldens_preserved(self):
        """P4-D: the bulk non-BMP whole/budgeted goldens, and the native exclusion controls, unchanged."""
        self.write(native_rows())
        page = self.page()
        whole = self.reader.context(page["targetRef"], 1, historyMode="whole")
        expected = [("[USER]" if number % 2 else "[ASSISTANT]") + "\n" + bulk("PART-" + str(number))
                    for number in range(1, 7)]
        self.assertEqual(whole["text"], SEPARATOR.join(expected))
        self.assertGreater(whole["bytes"], 400 * 1024)
        self.assertEqual((whole["turns"], whole["users"], len(whole["historyBoundaries"])), (6, 3, 6))
        self.assertEqual([boundary["id"] for boundary in whole["historyBoundaries"]],
                         [uid(number) for number in range(1, 7)])
        self.assertEqual(whole["historyBoundaries"][-1]["end"],
                         len(whole["text"].encode("utf-16-le")) // 2)
        default = self.reader.context(page["targetRef"], 1)
        self.assertTrue(default["text"].startswith("[ASSISTANT]\n…"))
        self.assertLessEqual(default["bytes"], 50 * 1024)
        self.assertEqual([boundary["id"] for boundary in default["historyBoundaries"]], [uid(6)])
        # The existing native exclusion controls, over their own fixture.
        self.write([
            sdk_user_record(11, None, "SDK admitted words"),
            record(12, 11, content="<command-name>/compact</command-name>"),
            record(13, 12, content="AGENT-ORIGIN-SECRET", origin={"kind": "agent"}),
            record(14, 13, content="FUTURE-SECRET", version="future"),
            record(15, 14, kind="assistant", content=[{"type": "text", "text": "Final answer"}]),
        ])
        page = self.page()
        context = self.reader.context(page["targetRef"], 1, historyMode="whole")
        self.assertEqual(context["text"], SEPARATOR.join(["[USER]\nSDK admitted words",
                                                          "[ASSISTANT]\nFinal answer"]))
        self.assertEqual([boundary["id"] for boundary in context["historyBoundaries"]],
                         [uid(11), uid(15)])
        excluded = {entry["uuid"] for entry in context["exclusions"]}
        self.assertEqual(excluded, {uid(12), uid(13), uid(14)})
        for absent in ("AGENT-ORIGIN-SECRET", "FUTURE-SECRET"):
            self.assertNotIn(absent, context["text"])


class HostHistoryModeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.host = InertHost()
        self.reader = ClaudeFacade(ClaudeReader([{"id": "fixture", "root": self.temp.name}]), self.host)
        self.number = 0

    def tearDown(self):
        self.temp.cleanup()

    def add_message(self, text):
        self.number += 1
        if self.number % 2:
            self.host.user(text, uuid="u" + str(self.number))
        else:
            self.host.frame("assistant", [{"type": "text", "text": text}],
                            "a" + str(self.number), message_id="p" + str(self.number))

    def page(self):
        sessions = self.reader.sessions()["sessions"]
        row = sessions[0]
        main = next(scope for scope in row["scopes"] if scope["label"] == "main")
        page = self.reader.events(sessionRef=row["sessionRef"], scopeRef=main["scopeRef"])
        self.assertIsNotNone(page["targetRef"])
        return page

    def test_host_whole_history_beyond_400kib_and_budgeted_parity(self):
        for number in range(1, 7):
            self.add_message(bulk("HOST-" + str(number)))
        page = self.page()
        whole = self.reader.context(page["targetRef"], 1, historyMode="whole")
        self.assertEqual(whole["historyMode"], "whole")
        self.assertGreater(whole["bytes"], 400 * 1024)
        self.assertEqual((whole["turns"], whole["users"], len(whole["historyBoundaries"])), (6, 3, 6))
        expected = []
        for number in range(1, 7):
            label = "[USER]" if number % 2 else "[ASSISTANT]"
            expected.append(label + "\n" + bulk("HOST-" + str(number)))
        self.assertEqual(whole["text"], SEPARATOR.join(expected))
        self.assertEqual([b["id"] for b in whole["historyBoundaries"]],
                         ["u1", "a2", "u3", "a4", "u5", "a6"])
        self.assertEqual(whole["historyBoundaries"][-1]["end"], utf16_len(whole["text"]))
        previous = 0
        for index, boundary in enumerate(whole["historyBoundaries"]):
            self.assertEqual(js_slice(whole["text"], previous, boundary["end"]),
                             (SEPARATOR if index else "") + expected[index])
            previous = boundary["end"]
        default = self.reader.context(page["targetRef"], 1)
        explicit = self.reader.context(page["targetRef"], 1, historyMode="budgeted")
        fields = ("text", "bytes", "turns", "users", "historyBoundaries", "historyMode", "exclusions")
        self.assertEqual({key: default[key] for key in fields}, {key: explicit[key] for key in fields})
        self.assertEqual(default["historyMode"], "budgeted")
        self.assertLess(default["bytes"], whole["bytes"])
        self.assertTrue(default["text"].startswith("[ASSISTANT]\n…"))
        self.assertEqual(default["historyBoundaries"][0]["id"], "a6")

    def test_host_whole_mode_does_not_consult_the_budget_value(self):
        self.add_message("whole host 🌈")
        page = self.page()
        expected = self.reader.context(page["targetRef"], 1, historyMode="whole")
        for budget in (None, 0, 1, 401 * 1024):
            with self.subTest(budget=budget):
                result = self.reader.context(page["targetRef"], 1, budget, historyMode="whole")
                self.assertEqual(result["text"], expected["text"])
                self.assertEqual(result["historyBoundaries"], expected["historyBoundaries"])

    def test_u31_p4_host_event_page_admission_parity(self):
        """P4-A: the replay source's real page and frozen context agree on prose."""
        self._u31_host_parity_case()

    def test_u31_p4_host_stored_event_page_admission_parity(self):
        """P4-A: the durable-row source drives the same real event builder and context loop."""
        self._u31_host_parity_case(stored=True)

    def _u31_host_parity_case(self, stored=False):
        if stored:
            self.host = RowsHost()
        self.host.user("Question one", uuid="u1")
        self.host.frame("assistant", [{"type": "text", "text": "Answer one"}], "a1", message_id="p1")
        self.host.frame("assistant", [{"type": "text", "text": "META-SECRET"}], "a2",
                        message_id="p2", isMeta=True)
        self.host.add({"type": "result", "subtype": "success", "uuid": "r9",
                       "session_id": self.host.record["native_uuid"], "result": "RECEIPT-NOTICE"})
        self.host.frame("assistant", [{"type": "tool_use", "id": "t1", "name": "Read",
                                      "input": {"file": "/tmp/x"}}], "a3", message_id="p3")
        self.host.frame("assistant", [{"type": "thinking", "thinking": "THINK-SECRET"}], "a4",
                        message_id="p4")
        self.host.user("<system-reminder>NOTICE-SECRET</system-reminder>", uuid="u5")
        self.host.user("Recovered echo", uuid="u6", recovery=True)
        self.host.frame("assistant", [{"type": "text", "text": "Answer two"}], "a7", message_id="p7")
        # A still-streaming assistant reply: the host's real partial row, never a settled block.
        self.host.stream({"type": "message_start", "message": {"id": "p8", "role": "assistant"}})
        self.host.stream({"type": "content_block_start", "index": 0,
                          "content_block": {"type": "text", "text": ""}})
        self.host.stream({"type": "content_block_delta", "index": 0,
                          "delta": {"type": "text_delta", "text": "STREAM-SECRET"}})
        if stored:
            self.host.build()
            self.reader = ClaudeFacade(ClaudeReader([{"id": "fixture", "root": self.temp.name}]),
                                       CheckedClient(self.host))
        page = self.page()
        self.assertEqual(page["diagnostics"], [])  # T2: no replay-diagnostic frame in this fixture
        context = self.reader.context(page["targetRef"], 1, historyMode="whole")
        admitted = [boundary["id"] for boundary in context["historyBoundaries"]]
        expected_ids, expected = [], []
        for event in page["events"]:
            with self.subTest(event=event["recordRef"]):
                prose = context_prose({key: event.get(key) for key in
                                       ("kind", "isMeta", "text", "textBytes", "partial")})
                self.assertEqual(bool(prose), event["uuid"] in admitted)
                if prose:
                    expected_ids.append(event["uuid"])
                    expected.append(prose[0] + "\n" + prose[1])
        self.assertEqual(admitted, expected_ids)
        self.assertEqual(context["text"], SEPARATOR.join(expected))
        for absent in ("META-SECRET", "RECEIPT-NOTICE", "THINK-SECRET", "NOTICE-SECRET",
                       "Recovered echo", "STREAM-SECRET"):
            self.assertNotIn(absent, context["text"])
        # Exactly one still-streaming row, and a refused row keeps today's exclusion entry.
        self.assertEqual(sum(1 for event in page["events"] if event["partial"]), 1)
        self.assertEqual([event["text"] for event in page["events"] if event["partial"]],
                         ["STREAM-SECRET"])
        self.assertIn("partial/internal/recovery/tool/unknown", str(context["exclusions"]))

    def test_u31_p14_tool_only_turn_has_no_exclusion(self):
        """CV-279: a genuine settled turn with empty prose is skipped without an exclusion."""
        for stored in (False, True):
            with self.subTest(source="stored" if stored else "replay"):
                self._u31_host_parity_case(stored=stored)
                page = self.page()
                context = self.reader.context(page["targetRef"], 1, historyMode="whole")
                self.assertNotIn("a3", [entry["uuid"] for entry in context["exclusions"]])

    def test_u31_p14_metadata_partial_entries_and_prose_are_preserved(self):
        """P14 preserves the metadata and partial exclusions, text and UTF-16 boundaries."""
        blocks = ["[USER]\nQuestion one", "[ASSISTANT]\nAnswer one",
                  "[ASSISTANT]\nAnswer two"]
        expected_text = SEPARATOR.join(blocks)
        expected_boundaries = [
            {"id": identity, "end": utf16_len(SEPARATOR.join(blocks[:index + 1]))}
            for index, identity in enumerate(("u1", "a1", "a7"))
        ]
        for stored in (False, True):
            with self.subTest(source="stored" if stored else "replay"):
                self._u31_host_parity_case(stored=stored)
                page = self.page()
                context = self.reader.context(page["targetRef"], 1, historyMode="whole")
                exclusions = {entry["uuid"]: entry["reason"] for entry in context["exclusions"]}
                partial_uuid = next(event["uuid"] for event in page["events"] if event["partial"])
                self.assertEqual(exclusions["a2"], "partial/internal/recovery/tool/unknown")
                self.assertEqual(exclusions[partial_uuid], "partial/internal/recovery/tool/unknown")
                self.assertEqual(context["text"], expected_text)
                self.assertEqual(context["historyBoundaries"], expected_boundaries)

    def test_u31_p4_host_history_goldens_preserved(self):
        """P4-D: the host bulk non-BMP whole/budgeted goldens, and a replay echo control, unchanged."""
        for number in range(1, 7):
            self.add_message(bulk("HOST-" + str(number)))
        self.host.user("RECOVERY-ECHO-SECRET", uuid="u9", recovery=True)
        page = self.page()
        whole = self.reader.context(page["targetRef"], 1, historyMode="whole")
        expected = [("[USER]" if number % 2 else "[ASSISTANT]") + "\n" + bulk("HOST-" + str(number))
                    for number in range(1, 7)]
        self.assertEqual(whole["text"], SEPARATOR.join(expected))
        self.assertGreater(whole["bytes"], 400 * 1024)
        self.assertEqual((whole["turns"], whole["users"]), (6, 3))
        self.assertEqual([boundary["id"] for boundary in whole["historyBoundaries"]],
                         ["u1", "a2", "u3", "a4", "u5", "a6"])
        self.assertEqual(whole["historyBoundaries"][-1]["end"],
                         len(whole["text"].encode("utf-16-le")) // 2)
        default = self.reader.context(page["targetRef"], 1)
        self.assertTrue(default["text"].startswith("[ASSISTANT]\n…"))
        self.assertEqual(default["historyBoundaries"][0]["id"], "a6")
        self.assertNotIn("RECOVERY-ECHO-SECRET", whole["text"])
        self.assertIn("u9", str(whole["exclusions"]))


class HistoryModeApiTests(unittest.TestCase):
    """The pane route forwards historyMode to both readers without a schema bump."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        native = Path(self.temp.name) / (SESSION + ".jsonl")
        native.write_text("".join(json.dumps(row) + "\n" for row in (
            record(1, content="A" * 30000),
            record(2, 1, kind="assistant", content=[{"type": "text", "text": "B" * 30000}]))))
        self.host = InertHost()
        self.host.user("H" * 30000, uuid="hu1")
        self.host.frame("assistant", [{"type": "text", "text": "I" * 30000}], "ha2", message_id="hp")
        self.reader = ClaudeFacade(ClaudeReader([{"id": "fixture", "root": self.temp.name}]), self.host)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.claude_reader = self.reader
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, query):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        connection.request("GET", "/api/claude/context?" + urlencode(query))
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        return response.status, body

    def native_page(self):
        reader = self.reader.history
        for _ in range(30):
            sessions = reader.sessions()["sessions"]
            if sessions and sessions[0]["status"] in ("complete", "incomplete-tail"):
                main = next(s for s in sessions[0]["scopes"] if s["label"] == "main")
                page = reader.events(sessionRef=sessions[0]["sessionRef"], scopeRef=main["scopeRef"])
                self.assertIsNotNone(page["targetRef"])
                return page
        self.fail("native index did not finish")

    def host_page(self):
        sessions = self.reader.sessions()["sessions"]
        row = sessions[0]
        main = next(scope for scope in row["scopes"] if scope["label"] == "main")
        return self.reader.events(sessionRef=row["sessionRef"], scopeRef=main["scopeRef"])

    def test_api_forwards_whole_and_budgeted_for_native_and_host_targets(self):
        native = self.native_page()
        query = {"targetRef": native["targetRef"], "targetRevision": 1, "budgetBytes": 5 * 1024}
        status, default = self.request(query)
        self.assertEqual(status, 200, default)
        self.assertEqual((default["historyMode"], default["turns"]), ("budgeted", 1))
        self.assertLessEqual(default["bytes"], 5 * 1024)
        code, whole = self.request({**query, "historyMode": "whole"})
        self.assertEqual(code, 200, whole)
        self.assertEqual(whole["historyMode"], "whole")
        self.assertGreater(whole["bytes"], 50 * 1024)  # the explicit whole request ignores the 5 KiB budget
        self.assertEqual(whole["turns"], 2)
        self.assertEqual(len(whole["historyBoundaries"]), 2)
        self.assertEqual(whole["historyBoundaries"][-1]["end"], utf16_len(whole["text"]))
        self.assertEqual(self.request({**query, "historyMode": "all"})[0], 400)
        host = self.host_page()
        status, host_whole = self.request({"targetRef": host["targetRef"], "targetRevision": 1,
                                           "historyMode": "whole"})
        self.assertEqual(status, 200, host_whole)
        self.assertEqual(host_whole["historyMode"], "whole")
        self.assertEqual([b["id"] for b in host_whole["historyBoundaries"]], ["hu1", "ha2"])
        self.assertGreater(host_whole["bytes"], 50 * 1024)


if __name__ == "__main__":
    unittest.main()
