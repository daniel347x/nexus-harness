"""U15 whole-item reads: span proof, honest completeness, relocation. Named for what they prove."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import item_keys
import item_reader
from item_reader import ItemReadError, locate_item, read_item, read_row, span

SESSION = 'opencode:ses_u15reader01'
SID = 'ses_u15reader01'
KEY = 'item:' + SESSION + '@msg_long'


def _row(seq, key, text=None):
    return {'seq': seq, 'kind': 'assistant', 'text': text if text is not None else 'part-' + str(seq),
            'textBytes': 8, 'time': 10 + seq, 'star': {'key': key}}


class Paged:
    """One conversation, pages cut at a byte boundary (row cap), continuations by cursor."""

    def __init__(self, rows, page_rows=30, fail_at=None, epoch='e1', backend='opencode'):
        self.rows = {row['seq']: row for row in rows}
        self.order = sorted(self.rows)
        self.page_rows = page_rows
        self.fail_at = fail_at
        self.epoch = epoch
        self.backend = backend
        self.starts = []

    def read_page(self, backend, address, start, cursor=None, file_epoch=None):
        at = int(cursor) if cursor else (0 if start is None else start)
        self.starts.append(at)
        if self.fail_at is not None and at == self.fail_at:
            error = type('ReaderError', (Exception,), {})(413 if False else 502, 'read-failure', 'middle page failed')
            error.code, error.status = 502, 'read-failure'
            raise error
        begin = 0
        for index, seq in enumerate(self.order):
            if seq >= at:
                begin = index
                break
        else:
            begin = len(self.order)
        chosen = [self.rows[seq] for seq in self.order[begin:begin + self.page_rows]]
        more = begin + len(chosen) < len(self.order)
        ahead = more
        return {'events': chosen, 'hasMore': more, 'rowsAhead': ahead if self.backend != 'history' else 0,
                'nextCursor': str(self.order[begin + len(chosen)]) if more else None,
                'fileEpoch': self.epoch, 'status': 'complete', 'backend': backend}


def _span_rows():
    """140 parts from seq 20 through 159, neighbours on either side, hint near the end."""
    rows = [_row(n, 'item:' + SESSION + '@other', 'other-' + str(n)) for n in range(0, 20)]
    rows += [_row(n, KEY) for n in range(20, 160)]
    rows += [_row(n, 'item:' + SESSION + '@after', 'after-' + str(n)) for n in range(160, 180)]
    return rows


class SpanProof(unittest.TestCase):
    def test_near_end_byte_boundary_span_is_whole_and_not_a_look_back(self):
        """MN8: >100 rows, page byte boundary, tapped nearer the end than the old 50-row look-back."""
        reader = Paged(_span_rows(), page_rows=30)
        hint = item_keys.make_ref('opencode', [SID], 150)
        item = read_item(KEY, reader.read_page, hint=hint)
        self.assertEqual(item['parts'], 140)
        self.assertEqual(item['completeness'], 'full')
        self.assertEqual(item['availability'], 'full')
        self.assertIn('part-20', item['text'])  # earlier than hint-50; a reinstated look-back drops it
        self.assertIn('part-159', item['text'])  # later continuation past the byte-short pages
        self.assertNotIn('other-0', item['text'])
        self.assertNotIn('after-160', item['text'])
        self.assertLess(item['source']['seq'], 150 - 50)

    def test_backward_discovery_and_forward_continuation(self):
        reader = Paged(_span_rows(), page_rows=30)
        item = read_item(KEY, reader.read_page, hint=item_keys.make_ref('opencode', [SID], 155))
        seqs = [row['seq'] for row in item['rows']]
        self.assertEqual(seqs[0], 20)
        self.assertEqual(seqs[-1], 159)
        self.assertGreater(len(reader.starts), 2)  # followed continuations; not one look-back page

    def test_failed_middle_page_is_partial_with_a_reason(self):
        reader = Paged(_span_rows(), page_rows=30, fail_at=60)
        item = read_item(KEY, reader.read_page, hint=item_keys.make_ref('opencode', [SID], 150))
        self.assertNotEqual(item['completeness'], 'full')
        self.assertEqual(item['completeness']['status'], 'partial')
        self.assertIn('page-failed', item['completeness']['reason'])
        self.assertNotEqual(item['availability'], 'full')
        self.assertLess(item['parts'], 140)

    def test_mismatching_key_at_the_ref_is_not_a_substitute(self):
        rows = _span_rows()
        reader = Paged(rows, page_rows=30)
        # The ref names a neighbour. The star must be the tapped key, not that row.
        item = read_item(KEY, reader.read_page, hint=item_keys.make_ref('opencode', [SID], 5))
        self.assertTrue(all((row.get('star') or {}).get('key') == KEY for row in item['rows']))
        self.assertNotIn('other-5', item['text'])

    def test_stale_ref_in_the_same_reader_is_found_by_key(self):
        rows = [_row(10, KEY, 'kept')]
        reader = Paged(rows, page_rows=30)
        item = read_item(KEY, reader.read_page, hint=item_keys.make_ref('opencode', [SID], 200))
        self.assertEqual(item['text'], 'kept')
        self.assertEqual(item['completeness'], 'full')

    def test_expired_ref_relocates_live_then_history(self):
        live = Paged([_row(4, 'item:' + SESSION + '@else', 'nope')], page_rows=10)
        history_rows = [_row(8, KEY, 'archived whole')]
        history = Paged(history_rows, page_rows=10, epoch='hist', backend='history')

        def read_page(backend, address, start, cursor=None, file_epoch=None):
            if backend == 'history':
                return history.read_page(backend, address, start, cursor=cursor, file_epoch=file_epoch)
            if address == ['gone']:
                error = type('ReaderError', (Exception,), {})('expired')
                error.code, error.status = 409, 'stale-epoch'
                raise error
            return live.read_page(backend, address, start, cursor=cursor, file_epoch=file_epoch)

        item = read_item(KEY, read_page, hint=item_keys.make_ref('opencode', ['gone'], 3),
                         candidates=[('opencode', [SID]), ('history', [SESSION])])
        self.assertEqual(item['text'], 'archived whole')
        self.assertEqual(item['source']['backend'], 'history')

    def test_deleted_source_is_an_honest_miss(self):
        empty = Paged([_row(1, 'item:' + SESSION + '@else', 'neighbour')], page_rows=10)
        with self.assertRaises(ItemReadError) as raised:
            read_item(KEY, empty.read_page, hint=item_keys.make_ref('opencode', [SID], 1),
                      candidates=[('history', [SESSION])])
        self.assertEqual(raised.exception.status, 'changed')
        self.assertNotIn('neighbour', str(raised.exception))

    def test_history_call_without_a_live_snapshot_is_preview(self):
        call_key = KEY + '/prt_tool'
        row = {'seq': 3, 'kind': 'assistant', 'text': '', 'calls': [
            {'id': 'prt_tool', 'name': 'shell', 'star': {'key': call_key}, 'callRef': 'c1'}]}
        reader = Paged([row], page_rows=10, backend='history')
        item = read_item(call_key, reader.read_page, hint=item_keys.make_ref('history', [SESSION], 3),
                         read_snapshot=lambda *args: None)
        self.assertEqual(item['completeness'], 'preview')
        self.assertEqual(item['availability'], 'preview')
        self.assertIsNone(item['snapshot'])

    def test_row_copy_is_one_row_and_whole_reply_is_the_span(self):
        reader = Paged(_span_rows(), page_rows=30)
        one = read_row(item_keys.make_ref('opencode', [SID], 150), reader.read_page)
        whole = read_item(KEY, reader.read_page, hint=item_keys.make_ref('opencode', [SID], 150))
        self.assertEqual(one['text'], 'part-150')
        self.assertIn('part-20', whole['text'])
        self.assertNotEqual(one['text'], whole['text'])
        missing = read_row(item_keys.make_ref('opencode', [SID], 999), reader.read_page)
        self.assertIsNone(missing['row'])
        self.assertTrue(missing.get('missing'))

    def test_two_clients_reading_the_same_snapshot_agree(self):
        reader = Paged(_span_rows(), page_rows=40)
        hint = item_keys.make_ref('opencode', [SID], 140)
        first = read_item(KEY, reader.read_page, hint=hint)
        second = read_item(KEY, reader.read_page, hint=hint)
        self.assertEqual(first['text'], second['text'])
        self.assertEqual(first['completeness'], second['completeness'])
        self.assertEqual([row['seq'] for row in first['rows']], [row['seq'] for row in second['rows']])

    def test_oversize_part_is_not_labelled_full(self):
        rows = [_row(1, 'item:' + SESSION + '@other', 'before'),
                {'seq': 2, 'kind': 'assistant', 'text': {'unavailable': True}, 'star': {'key': KEY}},
                _row(3, KEY, 'tail')]
        reader = Paged(rows, page_rows=10)
        item = read_item(KEY, reader.read_page, hint=item_keys.make_ref('opencode', [SID], 3))
        self.assertEqual(item['availability'], 'oversize')
        self.assertEqual(item['completeness']['status'], 'partial')
        self.assertEqual(item['completeness']['reason'], 'oversize')
        self.assertIn('tail', item['text'])

    def test_locate_finds_a_later_key_through_continuations_not_a_neighbour(self):
        rows = [_row(n, 'item:' + SESSION + '@other', 'n' + str(n)) for n in range(120)]
        rows.append(_row(120, KEY, 'here'))
        reader = Paged(rows, page_rows=30)
        found = locate_item(KEY, reader.read_page, [('opencode', [SID])])
        self.assertEqual(found[0]['seq'], 120)
        self.assertEqual(found[0]['completeness'], 'full')
        missing = locate_item('item:' + SESSION + '@absent', reader.read_page, [('opencode', [SID])])
        self.assertIsNone(missing[0]['seq'])
        self.assertTrue(missing[0]['complete'])


CLAUDE = 'claude:cc-11111111-2222-4333-8444-555555555555'
CLAUDE_KEY = 'item:' + CLAUDE + '@msg_01AbC'


def _tool(seq, key, call):
    return {'seq': seq, 'kind': 'assistant', 'text': '', 'calls': [{'id': call, 'star': {'key': key + '/' + call}}]}


def _thinking(seq):
    return {'seq': seq, 'kind': 'assistant', 'text': '', 'thinking': [{'text': 'thinking ' + str(seq)}]}


def _native_page(rows, page_rows, *, rows_ahead=True):
    """Pages by seq. rows_ahead False is Claude's native envelope: hasMore and nextCursor only."""
    by_seq = {row['seq']: row for row in rows}
    order = sorted(by_seq)

    def read_page(backend, address, start, cursor=None, file_epoch=None):
        at = int(cursor) if cursor else (0 if start is None else start)
        begin = next((index for index, seq in enumerate(order) if seq >= at), len(order))
        chosen = [by_seq[seq] for seq in order[begin:begin + page_rows]]
        more = begin + len(chosen) < len(order)
        page = {'events': chosen, 'hasMore': more, 'status': 'complete', 'fileEpoch': 'e1',
                'nextCursor': str(order[begin + len(chosen)]) if more else None}
        if rows_ahead:
            page['rowsAhead'] = more
        return page

    return read_page


