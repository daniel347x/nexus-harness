"""Locked P4 rev 2.9 History half, on isolated files and host doubles only."""
import ast
import copy
from dataclasses import replace
from datetime import datetime, timezone
from enum import StrEnum
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import types
import uuid

import pytest
import history_trim as t
import oc_history as h
from test_oc_history import (CC, OC, MS, SID, FakeSources, isolated_settings, trim_env,
                             archive_env, active_program, fake_oc_delete, trim_rows)
from test_oc_history_neon_s2 import NeonHostFixture, archive_neon

DAY = 86400
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _seed_prog_migration(_private_engine_store):
    """Archive reads the seal ledger, which requires the W4-D prog migration seeded in this test's store."""
    from engine.prog import ProgRecords
    from engine.store import Store
    with Store.open() as store:
        ProgRecords.ensure(store)
        ProgRecords(store).mark_migrated()


@pytest.fixture(autouse=True)
def _rewind_archive_launch(request):
    """Rewind the shared Claude fixture only for tests that use it; Neon archives stay isolated."""
    if 'archive_env' in request.fixturenames:
        archive_env = request.getfixturevalue('archive_env')
        archive_env.sources.records[0]['first_launched_at'] = MS / 1000.0 - 30 * DAY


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
    """Host doubles' health carries the new escalation fields the gate validates."""
    from test_oc_history import FakeHost
    from test_oc_history_neon_s2 import NeonHostFixture
    for cls in (FakeHost, NeonHostFixture):
        original = cls.call

        def call(self, method, *args, _original=original, **kwargs):
            answer = _original(self, method, *args, **kwargs)
            if method == 'health' and isinstance(answer, dict):
                answer.setdefault('open_escalations', 0)
                answer.setdefault('open_escalation_sessions', [])
            return answer

        monkeypatch.setattr(cls, 'call', call)


@pytest.fixture
def native_vocab(monkeypatch):
    """The host half owns this module; test its specified seam without adding a second vocabulary."""
    module = types.ModuleType('claude_headless.agy_native_vocab')
    for name, values in (
        ('NativeState', ['removing', 'removed', 'released', 'restoring']),
        ('NativeAnswer', ['kept', 'busy', 'index_pending', 'changed', 'incomplete', 'witness_required',
                          'stale_restore', 'named', 'forgotten_by', 'unnamed']),
        ('NativeReason', ['in_use', 'changed', 'missing', 'layout']),
        ('NativePrior', ['removed', 'released', 'none']),
    ):
        setattr(module, name, StrEnum(name, {v.upper(): v for v in values}))
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


class NativeDoor:
    def __init__(self, root):
        self.root = root
        self.states = {}
        self.calls = []
        self.native_health = {}
        self.before_forget = lambda params: None

    def call(self, method, *, wait=False, **params):
        self.calls.append((method, copy.deepcopy(params), wait))
        if method == 'health':
            return {'implemented': ['forget_neon', 'reinstate'], 'state_root': str(self.root),
                    'antigravity_operations': ['forget_native', 'restore_native'],
                    'antigravity': {'native': self.native_health}}
        assert method == 'antigravity'
        assert params['operation'] == 'forget_native'
        cid = params['conversation_id']
        if params['check']:
            return copy.deepcopy(self.states.get(cid, {'unnamed': True}))
        self.before_forget(params)
        if any(f['path'].startswith('aside/') for f in params['files']):
            return {'state': 'removed'}
        self.states[cid] = {'state': 'removed'}
        return {'state': 'removing'}


def native_env(tmp_path):
    settings = h.oc_history_settings.load()
    con = h.open_archive(settings.archive_path)
    sources = FakeSources(tmp_path / 'projects')
    sources.antigravity_root = tmp_path / 'native'
    door = NativeDoor(tmp_path / 'state')
    adapter = t.NeonTrim(sources=sources, host=door, health=door.call('health'), settings=settings)
    return con, settings, sources, door, adapter


def own_file(sources, age, *, kind='conversations', cid=None):
    cid = cid or str(uuid.uuid4())
    name = cid + '.db' if kind == 'conversations' else cid + '.pbtxt' if kind == 'annotations' else cid + '/note.txt'
    path = sources.antigravity_root / kind / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(('native bytes for ' + cid).encode())
    at = h.now_ms() / 1000 - age * DAY
    os.utime(path, (at, at))
    return cid, path


