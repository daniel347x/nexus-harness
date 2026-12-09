"""P3 W2.3, GET /api/cards?ids=a,b&since=V&hold=25 on the App's card map ([ap:Y1I5DT] §5 W2.3, §6 W2).

Covers:
- one revision space <instance>.<rev> across Claude, Neon, and OpenCode cards;
- foreign instance token (App restart) answered at once with every requested card, never held;
- parked requests wait on one condition that App shutdown also sets, answering 503 at once;
- held requests wake immediately when any requested id moves and answer only the moved cards;
- hold timeout returns empty cards/states at the same version;
- query validation, method/OPTIONS guard, and closed-resumable vs gone projection from session_card.

Offline fixtures only: ephemeral loopback HTTP server, scratch engine store via OC_ENGINE_DIR, no live port/socket.
"""
import scratch_settings  # noqa: F401
from dataclasses import replace
import http.client
import json
import os
from pathlib import Path
import sys
import threading
import time
from urllib.parse import urlencode

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
from claude_live import ClaudeFacade
from claude_reader import ClaudeReader
from engine.meta import index as meta_index
from engine.store import Store
from oc_history_settings import load
import session_card
from test_card_map import CardFixtureHost, NOW, claude_record, neon_record, put_opencode_card
from universe import UniverseEvidence


@pytest.fixture
def cards_env(tmp_path, monkeypatch):
    engine_dir = tmp_path / 'engine'
    monkeypatch.setenv('OC_ENGINE_DIR', str(engine_dir))
    created = []

    def make(claude_rows=(), *, neon_rows=(), refuse_state=True):
        clock = [NOW]
        host = CardFixtureHost(claude_rows, neon_rows=neon_rows, refuse_state=refuse_state)
        settings = replace(load(), library_dir=str(tmp_path / 'library'), lock_dir=str(tmp_path / 'locks'))
        universe = UniverseEvidence(settings=settings, ledger=lambda: {})
        facade = ClaudeFacade(ClaudeReader([]), host, command_client=host, universe_state=universe,
                              clock=lambda: clock[0])
        store = facade.claude_list
        store.autostart = False
        store.follow()
        assert store.snapshot is not None
        httpd = server.PaneHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.daemon_threads = True
        httpd.claude_reader = facade
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        created.append((store, httpd, thread))
        return facade, host, store, clock, httpd, engine_dir

    yield make
    for store, httpd, thread in created:
        store.close()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def http_req(httpd, method, route, *, headers=None, timeout=10):
    conn = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=timeout)
    try:
        conn.request(method, route, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, json.loads(raw) if raw else {}
    finally:
        conn.close()


def test_other_instance_token_answers_at_once(cards_env):
    """P3 §5 W2.3 / §6 rev 2.1: a token naming another instance (an App restart) is answered at once with
    every requested card across Claude, Neon, and OpenCode, never held."""
    cc_mgr = claude_record(1, manager=True, label='Claude Manager 1')
    agy_mgr = neon_record(1, label='Neon Manager 1')
    oc_id = 'ses_cards_route_opencode_1'

    facade, host, store, _, httpd, _ = cards_env([cc_mgr], neon_rows=[agy_mgr])
    with Store.open() as eng:
        meta_index.ensure(eng)
        put_opencode_card(eng, oc_id, turn_state='idle', title='OpenCode 1')

    ids = f"{cc_mgr['execution_id']},{agy_mgr['execution_id']},{oc_id}"
    store.watch_card(cc_mgr['execution_id'])
    store.watch_card(agy_mgr['execution_id'])
    store.watch_card(oc_id)
    store.follow()

    started = time.monotonic()
    code, body = http_req(httpd, 'GET', '/api/cards?' + urlencode({
        'ids': ids,
        'since': 'otherinstance999.42',
        'hold': '25',
    }))
    elapsed = time.monotonic() - started

    assert code == 200, body
    assert elapsed < 2.0, f'foreign-instance token held for {elapsed:.2f}s instead of answering at once'
    assert body['schemaVersion'] == 1
    assert body['reset'] is True
    assert body['version'] == store.snapshot.cards_version
    assert body['version'].startswith(store.snapshot.instance + '.')
    assert set(body['cards']) == {cc_mgr['execution_id'], agy_mgr['execution_id'], oc_id}
    for sid in (cc_mgr['execution_id'], agy_mgr['execution_id'], oc_id):
        assert body['cards'][sid]['format'] == session_card.FORMAT
        assert body['states'][sid]['phase'] == 'done'
        assert body['states'][sid]['turnInProgress'] is False


def test_shutdown_releases_parked_requests(cards_env):
    """P3 §5 W2.3 / §6 rev 2.1: parked GET /api/cards requests wait on one condition that App shutdown sets,
    so on shutdown every parked request answers 503 at once (never waiting for hold=25)."""
    agy_mgr = neon_record(2, label='Shutdown Neon Manager')
    facade, host, store, _, httpd, _ = cards_env([], neon_rows=[agy_mgr])
    eid = agy_mgr['execution_id']
    store.watch_card(eid)
    store.follow()

    code, initial = http_req(httpd, 'GET', '/api/cards?' + urlencode({'ids': eid}))
    assert code == 200
    token = initial['version']

    results = []
    ready_barrier = threading.Barrier(3)

    def park():
        conn = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=10)
        try:
            ready_barrier.wait(timeout=5)
            t0 = time.monotonic()
            conn.request('GET', '/api/cards?' + urlencode({'ids': eid, 'since': token, 'hold': '25'}))
            resp = conn.getresponse()
            raw = resp.read()
            results.append((resp.status, json.loads(raw), time.monotonic() - t0))
        finally:
            conn.close()

    threads = [threading.Thread(target=park, daemon=True) for _ in range(2)]
    for t in threads:
        t.start()
    ready_barrier.wait(timeout=5)
    # Give both HTTP threads a brief moment to enter store.condition.wait().
    time.sleep(0.15)

    shutdown_started = time.monotonic()
    httpd.shutdown()
    for t in threads:
        t.join(timeout=3.0)
    shutdown_elapsed = time.monotonic() - shutdown_started

    assert len(results) == 2, f'expected both parked requests to finish, got {results!r}'
    assert shutdown_elapsed < 2.0, f'shutdown took {shutdown_elapsed:.2f}s (parked requests did not wake at once)'
    for status, body, req_elapsed in results:
        assert status == 503, (status, body)
        assert body.get('status') == 'shutting-down'
        assert req_elapsed < 2.0


