"""P-1: finite byte-bounded full-record enumeration, both compatibility directions, no live host."""
import asyncio
import base64
import json
import uuid

import pytest

from claude_headless.host import Host, list_view
from claude_headless import wire
from test_claude_health import close, host_at


def record(n, **extra):
    sid = str(uuid.UUID(int=n))
    return {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1, 'state': 'exited',
            'owner': 'gone', 'exit_code': 0, 'role': 'worker', 'first_launched_at': 1, **extra}


def packet_size(page):
    return len(json.dumps({'ok': True, 'result': page}, ensure_ascii=False, separators=(',', ':')).encode())


def enumerate_view(rows, **params):
    from claude_headless.client import list_all
    return list_all(lambda method, **request: list_view(rows, request), all=True, **params)


def test_pages_cross_a_boundary_without_changing_full_or_summary_selection():
    rows = [record(n, socket='[ap:SOCKET]' if n % 2 else '[ap:OTHERX]', launch={'argv': ['claude'] * 40})
            for n in (5, 2, 7, 1, 4, 3, 6)]
    full = enumerate_view(rows, limit=2)
    assert full == sorted(rows, key=lambda row: row['native_uuid'])
    summary = enumerate_view(rows, limit=1, summary=True, socket='[ap:SOCKET]')
    assert [row['execution_id'] for row in summary] == [record(n)['execution_id'] for n in (1, 3, 5, 7)]
    assert all(row['summary'] is True and 'launch' not in row for row in summary)
    assert list_view(rows, {'all': True}) == rows  # OLD client x NEW host: original order/content/array.


def test_every_reply_fits_exact_utf8_wire_envelope_near_the_limit():
    rows = [record(n, label='漢🙂\\\n' * (20 + n)) for n in range(1, 15)]
    params = {'all': True, 'paged': True, 'limit': 100}
    first = list_view(rows, {**params, 'limit': 2}, now=100)
    budget = packet_size(first)  # Exact boundary: two rows and the nonterminal cursor just fit.
    pages, answered = [], []
    while True:
        page = list_view(rows, params, now=100, ipc_limit=budget)
        assert packet_size(page) <= budget
        pages.append(page)
        answered.extend(page['records'])
        if not page['has_more']:
            break
        params['cursor'] = page['cursor']
    assert len(pages[0]['records']) == 2 and packet_size(pages[0]) == budget
    assert len(pages) > 2 and answered == rows
    assert packet_size(rows) > budget * 3  # The original one-reply answer cannot fit this injected transport.


def test_one_oversize_record_fails_loudly_instead_of_an_empty_continuation():
    with pytest.raises(ValueError, match='one list record exceeds'):
        list_view([record(1, label='x' * 5000)], {'all': True, 'paged': True}, ipc_limit=2000)


def test_insert_and_state_replacement_between_pages_never_skip_or_repeat_stable_records():
    rows = [record(n) for n in (1, 3, 5, 7)]
    params = {'all': True, 'paged': True, 'limit': 1}
    first = list_view(rows, params)
    answered = first['records'][:]
    # SQLite REPLACE and cache/live overlays reorder/update records. The UUID order does not move.
    rows[:] = [record(7), record(3, state='ready', owner='host'), record(1), record(5), record(4), record(9)]
    cursor = first['cursor']
    while cursor:
        page = list_view(rows, {**params, 'cursor': cursor})
        answered.extend(page['records'])
        cursor = page['cursor']
    assert [row['native_uuid'] for row in answered] == [record(n)['native_uuid'] for n in (1, 3, 4, 5, 7)]
    assert answered[1]['owner'] == 'host'  # Current row evidence, not a cached record snapshot.
    # The new row ahead of the cursor inside the initial fence appears ONCE; beyond it waits for the next walk.
    assert sum(row['native_uuid'] == record(4)['native_uuid'] for row in answered) == 1
    assert record(9) in enumerate_view(rows)


@pytest.mark.parametrize('bad', ['', 'not-base64', 1, [], {}, base64.urlsafe_b64encode(b'[]').decode()])
def test_malformed_cursors_fail_without_restarting_the_walk(bad):
    with pytest.raises(ValueError, match='list cursor'):
        list_view([record(1), record(2)], {'all': True, 'paged': True, 'cursor': bad})


