"""Startup skips finished records exactly as it skips tombstones; synthetic stores and inert transports only."""
import json
import shutil
import uuid

import pytest

from claude_headless.host import Host
from claude_headless import adoption
from test_claude_forget import ended
from test_claude_headless_host import close, host_at

DEAD = {'pid': 2 ** 30 + 7, 'start_ticks': '1', 'boot_id': 'not-this-boot'}  # no such PID: witness() is None


def snapshot(store):
    """Every table but meta and the Catalog's own attach bookkeeping (catalog_meta: its clock anchor moves at every
    attach), order-free: what a walk could have written. A card's record_rowid and version are left out as a record's
    own rowid is (SELECT * omits it): a record rewritten unchanged takes a new rowid, its card follows it, and a
    finished record's card is written again with the next version ([ap:BQKQDF] 95, 97(1)); its contents still count."""
    tables = [r[0] for r in store.db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT IN ('meta','sqlite_sequence','catalog_meta')")]

    def columns(table):
        return ', '.join(r[1] for r in store.db.execute(f'PRAGMA table_info({table})')
                         if not (table == 'cards' and r[1] in ('record_rowid', 'version')))
    return {t: sorted(repr(tuple(row)) for row in store.db.execute(f'SELECT {columns(t)} FROM {t}')) for t in tables}


def finished_shapes(host):
    """One finished record of each shape startup meets, already walked once (steady state)."""
    sids = {}
    sids['plain'] = ended(host)['native_uuid']
    gone = ended(host)['native_uuid']
    shutil.rmtree(host.root / gone)  # its first walk marks it session_directory_missing
    sids['folder_missing'] = gone
    sids['manager'] = ended(host, role='Manager', initialized=True, pid=DEAD['pid'], process_witness=DEAD)['native_uuid']
    sids['launch_failed'] = ended(host, state='launch_failed', initialized=False)['native_uuid']
    sids['channels'] = ended(host, channels=adoption.PROTOCOL, initialized=True, pid=DEAD['pid'],
                             process_witness=DEAD)['native_uuid']
    settled = ended(host, initialized=True, pid=DEAD['pid'], process_witness=DEAD)['native_uuid']
    host.store.put('recoveries', settled, {'recovery_id': 'r1', 'status': 'completed'}, 'r1')
    host.store.put('receipts', settled, {'message_uuid': 'm1', 'completed': True, 'generation': 1}, 'm1')
    host.store.put('receipts', settled, {'message_uuid': 'm2', 'completed': False, 'generation': 1,
                                         'released_by_operator': {'disposition': 'fixture'}}, 'm2')
    sids['settled_inputs'] = settled
    streamed = ended(host)['native_uuid']
    (host.root / streamed / 'g000001' / 'stdout.bin').write_bytes(b'12345')
    host.store.advance_stream(streamed, 1, 'stdout', 5)
    sids['streamed'] = streamed
    sids['halt_closed'] = ended(host, quota_halt={'generation': 1, 'status': 'closed'})['native_uuid']
    sids['halt_older_generation'] = ended(host, quota_halt={'generation': 0, 'status': 'halted'})['native_uuid']
    for sid in sids.values():
        host.reconstruct(host.store.get('sessions', sid))
    return sids


def test_full_walk_leaves_every_finished_shape_unchanged_and_startup_skips_them(tmp_path, monkeypatch):
    from claude_headless import host as host_module
    host = host_at(tmp_path)
    try:
        sids = finished_shapes(host)
        assert host.store.get('sessions', sids['folder_missing'])['session_directory_missing'] is True
        before = snapshot(host.store)
        assert host.unsettled_at_start() == set()  # no event watermark or open recovery remains to require a walk
        unsettled = host.unsettled_at_start()
        for name, sid in sids.items():
            record = host.store.get('sessions', sid)
            assert host.finished_at_start(record, unsettled), name
            host.reconstruct(record)  # today's whole walk, once more
        assert snapshot(host.store) == before  # nothing written: no event, incident, recovery, receipt or record change
        texts = {sid: text for sid, text in host.store.db.execute('SELECT sid, record FROM sessions')}
        close(host)
        monkeypatch.setattr(host_module, 'START_BY_INDEX', False)  # the whole walk judges every one, and skips each
        host = host_at(tmp_path)
        assert host.startup['reconstructed'] == 0
        assert host.startup['finished_skipped'] == len(sids)
        assert host.startup['stream_ends_seeded'] == 0
        assert snapshot(host.store) == before
        assert {sid: text for sid, text in host.store.db.execute('SELECT sid, record FROM sessions')} == texts
        close(host)
        monkeypatch.setattr(host_module, 'START_BY_INDEX', True)  # cleanup may examine ended records without reconstruction
        host = host_at(tmp_path)
        assert (host.startup['walk'], host.startup['reconstructed']) == ('index', 0)
        assert snapshot(host.store) == before
        assert {sid: text for sid, text in host.store.db.execute('SELECT sid, record FROM sessions')} == texts
    finally:
        close(host)


def test_startup_walks_every_unsettled_record_and_skips_only_finished_ones(tmp_path, monkeypatch):
    host = host_at(tmp_path)
    try:
        finished = finished_shapes(host)
        open_recovery = ended(host)['native_uuid']
        host.store.put('recoveries', open_recovery, {'recovery_id': 'r9', 'status': 'scheduled'}, 'r9')
        open_input = ended(host)['native_uuid']
        host.store.put('receipts', open_input, {'message_uuid': 'm9', 'completed': False, 'generation': 1}, 'm9')
        unmarked = ended(host)['native_uuid']
        shutil.rmtree(host.root / unmarked)
        walked = {
            'live_owner': ended(host, owner='host', state='ready', pid=DEAD['pid'], process_witness=DEAD),
            'pending_input': ended(host, pending_message_uuids=['m1']),
            'pending_recovery': ended(host, pending_recovery='r1'),
            'wake_marker': ended(host, native_wake_pending=True),
            'background_marker': ended(host, background_tasks={'t': {}}),
            'protocol_attention': ended(host, protocol_attention=True),
            'launch_failed_with_process': ended(host, state='launch_failed', pid=DEAD['pid'], process_witness=DEAD),
            'halt_open': ended(host, quota_halt={'generation': 1, 'status': 'halted'}),
            'turn_open': ended(host, primary_turn_open=True),
            'auth_hint': ended(host, annual_auth_candidate={'generation': 1}),
            'failed_before': ended(host, reconstruction_error='KeyError'),
        }
        walked = {name: record['native_uuid'] for name, record in walked.items()}
        # Line E ([ap:BQKQDF] 90(1)): a receipt outside its record's pending list gates no input, so it owes no walk.
        walked.update(open_recovery=open_recovery)
        finished['open_input'] = open_input
        close(host)
        calls = []
        original = Host.reconstruct
        def spy(self, record):
            calls.append(record['native_uuid'])
            return original(self, record)
        monkeypatch.setattr(Host, 'reconstruct', spy)
        host = host_at(tmp_path)
        # By index: reconstruction still touches only unsettled cards and what the agenda names.
        # Ended-generation cleanup can also examine finished records without reconstructing them.
        assert sorted(calls) == sorted(walked.values())
        assert (host.startup['walk'], host.startup['reconstructed']) == ('index', len(walked))
        # 90(2): no stat per settled record at start (B7), so a folder removed under a settled record is marked at its
        # next walk or write, not at this start.
        assert 'session_directory_missing' not in host.store.get('sessions', unmarked)
        close(host)
        calls.clear()
        from claude_headless import host as host_module
        monkeypatch.setattr(host_module, 'START_BY_INDEX', False)  # its next walk: the whole one judges and marks it
        host = host_at(tmp_path)
        assert unmarked in calls and not set(calls) & set(finished.values())
        assert host.store.get('sessions', unmarked)['session_directory_missing'] is True
        close(host)
        calls.clear()
        monkeypatch.setattr(host_module, 'START_BY_INDEX', True)
        host = host_at(tmp_path)
        assert unmarked not in calls  # marked by its walk, finished from then on
        assert not set(calls) & set(finished.values())
    finally:
        close(host)


def test_an_older_writer_walks_every_record_and_a_strange_record_still_starts(tmp_path, monkeypatch):
    host = host_at(tmp_path)
    try:
        sids = finished_shapes(host)
        strange = ended(host)['native_uuid']
        record = host.store.get('sessions', strange)
        # The current skip rule is about unsettled work, not the type of an otherwise finished generation.
        # A retained open recovery makes this malformed external row owe reconstruction.
        host.store.put('recoveries', strange, {'recovery_id': 'external-recovery', 'status': 'scheduled'},
                       'external-recovery')
        record['generation'] = [1]  # unhashable: the rule cannot judge it, reconstruction marks it
        # Corrupt external-writer bytes must bypass the current typed writer and its retirement hooks.
        host.store.db.execute('INSERT OR REPLACE INTO sessions(sid,record) VALUES (?,?)',
                              (strange, json.dumps(record)))
        host.store.db.commit()
        close(host)
        # The event watermark was deleted with events. Exercise the retained whole-walk switch instead.
        from claude_headless import host as host_module
        monkeypatch.setattr(host_module, 'START_BY_INDEX', False)
        host = host_at(tmp_path)
        assert host.startup['walk'] == 'whole'
        assert host.startup['finished_skipped'] == len(sids)
        assert host.startup['reconstructed'] == 1
        assert host.store.get('sessions', strange)['reconstruction_error'] == 'TypeError'
        close(host)
        monkeypatch.setattr(host_module, 'START_BY_INDEX', True)
        host = host_at(tmp_path)
        assert host.startup['finished_skipped'] == 0  # by index: the settled cards are not even read
        assert host.startup['reconstructed'] == 1  # the strange record, walked (and marked) again
    finally:
        close(host)