def test_module_is_one_private_adapter_surface_and_core_names_no_runtime():
    source = (ROOT / 'scripts/history_trim.py').read_text()
    tree = ast.parse(source)
    assert t.__all__ == ['run', 'plan', 'trim_one', 'restore']
    allowed = {'ClaudeTrim', 'OpenCodeTrim', 'NeonTrim'}
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name in allowed:
            continue
        if isinstance(node, ast.Assign) and any(isinstance(n, ast.Name) and n.id == '_TRIM_ADAPTERS' for n in node.targets):
            continue
        assert not [(n.lineno, n.value) for n in ast.walk(node)
                    if isinstance(n, ast.Constant) and n.value in ('claude', 'opencode', 'antigravity')]
    old = ast.parse((ROOT / 'scripts/oc_history.py').read_text())
    assert not [n.name for n in old.body if isinstance(n, (ast.ClassDef, ast.FunctionDef))
                and (n.name in ('trim_plan', 'prune', 'write_originals', '_publish_original', 'restore')
                     or n.name.endswith('TrimAdapter'))]
    for cls in (t.ClaudeTrim, t.OpenCodeTrim, t.NeonTrim):
        assert all(hasattr(cls, name) for name in ('inventory', 'live', 'ended', 'activity', 'socket', 'labels',
                   'bytes', 'can_trim', 'can_forget', 'original_members', 'forget', 'observe', 'restore'))
        assert not hasattr(cls, 'members') and not hasattr(cls, 'witness')


@pytest.mark.parametrize('backend', ['claude', 'opencode', 'antigravity'])
def test_three_adapters_share_original_verify_forget_observe_order(tmp_path, trim_env, monkeypatch, backend):
    events = []
    if backend == 'antigravity':
        host = NeonHostFixture(tmp_path / 'neon')
        con, settings, sources, pins, wf = archive_neon(tmp_path / 'neon', host)
        key = 'antigravity:' + host.eid
        options = dict(con=con, settings=settings, sources=sources, host=host, pins=pins, workflowy_factory=wf)
    else:
        e = trim_env
        fake_oc_delete(e, monkeypatch)
        e.host.implemented = ['forget']
        e.sources.records[0]['cwd'] = '/synthetic'
        e.sources.infos[0]['location'] = {'directory': '/synthetic'}
        key = CC if backend == 'claude' else OC
        con = e.con
        options = dict(con=con, sources=e.sources, host=e.host, pins=e.pins, workflowy_factory=lambda: e.wf)
    cls = t._TRIM_ADAPTERS[backend]
    original, verify, forget, observe = t._write_originals, h.verified, cls.forget, cls.observe

    def originals(*args, **kwargs):
        value = original(*args, **kwargs)
        for item in value:
            h.read_original(item['path'])
        events.append('original read back')
        return value

    def verified(*args, **kwargs):
        result = verify(*args, **kwargs)
        if events:
            events.append('verified again')
        return result

    def forgetting(self, row, archive):
        assert events[-1] == 'verified again'
        assert Path(archive['path']).is_file()
        events.append('forget')
        answer = forget(self, row, archive)
        if backend == 'antigravity':
            host.forgotten_map[host.eid]['pending'] = False
        return answer

    def observed(self, row):
        assert events[-1] == 'forget'
        events.append('observe')
        return observe(self, row)

    monkeypatch.setattr(t, '_write_originals', originals)
    monkeypatch.setattr(h, 'verified', verified)
    monkeypatch.setattr(cls, 'forget', forgetting)
    monkeypatch.setattr(cls, 'observe', observed)
    try:
        result = t.run(key=key, print_report=False, **options)
        assert not result['failures'], result
        assert events == ['original read back', 'verified again', 'forget', 'observe']
    finally:
        if backend == 'antigravity':
            con.close()
            host.close()


def test_door_now_overrides_only_age_and_keeps_keep_star_persist_live(trim_env, monkeypatch):
    e = trim_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    h.oc_seal_ledger.append('ABC123', MS - 1000, '[ap:SEALED]', 'fixture')
    h.meta_set(e.con, 'keep_rule_since', MS)
    calls = fake_oc_delete(e, monkeypatch)
    common = dict(con=e.con, sources=e.sources, host=e.host, pins=e.pins, workflowy_factory=lambda: e.wf,
                  print_report=False)
    assert t.trim_one(OC, dry_run=True, **common)['plan']['eligible'] == []
    e.pins.set('program:ABC123')
    e.pins.mark('program:ABC123', 'keep')
    held = t.trim_one(OC, now=True, **common)
    assert held['skipped'][0]['reason'] == 'program is kept' and not calls
    e.pins.set('program:ABC123', False)
    result = t.trim_one(OC, now=True, **common)
    assert result['deleted'] == [OC] and calls == [SID]