class InterleavedSpan(unittest.TestCase):
    """J1: a message's own tool or reasoning row is not the end of its span."""

    def test_text_tool_text_straddling_a_page_is_read_whole(self):
        """The tool row is the last row of a page; the second text opens the next. Either hint."""
        rows = [_row(0, 'item:' + SESSION + '@before', 'before'),
                _row(1, KEY, 'First part.'),
                _tool(2, KEY, 'prt_tool1'),
                _row(3, KEY, 'Second part.'),
                _row(4, 'item:' + SESSION + '@after', 'after')]
        for hint_seq in (1, 3):
            with self.subTest(hint=hint_seq):
                reader = Paged(rows, page_rows=3)
                hint = item_keys.make_ref('opencode', [SID], hint_seq)
                item = read_item(KEY, reader.read_page, hint=hint)
                self.assertEqual([row['text'] for row in item['rows']], ['First part.', 'Second part.'])
                self.assertEqual(item['completeness'], 'full')
                self.assertEqual(item['availability'], 'full')
                self.assertEqual(span(KEY, 'opencode', [SID], reader.read_page, hint), (1, 3))

    def test_mn8_interleaved_variant_is_whole_never_a_short_full(self):
        """More than 100 rows: text parts separated by own tool rows and keyless reasoning, tapped at the end."""
        rows = [_row(0, 'item:' + SESSION + '@before', 'before')]
        texts = []
        seq = 1
        for n in range(40):
            text = 'part-%02d' % n
            rows.append(_row(seq, KEY, text))
            texts.append(text)
            seq += 1
            rows.append(_tool(seq, KEY, 'prt_%02d' % n))
            seq += 1
            rows.append(_thinking(seq))
            seq += 1
        rows.append(_row(seq, 'item:' + SESSION + '@after', 'after'))
        self.assertGreater(len(rows), 100)
        hint = item_keys.make_ref('opencode', [SID], seq - 1)
        item = read_item(KEY, Paged(rows, page_rows=30).read_page, hint=hint)
        got = [row['text'] for row in item['rows']]
        if item['completeness'] == 'full':
            self.assertEqual(item['availability'], 'full')
            self.assertEqual(got, texts)
        else:
            self.assertEqual(item['completeness']['status'], 'partial')
            self.assertTrue(item['completeness'].get('reason'))
            self.assertNotEqual(item['availability'], 'full')
        self.assertFalse(item['completeness'] == 'full' and got != texts)

    def test_claude_interleaved_message_straddling_a_page_is_read_whole(self):
        """Claude key, own toolu_ call, keyless thinking, no rowsAhead. The second text is on the next page."""
        rows = [_row(0, 'item:' + CLAUDE + '@msg_before', 'before'),
                _row(1, CLAUDE_KEY, 'First part.'),
                _tool(2, CLAUDE_KEY, 'toolu_1'),
                _thinking(3),
                _row(4, CLAUDE_KEY, 'Second part.'),
                _row(5, 'item:' + CLAUDE + '@msg_after', 'after')]
        read_page = _native_page(rows, 3, rows_ahead=False)
        hint = item_keys.make_ref('claude', ['session', 'scope'], 4)
        item = read_item(CLAUDE_KEY, read_page, hint=hint)
        self.assertEqual([row['text'] for row in item['rows']], ['First part.', 'Second part.'])
        self.assertEqual(item['completeness'], 'full')
        self.assertEqual(item['availability'], 'full')
        self.assertEqual(span(CLAUDE_KEY, 'claude', ['session', 'scope'], read_page), (1, 4))


