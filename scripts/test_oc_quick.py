#!/usr/bin/env python3
"""Offline checks for QUICK PROGRAM ([ap:XUWU84]) composition: no server, no Workflowy, no network.

    python scripts/test_oc_quick.py -v

Covers the bytes oc_quick, oc_launch and oc_seat decide without I/O: the root note (its program_interface row adoptable
by oc_launch and bindable by its regex; its policy read back by quick_policy; map null when no map is given), the quick
ignition, the fork boundary, the fork worker's restamp, the Board row and the leading-JSON reader.
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_common  # noqa: E402
import oc_launch  # noqa: E402
import oc_quick  # noqa: E402
import oc_seat  # noqa: E402

AUTH = "Dan, Manager-Session-163, 2026-10-10 — 'go ahead, and don't overbuild it'"


def note(**over) -> str:
    kw = dict(root="[ap:ROOT01]", job="[ap:JOB001]", parent="a4601724-2b0f-4806-b976-e36e3580b081", route="fresh",
              map_handle="[ap:K8FSEV]", worker="quick-sol61-high", fork_from=None, before=None, continuations=2,
              authority=AUTH, state="running", worker_sid="ses_abc123", record=None, now="2026-10-10 17:02",
              day="2026-10-10")
    kw.update(over)
    return oc_quick.root_note_text(**kw)


class RootNote(unittest.TestCase):
    def test_policy_reads_back_as_a_quick_profile(self):
        pol, state = oc_common.quick_policy(note())
        self.assertEqual(pol["profile"], "quick")
        self.assertEqual(pol["job"], "[ap:JOB001]")
        self.assertEqual(pol["map"], "[ap:K8FSEV]")
        self.assertEqual(pol["worker"], "quick-sol61-high")
        self.assertIsNone(pol["fork_from"])
        self.assertEqual(pol["authority"], AUTH)
        self.assertEqual(state["state"], "running")
        self.assertEqual(state["worker_sessions"], ["ses_abc123"])

    def test_no_map_is_yaml_null(self):
        pol, _ = oc_common.quick_policy(note(map_handle=None))
        self.assertIsNone(pol["map"])
        self.assertIn("  map: null\n", note(map_handle=None))

    def test_fork_route_records_its_boundary(self):
        pol, _ = oc_common.quick_policy(note(route="fork", fork_from="ses_mgr", before="msg_123"))
        self.assertEqual(pol["fork_from"], {"session": "ses_mgr", "before": "msg_123"})

    def test_scouted_starts_seeded_with_no_worker(self):
        _, state = oc_common.quick_policy(note(route="scouted", state="seeded", worker_sid=None))
        self.assertEqual(state["state"], "seeded")
        self.assertEqual(state["worker_sessions"], [])

    def test_registry_row_is_an_adoptable_reservation(self):
        iface, rows = oc_common.registry_from_note(note())
        self.assertEqual(iface["seed"]["kind"], "quick")
        self.assertEqual(iface["seed"]["stage_configuration"]["handle"], "[ap:ROOT01]")
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["number"], r["opencode_session_id"], r["state"], r["entry_action"]),
                         (1, None, "registered", "seeded"))
        self.assertEqual(r["authority"], AUTH)          # oc_launch refuses unless this equals --authority exactly
        self.assertEqual(r["briefs"], [])

    def test_oc_launch_can_locate_and_bind_the_row(self):
        text = note()
        oc_launch._sessions_block(text)                 # must not raise
        bind = re.compile(r"- number: 1\n([ \t]*)opencode_session_id:[ \t]*null[^\n]*")
        self.assertEqual(len(bind.findall(text)), 1)

    def test_a_program_without_profile_quick_is_not_quick(self):
        other = "```yaml\npolicy:\n  profile: minimal\n  working_directory: /x\n```\n"
        self.assertIsNone(oc_common.quick_policy(other))
        self.assertIsNone(oc_common.quick_policy("no yaml at all"))


class Ignition(unittest.TestCase):
    def test_first_session_names_page_root_and_job(self):
        s = oc_launch.compose_quick_ignition("[ap:ROOT01]", "[ap:JOB001]", False, 1, False)
        self.assertEqual(s, f"You are the CONDUCTOR. Read {oc_common.QUICK_PAGE} and follow it. Quick program at "
                            "[ap:ROOT01]; its job is [ap:JOB001]. Read all three in full, in one parallel batch. "
                            "Registry session number 001. human_present: false.")

    def test_resume(self):
        s = oc_launch.compose_quick_ignition("[ap:ROOT01]", "[ap:JOB001]", True, 2, False)
        self.assertIn("Resuming quick program at [ap:ROOT01]; its job is [ap:JOB001].", s)
        self.assertIn("Registry session number 002.", s)

    def test_without_a_job_handle(self):
        s = oc_launch.compose_quick_ignition("[ap:ROOT01]", None, True, 3, False)
        self.assertIn("Resuming quick program at [ap:ROOT01]. Registry session number 003.", s)


class Fork(unittest.TestCase):
    def test_boundary_is_the_first_message_after_the_latest_user_message(self):
        msgs = [{"type": "user", "id": "u1"}, {"type": "assistant", "id": "a1"}, {"type": "idle", "id": "i1"},
                {"type": "user", "id": "u2"}, {"type": "assistant", "id": "a2"}, {"type": "assistant", "id": "a3"}]
        self.assertEqual(oc_seat.fork_boundary(msgs), "a2")

    def test_boundary_none_when_nothing_follows(self):
        self.assertIsNone(oc_seat.fork_boundary([{"type": "assistant", "id": "a0"}, {"type": "user", "id": "u1"}]))

    def test_boundary_needs_a_user_message(self):
        with self.assertRaises(ValueError):
            oc_seat.fork_boundary([{"type": "assistant", "id": "a0"}])

    def test_restamp_with_and_without_a_map(self):
        with_map = oc_seat.fork_prompt(sid="ses_f", socket="[ap:JOB001]", program="[ap:ROOT01]", map_handle="[ap:K8FSEV]")
        self.assertTrue(with_map.startswith("You are no longer the Manager. You are a QUICK WORKER (session ses_f)"))
        self.assertIn("Your job is the note of [ap:JOB001]", with_map)
        self.assertIn("render the current Project Map [ap:K8FSEV] in full", with_map)
        self.assertIn("PARTIAL", with_map)
        without = oc_seat.fork_prompt(sid="ses_f", socket="[ap:JOB001]", program="[ap:ROOT01]", map_handle=None)
        self.assertNotIn("Project Map", without)


class Small(unittest.TestCase):
    def test_board_row(self):
        row = oc_quick.board_row(root="[ap:ROOT01]", title="Three expander rows", route="fresh", job="[ap:JOB001]",
                                 session="163", day="2026-10-10")
        self.assertTrue(row.startswith("- `[ap:ROOT01]` ⚡ QUICK · Three expander rows · current -001"))
        self.assertIn("seeded_by Manager-Session-163", row)
        self.assertIn(oc_common.QUICK_PAGE, row)

    def test_leading_json_reads_a_report_with_a_diff_after_it(self):
        self.assertEqual(oc_quick.leading_json('{\n "success": true,\n "edits_applied": 1\n}\n\n--- note (before)\n+++'),
                         {"success": True, "edits_applied": 1})
        self.assertIsNone(oc_quick.leading_json("not json"))

    def test_as_ap(self):
        self.assertEqual(oc_quick.as_ap("[ap:K7M2QF]"), "[ap:K7M2QF]")
        self.assertEqual(oc_quick.as_ap("K7M2QF"), "[ap:K7M2QF]")
        self.assertIsNone(oc_quick.as_ap("no anchor point available"))


if __name__ == "__main__":
    unittest.main()
