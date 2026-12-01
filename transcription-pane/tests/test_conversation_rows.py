"""The one row-contract owner (conversation_rows): semantic kinds, prose admission, the merged
RowRecord facts and the single oversized-row substitution, across all four server readers."""
import scratch_settings
import copy
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import conversation_rows  # noqa: E402
from claude_live import ClaudeFacade  # noqa: E402
from claude_reader import PAGE_LIMIT  # noqa: E402

SESSION = 'claude:cc-11111111-1111-4111-8111-111111111111'


def answer_row(**over):
    """A settled assistant answer as any reader stamps it (the shared row facts, one shape)."""
    row = {'recordRef': 'r41', 'uuid': 'u41', 'kind': 'assistant', 'scope': 'main', 'status': 'stored',
           'text': 'Here is the answer.', 'textBytes': 18, 'calls': [], 'orphanResults': [],
           'thinking': [], 'partial': False, 'time': 1760000041.0, 'isMeta': False,
           'star': {'key': 'item:%s@msg_01' % SESSION, 'ref': 'opaque-ref-1'}}
    row.update(over)
    return row


class SemanticKindTests(unittest.TestCase):
    def test_every_semantic_kind_is_reachable_and_no_native_kind_is_rejected(self):
        cases = {
            'user': ('user', {}),
            'assistant': ('assistant', {}),
            'toolCarrier': ('assistant', {'text': '', 'text_bytes': 0, 'has_calls': True}),
            'receipt': ('result', {}),
            'task': ('task', {}),
            'meta': ('synthetic', {}),
            'system': ('system', {}),
            'shell': ('shell', {}),
            'unknown': ('something-new-in-a-future-transcript', {}),
        }
        self.assertEqual(set(cases), set(conversation_rows.SEMANTIC_KINDS))
        for expected, (kind, over) in cases.items():
            with self.subTest(expected=expected):
                self.assertEqual(conversation_rows.semantic_kind(kind, **over), expected)

    def test_metadata_never_reads_as_genuine_prose_and_roles_stay_roles(self):
        # U09's rule through the shared mapping: a native metadata row is meta, whatever its role.
        self.assertEqual(conversation_rows.semantic_kind('assistant', is_meta=True), 'meta')
        self.assertEqual(conversation_rows.semantic_kind('user', is_meta=True), 'meta')
        # A body too large to send is still prose: its role never downgrades to a tool carrier.
        self.assertEqual(conversation_rows.semantic_kind('assistant', text=None, text_bytes=9_000_000,
                                                          has_calls=True), 'assistant')
        # Empty prose with calls is a carrier; empty prose without calls keeps its role.
        self.assertEqual(conversation_rows.semantic_kind('assistant', text='', text_bytes=0, has_calls=True),
                         'toolCarrier')
        self.assertEqual(conversation_rows.semantic_kind('assistant', text='', text_bytes=0), 'assistant')
        # Recorded-fact native kinds read as meta; an unrecognized one reads as unknown.
        for kind in ('attachment', 'metadata', 'replay', 'diagnostic'):
            self.assertEqual(conversation_rows.semantic_kind(kind), 'meta')
        self.assertEqual(conversation_rows.semantic_kind(None), 'unknown')
        self.assertEqual(conversation_rows.semantic_kind(''), 'unknown')


class GenuineProseTests(unittest.TestCase):
    def test_unavailable_genuine_prose_is_prose_and_never_confused_with_no_prose(self):
        self.assertTrue(conversation_rows.has_genuine_prose(answer_row()))
        # The body-limit row: text unavailable, byte count present, still prose.
        self.assertTrue(conversation_rows.has_genuine_prose(answer_row(text=None, textBytes=8 * 1024 * 1024,
                                                                       star=None)))
        self.assertFalse(conversation_rows.has_genuine_prose(answer_row(text='', textBytes=0, star=None)))
        self.assertFalse(conversation_rows.has_genuine_prose(answer_row(text=None, textBytes=0, star=None)))
        self.assertFalse(conversation_rows.has_genuine_prose(answer_row(text=None, textBytes=None, star=None)))

    def test_notices_metadata_and_tool_rows_are_not_prose(self):
        for over in ({'kind': 'result'}, {'kind': 'task'}, {'kind': 'synthetic', 'isMeta': True},
                     {'isMeta': True}, {'kind': 'user', 'text': '', 'textBytes': 0},
                     {'kind': 'assistant', 'text': 'OpenCode · synthetic', 'isMeta': True}):
            with self.subTest(over=over):
                self.assertFalse(conversation_rows.has_genuine_prose(answer_row(**over)))


