"""Synthetic History interleavings and migrated relay references; no live sources or stores."""
import copy
from dataclasses import replace
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tarfile
import threading
import time

import pytest

import history_trim as t
import oc_history as h
from test_oc_history import (CC, MS, OC, SID, UUID, FakeSources, FakeTelemetry, append_turn,
                             archive_env, body, data_rows, export_lines, fake_oc_delete,
                             isolated_settings, jsonl, oc_info, record, trim_env)
from test_oc_history_capture import capture

REAL_RELAY_NAMED = t._relay_named


def settings():
    return h.oc_history_settings.load()


def maintenance_thread(e, *, sweep=False):
    """Each real concurrent SQLite user owns its connection."""
    if sweep:
        h.meta_set(e.con, 'keep_rule_since', MS - 8 * 86400000)
        h.meta_set(e.con, 'keep_rule_card_at', MS - 8 * 86400000)
    outcome = {}

    def run():
        con = h.open_archive(settings().archive_path)
        try:
            kwargs = dict(sources=e.sources, workflowy_factory=lambda: e.wf, host=e.host, pins=e.pins)
            if sweep:
                outcome['result'] = h.sweep(con, replace(settings(), trim_enabled=True),
                                            telemetry=FakeTelemetry(), **kwargs)['trim']
            else:
                outcome['result'] = t.run(con, print_report=False, **kwargs)
        except BaseException as error:
            outcome['error'] = error
        finally:
            con.close()
    thread = threading.Thread(target=run)
    thread.start()
    return thread, outcome


@pytest.mark.parametrize('sweep', [False, True])
def test_capture_defers_only_the_locked_key_and_retries_after_a_changed_original(trim_env, monkeypatch, capsys, sweep):
    e = trim_env
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    entered, release = threading.Event(), threading.Event()
    original = t._write_originals
    calls = fake_oc_delete(e, monkeypatch)

    def paused(*args, **kw):
        entered.set()
        assert release.wait(20)
        return original(*args, **kw)
    monkeypatch.setattr(t, '_write_originals', paused)
    thread, outcome = maintenance_thread(e, sweep=sweep)
    try:
        assert entered.wait(20)
        # The action passed fresh R7, but now both sources change.
        append_turn(e, 'opencode', 'arrived during original creation')
        append_turn(e, 'claude', 'unrelated conversation stays current')
        before = e.con.execute('SELECT witness FROM sessions WHERE key=?', (OC,)).fetchone()[0]
        code, summary = capture(e, monkeypatch, capsys)
        assert code == 0 and summary['state'] == 'ok' and summary['archived'] == 1
        assert summary['deferred'] == 1 and summary['deferred_ids'] == [OC]
        assert body(e.con, CC)[-1]['text'] == 'unrelated conversation stays current'
        assert e.con.execute('SELECT witness FROM sessions WHERE key=?', (OC,)).fetchone()[0] == before
        assert 'last_capture_at' in dict(e.con.execute('SELECT key,value FROM meta'))
        assert thread.is_alive() and not release.is_set()
    finally:
        release.set()
        thread.join(20)
    assert not thread.is_alive() and 'error' not in outcome
    assert calls == [] and outcome['result']['deleted'] == []
    assert outcome['result']['skipped'] and not outcome['result']['failures']
    code, summary = capture(e, monkeypatch, capsys)
    assert code == 0 and summary['archived'] == 1 and summary['deferred'] == 0
    assert body(e.con, OC)[-1]['text'] == 'arrived during original creation'