def test_unnamed_age_named_brain_and_readback_before_request(tmp_path, native_vocab):
    con, settings, sources, host, adapter = native_env(tmp_path)
    old, old_path = own_file(sources, 31)
    recent, _ = own_file(sources, 29)
    named, _ = own_file(sources, 40)
    brain, brain_path = own_file(sources, 31, kind='brain')
    annotation, _ = own_file(sources, 31, kind='annotations')
    host.states[named] = {'named': 'agy-owner'}
    before = {p: p.read_bytes() for p in (old_path, brain_path)}

    def original_present(params):
        path = Path(params['original']['name'])
        parsed = h.read_original(path)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == params['original']['sha256']
        assert params['files'] == [{'path': f['name'].removeprefix('native/'), 'size': f['bytes'], 'sha256': f['sha256']}
                                   for f in parsed['manifest']['files'] if f['name'].startswith('native/')]
    host.before_forget = original_present
    try:
        result = adapter.unnamed(con, settings)
        assert not result['failures'], result
        assert {r['key'] for r in result['unnamed']} == {adapter.native_prefix + cid for cid in (old, brain, annotation)}
        assert all(p.read_bytes() == data for p, data in before.items())
        assert not any(c[1].get('conversation_id') in (named, recent) and not c[1].get('check')
                       for c in host.calls if c[0] == 'antigravity')
    finally:
        con.close()


def test_unnamed_bounds_names_and_removals_and_wraps(tmp_path, native_vocab):
    con, settings, sources, host, adapter = native_env(tmp_path)
    for _ in range(510):
        own_file(sources, 31)
    try:
        result = adapter.unnamed(con, settings)
        assert result['examined'] == 500 and len(result['unnamed']) == 20
        first_cursor = h.meta_get(con, 'neon_unnamed_cursor')
        result = adapter.unnamed(con, settings)
        assert result['examined'] == 10
        assert h.meta_get(con, 'neon_unnamed_cursor') != first_cursor
        assert adapter.unnamed(con, settings)['examined'] == 0
        assert h.meta_get(con, 'neon_unnamed_cursor') == ''
    finally:
        con.close()


def test_leftovers_fresh_original_and_activity_since_forget(tmp_path, native_vocab):
    con, settings, sources, host, adapter = native_env(tmp_path)
    old, _ = own_file(sources, 3)
    used, _ = own_file(sources, 1)
    host.states[old] = {'forgotten_by': 'agy-old', 'forgotten_at': h.now_ms() / 1000 - 2 * DAY}
    host.states[used] = {'forgotten_by': 'agy-used', 'forgotten_at': h.now_ms() / 1000 - 2 * DAY}
    try:
        result = adapter.unnamed(con, settings)
        assert [r['key'] for r in result['leftovers']] == [adapter.native_prefix + old]
        assert h.read_original(result['leftovers'][0]['originals'][0]['path'])['native_files']
        assert host.states[used]['forgotten_by'] == 'agy-used'
    finally:
        con.close()


def test_native_index_wal_rows_and_orphan_original(tmp_path, native_vocab):
    import base64
    con, settings, sources, host, adapter = native_env(tmp_path)
    cid = str(uuid.uuid4())
    sources.antigravity_root.mkdir()
    index = sqlite3.connect(sources.antigravity_root / 'conversation_summaries.db')
    index.execute('PRAGMA journal_mode=WAL')
    index.executescript('CREATE TABLE conversation_summaries(conversation_id TEXT, raw_summary TEXT);'
                       'CREATE TABLE conversation_parents(conversation_id TEXT,parent_id TEXT);'
                       'CREATE VIRTUAL TABLE conversations_fts USING fts5(conversation_id UNINDEXED,text);')
    blob = b'\x00\xff native protobuf summary'
    index.execute('INSERT INTO conversation_summaries VALUES (?,?)', (cid, blob))
    index.execute('INSERT INTO conversation_parents VALUES (?,?)', (cid, 'parent'))
    index.execute('INSERT INTO conversations_fts VALUES (?,?)', (cid, 'full chunk'))
    index.commit()
    metadata = sources.antigravity_root / 'cache/conversation_metadata.json'
    metadata.parent.mkdir()
    metadata.write_text(json.dumps({'conversations': {cid: {'title': 'Native title'}}}))
    host.native_health['orphan_ids'] = [cid]
    adapter.health = host.call('health')
    try:
        result = adapter.unnamed(con, settings)
        assert not result['failures'], result
        original = h.read_original(result['unnamed'][0]['originals'][0]['path'])
        copied = json.loads(original['members']['native-index.json'])
        assert copied['summary'] == [{'conversation_id': cid, 'raw_summary': {'$bytes': base64.b64encode(blob).decode('ascii')}}]
        assert base64.b64decode(copied['summary'][0]['raw_summary']['$bytes']) == blob
        assert copied['parents'] == [{'conversation_id': cid, 'parent_id': 'parent'}]
        assert copied['chunks'] == [{'conversation_id': cid, 'text': 'full chunk'}]
        assert copied['metadata'] == {'title': 'Native title'}
        assert index.execute('SELECT count(*) FROM conversations_fts').fetchone()[0] == 1
    finally:
        index.close()
        con.close()


