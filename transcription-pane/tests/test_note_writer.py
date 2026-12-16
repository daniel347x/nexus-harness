"""The note writer (POST /api/note-writer): the Refine schema and the one admitted-start seam.

Every double here is test-named and injected: no child process, no host, no engine store and no
live file is touched. The route-level HTTP shape is the App server's own test.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'scripts'))
sys.path.insert(0, str(REPO / 'transcription-pane'))

import note_writer  # noqa: E402

CLAUDE = 'claude-opus-4-5'


class Clock:
    """A monotonic test clock: one second per reading, never the wall clock."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 1.0
        return self.now


class Start:
    """The injected admitted-start double: records exactly what the writer passed."""

    def __init__(self, reply=None):
        self.calls = []
        self.reply = reply if reply is not None else note_writer.AdmittedReply(
            text='written', session='cc-2', generation=1, model=CLAUDE, account='dan@example',
            duration_ms=12, usage={'input_tokens': 7, 'output_tokens': 9})

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return self.reply


def write(start, **overrides):
    args = {'output_tokens': None, 'start': start, 'clock': Clock()}
    args.update(overrides)
    return note_writer.write('SYSTEM\r\n  exact  ', 'USER  text\r\n', CLAUDE, 'high', **args)


class WriterContractTests(unittest.TestCase):
    def test_exact_strings_model_effort_and_output_tokens_reach_the_start(self):
        start = Start()
        reply = write(start, output_tokens=4096)
        self.assertEqual(start.calls, [{'system': 'SYSTEM\r\n  exact  ', 'user': 'USER  text\r\n',
                                        'model': CLAUDE, 'effort': 'high', 'output_tokens': 4096,
                                        'gone': None}])
        self.assertEqual(reply['text'], 'written')
        self.assertEqual(reply['model'], CLAUDE)
        self.assertEqual(reply['effort'], 'high')
        self.assertEqual(reply['account'], 'dan@example')
        self.assertEqual(reply['usage'], {'input_tokens': 7, 'output_tokens': 9,
                                          'cache_read_input_tokens': None,
                                          'cache_creation_input_tokens': None})
        self.assertEqual(reply['route'], {'backend': 'claude', 'admittedStart': True,
                                          'session': 'cc-2', 'generation': 1})

    def test_output_tokens_is_none_or_a_strict_positive_int(self):
        self.assertEqual(write(Start())['text'], 'written')
        for bad in (0, -1, True, 1.5, '5', 2**64):
            with self.subTest(bad=bad):
                with self.assertRaises(note_writer.WriterError) as caught:
                    write(Start(), output_tokens=bad)
                self.assertEqual(caught.exception.code, 400)
                self.assertEqual(caught.exception.status, 'schema')
                self.assertEqual(str(caught.exception), 'output tokens must be a positive integer')
                self.assertEqual(caught.exception.detail_code, 'writer_invalid_request')

    def test_schema_refusals_are_plain_400s(self):
        cases = [
            ('s', 'u', CLAUDE, 'ultra', 'thinking must be one of '),
            ('s', 'u', 'not-a-model', 'high', 'model must be a Claude model id'),
            ('', 'u', CLAUDE, 'high', 'the system prompt must be text up to 64 KiB'),
            ('s\0', 'u', CLAUDE, 'high', 'the system prompt must be text up to 64 KiB'),
            ('s' * (note_writer.SYSTEM_LIMIT + 1), 'u', CLAUDE, 'high', 'the system prompt'),
            ('s', '  ', CLAUDE, 'high', 'the prompt is empty'),
            ('s', 5, CLAUDE, 'high', 'the prompt is empty'),
        ]
        for system, user, model, effort, words in cases:
            with self.subTest(words=words):
                with self.assertRaises(note_writer.WriterError) as caught:
                    note_writer.write(system, user, model, effort, start=Start(), clock=Clock())
                self.assertEqual(caught.exception.code, 400)
                self.assertEqual(caught.exception.status, 'schema')
                self.assertIn(words, str(caught.exception))

    def test_gone_before_the_start_starts_nothing(self):
        start = Start()
        with self.assertRaises(note_writer.WriterError) as caught:
            write(start, gone=lambda: True)
        self.assertEqual((caught.exception.code, caught.exception.status), (499, 'gone'))
        self.assertEqual(start.calls, [])

    def test_gone_after_the_start_reports_the_page_gone(self):
        start = Start()
        with self.assertRaises(note_writer.WriterError) as caught:
            write(start, gone=lambda: True if start.calls else False)
        self.assertEqual((caught.exception.code, caught.exception.status), (499, 'gone'))
        self.assertEqual(len(start.calls), 1)

    def test_empty_text_is_a_plain_failure(self):
        start = Start(note_writer.AdmittedReply(text='   '))
        with self.assertRaises(note_writer.WriterError) as caught:
            write(start)
        self.assertEqual((caught.exception.code, caught.exception.status), (502, 'claude'))
        self.assertEqual(caught.exception.detail_code, 'claude_empty_text')

    def test_a_non_reply_answer_is_a_plain_failure(self):
        with self.assertRaises(note_writer.WriterError) as caught:
            write(lambda **kwargs: {'text': 'x'})
        self.assertEqual((caught.exception.code, caught.exception.status), (502, 'cli'))

    def test_typed_writer_result_is_additive_and_the_text_is_unchanged(self):
        payload = {'schema_version': 1, 'outcome': 'ok',
                   'note_parts': [{'kind': 'dan', 'authorship_source': 'human_typed',
                                   'text': 'mine', 'source_refs': []}]}
        text = 'prose\n' + json.dumps(payload)
        reply = write(Start(note_writer.AdmittedReply(text=text)))
        self.assertEqual(reply['text'], text)
        self.assertEqual(reply['schema_version'], 1)
        self.assertEqual(reply['note_parts'], payload['note_parts'])

    def test_the_default_start_refuses_by_name_and_writes_no_note(self):
        with self.assertRaises(note_writer.WriterError) as caught:
            note_writer.write('s', 'u', CLAUDE, 'high')
        self.assertEqual(caught.exception.code, 503)
        self.assertEqual(caught.exception.detail_code, 'writer_start_unavailable')


class GrammarTests(unittest.TestCase):
    def test_parse_choice_keeps_the_catalog_grammar(self):
        self.assertEqual(note_writer.parse_choice('claude-opus-4-5'), (CLAUDE, 'high'))
        self.assertEqual(note_writer.parse_choice('anthropic/claude-opus-4-5:xhigh'),
                         (CLAUDE, 'xhigh'))
        self.assertEqual(note_writer.parse_choice('opencode/some-model:low'),
                         ('opencode/some-model', 'low'))
        with self.assertRaises(ValueError):
            note_writer.parse_choice('claude-opus-4-5:ultra')
        with self.assertRaises(ValueError):
            note_writer.parse_choice('opencode/some-model#high:low')

    def test_no_print_transport_or_clock_constant_survives(self):
        for gone in ('TIME_LIMIT', 'WORKDIR', 'argv', 'environment', 'capture_route', '_native_status',
                     '_unsealed', '_write_claude', 'WriterRoute', 'OpenCodeRoute'):
            self.assertFalse(hasattr(note_writer, gone), f'note_writer.{gone} must not exist')


if __name__ == '__main__':
    unittest.main()
