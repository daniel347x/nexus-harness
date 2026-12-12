"""P4 rev 2.7 §6.2 S2: Neon trim adapter, format-2 agy-meta.json originals, eligibility, forget and file-only restore."""
import copy
import hashlib
import io
import json
import os
from datetime import datetime, timezone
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


def seed_mark_store(when=0.0):
    """This test's own migrated engine mark store (W5-A): the stars, keeps and notes these
    readers now answer from. Fixture admission records migrated_at through the engine's own
    test hook; production still admits only the one-time import."""
    from engine.mark import MarkStore, schema
    from engine.store import Store
    with Store.open() as store:
        schema.ensure(store)
        return MarkStore(store, clock=lambda: when).mark_migrated_for_test(ts=when)


@pytest.fixture(autouse=True)
def _seed_prog_migration(_private_engine_store):
    """Archive reads the seal ledger, which requires the W4-D prog migration seeded in this test's store."""
    from engine.prog import ProgRecords
    from engine.store import Store
    with Store.open() as store:
        ProgRecords.ensure(store)
        ProgRecords(store).mark_migrated()


@pytest.fixture(autouse=True)
def _active_reference_seam(monkeypatch):
    """These tests exercise the trim gate, not Room's query: an injected answer says nothing is referenced."""
    real = t._active_session_references

    def helper(active_refs=None):
        if active_refs is not None:
            return real(active_refs)
        return {'ok': True, 'error': None, 'coverage': {'store': 'ok'},
                'data': {'sessions': [], 'by_source': {}}}
    monkeypatch.setattr(t, '_active_session_references', helper)


@pytest.fixture(autouse=True)
def _host_health_escalation_fields(monkeypatch):
    """The host double's health carries the new escalation fields the gate validates."""
    original = NeonHostFixture.call

    def call(self, method, *args, _original=original, **kwargs):
        answer = _original(self, method, *args, **kwargs)
        if method == 'health' and isinstance(answer, dict):
            answer.setdefault('open_escalations', 0)
            answer.setdefault('open_escalation_sessions', [])
        return answer
    monkeypatch.setattr(NeonHostFixture, 'call', call)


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
    """Fixture host double backed by a real Store + agy_reads, with N1.2 forget and file restore doubles."""

    _open = []
    _saved = None

    @classmethod
    def _apply_roots(cls):
        if cls._open:
            os.environ['OC_CLAUDE_STATE_ROOT'], os.environ['OC_AGY_BRAIN_ROOT'] = cls._open[-1]
        elif cls._saved is not None:
            for key, value in zip(('OC_CLAUDE_STATE_ROOT', 'OC_AGY_BRAIN_ROOT'), cls._saved):
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            cls._saved = None

    def _bind_adapter_roots(self):
        """Point the pure transcript adapter at this fixture alone, and put back whatever was there before."""
        if not NeonHostFixture._open:
            NeonHostFixture._saved = (os.environ.get('OC_CLAUDE_STATE_ROOT'),
                                      os.environ.get('OC_AGY_BRAIN_ROOT'))
        NeonHostFixture._open.append((str(self.state_root), str(self.native_root / 'brain')))
        NeonHostFixture._apply_roots()

    def __init__(self, tmp_path, *, program='[ap:ABC123]', role='worker', with_native_id=True,
                 closed=True, close_state='closed', with_card1=True,
                 implemented=('forget', 'forget_neon'),
                 antigravity_operations=('select', 'changes', 'card', 'events', 'inputs', 'receipt')):
        self.tmp = tmp_path
        self.state_root = tmp_path / 'host-state'
        self.native_root = tmp_path / 'antigravity-cli'
        self._bind_adapter_roots()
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
            transcript = [
                {'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'step_index': 0, 'status': 'DONE',
                 'created_at': datetime.fromtimestamp(OLD_SEC - 120, timezone.utc).isoformat(),
                 'content': [{'text': '<USER_REQUEST>\nKeep these exact neon words.\n</USER_REQUEST>'}]},
                {'type': 'PLANNER_RESPONSE', 'source': 'MODEL', 'step_index': 1, 'status': 'DONE',
                 'model': 'fixture-model',
                 'created_at': datetime.fromtimestamp(OLD_SEC - 60, timezone.utc).isoformat(),
                 'content': [{'text': 'A Neon answer.'}]},
            ]
            (brain / 'transcript_full.jsonl').write_text(
                ''.join(json.dumps(row) + '\n' for row in transcript), encoding='utf-8')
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
        self.forgotten_map = {}   # eid -> {'at': int, 'decider': ..., 'pending': bool}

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
            raise ValueError('the host no longer supports reinstate')
        assert method == 'antigravity', method
        op = params.pop('operation')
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
        NeonHostFixture._open = [entry for entry in NeonHostFixture._open
                                 if entry[0] != (str(self.state_root), str(self.native_root / 'brain'))]
        NeonHostFixture._apply_roots()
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