def test_aside_originals_take_free_names_and_never_replace(tmp_path, native_vocab, monkeypatch):
    con, settings, sources, host, adapter = native_env(tmp_path)
    cid = str(uuid.uuid4())
    folder = adapter._parked_root() / 'earlier-boot' / cid / '1'
    folder.mkdir(parents=True)
    path = folder / 'conversations' / (cid + '.db')
    path.parent.mkdir()
    path.write_bytes(b'late bytes')
    host.native_health['aside_ids'] = [cid]
    adapter.health = host.call('health')
    try:
        one = adapter.unnamed(con, settings)
        first = Path(one['aside'][0]['original'])
        before = first.read_bytes()
        path.write_bytes(b'later bytes')
        two = adapter.unnamed(con, settings)
        second = Path(two['aside'][0]['original'])
        assert first != second and first.read_bytes() == before
        assert h.read_original(second)['members']['aside/earlier-boot/' + cid + '/1/conversations/' + cid + '.db'] == b'later bytes'
        requests = [p for m, p, _ in host.calls if m == 'antigravity' and not p['check']]
        assert all(p['files'][0]['path'].startswith('aside/earlier-boot/') for p in requests)
    finally:
        con.close()


def test_no_native_capability_means_no_directory_walk_or_request(tmp_path, monkeypatch):
    con, settings, sources, host, adapter = native_env(tmp_path)
    adapter.health['antigravity_operations'] = []
    monkeypatch.setattr(adapter, '_directory_page', lambda con: pytest.fail('native inventory before capability'))
    try:
        result = adapter.unnamed(con, settings)
        assert result['examined'] == 0 and not result['failures']
        result = adapter._trim_native_one(str(uuid.uuid4()), con, settings, now=True)
        assert result['reason'] == 'host does not advertise forget_native'
        assert not [m for m, _, _ in host.calls if m != 'health']
    finally:
        con.close()


def test_incremental_inventory_cursor_page_commits_identity_reset_and_ceiling(tmp_path):
    settings = h.oc_history_settings.load()
    con = h.open_archive(settings.archive_path)
    sources = h.Sources(tmp_path / 'projects', antigravity_root=tmp_path / 'native')
    sources._history_con, sources._history_writable = con, True
    state = {'store': 'one', 'more': True}
    calls = []

    def call(method, **params):
        since = params['since']
        calls.append(since)
        assert int(json.loads(h.meta_get(con, 'neon_inventory_cursor') or '{"version":0}')['version']) == since
        return {'store': state['store'], 'version': since + 1, 'has_more': state['more'],
                'rows': [{'execution_id': 'agy-' + str(uuid.UUID(int=since + 1)), 'version': since + 1}]}
    sources._antigravity_call = call
    try:
        view = sources.antigravity_list()
        assert calls == list(range(50)) and sum(1 for _ in view) == 50
        assert sources.neon_inventory_status == 'inventory: catching up'
        state['more'] = False
        assert len(list(sources.antigravity_list())) == 51 and calls[-1] == 50
        state['store'] = 'two'
        sources.antigravity_list()
        assert calls[-2:] == [51, 0]
        assert json.loads(h.meta_get(con, 'neon_inventory_cursor')) == {'store': 'two', 'version': 1}
        assert len(list(sources._neon_inventory_view)) == 1
        sources._neon_inventory_budget = 2
        state['more'] = True
        before = len(calls)
        sources.antigravity_list()
        assert len(calls) == before + 2 and sources._neon_inventory_budget == 0
        sources.antigravity_list()
        assert len(calls) == before + 2, 'archive and trim share one run budget'
    finally:
        con.close()


def test_neon_forget_witness_is_advertised_only_and_contains_cut_and_annotation(tmp_path, native_vocab):
    host = NeonHostFixture(tmp_path)
    annotation = host.native_root / 'annotations' / (host.native_id + '.pbtxt')
    annotation.parent.mkdir()
    annotation.write_bytes(b'title: My title')
    con, settings, sources, pins, wf = archive_neon(tmp_path, host)
    key = 'antigravity:' + host.eid
    try:
        row = dict(con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone())
        original = t._write_originals(con, settings, row, [key], sources=sources, host=host)[0]
        adapter = t.NeonTrim(sources=sources, host=host, health=host.call('health'))
        row['_ref'] = 'trim:fixture'
        adapter.forget(row, original)
        assert 'witness' not in next(p for m, p, _ in host.calls if m == 'forget')
        host.forgotten_map.clear()
        host.calls.clear()
        adapter.health['antigravity_operations'].append('forget_native')
        adapter.forget(row, original)
        params = next(p for m, p, _ in host.calls if m == 'forget')
        assert params['witness']['cut'] == json.loads(h.read_original(original['path'])['members']['agy-cut.json'])
        assert {'path': 'annotations/' + annotation.name, 'size': len(annotation.read_bytes()),
                'sha256': hashlib.sha256(annotation.read_bytes()).hexdigest()} in params['witness']['native']['files']
    finally:
        con.close()
        host.close()