class RowRecordTests(unittest.TestCase):
    def test_the_record_merges_beside_the_legacy_fields_without_duplicating_the_body(self):
        row = answer_row()
        record = conversation_rows.make_row_record(row)
        self.assertEqual(record, {'rowId': 'u41', 'semanticKind': 'assistant',
                                  'prose': {'availability': 'stored', 'hasProse': True}})
        merged = {**row, **record}
        self.assertEqual(merged['text'], row['text'], 'the body keeps its single legacy carrier')
        self.assertNotIn('sourceText', record)
        self.assertNotIn('item', record, 'the stamped star is the item fact; it is not duplicated')
        # An unavailable body states its availability, with the byte count at its legacy name.
        limited = conversation_rows.make_row_record(answer_row(text=None, star=None))
        self.assertEqual(limited['prose'], {'availability': 'unavailable', 'hasProse': True})

    def test_a_stored_native_id_is_an_alias_and_refs_renew_without_changing_rowId(self):
        row = answer_row()
        aliased = conversation_rows.make_row_record(row, alias='msg_native_01')
        self.assertEqual(aliased['aliases'], ['msg_native_01'])
        # A reader-supplied alias is the stream->final identity: stable across ref renewal.
        renewed = conversation_rows.make_row_record({**row, 'recordRef': 'r41-renewed'}, alias='msg_native_01')
        self.assertEqual((renewed['rowId'], renewed['aliases']), (aliased['rowId'], aliased['aliases']))
        self.assertIsNone(conversation_rows.make_row_record(row, alias='u41').get('aliases'))
        # An already-aliased row keeps its alias through a rebuild (e.g. the limit substitution).
        self.assertEqual(conversation_rows.make_row_record({**row, **aliased})['aliases'], ['msg_native_01'])

    def test_equal_snapshots_build_equal_records_and_the_matrix_replacement_rows(self):
        # answer -> labelled metadata -> receipt: the answer keeps its facts, the metadata is
        # never prose, the receipt is a receipt; desktop and phone read the same records.
        answer = answer_row()
        metadata = answer_row(kind='user', text='OpenCode · recorded facts', isMeta=True, star=None,
                              uuid='u42', time=1760000042.0)
        receipt = answer_row(kind='result', text='', star=None, uuid='u43', receipt={'subtype': 'success'})
        page = [conversation_rows.make_row_record(r) for r in (answer, metadata, receipt)]
        self.assertEqual(page, [conversation_rows.make_row_record(r) for r in (answer, metadata, receipt)])
        self.assertEqual([r['semanticKind'] for r in page], ['assistant', 'meta', 'receipt'])
        self.assertEqual([r['prose']['hasProse'] for r in page], [True, False, False])


