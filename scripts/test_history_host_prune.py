"""Targeted tests for 15-minute host DB pruning (history_host_prune) and forgotten-Neon capture skip."""
from dataclasses import replace
import json
from pathlib import Path

import pytest

import history_host_prune as hp
import oc_history as h
from test_oc_history import CC, MS, FakeTelemetry, archive_env, isolated_settings  # noqa: F401
from test_oc_history_neon_s2 import NeonHostFixture, NeonSources, archive_neon, seed_mark_store


@pytest.fixture(autouse=True)
def _seed_prog_and_mark_cutovers():
    """Isolated engine store behaves as a post-cutover deployment for seal-ledger and mark reads."""
    from engine.prog import ProgRecords
    from engine.store import Store
    with Store.open() as store:
        ProgRecords.ensure(store)
        ProgRecords(store).mark_migrated()
    seed_mark_store()


@pytest.fixture(autouse=True)
def _active_reference_seam(monkeypatch):
    """These tests exercise the host gate, not Room's query: an injected answer says nothing is referenced."""
    real = hp.trim._active_session_references

    def helper(active_refs=None):
        if active_refs is not None:
            return real(active_refs)
        return {'ok': True, 'error': None, 'coverage': {'store': 'ok'},
                'data': {'sessions': [], 'by_source': {
                    'conductor_items': [], 'open_legs': [], 'open_tenures': []}}}

    monkeypatch.setattr(hp.trim, '_active_session_references', helper)


@pytest.fixture(autouse=True)
def _escalation_health_fields(monkeypatch):
    """The host double's health carries the new escalation fields the gate validates."""
    original = NeonHostFixture.call

    def call(self, method, *args, _original=original, **kwargs):
        answer = _original(self, method, *args, **kwargs)
        if method == 'health' and isinstance(answer, dict):
            answer.setdefault('open_escalations', 0)
            answer.setdefault('open_escalation_sessions', [])
        return answer

    monkeypatch.setattr(NeonHostFixture, 'call', call)


def _no_holds():
    return {
        'pins': type('P', (), {'standing': staticmethod(lambda: {'state': 'ok', 'pins': {}, 'path': '', 'detail': ''})})(),
        'ledger': {},
        'keeps': {'conversations': {}, 'targets': [], 'error': None},
        'relay': set(),
        'persisted': set(),
    }


def _archive_neon_compact_only(tmp_path, neon_host):
    """Archive a Neon session into compact History without creating a monthly export image."""
    settings = replace(h.oc_history_settings.load(), trim_enabled=True)
    sources = NeonSources(tmp_path, neon_host)
    con = h.open_archive(settings.archive_path)
    res = h.archive(con, h.Selection(all=True), sources=sources, telemetry=FakeTelemetry(), settings=settings)
    assert res['written'] == ['antigravity:' + neon_host.eid] and not res['failures']
    return con, settings, sources


def _make_fake_claude_host(state_root, rec, health=None):
    class FakeHost:
        def __init__(self):
            self.rec = rec
            self.forgotten = []
            self.health = health if health is not None else {
                'implemented': ['forget', 'hold'], 'antigravity_operations': [],
                'state_root': str(state_root),
                'forget': {'status': 'idle', 'queued': 0, 'current': None},
                'open_escalations': 0, 'open_escalation_sessions': []}

        def call(self, method, **params):
            if method == 'health':
                return dict(self.health)
            if method == 'state':
                return dict(self.rec)
            if method == 'forget':
                self.forgotten.extend(params['execution_ids'])
                self.rec['archived'] = {'at': MS, 'by': 'forget'}
                self.rec['forget_pending'] = False
                return {'accepted': list(params['execution_ids']), 'skipped': [], 'job': 'j1'}
            raise AssertionError(method)

    return FakeHost()


def _bump_neon_version(neon_host):
    """Mirror real Store.agy_forget_admit / agy_forget_finish publishing a new card version."""
    db = neon_host.store.db
    db.execute("UPDATE agy_meta SET value=CAST(value AS INTEGER)+1 WHERE key='version'")
    published = neon_host.store.agy_version()
    db.execute('UPDATE agy_versions SET version=? WHERE host_uuid=?', (published, neon_host.host_uuid))
    db.execute('UPDATE agy_cards SET version=? WHERE host_uuid=?', (published, neon_host.host_uuid))
    db.execute("UPDATE agy_meta SET value=? WHERE key='derived_version'", (str(published),))
    db.commit()


