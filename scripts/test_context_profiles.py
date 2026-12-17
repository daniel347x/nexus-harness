"""test_context_profiles.py — the context_status profile table (plugins/context-status.ts, Manager-Session-150).

Every model declared in config/agents.toml gets its own exact-ids non-fallback row; Conductors target 70% (90% on
Grok and Neon), primary/worker pairs retain 60% / 65% (GPT 65% / 70%, Grok 90% / 90% in its 500K window, Neon 90% /
95% in its 498,303 planning reference window); no row carries a token price line; Opus 5 and Opus 5.5 are told apart;
strict G7 lookup (`oc_claude.load_strict_context_profile` / `evaluate_context_guard`) resolves Neon and Sonnet 5.5
without regex or fallback.
"""
from __future__ import annotations

import subprocess
import sys
import tomllib
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import oc_claude  # noqa: E402
from oc_common import context_profile, context_profiles, context_role, profile_target  # noqa: E402

AGENTS_TOML = HERE.parent / "config" / "agents.toml"


def cast_model_ids() -> set[str]:
    """Return every canonical model id declared in config/agents.toml (with any #variant stripped)."""
    data = tomllib.loads(AGENTS_TOML.read_text(encoding="utf-8"))
    agents = data.get("agents") or {}
    return {
        str(entry["model"]).split("#", 1)[0].strip()
        for entry in agents.values()
        if isinstance(entry, dict) and isinstance(entry.get("model"), str) and entry["model"].strip()
    }


def _model_lookup_forms(canonical_model: str) -> tuple[str, ...]:
    """Canonical full id, post-first-slash modelID, and bare slug (deduplicated in order)."""
    forms = [canonical_model]
    if "/" in canonical_model:
        after_provider = canonical_model.split("/", 1)[1]
        if after_provider not in forms:
            forms.append(after_provider)
        bare = canonical_model.rsplit("/", 1)[-1]
        if bare not in forms:
            forms.append(bare)
    return tuple(forms)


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
        models = cast_model_ids()
        self.assertTrue(models, "config/agents.toml must declare CAST models")
        rows = context_profiles()
        seen_ids: dict[str, str] = {}
        for row in rows:
            if row.get("fallback"):
                continue
            for item in row.get("ids") or ():
                key = str(item).strip().casefold()
                self.assertNotIn(
                    key,
                    seen_ids,
                    f"duplicate exact id {item!r} in {row['name']!r} and {seen_ids.get(key)!r}",
                )
                seen_ids[key] = row["name"]

        for canonical in sorted(models):
            for mid in _model_lookup_forms(canonical):
                with self.subTest(canonical=canonical, model=mid):
                    self.assertIn(
                        mid.casefold(),
                        seen_ids,
                        f"{mid} (from {canonical}) must match an explicit exact id, not only regex",
                    )
                    prof = context_profile(mid)
                    self.assertFalse(prof.get("fallback"), f"{mid} falls into the fallback row")
                    strict = oc_claude.load_strict_context_profile(mid)
                    self.assertIsNotNone(strict, f"{mid} returned None from load_strict_context_profile")
                    self.assertFalse(strict.get("fallback"), f"{mid} matched fallback in load_strict_context_profile")

    def test_strict_g7_resolves_neon_and_sonnet_without_fallback(self):
        for neon_id in ("gemini-4-neon", "antigravity/gemini-4-neon"):
            prof = oc_claude.load_strict_context_profile(neon_id)
            self.assertIsNotNone(prof, neon_id)
            self.assertFalse(prof.get("fallback"), neon_id)
            self.assertEqual(prof["window"], 498303)
            self.assertEqual((prof["conductor"], prof["handoff"], prof["land_by"]), (0.9, 0.9, 0.95))

        for sonnet_id in (
            "claude-sonnet-5-5",
            "claude-sonnet-5.5",
            "anthropic/claude-sonnet-5-5",
            "anthropic/claude-sonnet-5.5",
        ):
            prof = oc_claude.load_strict_context_profile(sonnet_id)
            self.assertIsNotNone(prof, sonnet_id)
            self.assertFalse(prof.get("fallback"), sonnet_id)
            self.assertEqual((prof["conductor"], prof["handoff"], prof["land_by"]), (0.7, 0.6, 0.65))

        neon_warn = oc_claude.evaluate_context_guard(
            {
                "model": "antigravity/gemini-4-neon",
                "role": "worker",
                "context_tokens": 455_000,
                "context_window": 1_048_576,
                "context_at": 1797354000.0,
                "context_target": None,
            }
        )
        self.assertEqual(neon_warn["state"], "warn")
        self.assertEqual(neon_warn["effective_window"], 498303)
        self.assertEqual((neon_warn["handoff"], neon_warn["land_by"]), (0.9, 0.95))

        neon_refuse = oc_claude.evaluate_context_guard(
            {
                "model": "antigravity/gemini-4-neon",
                "role": "worker",
                "context_tokens": 475_000,
                "context_window": 1_048_576,
                "context_at": 1797354000.0,
                "context_target": None,
            }
        )
        self.assertEqual(neon_refuse["state"], "refuse")
        self.assertEqual(neon_refuse["effective_window"], 498303)
        self.assertEqual(neon_refuse["crossed_line"], 0.95)

        neon_conductor_refuse = oc_claude.evaluate_context_guard(
            {
                "model": "antigravity/gemini-4-neon",
                "role": "conductor",
                "context_tokens": 455_000,
                "context_window": 1_048_576,
                "context_at": 1797354000.0,
                "context_target": None,
            }
        )
        self.assertEqual(neon_conductor_refuse["state"], "refuse")
        self.assertEqual(neon_conductor_refuse["effective_window"], 498303)
        self.assertEqual(neon_conductor_refuse["crossed_line"], 0.9)

        sonnet_warn = oc_claude.evaluate_context_guard(
            {
                "model": "anthropic/claude-sonnet-5-5",
                "role": "worker",
                "context_tokens": 620_000,
                "context_window": 1_000_000,
                "context_at": 1797354000.0,
                "context_target": None,
            }
        )
        self.assertEqual(sonnet_warn["state"], "warn")

        sonnet_refuse = oc_claude.evaluate_context_guard(
            {
                "model": "anthropic/claude-sonnet-5-5",
                "role": "worker",
                "context_tokens": 660_000,
                "context_window": 1_000_000,
                "context_at": 1797354000.0,
                "context_target": None,
            }
        )
        self.assertEqual(sonnet_refuse["state"], "refuse")

    def test_each_model_uses_its_advisory_target_pair(self):
        for r in context_profiles():
            with self.subTest(row=r["name"]):
                for key in ("price_line", "handoff_tokens", "land_by_tokens"):
                    self.assertNotIn(key, r, "no model-specific token line: targets are shares of the real window")
                if r["match"] == "grok-4":
                    self.assertEqual((r["handoff"], r["land_by"], r["window"]), (0.9, 0.9, 500000))
                elif r["match"] == "gemini-4-neon":
                    self.assertEqual((r["handoff"], r["land_by"], r["window"]), (0.9, 0.95, 498303))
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

if __name__ == "__main__":
    unittest.main()