@pytest.mark.parametrize('source_changes', [False, True])
def test_capture_cannot_publish_between_original_and_delete_but_other_keys_can(trim_env, monkeypatch, capsys,
                                                                             source_changes):
    e = trim_env
    original = t._write_originals
    observations = []

    def after_original(con, configuration, row, removed, **kw):
        result = original(con, configuration, row, removed, **kw)
        archived = dict(con.execute('SELECT key,witness FROM sessions WHERE key=?', (OC,)))
        # An actual independent descriptor must see the publication lock.
        with pytest.raises(h.HistoryBusy):
            with h.history_session_locks(configuration, removed, 'capture probe'):
                pytest.fail('the original/deletion window was not locked')
        if source_changes:
            append_turn(e, 'opencode', 'later snapshot must not be stamped over the original')
        append_turn(e, 'claude', 'capture still makes progress')
        other = {}

        def run_capture():
            other['result'] = capture(e, monkeypatch, capsys)
        thread = threading.Thread(target=run_capture)
        thread.start()
        thread.join(20)
        assert not thread.is_alive()
        assert other['result'][1]['deferred_ids'] == ([OC] if source_changes else [])
        assert dict(con.execute('SELECT key,witness FROM sessions WHERE key=?', (OC,))) == archived
        observations.append((archived[OC], result))
        return result
    monkeypatch.setattr(t, '_write_originals', after_original)
    fake_oc_delete(e, monkeypatch)
    result = e.run()
    assert result['deleted'] == ([] if source_changes else [OC]) and not result['failures']
    witness, originals = observations[0]
    assert e.con.execute('SELECT witness FROM sessions WHERE key=?', (OC,)).fetchone()[0] == witness
    with tarfile.open(originals[0]['path'], 'r:gz') as saved:
        manifest = json.load(saved.extractfile('manifest.json'))
    assert manifest['witnesses'][OC] == json.loads(witness)
    assert body(e.con, CC)[-1]['text'] == 'capture still makes progress'
    if source_changes:
        assert result['skipped'][0]['reason'] == 'witness-changed'
        assert capture(e, monkeypatch, capsys)[1]['archived'] == 1
        assert body(e.con, OC)[-1]['text'] == 'later snapshot must not be stamped over the original'


def test_final_gate_checks_a_changed_claude_child_not_only_the_main(trim_env, monkeypatch, capsys):
    e = trim_env
    path = e.path.with_suffix('') / 'subagents/agent-child.jsonl'
    jsonl(path, [record('user', 'child before the original')])
    child = CC + '/agent-child'
    e.sources._transcripts = None
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    h.export_archive(e.con)
    e.host.implemented = ['forget']
    original = t._write_originals

    def child_changes(*args, **kwargs):
        result = original(*args, **kwargs)
        if args[2]['key'] == CC:
            with path.open('ab') as stream:
                stream.write((json.dumps(record('user', 'child after the original')) + '\n').encode())
        return result
    monkeypatch.setattr(t, '_write_originals', child_changes)
    fake_oc_delete(e, monkeypatch)
    result = e.run()
    assert result['deleted'] == [OC] and not result['failures']
    assert result['skipped'][0] == {'key': CC, 'reason': 'witness-changed', 'blocked_by': child}
    assert not any(method == 'forget' for method, _ in e.host.calls)
    assert all(e.con.execute('SELECT pruned_at FROM sessions WHERE key=?', (key,)).fetchone()[0] is None
               for key in (CC, child))
    assert capture(e, monkeypatch, capsys)[1]['archived'] == 1
    assert body(e.con, child)[-1]['text'] == 'child after the original'


@pytest.mark.parametrize('stage', ['recheck', 'original', 'delete', 'stamp'])
def test_publication_locks_release_after_every_failed_trim_stage(trim_env, monkeypatch, stage):
    e = trim_env
    fake_oc_delete(e, monkeypatch)

    def broken(*args, **kw):
        raise OSError('synthetic ' + stage + ' failure')
    if stage == 'recheck':
        original = t.plan

        def plan(*args, **kw):
            return broken() if kw.get('recheck_key') else original(*args, **kw)
        monkeypatch.setattr(t, 'plan', plan)
    elif stage == 'original':
        monkeypatch.setattr(t, '_write_originals', broken)
    elif stage == 'stamp':
        monkeypatch.setattr(t, '_mark_pruned', broken)
    else:
        import oc_sessions
        monkeypatch.setattr(oc_sessions, '_delete', broken)
    assert e.run()['failures']
    # Session locks deliberately do not use maintenance's thread-local re-entry.
    with h.history_session_locks(settings(), [OC], 'probe'):
        with pytest.raises(h.HistoryBusy):
            with h.history_session_locks(settings(), [OC], 'second independent descriptor'):
                pytest.fail('a second descriptor acquired the same session lock')
    with h.history_lock(settings(), 'after failure'):
        pass