def test_cards_route_holds_until_card_moves_and_returns_changed_only(cards_env):
    """Held GET /api/cards wakes immediately when one watched card moves and returns only the moved card."""
    cc_mgr = claude_record(3, manager=True, label='Claude Quiet')
    agy_mgr = neon_record(3, label='Neon Moving')
    facade, host, store, _, httpd, _ = cards_env([cc_mgr], neon_rows=[agy_mgr])
    cc_id, agy_id = cc_mgr['execution_id'], agy_mgr['execution_id']
    store.watch_card(cc_id)
    store.watch_card(agy_id)
    store.follow()

    code, initial = http_req(httpd, 'GET', '/api/cards?' + urlencode({'ids': f'{cc_id},{agy_id}'}))
    assert code == 200
    assert set(initial['cards']) == {cc_id, agy_id}
    token = initial['version']

    out = []

    def waiter():
        t0 = time.monotonic()
        status, body = http_req(httpd, 'GET', '/api/cards?' + urlencode({
            'ids': f'{cc_id},{agy_id}', 'since': token, 'hold': '25',
        }))
        out.append((status, body, time.monotonic() - t0))

    t = threading.Thread(target=waiter, daemon=True)
    t.start()
    time.sleep(0.15)

    # Mutate only the Neon card into a running turn and publish one follower lap.
    host.put_neon({**agy_mgr, 'own_turn': 'running', 'active_response': True})
    store.follow()
    t.join(timeout=3.0)

    assert len(out) == 1
    status, body, elapsed = out[0]
    assert status == 200, body
    assert elapsed < 2.0
    assert body['reset'] is False
    assert body['version'] != token
    assert set(body['cards']) == {agy_id}, f'unchanged Claude card should not be returned: {body["cards"].keys()}'
    assert body['states'][agy_id]['phase'] == 'running'
    assert body['states'][agy_id]['turnInProgress'] is True


def test_cards_route_hold_timeout_returns_empty(cards_env):
    """When nothing moves within hold seconds, GET /api/cards answers 200 with empty cards and same version."""
    agy_mgr = neon_record(4, label='Quiet Neon')
    facade, host, store, _, httpd, _ = cards_env([], neon_rows=[agy_mgr])
    eid = agy_mgr['execution_id']
    store.watch_card(eid)
    store.follow()

    code, initial = http_req(httpd, 'GET', '/api/cards?' + urlencode({'ids': eid}))
    assert code == 200
    token = initial['version']

    started = time.monotonic()
    code, body = http_req(httpd, 'GET', '/api/cards?' + urlencode({
        'ids': eid, 'since': token, 'hold': '0.15',
    }))
    elapsed = time.monotonic() - started

    assert code == 200
    assert 0.10 <= elapsed < 2.0
    assert body['reset'] is False
    assert body['version'] == token
    assert body['cards'] == {}
    assert body['states'] == {}


