"""Refine against a native transcript that keeps growing (the Manager mid-turn).

After any change the native index re-hashes its whole indexed prefix, one scan step per index
operation. That round used to restart on every append, so a busy transcript larger than one step
stayed "validating": Refine's context read refused, and its frozen-pin check (a pinned events read)
answered with no pin, which the browser reported as "Claude frozen context changed". Growth now
continues the round, target and pinned reads finish it in the request (ClaudeReader._settle), and a
rewrite is still found, whether it lands after a round or behind a round in progress.
"""
import scratch_settings  # noqa: F401
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_reader as cr
from claude_live import ClaudeFacade
from claude_reader import ReaderError
from test_claude_live import InertHost
from test_claude_reader import SESSION, record

STEP = 1024  # scan bytes: the ~35 KB fixture's prefix round takes dozens of steps


class GrowingTranscriptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.path = root / "project" / (SESSION + ".jsonl")
        self.path.parent.mkdir()
        self.count = 0
        self.append(50)
        self.reader = cr.ClaudeReader([{"id": "test", "root": str(root), "native": False}], scan_bytes=STEP)
        rows = self.reader.sessions()["sessions"]
        main = next(s for s in rows[0]["scopes"] if s["label"] == "main")
        self.address = {"sessionRef": rows[0]["sessionRef"], "scopeRef": main["scopeRef"]}
        self.growing = False
        refresh = self.reader._refresh

        def step(index, *args, **kwargs):
            if self.growing:
                self.append(1)  # the Manager writes another record before every index step
            return refresh(index, *args, **kwargs)
        self.reader._refresh = step

    def tearDown(self):
        self.temp.cleanup()

    def append(self, n):
        with self.path.open("a") as stream:
            for _ in range(n):
                self.count += 1
                kind = "user" if self.count % 2 else "assistant"
                stream.write(json.dumps(record(self.count, self.count - 1 or None, kind, "x" * 600)) + "\n")

    def index(self):
        return next(iter(self.reader.files.values()))

    def settle(self):
        """Index the fixture with one-step viewer reads until it is complete."""
        for _ in range(400):
            page = self.reader.events(**self.address)
            if page["status"] == "complete":
                return page
        self.fail("index did not finish")

    def pin(self):
        """What Refine's context read freezes: the current leaf, its epoch and its target."""
        page = self.settle()
        self.assertIsNotNone(page["targetRef"])
        return page

    def pinned(self, page):
        """Refine's frozen-pin check: the same history read with the frozen leaf and epoch."""
        return self.reader.events(**self.address, leafRef=page["leafRef"], fileEpoch=page["fileEpoch"], settle=True)

    def test_pinned_read_returns_the_pinned_identity_while_the_transcript_grows_every_step(self):
        frozen = self.pin()
        self.append(3)  # the turn moved on after the context read
        self.growing = True
        again = self.pinned(frozen)
        self.assertEqual((again["targetRef"], again["leafRef"], again["fileEpoch"], again["status"]),
                         (frozen["targetRef"], frozen["leafRef"], frozen["fileEpoch"], "complete"))
        self.assertGreater(self.index().offset, 35 * STEP)  # the prefix round spanned dozens of steps

    def test_target_context_read_settles_while_the_transcript_grows_every_step(self):
        frozen = self.pin()
        self.append(3)
        self.growing = True
        context = self.reader.context(frozen["targetRef"], 0, historyMode="whole")
        self.assertEqual(context["fileEpoch"], frozen["fileEpoch"])
        self.assertEqual(context["status"], "stored")

    def test_viewer_pages_take_one_step_and_growth_continues_the_round(self):
        self.pin()
        for n in range(1, 4):
            self.append(1)
            page = self.reader.events(**self.address)
            self.assertEqual(page["status"], "validating")
            self.assertEqual(self.index().validation[1], n * STEP)  # never back to byte zero

    def test_rewritten_prefix_that_also_grew_still_resets(self):
        frozen = self.pin()
        raw = self.path.read_bytes()
        with self.path.open("r+b") as stream:  # same inode, same length, one byte of record 1 changed
            stream.seek(raw.index(b"xxx"))
            stream.write(b"y")
        self.append(2)
        with self.assertRaises(ReaderError) as caught:
            self.pinned(frozen)
        # The prefix round found it (a reset, so a new epoch), before any body was read.
        self.assertEqual((caught.exception.status, str(caught.exception)), ("stale-epoch", "epoch changed; reselect"))
        self.assertNotEqual(self.index().epoch, frozen["fileEpoch"])

    def test_rewrite_behind_a_round_in_progress_is_caught_by_the_next_round(self):
        frozen = self.pin()
        index = self.index()
        self.append(1)
        self.reader._refresh(index)  # one step: the round has hashed its first chunk
        self.assertEqual(index.validation[1], STEP)
        raw = self.path.read_bytes()
        with self.path.open("r+b") as stream:  # rewrite inside the chunk already hashed, then grow
            stream.seek(raw.index(b"xxx"))
            stream.write(b"y")
        self.append(1)
        for _ in range(400):  # index steps alone (a page would also read record 1's body and see it)
            self.reader._refresh(index)
            if index.status != "validating":
                break
        # This round proves each chunk as it was read, so it passes; it certifies only its start.
        self.assertEqual((index.status, index.epoch), ("complete", frozen["fileEpoch"]))
        self.assertNotEqual(index.verified, index.signature)
        with self.assertRaises(ReaderError) as caught:
            self.pinned(frozen)  # so the next round begins at once and re-reads the rewritten chunk
        self.assertEqual((caught.exception.status, str(caught.exception)), ("stale-epoch", "epoch changed; reselect"))
        self.assertNotEqual(self.index().epoch, frozen["fileEpoch"])

    def test_an_unchanged_transcript_needs_no_round(self):
        frozen = self.pin()
        again = self.pinned(frozen)
        self.assertEqual(again["targetRef"], frozen["targetRef"])
        self.assertFalse(hasattr(self.index(), "validation"))