def test_archive_skips_forgotten_neon_tombstone_without_failing(tmp_path):
    neon = NeonHostFixture(tmp_path, closed=True)
    con, settings, sources, _pins, _wf = archive_neon(tmp_path, neon, sealed=False)
    try:
        ans = neon.call('forget', execution_ids=[neon.eid], decider={'kind': 'history', 'ref': 'test'})
        assert ans['accepted'] == [neon.eid]
        _bump_neon_version(neon)
        # Mirror live host refusal: events/inputs on a forgotten execution raise event_not_retained.
        sources.antigravity_reduce = lambda rec: (_ for _ in ()).throw(RuntimeError('event_not_retained'))
        # Next archive/capture pass must skip the forgotten tombstone cleanly (no event_not_retained failure).
        rep = h.archive(con, h.Selection(), sources=sources, telemetry=FakeTelemetry(), settings=settings)
        assert rep['failed'] == 0 and not rep['failures']
        assert ('antigravity:' + neon.eid) in rep.get('source_gone', [])
    finally:
        con.close()
        neon.close()


def test_archive_handles_concurrent_neon_forget_mid_capture(tmp_path):
    """If Host.forget_neon lands between antigravity_list() and antigravity_reduce(), treat as source_gone."""
    neon = NeonHostFixture(tmp_path, closed=True)
    con, settings, sources, _pins, _wf = archive_neon(tmp_path, neon, sealed=False)
    try:
        # Card in antigravity_list() is NOT yet forgotten, but host refuses reduce because forget raced ahead.
        sources.antigravity_reduce = lambda rec: (_ for _ in ()).throw(
            RuntimeError(f'Claude host antigravity: ValueError: {neon.eid} was forgotten: rows deleted'))
        rep = h.archive(con, h.Selection(), sources=sources, telemetry=FakeTelemetry(), settings=settings)
        assert rep['failed'] == 0 and not rep['failures']
        assert ('antigravity:' + neon.eid) in rep.get('source_gone', [])
    finally:
        con.close()
        neon.close()


@pytest.mark.parametrize('state', ['proved ended', 'live', 'unproven', 'stale card'])
def test_capture_missing_neon_transcript_requires_prior_copy_and_ended_proof(tmp_path, state):
    """An absent native file never supplies closure proof or replaces the existing archive."""
    neon = NeonHostFixture(tmp_path, closed=state != 'live', with_card1=state != 'unproven')
    con, settings, sources, _pins, _wf = archive_neon(tmp_path, neon, sealed=False)
    sources.projects.mkdir(parents=True, exist_ok=True)
    try:
        key = 'antigravity:' + neon.eid
        if state == 'stale card':
            neon.record['labels']['title'] = 'Changed after card publication'
            neon.store.agy_put('execution', neon.host_uuid, neon.record)
        current = next(iter(sources.antigravity_list()))
        assert h._neon_ended(current) is (state == 'proved ended')
        before = con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone()
        before_body = con.execute('SELECT * FROM bodies WHERE key=?', (key,)).fetchone()
        transcript = (neon.native_root / 'brain' / neon.native_id /
                      '.system_generated/logs/transcript_full.jsonl')
        transcript.unlink()
        # Exercise Sources.antigravity_reduce and the real shared disk parser, not a missing-file double.
        with pytest.raises(FileNotFoundError):
            sources.antigravity_reduce(current)
        report = h.capture(con, settings, sources=sources, telemetry=FakeTelemetry())
        assert report['written'] == []
        if state == 'proved ended':
            assert report['unchanged'] == 1 and report['source_gone'] == [key]
            assert report['failed'] == 0 and report['failures'] == []
        else:
            assert report['unchanged'] == 0 and not report.get('source_gone')
            assert report['failed'] == 1 and report['failures'][0]['key'] == key
            assert 'transcript_full.jsonl' in report['failures'][0]['reason']
        assert con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone() == before
        assert con.execute('SELECT * FROM bodies WHERE key=?', (key,)).fetchone() == before_body
    finally:
        con.close()
        neon.close()