class LimitRowTests(unittest.TestCase):
    def limited(self):
        row = answer_row(text='A' * 300, textBytes=300, runId='run-9', turnEnd='succeeded',
                         receipt={'subtype': 'success'}, partial=False, model='claude-opus-5-5', effort='high',
                         calls=[{'block': 1, 'id': 'toolu_01', 'name': 'Bash', 'callRef': 'cr41',
                                 'previewData': {'command': 'x' * 9000}, 'inputBytes': 9000,
                                 'outputBytes': 70000, 'status': 'stored', 'time': 1, 'resultTime': 2,
                                 'star': {'key': 'item:%s@msg_01/toolu_01' % SESSION}},
                                {'block': 2, 'id': 'toolu_02', 'name': 'Read', 'callRef': 'cr42',
                                 'previewData': {'path': '/x'}, 'status': 'pending-or-missing'}],
                         thinking=[{'blockIndex': 0, 'text': 'T' * 8000, 'textBytes': 8000,
                                    'availability': 'stored', 'streaming': False}])
        # As every reader does: the semantic facts are merged before any page limit is applied.
        row.update(conversation_rows.make_row_record(row))
        return row, conversation_rows.limit_row(row, body_bytes=9_000_000, limit_bytes=PAGE_LIMIT)

    def test_the_limit_substitution_keeps_every_available_identity_and_fact(self):
        row, result = self.limited()
        for key in ('recordRef', 'uuid', 'kind', 'scope', 'time', 'partial', 'star', 'receipt', 'runId',
                    'turnEnd', 'model', 'effort', 'isMeta', 'textBytes', 'orphanResults', 'rowId'):
            self.assertEqual(result[key], row[key], key)
        self.assertEqual((result['status'], result['text'], result['bodyBytes'], result['limitBytes']),
                         ('response-limit', None, 9_000_000, PAGE_LIMIT))
        self.assertEqual(result['semanticKind'], 'assistant')
        self.assertEqual(result['prose'], {'availability': 'unavailable', 'hasProse': True},
                         'the unavailable body is still genuine prose')
        self.assertEqual(result['calls'], [
            {'block': 1, 'id': 'toolu_01', 'name': 'Bash', 'callRef': 'cr41', 'inputBytes': 9000,
             'outputBytes': 70000, 'status': 'stored', 'time': 1, 'resultTime': 2,
             'star': {'key': 'item:%s@msg_01/toolu_01' % SESSION}},
            {'block': 2, 'id': 'toolu_02', 'name': 'Read', 'callRef': 'cr42',
             'status': 'pending-or-missing'}])
        self.assertEqual(result['thinking'], [{'blockIndex': 0, 'text': '', 'textBytes': 8000,
                                               'availability': 'body-limit', 'streaming': False}])
        self.assertEqual((result['thinkingStatus'], result['thinkingBlocks']), ('response-limit', 1))
        self.assertNotIn('previewData', str(result))

    def test_the_input_row_is_untouched_and_a_starless_tool_row_stays_a_carrier(self):
        row, result = self.limited()
        self.assertNotEqual(row['text'], result['text'])
        self.assertEqual(row['text'], 'A' * 300)
        carrier = conversation_rows.limit_row(
            answer_row(text='', textBytes=0, star=None, calls=[{'block': 1, 'id': 't1', 'name': 'Bash',
                                                                'callRef': 'c1', 'previewData': {'a': 1}}]),
            body_bytes=9_000_000, limit_bytes=PAGE_LIMIT)
        self.assertEqual(carrier['semanticKind'], 'toolCarrier')
        self.assertEqual(carrier['prose'], {'availability': 'unavailable', 'hasProse': False})


class FacadeLimitTests(unittest.TestCase):
    """The host facade's page guard now delegates the substitution (claude_live._limit_event)."""

    def host_row(self, **over):
        row = {'recordRef': 'r50', 'uuid': 'u50', 'kind': 'assistant', 'scope': 'main', 'status': 'stored',
               'text': 'B' * 500, 'textBytes': 500, 'calls': [{'block': 1, 'id': 'toolu_9', 'name': 'Bash',
               'callRef': 'cr50', 'previewData': {'command': 'y' * 5000}, 'inputBytes': 5000,
               'outputBytes': 5000, 'status': 'stored', 'star': {'key': 'item:%s@msg_9/toolu_9' % SESSION}}],
               'orphanResults': [], 'thinking': [{'blockIndex': 0, 'text': 'T' * 200, 'textBytes': 200,
               'availability': 'stored', 'streaming': False}], 'partial': False, 'time': 1760000050.0,
               'replays': 0, 'source': 'host', 'generation': 3, 'provenance': 'host-durable-feed',
               'star': {'key': 'item:%s@msg_9' % SESSION}, 'receipt': {'subtype': 'success'},
               'runId': 'run-50'}
        row.update(conversation_rows.make_row_record(row))
        row.update(over)
        return row

    def test_branch_one_keeps_identity_star_receipt_runId_and_turnEnd(self):
        result = ClaudeFacade._limit_event(self.host_row(turnEnd='succeeded'), 9_000_000)
        for key in ('recordRef', 'uuid', 'kind', 'scope', 'time', 'star', 'receipt', 'runId', 'turnEnd',
                    'textBytes', 'rowId', 'semanticKind', 'prose'):
            self.assertIsNotNone(result.get(key), key)
        self.assertEqual(result['calls'][0]['star']['key'], 'item:%s@msg_9/toolu_9' % SESSION)
        self.assertEqual(result['status'], 'response-limit')
        self.assertIsNone(result['text'])
        self.assertNotIn('previewData', str(result))

    def test_the_still_over_guard_keeps_the_identity_core_too(self):
        # A row still over the page reserve without any body (here: a huge diagnostic list) keeps
        # uuid, scope, time, star, receipt, runId and turnEnd — the facts branch two used to drop.
        row = self.host_row(orphanResults=['uuid-%08d' % n for n in range(600_000)], turnEnd='succeeded')
        result = ClaudeFacade._limit_event(row, 9_000_000)
        for key in ('recordRef', 'uuid', 'kind', 'scope', 'time', 'star', 'receipt', 'runId', 'turnEnd',
                    'rowId', 'semanticKind', 'prose'):
            self.assertIsNotNone(result.get(key), key)
        self.assertEqual((result['calls'], result['thinking']), ([], []))
        self.assertLess(len(json.dumps(result, ensure_ascii=False).encode()), PAGE_LIMIT)


