"""Phase 4b: verified on-disk native ranges, attached generations and the O(1) invocation cache.

Every range read proves transcript_full.jsonl against the selected generation's source row
(committed offset, full-prefix and tail SHA-256, [dev, ino] identity); a changed byte anywhere
answers nothing and never falls back to stored native bodies. The entry shape, exact
generation:offset:end:line_sha cursor, epoch, receipt/payload and background-settlement facts are
preserved, and the newest model invocation is served from the source row's scalar cache.
"""
import hashlib
import json
from pathlib import Path

import pytest

from claude_headless import agy_context
from claude_headless.agy_context import (
    TAIL_WINDOW, Transcript, context_report, digest, invocation_scalar, latest_model_invocation,
    native_entries_range, native_rows_range)
from claude_headless.agy_delivery import Delivery
from claude_headless.store import Store
from test_agy_context import model_row, record_at, source_at


def append_rows(payload, rows):
    with Path(payload['transcriptPath']).open('ab') as file:
        for row in rows:
            file.write((json.dumps(row) + '\n').encode())


def write_rows(payload, rows):
    Path(payload['transcriptPath']).write_bytes(
        b''.join((json.dumps(row) + '\n').encode() for row in rows))


def big_rows(turns=80, pad=900):
    rows = [{'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
             'content': 'first input ' + 'u' * pad}]
    for index in range(1, turns):
        row = model_row(index)
        row['content'] = f'answer-{index} ' + 'p' * pad
        rows.append(row)
    return rows