def test_capture_missing_neon_transcript_without_prior_copy_still_fails(tmp_path):
    neon = NeonHostFixture(tmp_path, closed=True)
    seed_mark_store()
    settings = h.oc_history_settings.load()
    sources = NeonSources(tmp_path, neon)
    sources.projects.mkdir(parents=True, exist_ok=True)
    con = h.open_archive(settings.archive_path)
    try:
        current = next(iter(sources.antigravity_list()))
        assert h._neon_ended(current)
        (neon.native_root / 'brain' / neon.native_id /
         '.system_generated/logs/transcript_full.jsonl').unlink()
        report = h.capture(con, settings, sources=sources, telemetry=FakeTelemetry())
        assert report['failed'] == 1 and report['unchanged'] == 0
        assert report['failures'][0]['key'] == 'antigravity:' + neon.eid
        assert not report.get('source_gone') and report['written'] == []
        assert con.execute('SELECT count(*) FROM sessions').fetchone()[0] == 0
    finally:
        con.close()
        neon.close()


def test_capture_missing_neon_transcript_closed_at_setup_is_gone_without_prior_copy(tmp_path):
    """The host closed it at setup (attested setup_failed) before its native prompt writer ran: nothing to capture."""
    neon = NeonHostFixture(tmp_path, closed=True)
    neon.record['close']['decider'] = {'kind': 'collector', 'ref': 'setup_failed', 'attested': True}
    neon.store.agy_put('execution', neon.host_uuid, neon.record)
    neon.publish()
    seed_mark_store()
    settings = h.oc_history_settings.load()
    sources = NeonSources(tmp_path, neon)
    sources.projects.mkdir(parents=True, exist_ok=True)
    con = h.open_archive(settings.archive_path)
    try:
        key = 'antigravity:' + neon.eid
        current = next(iter(sources.antigravity_list()))
        assert h._neon_ended(current) and h._neon_closed_at_setup(current)
        (neon.native_root / 'brain' / neon.native_id /
         '.system_generated/logs/transcript_full.jsonl').unlink()
        report = h.capture(con, settings, sources=sources, telemetry=FakeTelemetry())
        assert report['failed'] == 0 and report['failures'] == []
        assert report['source_gone'] == [key] and report['written'] == []
        assert con.execute('SELECT count(*) FROM sessions').fetchone()[0] == 0
    finally:
        con.close()
        neon.close()


def test_verified_require_export_false_validates_compact_history_without_monthly_image(tmp_path):
    neon = NeonHostFixture(tmp_path, closed=True)
    con, settings, sources = _archive_neon_compact_only(tmp_path, neon)
    try:
        key = 'antigravity:' + neon.eid
        ok_strict, reason_strict = h.verified(key, con=con, settings=settings, sources=sources, require_export=True)
        assert not ok_strict and reason_strict == 'export-missing'
        ok_compact, reason_compact = h.verified(key, con=con, settings=settings, sources=sources, require_export=False)
        assert ok_compact and reason_compact == 'ok'
    finally:
        con.close()
        neon.close()


