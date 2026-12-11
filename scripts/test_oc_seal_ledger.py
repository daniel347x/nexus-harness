"""The seal index on the engine store's ``prog_records``: transitions, units and fail-closed readers.

W4-B retired ``program-seals.jsonl``: these are the same behavioral assertions the JSONL ledger carried, read and
written through SQLite (plus the fail-closed answers the file's "absent means empty" could never give).
"""
import json

import pytest

import oc_seal_ledger as ledger
from engine.store import Store, StoreError


CORE = 'ABC123'
OTHER = 'OTHER1'


@pytest.fixture
def engine(tmp_path, monkeypatch):
    """Every opening is the isolated engine store, never the live Library or a retired ledger file."""
    monkeypatch.setenv('OC_ENGINE_DIR', str(tmp_path / 'engine'))
    config = tmp_path / 'history.json'
    config.write_text(json.dumps({'library_dir': str(tmp_path / 'library'),
                                  'lock_dir': str(tmp_path / 'locks')}), encoding='utf-8')
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    (tmp_path / 'library').mkdir()
    import engine.prog as prog
    with Store.open() as store:
        prog.ensure(store)
        prog.ProgRecords(store).mark_migrated()
    return tmp_path / 'engine'


def store_snapshot():
    """Logical bytes of every table, for zero-write proofs."""
    with Store.reader() as reader:
        tables = [row[0] for row in reader.read(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {name: sorted((tuple(row) for row in reader.read(f'SELECT * FROM "{name}"')), key=repr)
                for name in tables}


def test_append_read_and_units(engine):
    ledger.append(CORE, 1, None, 'oc_seal')
    entry = ledger.get(CORE)
    assert entry['core'] == CORE and entry['sealed_at'] == 1 and entry['seal'] is None
    assert entry['by'] == 'oc_seal' and entry['state'] == 'sealed' and entry['outcome'] == 'completed'
    assert ledger.read()[CORE] == ledger.latest()[CORE] == entry
    assert ledger.outcome(entry) == 'completed'
    assert ledger.get(f'[ap:{CORE}]') == entry


def test_latest_line_wins_in_write_order(engine, monkeypatch):
    monkeypatch.setattr(ledger.time, 'time', lambda: 1000.0)
    ledger.append(CORE, 1000, '[ap:SEAL01]', 'oc_seal', via='app:phone')
    monkeypatch.setattr(ledger.time, 'time', lambda: 1010.0)
    ledger.append(CORE, 1000, '[ap:SEAL01]', 'oc_seal', state='reopened')
    assert CORE not in ledger.read()
    reopen = ledger.latest()[CORE]
    assert reopen['sealed_at'] == 1000 and reopen['state'] == 'reopened' and ledger.outcome(reopen) is None
    monkeypatch.setattr(ledger.time, 'time', lambda: 1005.0)
    # The later write wins even when its clock is earlier: transitions are append order, never clock order.
    ledger.append(CORE, 2000, '[ap:SEAL02]', 'oc_seal', outcome='stopped')
    entry = ledger.get(CORE)
    assert ledger.outcome(entry) == 'stopped'
    assert [item['state'] for item in entry['history']] == ['sealed', 'reopened', 'sealed']
    assert [item['at'] for item in entry['history']] == [1000000, 1010000, 1005000]


def test_via_outcome_and_reopen_transitions(engine):
    ledger.append(CORE, 5, '[ap:SEAL01]', 'oc_seal', via='app:phone', outcome='stopped')
    entry = ledger.get(CORE)
    assert entry['via'] == 'app:phone' and entry['outcome'] == 'stopped' and entry['state'] == 'sealed'
    ledger.append(CORE, 5, '[ap:SEAL01]', 'oc_seal', via='app:phone', state='reopened')
    reopened = ledger.get(CORE)
    assert reopened['state'] == 'reopened' and reopened['sealed_at'] == 5
    assert CORE not in ledger.read()


def test_outcome_helper_counts_a_record_without_outcome_as_completed():
    assert ledger.outcome(None) is None
    assert ledger.outcome({'state': 'reopened'}) is None
    assert ledger.outcome({'state': 'sealed'}) == 'completed'
    assert ledger.outcome({'outcome': 'stopped'}) == 'stopped'
    assert ledger.outcome({'outcome': 'completed', 'state': 'reopened'}) is None


def test_bad_outcome_or_state_is_refused_and_skipped(engine):
    before = store_snapshot()
    with pytest.raises(ValueError):
        ledger.append(CORE, 1, None, 'oc_seal', outcome='maybe')
    with pytest.raises(ValueError):
        ledger.append(CORE, 1, None, 'oc_seal', state='sealed')
    assert store_snapshot() == before
    assert ledger.read() == {}


def test_history_keeps_write_order_across_programs(engine):
    ledger.append(CORE, 10, '[ap:SEAL01]', 'oc_seal')
    ledger.append(OTHER, 30, '[ap:SEAL02]', 'oc_seal')
    ledger.append(CORE, 20, '[ap:SEAL03]', 'oc_seal')
    entries = ledger.latest()
    assert set(entries) == {CORE, OTHER}
    assert [item['sealed_at'] for item in entries[CORE]['history']] == [10, 20]
    assert ledger.outcome(entries[CORE]) == 'completed'


def test_a_write_is_visible_to_the_next_read(engine):
    """No file cache: the next reader sees the record a seal just wrote."""
    assert ledger.read() == {}
    ledger.append(CORE, 5, '[ap:SEAL01]', 'oc_seal')
    assert CORE in ledger.read()


def test_unmigrated_store_fails_closed_for_every_reader(tmp_path, monkeypatch):
    monkeypatch.setenv('OC_ENGINE_DIR', str(tmp_path / 'engine'))
    import engine.prog as prog
    with Store.open() as store:
        prog.ensure(store)
    before = store_snapshot()
    for call in (ledger.read, ledger.latest, lambda: ledger.get(CORE)):
        with pytest.raises(prog.ProgNotMigrated):
            call()
    assert store_snapshot() == before


def test_an_unreadable_store_is_never_an_empty_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv('OC_ENGINE_DIR', str(tmp_path / 'missing-engine'))
    for call in (ledger.read, ledger.latest, lambda: ledger.get(CORE)):
        with pytest.raises((StoreError, OSError)):
            call()


def test_entry_still_validates_a_ledger_record():
    assert ledger._entry({'core': CORE, 'sealed_at': 1, 'at': 1, 'by': 'oc_seal'})
    assert not ledger._entry({'core': 'abc123', 'sealed_at': 1, 'at': 1, 'by': 'oc_seal'})


T = 1796904000.0


def _seed_program(store, core=CORE):
    from engine.meta import index
    from engine.seats import tenures
    from engine.desk import schema as desk_schema
    index.ensure(store)
    tenures.ensure(store)
    desk_schema.ensure(store)
    with store.write("meta") as tx:
        index.put_program(tx, dict(handle=f"[ap:{core}]", core=core, name="An acceptance program", kind="full",
                                   status="running", records={}, version=1, read_at=T, updated_at=T,
                                   coverage={"workflowy": {"state": "ok", "since": T}}))


def _queue_entries(owner, count=26, core=OTHER):
    def change(data):
        data['deadlines'], data['docks'] = 1, 2
        data['entries'].extend([{'id': f'{number:012x}', 'core': core, 'action': 'seal', 'via': 'app:phone',
                                 'outcome': 'auto', 'clear_star': False, 'batch': None, 'state': 'queued',
                                 'queued_at': T + number, 'not_before': 0.0, 'attempts': 0, 'started_at': None,
                                 'ended_at': None, 'reply': None, 'message': 'An acceptance queue entry'}
                                for number in range(1, count + 1)])
        return len(data['entries'])
    return owner.queue_mutate(change)


def test_room_prog_queries_read_the_engine_store_without_a_docket(engine):
    """Room's program-record queries: nine-key envelopes, strictly read-only, cursor-paged at limit 20."""
    import engine.prog as prog_module
    from engine.msg import Mail
    from engine.room import Room
    with Store.open(engine / 'engine.sqlite3') as store:
        _seed_program(store)
        Mail.ensure(store)
        with store.write("msg") as tx:
            tx.execute("INSERT OR REPLACE INTO msg_counters(key,value,text_value,updated_at) "
                       "VALUES ('cutover_state',1,'live',?)", (T,))
        owner = prog_module.ProgRecords(store, mail=Mail(store, clock=lambda: T, spawn=lambda *a, **k: None),
                                       clock=lambda: T)
        owner.record_resume(f'[ap:{CORE}]', at=T - 1, how='accepted')
        owner.set_scheduled_wait(f'[ap:{CORE}]', until=T + 100, reason='A scheduled observation', by='Manager',
                                 wait_id='sw-aabbccdd', now=T)
        for number in range(25):
            owner.record_milestone(f'[ap:{CORE}]', name=f'Evidence {number}', on='Unit 1', at=T,
                                   record='[ap:PROOF1]', by='Manager', revision=number)
        owner.record_seal_entry('[ap:OTHER1]', sealed_at_ms=int(T * 1000), seal_ap=None, by='backfill')
        _queue_entries(owner)
    handle = f'[ap:{CORE}]'
    with Store.reader(engine / 'engine.sqlite3') as reader:
        room = Room.over(reader, clock=lambda: T)
        changes = reader.db.total_changes
        for read in (lambda: room.prog_records(handle), lambda: room.seal(handle), room.seals,
                     lambda: room.seal_preview(handle), room.seal_queue):
            answer = read()
            assert set(answer) == {'ok', 'as_of', 'coverage', 'stale', 'data', 'items',
                                   'has_more', 'next_cursor', 'error'}, answer
            assert answer['ok'], answer
        records = room.prog_records(handle)
        assert len(records['items']) == 20 and records['has_more'] and records['next_cursor']
        rest = room.prog_records(handle, cursor=records['next_cursor'])
        assert len(rest['items']) == 7 and not rest['has_more']
        assert room.seal(handle)['data']['sealed'] is False
        seal = room.seal('[ap:OTHER1]')
        assert seal['data']['sealed'] is True and seal['data']['outcome'] == 'completed'
        assert [row['core'] for row in room.seals()['items']] == ['OTHER1']
        assert room.seal_preview(handle)['data']['open_waits']
        queue = room.seal_queue(active_only=True)
        assert len(queue['items']) == 20 and queue['has_more'] and queue['next_cursor']
        more = room.seal_queue(active_only=True, cursor=queue['next_cursor'])
        assert len(more['items']) == 6 and not more['has_more']
        program = room.program(handle, index_only=True)
        assert program['ok'], program
        assert program['data']['scheduled_wait']['due_at'] == T + 100
        assert reader.db.total_changes == changes
        assert getattr(reader, 'read_only', False)


def test_room_prog_queries_fail_closed_before_the_cutover_gate(tmp_path, monkeypatch):
    monkeypatch.setenv('OC_ENGINE_DIR', str(tmp_path / 'engine'))
    import engine.prog as prog
    from engine.room import Room
    with Store.open() as store:
        prog.ensure(store)
    with Store.reader() as reader:
        room = Room.over(reader)
        for read in (lambda: room.prog_records(f'[ap:{CORE}]'), lambda: room.seal(f'[ap:{CORE}]'), room.seals,
                     lambda: room.seal_preview(f'[ap:{CORE}]'), room.seal_queue):
            answer = read()
            assert answer['ok'] is False and answer['error']['code'] == 'prog_migration_pending'
            assert answer['coverage']['prog'] == 'migration_pending'
            from oc_room import exit_code
            assert exit_code(answer) == 75
    import oc_room
    assert oc_room.main(['seal', f'[ap:{CORE}]', '--json']) == 75
    assert oc_room.main(['reopen', f'[ap:{CORE}]', '--json']) == 75
    assert oc_room.main(['prog', 'records', f'[ap:{CORE}]', '--json']) == 75


def test_oc_room_prog_verbs_answer_from_the_engine_store(engine, capsys):
    """The CLI's prog verbs: records/seals/seal-queue/migrate, envelopes and exit codes, without engine.dk."""
    import oc_room
    with Store.open(engine / 'engine.sqlite3') as store:
        _seed_program(store)
        from engine.prog import ProgRecords
        owner = ProgRecords(store, clock=lambda: T)
        owner.record_seal_entry(f'[ap:{CORE}]', sealed_at_ms=int(T * 1000), seal_ap='[ap:SEAL01]', by='oc_seal')
        _queue_entries(owner, 1)
    assert oc_room.main(['prog', 'records', f'[ap:{CORE}]', '--json']) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer['ok'] and answer['items']
    assert oc_room.main(['prog', 'seals', '--include-reopened', '--json']) == 0
    assert [row['core'] for row in json.loads(capsys.readouterr().out)['items']] == [CORE]
    assert oc_room.main(['prog', 'seal-queue', '--active', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['items'][0]['id'] == '000000000001'
    assert oc_room.main(['prog', 'migrate', '--dry-run', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['ok']
    code = oc_room.main(['prog', 'records', '--limit', '0', '--json'])
    assert code == 2 and json.loads(capsys.readouterr().out)['error']['code'] == 'invalid_argument'


def test_seal_all_busy_reads_the_engine_queue_and_fails_closed(engine, monkeypatch, tmp_path):
    import oc_carry_forward as carry
    from engine.prog import ProgRecords
    assert carry.seal_all_busy() == []
    with Store.open(engine / 'engine.sqlite3') as store:
        owner = ProgRecords(store, clock=lambda: T)
        _queue_entries(owner, 2)
        def finish(data):
            data['entries'][1]['state'] = 'done'
            data['entries'][1]['ended_at'] = T + 9
        owner.queue_mutate(finish)
    assert [row['id'] for row in carry.seal_all_busy()] == ['000000000001']
    monkeypatch.setenv('OC_ENGINE_DIR', str(tmp_path / 'missing-engine'))
    with pytest.raises(carry.Stop):
        carry.seal_all_busy()
