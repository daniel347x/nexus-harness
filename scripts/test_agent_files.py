#!/usr/bin/env python3
"""Offline check that every catalog-rendered OpenCode agent's frontmatter parses, with a plain-text description.

    python scripts/test_agent_files.py -v

Manager-Session-089: ten new agent files whose descriptions opened with `[THINKING LEVEL ...]` were read by YAML
as lists; OpenCode refused its whole config and every API call returned 400. The agents are now rendered in memory
from config/agents.toml by agent_catalog, and the restart script asks a throwaway OpenCode whether it accepts the
candidate config before stopping anything (probe_candidate_config in opencode_server.py), which is the authoritative
check. This test is the cheap early warning at commit time: it uses strict YAML (PyYAML), stricter than OpenCode's
own parser, so a rendering it passes is safe for OpenCode too.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_catalog  # noqa: E402

WORKER_DENIED_TOOLS = ('subagent', 'execute', 'question', 'skill')

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


def frontmatter(text: str) -> str:
    if not text.startswith('---'):
        raise ValueError('no frontmatter: the file must start with ---')
    body = text[3:]
    end = body.find('\n---')
    if end < 0:
        raise ValueError('frontmatter is not closed by a --- line')
    return body[:end]


def rendered(name: str) -> str:
    """One catalog agent's Markdown as OpenCode receives it, decoded for the YAML checks below."""
    return agent_catalog.render_opencode_agent_md(name).decode('utf-8')


@unittest.skipIf(yaml is None, 'PyYAML not installed')
class AgentFiles(unittest.TestCase):
    def test_every_rendered_agent_parses_with_string_fields(self):
        agents = agent_catalog.opencode_agents()
        self.assertTrue(agents, 'no OpenCode agents declared in config/agents.toml')
        for spec in agents:
            with self.subTest(agent=spec.name):
                data = yaml.safe_load(frontmatter(rendered(spec.name)))
                self.assertIsInstance(data, dict, 'frontmatter is not a mapping')
                for key in ('description', 'model', 'mode'):
                    if key in data:
                        self.assertIsInstance(data[key], str,
                                              f'{key} must be plain text; quote it if it starts with [ or {{ or contains ": "')

    def test_every_worker_agent_denies_the_tools_workers_never_use(self):
        """Workers, lead seats and helpers deny native dispatch, code mode, questions and skills, not browsing.
        A new worker agent entry uses the worker permission profile with the same four-tool block; editing and web
        tools remain available. Only `mode: subagent` entries are worker agents; a `mode: primary` agent (the
        Manager or the Conductor) is a conversation, not a worker."""
        workers = 0
        for spec in agent_catalog.opencode_agents():
            if spec.mode != 'subagent':
                continue
            workers += 1
            with self.subTest(agent=spec.name):
                permissions = yaml.safe_load(frontmatter(rendered(spec.name))).get('permissions') or []
                denied = {r.get('action') for r in permissions
                          if r.get('effect') == 'deny' and r.get('resource') == '*'}
                self.assertLessEqual(set(WORKER_DENIED_TOOLS), denied,
                                     f'add the permissions block denying {", ".join(WORKER_DENIED_TOOLS)}')
        self.assertTrue(workers, 'no mode: subagent agent entries found')

    def test_manager_quick_keeps_the_worker_tool_policy(self):
        """The Manager's quick worker renders the same four-tool worker policy as every cast worker; its source
        must not restore retired web denials."""
        quick = yaml.safe_load(frontmatter(rendered('manager-quick')))
        worker = yaml.safe_load(frontmatter(rendered('sol61')))
        self.assertEqual(quick['permissions'], worker['permissions'])
        self.assertEqual({r['action'] for r in quick['permissions']}, set(WORKER_DENIED_TOOLS))

    def test_every_agent_entry_names_its_mode(self):
        """The tool-denial rule keys on `mode`, so an entry without one would slip past it silently."""
        for spec in agent_catalog.load_catalog().values():
            with self.subTest(agent=spec.name):
                self.assertIn(spec.mode, ('subagent', 'primary'), 'set mode subagent (a worker) or primary')

    def test_a_backend_names_a_known_backend_and_claude_code_means_an_anthropic_model(self):
        """`backend: claude-code` marks an agent that runs only in Claude Code on Max (oc_backend routes it there and
        the OpenCode renderer refuses it, D6); `backend: opencode` pins OpenCode and `backend: antigravity` the native
        host. Anything else is a typo."""
        for spec in agent_catalog.load_catalog().values():
            with self.subTest(agent=spec.name):
                self.assertIn(spec.backend, ('opencode', 'claude-code', 'antigravity'))
                if spec.backend == 'claude-code':
                    self.assertTrue((spec.model or '').startswith('anthropic/'), 'claude-code needs anthropic/*')
                elif spec.backend == 'antigravity':
                    self.assertTrue((spec.model or '').startswith('antigravity/'), 'antigravity needs antigravity/*')

    def test_claude_only_and_antigravity_bodies_are_read_without_rendering_forbidden_agents(self):
        """D6: Claude-only and Antigravity agents have catalog bodies for their native runtimes, and the OpenCode
        renderer refuses them instead of staging a copy."""
        excluded = (*agent_catalog.claude_only_agents(), *agent_catalog.antigravity_agents())
        self.assertTrue(excluded)
        for spec in excluded:
            with self.subTest(agent=spec.name):
                body, sha256, source = agent_catalog.agent_body_text(spec.name)
                self.assertTrue(body.strip())
                self.assertEqual(len(sha256), 64)
                self.assertTrue(source.is_file())
                with self.assertRaises(agent_catalog.InvalidAgentCatalogError):
                    agent_catalog.render_opencode_agent_md(spec.name)

    def test_the_conductor_agent_denies_subagent_and_oc_launch_uses_it(self):
        """Never a subagent inside a program (Dan's rule): a Conductor starts every worker with oc_seat.sh, so the
        conductor entry denies `subagent` (removable: one permission line); oc_launch sets the agent by name."""
        data = yaml.safe_load(frontmatter(rendered('conductor')))
        self.assertEqual(data.get('mode'), 'primary')
        denied = {r.get('action') for r in data.get('permissions') or [] if r.get('effect') == 'deny'}
        self.assertIn('subagent', denied)
        launch = (Path(__file__).resolve().parents[1] / 'scripts' / 'oc_launch.py').read_text(encoding='utf-8')
        self.assertIn('CONDUCTOR_AGENT = "conductor"', launch)


if __name__ == '__main__':
    unittest.main()
