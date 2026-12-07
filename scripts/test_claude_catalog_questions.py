"""Line A (contract rev 1 [ap:HHYXMF] §4; [ap:BQKQDF] items 39, 40, 42, 43, 60): the six questions answer what K0's
client helpers' fallbacks answer today, on random stores.

Each store is ``test_claude_catalog_v1``'s random store: tombstones, records with no timestamp, undecodable rows,
every ownership shape, and resident sessions with live fields. It is enriched with what the questions read: models
with measured windows, quota frames on three logins and their epochs (timed and untimed, the annual lane included),
a pending recovery and a last receipt with their rows, and busy tombstones (item 60). A question is asked through
``Host.dispatch``, so the core's Catalog answers it from the cards; a fallback is K0's own helper, given a ``call``
that answers v1 from the old path at the same frozen instant. Where the contract states a difference, the test states
it: ``live`` leaves out kept tombstones (item 40); ``quota`` is judged by what ``oc_backend``'s choosing rule picks
from its candidates against every record (§4, item 62); ``changes`` follows versions instead of resyncing in full.
No test reads ``cards``.
"""
import json
import os
import sqlite3
import time
import uuid

import pytest

import oc_backend
import test_claude_catalog_v1 as base
from claude_headless import catalog, client
from claude_headless.catalog import rules
from claude_headless.client import (HostError, ask_changes, ask_inventory, ask_live, ask_quota, ask_seat_facts,
                                    ask_session)

NOW = base.NOW
LOGINS = (('personal', 'a1' * 32), ('third', 'b2' * 32), ('work', 'c3' * 32))
MODELS = {'claude-opus-5-5': 1_000_000, 'claude-sonnet-5-5': 200_000, 'claude-haiku-5-5': 64_000}
REVISION = 'ab' * 16


def enrich(records, rng):
    """What the questions read, on base.record's records (each record's windows only under its current model)."""
    for value in records:
        model = rng.choice(list(MODELS) + [None])
        value.pop('context_windows', None)
        value['actual_model'] = model
        if model is not None and rng.random() < 0.8:
            value['context_windows'] = {model: MODELS[model]}
        if rng.random() < 0.15:
            value['last_input_uuid'] = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        lane = rng.random()
        if lane < 0.35:  # a stored-lane frame: a login's epoch, or the legacy unattributed one
            login = rng.choice(LOGINS + (None,))
            account = None if login is None else {'label': login[0], 'epoch': rng.choice([1, 2, 3]),
                                                   'identity': login[1], 'config_dir': '/rig/' + login[0]}
            value.update(account=account, last_rate_limit_account=account,
                         last_rate_limit_generation=value['generation'] if rng.random() < 0.8 else 99,
                         last_rate_limit_at=rng.choice([NOW - rng.uniform(0, 40 * 86400), None]),
                         last_rate_limit_cursor=f'x:{rng.randrange(1000)}' if rng.random() < 0.9 else 'garbage',
                         last_rate_limit_info={'status': rng.choice(['allowed', 'rejected']),
                                               'rateLimitType': 'five_hour', 'resetsAt': int(NOW + 3600),
                                               'utilization': round(rng.random(), 3)},
                         credential_binding={'mode': 'oauth', 'label': (login or ('default',))[0]})
        elif lane < 0.5:  # an annual candidate, framed or not
            account = {'label': 'personal', 'epoch': rng.choice([4, 5]), 'identity': LOGINS[0][1],
                       'config_dir': '/rig/personal'}
            value.update(account=account, credential_binding={
                'mode': 'annual_oauth', 'label': 'personal', 'revision': REVISION, 'config_dir': '/rig/annual',
                'identity': rng.choice([LOGINS[0][1], None])})
            if rng.random() < 0.6:
                value.update(last_rate_limit_account=account if rng.random() < 0.85 else dict(account, epoch=9),
                             last_rate_limit_generation=value['generation'],
                             last_rate_limit_at=NOW - rng.uniform(0, 20 * 86400),
                             last_rate_limit_cursor=f'y:{rng.randrange(1000)}',
                             last_rate_limit_info={'status': 'allowed', 'rateLimitType': 'seven_day',
                                                   'resetsAt': int(NOW + 86400), 'utilization': round(rng.random(), 3)})
    for value in rng.sample([r for r in records if r.get('archived')], 3):  # busy tombstones on one socket (item 60)
        value.update(pending_message_uuids=['m-late'], socket='[ap:SOCK01]', role='worker')


