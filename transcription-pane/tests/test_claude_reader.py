import json
import os
import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_reader as cr

SESSION = "00000000-0000-4000-8000-000000000001"


def uid(n):
    return str(uuid.UUID(int=n))


def record(n, parent=None, kind="user", content="hello", **extra):
    return {"sessionId": SESSION, "uuid": uid(n), "parentUuid": uid(parent) if parent else None,
            "type": kind, "version": "synthetic-v1", "isSidechain": False, "cwd": "/fixture",
            "origin": {"kind": "human"}, "message": {"role": kind, "content": content}, **extra}


class ReaderTests(unittest.TestCase):
    def setUp(self):
        base = Path.home() / ".local/state/opencode-companion/claude-cockpit-tests"
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.temp = tempfile.TemporaryDirectory(dir=base)
        self.root = Path(self.temp.name)
        self.path = self.root / "project" / (SESSION + ".jsonl")
        self.path.parent.mkdir()
        self.reader = cr.ClaudeReader([{"id": "test", "root": str(self.root), "native": False}])

    def tearDown(self):
        self.temp.cleanup()

    def write(self, rows):
        self.path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))

    def address(self):
        for _ in range(20):
            rows = self.reader.sessions()["sessions"]
            if rows and rows[0]["status"] in ("complete", "incomplete-tail"):
                main = next(s for s in rows[0]["scopes"] if s["label"] == "main")
                return {"sessionRef": rows[0]["sessionRef"], "scopeRef": main["scopeRef"]}
        self.fail("index did not finish")

    def events(self):
        return self.reader.events(**self.address())

    def snapshot(self, rows=None):
        if rows:
            self.write(rows)
        page = self.events()
        calls = [c for row in page["events"] for c in row["calls"]]
        return self.reader.snapshot(calls[0]["callRef"], page["fileEpoch"])

    def pair(self, inp=False, out="", **extra):
        return [record(1, kind="assistant", content=[{"type": "tool_use", "id": "tool", "name": "same", "input": inp}]),
                record(2, 1, content=[{"type": "tool_result", "tool_use_id": "tool", "content": out, **extra}], sourceToolAssistantUUID=uid(1))]

    def test_lexical_payload_duplicates_and_numbers(self):
        wire = json.dumps(self.pair()[0])
        wire = wire.replace('"input": false', '"input": { "x":90071992547409931234567890,"x":-0,"e":1.230e+500,"s":"\\u0041" }')
        self.path.write_text(wire + "\n" + json.dumps(self.pair()[1]) + "\n")
        snap = self.snapshot()
        expected = '{ "x":90071992547409931234567890,"x":-0,"e":1.230e+500,"s":"\\u0041" }'
        self.assertEqual(snap["input"], expected)
        self.assertEqual(snap["inputBytes"], len(expected.encode()))

    def test_structural_duplicates_and_malformed_visible(self):
        self.path.write_text('{"type":"user","type":"assistant"}\nnot-json\n' + json.dumps(record(1)) + "\n")
        page = self.events()
        self.assertEqual(len(page["events"]), 1)
        self.assertEqual(len(page["diagnostics"]), 2)
        self.assertIn("duplicate structural", page["diagnostics"][0]["status"])

    def test_unknown_version_excluded_context(self):
        self.write([record(1, version="future")])
        page = self.events()
        context = self.reader.context(page["targetRef"], 0)
        self.assertEqual(context["text"], "")
        self.assertIn("unsupported-version", str(context["exclusions"]))

    def test_provider_id_not_dedupe_replay_is(self):
        a = record(1, kind="assistant", content=[{"type": "text", "text": "A"}])
        b = record(2, 1, kind="assistant", content=[{"type": "text", "text": "B"}])
        a["message"]["id"] = b["message"]["id"] = "same-provider"
        self.write([a, a, b])
        page = self.events()
        self.assertEqual([r["text"] for r in page["events"]], ["A", "B"])
        self.assertEqual(page["events"][0]["replays"], 1)

    def test_conflicting_uuid_ambiguous(self):
        self.write([record(1), record(1, content="changed")])
        with self.assertRaises(cr.ReaderError) as error:
            self.events()
        self.assertEqual(error.exception.status, "ambiguous")

    def test_parallel_out_of_order_unique_id_join(self):
        self.write([record(1, kind="assistant", content=[{"type": "tool_use", "id": x, "name": "same", "input": x} for x in ("a", "b")]),
                    record(2, 1, content=[{"type": "tool_result", "tool_use_id": "b", "content": "B"}]),
                    record(3, 2, content=[{"type": "tool_result", "tool_use_id": "a", "content": "A"}])])
        page = self.events()
        calls = page["events"][0]["calls"]
        self.assertEqual([self.reader.snapshot(c["callRef"], page["fileEpoch"])["output"] for c in calls], ["A", "B"])

    def test_reused_tool_id_across_branches_not_global_join(self):
        rows = [record(1), record(2, 1, "assistant", [{"type": "tool_use", "id": "same", "name": "tool", "input": "A"}]),
                record(3, 2, content=[{"type": "tool_result", "tool_use_id": "same", "content": "A result"}]),
                record(4, 1, "assistant", [{"type": "tool_use", "id": "same", "name": "tool", "input": "B"}]),
                record(5, 4, content=[{"type": "tool_result", "tool_use_id": "same", "content": "B result"}])]
        self.write(rows)
        address = self.address()
        branches = self.reader.events(**address)["branches"]
        for branch, expected in zip(branches, ("A result", "B result")):
            page = self.reader.events(**address, leafRef=branch["leafRef"])
            call = next(c for row in page["events"] for c in row["calls"])
            self.assertEqual(self.reader.snapshot(call["callRef"], page["fileEpoch"])["output"], expected)

    def test_mismatched_source_and_duplicate_result(self):
        rows = self.pair()
        rows[1]["sourceToolAssistantUUID"] = uid(99)
        self.assertEqual(self.snapshot(rows)["status"], "ambiguous")
        rows = self.pair()
        rows.append(record(3, 2, content=rows[1]["message"]["content"]))
        self.assertEqual(self.snapshot(rows)["status"], "ambiguous")

    def test_empty_falsy_null_missing_and_error(self):
        for inp, expected in ((False, "false"), (None, "null"), (0, "0"), ("", "")):
            with self.subTest(inp=inp):
                snap = self.snapshot(self.pair(inp, [], is_error=True))
                self.assertEqual(snap["input"], expected)
                self.assertEqual(snap["outputBytes"], 0)
                self.assertEqual(snap["status"], "error")
        rows = self.pair()
        del rows[0]["message"]["content"][0]["input"]
        del rows[1]["message"]["content"][0]["content"]
        snap = self.snapshot(rows)
        self.assertIsNone(snap["inputBytes"])
        self.assertIsNone(snap["outputBytes"])

    def test_result_blocks_order_raw_nontext(self):
        snap = self.snapshot(self.pair("x", [{"type": "text", "text": "one\n"}, {"type": "image", "data": "AA"}, {"type": "text", "text": "🌈"}]))
        expected = 'one\n\n\n{"type": "image", "data": "AA"}\n\n🌈'
        self.assertEqual(snap["output"], expected)
        self.assertEqual(snap["outputBytes"], len(expected.encode()))

    def test_large_prose_and_bodies_complete(self):
        for size in (25_000, 200_000):
            text = "🌈" * size
            snap = self.snapshot(self.pair(text, text))
            self.assertEqual(snap["input"], text)
            self.assertEqual(snap["output"], text)
            self.write([record(1, content=text)])
            self.assertEqual(self.events()["events"][0]["text"], text)

    def test_utf8_crlf_incomplete_tail_append(self):
        line = (json.dumps(record(1, content="é🌈"), ensure_ascii=False) + "\r\n").encode()
        self.path.write_bytes(line[:-3])
        rows = self.reader.sessions()["sessions"]
        self.assertEqual(rows[0]["status"], "incomplete-tail")
        with self.path.open("ab") as f:
            f.write(line[-3:])
        page = self.events()
        self.assertEqual(page["events"][0]["text"], "é🌈")

    def test_same_length_rewrite_replace_truncate_stale(self):
        for change in ("rewrite", "replace", "truncate"):
            with self.subTest(change=change):
                self.reader = cr.ClaudeReader([{"id": "test", "root": str(self.root), "native": False}])
                self.write(self.pair())
                page = self.events()
                cref = page["events"][0]["calls"][0]["callRef"]
                if change == "rewrite":
                    self.path.write_bytes(self.path.read_bytes().replace(b'same', b'evil'))
                elif change == "replace":
                    other = self.path.with_suffix(".new")
                    other.write_bytes(self.path.read_bytes())
                    other.replace(self.path)
                else:
                    self.path.write_bytes(b"")
                with self.assertRaises(cr.ReaderError) as error:
                    self.reader.snapshot(cref, page["fileEpoch"])
                self.assertEqual(error.exception.code, 409)

    def test_after_refresh_rewrite_before_record_open(self):
        self.write(self.pair())
        page = self.events()
        original = self.reader._read
        mutated = False

        def read(index, row):
            nonlocal mutated
            if not mutated:
                mutated = True
                self.path.write_bytes(self.path.read_bytes().replace(b'same', b'evil'))
            return original(index, row)
        with patch.object(self.reader, "_read", read), self.assertRaises(cr.ReaderError):
            self.reader.snapshot(page["events"][0]["calls"][0]["callRef"], page["fileEpoch"])

    def test_eviction_invalidates_epoch(self):
        self.write(self.pair())
        page = self.events()
        self.reader.files.clear()
        with self.assertRaises(cr.ReaderError):
            self.reader.snapshot(page["events"][0]["calls"][0]["callRef"], page["fileEpoch"])

    def test_multiple_leaves_explicit_selection_hidden_parent(self):
        control = {k: v for k, v in record(2, 1, "system").items() if k != "message"}
        self.write([record(1), control, record(3, 2, content="branch A"), record(4, 2, content="branch B")])
        address = self.address()
        page = self.reader.events(**address)
        self.assertEqual(page["status"], "ambiguous")
        self.assertEqual(len(page["branches"]), 2)
        chosen = self.reader.events(**address, leafRef=page["branches"][0]["leafRef"])
        self.assertEqual([row["uuid"] for row in chosen["events"]], [uid(1), uid(2), uid(3)])

    def test_context_excludes_tools_sidechain_unknown_origin(self):
        rows = [record(1, content="main"), record(2, 1, content="unknown", origin={"kind": "unknown"}),
                record(3, 2, kind="assistant", content=[{"type": "thinking", "thinking": "SECRET"}, {"type": "text", "text": "answer"}]),
                record(4, 3, content=[{"type": "tool_result", "tool_use_id": "x", "content": "TOOL"}]),
                record(5, content="AGENT", agentId="other", isSidechain=True)]
        self.write(rows)
        page = self.events()
        context = self.reader.context(page["targetRef"], 2)
        self.assertEqual(context["text"], "[USER]\nmain\n\n---\n\n[ASSISTANT]\nanswer")
        self.assertEqual(context["bytes"], len(context["text"].encode()))
        self.assertEqual(page["traces"], ["agent:other"])

    def test_budget_tail_utf8_and_invalid_budget(self):
        self.write([record(1, content="🌈" * 3000)])
        page = self.events()
        context = self.reader.context(page["targetRef"], 1, 5120)
        self.assertTrue(context["text"].startswith("[USER]\n…"))
        self.assertLessEqual(context["bytes"], 5120)
        for budget in (0, 5119, 409601, True):
            with self.assertRaises(cr.ReaderError):
                self.reader.context(page["targetRef"], 1, budget)

    def test_exhaustive_event_paging(self):
        self.write([record(i, i - 1 if i > 1 else None, content=str(i)) for i in range(1, 206)])
        address, all_rows, cursor = self.address(), [], None
        while True:
            page = self.reader.events(**address, cursor=cursor)
            all_rows.extend(page["events"])
            if not page["hasMore"]:
                break
            cursor = page["nextCursor"]
        self.assertEqual(len(all_rows), 205)
        self.assertEqual(len({r["recordRef"] for r in all_rows}), 205)

    def test_exhaustive_session_paging(self):
        for n in range(1, 122):
            session = uid(1000 + n)
            row = record(1, sessionId=session)
            (self.path.parent / (session + ".jsonl")).write_text(json.dumps(row) + "\n")
        all_rows, cursor = [], None
        while True:
            page = self.reader.sessions(cursor=cursor)
            all_rows.extend(page["sessions"])
            if not page["hasMore"]:
                break
            cursor = page["nextCursor"]
        self.assertEqual(len(all_rows), 121)

    def test_containment_symlink_special_and_browser_handle(self):
        self.write([record(1)])
        outside = self.root.parent / ("claude-outside-" + str(uuid.uuid4()))
        outside.write_text("secret")
        try:
            link = self.root / "link"
            link.symlink_to(outside)
            for path in (link, self.root / "../" / outside.name, self.root / "%2e%2e" / "x"):
                with self.assertRaises(cr.ReaderError):
                    cr.open_contained(self.root, path)
            fifo = self.root / "fifo"
            os.mkfifo(fifo)
            with self.assertRaises(cr.ReaderError):
                cr.open_contained(self.root, fifo)
            with self.assertRaises(cr.ReaderError):
                self.reader.events(sessionRef=str(self.path), scopeRef="no")
        finally:
            outside.unlink()

    def test_artifact_separate_stub_and_limited(self):
        rows = self.pair("x", "recorded stub", savedArtifact={"relativePath": "out.txt", "completeness": "limited"})
        self.write(rows)
        saved = self.path.parent / "tool-results"
        saved.mkdir()
        (saved / "out.txt").write_text("saved text")
        snap = self.snapshot()
        artifact = self.reader.artifact(snap["artifactRef"], snap["callRef"], snap["fileEpoch"])
        self.assertEqual(artifact["text"], "saved text")
        self.assertEqual(artifact["completeness"], "limited")
        self.assertEqual(self.reader.snapshot(snap["callRef"], snap["fileEpoch"])["output"], "recorded stub")
        (saved / "out.txt").unlink()
        with self.assertRaises(cr.ReaderError) as error:
            self.reader.artifact(snap["artifactRef"], snap["callRef"], snap["fileEpoch"])
        self.assertEqual(error.exception.code, 404)

    def test_body_limits_no_prefix(self):
        with patch.object(cr, "BODY_LIMIT", 32):
            with self.assertRaises(cr.ReaderError) as error:
                self.snapshot(self.pair("x" * 20, "y" * 20))
            self.assertEqual(error.exception.code, 413)
            self.write([record(1, content="z" * 33)])
            self.assertIsNone(self.events()["events"][0]["text"])

    def test_committed_golden_fixtures(self):
        fixtures = Path(__file__).parent / "fixtures/claude"
        for name in ("windows-2.1.185.jsonl", "synthetic-v1.jsonl"):
            with self.subTest(fixture=name):
                self.reader = cr.ClaudeReader([{"id": "test", "root": str(self.root), "native": False}])
                self.path.write_bytes((fixtures / name).read_bytes())
                page = self.events()
                calls = [c for row in page["events"] for c in row["calls"]]
                self.assertEqual(len(calls), 1)
                snap = self.reader.snapshot(calls[0]["callRef"], page["fileEpoch"])
                self.assertEqual(snap["status"], "stored")
                context = self.reader.context(page["targetRef"], 1)
                self.assertNotIn("Sanitized stored result", context["text"])
                self.assertNotIn("recorded stub", context["text"])


if __name__ == "__main__":
    unittest.main()
