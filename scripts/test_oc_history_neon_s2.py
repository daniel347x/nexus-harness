"""P4 rev 2.7 §6.2 S2: Neon trim adapter, 3-part full original from export_original, eligibility, forget and paged reinstate."""
import asyncio
import copy
import hashlib
import io
import json
from pathlib import Path
import tarfile
import time
from types import SimpleNamespace
import uuid

import pytest

import history_trim as t
import oc_history as h
from claude_headless import agy_reads
from claude_headless.antigravity import Runtime
from claude_headless.store import Store
from test_agy_feed import execution
from test_agy_manager import _native
from test_agy_runtime import publish_cards
from test_oc_history import FakeSources, FakeTelemetry, isolated_settings, root_note, trim_rows  # noqa: F401

MS = int(time.time() * 1000)
OLD_SEC = (MS - 10 * 86400000) / 1000.0
RECENT_SEC = (MS - 1 * 86400000) / 1000.0
MIB2 = 2 * 1024 * 1024


def seed_mark_store(when=0.0):
    """This test's own migrated engine mark store (W5-A): the stars, keeps and notes these
    readers now answer from. Fixture admission records migrated_at through the engine's own
    test hook; production still admits only the one-time import."""
    from engine.mark import MarkStore, schema
    from engine.store import Store
    with Store.open() as store:
        schema.ensure(store)
        return MarkStore(store, clock=lambda: when).mark_migrated_for_test(ts=when)


def closed_proof(record):
    """Stamp owner absence proof so card_writer.neon_card produces closed-with-proof card/1."""
    witness = {'pid': 999999, 'start_ticks': 12345, 'boot_id': 'boot-1'}
    record.update(
        owner='gone',
        state='closed',
        own_turn='idle',
        fully_idle=True,
        wake_pending=False,
        pending_inputs=[],
        active_response=None,
        tasks={'coverage': 'complete', 'items': []},
        process_witness=witness,
        owner_evidence={
            'process_witness': witness,
            'generation': record['generation'],
            'run_dir': record['run_dir'],
            'process_checked': True,
            'process_absent': True,
            'lock_held': False,
        },
        close={'state': 'closed', 'generation': record['generation'], 'finished_by': 'reply', 'closed_at': OLD_SEC},
    )


