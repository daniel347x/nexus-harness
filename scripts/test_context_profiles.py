"""test_context_profiles.py — the context_status profile table (plugins/context-status.ts, Manager-Session-150).

Every model the cast uses gets its own row (never the fallback); Conductors target 70%, primary/worker pairs retain
60% / 65% (GPT 65% / 70%), and Grok keeps 90% in its already-cut window; no row carries a token price line (the plan's
872K is a config limit, not a number in the table); Opus 5 and Opus 5.5 are told apart; oc_seat resume reads the same
table.
"""
from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from oc_common import context_profile, context_profiles, context_role, profile_target  # noqa: E402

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
    def test_mocked_plugin_behavior(self):
        """Execute the actual TypeScript plugin with Node's built-in type stripping and test runner."""
        result = subprocess.run(
            ["node", "--test", str(HERE / "test_context_status.mjs")],
            cwd=HERE.parent, capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_block_parses_and_ends_with_the_fallback(self):
        rows = context_profiles()
        self.assertGreater(len(rows), 5)
        self.assertTrue(rows[-1].get("fallback"))
        self.assertEqual(sum(1 for r in rows if r.get("fallback")), 1)
        for r in rows:
            if r.get("handoff_tokens") or r.get("land_by_tokens"):
                self.assertTrue(0 < r["handoff_tokens"] < r["land_by_tokens"], r["name"])
            else:
                self.assertTrue(0 < r["handoff"] <= 1 and 0 < r["land_by"] <= 1, r["name"])

    def test_every_cast_model_has_its_own_row(self):
        ids = cast_model_ids()
        self.assertTrue(ids)
        rows = context_profiles()
        exact_ids = {item.lower() for r in rows if not r.get("fallback") for item in (r.get("ids") or ())}
        for mid in sorted(ids):
            with self.subTest(model=mid):
                self.assertFalse(context_profile(mid).get("fallback"), f"{mid} falls into the fallback row")
                self.assertIn(mid.lower(), exact_ids, f"{mid} should match an explicit exact id, not only regex")

    def test_each_model_uses_its_advisory_target_pair(self):
        for r in context_profiles():
            with self.subTest(row=r["name"]):
                for key in ("price_line", "handoff_tokens", "land_by_tokens"):
                    self.assertNotIn(key, r, "no model-specific token line: targets are shares of the real window")
                if r["match"] == "grok-4":
                    self.assertEqual((r["handoff"], r["land_by"], r["window"]), (0.9, 0.9, 500000))
                elif r["match"].startswith("gpt-"):
                    self.assertEqual((r["handoff"], r["land_by"]), (0.65, 0.70))
                else:
                    self.assertEqual((r["handoff"], r["land_by"]), (0.60, 0.65))
                self.assertEqual(r["conductor"], max(0.70, r["handoff"]))
                self.assertEqual(profile_target(r, 1_000_000, role="conductor"), r["conductor"])

    def test_optional_conductor_field_defaults_without_changing_other_roles(self):
        for handoff in (0.60, 0.65, 0.90):
            prof = {"handoff": handoff, "land_by": 0.65}
            self.assertEqual(profile_target(prof, 1_000_000, role="conductor"), max(0.70, handoff))
            self.assertEqual(profile_target(prof, 1_000_000, role="primary"), handoff)
            self.assertEqual(profile_target(prof, 1_000_000, role="worker"), 0.65)
        self.assertEqual(profile_target({"handoff_tokens": 800000}, 1_000_000, role="conductor"), 0.8)
        self.assertEqual(profile_target({"conductor": 0.75}, 1_000_000, role="conductor"), 0.75)

    def test_context_role_uses_native_and_opencode_identity_not_titles(self):
        for session, expected in [
            ({"role": "conductor"}, "conductor"), ({"role": "Manager"}, "primary"),
            ({"role": "worker"}, "worker"), ({"role": "helper"}, "worker"), ({"role": "base"}, "worker"),
            ({"metadata": {"kind": "conductor"}}, "conductor"), ({"agent": "conductor"}, "conductor"),
            ({"agent": "manager"}, "primary"), ({"title": "[ap:PROG]-001 Conductor"}, "primary"),
            ({"agent": "conductor", "metadata": {"kind": "seat"}}, "worker"),
            ({"agent": "conductor", "parentID": "ses_parent"}, "worker"),
        ]:
            self.assertEqual(context_role(session), expected)

    def test_gpt_uses_the_real_window(self):
        for mid in ("gpt-6-astra", "gpt-6.1-sol", "openai/gpt-6.1-sol", "gpt-6.1-sol-fast", "gpt-6-luna"):
            p = context_profile(mid)
            self.assertFalse(p.get("fallback"), mid)
            self.assertNotIn("window", p, "the plan's 872K is a config limit, never a number in the table")
            self.assertNotIn("note", p)
            self.assertAlmostEqual(profile_target(p, 872000, worker=False), 0.65)
            self.assertAlmostEqual(profile_target(p, 872000, worker=True), 0.70)
        self.assertAlmostEqual(profile_target(context_profile("claude-opus-5-5"), 872000), 0.65)
        self.assertAlmostEqual(profile_target(context_profile("claude-opus-5-5"), 1_000_000, worker=False), 0.60)

    def test_opus_versions_are_told_apart(self):
        self.assertEqual(context_profile("claude-opus-5-5")["name"], "Claude Opus 5.5")
        self.assertEqual(context_profile("anthropic/claude-opus-5.5")["name"], "Claude Opus 5.5")
        self.assertEqual(context_profile("claude-opus-5")["name"], "Claude Opus 5")

    def test_unknown_model_gets_the_fallback(self):
        self.assertTrue(context_profile("some-new-model-9").get("fallback"))

    def test_oc_seat_resume_uses_the_table_and_the_stamped_target(self):
        import oc_seat
        real = oc_seat.catalog_window
        try:
            oc_seat.catalog_window = lambda provider, model: 872000 if "gpt" in model else 0   # no live server in tests
            _, win, lb = oc_seat.seat_context([], "gpt-6.1-sol", provider_id="openai")
            self.assertEqual(win, 872000)
            self.assertAlmostEqual(lb, 0.70)
            _, win, lb = oc_seat.seat_context([], "claude-opus-5-5", target=0.40)
            self.assertEqual((win, lb), (1_000_000, 0.40))
            _, win, lb = oc_seat.seat_context([], "grok-4.7", land_by=0.5)
            self.assertEqual((win, lb), (500000, 0.5))
            for role, expected in (("conductor", 0.70), ("primary", 0.60), ("worker", 0.65)):
                self.assertEqual(oc_seat.seat_context([], "claude-opus-5-5", role=role)[2], expected)
            self.assertEqual(oc_seat.seat_context([], "claude-opus-5-5", role="conductor", target=0.60)[2], 0.60)
            self.assertEqual(oc_seat.seat_context([], "grok-4.7", role="conductor")[1:], (500000, 0.90))
        finally:
            oc_seat.catalog_window = real

    def test_resume_check_uses_the_sessions_role_and_preserves_its_stamp(self):
        import oc_seat
        messages = [{"type": "assistant", "time": {"completed": 1}, "tokens": {"input": 660000}}]
        for kind, target, expected in [
            ("conductor", None, 0), ("seat", None, 3), ("primary", None, 3),
            ("conductor", .60, 3), ("conductor", .75, 0),
        ]:
            session = {"model": {"providerID": "mock", "id": "claude-opus-5-5"},
                       "metadata": {"kind": kind, "context_target": target}}
            args = SimpleNamespace(sid="ses_fixture", row=None, model=None, variant=None, window=None,
                                   land_by=None, check_only=True, force=False, extend=False)
            with patch.object(oc_seat, "checked_row", side_effect=lambda row, **kw: row), \
                 patch.object(oc_seat, "resolve_sid", side_effect=lambda sid: sid), \
                 patch.object(oc_seat, "oc_request", return_value=(200, session)), \
                 patch.object(oc_seat, "oc_status", return_value=(True, {})), \
                 patch.object(oc_seat, "oc_messages", return_value=messages), \
                 patch.object(oc_seat, "catalog_window", return_value=1_000_000):
                self.assertEqual(oc_seat.cmd_resume(args), expected)


if __name__ == "__main__":
    unittest.main()