def test_neon_original_holds_run_folder_native_files_meta_and_reads_back(tmp_path):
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
        assert parsed['manifest']['format_version'] == 2
        assert parsed['manifest']['key'] == key
        assert parsed['run_folder'] is True
        # Format 2: one lightweight identity record, never stored host rows or a cut.
        assert parsed['record'] == {'execution_id': neon.eid, 'host_uuid': neon.host_uuid,
                                    'native_session_id': neon.native_id, 'run_dir': None,
                                    'cwd': None, 'labels': {'title': 'Neon fixture seat'}}
        assert parsed['records'] == [] and parsed['events'] == []
        assert not {'agy-records.json', 'agy-events.json', 'agy-cut.json'} & set(parsed['members'])
        assert parsed['members']['agy-meta.json'] == json.dumps(
            parsed['record'], ensure_ascii=True, separators=(',', ':')).encode('ascii')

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
        assert members[f'native/brain/{cid}/.system_generated/logs/transcript_full.jsonl'] == (
            neon.native_root / 'brain' / cid / '.system_generated' / 'logs' / 'transcript_full.jsonl').read_bytes()
        assert members[f'native/brain/{cid}/meta.json'] == b'{"ok":true}\n'
        # Part 3: the committed native index snapshot
        assert 'native-index.json' in members
    finally:
        con.close()
        neon.close()


def test_neon_meta_reads_the_stored_state_when_the_host_advertises_it(tmp_path):
    neon = NeonHostFixture(tmp_path)
    neon.antigravity_operations.append('state')
    con, settings, sources, pins, wf = archive_neon(tmp_path, neon)
    try:
        key = 'antigravity:' + neon.eid
        row = dict(con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone())
        written = t._write_originals(con, settings, row, [key], sources=sources, host=neon, state_root=str(neon.state_root))
        parsed = h.read_original(Path(written[0]['path']))
        assert parsed['record']['execution_id'] == neon.eid
        assert parsed['record']['run_dir'] == str(neon.gen2)
        assert parsed['record']['cwd'] == str(neon.workspace)
        assert any(method == 'antigravity' and params.get('operation') == 'state'
                   for method, params, _ in neon.calls)
    finally:
        con.close()
        neon.close()


def test_neon_original_without_native_session_id_still_writes_and_reads_back(tmp_path):
    neon = NeonHostFixture(tmp_path)
    con, settings, sources, pins, wf = archive_neon(tmp_path, neon)
    try:
        key = 'antigravity:' + neon.eid
        row = dict(con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone())
        # The host no longer reports a native conversation for this execution.
        neon.store.agy_put('execution', neon.host_uuid, {**neon.record, 'native_session_id': None})
        neon.publish()
        written = t._write_originals(con, settings, row, [key], sources=sources, host=neon, state_root=str(neon.state_root))
        parsed = h.read_original(Path(written[0]['path']))
        assert parsed['native_files'] == []
        assert parsed['record']['native_session_id'] is None
        assert 'native-index.json' not in parsed['members']
        assert parsed['run_folder'] is True
    finally:
        con.close()
        neon.close()