class NeonHostFixture:
    """Fixture host double backed by a real Store + agy_reads, with N1.2/N1.3 forget and paged reinstate doubles."""

    def __init__(self, tmp_path, *, program='[ap:ABC123]', role='worker', with_native_id=True,
                 closed=True, close_state='closed', with_card1=True,
                 implemented=('forget', 'reinstate', 'forget_neon'),
                 antigravity_operations=('select', 'changes', 'card', 'events', 'inputs', 'receipt', 'export_original')):
        self.tmp = tmp_path
        self.state_root = tmp_path / 'host-state'
        self.native_root = tmp_path / 'antigravity-cli'
        self.store = Store(self.state_root)
        self.runtime = Runtime(SimpleNamespace(store=self.store))
        self.implemented = list(implemented)
        self.antigravity_operations = list(antigravity_operations)
        self.with_card1 = with_card1
        self.host_uuid = str(uuid.uuid4())
        self.eid = 'agy-' + self.host_uuid
        self.native_id = str(uuid.uuid4()) if with_native_id else None
        self.exec_root = self.state_root / 'antigravity' / self.host_uuid
        self.gen1 = self.exec_root / 'generation-1'
        self.gen2 = self.exec_root / 'generation-2'
        self.workspace = self.exec_root / 'workspace'
        for folder in (self.gen1, self.gen2, self.workspace):
            folder.mkdir(parents=True, exist_ok=True)
        (self.gen1 / 'hooks.bin').write_bytes(b'{"event":"SessionStart","gen":1}\n')
        (self.gen2 / 'system-prompt.txt').write_text('neon full prompt', encoding='utf-8')
        (self.workspace / 'note.txt').write_text('workspace evidence', encoding='utf-8')
        if self.native_id:
            conv = self.native_root / 'conversations'
            brain = self.native_root / 'brain' / self.native_id / '.system_generated' / 'logs'
            conv.mkdir(parents=True, exist_ok=True)
            brain.mkdir(parents=True, exist_ok=True)
            (conv / f'{self.native_id}.db').write_bytes(b'SQLite-fixture-main-bytes')
            (conv / f'{self.native_id}.db-wal').write_bytes(b'wal-bytes')
            (conv / f'{self.native_id}.db-shm').write_bytes(b'shm-bytes')
            (brain / 'transcript_full.jsonl').write_text('{"step":0}\n', encoding='utf-8')
            (self.native_root / 'brain' / self.native_id / 'meta.json').write_text('{"ok":true}\n', encoding='utf-8')

        self.record = execution(
            host_uuid=self.host_uuid,
            execution_id=self.eid,
            role=role,
            generation=2,
            native_session_id=self.native_id,
            program=program,
            socket='[ap:SOCK01]',
            run_dir=str(self.gen2),
            cwd=str(self.workspace),
            system_prompt='the whole prompt for neon',
            first_launched_at=OLD_SEC - 600,
            last_input_at=OLD_SEC,
            recency=OLD_SEC,
            labels={'title': 'Neon fixture seat'},
        )
        if closed:
            closed_proof(self.record)
            self.record['close']['state'] = close_state
        self.store.agy_put('execution', self.host_uuid, self.record)
        self.store.agy_put('source', self.host_uuid, {'offset': 10, 'reconciled': True, 'prefix_ok': True}, '1')
        self.store.agy_put('source', self.host_uuid, {'offset': 20, 'reconciled': True, 'prefix_ok': True}, '2')
        self.store.agy_put('receipt', self.host_uuid, {
            'message_uuid': str(uuid.uuid4()), 'generation': 1, 'consumed': True,
            'consumption_step': 0, 'accepted_at': OLD_SEC - 300, 'completed': True,
            'original': 'hello neon', 'submitted': 'hello neon',
        }, 'rcpt-1')
        self.store.agy_put('hook', self.host_uuid, {'callback_id': 'cb-1', 'generation': 1, 'state': 'emitted'}, 'cb-1')
        self.store.agy_put('result', self.host_uuid, {'result_id': 'res-1', 'state': 'delivered'}, 'res-1')
        self.store.agy_put('batch', self.host_uuid, {'batch_id': 'b-1', 'results': ['res-1']}, 'b-1')
        _native(self.store, self.record, 0, '<USER_REQUEST>\nKeep these exact neon words.\n</USER_REQUEST>',
                generation=1, kind='USER_INPUT', source='USER_EXPLICIT')
        _native(self.store, self.record, 1, 'A Neon answer.', generation=1)
        self.store.agy_event(self.host_uuid, 1, 'native_hook', {'event': 'SessionStart', 'offset': 0, 'bytes': 33})
        self.store.agy_event(self.host_uuid, 2, 'acp_frame', {'kind': 'done', 'generation': 2})
        self.publish()

        self.calls = []
        self.forget_calls = []
        self.reinstate_calls = []
        self.forgotten_map = {}   # eid -> {'at': int, 'decider': ..., 'pending': bool}
        self.reinstated_records = []
        self.reinstated_events = []
        self.reinstated_commit = None
        self.export_cut_bumps = 0
        self.reinstate_resumable = None
        self.restart_before_page = None
        self.page_reply_override = None
        self._reinstate_part_pages = {'records': 0, 'events': 0}

    def publish(self, updated_at=None):
        publish_cards(self.runtime)
        stamp = OLD_SEC if updated_at is None else updated_at
        self.store.db.execute('UPDATE agy_versions SET updated_at=? WHERE host_uuid=?', (stamp, self.host_uuid))
        self.store.db.commit()

    def _overlay_card(self, card):
        if not isinstance(card, dict):
            return card
        out = copy.deepcopy(card)
        if not self.with_card1:
            out.pop('card1', None)
        eid = out.get('execution_id') or out.get('id')
        if eid in self.forgotten_map:
            tomb = copy.deepcopy(self.forgotten_map[eid])
            out['forgotten'] = tomb
            if isinstance(out.get('card1'), dict):
                out['card1']['forgotten'] = {'at': tomb['at'], 'decider': tomb['decider']}
        return out

    def call(self, method, wait=False, **params):
        self.calls.append((method, copy.deepcopy(params), wait))
        if method == 'health':
            return {
                'implemented': list(self.implemented),
                'antigravity_interface': True,
                'antigravity_operations': list(self.antigravity_operations),
                'state_root': str(self.state_root),
            }
        if method == 'forget':
            ids = list(params.get('execution_ids') or [])
            self.forget_calls.append(ids)
            accepted = []
            for eid in ids:
                if eid == self.eid:
                    self.forgotten_map[eid] = {
                        'at': MS,
                        'decider': {'kind': 'history', 'ref': 'trim', 'attested': False},
                        'pending': True,
                    }
                    accepted.append(eid)
            return {'accepted': accepted, 'skipped': [], 'job': 'job-neon-1'}
        if method == 'reinstate':
            self.reinstate_calls.append(copy.deepcopy(params))
            eid = params['execution_id']
            tomb = self.forgotten_map.get(eid)
            if tomb is None:
                return {'reinstated': False, 'from': 'live'}
            if tomb.get('pending'):
                raise ValueError('forget is still pending')
            if 'part' in params:
                part = params['part']
                if part not in ('records', 'events'):
                    raise ValueError('bad reinstate part')
                self._reinstate_part_pages[part] += 1
                if self.restart_before_page == (part, self._reinstate_part_pages[part]):
                    # Simulate a host restart + startup deleter clearing earlier staged pages and reinstating mark.
                    self.restart_before_page = None
                    self.reinstated_records.clear()
                    self.reinstated_events.clear()
                    tomb.pop('reinstating', None)
                if part == 'records':
                    self.reinstated_records.extend(copy.deepcopy(params['rows']))
                else:
                    self.reinstated_events.extend(copy.deepcopy(params['rows']))
                tomb['reinstating'] = True
                if self.page_reply_override is not None:
                    return copy.deepcopy(self.page_reply_override)
                return {
                    'reinstated': False,
                    'reinstating': True,
                    'from': 'tombstone',
                    'part': part,
                    'rows': len(params['rows']),
                    'restored': {
                        'records': len(self.reinstated_records),
                        'events': len(self.reinstated_events),
                    },
                }
            if 'commit' in params:
                self.reinstated_commit = copy.deepcopy(params['commit']['record'])
                self.forgotten_map.pop(eid, None)
                ans = {
                    'reinstated': True,
                    'from': 'tombstone',
                    'run_dir': self.reinstated_commit.get('run_dir'),
                    'native_session_id': self.reinstated_commit.get('native_session_id'),
                }
                if self.reinstate_resumable is not None:
                    ans['resumable'] = self.reinstate_resumable
                return ans
            raise ValueError('bad reinstate payload')
        assert method == 'antigravity', method
        op = params.pop('operation')
        if op == 'export_original':
            if 'export_original' not in self.antigravity_operations:
                raise ValueError('unsupported operation export_original')
            eid = params['execution_id']
            if eid in self.forgotten_map:
                tomb_rec = copy.deepcopy(self.record)
                tomb_rec['forgotten'] = copy.deepcopy(self.forgotten_map[eid])
                return {'execution_id': eid, 'part': params['part'], 'rows': [], 'has_more': False,
                        'next_after': None, 'cut': {'records_version': 999, 'events_through': 0},
                        **({'record': tomb_rec} if params.get('after') is None and params['part'] == 'records' else {})}
            if self.export_cut_bumps > 0 and params.get('after') is not None:
                self.export_cut_bumps -= 1
                self.store.agy_put('hook', self.host_uuid,
                                   {'callback_id': 'cb-bump', 'generation': 2, 'bump': self.export_cut_bumps}, 'cb-bump')
            return agy_reads.answer(self.store.db, 'export_original', **params)
        if op == 'card':
            ans = agy_reads.answer(self.store.db, 'card', **params)
            if ans is None:
                return None
            ans = copy.deepcopy(ans)
            if isinstance(ans.get('card'), dict):
                ans['card'] = self._overlay_card(ans['card'])
            return ans
        if op in ('select', 'changes'):
            ans = agy_reads.answer(self.store.db, op, **params)
            ans = copy.deepcopy(ans)
            ans['rows'] = [self._overlay_card(row) for row in ans['rows']]
            return ans
        return agy_reads.answer(self.store.db, op, **params)

    def close(self):
        self.store.db.close()