def store(tmp_path, seed, monkeypatch):
    host, rng, records = base.build(tmp_path, seed, n=90, enrich=enrich)
    held = base.residents(host, rng, records)
    for value in records:
        sid = value['native_uuid']
        if value.get('pending_recovery'):
            host.store.put('recoveries', sid, {'recovery_id': value['pending_recovery'], 'phase': 'due'},
                           key=value['pending_recovery'])
        if value.get('last_input_uuid') and rng.random() < 0.7:
            host.store.put('receipts', sid, {'message_uuid': value['last_input_uuid'], 'state': 'accepted'},
                           key=value['last_input_uuid'])

    class Frozen:  # the fallback's window clock is the host's frozen instant, as the question's is
        def __getattr__(self, name):
            return getattr(time, name)

        def time(self):
            return NOW
    monkeypatch.setattr(client, 'time', Frozen())
    monkeypatch.setattr('claude_headless.accounts.known_login_expiry', lambda binding, **_: None)
    return host, rng, records, held


def close(host):
    host.store.db.close()
    os.close(host.host_lock)


def old_call(host):
    """K0's ``call``: v1 from the old path, with the wire's error form."""
    from claude_headless.errors import error_dict

    def call(method, **params):
        try:
            return base.ask(host, method, params, old=True)
        except Exception as error:
            raise HostError(f'{type(error).__name__}: {error}', error=error_dict(error)) from error
    return call


def asked(host, method, **params):
    return base.ask(host, method, params)


def walked(host, method, **params):
    """Every page of a question, its head checked on each: (rows, last answer)."""
    found, cursor = [], None
    while True:
        answer = asked(host, method, **params, **({'cursor': cursor} if cursor else {}))
        assert type(answer['version']) is int and isinstance(answer['store'], str)
        found += answer['rows']
        if not answer['has_more']:
            return found, answer
        cursor = answer['cursor']


def plain(answer):
    return {key: value for key, value in answer.items() if key not in ('version', 'store', 'fallback')}


CURRENCY = {'version', 'record_rowid', 'session_rowid', 'resident', 'settled_at'}  # P1 §5.9, flat in a card row


def bodies(rows, fields='card'):
    """Old clients ignore currency and the additive card1/writer keys (P1 §5.9, P2 §8)."""
    if fields != 'card':
        return rows
    assert all(CURRENCY <= set(row) for row in rows)
    assert all(row['card1']['format'] == 'card/1' for row in rows)
    return [{key: value for key, value in row.items() if key not in CURRENCY | {'card1', 'writer'}} for row in rows]


def same(a, b):
    def legacy(value):
        if isinstance(value, dict):
            return {key: legacy(item) for key, item in value.items() if key not in ('card1', 'writer')}
        if isinstance(value, list):
            return [legacy(item) for item in value]
        return value
    a, b = legacy(a), legacy(b)
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


def by_id(rows):
    return sorted(rows, key=lambda row: str(row.get('execution_id') or row.get('id')))


SEEDS = range(4)


@pytest.mark.parametrize('seed', SEEDS)
def test_session_equals_its_fallback(tmp_path, seed, monkeypatch):
    host, rng, records, held = store(tmp_path, seed, monkeypatch)
    try:
        call = old_call(host)
        ids = [r['execution_id'] for r in rng.sample(records, 25)] + [r['execution_id'] for r in held]
        ids += ['cc-' + str(uuid.uuid4()), records[0]['native_uuid']]  # unknown; a bare uuid
        for eid in ids:
            for fields in ('card', 'summary', 'record'):
                for window_for in (None, 'claude-opus-5-5', 'sonnet', 'claude-nope-9'):
                    params = dict(fields=fields, include=['recovery', 'last_receipt', 'synthetic'],
                                  **({'window_for': window_for} if window_for else {}))
                    mine = asked(host, 'session', id=eid, **params)
                    if mine['row'] is not None:
                        mine['row'], = bodies([mine['row']], fields)
                    assert same(plain(mine), plain(ask_session(call, eid, **params))), (eid, params)
    finally:
        close(host)


