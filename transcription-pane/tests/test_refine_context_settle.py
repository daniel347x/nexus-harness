"""A Refine context read of a large, growing native transcript settles the index instead of refusing.

The native index advances one bounded step per read and restarts its prefix check whenever the
transcript grows. One read of a busy Manager conversation therefore landed mid-index and Refine
failed with "native transcript context is not yet available"; the read now finishes those steps
within NATIVE_CONTEXT_SETTLE_SECONDS, and still refuses honestly once that budget is spent.
"""
import scratch_settings  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_live
from claude_reader import ClaudeReader, ReaderError
from claude_live import ClaudeFacade
from test_claude_live import InertHost


class FakeNative:
    """The native reader's context call: refuses while its index re-validates, then answers."""
    def __init__(self, refusals):
        self.refusals, self.calls = refusals, 0

    def context(self, target, revision, budget, mode, before=None):
        self.calls += 1
        if self.calls <= self.refusals:
            raise ReaderError(409, "indexing", "target validation requires complete index")
        return {"text": "prose of " + target, "historyMode": mode}


class RefineContextSettleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.facade = ClaudeFacade(ClaudeReader([{"id": "fixture", "root": self.temp.name}]), InertHost())
        self.facade._has_live = lambda ref: True
        self.facade._get_target = lambda ref: ("target", ("cc-settle", 1))
        self.facade._authority_state = lambda *args: {}
        self.facade._target_fields = lambda *args: {}

    def tearDown(self):
        self.temp.cleanup()

    def pages(self, *pages):
        served = list(pages)
        self.served = 0

        def events(targetRef=None):
            self.served += 1
            return served.pop(0) if len(served) > 1 else served[0]
        self.facade.events = events

    def test_mid_index_pages_and_a_refused_read_settle_into_context(self):
        self.pages({"status": "validating", "nativeTargetRef": None},
                   {"status": "indexing", "nativeTargetRef": None},
                   {"status": "complete", "nativeTargetRef": "N1"},
                   {"status": "complete", "nativeTargetRef": "N2"})
        native = FakeNative(refusals=1)
        self.facade.reader = native
        result = self.facade.context("T", 1, historyMode="whole")
        self.assertEqual(result["text"], "prose of N2")
        self.assertEqual(result["contextIdentity"], "N2")
        self.assertEqual((self.served, native.calls), (4, 2))

    def test_still_refuses_once_the_budget_is_spent(self):
        self.pages({"status": "validating", "nativeTargetRef": None})
        self.facade.reader = FakeNative(refusals=0)
        saved = claude_live.NATIVE_CONTEXT_SETTLE_SECONDS
        claude_live.NATIVE_CONTEXT_SETTLE_SECONDS = 0.0
        try:
            with self.assertRaises(ReaderError) as caught:
                self.facade.context("T", 1, historyMode="whole")
        finally:
            claude_live.NATIVE_CONTEXT_SETTLE_SECONDS = saved
        self.assertEqual(caught.exception.status, "indexing")
        self.assertEqual(self.served, 1)

    def test_no_transcript_yet_refuses_at_once(self):
        self.pages({"status": "no-transcript-yet", "nativeTargetRef": None})
        self.facade.reader = FakeNative(refusals=0)
        with self.assertRaises(ReaderError) as caught:
            self.facade.context("T", 1, historyMode="whole")
        self.assertEqual(caught.exception.status, "indexing")
        self.assertEqual(self.served, 1)

    def test_other_native_refusals_are_not_retried(self):
        self.pages({"status": "complete", "nativeTargetRef": "N1"})

        class Stale(FakeNative):
            def context(self, *args, **kwargs):
                self.calls += 1
                raise ReaderError(409, "stale-epoch", "target epoch changed; reselect")
        native = Stale(refusals=0)
        self.facade.reader = native
        with self.assertRaises(ReaderError) as caught:
            self.facade.context("T", 1, historyMode="whole")
        self.assertEqual(caught.exception.status, "stale-epoch")
        self.assertEqual(native.calls, 1)


if __name__ == "__main__":
    unittest.main()