class NeonSources(FakeSources):
    def __init__(self, tmp_path, neon_host):
        super().__init__(tmp_path / 'projects')
        self.antigravity_root = neon_host.native_root
        self.neon = neon_host
        self._host = neon_host

    def antigravity_list(self, role=None):
        return h.Sources.antigravity_list(self, role=role)

    def antigravity_select(self, by, value):
        return h.Sources.antigravity_select(self, by, value)


class FakeWF:
    def __init__(self, notes):
        self.notes = dict(notes)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def read_note(self, handle):
        core = h._core(handle) or handle
        return self.notes[core]


def archive_neon(tmp_path, neon_host, *, sealed=True):
    seed_mark_store()
    settings = h.oc_history_settings.load()
    sources = NeonSources(tmp_path, neon_host)
    con = h.open_archive(settings.archive_path)
    res = h.archive(con, h.Selection(all=True), sources=sources, telemetry=FakeTelemetry(), settings=settings)
    assert res['written'] == ['antigravity:' + neon_host.eid] and not res['failures']
    exp = h.export_archive(con, settings)
    assert exp['exported'] and not exp['failures']
    pins = h.SessionPins()
    if sealed:
        h.oc_seal_ledger.append('ABC123', MS - 10 * 86400000, '[ap:SEALED]', 'oc_seal')
    wf_notes = {
        'ABC123': ('[ap:ABC123] PROGRAM: Neon fixture', root_note('[ap:SEALED]' if sealed else None)),
        'SEALED': ('[ap:SEALED] SEAL', '```yaml\nprogram_seal:\n  state: sealed\n```\n'),
    }
    return con, settings, sources, pins, lambda: FakeWF(wf_notes)


def test_neon_original_holds_three_parts_from_export_original_and_reads_back(tmp_path):
    neon = NeonHostFixture(tmp_path)
    con, settings, sources, pins, wf = archive_neon(tmp_path, neon)
    try:
        key = 'antigravity:' + neon.eid
        row = dict(con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone())
        written = t._write_originals(con, settings, row, [key], sources=sources, host=neon, state_root=str(neon.state_root))
        assert len(written) == 1 and written[0]['key'] == key
        path = Path(written[0]['path'])
        assert path.name == f'antigravity-{neon.eid}.tar.gz'

        parsed = h.read_original(path)
        assert parsed['manifest']['backend'] == 'antigravity'
        assert parsed['manifest']['key'] == key
        assert parsed['run_folder'] is True

        # Part 3: exact agy_records and agy_events from export_original, zero derived rows
        expected_records = [{'kind': k, 'record_key': rk, 'body': json.loads(b)} for k, rk, b in neon.store.db.execute(
            'SELECT kind, record_key, body FROM agy_records WHERE host_uuid=? ORDER BY kind, record_key', (neon.host_uuid,))]
        expected_events = [{'seq': s, 'generation': g, 'time': t, 'kind': k, 'body': json.loads(b)}
                           for s, g, t, k, b in neon.store.db.execute(
                               'SELECT seq, generation, time, kind, body FROM agy_events WHERE host_uuid=? ORDER BY seq',
                               (neon.host_uuid,))]
        assert parsed['records'] == expected_records
        assert parsed['events'] == expected_events
        assert parsed['record']['system_prompt'] == 'the whole prompt for neon'

        # Part 1: execution root with every generation + workspace
        members = parsed['members']
        assert members[f'run/{neon.host_uuid}/generation-1/hooks.bin'] == b'{"event":"SessionStart","gen":1}\n'
        assert members[f'run/{neon.host_uuid}/generation-2/system-prompt.txt'] == b'neon full prompt'
        assert members[f'run/{neon.host_uuid}/workspace/note.txt'] == b'workspace evidence'

        # Part 2: native conversation .db, -wal, -shm and brain/<cid>/
        cid = neon.native_id
        assert members[f'native/conversations/{cid}.db'] == b'SQLite-fixture-main-bytes'
        assert members[f'native/conversations/{cid}.db-wal'] == b'wal-bytes'
        assert members[f'native/conversations/{cid}.db-shm'] == b'shm-bytes'
        assert members[f'native/brain/{cid}/.system_generated/logs/transcript_full.jsonl'] == b'{"step":0}\n'
        assert members[f'native/brain/{cid}/meta.json'] == b'{"ok":true}\n'
    finally:
        con.close()
        neon.close()