def test_cards_route_validation_and_origin(cards_env):
    """Schema validation, method guard, and no cross-origin OPTIONS preflight."""
    agy_mgr = neon_record(5, label='Validation Neon')
    facade, host, store, _, httpd, _ = cards_env([], neon_rows=[agy_mgr])
    eid = agy_mgr['execution_id']

    for bad in (
        '/api/cards',
        '/api/cards?ids=',
        f'/api/cards?ids={eid}&since=badtoken',
        f'/api/cards?ids={eid}&hold=-1',
        f'/api/cards?ids={eid}&hold=abc',
        f'/api/cards?ids={eid}&extra=1',
    ):
        code, body = http_req(httpd, 'GET', bad)
        assert code == 400, (bad, code, body)

    code, _ = http_req(httpd, 'POST', f'/api/cards?ids={eid}')
    assert code == 405
    code, _ = http_req(httpd, 'OPTIONS', f'/api/cards?ids={eid}')
    assert code == 403


def test_cards_route_projects_closed_resumable_and_gone(cards_env):
    """P3 W2.5r: a closed session card (process absent, not forgotten) projects closedResumable=True apart from gone."""
    agy_closed = neon_record(
        6, label='Closed Neon Manager', owner='gone', state='exited',
        close={'state': 'closed', 'decider': session_card.decider('manager', 'manual'), 'closed_at': NOW},
    )
    agy_closed.update(last_input_uuid='input-6', final_response={'stopReason': 'end_turn'})
    agy_gone = neon_record(7, label='Gone Neon Manager', owner='gone', state='exited')
    facade, host, store, _, httpd, _ = cards_env([], neon_rows=[agy_closed, agy_gone])
    # Mark agy_gone's stored card as forgotten (trimmed/deleted).
    host.agy[agy_gone['execution_id']]['card1']['forgotten'] = {
        'at': NOW, 'decider': session_card.decider('history', 'trim:1'),
    }
    store.watch_card(agy_closed['execution_id'])
    store.watch_card(agy_gone['execution_id'])
    store.follow()

    code, body = http_req(httpd, 'GET', '/api/cards?' + urlencode({
        'ids': f"{agy_closed['execution_id']},{agy_gone['execution_id']}",
    }))
    assert code == 200, body
    closed_state = body['states'][agy_closed['execution_id']]
    gone_state = body['states'][agy_gone['execution_id']]
    assert closed_state['closedResumable'] is True
    assert closed_state['gone'] is False
    assert closed_state['phase'] == 'done'
    assert gone_state['gone'] is True
    assert gone_state['closedResumable'] is False
    assert gone_state['phase'] == 'gone'