def test_cursors_bind_host_and_query_and_reject_missing_or_ahead_keys():
    rows = [record(n) for n in (1, 2, 3)]
    params = {'all': True, 'paged': True, 'limit': 1}
    cursor = list_view(rows, params, cursor_scope='host-a')['cursor']
    for records, scope, extra in ((rows, 'host-b', {}), (rows, 'host-a', {'summary': True}),
                                  (rows[1:], 'host-a', {}), (rows[:-1], 'host-a', {})):
        with pytest.raises(ValueError, match='list cursor'):
            list_view(records, {**params, **extra, 'cursor': cursor}, cursor_scope=scope)
    token = json.loads(base64.urlsafe_b64decode(cursor))
    token[-2] = token[-1]  # No forward range remains; never return a restarting/looping cursor.
    with pytest.raises(ValueError, match='list cursor'):
        list_view(rows, {**params, 'cursor': base64.urlsafe_b64encode(json.dumps(token).encode()).decode()},
                  cursor_scope='host-a')


def test_host_pages_complete_only_the_returned_rows_and_advertise_paging(tmp_path, monkeypatch):
    host = host_at(tmp_path)
    try:
        for n in range(1, 11):
            row = record(n)
            host.store.put('sessions', row['native_uuid'], row)
        from claude_headless.catalog import v1  # the Catalog's one completion step per answered row (line A)
        completed, original = [], v1.render
        monkeypatch.setattr(v1, 'render', lambda context, card, row: completed.append(card['sid']) or
                            original(context, card, row))
        page = asyncio.run(host.dispatch({'method': 'list', 'params': {'all': True, 'paged': True, 'limit': 2}}))
        assert len(page['records']) == len(completed) == 2 and page['has_more']
        assert asyncio.run(host.dispatch({'method': 'health'}))['list_paging'] == 1
        old = asyncio.run(host.dispatch({'method': 'list', 'params': {'all': True}}))
        assert isinstance(old, list) and len(old) == 10
    finally:
        close(host)


def test_role_narrows_before_any_row_is_completed_and_binds_the_cursor(tmp_path, monkeypatch):
    rows = [record(n, role='Manager' if n % 3 == 0 else 'worker') for n in range(1, 10)]
    managers = [row['execution_id'] for row in sorted(rows, key=lambda r: r['native_uuid']) if row['role'] == 'Manager']
    assert [row['execution_id'] for row in enumerate_view(rows, role='Manager', limit=1)] == managers
    assert [row['execution_id'] for row in list_view(rows, {'all': True, 'role': 'Manager'})] == managers
    for ignored in (None, '', 7, ['Manager']):  # A malformed role is ignored like any malformed value.
        assert len(list_view(rows, {'all': True, 'role': ignored})) == len(rows)
    cursor = list_view(rows, {'all': True, 'paged': True, 'limit': 1, 'role': 'Manager'})['cursor']
    with pytest.raises(ValueError, match='list cursor'):  # The role is part of the cursor's query.
        list_view(rows, {'all': True, 'paged': True, 'limit': 1, 'cursor': cursor})
    host = host_at(tmp_path)
    try:
        for row in rows:
            host.store.put('sessions', row['native_uuid'], row)
        from claude_headless.catalog import v1  # the Catalog's one completion step per answered row (line A)
        completed, original = [], v1.render
        monkeypatch.setattr(v1, 'render', lambda context, card, row: completed.append(card['sid']) or
                            original(context, card, row))
        page = asyncio.run(host.dispatch({'method': 'list', 'params': {
            'all': True, 'paged': True, 'summary': True, 'role': 'Manager'}}))
        assert [row['execution_id'] for row in page['records']] == managers and not page['has_more']
        assert len(completed) == len(managers)  # Workers are never completed for a Manager list.
    finally:
        close(host)


def test_new_client_old_host_uses_one_list_and_returns_the_original_array():
    from claude_headless.client import list_all
    rows, calls = [record(4), record(1)], []
    def old_host(method, **params):
        calls.append((method, params))
        assert method == 'list' and params['all'] is True
        return rows  # Old list_view ignores unknown paging parameters.
    assert list_all(old_host, all=True, summary=True) is rows
    assert len(calls) == 1  # No health read, no retry or second list.


def test_detection_is_not_cached_when_the_same_client_talks_to_a_replacement():
    from claude_headless.client import list_all
    rows, calls, new = [record(n) for n in range(1, 6)], [], [False]
    def call(method, **params):
        calls.append(method)
        return list_view(rows, params) if new[0] else rows
    assert list_all(call, all=True, limit=2) == rows and calls == ['list']
    new[0] = True  # Same object/socket path, replaced host process.
    assert list_all(call, all=True, limit=2) == rows and calls == ['list'] * 4
    new[0] = False
    assert list_all(call, all=True, limit=2) is rows and calls == ['list'] * 5