def test_host_prune_relaxes_r2_for_closed_neon_in_running_program_and_observes_completion(tmp_path):
    neon = NeonHostFixture(tmp_path, closed=True)
    con, settings, sources = _archive_neon_compact_only(tmp_path, neon)
    try:
        key = 'antigravity:' + neon.eid
        card = neon.call('antigravity', operation='card', execution_id=neon.eid)['card']
        act_ms = h.stamp_ms(card.get('recency') or card.get('last_input_at') or card.get('updated_at'))
        assert act_ms is not None

        # Within 30-minute usage-ingest grace -> held.
        within = hp.prune_host(con=con, settings=settings, sources=sources, host=neon,
                               now=int(act_ms + 10 * 60 * 1000), dry_run=True, **_no_holds())
        assert key not in within['eligible']
        assert within['held_by_reason'].get('antigravity:within-grace') == 1

        # Tick 1 (wait=False, past 30-min grace, in an UNSEALED running program -> R2 relaxed):
        # writes verified full original, calls Host.forget_neon, records pending while host deletes.
        tick1 = hp.prune_host(con=con, settings=settings, sources=sources, host=neon,
                              now=int(act_ms + 45 * 60 * 1000), dry_run=False, wait=False, **_no_holds())
        assert tick1['state'] == 'ok' and not tick1['failures']
        assert tick1['counts_by_bucket'] == {'neon_closed': 1}
        assert tick1['admitted'] == [key]
        assert len(tick1['pending']) == 1 and tick1['pending'][0]['key'] == key
        assert len(tick1['originals']) == 1 and Path(tick1['originals'][0]['path']).is_file()
        assert neon.eid in neon.forgotten_map and neon.forgotten_map[neon.eid]['pending'] is True
        assert con.execute('SELECT pruned_at FROM sessions WHERE key=?', (key,)).fetchone()[0] is None

        # Host background deleter finishes clearing pending -> Tick 2 observes completion and stamps pruned_at.
        neon.forgotten_map[neon.eid]['pending'] = False
        _bump_neon_version(neon)
        tick2 = hp.prune_host(con=con, settings=settings, sources=sources, host=neon,
                              now=int(act_ms + 60 * 60 * 1000), dry_run=False, wait=False, **_no_holds())
        assert tick2['state'] == 'ok' and not tick2['failures']
        assert tick2['deleted'] == [key]
        assert tick2['admitted'] == []
        assert con.execute('SELECT pruned_at FROM sessions WHERE key=?', (key,)).fetchone()[0] is not None
    finally:
        con.close()
        neon.close()


def test_host_prune_never_touches_open_starred_manager_or_persisted_neon(tmp_path):
    # Open Neon session -> never touched.
    neon_open = NeonHostFixture(tmp_path / 'open', closed=False)
    con, settings, sources = _archive_neon_compact_only(tmp_path / 'open', neon_open)
    try:
        key = 'antigravity:' + neon_open.eid
        res = hp.prune_host(con=con, settings=settings, sources=sources, host=neon_open,
                            now=MS + 86400000, dry_run=False, **_no_holds())
        assert key not in res['eligible'] and not res['admitted']
        assert neon_open.eid not in neon_open.forgotten_map
    finally:
        con.close()
        neon_open.close()

    # Session-starred, persisted, and Manager Neon sessions -> held.
    neon_star = NeonHostFixture(tmp_path / 'star', closed=True)
    con, settings, sources = _archive_neon_compact_only(tmp_path / 'star', neon_star)
    try:
        key = 'antigravity:' + neon_star.eid
        holds = _no_holds()
        holds['pins'] = type('P', (), {'standing': staticmethod(
            lambda: {'state': 'ok', 'pins': {'session:' + key: {'pinned_at': MS}}, 'path': '', 'detail': ''})})()
        res_star = hp.prune_host(con=con, settings=settings, sources=sources, host=neon_star,
                                 now=MS + 86400000, dry_run=True, **holds)
        assert key not in res_star['eligible'] and res_star['held_by_reason'].get('antigravity:session-starred') == 1

        holds_persist = _no_holds()
        holds_persist['persisted'] = {'ABC123'}
        res_persist = hp.prune_host(con=con, settings=settings, sources=sources, host=neon_star,
                                    now=MS + 86400000, dry_run=True, **holds_persist)
        assert key not in res_persist['eligible'] and res_persist['held_by_reason'].get('antigravity:oc-persist') == 1
    finally:
        con.close()
        neon_star.close()

    neon_mgr = NeonHostFixture(tmp_path / 'mgr', role='manager', closed=True)
    con, settings, sources = _archive_neon_compact_only(tmp_path / 'mgr', neon_mgr)
    try:
        key = 'antigravity:' + neon_mgr.eid
        res_mgr = hp.prune_host(con=con, settings=settings, sources=sources, host=neon_mgr,
                                now=MS + 86400000, dry_run=True, **_no_holds())
        assert key not in res_mgr['eligible'] and res_mgr['held_by_reason'].get('antigravity:manager-or-conductor') == 1
    finally:
        con.close()
        neon_mgr.close()