def test_a_new_already_captured_descendant_cannot_join_an_unlocked_removal(trim_env, monkeypatch):
    e = trim_env
    original = t.plan
    child = 'ses_new12345678'
    added = False

    def plan(*args, **kw):
        nonlocal added
        if kw.get('recheck_key') == OC and not added:
            added = True
            e.sources.infos.append(oc_info(child, parentID=SID, metadata={}))
            e.sources.messages[child] = []
            h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=FakeTelemetry())
            h.export_archive(e.con)
        return original(*args, **kw)
    monkeypatch.setattr(t, 'plan', plan)
    calls = fake_oc_delete(e, monkeypatch)
    result = e.run()
    assert added and calls == [] and not result['deleted'] and not result['failures']
    assert result['skipped'][0]['reason'] == 'removal closure changed since planning'
    assert result['skipped'][0]['blocked_by'] == 'opencode:' + child


@pytest.mark.parametrize('backend', ['claude', 'opencode'])
def test_an_older_sweep_cannot_overwrite_a_newer_capture(archive_env, monkeypatch, backend):
    e = archive_env
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    append_turn(e, backend, 'older sweep snapshot')
    key, sid = (CC, 'cc-' + UUID) if backend == 'claude' else (OC, SID)
    original, landed = e.telemetry.session, []

    def newer_capture(current):
        if current == sid and not landed:
            append_turn(e, backend, 'newer capture snapshot')
            other = h.open_archive(settings().archive_path)
            try:
                sources = FakeSources(e.sources.projects, copy.deepcopy(e.sources.infos),
                                      copy.deepcopy(e.sources.messages), copy.deepcopy(e.sources.records))
                with h.history_capture_lock(settings()):
                    result = h.capture(other, sources=sources, telemetry=FakeTelemetry())
                assert key in result['written']
                landed.append(data_rows(other))
            finally:
                other.close()
        return original(current)
    e.telemetry.session = newer_capture
    result = h.sweep(e.con, sources=e.sources, telemetry=e.telemetry)
    assert landed and not result['written'] and result['failed'] == 0
    assert data_rows(e.con) == landed[0]
    assert body(e.con, key)[-1]['text'] == 'newer capture snapshot'


def test_capture_landing_after_export_is_held_until_its_backup_is_current(trim_env, monkeypatch, capsys):
    e = trim_env
    append_turn(e, 'opencode', 'captured after the sweep export')
    assert capture(e, monkeypatch, capsys)[1]['archived'] == 1
    calls = fake_oc_delete(e, monkeypatch)
    result = e.run()
    assert calls == [] and not result['deleted']
    assert 'export-stale' in {r['reason'] for r in t._trim_rows(result['plan']).values()}
    # The executor's existing final snapshot export heals the image for the next action.
    assert result['exports']['exported']
    result = e.run()
    assert result['deleted'] == [OC] and not result['failures']
    image = next(r for r in export_lines(h.export_path(settings(), MS)) if r.get('key') == OC)
    assert image['turns'][-1]['text'] == 'captured after the sweep export'


def test_capture_commits_while_a_sweep_export_holds_its_read_snapshot(archive_env, monkeypatch, capsys):
    e = archive_env
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    h.export_archive(e.con)
    append_turn(e, 'claude', 'the export snapshot')
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    entered, release = threading.Event(), threading.Event()
    header, outcome = h.export_header, {}

    def paused(path):
        entered.set()
        assert release.wait(20)
        return header(path)
    monkeypatch.setattr(h, 'export_header', paused)

    def run_export():
        con = h.open_archive(settings().archive_path)
        try:
            with h.history_lock(settings(), 'sweep'):
                outcome['result'] = h.export_archive(con)
        except BaseException as error:
            outcome['error'] = error
        finally:
            con.close()
    thread = threading.Thread(target=run_export)
    thread.start()
    try:
        assert entered.wait(20)
        append_turn(e, 'claude', 'newer capture while the export is paused')
        code, summary = capture(e, monkeypatch, capsys)
        assert code == 0 and summary['archived'] == 1
        assert body(e.con, CC)[-1]['text'] == 'newer capture while the export is paused'
        assert thread.is_alive() and not release.is_set()
    finally:
        release.set()
        thread.join(20)
    assert not thread.is_alive() and 'error' not in outcome and not outcome['result']['failures']
    assert h.verified(CC, con=e.con, sources=e.sources) == (False, 'export-stale')
    assert h.export_archive(e.con)['exported']
    assert h.verified(CC, con=e.con, sources=e.sources) == (True, 'ok')