def test_verified_range_matches_observed_entries_and_normalized_rows(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        payload = source_at(tmp_path, record, [model_row(1)])
        assert Transcript(store, record).observe(payload)['ok']
        source = store.agy_get('source', record['host_uuid'], 1)
        assert source['prefix_sha256'] == hashlib.sha256(
            Path(payload['transcriptPath']).read_bytes()).hexdigest()

        entries = native_entries_range(store, record)
        stored = sorted((entry for entry in store.agy_records('native', record['host_uuid'])
                         if entry['generation'] == 1),
                        key=lambda entry: entry['normalized']['step_index'])
        assert [entry['normalized'] for entry in entries] == [
            entry['normalized'] for entry in stored]
        assert [entry['status'] for entry in entries] == [entry['status'] for entry in stored]
        assert [entry['context_epoch'] for entry in entries] == [
            entry['context_epoch'] for entry in stored]
        assert [entry['offset'] for entry in entries] == [entry['offset'] for entry in stored]
        assert [entry['end'] for entry in entries] == [entry['end'] for entry in stored]

        lines = Path(payload['transcriptPath']).read_bytes().splitlines(keepends=True)
        start = len(lines[0])
        assert entries[1]['normalized']['cursor'] == (
            f"1:{start}:{start + len(lines[1])}:{digest(lines[1])}")
        assert entries[0]['arrival_at'] == source['observed_at']
        assert native_rows_range(store, record, start_step=1) == [
            entry['normalized'] for entry in entries if entry['normalized']['step_index'] >= 1]
    finally:
        store.db.close()


def test_range_preserves_receipt_payload_tool_and_checkpoint_epochs(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        rows = [{'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
                 'content': 'first'},
                {'step_index': 1, 'status': 'DONE', 'type': 'PLANNER_RESPONSE', 'source': 'MODEL',
                 'model': 'gemini-4-neon-xhigh', 'input_tokens': 10, 'cache_read_tokens': 2,
                 'output_tokens': 3, 'tool_calls': [{'name': 'read', 'args': {'x': 1}}],
                 'message_uuid': 'receipt-1'},
                {'step_index': 2, 'status': 'DONE', 'type': 'CHECKPOINT', 'source': 'SYSTEM',
                 'content': 'summary'},
                {'step_index': 3, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
                 'content': '<USER_REQUEST>\nnext\n</USER_REQUEST>',
                 'payload_texts': ['next'], 'echo': {'rpc_id': 'rpc-1'}},
                model_row(4, input_tokens=40)]
        payload = source_at(tmp_path, record, rows)
        assert Transcript(store, record).observe(payload)['ok']
        entries = native_entries_range(store, record)
        assert [entry['context_epoch'] for entry in entries] == [0, 0, 1, 1, 1]
        assert entries[1]['normalized']['receipt_ids'] == ['receipt-1']
        assert entries[1]['normalized']['tool_names'] == ['read']
        assert entries[3]['normalized']['payload_texts'] == ['next']
        assert entries[3]['normalized']['receipt_ids'] == ['rpc-1']
        assert entries[4]['input_tokens'] == 40
    finally:
        store.db.close()


def test_range_fails_closed_when_full_prefix_changes_outside_tail(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        payload = source_at(tmp_path, record, big_rows())
        source = Transcript(store, record).observe(payload)
        assert source['ok'] and source['offset'] > TAIL_WINDOW
        assert isinstance(source['prefix_sha256'], str) and len(source['prefix_sha256']) == 64
        path = Path(payload['transcriptPath'])
        raw = bytearray(path.read_bytes())
        raw[2] = ord('X') if raw[2] != ord('X') else ord('Y')
        path.write_bytes(bytes(raw))
        assert native_entries_range(store, record) == []
        assert native_rows_range(store, record) == []
        # The stored native bodies still exist; the range never substitutes them.
        assert store.agy_records('native', record['host_uuid'])
    finally:
        store.db.close()


@pytest.mark.parametrize('fault', ['tail', 'replacement'])
def test_range_fails_closed_on_tail_or_file_identity_mismatch(tmp_path, fault):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        payload = source_at(tmp_path, record, big_rows())
        assert Transcript(store, record).observe(payload)['ok']
        path = Path(payload['transcriptPath'])
        if fault == 'tail':
            raw = bytearray(path.read_bytes())
            raw[-10] = ord('Z') if raw[-10] != ord('Z') else ord('Y')
            path.write_bytes(bytes(raw))
        else:
            replacement = path.with_suffix('.replacement')
            replacement.write_bytes(path.read_bytes())
            replacement.replace(path)
        assert native_entries_range(store, record) == []
        assert native_rows_range(store, record) == []
    finally:
        store.db.close()


def test_range_without_a_verified_source_never_reads_stored_native_bodies(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        normalized = {'cursor': f"1:0:10:{digest(b'row')}", 'step_index': 0,
                      'type': 'PLANNER_RESPONSE', 'source': 'MODEL', 'status': 'DONE',
                      'content_texts': ['stored body'], 'model': 'gemini-4-neon-xhigh'}
        store.agy_put('native', record['host_uuid'], {
            'generation': 1, 'native_session_id': record['native_session_id'],
            'status': 'DONE', 'normalized': normalized}, normalized['cursor'])
        assert native_entries_range(store, record) == []
    finally:
        store.db.close()


def test_attached_prior_generations_keep_generation_and_range_filters(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        rows = [{'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
                 'content': 'one'}, model_row(1),
                {'step_index': 2, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
                 'content': 'two'}, model_row(3)]
        payload = source_at(tmp_path, record, rows)
        source1 = Transcript(store, record).observe(payload)
        assert source1['ok'] and source1['last_step'] == 3

        record2 = {**record, 'generation': 2}
        store.agy_put('execution', record['host_uuid'], record2)
        store.agy_put('source', record['host_uuid'], {
            **source1, 'generation': 2, 'reconciled': False,
            'capture_base_offset': source1['offset'],
            'attached_from_generation': 1,
            'attached_prior_offset': source1['offset'],
            'attached_prior_last_step': source1['last_step']}, 2)
        write_rows(payload, rows + [
            {'step_index': 4, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
             'content': 'three'}, model_row(5)])
        attached = {**payload, 'conversationId': record['native_session_id']}
        source2 = Transcript(store, record2).observe(attached)
        assert source2['ok'] and source2['last_step'] == 5

        all_entries = native_entries_range(store, record2, include_prior_generations=True,
                                           attach_prior_last_step=source1['last_step'])
        assert [entry['generation'] for entry in all_entries] == [1, 1, 1, 1, 2, 2]
        assert [entry['normalized']['step_index'] for entry in all_entries] == list(range(6))
        assert native_rows_range(store, record2) == [
            entry['normalized'] for entry in all_entries if entry['generation'] == 2]
        assert [row['step_index'] for row in native_rows_range(
            store, record2, start_step=2, end_step=4,
            include_prior_generations=True, attach_prior_last_step=3)] == [2, 3, 4]
    finally:
        store.db.close()


def test_range_snapshot_is_reused_and_invalidated_by_actual_file_change(tmp_path, monkeypatch):
    from adapters import agy_transcript

    calls = []
    original = agy_transcript.read_transcript

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(agy_transcript, 'read_transcript', counted)
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        payload = source_at(tmp_path, record, big_rows(10))
        assert Transcript(store, record).observe(payload)['ok']
        calls.clear()
        assert len(native_entries_range(store, record)) == 10
        assert len(native_entries_range(store, record)) == 10
        assert len(calls) == 1

        append_rows(payload, [model_row(10)])
        assert len(native_entries_range(store, record)) == 10  # still the committed prefix
        assert len(calls) == 2
        assert Transcript(store, record).observe(payload)['last_step'] == 10
        assert len(native_entries_range(store, record)) == 11
        assert len(calls) == 3

        path = Path(payload['transcriptPath'])
        raw = bytearray(path.read_bytes())
        path.write_bytes(bytes(raw[:2] + b'X' + raw[2:]))  # one insertion before the tail
        assert native_entries_range(store, record) == []
        assert native_entries_range(store, record) == []
        assert len(calls) == 5
    finally:
        store.db.close()


def test_observe_full_prefix_rewrite_with_append_fails_closed(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        payload = source_at(tmp_path, record, big_rows())
        source = Transcript(store, record).observe(payload)
        assert source['ok'] and source['offset'] > TAIL_WINDOW
        before_native = len(store.agy_records('native', record['host_uuid']))
        assert latest_model_invocation(store, record['host_uuid'], 1)['normalized'][
            'step_index'] == 79

        path = Path(payload['transcriptPath'])
        raw = bytearray(path.read_bytes())
        raw[0] = ord('[') if raw[0] != ord('[') else ord('{')  # same length, outside every tail window
        path.write_bytes(bytes(raw) + (json.dumps(model_row(80, input_tokens=777)) + '\n').encode())
        lost = Transcript(store, record).observe(payload)
        assert lost['continuity_lost'] is True and lost['ok'] is False
        assert lost['prefix_ok'] is False
        assert latest_model_invocation(store, record['host_uuid'], 1)['normalized'][
            'step_index'] == 79
        assert len(store.agy_records('native', record['host_uuid'])) == before_native
    finally:
        store.db.close()


def test_legacy_source_without_prefix_sha_is_proved_through_its_capture_chain(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        payload = source_at(tmp_path, record, big_rows())
        source = Transcript(store, record).observe(payload)
        assert source['ok'] and source['offset'] > TAIL_WINDOW
        legacy = {key: value for key, value in store.agy_get(
            'source', record['host_uuid'], 1).items() if key != 'prefix_sha256'}
        store.agy_put('source', record['host_uuid'], legacy, 1)
        assert len(native_entries_range(store, record)) == 80

        capture = Path(source['capture_path'])
        raw = bytearray(capture.read_bytes())
        raw[2] = ord('X') if raw[2] != ord('X') else ord('Y')
        capture.write_bytes(bytes(raw))
        assert native_entries_range(store, record) == []
    finally:
        store.db.close()


def test_latest_model_invocation_is_an_o1_scalar_cache(tmp_path, monkeypatch):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        payload = source_at(tmp_path, record, [model_row(1, tool_calls=[
            {'name': 'read', 'args': {'secret': 'not kept'}}])])
        assert Transcript(store, record).observe(payload)['ok']
        source = store.agy_get('source', record['host_uuid'], 1)
        cached = source['last_model_invocation_json']
        assert isinstance(cached, dict)
        assert cached['normalized']['content_texts'] == []
        assert 'tool_names' not in cached['normalized']
        assert 'tool_calls' not in cached['normalized']
        assert cached['normalized']['step_index'] == 1
        assert cached['input_tokens'] == 100 and cached['cache_read_tokens'] == 20
        assert invocation_scalar(cached) == cached

        monkeypatch.setattr(agy_context, 'native_entries_range',
                            lambda *args, **kwargs: pytest.fail('latest scanned a range'))
        monkeypatch.setattr(Transcript, 'rows',
                            lambda *args, **kwargs: pytest.fail('latest scanned rows'))
        assert latest_model_invocation(store, record['host_uuid'], 1)['normalized'][
            'step_index'] == 1
        report = context_report(store, record, Delivery(store, record))
        assert report['ok'] and report['occupancy'] == 120
        assert report['invocation']['content_texts'] == []

        append_rows(payload, [model_row(2, input_tokens=200, cache_read_tokens=30)])
        assert Transcript(store, record).observe(payload)['ok']
        assert latest_model_invocation(store, record['host_uuid'], 1)['input_tokens'] == 200
        append_rows(payload, [model_row(3, status='ERROR', input_tokens=999)])
        assert Transcript(store, record).observe(payload)['ok']
        assert latest_model_invocation(store, record['host_uuid'], 1)['input_tokens'] == 200
    finally:
        store.db.close()


def test_adapter_is_preloaded_and_range_uses_the_held_module(tmp_path, monkeypatch):
    """The Reader's no-disk-import forks must never need a lazy adapter import during a range read."""
    import sys

    from adapters import agy_transcript as shared

    assert agy_context._agy_transcript is shared
    assert callable(agy_context._agy_transcript.read_transcript)
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        payload = source_at(tmp_path, record, big_rows(10))
        assert Transcript(store, record).observe(payload)['ok']

        class NoDiskImport:
            def find_spec(self, fullname, path=None, target=None):
                if fullname == 'adapters' or fullname.startswith('adapters.'):
                    raise ImportError('Reader blocks disk imports')
                return None

        monkeypatch.delitem(sys.modules, 'adapters.agy_transcript', raising=False)
        monkeypatch.delitem(sys.modules, 'adapters', raising=False)
        monkeypatch.setattr(sys, 'meta_path', [NoDiskImport(), *sys.meta_path])
        assert len(native_entries_range(store, record)) == 10
    finally:
        store.db.close()