def test_host_prune_claude_buckets_orphan_sealed_free_and_intact_unsealed(archive_env, tmp_path):
    e = archive_env
    settings = replace(h.oc_history_settings.load(), trim_enabled=True)
    state_root = tmp_path / 'host_state'
    state_root.mkdir()
    sid = CC.removeprefix('claude:cc-')
    h.archive(e.con, h.Selection(), sources=e.sources, telemetry=e.telemetry, settings=settings)

    run_dir = state_root / sid / 'g000001'
    run_dir.mkdir(parents=True)
    (run_dir / 'stdout.bin').write_bytes(b'{}')
    (run_dir / 'prompt.md').write_text('hi')
    rec = {
        'execution_id': 'cc-' + sid, 'native_uuid': sid, 'state': 'exited', 'owner': 'gone',
        'owner_gone_proved': True, 'process_exit_observed': True,
        'role': 'worker', 'cwd': str(tmp_path), 'run_dir': str(run_dir),
        'native_transcript_path_expected': str(e.path),
        'program': '[ap:PROG01]',
        'labels': {'program': '[ap:PROG01]', 'program_core': 'PROG01', 'title': 'worker'},
        'last_activity_at': MS / 1000.0 - 7200,
    }
    e.sources.host_list = lambda **kw: [dict(rec)]
    e.sources.antigravity_list = lambda **kw: []
    host = _make_fake_claude_host(state_root, rec)

    # 1. Intact stdout.bin in unsealed running program -> KEPT.
    res_intact = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                               now=MS, dry_run=True, **_no_holds())
    assert CC not in res_intact['eligible']
    assert res_intact['held_by_reason'].get('claude:unsealed-intact-kept') == 1

    # 2. Sealed program with Keep/star -> HELD; sealed plain past grace -> ELIGIBLE (claude_sealed_plain).
    holds_sealed = _no_holds()
    holds_sealed['ledger'] = {'PROG01': {'core': 'PROG01', 'sealed_at': MS - 86400000}}
    holds_sealed_star = dict(holds_sealed)
    holds_sealed_star['pins'] = type('P', (), {'standing': staticmethod(
        lambda: {'state': 'ok', 'pins': {'program:PROG01': {'pinned_at': MS, 'mark': 'keep'}}, 'path': '', 'detail': ''})})()
    res_skeep = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                              now=MS, dry_run=True, **holds_sealed_star)
    assert CC not in res_skeep['eligible']
    assert res_skeep['held_by_reason'].get('claude:sealed-program-keep') == 1

    res_splain = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                               now=MS, dry_run=True, **holds_sealed)
    assert res_splain['eligible'] == [CC]
    assert res_splain['counts_by_bucket'] == {'claude_sealed_plain': 1}

    # 3. Freestanding worker -> HELD within 60-min grace, ELIGIBLE (claude_free_worker) past 60-min grace.
    rec_free = dict(rec, program=None, labels={'title': 'free worker'}, last_activity_at=MS / 1000.0 - 600)
    e.sources.host_list = lambda **kw: [dict(rec_free)]
    res_fgrace = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                               now=MS, dry_run=True, **_no_holds())
    assert res_fgrace['held_by_reason'].get('claude:free-within-grace') == 1

    rec_free['last_activity_at'] = MS / 1000.0 - 7200
    e.sources.host_list = lambda **kw: [dict(rec_free)]
    res_free = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                             now=MS, dry_run=True, **_no_holds())
    assert res_free['counts_by_bucket'] == {'claude_free_worker': 1}

    # 4. Missing raw (stdout.bin & prompt.md gone) in unsealed program -> ORPHAN ELIGIBLE & FORGOTTEN!
    e.sources.host_list = lambda **kw: [dict(rec)]
    (run_dir / 'stdout.bin').unlink()
    (run_dir / 'prompt.md').unlink()
    res_orphan = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                               now=MS, dry_run=False, wait=True, **_no_holds())
    assert res_orphan['state'] == 'ok' and not res_orphan['failures']
    assert res_orphan['counts_by_bucket'] == {'claude_orphan_missing_raw': 1}
    assert res_orphan['admitted'] == [CC] and res_orphan['deleted'] == [CC]
    assert host.forgotten == ['cc-' + sid]
    assert len(res_orphan['originals']) == 1 and Path(res_orphan['originals'][0]['path']).is_file()