def test_native_unknown_wire_value_is_not_mistaken_for_removed(native_vocab):
    with pytest.raises(ValueError):
        t.NeonTrim._native_answer({'state': 'unexpected state'})
    with pytest.raises(ValueError):
        t.NeonTrim._native_answer({'unrecognized': True})


def test_readonly_inventory_does_not_create_or_mutate_history(tmp_path):
    settings = h.oc_history_settings.load()
    sources = h.Sources(tmp_path / 'projects')
    sources._antigravity_call = lambda method, **params: {
        'store': 'fixture', 'version': 1, 'has_more': False,
        'rows': [{'execution_id': 'agy-fixture', 'version': 1}]}
    assert not Path(settings.archive_path).exists()
    assert list(sources.antigravity_list())[0]['execution_id'] == 'agy-fixture'
    assert not Path(settings.archive_path).exists()
    con = h.open_archive(settings.archive_path)
    con.executemany('INSERT INTO neon_inventory VALUES (?,?,?)', [
        ('agy-base', 0, json.dumps({'execution_id': 'agy-base', 'version': 0})),
        ('agy-fixture', 0, json.dumps({'execution_id': 'agy-fixture', 'version': 0})),
    ])
    h.meta_set(con, 'neon_inventory_cursor', json.dumps({'store': 'fixture', 'version': 0}))
    sources._history_con, sources._history_writable = con, False
    changes = con.total_changes
    try:
        rows = {r['execution_id']: r for r in sources.antigravity_list()}
        assert set(rows) == {'agy-base', 'agy-fixture'} and rows['agy-fixture']['version'] == 1
        assert con.total_changes == changes
        assert json.loads(h.meta_get(con, 'neon_inventory_cursor'))['version'] == 0
        assert con.execute('SELECT count(*) FROM neon_inventory').fetchone()[0] == 2
        assert sources._neon_owned_con.execute('SELECT count(*) FROM neon_inventory').fetchone()[0] == 1
    finally:
        con.close()


@pytest.mark.parametrize('answer', ['kept', 'busy', 'index_pending'])
def test_native_admission_refusal_keeps_its_meaning(tmp_path, native_vocab, answer):
    con, settings, sources, base, adapter = native_env(tmp_path)
    cid, path = own_file(sources, 31)
    real = base.call

    def call(method, **params):
        if method == 'antigravity' and not params.get('check'):
            return {'answer': answer}
        return real(method, **params)
    base.call = call
    try:
        result = adapter._trim_native_one(cid, con, settings)
        assert result['state'] == answer and not result['removed'] and not result['pending']
        assert path.exists() and h.meta_get(con, 'neon_native_pending') is None
    finally:
        con.close()


@pytest.mark.parametrize('prior', ['removed', 'released', 'none'])
def test_managed_restore_first_page_before_files_id_on_pages_and_commit(tmp_path, native_vocab, prior, monkeypatch):
    import shutil
    base = NeonHostFixture(tmp_path)
    for n in range(205):
        base.store.agy_event(base.host_uuid, 2, 'test', {'n': n})
    base.publish()
    con, settings, sources, pins, wf = archive_neon(tmp_path, base)
    key = 'antigravity:' + base.eid
    row = dict(con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone())
    original = t._write_originals(con, settings, row, [key], sources=sources, host=base)[0]
    parsed = h.read_original(original['path'])
    expected = {sources.antigravity_root.joinpath(*name.split('/')[1:]): data
                for name, data in parsed['members'].items() if name.startswith('native/')}
    shutil.rmtree(base.exec_root)
    if prior == 'removed':
        for path in expected:
            path.unlink()
    base.forgotten_map[base.eid] = {'at': MS, 'pending': False, 'decider': {'kind': 'history'}}
    rid, calls, totals = str(uuid.uuid4()), [], {'records': 0, 'events': 0}

    class Door:
        def call(self, method, **params):
            if method == 'health':
                health = base.call(method, **params)
                health['antigravity_operations'].append('forget_native')
                return health
            if method != 'reinstate':
                return base.call(method, **params)
            calls.append(copy.deepcopy(params))
            if 'native' in params:
                assert not base.exec_root.exists(), 'first page must precede the run folder'
                assert 'restore' not in params
                assert params['native']['conversation'] == base.native_id
                if prior == 'removed':
                    assert all(not p.exists() for p in expected)
            else:
                assert params['restore'] == rid
            if 'part' in params:
                totals[params['part']] += len(params['rows'])
                if 'native' in params:
                    return {'restore': rid, 'prior': prior}
                return {'restored': {**totals, 'extra_detail': 'not a counter'}}
            assert 'commit' in params and params['restore'] == rid
            assert all(p.read_bytes() == data for p, data in expected.items())
            base.forgotten_map.clear()
            return {'reinstated': True, 'resumable': True}

    links, real_link = [], os.link

    def linked(source, target):
        target = Path(target)
        if target.is_relative_to(base.native_root):
            assert Path(source).is_relative_to(base.state_root / 'antigravity-restoring' / rid)
            links.append(target)
        return real_link(source, target)
    monkeypatch.setattr(t.os, 'link', linked)
    try:
        result = t.restore(key, con=con, settings=settings, sources=sources, host=Door())
        assert result['conversations'][0]['outcome'] == 'restored', result
        assert result['conversations'][0]['resumability'] == 'resumable'
        assert calls[0]['native'] and calls[-1]['commit']
        assert len(links) == (len(expected) if prior == 'removed' else 0)
        assert all(p.read_bytes() == data for p, data in expected.items())
        assert t.restore(key, con=con, settings=settings, sources=sources, host=Door())['conversations'][0]['outcome'] == 'already-restored'
    finally:
        con.close()
        base.close()


