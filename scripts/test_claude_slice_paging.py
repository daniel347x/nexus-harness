"""HDR-01: every selected page, unchanged queries/fallback and quota predicates. No live host."""
import asyncio

import pytest

import oc_backend
import oc_claude
import oc_history
import oc_steer
import oc_usage
from claude_headless.client import QUESTIONS, HostError, alist_all, list_all
from claude_headless.host import list_view
from test_claude_list_paging import packet_size, record
from test_oc_backend import NOW, PERSONAL, S, frame


@pytest.mark.parametrize('selection', [{}, {'window_days': 7}, {'window_days': 30},
    {'programs': ['PROGRM']}, {'execution_ids': [record(n)['execution_id'] for n in (1, 3, 6)]},
    {'live': True}, {'socket': '[ap:SOCKET]'}, {'all': True, 'socket': '[ap:SOCKET]'},
    {'all': False, 'window_days': 7}])
@pytest.mark.parametrize('summary', [False, True])
def test_shared_reader_pages_the_exact_selection_without_implicitly_widening(selection, summary):
    rows = [record(n, first_launched_at=NOW - n * 5 * 86400, program='[ap:PROGRM]' if n % 2 else '[ap:OTHERX]',
                   socket='[ap:SOCKET]' if n % 2 else '[ap:OTHERX]',
                   launch={'argv': ['cli']}, **({'owner': 'host', 'exit_code': None, 'state': 'ready'} if n == 6 else {}))
            for n in range(1, 8)]
    calls = []
    params = {**selection, 'summary': summary}
    expected = list_view(rows, params, now=NOW)
    def call(method, **query):
        assert method == 'list'
        calls.append(query)
        assert {k: v for k, v in query.items() if k not in ('paged', 'cursor', 'limit')} == params
        return list_view(rows, query, now=NOW)
    actual = list_all(call, limit=1, **params)
    assert actual == sorted(expected, key=lambda row: row['native_uuid'])
    assert len(calls) == max(1, len(expected))
    assert all(query['paged'] is True for query in calls)


@pytest.mark.parametrize('selection', [{}, {'window_days': 30}, {'programs': ['PROGRM']}, {'all': True}])
def test_pre_paging_host_array_is_complete_after_one_exact_selected_request(selection):
    calls, rows = [], [record(2), record(1)]
    def call(method, **query):
        calls.append((method, query))
        return rows
    assert list_all(call, **selection) is rows
    assert calls == [('list', {**selection, 'paged': True, 'cursor': None})]


def test_async_reader_preserves_window_and_selector_with_the_same_fallback():
    rows = [record(n, first_launched_at=NOW - n * 86400) for n in range(1, 5)]
    calls = []
    async def call(method, **query):
        calls.append(query)
        assert 'all' not in query
        return list_view(rows, query, now=NOW)
    async def scenario():
        assert await alist_all(call, window_days=2, limit=1) == rows[:2]
    asyncio.run(scenario())
    assert len(calls) == 2


def test_window_clock_is_frozen_across_pages_including_recent_tombstones():
    cutoff = NOW - 7 * 86400
    rows = [record(1, first_launched_at=cutoff + 1), record(2, first_launched_at=cutoff + 2),
            record(3, archived={'at': (cutoff + 3) * 1000})]
    params = {'window_days': 7, 'paged': True, 'limit': 1}
    first = list_view(rows, params, now=NOW)
    second = list_view(rows, {**params, 'cursor': first['cursor']}, now=NOW + 86400)
    third = list_view(rows, {**params, 'cursor': second['cursor']}, now=NOW + 2 * 86400)
    assert first['records'] + second['records'] + third['records'] == rows
    assert third['has_more'] is False
    assert list_view(rows, {'window_days': 7}, now=NOW + 86400) == []