@pytest.mark.parametrize('reply', [None, {}, {'records': [], 'has_more': True, 'cursor': 'x'},
                                  {'records': [record(1)], 'has_more': 1, 'cursor': 'x'}])
def test_client_rejects_malformed_or_nonprogressing_pages(reply):
    from claude_headless.client import HostError, list_all
    with pytest.raises(HostError):
        list_all(lambda method, **params: reply)


def test_client_rejects_a_repeated_cursor_or_midwalk_legacy_array():
    from claude_headless.client import HostError, list_all
    for second in ({'records': [record(2)], 'has_more': True, 'cursor': 'same'}, [record(2)]):
        replies = iter([{'records': [record(1)], 'has_more': True, 'cursor': 'same'}, second])
        with pytest.raises(HostError):
            list_all(lambda method, **params: next(replies))


def test_async_reader_has_the_same_paging_and_old_host_fallback():
    from claude_headless.client import alist_all
    rows = [record(n) for n in range(1, 8)]
    async def scenario():
        async def new_host(method, **params):
            return list_view(rows, params)
        async def old_host(method, **params):
            return rows
        assert await alist_all(new_host, all=True, limit=2) == rows
        assert await alist_all(old_host, all=True) is rows
    asyncio.run(scenario())


@pytest.mark.parametrize('asynchronous', [False, True])
def test_successor_stale_list_cursor_discards_prefix_and_reenumerates_same_selection_once(asynchronous):
    from claude_headless.client import HostError, alist_all, list_all
    from claude_headless.errors import INVALID_LIST_CURSOR
    calls, successor = [], [False]
    old = [record(1, label='old prefix'), record(2)]
    new = [record(1, label='new prefix'), record(2), record(3)]
    def call(method, **params):
        calls.append((method, params.copy()))
        if params.get('cursor') and not successor[0]:
            successor[0] = True
            raise HostError('ValueError: invalid or stale list cursor', code=INVALID_LIST_CURSOR)
        return list_view(new if successor[0] else old, params,
                         now=100, cursor_scope='successor' if successor[0] else 'old')
    selection = {'socket': '[ap:SOCKET]', 'summary': True, 'limit': 1}
    # list_view filters the socket, so name it on both incarnations' records.
    for row in old + new:
        row['socket'] = selection['socket']
    if asynchronous:
        async def acall(method, **params):
            return call(method, **params)
        result = asyncio.run(alist_all(acall, **selection))
    else:
        result = list_all(call, **selection)
    assert [row['label'] for row in result if row.get('label')] == ['new prefix']
    assert [row['native_uuid'] for row in result] == [record(n)['native_uuid'] for n in (1, 2, 3)]
    starts = [params for method, params in calls if params['cursor'] is None]
    assert len(starts) == 2 and starts[0] == starts[1]
    assert starts[0] == {**selection, 'paged': True, 'cursor': None}  # no implicit all-time widening
    assert all(method == 'list' for method, params in calls)  # no healthy capability probes


def test_repeated_stale_list_cursor_stops_after_one_read_only_restart():
    from claude_headless.client import HostError, list_all
    from claude_headless.errors import INVALID_LIST_CURSOR
    starts = []
    def call(method, **params):
        if params['cursor'] is not None:
            raise HostError('ValueError: invalid or stale list cursor', code=INVALID_LIST_CURSOR)
        starts.append(params)
        return {'records': [record(1)], 'has_more': True, 'cursor': 'host-generated'}
    with pytest.raises(HostError, match='stale list cursor'):
        list_all(call, summary=True)
    assert len(starts) == 2


def test_real_isolated_wire_sync_and_async_clients_read_more_than_one_reply(tmp_path, monkeypatch):
    from claude_headless.client import Client, alist_all, list_all
    from test_claude_headless_host import teardown, until
    monkeypatch.setattr(wire, 'IPC_LIMIT', 4000)
    rows = [record(n, label='x' * 1100) for n in range(1, 30)]
    assert packet_size(rows) > wire.IPC_LIMIT * 5
    async def scenario():
        host = Host(tmp_path / 'state', tmp_path / 'host.sock')
        for row in rows:
            host.store.put('sessions', row['native_uuid'], row)
        serving = asyncio.create_task(host.serve())
        try:
            await until(lambda: host.socket_path.exists())
            client = Client(host.socket_path)
            assert len(await alist_all(client.acall, all=True)) == len(rows)
            assert len(await asyncio.to_thread(list_all, client.call, all=True, summary=True)) == len(rows)
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())