def test_managed_restore_conflict_after_begin_writes_no_native_or_run_file(tmp_path, native_vocab):
    import shutil
    base = NeonHostFixture(tmp_path)
    con, settings, sources, pins, wf = archive_neon(tmp_path, base)
    key = 'antigravity:' + base.eid
    row = dict(con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone())
    t._write_originals(con, settings, row, [key], sources=sources, host=base)
    shutil.rmtree(base.exec_root)
    changed = base.native_root / 'conversations' / (base.native_id + '.db')
    changed.write_bytes(b'new use after the original')
    base.forgotten_map[base.eid] = {'at': MS, 'pending': False, 'decider': {'kind': 'history'}}
    calls = []

    class Door:
        def call(self, method, **params):
            if method == 'health':
                health = base.call(method, **params)
                health['antigravity_operations'].append('forget_native')
                return health
            if method == 'reinstate':
                calls.append(params)
                return {'restore': str(uuid.uuid4()), 'prior': 'released'}
            return base.call(method, **params)
    try:
        result = t.restore(key, con=con, settings=settings, sources=sources, host=Door())
        assert result['conversations'][0]['outcome'] == 'conflict'
        assert len(calls) == 1 and not base.exec_root.exists()
        assert changed.read_bytes() == b'new use after the original'
    finally:
        con.close()
        base.close()


def test_native_only_door_now_and_restore_use_host_verbs(tmp_path, native_vocab):
    con, settings, sources, base, adapter = native_env(tmp_path)
    cid, path = own_file(sources, 1)
    before = path.read_bytes()
    try:
        held = t.trim_one(adapter.native_prefix + cid, con=con, settings=settings, sources=sources,
                          host=base, print_report=False)
        assert held['skipped'] and path.read_bytes() == before
        removed = t.trim_one(adapter.native_prefix + cid, now=True, con=con, settings=settings,
                             sources=sources, host=base, print_report=False)
        assert removed['deleted'] == [adapter.native_prefix + cid]
        assert path.read_bytes() == before, 'History does not delete native files'
        path.unlink()  # The host double's completed removal, on fixture files only.
        calls, rid = [], str(uuid.uuid4())

        class Door:
            def call(self, method, **params):
                if params.get('operation') != 'restore_native':
                    return base.call(method, **params)
                calls.append(params)
                if 'begin' in params:
                    assert not path.exists()
                    return {'restore': rid, 'prior': 'removed'}
                assert params['commit'] == {'restore': rid} and path.read_bytes() == before
                return {'restored': True}

        restored = t.restore(adapter.native_prefix + cid, con=con, settings=settings, sources=sources, host=Door())
        assert restored['conversations'][0]['outcome'] == 'restored', restored
        assert len(calls) == 2 and 'begin' in calls[0] and 'commit' in calls[1]
    finally:
        con.close()


@pytest.mark.parametrize('number', [None, 'old', True, 2.5, [], {}])
def test_malformed_conductor_registry_number_does_not_abort_plan(trim_env, monkeypatch, number):
    e = trim_env
    ids = active_program(e, monkeypatch)
    old = next(r for r in e.sources.records if r['execution_id'] == ids['old_conductor'])
    old['labels']['registry_n'] = number
    result = t.plan(MS, con=e.con, sources=e.sources, host=e.host, pins=e.pins,
                    workflowy_factory=lambda: e.wf, programs=['ACTIVE'])
    assert not result['source_failures']
    rows = trim_rows(result)
    assert rows['claude:' + ids['conductor']]['reason'] == "the program's newest Conductor"


def test_unrelated_loose_inventory_failure_does_not_hold_selected_program(trim_env):
    e = trim_env
    original = e.sources.host_list

    def selected(**selector):
        if selector.get('all'):
            raise OSError('loose inventory fixture unavailable')
        return original(**selector)
    e.sources.host_list = selected
    result = e.plan()
    assert {CC, OC} <= set(result['eligible'])


