#!/usr/bin/env python3
"""Offline checks for the retained GPT-6.2 Sol/Astra agent twins and the Manager generator defaults.

    bash scripts/run_tests.sh scripts/test_gpt62_agent_twins.py

The twins are copies of the 6.1 agent files with a new model id and a description carrying the published 6.2 prices
and the harness operating window. Dan ruled GPT-6.2 out for every role, so each twin's description now leads with the
NOT FOR USE notice and names its exact 6.1 twin, while the Manager generators default back to 6.1 at their old speed
and effort. The files stay installed for replays and explicit experiments.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_manager_gpt_agent as gpt_builder  # noqa: E402
import build_manager_quick_agent as quick_builder  # noqa: E402

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

AGENTS = Path(__file__).resolve().parents[1] / "agents" / "agent"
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
        raise ValueError("no frontmatter: the file must start with ---")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError("frontmatter is not closed by a --- line")
    return text[4:end], text[end + 5:]


def source_twins() -> dict[str, str]:
    """Every 6.1 Sol/Astra agent file on disk, and the 6.2 twin it must have ({source name: twin name})."""
    pairs: dict[str, str] = {}
    for path in sorted(AGENTS.glob("sol61*.md")):
        pairs[path.name] = path.name.replace("sol61", "sol62", 1)
    for path in sorted(AGENTS.glob("quick-sol61*.md")):
        pairs[path.name] = path.name.replace("quick-sol61", "quick-sol62", 1)
    for path in sorted(AGENTS.glob("astra*.md")):
        if "62" not in path.name:
            pairs[path.name] = path.name.replace("astra", "astra62", 1)
    for path in sorted(AGENTS.glob("quick-astra*.md")):
        if "62" not in path.name:
            pairs[path.name] = path.name.replace("quick-astra", "quick-astra62", 1)
    return pairs


@unittest.skipIf(yaml is None, "PyYAML not installed")
class Gpt62AgentTwins(unittest.TestCase):
    def test_every_sol_or_astra_source_has_exactly_one_twin(self):
        sources = source_twins()
        self.assertTrue(sources, "no 6.1 Sol/Astra agent files found")
        self.assertEqual(sorted(f"{name}.md" for name in TWINS), sorted(sources.values()),
                         "every sol61*.md, astra*.md, quick-sol61*.md and quick-astra*.md needs exactly one twin")
        self.assertEqual({f"{source}.md" for source, _ in TWINS.values()}, set(sources),
                         "TWINS must name the real source file for every twin")
        missing = [twin for twin in sources.values() if not (AGENTS / twin).exists()]
        self.assertEqual(missing, [], "source files with no twin on disk")

    def test_every_twin_exists_with_its_exact_model_and_the_sibling_body(self):
        for name, (source, model) in sorted(TWINS.items()):
            path = AGENTS / f"{name}.md"
            with self.subTest(agent=name):
                self.assertTrue(path.exists(), f"missing agent file {path.name}")
                front, body = split(path.read_text(encoding="utf-8"))
                data = yaml.safe_load(front)
                self.assertEqual(data["model"], model)
                self.assertEqual(data["mode"], "subagent")
                self.assertIsInstance(data["description"], str)
                denied = {r["action"] for r in data["permissions"] if r["effect"] == "deny" and r["resource"] == "*"}
                self.assertLessEqual(WORKER_DENIED_TOOLS, denied)
                sibling = AGENTS / f"{source}.md"
                if sibling.exists():
                    self.assertEqual(body, split(sibling.read_text(encoding="utf-8"))[1],
                                     f"{name}.md must keep {source}.md's body of instructions")

    def test_descriptions_lead_with_the_not_for_use_notice_and_name_the_twin(self):
        for name, (source, _) in sorted(TWINS.items()):
            description = yaml.safe_load(split((AGENTS / f"{name}.md").read_text(encoding="utf-8"))[0])["description"]
            with self.subTest(agent=name):
                self.assertTrue(description.startswith(NOTICE), "lead the description with Dan's NOT FOR USE notice")
                self.assertIn(f"Use {source} instead.", description, f"name the exact 6.1 twin {source}")

    def test_descriptions_state_the_harness_window_and_published_prices(self):
        for name in sorted(TWINS):
            description = yaml.safe_load(split((AGENTS / f"{name}.md").read_text(encoding="utf-8"))[0])["description"]
            with self.subTest(agent=name):
                self.assertIn("872,000", description, "state the harness operating window")
                self.assertIn("harness cap", description, "the 872,000 window is a harness cap, not the model window")
                self.assertNotIn("2.5", description, "the old 2.5 subscription proxy is not a measured 6.2 multiplier")
                for price in (SOL_PRICES if "sol" in name else ASTRA_PRICES):
                    self.assertIn(price, description)

    def test_openrouter_twins_mirror_only_the_6_1_or_siblings(self):
        expected = {f"{name}.md" for name, (_, model) in TWINS.items() if model.startswith("openrouter/")}
        actual = {p.name for p in AGENTS.glob("*62*or.md")}
        self.assertEqual(actual, expected)

    def test_manager_generators_default_to_6_1_at_their_old_speed_and_effort(self):
        self.assertIn("model: openai/gpt-6.1-sol-fast#xhigh\n", quick_builder.HEADER)
        self.assertIn("model openai/gpt-6.1-sol#medium", quick_builder.HEADER)
        self.assertIn("openai/gpt-6.1-sol-fast#max", quick_builder.HEADER)
        self.assertNotIn("gpt-6.2", quick_builder.HEADER)
        self.assertNotIn("2.5 times", quick_builder.HEADER)
        self.assertIn("872,000", quick_builder.HEADER)
        self.assertEqual(gpt_builder.MODEL, "openai/gpt-6.1-sol-fast#medium")
        self.assertNotIn("gpt-6.2", gpt_builder.DESCRIPTION)
        self.assertIn("872,000", gpt_builder.DESCRIPTION)

    def test_both_generated_manager_agents_are_current(self):
        self.assertEqual(gpt_builder._read(gpt_builder.TARGET), gpt_builder.render(),
                         "manager-gpt.md is stale: run python3 scripts/build_manager_gpt_agent.py")
        generated = gpt_builder._read(gpt_builder.TARGET)
        self.assertEqual(yaml.safe_load(split(generated)[0])["model"], gpt_builder.MODEL)
        if not quick_builder.SOURCE.exists():  # the quick-worker doctrine lives in its own repository
            self.skipTest(f"quick-worker source missing: {quick_builder.SOURCE}")
        expected = quick_builder.HEADER + quick_builder.PREAMBLE + quick_builder.SOURCE.read_text(encoding="utf-8")
        self.assertEqual(quick_builder.TARGET.read_text(encoding="utf-8"), expected,
                         "manager-quick.md is stale: run python3 scripts/build_manager_quick_agent.py")


if __name__ == "__main__":
    unittest.main()
