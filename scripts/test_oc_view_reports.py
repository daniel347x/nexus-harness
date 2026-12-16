"""Offline lean/reports boom contracts: no server or Workflowy writes."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_view_reports as R


def msg(text, created, role="assistant"):
    return {"type": role, "time": {"created": created},
            **({"content": [{"type": "text", "text": text}]} if role == "assistant" else {"text": text})}

class ReportProjection(unittest.TestCase):
    def test_handoff_turn_includes_post_creation_close_but_not_incoming_wake_up(self):
        for role in ("user", "synthetic", "shell", "system"):
            with self.subTest(incoming=role):
                messages = [msg("ignition", 1, "user"), msg("Now seating the successor.", 19),
                            {"type": "assistant", "time": {"created": 20}, "finish": "tool-calls", "content": []},
                            msg("real closing summary\nState is saved", 22), {"type": "idle", "time": {"created": 23}},
                            msg("worker returned / user steer", 30, role), msg("deferred wake", 31),
                            {"type": "assistant", "time": {"created": 32}, "content": [{"type": "reasoning", "text": "not text"}]}]
                self.assertEqual(R.final_of_handoff_turn(messages, 20), ("real closing summary\nState is saved", 1))

    def test_already_idle_at_successor_creation_falls_back_before_creation(self):
        messages = [msg("ignition", 1, "user"), msg("landed before successor", 10),
                    {"type": "idle", "time": {"created": 11}}, msg("late return", 30, "synthetic"),
                    msg("not the closing message", 31)]
        self.assertEqual(R.final_of_handoff_turn(messages, 20), ("landed before successor", 1))
        # A timed terminal completion can establish idle even without a lifecycle marker.
        terminal = {**msg("landed before successor", 10), "finish": "stop", "time": {"created": 10, "completed": 11}}
        self.assertEqual(R.final_of_handoff_turn([terminal, *messages[3:]], 20), ("landed before successor", 1))

    def test_handoff_turn_without_later_incoming_and_multiple_wake_ups(self):
        messages = [msg("ignition", 1, "user"), msg("seating", 19), msg("closing after creation", 22),
                    {"type": "idle", "time": {"created": 23}}]
        self.assertEqual(R.final_of_handoff_turn(messages, 20), ("closing after creation", 0))
        messages += [msg("return", 30, "synthetic"), msg("deferred one", 31),
                     {"type": "idle", "time": {"created": 32}}, msg("steer", 40, "user"), msg("deferred two", 41)]
        self.assertEqual(R.final_of_handoff_turn(messages, 20), ("closing after creation", 2))

    def test_missing_creation_or_turn_timestamps_stay_unknown(self):
        for successor in (None, 0, -1, "missing", True):
            self.assertIn("UNKNOWN", R.final_of_handoff_turn([msg("text", 1)], successor)[0])
        self.assertIn("UNKNOWN", R.final_of_handoff_turn([msg("no time", 0)], 20)[0])
        self.assertIn("UNKNOWN", R.final_of_handoff_turn([msg("after, no earlier turn", 21)], 20)[0])
        self.assertIn("UNKNOWN", R.final_of_handoff_turn([msg("seating", 19), msg("unknown incoming time", 0, "synthetic"), msg("dummy", 30)], 20)[0])
        # A model step created exactly at the successor boundary remains in the spanning turn.
        self.assertEqual(R.final_of_handoff_turn([msg("start", 1, "user"), msg("same tick", 20),
                                                msg("return", 30, "synthetic"), msg("dummy", 31)], 20), ("same tick", 1))

    def test_crop_head_tail_middle_and_controls(self):
        text = "HEAD\n" + "middle" * 1000 + "\nTAIL"
        out = R.crop_ends(text, 40)
        self.assertTrue(out.startswith("HEAD"))
        self.assertTrue(out.endswith("TAIL"))
        self.assertIn("middle cropped", out)
        self.assertLess(len(out), 150)
        self.assertEqual(R.crop_ends("short"), "short")
        self.assertNotIn("\x1b", R.crop_ends("a\x1bb"))


if __name__ == "__main__":
    unittest.main()
