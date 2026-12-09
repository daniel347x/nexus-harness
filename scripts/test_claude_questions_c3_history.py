"""Line C3 · History and usage (contract rev 1 [ap:HHYXMF] §4; [ap:BQKQDF] items 15, 17, 42-46 and 55).

History's host reads are the host's questions, and its one whole-inventory read is gone: trim_plan's every-record
listing is History's remembered host rows brought current through ``changes``. oc_usage and the boom's quota check
take their rows from the one row source, ``oc_backend.quota_rows``. Each proof stages records, asks through the changed
function and compares with the same fact computed from every record: History's reader before C3 stays here as the
oracle (``old_host_list``). The fixture store answers the question verbs as a new host does (``questions=True``: the
helpers' own fast path, item 55, with each answer's ``store`` and complete-through ``version``, items 42-44) or refuses
them exactly as an older host does (the helpers' old way). No live host; no test reads `cards`.
"""
import copy
import json
import sqlite3
from types import SimpleNamespace
import zlib

import pytest

import oc_backend
import history_trim as t
import oc_history as h
import oc_usage
import oc_view_summary
from claude_headless import client
from claude_headless.catalog import rules
from claude_headless.host import list_view
from test_oc_history import (MS, FakeSources, archive_and_export, archive_env, isolated_settings,  # noqa: F401
                             loose_claude, trim_env, trim_rows)

DAY = 86400000
UNSEALED = {'UNS001': {'name': 'Unsealed fixture', 'names': [], 'sockets': {}, 'handles': []}}


class VersionedHost:
    """One fixture store behind History's reader, over the very records the archive fixture reads: v1 ``list`` and
    ``state`` (``list_view``, the host's own selection code) and, with ``questions``, the question verbs as a new host
    answers them: ``changes`` the rows whose card version moved since V, in version order, ``page`` a page, each answer
    complete through its ``version``; ``session`` one row; ``inventory`` by ids or program, ``page`` a page by id with a
    cursor; the store's token on every answer. Without ``questions`` a question verb gets an older host's exact
    refusal, so the helpers answer the old way. Every change to a record goes through ``touch``."""

    def __init__(self, records, token='store-1', page=2, questions=True):
        self.records, self.token, self.page, self.questions = records, token, page, questions
        self.version, self.versions, self.calls = 0, {}, []
        for record in records:
            self.touch(record)

    def touch(self, record):
        self.version += 1
        self.versions[record['execution_id']] = self.version

    def rebuild(self, token, version=0):
        """Another store (or this one restored): its own versions, from ``version`` on."""
        self.token, self.version, self.versions = token, version, {}
        for record in self.records:
            self.touch(record)

    def call(self, method, *, wait=None, **params):
        from claude_headless.errors import EXECUTION_NOT_FOUND, UNKNOWN_METHOD
        assert wait is False and 'wait' not in params   # History's reads never wait on a host restart
        self.calls.append((method, params))
        if method in client.QUESTIONS:
            if not self.questions:
                raise client.HostError('ValueError: unknown method', code=UNKNOWN_METHOD)
            return getattr(self, 'answer_' + method)(**params)
        if method == 'list':
            return list_view(copy.deepcopy(self.records), params, now=MS / 1000)
        if method == 'state':
            found = next((r for r in self.records if r['execution_id'] == params['execution_id']), None)
            if found is None:
                raise client.HostError('ValueError: unknown exact execution ID ' + params['execution_id'],
                                       code=EXECUTION_NOT_FOUND)
            return copy.deepcopy(found)
        raise AssertionError('History asked the host ' + method)

    def summary(self, sid):
        record = next(r for r in self.records if r['execution_id'] == sid)
        return list_view([copy.deepcopy(record)], {'all': True, 'summary': True})[0]

    def answer(self, **body):
        return {**body, 'version': self.version, 'store': self.token}

    def answer_changes(self, since, fields='card', **key):
        assert fields == 'summary' and not key       # never a limit, a key or a wait
        moved = sorted((version, sid) for sid, version in self.versions.items() if version > since)
        page, more = moved[:self.page], len(moved) > self.page
        return {'rows': [self.summary(sid) for _version, sid in page], 'has_more': more,
                'version': page[-1][0] if more else self.version, 'store': self.token}

    def answer_session(self, id, fields='card'):
        assert fields == 'summary'
        known = any(r['execution_id'] == id for r in self.records)
        return self.answer(row=self.summary(id) if known else None)

    def answer_inventory(self, by, value=None, fields='card', cursor=None):
        assert fields == 'summary' and by in ('ids', 'program')
        chosen = sorted(r['execution_id'] for r in self.records
                        if (r['execution_id'] in value if by == 'ids' else rules.program_of(r) == value))
        start = chosen.index(cursor) + 1 if cursor else 0
        page = chosen[start:start + self.page]
        more = start + self.page < len(chosen)
        return self.answer(rows=[self.summary(sid) for sid in page], cursor=page[-1] if more else None, has_more=more)

    def sinces(self):
        return [params['since'] for method, params in self.calls if method == 'changes']