class FakeNative:
    """The native reader's context call, counted."""
    def __init__(self, error=None):
        self.error, self.calls = error, 0

    def context(self, target, revision, budget, mode, before=None):
        self.calls += 1
        if self.error:
            raise self.error
        return {"text": "prose of " + target, "historyMode": mode}


class FacadeContextTests(unittest.TestCase):
    """The deletion test: the facade's 6 s settle window and its retry loop are gone; one read each."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.facade = ClaudeFacade(cr.ClaudeReader([{"id": "fixture", "root": self.temp.name}]), InertHost())
        self.facade._has_live = lambda ref: True
        self.facade._get_target = lambda ref: ("target", ("cc-settle", 1))
        self.facade._authority_state = lambda *args: {}
        self.facade._target_fields = lambda *args: {}

    def tearDown(self):
        self.temp.cleanup()

    def page(self, page):
        self.served = 0

        def events(targetRef=None):
            self.served += 1
            return page
        self.facade.events = events

    def test_one_target_read_and_one_context_read(self):
        self.page({"status": "complete", "nativeTargetRef": "N1"})
        native = self.facade.reader = FakeNative()
        result = self.facade.context("T", 1, historyMode="whole")
        self.assertEqual((result["text"], result["contextIdentity"]), ("prose of N1", "N1"))
        self.assertEqual((self.served, native.calls), (1, 1))

    def test_an_unsettled_page_refuses_at_once(self):
        for status in ("validating", "no-transcript-yet"):
            with self.subTest(status=status):
                self.page({"status": status, "nativeTargetRef": None})
                native = self.facade.reader = FakeNative()
                with self.assertRaises(ReaderError) as caught:
                    self.facade.context("T", 1, historyMode="whole")
                self.assertEqual(caught.exception.status, "indexing")
                self.assertEqual((self.served, native.calls), (1, 0))

    def test_native_refusals_are_not_retried(self):
        for status in ("indexing", "stale-epoch"):
            with self.subTest(status=status):
                self.page({"status": "complete", "nativeTargetRef": "N1"})
                native = self.facade.reader = FakeNative(ReaderError(409, status, "refused"))
                with self.assertRaises(ReaderError) as caught:
                    self.facade.context("T", 1, historyMode="whole")
                self.assertEqual(caught.exception.status, status)
                self.assertEqual(native.calls, 1)

    def test_settle_window_constant_is_deleted(self):
        import claude_live
        self.assertFalse(hasattr(claude_live, "NATIVE_CONTEXT_SETTLE_SECONDS"))


if __name__ == "__main__":
    unittest.main()