def test_capture_invokes_host_prune_only_when_trim_enabled_and_run_after_capture_handles_busy_and_halt(
        archive_env, monkeypatch, capsys):
    e = archive_env
    called = []
    monkeypatch.setattr(h, 'Sources', lambda: e.sources)
    monkeypatch.setattr(h, 'Telemetry', lambda metrics: e.telemetry)
    monkeypatch.setattr(hp, 'run_after_capture', lambda s: (called.append(s.trim_enabled), {'state': 'ok', 'deleted': 0})[1])

    # trim_enabled=False (default in isolated_settings) -> never calls run_after_capture.
    assert h.main(['capture']) == 0
    assert called == []
    out_off = json.loads(capsys.readouterr().out.strip().removeprefix('history capture '))
    assert 'host_prune' not in out_off

    # trim_enabled=True -> invokes run_after_capture after capture completes.
    orig_load = h.oc_history_settings.load
    monkeypatch.setattr(h.oc_history_settings, 'load', lambda: replace(orig_load(), trim_enabled=True))
    assert h.main(['capture']) == 0
    assert called == [True]
    out_on = json.loads(capsys.readouterr().out.strip().removeprefix('history capture '))
    assert out_on['host_prune'] == {'state': 'ok', 'deleted': 0}

    # run_after_capture skips cleanly on tripwire halt and on HistoryBusy without raising.
    settings = replace(orig_load(), trim_enabled=True)
    monkeypatch.undo()
    monkeypatch.setattr(h, 'tripwire_halt', lambda: 'tripwire halted (test)')
    skipped_halt = hp.run_after_capture(settings)
    assert skipped_halt['state'] == 'skipped' and 'tripwire' in skipped_halt['reason']

    monkeypatch.setattr(h, 'tripwire_halt', lambda: None)
    busy_err = h.HistoryBusy({'verb': 'sweep', 'pid': 123, 'since': '2026-12-11T00:00:00Z'})
    monkeypatch.setattr(hp, 'prune_host', lambda **kw: (_ for _ in ()).throw(busy_err))
    skipped_busy = hp.run_after_capture(settings)
    assert skipped_busy['state'] == 'skipped' and 'holds the History lock' in skipped_busy['reason']


def test_observe_and_mark_batches_mark_pruned_into_single_transaction(archive_env, monkeypatch):
    e = archive_env
    settings = h.oc_history_settings.load()
    h.archive(e.con, h.Selection(), sources=e.sources, telemetry=e.telemetry, settings=settings)
    calls = []
    real_mark = hp.trim._mark_pruned

    def spy_mark(con, keys):
        calls.append(list(keys))
        return real_mark(con, keys)

    monkeypatch.setattr(hp.trim, '_mark_pruned', spy_mark)
    adapter = type('A', (), {'observe': staticmethod(lambda row: True)})()
    result = {'deleted': [], 'pending': [], 'failures': []}
    pairs = [
        ({'key': CC, 'backend': 'claude'}, [CC]),
        ({'key': 'claude:cc-22222222-2222-4333-8444-555555555555', 'backend': 'claude'},
         ['claude:cc-22222222-2222-4333-8444-555555555555']),
    ]
    hp._observe_and_mark(e.con, settings, pairs, {'claude': adapter}, result, 'pending')
    assert len(calls) == 1
    assert calls[0] == [CC, 'claude:cc-22222222-2222-4333-8444-555555555555']
    assert result['deleted'] == [CC]
    assert not result['failures'] and not result['pending']


_REAL_ACTIVE_REFERENCES = hp.trim._active_session_references


def _ok_refs(sessions=()):
    return {'ok': True, 'error': None, 'coverage': {'store': 'ok'},
            'data': {'sessions': list(sessions), 'by_source': {}}}


def test_prune_reads_room_active_references_by_default(archive_env, tmp_path, monkeypatch):
    """The production path opens Room itself; an open conductor item holds its session."""
    e, settings, host, rec, run_dir = _claude_prune_fixture(archive_env, tmp_path)
    from engine.store import Store
    with Store.open() as store:
        for table, owner, columns in (
                ('prog_conductor_items', 'prog', 'session_id TEXT, socket_ap TEXT, status TEXT'),
                ('meta_legs', 'meta', 'socket TEXT, execution_id TEXT, worker TEXT, status TEXT'),
                ('meta_sessions', 'meta', 'id TEXT, socket TEXT'),
                ('seats_tenures', 'seats', 'session TEXT, state TEXT')):
            store.schema(owner + '.references' + table.removeprefix('prog_'), (f'CREATE TABLE {table} ({columns})',))
        with store.write('prog') as tx:
            tx.execute("INSERT INTO prog_conductor_items VALUES (?, NULL, 'open')", (rec['execution_id'],))
    monkeypatch.setattr(hp.trim, '_active_session_references', _REAL_ACTIVE_REFERENCES)
    result = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                           now=MS, dry_run=True, **_no_holds())
    assert CC not in result['eligible']
    assert result['held_by_reason'].get('claude:active-session-reference') == 1