def test_w25r_reaping_line_from_fixture_lifecycle_and_watch_queue(cards_env):
    """P3 §4.8 / §5 W2.5r: server combines fixture health.lifecycle (P2 §4.12) and scratch watch queue
    (Meta.reaping) into the exact reaping line on both /api/claude/sessions and /api/cards, and stamps
    closedResumable vs gone on session rows strictly from card/1."""
    from engine.seats import watch as seat_watch

    agy_closed = neon_record(
        8, label='Closed Resumable Neon', owner='gone', state='exited',
        close={'state': 'closed', 'decider': session_card.decider('collector', 'grace'), 'closed_at': NOW},
    )
    agy_gone = neon_record(9, label='Forgotten Gone Neon', owner='gone', state='exited')
    facade, host, store, _, httpd, _ = cards_env([], neon_rows=[agy_closed, agy_gone])
    host.agy[agy_gone['execution_id']]['card1']['forgotten'] = {
        'at': NOW, 'decider': session_card.decider('history', 'trim:2'),
    }

    # Attach P2 §4.12 fixture health.lifecycle on the follower's cached host health (zero host calls on read).
    fixture_lifecycle = {
        'resident': {'job': 12, 'conductor': 6, 'manager': 2, 'standing': 3, 'base': 1, 'unknown': 0},
        'past_grace': {'count': 1, 'by_class': {'job': 1}, 'without_item': 0},
        'causes_open': 2, 'oldest_cause_age_s': 4210, 'closes_in_flight': 0, 'close_stuck': 0,
        'defunct_children': [], 'deadlines': 14, 'judged_last_minute': 40,
    }
    store.health['lifecycle'] = fixture_lifecycle
    store.watch_card(agy_closed['execution_id'])
    store.watch_card(agy_gone['execution_id'])
    store.follow()

    # Seed two real watch items in the scratch engine store and read via engine.seats.watch.reaping.
    now_at = NOW + 600.0
    with Store.open() as eng:
        seat_watch.raise_item(eng, {
            'key': [agy_closed['execution_id'], 1, 'work_unknown'],
            'reason': 'work_unknown',
            'raised_at': now_at - 420.0,
            'detail': {'class': 'manager'},
            'disposed': None,
        }, source='card')
        seat_watch.raise_item(eng, {
            'key': ['cc-00000000-0000-4000-8000-000000000099', 1, 'stalled:own_turn'],
            'reason': 'stalled:own_turn',
            'raised_at': now_at - 90.0,
            'detail': {'class': 'job'},
            'disposed': None,
        }, source='card')

    def read_queue():
        with Store.reader() as eng:
            return seat_watch.reaping(eng, at=now_at)

    httpd.reaping_reader = read_queue
    host.clear_calls()

    expected_line = 'Reaping: resident 24 · past grace 1 · watch items 2 · oldest 420 s'

    code, sess = http_req(httpd, 'GET', '/api/claude/sessions?details=0&native=0&role=Manager')
    assert code == 200, sess
    assert sess['reaping']['line'] == expected_line
    assert sess['reaping']['items_open'] == 2
    assert sess['reaping']['resident'] == fixture_lifecycle['resident']
    assert sess['reaping']['past_grace'] == fixture_lifecycle['past_grace']
    by_id = {r['executionId']: r for r in sess['sessions']}
    assert by_id[agy_closed['execution_id']]['closedResumable'] is True
    assert by_id[agy_closed['execution_id']]['gone'] is False
    assert by_id[agy_gone['execution_id']]['gone'] is True
    assert by_id[agy_gone['execution_id']]['closedResumable'] is False

    code, cards = http_req(httpd, 'GET', '/api/cards?' + urlencode({'ids': agy_closed['execution_id']}))
    assert code == 200, cards
    assert cards['reaping']['line'] == expected_line
    assert host.calls == [], f'reaping and card-flags read made unexpected host calls: {host.calls!r}'

    # Pre-H2 host (no health.lifecycle) beside an empty watch queue shows unknown for host counts and 0/none for queue.
    store.health.pop('lifecycle', None)
    store.follow()
    httpd.reaping_reader = lambda: {'items_open': 0, 'oldest_item_s': None}
    code, pre_h2 = http_req(httpd, 'GET', '/api/claude/sessions?details=0&native=0&role=Manager')
    assert code == 200
    assert pre_h2['reaping']['line'] == 'Reaping: resident unknown · past grace unknown · watch items 0 · oldest none'


def test_autouse_private_engine_store_isolates_app_tests(tmp_path):
    """Decision [ap:LHDD5Z] Fix 2: transcription-pane/tests/conftest.py isolates Store.open() and
    oc_inbox_agent._SEATS inside tmp_path without any per-test OC_ENGINE_DIR fixture."""
    import oc_inbox_agent

    expected_dir = tmp_path / 'engine'
    assert os.environ['OC_ENGINE_DIR'] == str(expected_dir)
    assert os.environ['OC_ENGINE_SENDS'] == 'off'
    assert 'OC_STANDING_ROLES' not in os.environ
    assert oc_inbox_agent._SEATS == {}

    home_engine = Path.home() / '.local' / 'state' / 'opencode-companion' / 'engine'
    xdg_state = os.environ.get('XDG_STATE_HOME')
    xdg_engine = Path(xdg_state) / 'opencode-companion' / 'engine' if xdg_state else None

    with Store.open() as store:
        assert store.path.parent == expected_dir
        assert store.path.parent != home_engine
        if xdg_engine is not None:
            assert store.path.parent != xdg_engine
        meta_index.ensure(store)
        assert meta_index.present(store)

    seats = oc_inbox_agent.seats()
    assert seats.store.path.parent == expected_dir
    assert seats.store.path.parent != home_engine
    if xdg_engine is not None:
        assert seats.store.path.parent != xdg_engine
    assert set(oc_inbox_agent._SEATS) == {str(seats.store.path)}