def test_neon_original_without_native_session_id_still_writes_and_reads_back(tmp_path):
    neon = NeonHostFixture(tmp_path, with_native_id=False)
    con, settings, sources, pins, wf = archive_neon(tmp_path, neon)
    try:
        key = 'antigravity:' + neon.eid
        row = dict(con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone())
        written = t._write_originals(con, settings, row, [key], sources=sources, host=neon, state_root=str(neon.state_root))
        parsed = h.read_original(Path(written[0]['path']))
        assert parsed['native_files'] == []
        assert parsed['record']['native_session_id'] is None
        assert parsed['run_folder'] is True
    finally:
        con.close()
        neon.close()


def test_neon_original_restarts_on_cut_change_and_refuses_without_export_original(tmp_path):
    neon = NeonHostFixture(tmp_path)
    # Add enough rows so export_original needs >1 page at limit=200? Or test single cut bump by lowering page limit or adding 205 rows
    for i in range(205):
        neon.store.agy_put('hook', neon.host_uuid, {'i': i}, f'cb-pad-{i:04d}')
    neon.publish()
    con, settings, sources, pins, wf = archive_neon(tmp_path, neon)
    try:
        key = 'antigravity:' + neon.eid
        row = dict(con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone())
        neon.export_cut_bumps = 1
        written = t._write_originals(con, settings, row, [key], sources=sources, host=neon, state_root=str(neon.state_root))
        parsed = h.read_original(Path(written[0]['path']))
        assert any(r['record_key'] == 'cb-bump' for r in parsed['records'])

        # Persistent cut churn fails safely with OriginalChanged
        neon.export_cut_bumps = 10
        with pytest.raises(t.OriginalChanged, match='changed'):
            t._write_originals(con, settings, row, [key], sources=sources, host=neon, state_root=str(neon.state_root))

        # Missing export_original capability keeps live copy
        neon.antigravity_operations = [op for op in neon.antigravity_operations if op != 'export_original']
        with pytest.raises(t.OriginalChanged, match='live copy kept'):
            t._write_originals(con, settings, row, [key], sources=sources, host=neon, state_root=str(neon.state_root))
    finally:
        con.close()
        neon.close()


@pytest.mark.parametrize('mode,expected_eligible,expected_rule', [
    ('ready', True, None),
    ('no_forget_neon', False, 'R3'),
    ('no_export_original', False, 'R3'),
    ('not_closed', False, 'R3'),
    ('closing', False, 'R3'),
    ('no_card1', False, 'R3'),
    ('keep', False, 'R4'),
    ('star', False, 'R4'),
])
def test_neon_eligibility_sealed_program(tmp_path, mode, expected_eligible, expected_rule):
    neon = NeonHostFixture(
        tmp_path,
        closed=(mode != 'not_closed'),
        close_state='closing' if mode == 'closing' else 'closed',
        with_card1=(mode != 'no_card1'),
        implemented=['forget', 'reinstate'] if mode == 'no_forget_neon' else ['forget', 'reinstate', 'forget_neon'],
        antigravity_operations=(['select', 'changes', 'card', 'events', 'inputs', 'receipt']
                                if mode == 'no_export_original'
                                else ['select', 'changes', 'card', 'events', 'inputs', 'receipt', 'export_original']),
    )
    con, settings, sources, pins, wf = archive_neon(tmp_path, neon, sealed=True)
    try:
        if mode == 'keep':
            pins.set('program:ABC123')
            pins.mark('program:ABC123', 'keep')
        elif mode == 'star':
            pins.set('program:ABC123')
        plan = t.plan(MS, con=con, settings=settings, sources=sources, host=neon, workflowy_factory=wf, pins=pins)
        key = 'antigravity:' + neon.eid
        row = trim_rows(plan)[key]
        assert bool(row.get('eligible')) is expected_eligible
        if expected_eligible:
            assert key in plan['eligible']
            assert row['bytes']['antigravity_runs'] > 0
            assert row['bytes']['antigravity_native'] > 0
            assert plan['summary']['bytes']['antigravity_runs'] == row['bytes']['antigravity_runs']
            assert plan['summary']['bytes']['antigravity_native'] == row['bytes']['antigravity_native']
        else:
            assert key not in plan['eligible']
            assert row['rule'] == expected_rule
    finally:
        con.close()
        neon.close()


def test_neon_eligibility_freestanding_follows_same_rules_as_claude(tmp_path):
    neon = NeonHostFixture(tmp_path, program=None, closed=True)
    con, settings, sources, pins, wf = archive_neon(tmp_path, neon, sealed=False)
    try:
        key = 'antigravity:' + neon.eid
        # Eligible when closed-with-proof, idle > 7 days, forget_neon + export_original advertised
        plan = t.plan(MS, con=con, settings=settings, sources=sources, host=neon, workflowy_factory=wf, pins=pins)
        assert key in plan['eligible']

        # Session star holds freestanding Neon under R4
        pins.set('session:' + key)
        plan_star = t.plan(MS, con=con, settings=settings, sources=sources, host=neon, workflowy_factory=wf, pins=pins)
        assert key not in plan_star['eligible'] and trim_rows(plan_star)[key]['rule'] == 'R4'
    finally:
        con.close()
        neon.close()


