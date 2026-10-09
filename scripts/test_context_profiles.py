"""test_context_profiles.py — the context_status profile table (plugins/context-status.ts, Manager-Session-150).

Every model the cast uses gets its own row (never the fallback); the GPT rows carry the plan's real ceiling and the
272K price-line targets; Opus 5 and Opus 5.5 are told apart; oc_seat resume reads the same table.
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from oc_common import context_profile, context_profiles  # noqa: E402

AGENTS = HERE.parent / "agents" / "agent"


def cast_model_ids() -> set[str]:
    ids = set()
    for f in AGENTS.glob("*.md"):
        m = re.search(r"^model:\s*(\S+)", f.read_text(encoding="utf-8"), re.M)
        if m:
            ref = m.group(1).split("#")[0]           # provider/…/model#variant → drop the level
            ids.add(ref.split("/", 1)[1] if ref.count("/") == 1 else ref.split("/", 1)[1])
    return ids


class ContextProfiles(unittest.TestCase):
    def test_block_parses_and_ends_with_the_fallback(self):
        rows = context_profiles()
        self.assertGreater(len(rows), 5)
        self.assertTrue(rows[-1].get("fallback"))
        self.assertEqual(sum(1 for r in rows if r.get("fallback")), 1)
        for r in rows:
            self.assertTrue(0 < r["handoff"] <= 1 and 0 < r["land_by"] <= 1, r["name"])

    def test_every_cast_model_has_its_own_row(self):
        ids = cast_model_ids()
        self.assertTrue(ids)
        for mid in sorted(ids):
            with self.subTest(model=mid):
                self.assertFalse(context_profile(mid).get("fallback"), f"{mid} falls into the fallback row")

    def test_gpt_is_the_price_line(self):
        for mid in ("gpt-6-astra", "gpt-6.1-sol", "openai/gpt-6.1-sol", "gpt-6-luna"):
            p = context_profile(mid)
            self.assertEqual(p["window"], 872000, mid)
            self.assertAlmostEqual(p["handoff"] * p["window"], 272000, delta=10000)
            self.assertIn("272K", p["note"])

    def test_opus_versions_are_told_apart(self):
        self.assertEqual(context_profile("claude-opus-5-5")["name"], "Claude Opus 5.5")
        self.assertEqual(context_profile("anthropic/claude-opus-5.5")["name"], "Claude Opus 5.5")
        self.assertEqual(context_profile("claude-opus-5")["name"], "Claude Opus 5")

    def test_unknown_model_gets_the_fallback(self):
        self.assertTrue(context_profile("some-new-model-9").get("fallback"))

    def test_oc_seat_resume_uses_the_table_and_the_stamped_target(self):
        import oc_seat
        _, win, lb = oc_seat.seat_context([], "gpt-6.1-sol")
        self.assertEqual((win, lb), (872000, 0.35))
        _, win, lb = oc_seat.seat_context([], "claude-opus-5-5", target=0.40)
        self.assertEqual((win, lb), (1_000_000, 0.40))
        _, win, lb = oc_seat.seat_context([], "grok-4.7", land_by=0.5)
        self.assertEqual((win, lb), (500000, 0.5))


if __name__ == "__main__":
    unittest.main()
