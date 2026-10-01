#!/usr/bin/env python3
"""Offline check that every cast agent file's frontmatter parses, with a plain-text description.

    python scripts/test_agent_files.py -v

Manager-Session-089: ten new agent files whose descriptions opened with `[THINKING LEVEL ...]` were read by YAML
as lists; OpenCode refused its whole config and every API call returned 400. The restart script now asks a
throwaway OpenCode whether it accepts the candidate config before stopping anything (probe_candidate_config in
opencode_server.py), which is the authoritative check. This test is the cheap early warning at commit time: it
uses strict YAML (PyYAML), stricter than OpenCode's own parser, so a file it passes is safe for OpenCode too.
"""
from __future__ import annotations

import unittest
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parents[1] / 'agents' / 'agent'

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


@unittest.skipIf(yaml is None, 'PyYAML not installed')
class AgentFiles(unittest.TestCase):
    def test_every_agent_file_parses_with_string_fields(self):
        files = sorted(AGENT_DIR.glob('*.md'))
        self.assertTrue(files, f'no agent files found in {AGENT_DIR}')
        for path in files:
            with self.subTest(agent=path.name):
                data = yaml.safe_load(frontmatter(path.read_text(encoding='utf-8')))
                self.assertIsInstance(data, dict, 'frontmatter is not a mapping')
                for key in ('description', 'model', 'variant', 'mode'):
                    if key in data:
                        self.assertIsInstance(data[key], str,
                                              f'{key} must be plain text; quote it if it starts with [ or {{ or contains ": "')


if __name__ == '__main__':
    unittest.main()