def _claude_prune_fixture(archive_env, tmp_path):
    """A sealed-fixture Claude record with a real run folder and a fake host."""
    e = archive_env
    settings = replace(h.oc_history_settings.load(), trim_enabled=True)
    state_root = tmp_path / 'host_state'
    state_root.mkdir()
    sid = CC.removeprefix('claude:cc-')
    h.archive(e.con, h.Selection(), sources=e.sources, telemetry=e.telemetry, settings=settings)
    run_dir = state_root / sid / 'g000001'
    run_dir.mkdir(parents=True)
    (run_dir / 'stdout.bin').write_bytes(b'{}')
    (run_dir / 'prompt.md').write_text('hi')
    rec = {
        'execution_id': 'cc-' + sid, 'native_uuid': sid, 'state': 'exited', 'owner': 'gone',
        'owner_gone_proved': True, 'process_exit_observed': True,
        'role': 'worker', 'cwd': str(tmp_path), 'run_dir': str(run_dir),
        'native_transcript_path_expected': str(e.path),
        'program': '[ap:PROG01]',
        'labels': {'program': '[ap:PROG01]', 'program_core': 'PROG01', 'title': 'worker'},
        'last_activity_at': MS / 1000.0 - 7200,
    }
    e.sources.host_list = lambda **kw: [dict(rec)]
    e.sources.antigravity_list = lambda **kw: []
    host = _make_fake_claude_host(state_root, rec)
    return e, settings, host, rec, run_dir


def test_prune_refuses_when_active_session_references_are_unreadable(tmp_path):
    neon = NeonHostFixture(tmp_path, closed=True)
    con, settings, sources = _archive_neon_compact_only(tmp_path, neon)
    try:
        bad = {'ok': True, 'error': {'code': 'unknown_coverage', 'message': 'missing required tables: meta_legs'},
               'coverage': {'store': 'silent'}, 'data': {'sessions': []}}
        with pytest.raises(RuntimeError, match='active session references unreadable'):
            hp.prune_host(con=con, settings=settings, sources=sources, host=neon,
                          now=MS + 86400000, dry_run=True, active_refs=bad, **_no_holds())
    finally:
        con.close()
        neon.close()


def test_prune_refuses_when_host_escalation_state_is_unreadable(tmp_path):
    neon = NeonHostFixture(tmp_path, closed=True)
    con, settings, sources = _archive_neon_compact_only(tmp_path, neon)
    try:
        class NoEscalation:
            def call(self, method, **params):
                answer = neon.call(method, **params)
                if method == 'health':
                    answer = dict(answer)
                    answer.pop('open_escalations', None)
                    answer.pop('open_escalation_sessions', None)
                return answer

        with pytest.raises(RuntimeError, match='host escalation state unreadable'):
            hp.prune_host(con=con, settings=settings, sources=sources, host=NoEscalation(),
                          now=MS + 86400000, dry_run=True, **_no_holds())
    finally:
        con.close()
        neon.close()


def test_prune_holds_a_referenced_or_escalated_claude_session(archive_env, tmp_path):
    e, settings, host, rec, run_dir = _claude_prune_fixture(archive_env, tmp_path)
    eid = rec['execution_id']
    ledger = {'PROG01': {'core': 'PROG01', 'sealed_at': MS - 86400000}}
    holds = _no_holds()
    holds['ledger'] = ledger

    referenced = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                               now=MS, dry_run=True, active_refs=_ok_refs([eid]), **holds)
    assert CC not in referenced['eligible']
    assert referenced['held_by_reason'].get('claude:active-session-reference') == 1

    host.health.update(open_escalations=1, open_escalation_sessions=[eid])
    escalated = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                              now=MS, dry_run=True, active_refs=_ok_refs(), **holds)
    assert CC not in escalated['eligible']
    assert escalated['held_by_reason'].get('claude:open-escalation') == 1


