"""Live entity-grammar and schema checks retained for the marks layer's `item-tags` kind.

Pre-D2 JSON-file MarkDocument.path tests retired per [ap:S864VJ] §6 row 15; live engine-store coverage is in
test_mark_document.py and test_marks_route.py.
"""
import scratch_settings  # noqa: F401
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import marks  # noqa: E402
from mark_document import MarkDocument  # noqa: E402

SWARM = 'tag:swarm01'
MESSAGE = 'item:claude:cc-3f2b8c14-9d5e-4a61-b7c3-0e8f6a1d2b45@msg_01ABC'
CALL = 'item:opencode:ses_fixture256abc@msg_2/call_9'


class Declaration(unittest.TestCase):
    def test_the_entity_grammar_names_a_tag(self):
        assert marks.entity(SWARM) == 'tag' and marks.entity(MESSAGE) == 'item' and marks.entity(CALL) == 'item'
        for key in ('tag:', 'tag:abc', 'tag:UPPER01', 'tag:has space', 'tag:' + 'a' * 25, 'tag:swarm01/x', 'tags:swarm01'):
            with self.assertRaises(ValueError):
                marks.entity(key)


class Reading(unittest.TestCase):
    def test_form_routing_and_body_schema(self):
        kind = marks.ItemTagsKind(MarkDocument('item-tags', 'item_tags'))
        assert kind.shard_of(marks.Query({})) is None and kind.shard_of(marks.Query({'rev': '1'})) is None
        with self.assertRaises(marks.MarkError):
            kind.shard_of(marks.Query({'key': MESSAGE}))
        assert kind.shard_of({'schemaVersion': 1, 'set': {SWARM: {'name': 'x'}, MESSAGE: {'add': ['swarm01']}, CALL: None}}) is None
        for bad in ({'schemaVersion': 2, 'set': {SWARM: {'name': 'x'}}},
                    {'schemaVersion': 1, 'set': {}},
                    {'schemaVersion': 1, 'set': {'program:K8FSEV': {'add': ['swarm01']}}},
                    {'schemaVersion': 1, 'set': {'session:opencode:ses_fixture256abc': {'add': ['swarm01']}}},
                    {'schemaVersion': 1, 'set': {'tag:NO': {'name': 'x'}}},
                    {'schemaVersion': 1, 'set': {'item:nope': {'add': ['swarm01']}}},
                    {'schemaVersion': 1, 'set': {SWARM: {'name': 'x'}}, 'key': SWARM}):
            with self.assertRaises(marks.MarkError) as caught:
                kind.shard_of(bad)
            assert caught.exception.code == 400, bad
        with self.assertRaises(marks.MarkError):
            kind.shard_of({'schemaVersion': 1, 'set': {f'tag:many{n:04d}': {'name': 'x'} for n in range(101)}})


if __name__ == '__main__':
    unittest.main()
