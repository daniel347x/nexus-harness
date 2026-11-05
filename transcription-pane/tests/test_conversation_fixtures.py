"""Validate C13's invented packets with the production item-key/ref authority, offline only."""
import scratch_settings
import json
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import item_keys


class ConversationFixtureWire(unittest.TestCase):
    def test_generated_keys_and_opaque_refs_use_the_production_grammar_and_positions(self):
        script = """
const H=require('./conversation-harness.cjs');
process.stdout.write(JSON.stringify(H.SOURCES.map(source=>H.makeScaleFixture({source,rows:12}))));
"""
        output = subprocess.run(['node', '-e', script], cwd=Path(__file__).parent,
                                check=True, capture_output=True, text=True, timeout=10)
        fixtures = json.loads(output.stdout)
        self.assertEqual(len(fixtures), 4)
        for fixture in fixtures:
            source, descriptor = fixture['source'], fixture['descriptor']
            address = ([fixture['sessionKey']] if source == 'history' else [descriptor['sessionRef']]
                       if source == 'opencode' else [descriptor['sessionRef'], descriptor['scopeRef']])
            for event in fixture['events']:
                for holder in [event, *event.get('calls', [])]:
                    if 'star' not in holder:
                        continue
                    star = holder['star']
                    self.assertTrue(item_keys.valid(star['key']), star)
                    self.assertEqual(item_keys.parse(star['key'])[0], fixture['sessionKey'])
                    self.assertEqual(item_keys.read_ref(star['ref']), (descriptor['backend'], address, event['seq']))
                    self.assertEqual(star['ref'], item_keys.make_ref(descriptor['backend'], address, event['seq']))
                # Tool-only and metadata carriers never acquire an invented message star.
                self.assertEqual('star' in event, item_keys.has_prose(event))