class U31ContextProseTests(unittest.TestCase):
    """U31 P1-A: the one Refine-context prose rule (conversation_rows.context_prose)."""

    def test_u31_p1_truth_table(self):
        """Every arm the plan names, with independent subcases: one rule, no other condition."""
        # (case, event, expected (label, text) or None)
        cases = [
            ('stored user', {'kind': 'user', 'text': 'Write it down.'}, ('[USER]', 'Write it down.')),
            ('stored assistant', {'kind': 'assistant', 'text': 'Done.', 'textBytes': 5},
             ('[ASSISTANT]', 'Done.')),
            ('blank text', {'kind': 'assistant', 'text': '   '}, None),
            ('metadata on a prose role', {'kind': 'user', 'isMeta': True, 'text': 'x'}, None),
            ('metadata kind', {'kind': 'metadata', 'text': 'x'}, None),
            ('notice/system kind', {'kind': 'system', 'text': 'x'}, None),
            ('tool kind', {'kind': 'tool', 'text': '\u2026'}, None),
            ('assistant tool carrier', {'kind': 'assistant', 'text': '', 'textBytes': 0,
                                        'calls': [{'id': 't1', 'name': 'Read'}]}, None),
            ('thinking-only empty text', {'kind': 'assistant', 'text': '', 'thinking': [{'text': 'T'}]}, None),
            ('partial user', {'kind': 'user', 'text': 'Do', 'partial': True}, None),
            ('partial assistant', {'kind': 'assistant', 'text': 'Do', 'partial': True}, None),
            ('unavailable body', {'kind': 'assistant', 'text': None, 'textBytes': 9_000_000}, None),
            ('non-string body', {'kind': 'user', 'text': 7}, None),
            ('unknown kind', {'kind': 'future-kind', 'text': 'x'}, None),
            ('no kind at all', {'text': 'x'}, None),
            # The row's own genuine prose still enters when it also carries a call.
            ('text plus a tool', {'kind': 'assistant', 'text': 'Done.', 'textBytes': 5,
                                  'calls': [{'id': 't1', 'name': 'Read'}]},
             ('[ASSISTANT]', 'Done.')),
        ]
        # The first arm runs unguarded, so an absent rule fails this test itself, not only a subtest.
        self.assertEqual(conversation_rows.context_prose(cases[0][1]), cases[0][2])
        for name, event, expected in cases[1:]:
            with self.subTest(case=name):
                # An unknown kind answers None like any other non-prose row: never a new refusal.
                self.assertEqual(conversation_rows.context_prose(event), expected)


class OnePredicateTests(unittest.TestCase):
    def test_item_keys_has_prose_is_a_thin_delegate_of_the_owner(self):
        import item_keys
        row = answer_row()
        self.assertEqual(item_keys.has_prose(row), conversation_rows.has_genuine_prose(row))
        # Mechanically (§9.6(3)): the delegate forwards to the owner and computes nothing itself.
        with unittest.mock.patch.object(conversation_rows, 'has_genuine_prose', return_value='FORWARDED'):
            self.assertEqual(item_keys.has_prose(row), 'FORWARDED')


if __name__ == '__main__':
    unittest.main()
