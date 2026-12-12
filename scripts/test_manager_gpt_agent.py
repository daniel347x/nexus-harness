#!/usr/bin/env python3
"""Offline checks for the catalog-rendered GPT Manager agent (manager-gpt).

    python3 scripts/test_manager_gpt_agent.py -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_catalog  # noqa: E402
import prompt_composer  # noqa: E402

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

REPO = Path(__file__).resolve().parents[1]
BASE = REPO / "agents" / "prompts" / "manager.md"
OVERLAY = REPO / "agents" / "prompts" / "manager_gpt"
BRIDGE_ANCHOR = "### Filesystem, Shell and Search"
MANAGER_QUICK_DOCTRINE = REPO / "agents" / "prompts" / "quick_worker_doctrine.md"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")


def split_frontmatter(text: str) -> tuple[str, str]:
    if not text.startswith("---\n"):
        raise ValueError("no frontmatter: the rendered file must start with ---")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError("frontmatter is not closed by a --- line")
    return text[4:end], text[end + 5:]


def render(name: str) -> str:
    return agent_catalog.render_opencode_agent_md(name).decode("utf-8")


def expected_gpt_body() -> str:
    """manager.md with the GPT opening first and the closing check last, the bridge just before the tool reference."""
    body = prompt_composer.resolve_slots(
        _read(BASE), doc_id="manager", runtime="opencode", role="manager", strict=True)[0]
    opening = _read(OVERLAY / "opening.md").strip("\n")
    bridge = _read(OVERLAY / "bridge.md").strip("\n")
    closing = _read(OVERLAY / "closing.md").strip("\n")
    at = body.find("\n" + BRIDGE_ANCHOR)
    if at < 0:
        raise ValueError(f"manager.md has no bridge anchor {BRIDGE_ANCHOR!r}")
    with_bridge = body[:at + 1] + bridge + "\n\n" + body[at + 1:]
    return opening + "\n\n---\n\n" + with_bridge.strip("\n") + "\n\n---\n\n" + closing + "\n"


class ManagerGptAgent(unittest.TestCase):
    def test_rendered_agent_is_current_with_its_manager_source_and_gpt_overlays(self):
        _, body = split_frontmatter(render("manager-gpt"))
        self.assertEqual(body, expected_gpt_body(),
                         "manager-gpt rendering is stale: it must compose agents/prompts/manager.md with "
                         "agents/prompts/manager_gpt/")

    def test_overlay_sits_at_start_hinge_and_end_around_the_whole_shared_prompt(self):
        _, body = split_frontmatter(render("manager-gpt"))
        opening = _read(OVERLAY / "opening.md").strip("\n")
        bridge = _read(OVERLAY / "bridge.md").strip("\n")
        closing = _read(OVERLAY / "closing.md").strip("\n")
        self.assertTrue(body.startswith(opening), "the GPT opening must be the very first text of the prompt")
        self.assertTrue(body.rstrip("\n").endswith(closing), "the closing check must be the very last text")
        self.assertIn(bridge + "\n\n" + BRIDGE_ANCHOR, body, "the bridge must sit just before the tool reference")
        # The proxy recognises a Manager request by this marker (1-hour cache TTL on Anthropic routes).
        self.assertIn("# CONVERSATION CONTINUITY AGENT", body)
        shared = split_frontmatter(render("manager"))[1]
        for heading in [line for line in shared.split("\n") if line.startswith("# ")]:
            self.assertIn(heading, body)

    @unittest.skipIf(yaml is None, "PyYAML not installed")
    def test_frontmatter_is_a_gpt_primary_agent_with_the_managers_permissions(self):
        mine = yaml.safe_load(split_frontmatter(render("manager-gpt"))[0])
        shared = yaml.safe_load(split_frontmatter(render("manager"))[0])
        self.assertEqual(mine["mode"], "primary")
        self.assertTrue(mine["model"].startswith("openai/gpt-"))
        self.assertIsInstance(mine["description"], str)
        self.assertEqual(mine.get("permissions"), shared.get("permissions"))

    def test_manager_quick_render_is_pure_and_does_not_write_any_tracked_file(self):
        if not MANAGER_QUICK_DOCTRINE.is_file():
            self.skipTest(f"quick-worker doctrine missing: {MANAGER_QUICK_DOCTRINE}")
        prompts = REPO / "agents" / "prompts"
        tracked = {path.relative_to(REPO): path.read_bytes()
                   for path in sorted(prompts.rglob("*")) if path.is_file()}
        doctrine_bytes = MANAGER_QUICK_DOCTRINE.read_bytes()
        before = sorted(path.relative_to(REPO) for path in (REPO / "agents").rglob("*"))
        rendered = render("manager-quick")
        self.assertEqual(render("manager-quick"), rendered)
        after = sorted(path.relative_to(REPO) for path in (REPO / "agents").rglob("*"))
        self.assertEqual(before, after)
        self.assertEqual({path.relative_to(REPO): path.read_bytes()
                          for path in sorted(prompts.rglob("*")) if path.is_file()}, tracked,
                         "rendering must not mutate a tracked prompt source in place")
        self.assertEqual(MANAGER_QUICK_DOCTRINE.read_bytes(), doctrine_bytes,
                          "rendering must not mutate the tracked quick-worker doctrine")
        front, body = split_frontmatter(rendered)
        self.assertIn("mode: subagent", front)
        self.assertIn("# You were started by the Manager", body)
        self.assertIn("# Quick Worker Instructions", body)


if __name__ == "__main__":
    unittest.main()