def test_neon_prune_writes_original_forgets_observes_pending_then_complete(tmp_path):
    neon = NeonHostFixture(tmp_path, closed=True)
    con, settings, sources, pins, wf = archive_neon(tmp_path, neon, sealed=True)
    try:
        key = 'antigravity:' + neon.eid
        # First prune writes original, calls forget, observes pending tombstone -> not marked pruned yet
        first = t.run(con=con, settings=settings, sources=sources, host=neon, workflowy_factory=wf, pins=pins,
                        print_report=False)
        assert not first['failures'] and not first['skipped']
        assert len(first['originals']) == 1 and first['originals'][0]['key'] == key
        assert neon.forget_calls == [[neon.eid]]
        assert first['deleted'] == []
        assert any(item['key'] == key for item in first['pending'])
        assert con.execute('SELECT pruned_at FROM sessions WHERE key=?', (key,)).fetchone()['pruned_at'] is None

        # Clear pending on host tombstone -> next prune observes completion and marks pruned_at
        neon.forgotten_map[neon.eid]['pending'] = False
        second = t.run(con=con, settings=settings, sources=sources, host=neon, workflowy_factory=wf, pins=pins,
                         print_report=False)
        assert not second['failures'] and not second['pending']
        assert second['deleted'] == [key]
        assert len(neon.forget_calls) == 1  # never re-forgotten
        assert con.execute('SELECT pruned_at FROM sessions WHERE key=?', (key,)).fetchone()['pruned_at'] is not None
    finally:
        con.close()
        neon.close()