@pytest.mark.parametrize('seed', SEEDS)
def test_live_equals_its_fallback_less_kept_tombstones(tmp_path, seed, monkeypatch):
    host, rng, records, held = store(tmp_path, seed, monkeypatch)
    try:
        call = old_call(host)
        tombs = {r['execution_id'] for r in records if r.get('archived') and rules.is_kept(r)}
        assert tombs  # the enrichment's busy tombstones are kept
        for fields in ('card', 'summary', 'record'):
            for role in (None, 'worker', 'Manager'):
                params = dict(fields=fields, **({'role': role} if role else {}))
                rows, _ = walked(host, 'live', limit=5, **params)
                rows = bodies(rows, fields)
                theirs = ask_live(call, **params)['rows']
                kept = [row for row in theirs if (row.get('execution_id') or row.get('id')) not in tombs]
                assert same(by_id(rows), by_id(kept)), params  # item 40: kept tombstones stay on v1 list live
    finally:
        close(host)


@pytest.mark.parametrize('seed', SEEDS)
def test_inventory_equals_its_fallback_by_every_key(tmp_path, seed, monkeypatch):
    host, rng, records, held = store(tmp_path, seed, monkeypatch)
    try:
        call = old_call(host)
        values = {'role': ['worker', 'Manager', 'nobody'], 'program': ['AAAAAA', '[ap:BBBBBB]', ' [ap:CCCCCC] ', 'x'],
                  'socket': ['[ap:SOCK01]', 'SOCK02', 'x [ap:SOCK02] y', 'plain'], 'parent': ['cc-parent', 'none'],
                  'launched_by': ['cc-a', 'cc-b'], 'title': ['session 3', 'session 99'],
                  'ids': [[r['execution_id'] for r in rng.sample(records, 6)] + [records[1]['native_uuid'],
                                                                                 'cc-' + str(uuid.uuid4())]],
                  'prefix': [records[2]['native_uuid'][:8], records[3]['native_uuid'][:8].upper()],
                  'window': [3600, 5 * 86400, 30 * 86400], 'all': [None]}
        for by, choices in values.items():
            for value in choices:
                for fields in ('card', 'summary', 'record'):
                    params = dict(fields=fields, **({'value': value} if value is not None else {}),
                                  **({'purpose': 'maintenance'} if by == 'all' else {}))
                    rows, _ = walked(host, 'inventory', by=by, limit=4, **params)
                    rows = bodies(rows, fields)
                    theirs = ask_inventory(call, by, **params)['rows']
                    assert same(rows, theirs), (by, value, fields)
                    if fields != 'card':  # newest: N on records (a card body cannot say its record's recency)
                        newest = asked(host, 'inventory', by=by, newest=3, **params)
                        assert same(newest['rows'], ask_inventory(call, by, newest=3, **params)['rows']), (by, value)
    finally:
        close(host)


@pytest.mark.parametrize('seed', SEEDS)
def test_changes_reach_every_card_and_equal_a_full_resync(tmp_path, seed, monkeypatch):
    host, rng, records, held = store(tmp_path, seed, monkeypatch)
    try:
        call = old_call(host)
        for key in (None, ('role', 'worker'), ('program', 'AAAAAA'), ('socket', '[ap:SOCK02]'), ('parent', 'cc-parent'),
                    ('ids', [r['execution_id'] for r in records[:7]])):
            extra = {} if key is None else {key[0]: key[1]}
            rows, since, versions = [], 0, []
            while True:  # item 43: each answer's version is what it is complete through; pass it as since
                answer = asked(host, 'changes', since=since, limit=6, fields='record', **extra)
                rows += answer['rows']
                versions.append(answer['version'])
                since = answer['version']
                if not answer['has_more']:
                    break
            assert versions == sorted(versions)
            theirs = ask_changes(call, 0, fields='record', **extra)['rows']
            assert same(by_id(rows), by_id(theirs)), key
            assert asked(host, 'changes', since=since, **extra)['rows'] == []  # complete through its version
        moved = dict(records[5], close_reason='moved')
        host.store.put('sessions', moved['native_uuid'], moved)
        after = asked(host, 'changes', since=since)
        assert [row['id'] for row in after['rows']] == [moved['execution_id']] and after['version'] > since
    finally:
        close(host)