def test_a_capture_skips_only_another_capture_or_a_legacy_maintenance_run(archive_env, monkeypatch, capsys):
    e = archive_env
    for name, holder in [(h.HISTORY_CAPTURE_LOCK_NAME, {'verb': 'capture', 'pid': 123}),
                         (h.HISTORY_LOCK_NAME, {'verb': 'sweep', 'pid': 456})]:
        path = Path(settings().lock_dir) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps(holder).encode(), 0)
        try:
            code, summary = capture(e, monkeypatch, capsys)
            assert code == 0 and summary['state'] == 'skipped'
            assert str(holder['pid']) in summary['reason']
        finally:
            os.close(fd)
    assert capture(e, monkeypatch, capsys)[1]['state'] == 'ok'


@pytest.mark.parametrize('participant', ['capture', 'maintenance', 'publication'])
def test_legacy_exclusion_is_a_held_kernel_fence_not_a_marker_check(archive_env, participant):
    s = settings()
    context = (h.history_capture_lock(s) if participant == 'capture' else h.history_lock(s, 'sweep')
               if participant == 'maintenance' else h.history_session_locks(s, [OC], 'archive'))
    path = Path(s.lock_dir) / h.HISTORY_LOCK_NAME
    with context:
        fd = os.open(path, os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the whole-run shared fence really left
    finally:
        os.close(fd)


def test_sweep_entry_trims_under_its_already_held_maintenance_lock(trim_env, monkeypatch):
    e = trim_env
    # The CLI loads oc_history as __main__; history_trim imports it again by name.
    spec = importlib.util.spec_from_file_location('_history_sweep_entry', h.__file__)
    entry = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, entry)
    spec.loader.exec_module(entry)
    assert entry._history_lock_held is not h._history_lock_held
    monkeypatch.setattr(entry, 'tripwire_halt', lambda: None)
    monkeypatch.setattr(entry, 'HISTORY_LOCK_WAIT_SECONDS', 0)
    monkeypatch.setattr(h, 'HISTORY_LOCK_WAIT_SECONDS', 0)
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    h.meta_set(e.con, 'keep_rule_since', MS - 8 * 86400000)
    h.meta_set(e.con, 'keep_rule_card_at', MS)
    cfg = replace(settings(), trim_enabled=True)
    calls = fake_oc_delete(e, monkeypatch)
    plan, locked = t.plan, []

    def plan_under_sweep_lock(*args, **kwargs):
        fd = os.open(Path(cfg.lock_dir) / h.HISTORY_MAINTENANCE_LOCK_NAME, os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked.append(True)
        finally:
            os.close(fd)
        return plan(*args, **kwargs)

    monkeypatch.setattr(t, 'plan', plan_under_sweep_lock)
    result = entry.sweep(e.con, cfg, sources=e.sources, telemetry=e.telemetry,
                         workflowy_factory=lambda: e.wf, host=e.host, pins=e.pins)
    assert locked and result['failed'] == 0
    assert result['trim']['deleted'] == [OC] and calls == [SID]
    assert not result['trim']['failures']
    assert h.meta_get(e.con, 'last_sweep_at') and h.meta_get(e.con, 'last_trim_at')
    with h.history_lock(cfg, 'after sweep'):
        pass


def test_capture_inside_maintenance_does_not_reenter_its_own_admission(archive_env):
    with h.history_lock(settings(), 'sweep'):
        with h.history_lock(settings(), 'prune'):  # only maintenance is re-entrant
            with h.history_capture_lock(settings()):
                with pytest.raises(h.HistoryBusy):
                    with h.history_capture_lock(settings()):
                        pytest.fail('capture admission silently re-entered')


def test_archive_only_writer_defers_behind_a_legacy_exclusive_run(archive_env):
    e = archive_env
    s = settings()
    path = Path(s.lock_dir) / h.HISTORY_LOCK_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        result = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
        assert set(result['deferred']) == {CC, OC} and result['archived'] == 0 and not result['failures']
    finally:
        os.close(fd)
    assert h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)['archived'] == 2