def old_host_list(sources, **selector):
    """History's reader before C3, the oracle: every page of the exact v1 selection, as summary rows."""
    sources.metrics.host_calls.append(selector)
    return client.list_all(lambda method, **params: sources._host.call(method, wait=False, **params),
                           summary=True, **selector)


class OldSources(FakeSources):
    host_list = old_host_list


class NewSources(FakeSources):
    host_list = h.Sources.host_list   # the reader under test; OpenCode stays the archive fixture's fake


def reader(e, cls, host):
    sources = cls(e.tmp / 'projects', e.sources.infos, e.sources.messages, e.sources.records)
    sources.status, sources.status_ok, sources._host = e.sources.status, e.sources.status_ok, host
    sources.remembered = e.tmp / 'remembered' / 'host-rows.sqlite3'
    return sources


def plan(e, sources):
    result = t.plan(MS, con=e.con, sources=sources, host=e.host, workflowy_factory=lambda: e.wf, pins=e.pins,
                         program_states=copy.deepcopy(UNSEALED))
    return {key: value for key, value in result.items() if key not in ('duration_seconds', 'metrics')}


def by_id(e, sid):
    return next(r for r in e.sources.records if r['execution_id'] == sid)


def uid(n):
    return f'{n:08x}-3333-4444-8555-666666666666'


def stage(e):
    """Conversations of no program (idle, recent, busy, an old Manager), a program not sealed with an old member, a
    recent one and a fork base another program's seat names, all archived and backed up."""
    ids = {}
    for name, n, days, extra in (('idle', 1, 10, {}), ('recent', 2, 2, {}),
                                 ('busy', 3, 10, {'owner': 'host', 'state': 'ready', 'native_session_state': 'running'}),
                                 ('manager', 4, 10, {'role': 'Manager'}), ('mover', 5, 12, {}), ('tomb', 6, 15, {}),
                                 ('old', 7, 30, {'program': '[ap:UNS001]'}), ('new', 8, 10, {'program': '[ap:UNS001]'}),
                                 ('base', 9, 30, {'program': '[ap:UNS001]'}), ('leaver', 10, 30, {'program': '[ap:UNS001]'})):
        ids[name] = loose_claude(e, uid(n), days_idle=days, **extra).removeprefix('claude:')
    e.sources._transcripts = None
    archive_and_export(e)
    return ids


def eligible(result):
    return {key for key, row in trim_rows(result).items() if row.get('eligible')}