def accounts_of(records):
    found = [dict(oc_backend.DEFAULT_ACCOUNT), {'label': 'personal', 'epoch': 3, 'identity': None, 'config_dir': '/x'}]
    for record in records:
        for key in ('account', 'last_rate_limit_account'):
            if isinstance(record.get(key), dict) and record[key] not in found:
                found.append(record[key])
    return found


@pytest.mark.parametrize('seed', SEEDS)
def test_quota_candidates_choose_what_every_record_chooses(tmp_path, seed, monkeypatch):
    """§4: quota_snapshot(candidates) == quota_snapshot(all records), every account, by identity too, annual lane
    included (item 39's shape); seat_facts embeds the same answer."""
    host, rng, records, held = store(tmp_path, seed, monkeypatch)
    try:
        every = [record for _, record, _ in host.store.session_records()]
        # Item 58: a stored-lane frame with no time is never a candidate (the one ruled difference: it changes an
        # answer only for a login whose every frame is untimed, which today's rule would pick at -inf).
        timed = [r for r in every if oc_backend._is_annual(r.get('credential_binding'))
                 or not (isinstance(r.get('last_rate_limit_info'), dict) and r['last_rate_limit_info'])
                 or (type(r.get('last_rate_limit_at')) in (int, float) and abs(r['last_rate_limit_at']) < float('inf'))]
        whole = asked(host, 'quota')
        for account in accounts_of(records):
            def snap(rows):
                return oc_backend.quota_snapshot(rows, now=NOW, login_at=0, account=account)
            truth = snap(timed)
            assert same(snap(whole['stored']), truth), account
            if account.get('identity'):
                scoped = asked(host, 'quota', identity=account['identity'])
                assert same(snap(scoped['stored']), truth), account
        binding = {'mode': 'annual_oauth', 'label': 'personal', 'revision': REVISION}
        annual = asked(host, 'quota', annual={'label': 'personal', 'revision': REVISION})['annual']
        rows = annual['frames'] + [{'execution_id': 'binding', 'generation': 1, 'account': {'label': 'personal'},
                                    'credential_binding': found} for found in annual['bindings']]
        for account in [a for a in accounts_of(records) if a.get('label') == 'personal']:
            assert same(oc_backend._annual_quota_snapshot(rows, NOW, account, binding),
                        oc_backend._annual_quota_snapshot(every, NOW, account, binding)), account
        candidates = [r for r in every if oc_backend._generation_binding(r, 'personal') == binding]
        assert {json.dumps(b, sort_keys=True) for b in annual['bindings']} == {
            json.dumps(r['credential_binding'], sort_keys=True) for r in candidates}
        assert annual['any_ready'] == any(r.get('state') == 'ready' or oc_backend._matches_annual_frame(r, binding)
                                          for r in candidates)
        assert same(plain(asked(host, 'seat_facts', socket='[ap:SOCK03]')['quota']), plain(whole))
        assert ask_quota(old_call(host))['stored']  # the fallback's candidates: today's default window
    finally:
        close(host)


@pytest.mark.parametrize('seed', SEEDS)
def test_seat_facts_equals_its_fallback_busy_tombstones_included(tmp_path, seed, monkeypatch):
    host, rng, records, held = store(tmp_path, seed, monkeypatch)
    try:
        call = old_call(host)
        busy_tombs = [r for r in records if r.get('archived') and rules.is_busy(r)]
        assert busy_tombs  # item 60's fixture
        for socket in ('[ap:SOCK01]', 'x [ap:SOCK02] y', '[ap:SOCK03]', 'plain', '[ap:NOSOCK]'):
            for title in (None, 'session 3', 'session 99'):
                params = {'title': title} if title else {}
                mine = asked(host, 'seat_facts', socket=socket, **params)
                theirs = ask_seat_facts(call, socket, **params)
                for key in ('busy_on_socket', 'seats_busy', 'title_taken'):
                    assert same(mine[key], theirs[key]), (socket, title, key)
        mine = asked(host, 'seat_facts', socket='[ap:SOCK01]')
        on_socket = {r['execution_id'] for r in busy_tombs if rules.socket_core(r.get('socket')) == 'SOCK01'
                     and r.get('role') != 'Manager'}
        assert on_socket and {row['id'] for row in mine['busy_on_socket']} >= on_socket  # tombstones counted (60)
        assert mine['seats_busy'] >= sum(1 for r in busy_tombs if r.get('role') in ('worker', 'helper', 'base'))
    finally:
        close(host)