def test_busy_publication_lock_has_a_bounded_prune_wait(trim_env, monkeypatch):
    e = trim_env
    monkeypatch.setattr(h, 'HISTORY_LOCK_WAIT_SECONDS', 0.05)
    calls = fake_oc_delete(e, monkeypatch)
    with h.history_session_locks(settings(), [OC], 'blocked publisher'):
        start = time.monotonic()
        result = e.run()
        assert time.monotonic() - start < 2
    assert calls == [] and not result['deleted'] and not result['failures']
    assert 'blocked publisher' in result['skipped'][0]['reason']


@pytest.fixture
def relay_room(monkeypatch):
    """Real migrated Room reads over this test's private engine; every opened reader must close."""
    from engine.relay import RelayStore
    from engine.room import Room
    from test_relay_sqlite_fixtures import open_store, stamp_migrated
    with open_store() as store:
        stamp_migrated(store)
        opened = []
        real_open = Room.open

        def tracked_open(*args, **kwargs):
            room = real_open(*args, **kwargs)
            opened.append(room)
            return room

        monkeypatch.setattr(Room, 'open', tracked_open)
        yield store, RelayStore(store), opened
        assert opened
        for room in opened:
            assert room.store.read_only
            with pytest.raises(sqlite3.ProgrammingError, match='closed'):
                room.store.db.execute('SELECT 1')


def test_relay_named_reads_every_migrated_series_and_owned_session(relay_room, monkeypatch):
    import oc_relay
    from engine.room import Room
    store, writer, _opened = relay_room
    assert not hasattr(oc_relay, 'state_root')
    expected = set()
    for index in range(23):  # More than Room.relay_series' default limit of 20.
        series = f'[ap:SR{index:04d}]'
        writer.create_series(series, program_ap='[ap:PROG01]', standing_prompt_ap='[ap:PROMPT]',
                             standing_prompt_sha256='a' * 64, worktree_path='/fixture/worktree',
                             state='stopped' if index % 2 else 'running')
        sid = f'ses_relay{index:08d}'
        prior = f'cc-{index:08d}-2222-4333-8444-555555555555'
        writer.open_leg(series, leg_num=1, role='implementer', socket_ap='[ap:SOCK01]',
                        session_id=sid, own_sessions=[prior], agent='fixture')
        expected.update((sid, prior))
    # Imported rows can carry a current session separately from their owned-session list.
    # Prove that neither field is silently treated as a substitute for the other.
    with store.write('relay') as tx:
        tx.execute("UPDATE relay_legs SET own_sessions_json=? WHERE series_ap=? AND leg_num=1",
                   (json.dumps(['cc-00000000-2222-4333-8444-555555555555']), '[ap:SR0000]'))
    writer.open_leg('[ap:SR0000]', leg_num=2, role='implementer', socket_ap='[ap:SOCK02]',
                    own_sessions=['agy-11111111-2222-4333-8444-555555555555'], agent='fixture')
    expected.add('agy-11111111-2222-4333-8444-555555555555')
    calls = []
    read = Room.relay_legs

    def observed(room, series):
        calls.append(series)
        return read(room, series)

    monkeypatch.setattr(Room, 'relay_legs', observed)
    assert REAL_RELAY_NAMED() == expected
    assert len(calls) == 23 and len(set(calls)) == 23