def test_neon_restore_round_trip_files_and_paged_reinstate(tmp_path, capsys):
    neon = NeonHostFixture(tmp_path, closed=True)
    # Include an oversize 2 MiB record row and 205 event rows to prove N1.3 paging (<=200 rows and <1 MiB or 1 oversize row)
    neon.store.agy_put('receipt', neon.host_uuid, {'message_uuid': 'rcpt-big', 'accepted_at': OLD_SEC, 'big': 'r' * MIB2}, 'rcpt-big')
    for n in range(205):
        neon.store.agy_event(neon.host_uuid, 2, 'acp_frame', {'seq_tag': n})
    neon.publish()
    con, settings, sources, pins, wf = archive_neon(tmp_path, neon, sealed=True)
    try:
        key = 'antigravity:' + neon.eid
        assert h._restore_key(neon.eid) == key
        assert h._restore_key(key) == key

        # Run prune to write original + forget + complete tombstone
        t.run(con=con, settings=settings, sources=sources, host=neon, workflowy_factory=wf, pins=pins, print_report=False)
        neon.forgotten_map[neon.eid]['pending'] = False
        t.run(con=con, settings=settings, sources=sources, host=neon, workflowy_factory=wf, pins=pins, print_report=False)
        assert con.execute('SELECT pruned_at FROM sessions WHERE key=?', (key,)).fetchone()['pruned_at'] is not None

        # Simulate host file deletion of run folder and native conversation files
        import shutil
        orig_files = {
            neon.gen1 / 'hooks.bin': (neon.gen1 / 'hooks.bin').read_bytes(),
            neon.gen2 / 'system-prompt.txt': (neon.gen2 / 'system-prompt.txt').read_bytes(),
            neon.workspace / 'note.txt': (neon.workspace / 'note.txt').read_bytes(),
            neon.native_root / 'conversations' / f'{neon.native_id}.db': (
                neon.native_root / 'conversations' / f'{neon.native_id}.db').read_bytes(),
            neon.native_root / 'conversations' / f'{neon.native_id}.db-wal': (
                neon.native_root / 'conversations' / f'{neon.native_id}.db-wal').read_bytes(),
            neon.native_root / 'conversations' / f'{neon.native_id}.db-shm': (
                neon.native_root / 'conversations' / f'{neon.native_id}.db-shm').read_bytes(),
            neon.native_root / 'brain' / neon.native_id / '.system_generated' / 'logs' / 'transcript_full.jsonl': (
                neon.native_root / 'brain' / neon.native_id / '.system_generated' / 'logs' / 'transcript_full.jsonl').read_bytes(),
            neon.native_root / 'brain' / neon.native_id / 'meta.json': (
                neon.native_root / 'brain' / neon.native_id / 'meta.json').read_bytes(),
        }
        shutil.rmtree(neon.exec_root)
        for p in (neon.native_root / 'conversations' / f'{neon.native_id}.db',
                  neon.native_root / 'conversations' / f'{neon.native_id}.db-wal',
                  neon.native_root / 'conversations' / f'{neon.native_id}.db-shm'):
            p.unlink()
        shutil.rmtree(neon.native_root / 'brain' / neon.native_id)

        # Pending tombstone refuses before writing any file
        neon.forgotten_map[neon.eid]['pending'] = True
        pending_res = t.restore(key, con=con, settings=settings, sources=sources, host=neon)
        assert pending_res['conversations'][0]['outcome'] == 'forget-pending'
        assert not neon.exec_root.exists()

        # Clear pending and restore!
        neon.forgotten_map[neon.eid]['pending'] = False
        neon.reinstate_resumable = True
        res = t.restore(key, con=con, settings=settings, sources=sources, host=neon)
        item = res['conversations'][0]
        assert item['outcome'] == 'restored'
        assert 'resumable' in item['detail']
        assert res['history_cleared'] == [key]
        row = con.execute('SELECT pruned_at, restored_at FROM sessions WHERE key=?', (key,)).fetchone()
        assert row['pruned_at'] is None and row['restored_at'] is not None

        # Every file came back byte-identical
        for path, expected in orig_files.items():
            assert path.read_bytes() == expected

        # Verify N1.3 paged reinstate protocol
        record_pages = [c for c in neon.reinstate_calls if c.get('part') == 'records']
        event_pages = [c for c in neon.reinstate_calls if c.get('part') == 'events']
        commit_calls = [c for c in neon.reinstate_calls if 'commit' in c]
        assert len(record_pages) >= 2  # split around the 2 MiB receipt row
        assert len(event_pages) >= 2   # 207 events -> at least 2 pages of <= 200
        assert len(commit_calls) == 1
        assert neon.reinstate_calls[-1] == commit_calls[0]  # commit is strictly last
        for page in record_pages + event_pages:
            assert len(page['rows']) <= 200
            encoded = len(json.dumps(page['rows'], ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
            assert encoded < 1024 * 1024 or len(page['rows']) == 1
        assert not any(r['kind'] == 'execution' and r['record_key'] == '' for r in neon.reinstated_records)
        assert neon.reinstated_commit['execution_id'] == neon.eid
        assert neon.reinstated_commit['system_prompt'] == 'the whole prompt for neon'

        # Re-run is idempotent (already-restored, no extra reinstate calls)
        before_calls = len(neon.reinstate_calls)
        again = t.restore(key, con=con, settings=settings, sources=sources, host=neon)
        assert again['conversations'][0]['outcome'] == 'already-restored'
        assert len(neon.reinstate_calls) == before_calls

        # Conflict on existing differing file writes nothing
        (neon.workspace / 'note.txt').write_text('differing bytes', encoding='utf-8')
        conflict = t.restore(key, con=con, settings=settings, sources=sources, host=neon)
        assert conflict['conversations'][0]['outcome'] == 'conflict'
    finally:
        con.close()
        neon.close()


def test_neon_restore_waits_for_host_restart_without_forget_neon(tmp_path):
    neon = NeonHostFixture(tmp_path, closed=True)
    con, settings, sources, pins, wf = archive_neon(tmp_path, neon, sealed=True)
    try:
        key = 'antigravity:' + neon.eid
        row = dict(con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone())
        t._write_originals(con, settings, row, [key], sources=sources, host=neon, state_root=str(neon.state_root))
        neon.forgotten_map[neon.eid] = {'at': MS, 'decider': {'kind': 'history', 'ref': 'trim', 'attested': False}, 'pending': False}
        neon.implemented = ['forget', 'reinstate']  # pre-N1: no forget_neon
        res = t.restore(key, con=con, settings=settings, sources=sources, host=neon)
        assert res['conversations'][0]['outcome'] == 'waiting-for-host-restart'
        assert neon.reinstate_calls == []
    finally:
        con.close()
        neon.close()


@pytest.mark.parametrize('restart_at', [('records', 2), ('events', 1), ('events', 2)])
def test_neon_restore_refuses_commit_on_mid_restore_restart_totals_mismatch(tmp_path, restart_at):
    """Desk-414 item 1: if the host restarts between reinstate pages and drops earlier staged rows, its returned
    cumulative ``restored`` totals drop below what History sent; History must refuse to send ``commit`` and leave the
    tombstone and original recoverable for retry."""
    import shutil

    neon = NeonHostFixture(tmp_path, closed=True)
    neon.store.agy_put('receipt', neon.host_uuid, {'message_uuid': 'rcpt-big', 'accepted_at': OLD_SEC, 'big': 'r' * MIB2}, 'rcpt-big')
    for n in range(205):
        neon.store.agy_event(neon.host_uuid, 2, 'acp_frame', {'seq_tag': n})
    neon.publish()
    con, settings, sources, pins, wf = archive_neon(tmp_path, neon, sealed=True)
    try:
        key = 'antigravity:' + neon.eid
        t.run(con=con, settings=settings, sources=sources, host=neon, workflowy_factory=wf, pins=pins, print_report=False)
        neon.forgotten_map[neon.eid]['pending'] = False
        t.run(con=con, settings=settings, sources=sources, host=neon, workflowy_factory=wf, pins=pins, print_report=False)
        assert con.execute('SELECT pruned_at FROM sessions WHERE key=?', (key,)).fetchone()['pruned_at'] is not None

        orig_path = h.original_path(settings, dict(con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone()))
        orig = h.read_original(orig_path)
        expected_records = sum(1 for r in orig['records'] if not (r['kind'] == 'execution' and r['record_key'] == ''))
        expected_events = len(orig['events'])

        shutil.rmtree(neon.exec_root)
        neon.restart_before_page = restart_at

        res = t.restore(key, con=con, settings=settings, sources=sources, host=neon)
        item = res['conversations'][0]
        assert item['outcome'] == 'failed', item
        assert 'running totals mismatch' in item['detail'] and 'commit not sent' in item['detail']
        assert not any('commit' in c for c in neon.reinstate_calls), 'commit must never be sent after a totals mismatch'
        assert neon.reinstated_commit is None
        assert neon.eid in neon.forgotten_map  # tombstone still in place
        assert res['history_cleared'] == []
        assert con.execute('SELECT pruned_at FROM sessions WHERE key=?', (key,)).fetchone()['pruned_at'] is not None

        # Retry after the host's deleter clears the half-restored rows commits the full original cleanly.
        neon.reinstated_records.clear()
        neon.reinstated_events.clear()
        neon.forgotten_map[neon.eid].pop('reinstating', None)
        neon._reinstate_part_pages = {'records': 0, 'events': 0}
        retry = t.restore(key, con=con, settings=settings, sources=sources, host=neon)
        assert retry['conversations'][0]['outcome'] == 'restored', retry
        assert retry['history_cleared'] == [key]
        assert neon.reinstated_commit['execution_id'] == neon.eid
        assert len(neon.reinstated_records) == expected_records
        assert len(neon.reinstated_events) == expected_events
        row = con.execute('SELECT pruned_at, restored_at FROM sessions WHERE key=?', (key,)).fetchone()
        assert row['pruned_at'] is None and row['restored_at'] is not None
    finally:
        con.close()
        neon.close()


def test_neon_restore_refuses_commit_against_real_host_restart_between_pages(tmp_path, monkeypatch):
    """End-to-end against real ``Host.reinstate`` (N1.3): a host restart + startup deleter completing between the
    records page and the events page clears ``forgotten.reinstating``, so the restarted host accepts the events page as a
    fresh restore with ``restored.records == 0``. History must catch the mismatch, refuse ``commit``, keep the tombstone,
    and succeed on retry after cleanup."""
    from test_neon_forget import EID, UID, closed_record, host_for, native_store
    from test_neon_reinstate import original as export_orig, restored_rows, seed as seed_real

    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))

    store = Store(tmp_path / 'state')
    native = native_store(tmp_path)
    record = closed_record(store)
    seed_real(store, record)
    run_file = Path(record['run_dir']) / 'capture.jsonl'
    member = 'run/' + run_file.relative_to(store.root / 'antigravity').as_posix()
    data = run_file.read_bytes()
    exported, records, events = export_orig(store)
    host = host_for(store, native)

    async def forget_first():
        assert (await host.forget({'execution_ids': [EID]}))['accepted'] == [EID]
        await host.forget_task
        assert not run_file.exists()

    asyncio.run(forget_first())

    state_holder = {'store': store, 'host': host, 'restarted': False}
    reinstate_calls = []

    async def restart_and_clean():
        state_holder['store'].db.close()
        reopened = Store(tmp_path / 'state')
        restarted = host_for(reopened, native)
        restarted.cards_where = lambda condition: []
        restarted.resume_forgets()
        await restarted.forget_task
        assert restored_rows(reopened) == ([], [])
        assert 'reinstating' not in reopened.agy_get('execution', UID)['forgotten']
        state_holder['store'] = reopened
        state_holder['host'] = restarted
        state_holder['restarted'] = True

    class Door:
        def call(self, method, wait=False, **params):
            if method == 'health':
                return {'implemented': ['forget', 'forget_neon', 'reinstate'],
                        'state_root': str(state_holder['store'].root),
                        'antigravity_operations': ['card', 'state']}
            if method == 'antigravity':
                return agy_reads.answer(state_holder['store'].db, **params)
            assert method == 'reinstate'
            if params.get('part') == 'events' and not state_holder['restarted']:
                asyncio.run(restart_and_clean())
            reinstate_calls.append(copy.deepcopy(params))
            return state_holder['host'].reinstate(params)

    the_original = {
        'manifest': {'id': EID, 'witnesses': ['antigravity:' + EID]},
        'members': {member: data},
        'mtimes': {member: time.time()},
        'record': exported,
        'records': [{'kind': 'execution', 'record_key': '', 'body': exported}, *records],
        'events': events,
        'run_folder': True,
        'native_files': [],
    }
    try:
        item = {}
        verified = t.NeonTrim._restore_antigravity(the_original, SimpleNamespace(antigravity_root=native), Door(), item)
        assert verified == []
        assert item['outcome'] == 'failed', item
        assert 'running totals mismatch' in item['detail'] and 'commit not sent' in item['detail']
        assert not any('commit' in c for c in reinstate_calls), 'real host must never receive commit after restart drop'
        assert 'forgotten' in state_holder['store'].agy_get('execution', UID)

        # Retry 1 meets the half-restored events page: host queues deleter and refuses; after deleter finishes, retry 2 succeeds.
        async def recover_via_retries():
            with pytest.raises(ValueError, match='stopped before its commit'):
                t.NeonTrim._restore_antigravity(the_original, SimpleNamespace(antigravity_root=native), Door(), {})
            await state_holder['host'].forget_task
            assert restored_rows(state_holder['store']) == ([], [])

            final_item = {}
            ok = t.NeonTrim._restore_antigravity(the_original, SimpleNamespace(antigravity_root=native), Door(), final_item)
            assert ok == ['antigravity:' + EID]
            assert final_item['outcome'] == 'restored', final_item
            got_records, got_events = restored_rows(state_holder['store'])
            assert len(got_records) == len(records) and len(got_events) == len(events)
            assert state_holder['store'].agy_get('execution', UID) == exported

        asyncio.run(recover_via_retries())
    finally:
        state_holder['store'].db.close()