@pytest.mark.parametrize('retention_rules_enabled', [False, True])
def test_write_plan_retains_newest_exact_files_independently_of_retention_rules(retention_rules_enabled):
    settings = replace(h.oc_history_settings.load(), trim_enabled=True, trim_plans_keep=3,
                       retention_rules_enabled=retention_rules_enabled)
    folder = Path(settings.archive_path).parent
    folder.mkdir(parents=True)
    prior = []
    for days in range(5, 0, -1):
        stamp = datetime.fromtimestamp(MS / 1000 - days * DAY, timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
        path = folder / f'prune-plan-{stamp}.json'
        path.write_bytes(b'older plan\n')
        # Filename time, not modification time, determines which plans are newest.
        os.utime(path, (MS / 1000 + days * DAY,) * 2)
        prior.append(path)
    evidence = {'archive.sqlite3': b'archive bytes', 'history-operations.log': b'permanent receipt\n',
                'history-operations-legacy.log.gz': b'preserved archive', 'history.log': b'diagnostics\n',
                'prune-plan-keep.json': b'not an exact plan',
                'prune-plan-20000101T000000.000000Z.json.bak': b'backup bytes',
                '.prune-plan-20000101T000000.000000Z.json.tmp': b'temporary bytes'}
    for name, data in evidence.items():
        (folder / name).write_bytes(data)
    directory = folder / 'prune-plan-20000101T000000.000000Z.json'
    directory.mkdir()
    nested = directory / 'prune-plan-20000102T000000.000000Z.json'
    nested.write_bytes(b'nested plan')
    link = folder / 'prune-plan-20000103T000000.000000Z.json'
    link.symlink_to(folder / 'archive.sqlite3')
    plan = {'created_at': MS, 'note': 'unchanged plan é'}

    written = Path(t._write_plan(plan, settings))

    plans = sorted(p for p in folder.iterdir()
                   if h.TRIM_PLAN_RE.fullmatch(p.name) and p.is_file() and not p.is_symlink())
    assert plans == prior[-2:] + [written]
    assert written.read_bytes() == (h.compact(plan) + '\n').encode()
    assert all(p.read_bytes() == b'older plan\n' for p in prior[-2:])
    assert all((folder / name).read_bytes() == data for name, data in evidence.items())
    assert directory.is_dir() and nested.read_bytes() == b'nested plan'
    assert link.is_symlink() and link.read_bytes() == evidence['archive.sqlite3']


@pytest.mark.parametrize('trim_enabled,keep', [(False, 3), (True, None)])
def test_write_plan_without_enabled_trim_and_configured_count_does_not_list(monkeypatch, trim_enabled, keep):
    settings = types.SimpleNamespace(archive_path=h.oc_history_settings.load().archive_path,
                                     trim_enabled=trim_enabled, retention_rules_enabled=True)
    if keep is not None:
        settings.trim_plans_keep = keep

    def forbidden(*args, **kwargs):
        pytest.fail('plan rotation requires enabled trim and a configured count')
    monkeypatch.setattr(t.os, 'scandir', forbidden)

    plan = {'created_at': MS}
    written = Path(t._write_plan(plan, settings))
    assert written.read_bytes() == (h.compact(plan) + '\n').encode()


def test_write_plan_protects_own_plan_when_newer_plans_already_exist():
    settings = replace(h.oc_history_settings.load(), trim_enabled=True, trim_plans_keep=3,
                       retention_rules_enabled=False)
    folder = Path(settings.archive_path).parent
    folder.mkdir(parents=True)
    newer = []
    for days in range(1, 5):
        stamp = datetime.fromtimestamp(MS / 1000 + days * DAY, timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
        path = folder / f'prune-plan-{stamp}.json'
        path.write_bytes(b'newer plan\n')
        newer.append(path)

    written = Path(t._write_plan({'created_at': MS}, settings))

    assert written.exists() and not newer[0].exists()
    assert sorted(folder.iterdir()) == [written] + newer[-3:]


@pytest.mark.parametrize('failure', ['list', 'remove'])
def test_write_plan_cleanup_oserror_logs_without_failing(monkeypatch, failure):
    settings = replace(h.oc_history_settings.load(), trim_enabled=True, trim_plans_keep=3,
                       retention_rules_enabled=False)
    folder = Path(settings.archive_path).parent
    folder.mkdir(parents=True)
    old = folder / 'prune-plan-20000101T000000.000000Z.json'
    old.write_bytes(b'old plan\n')
    for day in (2, 3):
        (folder / f'prune-plan-2000010{day}T000000.000000Z.json').write_bytes(b'other plan\n')
    receipt = folder / 'history-operations.log'
    receipt.write_bytes(b'previous receipt\n')
    logged = []
    history_log = h.history_log

    def log(message, cfg):
        logged.append((message, cfg))
        history_log(message, cfg)

    def denied(*args, **kwargs):
        raise OSError('cleanup denied')

    monkeypatch.setattr(h, 'history_log', log)
    if failure == 'list':
        monkeypatch.setattr(t.os, 'scandir', denied)
    else:
        monkeypatch.setattr(Path, 'unlink', denied)
    plan = {'created_at': MS}

    written = Path(t._write_plan(plan, settings))

    assert written.read_bytes() == (h.compact(plan) + '\n').encode()
    assert old.read_bytes() == b'old plan\n'
    assert len(logged) == 1 and logged[0][1] is settings
    assert f'trim plan retention: could not {failure} ' in logged[0][0]
    assert 'cleanup denied' in logged[0][0]
    assert receipt.read_bytes().startswith(b'previous receipt\n')
    assert logged[0][0].encode() in receipt.read_bytes()


def _ok_refs(sessions=()):
    return {'ok': True, 'error': None, 'coverage': {'store': 'ok'},
            'data': {'sessions': list(sessions), 'by_source': {}}}


def test_plan_holds_every_row_when_active_references_are_unreadable(trim_env):
    e = trim_env
    answer = {'ok': True, 'error': {'code': 'unknown_coverage', 'message': 'missing required tables: meta_legs'},
              'coverage': {'store': 'silent'}, 'data': {'sessions': []}}
    plan = e.plan(active_refs=answer)
    assert plan['eligible'] == []
    rows = trim_rows(plan)
    assert rows and all(row['rule'] == 'R3' for row in rows.values())
    assert any(f['source'] == 'room-active-refs' for f in plan['source_failures'])


def test_plan_holds_a_referenced_session(trim_env):
    e = trim_env
    eid = CC.removeprefix('claude:')
    plan = e.plan(active_refs=_ok_refs([eid]))
    row = trim_rows(plan)[CC]
    assert row['rule'] == 'R3' and row['blocked_by'] == eid
    assert OC in plan['eligible']


def test_plan_holds_a_session_with_an_open_escalation(trim_env, monkeypatch):
    e = trim_env
    eid = CC.removeprefix('claude:')
    original = e.host.call

    def call(method, *args, **kwargs):
        answer = original(method, *args, **kwargs)
        if method == 'health':
            answer = dict(answer, open_escalations=1, open_escalation_sessions=[eid])
        return answer

    monkeypatch.setattr(e.host, 'call', call)
    plan = e.plan()
    assert CC not in plan['eligible'] and OC in plan['eligible']
    assert trim_rows(plan)[CC]['reason'] == 'an open escalation'


def test_plan_holds_every_row_when_escalation_state_is_unreadable(trim_env, monkeypatch):
    e = trim_env
    original = e.host.call

    def call(method, *args, **kwargs):
        answer = original(method, *args, **kwargs)
        if method == 'health':
            answer = dict(answer)
            answer['open_escalations'] = 'many'
        return answer

    monkeypatch.setattr(e.host, 'call', call)
    plan = e.plan()
    assert plan['eligible'] == []
    assert all(row['rule'] == 'R3' for row in trim_rows(plan).values())
    assert any(f['source'] == 'host-escalations' for f in plan['source_failures'])


def test_plan_recheck_holds_a_session_referenced_after_planning(trim_env):
    e = trim_env
    eid = CC.removeprefix('claude:')
    plan = e.plan(recheck_key=CC, active_refs=_ok_refs([eid]))
    assert plan['eligible'] == []
    assert trim_rows(plan)[CC]['reason'] == 'an active session reference (open item, leg or tenure)'


def test_plan_holds_a_recent_first_launch_with_older_activity(trim_env):
    e = trim_env
    rec = e.sources.records[0]
    rec.update(program=None, labels={'title': 'free worker'}, last_activity_at=MS / 1000.0 - 8 * DAY,
               first_launched_at=MS / 1000.0 - 60)
    held = e.plan()
    assert CC not in held['eligible']
    assert trim_rows(held)[CC]['reason'] == 'active within the last 7 days'

    rec['first_launched_at'] = MS / 1000.0 - 8 * DAY
    after = e.plan()
    assert CC in after['eligible']


def test_plan_holds_a_recently_launched_sealed_program_member(trim_env):
    e = trim_env
    e.sources.records[0]['first_launched_at'] = MS / 1000.0 - 60
    held = e.plan()
    assert CC not in held['eligible']
    assert trim_rows(held)[CC]['reason'] == 'launched within the last 7 days'


@pytest.mark.parametrize('health', [
    {'open_escalations': 1, 'open_escalation_sessions': []},
    {'open_escalations': 1, 'open_escalation_sessions': ['cc-a', 'cc-b']},
    {'open_escalations': 2, 'open_escalation_sessions': ['cc-a', 'cc-b', 'cc-c']},
])
def test_escalation_state_rejects_inconsistent_health(health):
    assert t._escalation_state(health)[1]


def test_escalation_state_accepts_more_escalations_than_named_sessions():
    sessions, error = t._escalation_state({'open_escalations': 3,
                                           'open_escalation_sessions': ['cc-a']})
    assert error is None and sessions == {'cc-a'}
