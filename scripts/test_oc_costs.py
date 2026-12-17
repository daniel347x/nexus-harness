#!/usr/bin/env python3
"""Fork cost regression checks: no server, model calls, file writes or Workflowy mutations.
Run: python -B -m unittest discover -s scripts -p test_oc_costs.py -v
"""
from __future__ import annotations

import asyncio
import contextlib
import copy
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_common as C
import oc_seat as S
import oc_sessions as V


def turn(at, cost, text="ACK", read=0, write=0):
    return {"type": "assistant", "time": {"created": at, "completed": (at or 0) + 1}, "cost": cost,
            "tokens": {"input": 0, "output": 1, "reasoning": 0, "cache": {"read": read, "write": write}},
            "content": [{"type": "text", "text": text}]}


def session(sid="ses_test", kind="helper", created=200, cost=0.41, **metadata):
    return {"id": sid, "title": sid, "time": {"created": created, "updated": created + 50},
            "cost": cost, "metadata": {"kind": kind, **metadata}}


class PartitionTests(unittest.TestCase):
    def test_forked_helper_subtracts_warm_even_without_source_session(self):
        warm, work = turn(110, .4), turn(210, .01, "done")
        self.assertEqual(C.split_session_turns(session(), [warm, work]), ([work], [warm]))

    def test_fresh_helper_ack_is_real_spend(self):
        work = turn(210, .01)
        self.assertEqual(C.split_session_turns(session(), [work]), ([work], []))

    def test_multiple_inherited_turns_and_followup_are_not_guessed_by_text(self):
        history = [turn(90, .1, "tool step"), turn(110, .3, "ready"), turn(210, .01), turn(230, .02, "followup")]
        self.assertEqual(C.split_session_turns(session(), history), (history[2:], history[:2]))

    def test_fork_of_fork_discards_all_prior_work(self):
        history = [turn(110, .4), turn(210, .01), turn(310, .02)]
        self.assertEqual(C.split_session_turns(session(created=300), history), (history[2:], history[:2]))

    def test_original_warm_is_charged_and_boundary_equal_is_not_discounted(self):
        warm = turn(100, .4)
        self.assertEqual(C.split_session_turns(session(kind="warm", created=100), [warm]), ([warm], []))

    def test_only_inherited_has_zero_new_turns(self):
        warm = turn(110, .4)
        self.assertEqual(C.split_session_turns(session(), [warm]), ([], [warm]))

    def test_unknown_timestamps_refuse_to_guess(self):
        for s, msgs in [({}, [turn(110, .4)]), (session(), [turn(None, .4)]),
                        (session(created=True), []), (session(), [turn(0, .4)])]:
            with self.subTest(s=s, msgs=msgs), self.assertRaises(ValueError):
                C.split_session_turns(s, msgs)

    def test_user_messages_ignored_and_inputs_unchanged(self):
        s = session()
        msgs = [{"type": "user", "text": "go"}, turn(110, .4), turn(210, .01)]
        before = copy.deepcopy((s, msgs))
        C.split_session_turns(s, msgs)
        self.assertEqual((s, msgs), before)


if __name__ == "__main__":
    unittest.main()