class SliceHost:
    """Real selection, small page/wire budgets, account frame only on the final page."""
    def __init__(self, rows, *, legacy=False):
        self.rows, self.calls, self.pages, self.legacy = rows, [], [], legacy

    def call(self, method, **params):
        if method in QUESTIONS:  # an older host refuses the question verbs ([ap:BQKQDF] 55-56): the helpers read today's way
            from claude_headless.errors import UNKNOWN_METHOD
            raise HostError('ValueError: unknown method', code=UNKNOWN_METHOD)
        assert method == 'list'
        self.calls.append(params)
        assert 'all' not in params  # These consumers retain the host's default window or exact selector.
        assert params.get('paged') is True
        result = list_view(self.rows, {**params, **({'paged': False} if self.legacy else {'limit': 2})},
                           now=NOW, ipc_limit=4000)
        self.pages.append(packet_size(result))
        return result


def quota_rows():
    rows = [record(n, first_launched_at=NOW, labels={'padding': 'x' * 900}) for n in range(1, 8)]
    rows[-1].update(last_rate_limit_info=frame(seven=.1), last_rate_limit_at=NOW, account=PERSONAL)
    return rows


@pytest.mark.parametrize('legacy', [False, True])
@pytest.mark.parametrize('consumer', ['guard', 'quota-line', 'socket-guard', 'quota-cli', 'steer', 'usage', 'history'])
def test_slice_consumers_reach_the_final_page_and_keep_old_array_fallback(consumer, legacy, monkeypatch, capsys):
    rows = quota_rows()
    host = SliceHost(rows, legacy=legacy)
    monkeypatch.setattr(oc_backend, 'selected_account', lambda: PERSONAL)
    monkeypatch.setattr(oc_claude, 'selected_account', lambda: PERSONAL)
    monkeypatch.setattr(oc_backend, 'connect', lambda **kwargs: host)
    monkeypatch.setattr(oc_claude, 'connect', lambda **kwargs: host)
    if consumer == 'guard':
        result = oc_backend.quota_guard(host, role='worker', settings=S(), now=NOW, out=lambda _: None)
        assert result['quota']['source'] == rows[-1]['execution_id']
    elif consumer == 'quota-line':
        assert 'seven-day 10%' in oc_claude._quota(host, rows[-1])
    elif consumer == 'socket-guard':
        rows[-1].update(socket='[ap:SOCKET]', owner='host', state='ready', exit_code=None,
                        native_session_state='running')
        known, busy = oc_claude.busy_on_socket('[ap:SOCKET]', host=host)
        assert known and [row['id'] for row in busy] == [rows[-1]['execution_id']]
    elif consumer == 'quota-cli':
        assert oc_claude.main(['quota']) == 0
        assert 'seven-day 10%' in capsys.readouterr().out
    elif consumer == 'steer':
        assert 'seven-day 10%' in oc_steer.claude_quota(host, rows[-1])
    elif consumer == 'usage':
        assert 'seven-day 10%' in oc_usage.claude_frame_line(account=PERSONAL)
    else:
        for row in rows:
            row['program'] = '[ap:PROGRM]'
        sources = oc_history.Sources()
        sources._host = host
        assert len(sources.host_list(programs=['PROGRM'])) == len(rows)
        assert all(query.get('programs') == ['PROGRM'] for query in host.calls)
    assert len(host.calls) == (1 if legacy else 4)
    if not legacy:
        assert max(host.pages) <= 4000 and packet_size(rows) > 4000


def test_quota_guard_still_counts_a_busy_seat_on_the_final_page():
    rows = quota_rows()
    rows[-1].update(owner='host', state='ready', exit_code=None, native_session_state='running')
    host = SliceHost(rows)
    with pytest.raises(oc_backend.SeatError) as error:
        oc_backend.quota_guard(host, role='worker', settings=S(OC_CLAUDE_MAX_SEATS='1'), now=NOW,
                               out=lambda _: None, account=PERSONAL)
    assert error.value.exit_code == oc_backend.EXIT_CAP
    assert len(host.calls) == 4