def test_trim_plan_through_changes_equals_the_whole_inventory_plan_as_records_move(trim_env, monkeypatch):
    """The set reached through ``changes`` is the set ``host_list(all=True)`` gave (item 17), through added records, a
    change of program both ways, an archive, a reinstatement, a fork base and live work between runs."""
    e = trim_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    ids = stage(e)
    host = VersionedHost(e.sources.records)

    first = plan(e, reader(e, OldSources, host))
    assert plan(e, reader(e, NewSources, host)) == first
    assert host.sinces()[0] == 0 and len(host.sinces()) == -(-len(e.sources.records) // host.page)
    assert {'claude:' + ids[name] for name in ('idle', 'manager', 'mover', 'old', 'base', 'leaver')} <= eligible(first)
    remembered = host.version

    # Between two runs: a new conversation, a program change each way, an archive, a fork base, live work.
    ids['late'] = loose_claude(e, uid(11), days_idle=9).removeprefix('claude:')
    e.sources._transcripts = None
    archive_and_export(e)
    host.touch(by_id(e, ids['late']))
    by_id(e, ids['mover'])['program'] = '[ap:UNS001]'
    by_id(e, ids['leaver'])['program'] = None
    by_id(e, ids['tomb'])['archived'] = {'at': MS - DAY, 'key': 'claude:' + ids['tomb'], 'by': 'history'}
    by_id(e, ids['recent']).update(owner='host', state='ready', native_session_state='running')
    seat = e.sources.records[0]                   # the sealed program's member names a fork base in UNS001
    seat.setdefault('labels', {})['seat_base'] = ids['base']
    for name in ('mover', 'leaver', 'tomb', 'recent'):
        host.touch(by_id(e, ids[name]))
    host.touch(seat)

    second = plan(e, reader(e, OldSources, host))
    calls = len(host.sinces())
    assert plan(e, reader(e, NewSources, host)) == second
    assert host.sinces()[calls] == remembered     # only what changed is asked for
    rows = trim_rows(second)
    assert rows['claude:' + ids['base']]['reason'] == 'a pre-pass or fork base the program can fork again'
    assert rows['claude:' + ids['tomb']]['rule'] == 'R7' and rows['claude:' + ids['recent']]['rule'] == 'R3'
    assert rows['claude:' + ids['mover']]['program_core'] == 'UNS001' and rows['claude:' + ids['leaver']]['program_core'] is None

    # Reinstated: the tombstone is a live record again.
    del by_id(e, ids['tomb'])['archived']
    host.touch(by_id(e, ids['tomb']))
    third = plan(e, reader(e, OldSources, host))
    assert plan(e, reader(e, NewSources, host)) == third
    assert 'claude:' + ids['tomb'] in eligible(third)


@pytest.mark.parametrize('change', ['another-store', 'restored-lower-version', 'store-named-none', 'shape'])
def test_a_store_that_is_not_the_remembered_one_starts_again_from_the_beginning(trim_env, monkeypatch, change):
    """Two stores' versions never mix (items 17, 42-44): a new token, a version below the remembered one (a store
    restored from a backup keeps its token), an answer naming no store, or a changed key list resync in full."""
    e = trim_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    ids = stage(e)
    host = VersionedHost(e.sources.records)
    for _ in range(5):                                  # History remembers a version past the store's backup point
        host.touch(e.sources.records[0])
    assert plan(e, reader(e, NewSources, host)) == plan(e, reader(e, OldSources, host))
    by_id(e, ids['idle'])['program'] = '[ap:UNS001]'    # a change the other store holds and the remembered rows do not
    if change == 'another-store':
        host.rebuild('store-2', version=host.version + 50)
    elif change == 'restored-lower-version':
        host.rebuild('store-1', version=0)
    elif change == 'store-named-none':
        host.rebuild(None, version=host.version + 5)
    else:
        host.touch(by_id(e, ids['idle']))
        monkeypatch.setattr(h, 'REMEMBERED_SHAPE', json.dumps([['execution_id'], []]))
    calls = len(host.sinces())
    new = plan(e, reader(e, NewSources, host))
    assert new == plan(e, reader(e, OldSources, host))
    assert trim_rows(new)['claude:' + ids['idle']]['program_core'] == 'UNS001'
    assert 0 in host.sinces()[calls:]                  # walked again from the beginning
    state = dict(sqlite3.connect(e.tmp / 'remembered' / 'host-rows.sqlite3').execute('SELECT key, value FROM remembered'))
    assert (state == {}) if change == 'store-named-none' else (json.loads(state['store']) == host.token)


def test_the_old_way_is_answered_as_it_is_and_nothing_is_remembered(trim_env, monkeypatch):
    """K0's fallback body (a host without questions: version None, a full resync) is today's answer: the plan equals the
    old one and no remembered rows are written (item 17: remember nothing from it)."""
    e = trim_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    stage(e)
    host = VersionedHost(e.sources.records, questions=False)
    assert plan(e, reader(e, NewSources, host)) == plan(e, reader(e, OldSources, host))
    assert any(method == 'list' and params.get('all') is True for method, params in host.calls)
    assert ('changes', {'since': 0, 'fields': 'summary'}) in host.calls   # asked first, refused, answered the old way
    assert not (e.tmp / 'remembered' / 'host-rows.sqlite3').exists()


def test_remembered_rows_hold_only_the_trim_keys_and_the_trim_reads_no_other_key(trim_env, monkeypatch):
    """The Conductor's condition (items 42-44): the mirror keeps only the keys the trim rules read. The guard runs the
    whole-inventory plan on recording rows: every key the trim reads from an every-record row is in the key lists."""
    e = trim_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    ids = stage(e)
    host = VersionedHost(e.sources.records)
    e.sources.records[0].setdefault('labels', {})['seat_base'] = ids['base']
    by_id(e, ids['recent']).update(pending_recovery='r1', run_dir='/fixture/run/x', labels={'title': 't', 'pre_pass': 1})
    seen, labels_seen = set(), set()

    class Recording(dict):
        def __init__(self, row, keys):
            super().__init__(row)
            self.keys = keys
            if isinstance(row.get('labels'), dict):
                dict.__setitem__(self, 'labels', Recording(row['labels'], labels_seen))

        def __getitem__(self, key):
            self.keys.add(key)
            return super().__getitem__(key)

        def get(self, key, default=None):
            self.keys.add(key)
            return super().get(key, default)

        def __contains__(self, key):
            self.keys.add(key)
            return super().__contains__(key)

    class Guarded(OldSources):
        def host_list(self, **selector):
            rows = old_host_list(self, **selector)
            return [Recording(row, seen) for row in rows] if selector.get('all') else rows

    assert plan(e, reader(e, Guarded, host)) == plan(e, reader(e, NewSources, host))
    assert seen and seen <= set(h.TRIM_RECORD_KEYS) | {'labels'}, seen - set(h.TRIM_RECORD_KEYS)
    assert labels_seen <= set(h.TRIM_LABEL_KEYS), labels_seen - set(h.TRIM_LABEL_KEYS)
    con = sqlite3.connect(e.tmp / 'remembered' / 'host-rows.sqlite3')
    stored = [json.loads(zlib.decompress(blob)) for (blob,) in con.execute('SELECT row FROM host_rows')]
    assert len(stored) == len(e.sources.records)
    assert all(set(row) <= set(h.TRIM_RECORD_KEYS) | {'labels'} for row in stored)
    assert all(set(row.get('labels') or {}) <= set(h.TRIM_LABEL_KEYS) for row in stored)


def test_a_remembered_write_applies_only_over_the_state_its_read_began_from(tmp_path):
    """Compare-and-set: a reader whose walk began before another reader advanced the rows writes nothing."""
    rows = h.RememberedHostRows(tmp_path / 'host-rows.sqlite3')
    con = rows._open(create=True)
    first = {'cc-a': {'execution_id': 'cc-a', 'state': 'exited'}}
    assert rows._replace(con, (None, 0), 'store-1', 7, first, fresh=True) == list(first.values())
    assert rows._state(con) == ('store-1', 7)
    assert rows._replace(con, (None, 0), 'store-1', 9, {'cc-b': {'execution_id': 'cc-b'}}, fresh=True) is None
    assert rows._state(con) == ('store-1', 7)
    assert [r['execution_id'] for r in rows._replace(con, ('store-1', 7), 'store-1', 9,
                                                     {'cc-b': {'execution_id': 'cc-b'}}, fresh=False)] == ['cc-a', 'cc-b']
    con.close()


def test_a_page_that_makes_no_progress_is_a_failure_never_a_loop(tmp_path, monkeypatch):
    def stuck(call, since, *, fields='card', limit=None, **key):
        return {'rows': [], 'has_more': True, 'version': since, 'store': 's'}
    monkeypatch.setattr(client, 'ask_changes', stuck)
    with pytest.raises(ValueError, match='no progress'):
        h.RememberedHostRows(tmp_path / 'host-rows.sqlite3').read(lambda method, **params: None)


@pytest.mark.parametrize('questions', [True, False], ids=['new-host', 'old-host'])
def test_selected_reads_ask_session_and_inventory_and_equal_the_old_reads(trim_env, monkeypatch, questions):
    """One id asks ``session``, several ``inventory by ids`` (500 a question), each program ``inventory by program``;
    every answer equals the old v1 read row for row, on a host answering the questions (pages followed by cursor) and
    on an older one (the helpers' old way); no read widens to every record, waits or asks health."""
    e = trim_env
    ids = stage(e)
    host = VersionedHost(e.sources.records, questions=questions)
    asked = []
    for name in ('ask_session', 'ask_inventory'):
        real = getattr(client, name)
        monkeypatch.setattr(client, name, lambda *a, _real=real, _name=name, **k: asked.append((_name, a[1:], k)) or _real(*a, **k))
    old, new = reader(e, OldSources, host), reader(e, NewSources, host)
    every = sorted(r['execution_id'] for r in e.sources.records)
    for selector in ({'execution_ids': [ids['idle']]}, {'execution_ids': every}, {'execution_ids': ['cc-' + uid(99)]},
                     {'execution_ids': []}, {'programs': ['UNS001']}, {'programs': ['ABC123', 'UNS001', 'ABC123']},
                     {'programs': ['[ap:UNS001]']}, {'programs': ['NONE01']}):
        assert new.host_list(**selector) == old.host_list(**selector), selector
    names = [name for name, _args, _kw in asked]
    assert names.count('ask_session') == 2
    assert {(args[0], json.dumps(args[1])) for name, args, _kw in asked if name == 'ask_inventory'} == {
        ('ids', json.dumps(every)), ('program', '"UNS001"'), ('program', '"ABC123"'), ('program', '"NONE01"')}
    assert ('ask_inventory', ('program', 'UNS001'), {'fields': 'summary', 'cursor': None}) in asked
    assert all(kw.get('fields') == 'summary' for _name, _args, kw in asked)
    assert not any(params.get('all') for method, params in host.calls if method == 'list')
    assert not any(method in ('health', 'changes') for method, _params in host.calls)
    assert any(method == 'inventory' and params.get('cursor') for method, params in host.calls) == questions
    monkeypatch.setattr(h, 'INVENTORY_IDS', 3)
    assert new.host_list(execution_ids=every) == old.host_list(execution_ids=every)
    with pytest.raises(ValueError, match='History reads the host'):
        new.host_list(socket='[ap:SOCKET]')


def test_an_unreadable_host_is_a_recorded_source_failure_never_an_empty_set(trim_env, monkeypatch):
    e = trim_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    ids = stage(e)

    class Down:
        def call(self, method, *, wait=None, **params):
            assert wait is False
            raise client.HostNotSent(ConnectionRefusedError('fixture host down'))

    new = reader(e, NewSources, Down())
    for selector in ({'all': True}, {'execution_ids': [ids['idle']]}, {'execution_ids': [ids['idle'], ids['old']]},
                     {'programs': ['UNS001']}):
        with pytest.raises(OSError):
            new.host_list(**selector)
    result = plan(e, new)
    assert any(f['source'] == 'claude' and f.get('core') is None for f in result['source_failures'])
    rows = trim_rows(result)
    assert not eligible(result) & {'claude:' + ids[name] for name in ('idle', 'old', 'manager')}
    assert rows['claude:' + ids['old']]['rule'] == 'R3'


# ------------------------------------------------------------------------------------ the quota row source (item 15)

def quota_records():
    from test_oc_backend import NOW, PERSONAL, frame
    rows = [{'execution_id': f'cc-{n}', 'native_uuid': str(n), 'role': 'worker', 'owner': 'gone', 'state': 'exited',
             'last_rate_limit_info': frame(seven=.1 * n), 'last_rate_limit_cursor': f'id:{n}',
             'last_rate_limit_at': NOW - 100 + n, 'account': PERSONAL} for n in range(1, 4)]
    return rows, NOW, PERSONAL


class NoListHost:
    def call(self, method, **params):
        raise AssertionError('the quota readers asked the host ' + method + ': rows come from quota_rows only')


def test_usage_meter_reads_the_one_quota_row_source_once_per_command(monkeypatch):
    """oc_usage's rows are quota_rows(host) for every login (no account), read once per command, still record-shaped,
    and the annual meter's binding is handed the same rows by callable, as oc_posture expects."""
    rows, now, personal = quota_records()
    host, reads = NoListHost(), []
    monkeypatch.setattr(oc_backend, 'connect', lambda **kw: reads.append(('connect', kw)) or host)

    def quota_rows(given, **kw):
        assert given is host and kw == {}
        reads.append('quota_rows')
        return rows
    monkeypatch.setattr(oc_backend, 'quota_rows', quota_rows, raising=False)
    meter = oc_usage.ClaudeMeterRead(now=now)
    assert meter.rows() is rows and meter.rows() is rows
    assert reads == [('connect', {'require_seats': False, 'wait': False}), 'quota_rows']
    handed = {}

    def binding(label, rows_of):
        handed['rows'] = rows_of()
        return {'label': label}
    monkeypatch.setattr(oc_backend, 'annual_meter_binding', binding)
    assert meter.binding('personal') == {'label': 'personal'} and handed['rows'] is rows
    expected = oc_backend.quota_line(oc_backend.quota_snapshot(rows, now, account=personal))
    assert oc_usage.claude_frame_line(account=personal, now=now) == expected and 'seven-day 30%' in expected
    assert oc_usage.claude_frame_line(rows=rows, account=personal, now=now) == expected


def test_usage_meter_keeps_an_unreachable_host_apart_from_no_frame(monkeypatch):
    def down(given, **kw):
        raise client.HostNotSent(ConnectionRefusedError('fixture host down'))
    monkeypatch.setattr(oc_backend, 'connect', lambda **kw: NoListHost())
    monkeypatch.setattr(oc_backend, 'quota_rows', down, raising=False)
    meter = oc_usage.ClaudeMeterRead()
    assert meter.rows() == [] and meter._host_unavailable is True
    assert oc_usage.claude_frame_line() is None


def test_boom_quota_check_reads_the_one_row_source_and_answers_as_on_those_records(monkeypatch):
    """quota_check feeds quota_rows(host) to _annual_guard_snapshot or quota_snapshot exactly as it fed the old list."""
    rows, now, personal = quota_records()
    monkeypatch.setattr(oc_backend, 'connect', lambda **kw: NoListHost())
    monkeypatch.setattr(oc_backend, 'quota_rows', lambda given, **kw: rows if kw == {} else pytest.fail(kw), raising=False)
    monkeypatch.setattr(oc_backend, 'selected_account', lambda: personal)
    monkeypatch.setattr(oc_backend, '_quota_usage', lambda account, now: {'ok': False})   # no usage-endpoint read
    expected = oc_backend.quota_line(oc_backend.quota_snapshot(rows, include_extra_usage=True))
    assert 'seven-day 30%' in expected and oc_view_summary.quota_check() == (None, expected)
    fed, quota_snapshot, guard = [], oc_backend.quota_snapshot, oc_backend._annual_guard_snapshot
    monkeypatch.setattr(oc_backend, 'quota_snapshot', lambda r, *a, **k: fed.append(('quota', r)) or quota_snapshot(r, *a, **k))
    monkeypatch.setattr(oc_backend, '_annual_guard_snapshot', lambda r, *a: fed.append(('annual', r)) or guard(r, *a))
    route = SimpleNamespace(annual=None, account=personal, binding=None, monthly_identity=None)
    assert oc_view_summary.quota_check(route=route) == (None, '🔋 Max quota: weekly 30% · account personal · stored login')
    assert fed[0][0] == 'quota' and fed[0][1] is rows
    oc_view_summary.quota_check(route=SimpleNamespace(annual={'label': 'x', 'revision': 1}, account=personal,
                                                      binding=None, monthly_identity=None))
    assert fed[1][0] == 'annual' and fed[1][1] is rows


def test_quota_sites_on_c1s_quota_rows_answer_as_on_every_record(monkeypatch):
    """Against C1's own quota_rows (1d6170df) on a host without questions: the frame line and the boom's check equal
    the same facts computed from every record, and the meter's rows are quota_rows' rows."""
    rows, now, personal = quota_records()

    class OldHost:
        health = {}                       # no `questions` announced: quota_rows keeps today's one read

        def __init__(self):
            self.calls = []

        def call(self, method, **params):
            assert method == 'list' and 'all' not in params
            self.calls.append(params)
            return list_view(copy.deepcopy(rows), params, now=now)

    host = OldHost()
    monkeypatch.setattr(oc_backend, 'connect', lambda **kw: host)
    monkeypatch.setattr(oc_backend, 'selected_account', lambda: personal)
    monkeypatch.setattr(oc_backend, '_quota_usage', lambda account, now: {'ok': False})
    assert oc_usage.ClaudeMeterRead(now=now).rows() == oc_backend.quota_rows(host)
    assert oc_usage.claude_frame_line(account=personal, now=now) == oc_backend.quota_line(
        oc_backend.quota_snapshot(rows, now, account=personal))
    assert oc_view_summary.quota_check() == (None, oc_backend.quota_line(
        oc_backend.quota_snapshot(rows, include_extra_usage=True)))
    assert host.calls and all(params.get('summary') is True for params in host.calls)