@pytest.mark.parametrize('bad_reply', [
    {'staged': 1, 'part': 'records'},
    {'reinstated': False, 'reinstating': True, 'restored': None},
    {'reinstated': False, 'reinstating': True, 'restored': {'records': True, 'events': 0}},
    {'reinstated': False, 'reinstating': True, 'restored': {'records': 999, 'events': 0}},
])
def test_neon_restore_refuses_commit_when_page_reply_lacks_valid_restored_totals(tmp_path, bad_reply):
    neon = NeonHostFixture(tmp_path, closed=True)
    con, settings, sources, pins, wf = archive_neon(tmp_path, neon, sealed=True)
    try:
        key = 'antigravity:' + neon.eid
        row = dict(con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone())
        t._write_originals(con, settings, row, [key], sources=sources, host=neon, state_root=str(neon.state_root))
        neon.forgotten_map[neon.eid] = {'at': MS, 'decider': {'kind': 'history', 'ref': 'trim', 'attested': False}, 'pending': False}
        neon.page_reply_override = bad_reply
        res = t.restore(key, con=con, settings=settings, sources=sources, host=neon)
        item = res['conversations'][0]
        assert item['outcome'] == 'failed', item
        assert 'commit not sent' in item['detail']
        assert not any('commit' in c for c in neon.reinstate_calls)
        assert neon.reinstated_commit is None
        assert neon.eid in neon.forgotten_map
    finally:
        con.close()
        neon.close()