def test_prune_holds_a_recent_first_launch_with_older_activity(archive_env, tmp_path):
    e, settings, host, rec, run_dir = _claude_prune_fixture(archive_env, tmp_path)
    rec.update(program=None, labels={'title': 'free worker'}, role='worker',
               last_activity_at=MS / 1000.0 - 7200, first_launched_at=MS / 1000.0 - 60)
    held = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                         now=MS, dry_run=True, **_no_holds())
    assert CC not in held['eligible']
    assert held['held_by_reason'].get('claude:free-within-grace') == 1

    rec['first_launched_at'] = MS / 1000.0 - 7200
    eligible = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                             now=MS, dry_run=True, **_no_holds())
    assert eligible['counts_by_bucket'] == {'claude_free_worker': 1}


def test_prune_holds_a_recent_missing_raw_claude_orphan_launch(archive_env, tmp_path):
    e, settings, host, rec, run_dir = _claude_prune_fixture(archive_env, tmp_path)
    (run_dir / 'stdout.bin').unlink()
    (run_dir / 'prompt.md').unlink()
    rec['first_launched_at'] = MS / 1000.0 - 60
    held = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                         now=MS, dry_run=True, **_no_holds())
    assert CC not in held['eligible']
    assert held['held_by_reason'].get('claude:orphan-within-launch-grace') == 1

    rec['first_launched_at'] = MS / 1000.0 - 7200
    eligible = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                             now=MS, dry_run=True, **_no_holds())
    assert eligible['counts_by_bucket'] == {'claude_orphan_missing_raw': 1}


def test_prune_holds_a_recently_launched_sealed_program_member(archive_env, tmp_path):
    e, settings, host, rec, run_dir = _claude_prune_fixture(archive_env, tmp_path)
    holds = _no_holds()
    holds['ledger'] = {'PROG01': {'core': 'PROG01', 'sealed_at': MS - 86400000}}
    rec['first_launched_at'] = MS / 1000.0 - 60
    held = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                         now=MS, dry_run=True, **holds)
    assert CC not in held['eligible']
    assert held['held_by_reason'].get('claude:sealed-within-grace') == 1

    rec['first_launched_at'] = MS / 1000.0 - 7200
    eligible = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                             now=MS, dry_run=True, **holds)
    assert eligible['counts_by_bucket'] == {'claude_sealed_plain': 1}


def test_prune_executor_rechecks_active_references_before_forget(archive_env, tmp_path):
    e, settings, host, rec, run_dir = _claude_prune_fixture(archive_env, tmp_path)
    eid, calls = rec['execution_id'], []

    def refs(active_refs=None):
        calls.append(1)
        return _ok_refs([eid] if len(calls) > 1 else [])

    (run_dir / 'stdout.bin').unlink()
    (run_dir / 'prompt.md').unlink()
    result = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=host,
                           now=MS, dry_run=False, wait=True, active_refs=refs, **_no_holds())
    assert result['admitted'] == [] and host.forgotten == []
    assert any(item['reason'] == 'an active session reference' for item in result['skipped'])


def test_prune_executor_rechecks_open_escalations_before_forget(archive_env, tmp_path):
    e, settings, host, rec, run_dir = _claude_prune_fixture(archive_env, tmp_path)
    eid = rec['execution_id']

    class Sequenced:
        def __init__(self):
            self.n = 0

        def call(self, method, **params):
            if method == 'health':
                self.n += 1
                answer = dict(host.health)
                if self.n > 1:
                    answer.update(open_escalations=1, open_escalation_sessions=[eid])
                return answer
            return host.call(method, **params)

    (run_dir / 'stdout.bin').unlink()
    (run_dir / 'prompt.md').unlink()
    result = hp.prune_host(con=e.con, settings=settings, sources=e.sources, host=Sequenced(),
                           now=MS, dry_run=False, wait=True, **_no_holds())
    assert result['admitted'] == [] and host.forgotten == []
    assert any(item['reason'] == 'an open escalation' for item in result['skipped'])

