"""Live model-key grammar and schema checks retained for the marks layer's `model-choices` kind.

Pre-D2 JSON-file MarkDocument.path tests retired per [ap:S864VJ] §6 row 18; live engine-store coverage is in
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

KEY = 'model:opencode/gpt-5.1-codex'


class Grammar(unittest.TestCase):
    def test_invalid_model_keys(self):
        for key in ('model:opencode', 'model:/gpt', 'model:opencode/', 'model:open code/gpt',
                    'model:opencode/gpt code', 'model:opencode/gpt\n', 'model:open\tcode/gpt',
                    'model:opencode/gpt\x7f', 'model:opencode/gpt\x00', 'Model:opencode/gpt',
                    'model:opencode/gpt ', ' model:opencode/gpt', 'model:' + 'p' * 600 + '/m'):
            with self.assertRaises(ValueError):
                marks.entity(key)

    def test_form_routing_and_body_schema(self):
        kind = marks.ModelChoicesKind(MarkDocument('model-choices', 'model_choices'))
        assert kind.shard_of(marks.Query({})) is None
        assert kind.shard_of(marks.Query({'rev': '1'})) is None
        with self.assertRaises(marks.MarkError):
            kind.shard_of(marks.Query({'of': KEY}))
        assert kind.shard_of({'schemaVersion': 1, 'set': {KEY: {'pinned': True}}}) is None
        for bad in ({'schemaVersion': 2, 'set': {KEY: {'pinned': True}}},
                    {'schemaVersion': True, 'set': {KEY: {'pinned': True}}},
                    {'schemaVersion': 1, 'set': {}},
                    {'schemaVersion': 1, 'set': {'program:K8FSEV': {'pinned': True}}},
                    {'schemaVersion': 1, 'set': {'model:opencode': {'pinned': True}}},
                    {'schemaVersion': 1, 'set': {KEY: {'pinned': True}}, 'of': KEY}):
            with self.assertRaises(marks.MarkError) as caught:
                kind.shard_of(bad)
            assert caught.exception.code == 400
        with self.assertRaises(marks.MarkError):
            kind.shard_of({'schemaVersion': 1,
                           'set': {f'model:opencode/m{n}': {'pinned': True} for n in range(101)}})


if __name__ == '__main__':
    unittest.main()


def test_opus56_launch_refine_and_writer_choices_are_catalog_backed(monkeypatch):
    import claude_launch
    import model_catalog
    import note_writer

    monkeypatch.setattr(claude_launch, "next_manager_session", lambda: 1)
    launch = claude_launch.launch_defaults_payload()
    assert launch["model"] == "claude-opus-5-6"
    assert launch["effort"] == "xhigh"
    assert note_writer.parse_choice("claude-opus-5-6:max") == ("claude-opus-5-6", "max")
    assert note_writer.parse_choice("openrouter/anthropic/claude-opus-5.6:high") == (
        "openrouter/anthropic/claude-opus-5.6", "high",
    )
    metadata = model_catalog.app_metadata_projection()
    assert metadata["refine"]["providers"]["anthropic"]["default_model"] == "claude-opus-5-6"
    assert metadata["refine"]["providers"]["openrouter"]["default_model"] == "anthropic/claude-opus-5.6"