def test_neon_unsealed_program_eligibility_and_state_name_hold(tmp_path):
    neon = NeonHostFixture(tmp_path, closed=True)
    # Add two newer Neon members (5 days ago and 1 day ago) so the program stayed active with no >7-day holiday gap.
    mid_sec = (MS - 5 * 86400000) / 1000.0
    for idx, stamp in enumerate((mid_sec, RECENT_SEC), 2):
        other_uuid = str(uuid.uuid4())
        other_eid = 'agy-' + other_uuid
        other_rec = execution(
            host_uuid=other_uuid, execution_id=other_eid, role='worker', generation=1,
            program='[ap:ABC123]', socket=f'[ap:SOCK0{idx}]',
            run_dir=str(neon.state_root / 'antigravity' / other_uuid / 'generation-1'),
            cwd=str(tmp_path), first_launched_at=stamp - 60, last_input_at=stamp, recency=stamp,
            labels={'title': f'Recent seat {idx}'},
        )
        neon.store.agy_put('execution', other_uuid, other_rec)
        publish_cards(neon.runtime)
        neon.store.db.execute('UPDATE agy_versions SET updated_at=? WHERE host_uuid=?', (stamp, other_uuid))
    neon.store.db.execute('UPDATE agy_versions SET updated_at=? WHERE host_uuid=?', (OLD_SEC, neon.host_uuid))
    neon.store.db.commit()

    seed_mark_store()
    settings = h.oc_history_settings.load()
    sources = NeonSources(tmp_path, neon)
    con = h.open_archive(settings.archive_path)
    try:
        h.archive(con, h.Selection(all=True), sources=sources, telemetry=FakeTelemetry(), settings=settings)
        h.export_archive(con, settings)
        pins = h.SessionPins()
        key = 'antigravity:' + neon.eid
        root_unreferenced = ('```yaml\nprogram_interface:\n  id: "[ap:ABC123]"\n  kind: quick\n```\n'
                             '```yaml\nquick_state:\n  status: active\n```\n')
        wf_clean = lambda: FakeWF({'ABC123': ('[ap:ABC123] PROGRAM: Open', root_unreferenced), 'SOCK01': ('[ap:SOCK01] sock', '## Result\ndone')})
        plan = t.plan(MS, con=con, settings=settings, sources=sources, host=neon, workflowy_factory=wf_clean, pins=pins)
        assert key in plan['eligible']

        # Naming the Neon execution by short agy-<8hex> in the root note holds it under R2
        short_id = neon.eid[:12]
        wf_named = lambda: FakeWF({'ABC123': ('[ap:ABC123] PROGRAM: Open', root_unreferenced + f'\nActive: {short_id}\n'),
                                   'SOCK01': ('[ap:SOCK01] sock', '## Result\ndone')})
        plan_named = t.plan(MS, con=con, settings=settings, sources=sources, host=neon, workflowy_factory=wf_named, pins=pins)
        assert key not in plan_named['eligible'] and trim_rows(plan_named)[key]['rule'] == 'R2'
    finally:
        con.close()
        neon.close()


def test_read_original_rejects_damaged_neon_original(tmp_path):
    neon = NeonHostFixture(tmp_path)
    con, settings, sources, pins, wf = archive_neon(tmp_path, neon)
    try:
        key = 'antigravity:' + neon.eid
        row = dict(con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone())
        written = t._write_originals(con, settings, row, [key], sources=sources, host=neon, state_root=str(neon.state_root))
        orig_path = Path(written[0]['path'])

        def repack(dest, mutator):
            with tarfile.open(orig_path, 'r:gz') as src:
                members = {m.name: src.extractfile(m).read() for m in src}
            mutator(members)
            with tarfile.open(dest, 'w:gz') as dst:
                for name, data in members.items():
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    dst.addfile(info, io.BytesIO(data))

        bad_hash = tmp_path / orig_path.name
        repack(bad_hash, lambda m: m.__setitem__('agy-events.json', b'[]'))
        with pytest.raises(h.OriginalUnusable) as err:
            h.read_original(bad_hash)
        assert err.value.kind == 'damaged'

        no_events = tmp_path / 'sub1' / orig_path.name
        no_events.parent.mkdir()
        def drop_events(m):
            manifest = json.loads(m['manifest.json'])
            manifest['files'] = [f for f in manifest['files'] if f['name'] != 'agy-events.json']
            m['manifest.json'] = json.dumps(manifest).encode()
            del m['agy-events.json']
        repack(no_events, drop_events)
        with pytest.raises(h.OriginalUnusable) as err:
            h.read_original(no_events)
        assert err.value.kind == 'missing'

        bad_member = tmp_path / 'sub2' / orig_path.name
        bad_member.parent.mkdir()
        def add_stray(m):
            manifest = json.loads(m['manifest.json'])
            stray = b'stray'
            manifest['files'].append({'name': 'native/conversations/other.db', 'source': 'x',
                                      'bytes': len(stray), 'sha256': hashlib.sha256(stray).hexdigest()})
            m['manifest.json'] = json.dumps(manifest).encode()
            m['native/conversations/other.db'] = stray
        repack(bad_member, add_stray)
        with pytest.raises(h.OriginalUnusable) as err:
            h.read_original(bad_member)
        assert err.value.kind == 'damaged'
    finally:
        con.close()
        neon.close()
