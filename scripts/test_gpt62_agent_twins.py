#!/usr/bin/env python3
"""Offline checks for the retained GPT-6.2 Sol/Astra catalog twins and the Manager entries' defaults.

    bash scripts/run_tests.sh scripts/test_gpt62_agent_twins.py

The twins are catalog entries mirroring the 6.1 Sol/Astra entries with a new model id and a description carrying the
published 6.2 prices and the harness operating window. Dan ruled GPT-6.2 out for every role, so each twin carries
status not_for_use, the NOT FOR USE notice leading its description and its exact 6.1 twin_agent named, while the
Manager entries default back to 6.1 at their old speed and effort. The entries stay registered for replays and
explicit experiments.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_catalog  # noqa: E402

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

REPO = Path(__file__).resolve().parents[1]
LEVELS = ("low", "medium", "high", "xhigh", "max")
WORKER_DENIED_TOOLS = {"subagent", "execute", "question", "skill"}
NOTICE = ('[NOT FOR USE: Dan, Manager-Session-330: "We\'re not going to be using GPT-6.2 under any '
          'circumstances, for any role, period."] ')

SOL = {
    "sol62": ("sol61", "openai/gpt-6.2-sol#high"),
    "sol62-medium": ("sol61-medium", "openai/gpt-6.2-sol#medium"),
    "sol62-high": ("sol61-high", "openai/gpt-6.2-sol#high"),
    "sol62-xhigh": ("sol61-xhigh", "openai/gpt-6.2-sol#xhigh"),
    "sol62-max": ("sol61-max", "openai/gpt-6.2-sol#max"),
    "sol62-or": ("sol61-or", "openrouter/openai/gpt-6.2-sol#high"),
    "sol62-xhigh-or": ("sol61-xhigh-or", "openrouter/openai/gpt-6.2-sol#xhigh"),
    "sol62-max-or": ("sol61-max-or", "openrouter/openai/gpt-6.2-sol#max"),
}
ASTRA = {
    "astra62": ("astra", "openai/gpt-6.2-astra#high"),
    "astra62-low": ("astra-low", "openai/gpt-6.2-astra#low"),
    "astra62-medium": ("astra-medium", "openai/gpt-6.2-astra#medium"),
    "astra62-high": ("astra-high", "openai/gpt-6.2-astra#high"),
    "astra62-xhigh": ("astra-xhigh", "openai/gpt-6.2-astra#xhigh"),
    "astra62-max": ("astra-max", "openai/gpt-6.2-astra#max"),
    "astra62-or": ("astra-or", "openrouter/openai/gpt-6.2-astra#high"),
    "astra62-max-or": ("astra-max-or", "openrouter/openai/gpt-6.2-astra#max"),
}
QUICK = {}
for level in LEVELS:
    QUICK[f"quick-sol62-{level}"] = (f"quick-sol61-{level}", f"openai/gpt-6.2-sol#{level}")
    QUICK[f"quick-sol62-fast-{level}"] = (f"quick-sol61-fast-{level}", f"openai/gpt-6.2-sol-fast#{level}")
    QUICK[f"quick-astra62-{level}"] = (f"quick-astra-{level}", f"openai/gpt-6.2-astra#{level}")
TWINS = {**SOL, **ASTRA, **QUICK}
SOL_PRICES = ("$2 input", "$0.10 cached input", "$10 output", "$4 / $0.20 / $15")
ASTRA_PRICES = ("$8 input", "$0.40 cached input", "$40 output", "$16 / $0.80 / $60")


def split(text: str) -> tuple[str, str]:
    if not text.startswith("---\n"):
        raise ValueError("no frontmatter: the rendered file must start with ---")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError("frontmatter is not closed by a --- line")
    return text[4:end], text[end + 5:]


def render(name: str) -> str:
    return agent_catalog.render_opencode_agent_md(name).decode("utf-8")


def frontmatter(name: str) -> dict:
    return yaml.safe_load(split(render(name))[0])


def source_twins() -> dict[str, str]:
    """Every 6.1 Sol/Astra catalog entry, and the 6.2 twin it must have ({source: twin})."""
    pairs: dict[str, str] = {}
    for spec in agent_catalog.load_catalog().values():
        name = spec.name
        if "62" in name:
            continue
        if name.startswith("sol61"):
            pairs[name] = name.replace("sol61", "sol62", 1)
        elif name.startswith("quick-sol61"):
            pairs[name] = name.replace("quick-sol61", "quick-sol62", 1)
        elif name.startswith("astra"):
            pairs[name] = name.replace("astra", "astra62", 1)
        elif name.startswith("quick-astra"):
            pairs[name] = name.replace("quick-astra", "quick-astra62", 1)
    return pairs


@unittest.skipIf(yaml is None, "PyYAML not installed")
class Gpt62AgentTwins(unittest.TestCase):
    def test_every_sol_or_astra_source_has_exactly_one_twin(self):
        sources = source_twins()
        self.assertTrue(sources, "no 6.1 Sol/Astra catalog entries found")
        self.assertEqual(sorted(sources.values()), sorted(TWINS),
                         "every sol61*, astra*, quick-sol61* and quick-astra* entry needs exactly one twin")
        self.assertEqual({source for source, _ in TWINS.values()}, set(sources),
                         "TWINS must name the real source entry for every twin")
        missing = [twin for twin in sources.values() if agent_catalog.get_agent(twin) is None]
        self.assertEqual(missing, [], "source entries with no twin in the catalog")

    def test_every_twin_is_not_for_use_with_its_exact_model_and_the_sibling_body(self):
        for name, (source, model) in sorted(TWINS.items()):
            with self.subTest(agent=name):
                spec = agent_catalog.get_agent(name)
                self.assertIsNotNone(spec, f"missing catalog entry {name}")
                self.assertEqual(spec.model_ref, model)
                self.assertEqual(spec.status, "not_for_use")
                self.assertEqual(spec.twin_agent, source)
                data = frontmatter(name)
                self.assertEqual(data["model"], model)
                self.assertEqual(data["mode"], "subagent")
                self.assertIsInstance(data["description"], str)
                denied = {r["action"] for r in data["permissions"] if r["effect"] == "deny" and r["resource"] == "*"}
                self.assertLessEqual(WORKER_DENIED_TOOLS, denied)
                sibling = agent_catalog.get_agent(source)
                if sibling is not None:
                    self.assertEqual(split(render(name))[1], split(render(source))[1],
                                     f"{name} must keep {source}'s body of instructions")

    def test_descriptions_lead_with_the_not_for_use_notice_and_name_the_twin(self):
        for name, (source, _) in sorted(TWINS.items()):
            description = frontmatter(name)["description"]
            with self.subTest(agent=name):
                self.assertTrue(description.startswith(NOTICE), "lead the description with Dan's NOT FOR USE notice")
                self.assertIn(f"Use {source} instead.", description, f"name the exact 6.1 twin {source}")

    def test_descriptions_state_the_harness_window_and_published_prices(self):
        for name in sorted(TWINS):
            description = frontmatter(name)["description"]
            with self.subTest(agent=name):
                self.assertIn("872,000", description, "state the harness operating window")
                self.assertIn("harness cap", description, "the 872,000 window is a harness cap, not the model window")
                self.assertNotIn("2.5", description, "the old 2.5 subscription proxy is not a measured 6.2 multiplier")
                for price in (SOL_PRICES if "sol" in name else ASTRA_PRICES):
                    self.assertIn(price, description)

    def test_openrouter_twins_mirror_only_the_6_1_or_siblings(self):
        expected = {name for name, (_, model) in TWINS.items() if model.startswith("openrouter/")}
        actual = {spec.name for spec in agent_catalog.load_catalog().values()
                  if "62" in spec.name and (spec.model or "").startswith("openrouter/")}
        self.assertEqual(actual, expected)

    def test_manager_entries_stay_on_6_1_at_their_old_speed_and_effort(self):
        quick = agent_catalog.require_agent("manager-quick")
        self.assertEqual(quick.model_ref, "openai/gpt-6.1-sol-fast#xhigh")
        self.assertNotIn("gpt-6.2", quick.description)
        self.assertNotIn("2.5 times", quick.description)
        self.assertIn("872,000", quick.description)
        gpt = agent_catalog.require_agent("manager-gpt")
        self.assertEqual(gpt.model_ref, "openai/gpt-6.1-sol-fast#medium")
        self.assertNotIn("gpt-6.2", gpt.description)
        self.assertIn("872,000", gpt.description)

    def test_both_manager_agents_render_currently_from_their_sources(self):
        front, _ = split(render("manager-gpt"))
        self.assertEqual(yaml.safe_load(front)["model"], agent_catalog.require_agent("manager-gpt").model_ref)
        doctrine = Path(agent_catalog.EXTERNAL_QUICK_WORKER_DOCTRINE)
        if not doctrine.is_file():  # the quick-worker doctrine lives in its own repository
            self.skipTest(f"quick-worker source missing: {doctrine}")
        preamble = (REPO / "agents/prompts/overlays/opencode_manager_quick_preamble.md").read_text(encoding="utf-8")
        _, body = split(render("manager-quick"))
        expected = (preamble + doctrine.read_text(encoding="utf-8")).replace("\r\n", "\n").replace("\r", "\n")
        self.assertEqual(body, expected,
                         "manager-quick rendering is stale: it must compose its preamble with the live doctrine")


if __name__ == "__main__":
    unittest.main()