@pytest.mark.parametrize('mode,expected_eligible,expected_rule', [
    ('ready', True, None),
    ('no_forget_neon', False, 'R3'),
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
        implemented=['forget'] if mode == 'no_forget_neon' else ['forget', 'forget_neon'],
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
        # Eligible when closed-with-proof, idle > 7 days, forget_neon advertised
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


def test_neon_restore_round_trip_restores_files_only(tmp_path):
    neon = NeonHostFixture(tmp_path, closed=True)
    con, settings, sources, pins, wf = archive_neon(tmp_path, neon, sealed=True)
    try:
        key = 'antigravity:' + neon.eid
        assert h._restore_key(neon.eid) == key
        assert h._restore_key(key) == key

        # Run prune to write the original + forget + complete tombstone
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

        # Clear pending and restore the files only; the host rows are never reinstated.
        neon.forgotten_map[neon.eid]['pending'] = False
        res = t.restore(key, con=con, settings=settings, sources=sources, host=neon)
        item = res['conversations'][0]
        assert item['outcome'] == 'restored'
        assert item['resumability'] == 'readable, not resumable'
        assert 'host rows are not reinstated' in item['detail']
        assert res['history_cleared'] == []
        row = con.execute('SELECT pruned_at, restored_at FROM sessions WHERE key=?', (key,)).fetchone()
        assert row['pruned_at'] is not None and row['restored_at'] is None

        # Every file came back byte-identical
        for path, expected in orig_files.items():
            assert path.read_bytes() == expected

        # Re-run is idempotent
        again = t.restore(key, con=con, settings=settings, sources=sources, host=neon)
        assert again['conversations'][0]['outcome'] == 'already-restored'

        # Conflict on existing differing file writes nothing
        (neon.workspace / 'note.txt').write_text('differing bytes', encoding='utf-8')
        conflict = t.restore(key, con=con, settings=settings, sources=sources, host=neon)
        assert conflict['conversations'][0]['outcome'] == 'conflict'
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
        repack(bad_hash, lambda m: m.__setitem__('agy-meta.json', b'{}'))
        with pytest.raises(h.OriginalUnusable) as err:
            h.read_original(bad_hash)
        assert err.value.kind == 'damaged'

        no_meta = tmp_path / 'sub1' / orig_path.name
        no_meta.parent.mkdir()
        def drop_meta(m):
            manifest = json.loads(m['manifest.json'])
            manifest['files'] = [f for f in manifest['files'] if f['name'] != 'agy-meta.json']
            m['manifest.json'] = json.dumps(manifest).encode()
            del m['agy-meta.json']
        repack(no_meta, drop_meta)
        with pytest.raises(h.OriginalUnusable) as err:
            h.read_original(no_meta)
        assert err.value.kind == 'missing'

        mismatched = tmp_path / 'sub2' / orig_path.name
        mismatched.parent.mkdir()
        def change_identity(m):
            meta = json.loads(m['agy-meta.json'])
            meta['host_uuid'] = str(uuid.uuid4())
            data = json.dumps(meta, ensure_ascii=True, separators=(',', ':')).encode('ascii')
            manifest = json.loads(m['manifest.json'])
            for entry in manifest['files']:
                if entry['name'] == 'agy-meta.json':
                    entry.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
            m['agy-meta.json'] = data
            m['manifest.json'] = json.dumps(manifest).encode()
        repack(mismatched, change_identity)
        with pytest.raises(h.OriginalUnusable) as err:
            h.read_original(mismatched)
        assert err.value.kind == 'missing'

        bad_member = tmp_path / 'sub3' / orig_path.name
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

        legacy = tmp_path / 'sub4' / orig_path.name
        legacy.parent.mkdir()
        def add_legacy(m):
            manifest = json.loads(m['manifest.json'])
            stray = b'[]'
            manifest['files'].append({'name': 'agy-records.json', 'source': 'x',
                                      'bytes': len(stray), 'sha256': hashlib.sha256(stray).hexdigest()})
            m['manifest.json'] = json.dumps(manifest).encode()
            m['agy-records.json'] = stray
        repack(legacy, add_legacy)
        with pytest.raises(h.OriginalUnusable) as err:
            h.read_original(legacy)
        assert err.value.kind == 'damaged'
    finally:
        con.close()
        neon.close()


def test_read_original_still_reads_a_pre_phase4a_format1_neon_archive(tmp_path):
    """A frozen format-1 original stays readable and file-restorable; nothing writes that layout again."""
    uid = str(uuid.uuid4())
    eid = 'agy-' + uid
    record = {'execution_id': eid, 'host_uuid': uid, 'native_session_id': None, 'run_dir': None,
              'cwd': '/fixture', 'labels': {'title': 'old'}}
    members = {
        f'run/{uid}/generation-1/note.txt': b'run bytes',
        'agy-records.json': json.dumps([{'kind': 'execution', 'record_key': '', 'body': record}]).encode(),
        'agy-events.json': b'[]',
        'agy-cut.json': b'{"records_version": 1, "events_through": 0}',
    }
    key = 'antigravity:' + eid
    manifest = {'format': 'session-history-original', 'format_version': 1, 'key': key,
                'backend': 'antigravity', 'id': eid, 'program_core': None, 'title': 'old',
                'created_at': 0, 'written_at': 0, 'witnesses': {key: {'kind': 'antigravity-native'}},
                'files': [{'name': name, 'source': 'x', 'bytes': len(data),
                           'sha256': hashlib.sha256(data).hexdigest()} for name, data in members.items()]}
    path = tmp_path / ('antigravity-' + eid + '.tar.gz')
    with tarfile.open(path, 'w:gz') as tar:
        for name, data in {'manifest.json': json.dumps(manifest).encode(), **members}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

    parsed = h.read_original(path)
    assert parsed['record'] == record
    assert parsed['records'][0]['kind'] == 'execution'
    assert parsed['events'] == []
    assert parsed['run_folder'] is True

    class Door:
        def call(self, method, **params):
            if method == 'health':
                return {'state_root': str(tmp_path / 'state'), 'antigravity_operations': ['card']}
            if method == 'antigravity' and params.get('operation') == 'card':
                return None
            raise AssertionError((method, params))

    item = {}
    assert t.NeonTrim._restore_antigravity(parsed, SimpleNamespace(antigravity_root=tmp_path / 'native'), Door(), item) == []
    assert item['outcome'] == 'restored'
    assert item['resumability'] == 'readable, not resumable'
    assert (tmp_path / 'state' / 'antigravity' / uid / 'generation-1' / 'note.txt').read_bytes() == b'run bytes'
    assert not (tmp_path / 'native').exists(), 'no native members: nothing is written under the native root'


def test_read_original_admits_format_2_only_for_antigravity(tmp_path):
    """A version-2 manifest under another backend is refused before its members are read."""
    uid = str(uuid.uuid4())
    manifest = {'format': 'session-history-original', 'format_version': 2, 'key': 'claude:cc-' + uid,
                'backend': 'claude', 'id': 'cc-' + uid, 'files': []}
    path = tmp_path / ('claude-cc-' + uid + '.tar.gz')
    with tarfile.open(path, 'w:gz') as tar:
        data = json.dumps(manifest).encode()
        info = tarfile.TarInfo('manifest.json')
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    with pytest.raises(h.OriginalUnusable) as err:
        h.read_original(path)
    assert err.value.kind == 'damaged' and 'format_version' in err.value.reason