def test_relay_named_rechecks_changes_and_removals_without_a_cache(relay_room):
    from test_relay_sqlite_fixtures import delete_series
    store, writer, _opened = relay_room
    writer.create_series('[ap:SER001]', program_ap='[ap:PROG01]', standing_prompt_ap='[ap:PROMPT]',
                         standing_prompt_sha256='a' * 64, worktree_path='/fixture/worktree')
    writer.open_leg('[ap:SER001]', leg_num=1, role='implementer', socket_ap='[ap:SOCK01]',
                    session_id='ses_original', own_sessions=['ses_previous'], agent='fixture')
    cache = {'obsolete': 'ses_not_authoritative'}
    assert REAL_RELAY_NAMED(cache) == {'ses_original', 'ses_previous'}
    writer.update_leg('[ap:SER001]', 1, session_id='ses_replacement', own_sessions=['ses_helper'])
    assert REAL_RELAY_NAMED(cache) == {'ses_original', 'ses_previous', 'ses_replacement', 'ses_helper'}
    delete_series(store, '[ap:SER001]')
    assert REAL_RELAY_NAMED(cache) == set()


def test_relay_named_requires_migration_even_for_an_empty_store(relay_room):
    from engine.relay import RelayNotMigrated
    store, _writer, _opened = relay_room
    with store.write('relay') as tx:
        tx.execute("DELETE FROM relay_meta WHERE key='migrated_at'")
    with pytest.raises(RelayNotMigrated):
        REAL_RELAY_NAMED({'obsolete': 'ses_not_authoritative'})


@pytest.mark.parametrize('source', [
    'leg first input', 'piece-check session', 'piece-check landed session',
    'piece-check attempts', 'audit session', 'audit first input',
])
def test_relay_named_protects_retained_and_non_leg_sessions(relay_room, source):
    """Each migrated field protects its session without relying on a leg's adopted-session list."""
    from engine.room import Room
    store, writer, _opened = relay_room
    series = '[ap:SER001]'
    writer.create_series(series, program_ap='[ap:PROG01]', standing_prompt_ap='[ap:PROMPT]',
                         standing_prompt_sha256='a' * 64, worktree_path='/fixture/worktree',
                         pieces=[{'id': 'P1', 'risk': 'low', 'route': None}])
    writer.open_leg(series, leg_num=1, role='implementer', socket_ap='[ap:SOCK01]', status='prepared')
    sid = 'agy-11111111-2222-4333-8444-555555555555'
    expected = {sid}
    if source == 'leg first input':
        writer.update_leg(series, 1, first_input_session=sid, first_input_retained=True)
    elif source.startswith('piece-check'):
        writer.open_piece_check(series, check_id='check-1', piece_id='P1', leg_num=1)
        if source == 'piece-check attempts':
            previous = 'cc-22222222-2222-4333-8444-555555555555'
            writer.update_piece_check(series, 'check-1', attempts=[
                {}, {'session': None}, {'session': ''}, {'session': sid}, {'session': previous}])
            expected.add(previous)
        else:
            field = 'landed_session_id' if source == 'piece-check landed session' else 'session_id'
            writer.update_piece_check(series, 'check-1', **{field: sid})
    else:
        writer.open_audit(series, audit_id='audit-1', role='finder', socket_ap='[ap:AUD001]')
        field = 'first_input_session' if source == 'audit first input' else 'session_id'
        writer.update_audit_slot(series, 'audit-1', **{field: sid})
    # A crash-retained first input, checker or auditor may have no adopted leg session.
    leg = Room.over(store).relay_legs(series)['data']['items'][0]
    assert leg['session_id'] is None and leg['own_sessions'] == []
    assert REAL_RELAY_NAMED() == expected


@pytest.mark.parametrize('method', ['relay_series', 'relay_legs', 'relay_piece_checks', 'relay_audit'])
def test_relay_named_unreadable_room_answers_are_not_empty_sets(relay_room, monkeypatch, method):
    from engine.room import Room
    _store, writer, _opened = relay_room
    writer.create_series('[ap:SER001]', program_ap='[ap:PROG01]', standing_prompt_ap='[ap:PROMPT]',
                         standing_prompt_sha256='a' * 64, worktree_path='/fixture/worktree')
    writer.open_leg('[ap:SER001]', leg_num=1, role='implementer', socket_ap='[ap:SOCK01]',
                    session_id='ses_partial', agent='fixture')
    monkeypatch.setattr(Room, method, lambda *a, **kw: {
        'ok': True, 'error': {'code': 'unknown_coverage', 'message': 'unreadable fixture store'}})
    with pytest.raises(RuntimeError, match='unreadable fixture store'):
        REAL_RELAY_NAMED()