class IndexingWait(unittest.TestCase):
    """J2: empty indexing or validating answers are asked again, with no count and no progress stop."""

    def _rows(self):
        return [_row(0, 'item:' + SESSION + '@before', 'before'), _row(1, KEY, 'the item'),
                _row(2, 'item:' + SESSION + '@after', 'after')]

    def _after_empties(self, count, status, progress=None):
        inner = Paged(self._rows(), page_rows=10)
        state = {'n': 0, 'progress': progress}

        def read_page(backend, address, start, cursor=None, file_epoch=None):
            state['n'] += 1
            if state['n'] <= count:
                page = {'events': [], 'status': status, 'hasMore': False, 'nextCursor': None, 'fileEpoch': 'e1'}
                if progress is not None:
                    page['sourceProgress'] = progress
                return page
            return inner.read_page(backend, address, start, cursor=cursor, file_epoch=file_epoch)

        return read_page, state

    def test_three_empty_indexing_answers_still_find_the_item(self):
        read_page, state = self._after_empties(3, 'indexing')
        item = read_item(KEY, read_page, hint=item_keys.make_ref('opencode', [SID], 1))
        self.assertEqual(item['text'], 'the item')
        self.assertEqual(item['completeness'], 'full')
        self.assertGreaterEqual(state['n'], 4)
        read_page, state = self._after_empties(3, 'indexing')
        self.assertEqual(span(KEY, 'opencode', [SID], read_page), (1, 1))
        self.assertGreaterEqual(state['n'], 4)

    def test_constant_source_progress_validating_is_waited_out(self):
        progress = {'indexedBytes': 4096, 'indexedRecords': 12, 'status': 'validating'}
        read_page, state = self._after_empties(5, 'validating', progress)
        item = read_item(KEY, read_page, hint=item_keys.make_ref('opencode', [SID], 1))
        self.assertEqual((item['text'], item['completeness'], item['availability']), ('the item', 'full', 'full'))
        self.assertGreaterEqual(state['n'], 6)
        self.assertIs(state['progress'], progress)
        read_page, _state = self._after_empties(5, 'validating', progress)
        self.assertEqual(span(KEY, 'opencode', [SID], read_page), (1, 1))

    def test_mid_walk_validating_does_not_end_the_span(self):
        """Page 1 holds the first part; the cursor read is an empty validating answer, then the rest."""
        rows = [_row(0, 'item:' + SESSION + '@before', 'before'),
                _row(1, KEY, 'First part.'),
                _tool(2, KEY, 'prt_tool1'),
                _row(3, KEY, 'Second part.'),
                _row(4, 'item:' + SESSION + '@after', 'after')]
        inner = Paged(rows, page_rows=3)
        progress = {'indexedBytes': 8192, 'indexedRecords': 20, 'status': 'validating'}
        held = {'done': False, 'cursors': []}

        def read_page(backend, address, start, cursor=None, file_epoch=None):
            if cursor and not held['done']:
                held['done'] = True
                held['cursors'].append(cursor)
                return {'status': 'validating', 'events': [], 'hasMore': False, 'nextCursor': None,
                        'deltaCursor': cursor, 'sourceProgress': progress, 'fileEpoch': 'e1'}
            if cursor:
                held['cursors'].append(cursor)
            return inner.read_page(backend, address, start, cursor=cursor, file_epoch=file_epoch)

        item = read_item(KEY, read_page, hint=item_keys.make_ref('opencode', [SID], 3))
        self.assertEqual([row['text'] for row in item['rows']], ['First part.', 'Second part.'])
        self.assertEqual(item['completeness'], 'full')
        self.assertEqual(item['availability'], 'full')
        self.assertEqual(held['cursors'][:2], [held['cursors'][0], held['cursors'][0]])
        self.assertEqual(span(KEY, 'opencode', [SID], read_page), (1, 3))


if __name__ == '__main__':
    unittest.main()