def test_a_rebuilt_or_dropped_catalog_answers_with_a_new_store_token(tmp_path, monkeypatch):
    """Item 42: every answer carries the Catalog's token; a rebuilt or a dropped Catalog has a new one, its versions
    keep rising after a rebuild, and its answers are the same."""
    host, rng, records, held = store(tmp_path, 1, monkeypatch)
    sid = records[4]['execution_id']
    try:
        before = asked(host, 'session', id=sid)
        listed = base.ask(host, 'list', {'all': True})
        host.catalog.rebuild(all=True)
        assert host.catalog.run_pending() and host.catalog.serving()
        rebuilt = asked(host, 'session', id=sid)
        assert rebuilt['store'] != before['store'] and rebuilt['version'] > before['version']
        # its row's version is the rebuilt Catalog's (P1 §5.9): the body is the same
        assert same(bodies([rebuilt['row']]), bodies([before['row']]))
        assert same(base.ask(host, 'list', {'all': True}), listed)
        changed = asked(host, 'changes', since=before['version'], limit=500)
        assert len(changed['rows']) == len(asked(host, 'inventory', by='all', purpose='maintenance', limit=500)['rows'])
    finally:
        close(host)
    db = sqlite3.connect(tmp_path / 'state' / 'host.sqlite3')
    db.executescript('DROP TABLE cards; DROP TABLE catalog_meta;')
    db.close()
    again = base.Host(tmp_path / 'state', tmp_path / 'h2.sock', launch_builder=base.builder, auth_check=base.auth,
                      clock=base.Clock(NOW), monotonic=base.Clock(base.MONO))
    try:
        assert not again.catalog.serving() and again.catalog.run_pending()
        dropped = asked(again, 'session', id=sid)
        assert dropped['store'] not in (before['store'], rebuilt['store'])
        assert same(bodies([dropped['row']]), bodies([rebuilt['row']]))
    finally:
        close(again)


def test_a_new_store_epoch_reissues_the_store_token(tmp_path, monkeypatch):
    """Item 77: attach re-issues the store token when the store's epoch (``meta.store_epoch``, absent = 0) has moved
    since the Catalog last recorded it, so after a machine crash every follower resyncs in full once; the same epoch
    keeps the token. The reader switch is committed through the store."""
    host, rng, records, held = store(tmp_path, 2, monkeypatch)
    sid = records[4]['execution_id']
    first = asked(host, 'session', id=sid)['store']
    close(host)

    def reopen(name):
        again = base.Host(tmp_path / 'state', tmp_path / name, launch_builder=base.builder, auth_check=base.auth,
                          clock=base.Clock(NOW), monotonic=base.Clock(base.MONO))
        assert again.catalog.run_pending() and again.catalog.serving()
        return again
    again = reopen('h2.sock')
    kept = asked(again, 'session', id=sid)['store']
    close(again)
    db = sqlite3.connect(tmp_path / 'state' / 'host.sqlite3')
    db.execute("INSERT OR REPLACE INTO meta VALUES ('store_epoch', '1')")
    db.commit()
    db.close()
    third = reopen('h3.sock')
    try:
        moved = asked(third, 'session', id=sid)['store']
        assert kept == first and moved != first
        assert catalog.set_reader_mode(third, 'on') == 'on' and catalog.reader_mode(third) == 'on'
        assert not third.store.db.in_transaction  # committed, not left open
    finally:
        close(third)
    fourth = reopen('h4.sock')
    try:
        assert asked(fourth, 'session', id=sid)['store'] == moved  # the epoch recorded: no second resync
    finally:
        close(fourth)
