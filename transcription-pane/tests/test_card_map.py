"""P3 W2.1 + W2.2, the App's card map and zero server state polls ([ap:Y1I5DT] §5 W2.1, W2.2).

W2.1: ClaudeList's follower keeps {session: card} (card/1) for every session a tab has selected, opened or holds an
unresolved receipt on within the last 600 s; each lap updates them through seat_turn.changes(cursor, ids=...) reusing
the follower's already-drained Claude/Neon changes on quiet laps; an id newly entering the watched set is read once
with seat_turn.card(id) first; the map is published with the follower's immutable snapshot.

W2.2: The composer's Manager state, the phone's selected state, ClaudeFacade.target_info, manager_operation's identity
read, and _agy_context's two checks all answer from the card map with zero host state calls; receipts remain exact
Reader reads for unresolved entries, and final refusal codes (account_mismatch, account_unknown, neon_gate_closed)
are never retried.

Offline fixtures only: ephemeral loopback HTTP server, scratch engine store via OC_ENGINE_DIR, no live socket/port.
"""
import scratch_settings  # noqa: F401
from copy import deepcopy
from dataclasses import replace
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from urllib.parse import urlencode
import uuid

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
from claude_live import ClaudeFacade, HELD_IDLE_SECONDS
from claude_reader import ClaudeReader, ReaderError
from claude_headless import card_writer
from claude_headless.catalog.rules import in_window, program_of
from claude_headless.errors import coded
from engine.meta import index as meta_index
from engine.store import Store
from oc_history_settings import load
import seat_turn
import session_card
from universe import UniverseEvidence


NOW = 1_800_000_000.0
HELD_PROBE = 1 << 60


def claude_record(number, *, manager=True, label=None, generation=1, owner='host', state='ready',
                  initialized=True, primary_turn_open=False, native_session_state='idle',
                  close=None, pending_message_uuids=None):
    native = str(uuid.UUID(int=number + 100))
    labels = {'title': label or f'Claude {number}'}
    rec = {
        'execution_id': 'cc-' + native,
        'native_uuid': native,
        'generation': generation,
        'role': 'Manager' if manager else 'worker',
        'cwd': '/fixture',
        'state': state,
        'owner': owner,
        'initialized': initialized,
        'primary_turn_open': primary_turn_open,
        'native_session_state': native_session_state,
        'background_level_known': True,
        'exit_code': None if owner == 'host' else 0,
        'first_launched_at': NOW - 120 - number,
        'last_activity_at': NOW - 60,
        'pending_message_uuids': list(pending_message_uuids or []),
        'labels': labels,
        'process_witness': {'pid': 4000 + number, 'start_ticks': 100, 'boot_id': 'boot-fixture'},
        'pid': 4000 + number,
        'reconnect_policy': 2,
    }
    if close is not None:
        rec['close'] = deepcopy(close)
        if (close.get('decider') or {}).get('kind') == 'collector':
            rec['close_reason'] = 'collected'
    if label:
        rec['label'] = label
    return rec


def neon_record(number, *, label=None, generation=1, owner='owned', state='ready',
                own_turn='idle', active_response=False, close=None, pending_inputs=None):
    host_uuid = str(uuid.UUID(int=(9 << 64) + number))
    native_sid = str(uuid.UUID(int=(11 << 64) + number))
    labels = {'title': label or f'Neon {number}'}
    rec = {
        'backend': 'antigravity',
        'execution_id': 'agy-' + host_uuid,
        'host_uuid': host_uuid,
        'native_session_id': native_sid,
        'generation': generation,
        'role': 'Manager',
        'agent': 'manager-neon-xhigh',
        'model': 'gemini-4-neon',
        'effort': 'xhigh',
        'state': state,
        'owner': owner,
        'durability': 'verified',
        'ready': state == 'ready' and owner == 'owned',
        'setup_complete': True,
        'choices': {'verified': True, 'model': 'gemini-4-neon', 'effort': 'xhigh'},
        'phase': 'running' if own_turn == 'running' or active_response else 'idle',
        'own_turn': own_turn,
        'active_response': active_response,
        'fully_idle': own_turn == 'idle' and not active_response,
        'wake_pending': False,
        'busy': own_turn == 'running' or active_response,
        'workspace': '/fixture/agy',
        'labels': labels,
        'program': None,
        'socket': None,
        'parent': None,
        'pending_inputs': list(pending_inputs or []),
        'last_input_uuid': None,
        'first_launched_at': NOW - 120 - number,
        'last_activity_at': NOW - 60,
        'tasks': {'coverage': 'complete', 'items': []},
        'schedule_denied': [],
        'schedule_scan': {'prefix_through': 0, 'live_from': 1, 'requests': {}, 'lost': []},
        'account': {'identity': 'neon:fixture', 'label': 'fixture'},
    }
    if close is not None:
        rec['close'] = deepcopy(close)
        if (close.get('decider') or {}).get('kind') == 'collector':
            rec['close_reason'] = 'collected'
    if label:
        rec['label'] = label
    return rec


def opencode_card(sid, *, turn_state='idle', title='OpenCode seat'):
    return session_card.card(
        id=sid,
        runtime='opencode',
        native_id=sid,
        generation=1,
        lifetime_class='job',
        identity={'role': 'worker', 'agent': 'quick-ds41-flash'},
        labels={'title': title},
        process={'state': 'none', 'ready': True},
        turn={'state': turn_state, 'started_by': 'input' if turn_state == 'in_progress' else None,
              'boundary_at': {'mono': None, 'boot_id': None, 'at': NOW - 30}},
        episode={'state': 'open' if turn_state == 'in_progress' else 'closed', 'input': 'msg-1',
                 'outcome': None if turn_state == 'in_progress' else 'succeeded'},
        work={'coverage': 'complete', 'tasks': [], 'running': 0, 'wake': 'none', 'pending_inputs': 0,
              'retry': False, 'recovery': False, 'native_idle': turn_state == 'idle', 'advisories': []},
        schedule={'coverage': 'complete', 'calls': [], 'denied': 0},
        store={'kind': 'engine', 'identity': None},
    )


def put_opencode_card(store, sid, *, turn_state='idle', title='OpenCode seat', now=None):
    c1 = opencode_card(sid, turn_state=turn_state, title=title)
    row = {
        'id': sid,
        'backend': 'opencode',
        'role': 'worker',
        'title': title,
        'created': NOW - 100,
        'recency': NOW - 30,
        'phase': session_card.phase(c1),
        'busy': 1 if turn_state == 'in_progress' else 0,
        'tracked': 1,
        'facts': {'card1': c1, 'labels': {'title': title}, 'agent': 'quick-ds41-flash'},
        'updated_at': NOW - 30,
    }
    with store.write('meta') as tx:
        meta_index.put_sessions(tx, [row])
        meta_index.set_cursor(tx, 'opencode', 'ok', now=time.time() if now is None else now)


class CardFixtureHost:
    """Stored-read host with card/1 on Claude and Neon; REFUSES host `state` and `antigravity state` calls."""

    def __init__(self, claude_rows=(), *, neon_rows=(), refuse_state=True):
        self.refuse_state = refuse_state
        self.store, self.version = 'cc-store-1', 0
        self.agy_store, self.agy_version = 'agy-store-1', 0
        self.rows, self.row_versions, self.changed = {}, {}, []
        self.agy, self.agy_log = {}, []
        self.writer_age_ms = {'claude': 20, 'antigravity': 20}
        self.receipts, self.control_receipts, self.agy_receipts = {}, {}, {}
        self.events_by_id, self.agy_events_by_id = {}, {}
        self.on_agy_events = None
        self.send_error = None
        self.calls = []
        self.calls_lock = threading.Lock()
        for r in claude_rows:
            self.put_claude(r)
        for r in neon_rows:
            self.put_neon(r)

    def _claude_card_row(self, rec, version):
        resident = 1 if rec.get('owner') == 'host' else 0
        c1 = card_writer.claude_card(rec, live=(resident, NOW - 30))
        return {
            'id': rec['execution_id'],
            'native_uuid': rec['native_uuid'],
            'generation': rec['generation'],
            'role': rec.get('role'),
            'labels': deepcopy(rec.get('labels') or {}),
            'card1': c1,
            'version': version,
            'record_rowid': version,
            'session_rowid': version,
            'resident': resident,
            'settled_at': NOW - 30,
            'writer': self._writer('claude'),
        }

    def _neon_card_row(self, rec, version):
        c1 = card_writer.neon_card(
            rec,
            source={'offset': 1, 'last_step': 0, 'pending': False, 'prefix_ok': True, 'reconciled': True},
            delivery={'results': [], 'observation_pending': False},
        )
        return {
            **deepcopy(rec),
            'version': version,
            'card_version': version,
            'card_pending': False,
            'card1': c1,
            'writer': self._writer('antigravity'),
        }

    def _writer(self, store):
        age = self.writer_age_ms[store]
        kind = 'host_claude' if store == 'claude' else 'host_neon'
        return {'tick_age_ms': age, 'stalled': age is None or age > session_card.WRITER_STALL_MS[kind]}

    def put_claude(self, rec):
        self.version += 1
        eid = rec['execution_id']
        stored = deepcopy(rec)
        self.rows[eid] = stored
        self.row_versions[eid] = self.version
        self.changed.append((self.version, eid, deepcopy(stored)))
        return self.version

    def put_neon(self, rec):
        self.agy_version += 1
        eid = rec['execution_id']
        self.agy[eid] = self._neon_card_row(rec, self.agy_version)
        self.agy_log.append((self.agy_version, eid))
        return self.agy_version

    def reset_stores(self, new_claude_store, new_agy_store):
        self.store, self.version, self.changed = new_claude_store, 0, []
        self.agy_store, self.agy_version, self.agy_log = new_agy_store, 0, []
        old_cc = list(self.rows.values())
        old_agy = list(self.agy.values())
        self.rows, self.row_versions, self.agy = {}, {}, {}
        for r in old_cc:
            self.put_claude(r)
        for r in old_agy:
            self.put_neon(r)

    def clear_calls(self):
        with self.calls_lock:
            self.calls.clear()

    def reads(self, method, **match):
        with self.calls_lock:
            return [p for m, p in self.calls if m == method and all(p.get(k) == v for k, v in match.items())]

    def call(self, method, **params):
        with self.calls_lock:
            self.calls.append((method, deepcopy(params)))
        if method == 'state' and self.refuse_state:
            raise AssertionError(f'FORBIDDEN Claude state poll: {params!r}')
        if method == 'antigravity' and params.get('operation') == 'state' and self.refuse_state:
            raise AssertionError(f'FORBIDDEN Neon antigravity state poll: {params!r}')
        if method == 'health':
            return {
                'questions': 1,
                'process_witness': 1,
                'list_window_days': 7,
                'implemented': ['program_activity'],
                'antigravity_operations': ['select', 'changes', 'card', 'events', 'receipt'],
                'load': {'rows_behind_sets': 0},
            }
        if method == 'program_activity':
            return {'programs': [], 'as_of': NOW * 1000}
        if method == 'session':
            eid = params['id']
            rec = self.rows.get(eid)
            row = self._claude_card_row(rec, self.row_versions[eid]) if rec is not None else None
            return {'store': self.store, 'version': self.version, 'row': row, 'writer': self._writer('claude')}
        if method == 'changes':
            since = params['since']
            if since >= HELD_PROBE:
                return {'store': self.store, 'version': self.version, 'rows': [], 'has_more': False,
                        'writer': self._writer('claude')}
            wanted_ids = set(params['ids']) if params.get('ids') is not None else None
            latest = {}
            for ver, eid, rec in self.changed:
                if ver > since and (wanted_ids is None or eid in wanted_ids):
                    latest[eid] = (ver, rec)
            ordered = sorted(latest.values(), key=lambda pair: pair[0])
            part = ordered[:params.get('limit', 100)]
            if params.get('fields') == 'card':
                out_rows = [self._claude_card_row(rec, ver) for ver, rec in part]
            else:
                out_rows = [deepcopy(rec) for _, rec in part]
            return {
                'store': self.store,
                'version': part[-1][0] if len(part) < len(ordered) else self.version,
                'rows': out_rows,
                'has_more': len(part) < len(ordered),
                'writer': self._writer('claude'),
            }
        if method == 'list':
            rows = list(self.rows.values())
            if params.get('role'):
                rows = [r for r in rows if r['role'] == params['role']]
            elif params.get('execution_ids') is not None or params.get('programs') is not None:
                rows = [r for r in rows if r['execution_id'] in params.get('execution_ids', ())
                        or program_of(r) in params.get('programs', ())]
            elif params.get('window_days'):
                rows = [r for r in rows if in_window(r, NOW - params['window_days'] * 86400)]
            return deepcopy(sorted(rows, key=lambda r: r['execution_id']))
        if method == 'receipt':
            return deepcopy(self.receipts.get((params['execution_id'], params['message_uuid'])))
        if method == 'control_receipt':
            return deepcopy(self.control_receipts.get((params['execution_id'], params['request_id'])))
        if method == 'replay':
            events = self.events_by_id.get(params['execution_id'], [])
            start = int((params.get('cursor') or 'store:0').split(':')[1])
            page = events[start:start + params['limit']]
            return {
                'events': deepcopy(page),
                'cursor': page[-1]['cursor'] if page else f'store:{start}',
                'has_more': start + params['limit'] < len(events),
                'gap': False,
            }
        if method == 'send':
            if self.send_error is not None:
                raise self.send_error
            return {'execution_id': params['execution_id'], 'generation': params['generation'],
                    'durable': True, 'accepted': True, 'status': 'accepted',
                    'original': params['original'], 'submitted': params['submitted']}
        if method == 'antigravity':
            op = params['operation']
            if op == 'card':
                eid = params['execution_id']
                card_row = self.agy.get(eid)
                if card_row is None:
                    return None
                return {
                    'store': self.agy_store,
                    'version': card_row['version'],
                    'card_version': card_row['card_version'],
                    'card_pending': False,
                    'card': deepcopy(card_row),
                    'writer': self._writer('antigravity'),
                }
            if op == 'select':
                cards = [deepcopy(c) for c in self.agy.values()
                         if (params['by'] == 'role' and c['role'] == params['value'])
                         or (params['by'] == 'execution_id' and c['execution_id'] == params['value'])]
                return {'store': self.agy_store, 'version': self.agy_version, 'rows': cards,
                        'has_more': False, 'writer': self._writer('antigravity')}
            if op == 'changes':
                since = params['since']
                if since >= HELD_PROBE:
                    return {'store': self.agy_store, 'version': self.agy_version, 'rows': [], 'has_more': False,
                            'writer': self._writer('antigravity')}
                wanted_ids = set(params['ids']) if params.get('ids') is not None else None
                seen = []
                for ver, eid in self.agy_log:
                    if ver > since and (wanted_ids is None or eid in wanted_ids) and eid not in seen:
                        seen.append(eid)
                return {
                    'store': self.agy_store,
                    'version': self.agy_version,
                    'rows': [deepcopy(self.agy[eid]) for eid in seen],
                    'has_more': False,
                    'writer': self._writer('antigravity'),
                }
            if op == 'receipt':
                return deepcopy(self.agy_receipts.get((params['execution_id'], params['message_uuid'])))
            if op == 'events':
                if self.on_agy_events is not None:
                    self.on_agy_events(params)
                eid = params['execution_id']
                all_rows = self.agy_events_by_id.get(eid, [])
                offset = params.get('offset', 0)
                limit = params.get('limit', 200)
                batch = all_rows[offset:offset + limit]
                more = offset + len(batch) < len(all_rows)
                return {
                    'epoch': f'agy-rows/1:{eid}:g1',
                    'total': len(all_rows),
                    'rows': deepcopy(batch),
                    'has_more': more,
                    'next_offset': offset + len(batch) if more else None,
                }
            if op == 'send':
                if self.send_error is not None:
                    raise self.send_error
                return {'execution_id': params['execution_id'], 'generation': params['generation'],
                        'durable': True, 'accepted': True, 'consumed': False, 'completed': False,
                        'original': params['original'], 'submitted': params['submitted']}
        raise AssertionError((method, params))


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine_dir = tmp_path / 'engine'
    monkeypatch.setenv('OC_ENGINE_DIR', str(engine_dir))
    created = []

    def make(claude_rows=(), *, neon_rows=(), refuse_state=True, with_http=False):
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
        httpd, thread = None, None
        if with_http:
            httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
            httpd.claude_reader = facade
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
        created.append((store, httpd, thread))
        return facade, host, store, clock, httpd, engine_dir

    yield make
    for store, httpd, thread in created:
        store.close()
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        if thread is not None:
            thread.join(timeout=5)


def http_get(httpd, route):
    conn = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=10)
    try:
        conn.request('GET', route)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())
    finally:
        conn.close()


# --------------------------------------------------------------------------------------------- W2.1 tests


def test_new_id_enters_with_its_current_card(env):
    """P3 §5 W2.1 acceptance: an id entering the watched set (idle since an older version across Claude, Neon,
    and OpenCode) is read once with seat_turn.card(id) first so it enters the snapshot's card map with its
    current card/1, makes no repeated card() reads on quiet laps, and updates via seat_turn.changes()."""
    cc_idle = claude_record(1, manager=True, label='Claude idle Manager')
    cc_busy = claude_record(2, manager=False, label='Claude newer noise')
    agy_idle = neon_record(1, label='Neon idle Manager')
    agy_noise = neon_record(2, label='Neon newer noise')
    oc_idle = 'ses_idle_opencode_1'
    oc_noise = 'ses_noise_opencode_2'

    facade, host, store, clock, _, engine_dir = env([cc_idle, cc_busy], neon_rows=[agy_idle, agy_noise])

    # Advance both host stores past the idle sessions' versions so changes(since=head) will NOT return them.
    host.put_claude({**cc_busy, 'label': 'Claude noise v2'})
    host.put_neon({**agy_noise, 'label': 'Neon noise v2'})
    store.follow()
    cc_idle_ver = host.row_versions[cc_idle['execution_id']]
    agy_idle_ver = host.agy[agy_idle['execution_id']]['version']
    assert cc_idle_ver < host.version
    assert agy_idle_ver < host.agy_version

    # Seed the scratch OpenCode engine store: oc_idle at an older version, oc_noise advances the head.
    with Store.open() as eng:
        meta_index.ensure(eng)
        put_opencode_card(eng, oc_idle, turn_state='idle', title='Idle OpenCode')
        put_opencode_card(eng, oc_noise, turn_state='idle', title='Noise OpenCode')

    host.clear_calls()
    store.watch_card(cc_idle['execution_id'])
    store.watch_card(agy_idle['execution_id'])
    store.watch_card(oc_idle)
    store.follow()

    snap = store.snapshot
    # All three idle sessions entered the published snapshot's card map with their current card/1.
    cc_card = snap.cards.get(cc_idle['execution_id'])
    agy_card = snap.cards.get(agy_idle['execution_id'])
    oc_card = snap.cards.get(oc_idle)
    assert cc_card is not None and cc_card['format'] == session_card.FORMAT
    assert cc_card['version'] == cc_idle_ver and session_card.phase(cc_card) == 'done'
    assert agy_card is not None and agy_card['format'] == session_card.FORMAT
    assert agy_card['version'] == agy_idle_ver and session_card.phase(agy_card) == 'done'
    assert oc_card is not None and oc_card['format'] == session_card.FORMAT
    assert oc_card['version'] == 1 and session_card.phase(oc_card) == 'done'
    # Each newly entering host id was read ONCE via seat_turn.card().
    assert len(host.reads('session', id=cc_idle['execution_id'], fields='card')) == 1
    assert len(host.reads('antigravity', operation='card', execution_id=agy_idle['execution_id'])) == 1

    # Quiet lap: zero additional card() reads, zero extra changes calls, card_rev unchanged.
    rev_after_enter = snap.card_rev
    host.clear_calls()
    store.follow()
    assert store.snapshot.card_rev == rev_after_enter
    assert host.reads('session') == []
    assert host.reads('antigravity', operation='card') == []
    assert len(host.reads('changes')) == 1  # only the follower's summary changes drain
    assert len(host.reads('antigravity', operation='changes')) == 1  # only the follower's Neon changes drain

    # Now mutate all three sessions and step one follower lap: all three update via seat_turn.changes(), zero card().
    host.clear_calls()
    host.put_claude({**cc_idle, 'primary_turn_open': True, 'native_session_state': 'running'})
    host.put_neon({**agy_idle, 'own_turn': 'running', 'active_response': True})
    with Store.open() as eng:
        put_opencode_card(eng, oc_idle, turn_state='in_progress', title='Idle OpenCode')
    store.follow()

    snap2 = store.snapshot
    assert snap2.card_rev > rev_after_enter
    assert session_card.phase(snap2.cards.get(cc_idle['execution_id'])) == 'running'
    assert session_card.phase(snap2.cards.get(agy_idle['execution_id'])) == 'running'
    assert session_card.phase(snap2.cards.get(oc_idle)) == 'running'
    assert host.reads('session') == []
    assert host.reads('antigravity', operation='card') == []
    # Neon reused the follower's already-drained changes page (still 1 Neon changes call total!).
    assert len(host.reads('antigravity', operation='changes')) == 1


def test_card_map_reuses_drained_changes_writer_stall_and_expires_after_600s(env):
    """Quiet laps make 0 extra host calls; unwatched Claude changes make 0 card changes calls; writer stall
    updates unchanged watched cards and bumps card_rev; benign tick_age_ms jitter does not; idle entries
    expire after 600 s."""
    cc_watched = claude_record(10, manager=True, label='Watched Claude')
    cc_other = claude_record(11, manager=False, label='Unwatched Claude')
    agy_watched = neon_record(10, label='Watched Neon')

    facade, host, store, clock, _, _ = env([cc_watched, cc_other], neon_rows=[agy_watched])
    store.watch_card(cc_watched['execution_id'])
    store.watch_card(agy_watched['execution_id'])
    store.follow()

    # Unwatched Claude session changes: 0 Claude card-changes calls.
    rev1 = store.snapshot.card_rev
    host.clear_calls()
    host.writer_age_ms['claude'] = 80  # benign jitter below 10_000 ms stall threshold
    host.put_claude({**cc_other, 'label': 'Unwatched changed'})
    store.follow()
    assert host.reads('changes', fields='card') == []
    assert store.snapshot.card_rev == rev1

    # Writer stall on Neon (even on a quiet lap with 0 card changes) flips watched Neon card to unknown.
    host.writer_age_ms['antigravity'] = 25_000
    store.follow()
    stalled_card = store.snapshot.cards.get(agy_watched['execution_id'])
    assert stalled_card['writer']['stalled'] is True
    assert session_card.phase(stalled_card) == 'unknown'
    assert store.snapshot.card_rev > rev1

    # Writer recovers on next lap.
    rev_stalled = store.snapshot.card_rev
    host.writer_age_ms['antigravity'] = 15
    store.follow()
    recovered_card = store.snapshot.cards.get(agy_watched['execution_id'])
    assert recovered_card['writer']['stalled'] is False
    assert session_card.phase(recovered_card) == 'done'
    assert store.snapshot.card_rev > rev_stalled

    # After 600 s without touch, watched entries expire from the card map.
    clock[0] += HELD_IDLE_SECONDS + 1.0
    store.follow()
    assert store.snapshot.cards.get(cc_watched['execution_id']) is None
    assert store.snapshot.cards.get(agy_watched['execution_id']) is None


def test_card_map_store_reset_refreshes_watched_cards(env):
    """When Claude or Neon store identity changes, the follower resets card cursors and refreshes watched cards."""
    cc_mgr = claude_record(20, manager=True, label='Claude pre-reset')
    agy_mgr = neon_record(20, label='Neon pre-reset')
    facade, host, store, clock, _, _ = env([cc_mgr], neon_rows=[agy_mgr])
    store.watch_card(cc_mgr['execution_id'])
    store.watch_card(agy_mgr['execution_id'])
    store.follow()
    assert store.snapshot.cards.get(cc_mgr['execution_id'])['store']['identity'] == 'cc-store-1'
    assert store.snapshot.cards.get(agy_mgr['execution_id'])['store']['identity'] == 'agy-store-1'

    host.reset_stores('cc-store-2', 'agy-store-2')
    host.put_claude({**cc_mgr, 'generation': 2, 'label': 'Claude post-reset'})
    host.put_neon({**agy_mgr, 'generation': 2, 'label': 'Neon post-reset'})
    store.follow()

    cc_after = store.snapshot.cards.get(cc_mgr['execution_id'])
    agy_after = store.snapshot.cards.get(agy_mgr['execution_id'])
    assert cc_after['store']['identity'] == 'cc-store-2' and cc_after['generation'] == 2
    assert agy_after['store']['identity'] == 'agy-store-2' and agy_after['generation'] == 2


# --------------------------------------------------------------------------------------------- W2.2 tests


def _select_refs(facade, execution):
    row = facade.sessions(executionId=execution)['sessions'][0]
    return row['targetRef'], row['sessionRef'], row['scopes'][0]['scopeRef']


def test_composer_manager_state_from_card_map_with_no_host_call(env):
    """W2.2 #1: composer's Manager state (GET /api/claude/state & manager_operation('state')) answers from
    the card map with zero host calls, and live Managers never read unknown."""
    cc_mgr = claude_record(30, manager=True, label='Live Claude Manager')
    agy_mgr = neon_record(30, label='Live Neon Manager')
    facade, host, store, _, httpd, _ = env([cc_mgr], neon_rows=[agy_mgr], refuse_state=True, with_http=True)

    cc_target, _, _ = _select_refs(facade, cc_mgr['execution_id'])
    agy_target, _, _ = _select_refs(facade, agy_mgr['execution_id'])
    store.watch_card(cc_mgr['execution_id'])
    store.watch_card(agy_mgr['execution_id'])
    store.follow()

    host.clear_calls()
    # Direct facade calls AND real HTTP GET /api/claude/state for both Neon and Claude.
    cc_ans = facade.manager_operation('state', cc_target, cc_mgr['execution_id'], 1)
    agy_ans = facade.manager_operation('state', agy_target, agy_mgr['execution_id'], 1)
    assert cc_ans['capabilities']['nativeInput'] is True and cc_ans['lifecycle'] == 'live'
    assert cc_ans['liveState']['phase'] == 'done'
    assert agy_ans['capabilities']['nativeInput'] is True and agy_ans['lifecycle'] == 'live'
    assert agy_ans['liveState']['phase'] == 'done'

    code, body = http_get(httpd, '/api/claude/state?' + urlencode({
        'targetRef': agy_target, 'executionId': agy_mgr['execution_id'], 'generation': 1,
    }))
    assert code == 200 and body['lifecycle'] == 'live' and body['liveState']['phase'] == 'done'
    code, body = http_get(httpd, '/api/claude/state?' + urlencode({
        'targetRef': cc_target, 'executionId': cc_mgr['execution_id'], 'generation': 1,
    }))
    assert code == 200 and body['lifecycle'] == 'live' and body['liveState']['phase'] == 'done'
    assert host.calls == [], f'composer Manager state made unexpected host calls: {host.calls!r}'


def test_phone_selected_state_from_card_map_with_no_host_call(env):
    """W2.2 #2: phone's selected state (GET /api/claude/target & GET /api/claude/state) answers from the
    card map with zero host calls, reflecting live, sleeping (collected), and writer-stall transitions."""
    cc_mgr = claude_record(31, manager=True, label='Phone Claude Manager')
    agy_mgr = neon_record(31, label='Phone Neon Manager')
    facade, host, store, _, httpd, _ = env([cc_mgr], neon_rows=[agy_mgr], refuse_state=True, with_http=True)

    cc_target, cc_sess, cc_scope = _select_refs(facade, cc_mgr['execution_id'])
    agy_target, agy_sess, agy_scope = _select_refs(facade, agy_mgr['execution_id'])
    store.watch_card(cc_mgr['execution_id'])
    store.watch_card(agy_mgr['execution_id'])
    store.follow()

    host.clear_calls()
    for route in (
        '/api/claude/target?' + urlencode({'targetRef': agy_target}),
        '/api/claude/target?' + urlencode({'sessionRef': agy_sess, 'scopeRef': agy_scope}),
        '/api/claude/target?' + urlencode({'targetRef': cc_target}),
        '/api/claude/target?' + urlencode({'sessionRef': cc_sess, 'scopeRef': cc_scope}),
    ):
        code, body = http_get(httpd, route)
        assert code == 200, (route, body)
        assert body['targetInfo']['lifecycle'] == 'live'
        assert body['liveState']['phase'] == 'done'
    assert host.calls == [], f'phone selected state made unexpected host calls: {host.calls!r}'

    # Transition Neon Manager to collected (sleeping) via follower's card map, then query with 0 host calls.
    host.put_neon({
        **agy_mgr,
        'owner': 'gone',
        'state': 'collected',
        'ready': False,
        'close': {'state': 'closed', 'decider': session_card.decider('collector', 'grace'), 'closed_at': NOW},
    })
    store.follow()
    host.clear_calls()
    code, body = http_get(httpd, '/api/claude/target?' + urlencode({'sessionRef': agy_sess, 'scopeRef': agy_scope}))
    assert code == 200 and body['targetInfo']['lifecycle'] == 'sleeping'
    assert body['targetInfo']['capabilities']['reconnect'] is True
    assert host.calls == [], f'sleeping phone state made unexpected host calls: {host.calls!r}'


def test_target_info_from_card_map_with_no_host_call(env):
    """W2.2 #3: ClaudeFacade.target_info (called directly with state=None and from Handler._claude_route on
    GET /api/claude/events) answers from the card map with zero state host calls."""
    cc_mgr = claude_record(32, manager=True, label='Events Claude Manager')
    agy_mgr = neon_record(32, label='Events Neon Manager')
    facade, host, store, _, httpd, _ = env([cc_mgr], neon_rows=[agy_mgr], refuse_state=True, with_http=True)

    host.agy_events_by_id[agy_mgr['execution_id']] = [
        {'seq': 0, 'uuid': 'u-1', 'kind': 'user', 'text': 'hello neon', 'generation': 1, 'time': NOW - 20},
        {'seq': 1, 'uuid': 'a-1', 'kind': 'assistant', 'text': 'hello human', 'generation': 1, 'time': NOW - 10},
    ]
    agy_target, _, _ = _select_refs(facade, agy_mgr['execution_id'])
    cc_target, _, _ = _select_refs(facade, cc_mgr['execution_id'])
    store.watch_card(agy_mgr['execution_id'])
    store.watch_card(cc_mgr['execution_id'])
    store.follow()

    # 1. Real HTTP GET /api/claude/events on Neon runs _agy_events AND Handler._claude_route's reader.target_info(result).
    host.clear_calls()
    code, page = http_get(httpd, '/api/claude/events?' + urlencode({'targetRef': agy_target}))
    assert code == 200, page
    assert page['targetInfo']['executionId'] == agy_mgr['execution_id']
    assert page['targetInfo']['lifecycle'] == 'live'
    assert page['targetInfo']['liveState']['phase'] == 'done'
    assert all(m == 'antigravity' and p.get('operation') == 'events' for m, p in host.calls), host.calls

    # 2. Direct target_info(result) with state=None makes ZERO host calls (both Neon and Claude).
    host.clear_calls()
    agy_info = facade.target_info(page)
    assert agy_info['executionId'] == agy_mgr['execution_id']
    assert agy_info['liveState']['phase'] == 'done'
    assert host.calls == [], f'direct Neon target_info made host calls: {host.calls!r}'

    # 3. Direct Claude target_info(result) with state=None on a rendered Claude events page makes ZERO host calls.
    cc_page = facade.events(targetRef=cc_target)
    host.clear_calls()
    cc_info = facade.target_info(cc_page)
    assert cc_info['executionId'] == cc_mgr['execution_id']
    assert cc_info['liveState']['phase'] == 'done'
    assert host.calls == [], f'direct Claude target_info made host calls: {host.calls!r}'


def test_manager_operation_identity_from_card_map_and_receipt_stays_reader_read(env):
    """W2.2 #4: manager_operation's identity read comes from the card map with zero state calls;
    receipt and control-receipt make only their single exact Reader receipt read; stale generation refuses
    from the card map with zero host calls."""
    cc_mgr = claude_record(33, manager=True, label='Receipt Claude Manager')
    agy_mgr = neon_record(33, label='Receipt Neon Manager')
    facade, host, store, _, _, _ = env([cc_mgr], neon_rows=[agy_mgr], refuse_state=True)

    cc_mid = str(uuid.uuid4())
    cc_rid = str(uuid.uuid4())
    agy_mid = str(uuid.uuid4())
    host.receipts[(cc_mgr['execution_id'], cc_mid)] = {
        'execution_id': cc_mgr['execution_id'], 'generation': 1, 'durable': True,
        'completed': False, 'status': 'accepted',
    }
    host.control_receipts[(cc_mgr['execution_id'], cc_rid)] = {
        'generation': 1, 'request_id': cc_rid, 'state': 'pending',
    }
    host.agy_receipts[(agy_mgr['execution_id'], agy_mid)] = {
        'execution_id': agy_mgr['execution_id'], 'generation': 1, 'durable': True,
        'accepted': True, 'consumed': False, 'completed': False,
    }

    cc_target, _, _ = _select_refs(facade, cc_mgr['execution_id'])
    agy_target, _, _ = _select_refs(facade, agy_mgr['execution_id'])
    store.watch_card(cc_mgr['execution_id'])
    store.watch_card(agy_mgr['execution_id'])
    store.follow()

    # Neon receipt: 0 state calls, exactly 1 antigravity receipt call.
    host.clear_calls()
    agy_rec = facade.manager_operation('receipt', agy_target, agy_mgr['execution_id'], 1, messageUuid=agy_mid)
    assert agy_rec['receipt']['accepted'] is True and agy_rec['receipt']['acknowledged'] is False
    assert host.calls == [('antigravity', {'operation': 'receipt', 'execution_id': agy_mgr['execution_id'],
                                           'message_uuid': agy_mid})]

    # Claude receipt: 0 state calls, exactly 1 receipt call.
    host.clear_calls()
    cc_rec = facade.manager_operation('receipt', cc_target, cc_mgr['execution_id'], 1, messageUuid=cc_mid)
    assert cc_rec['receipt']['accepted'] is True
    assert host.calls == [('receipt', {'execution_id': cc_mgr['execution_id'], 'message_uuid': cc_mid})]

    # Claude control-receipt: 0 state calls, exactly 1 control_receipt call.
    host.clear_calls()
    ctrl_rec = facade.manager_operation('control-receipt', cc_target, cc_mgr['execution_id'], 1, requestId=cc_rid)
    assert ctrl_rec['controlReceipt']['state'] == 'pending'
    assert host.calls == [('control_receipt', {'execution_id': cc_mgr['execution_id'], 'request_id': cc_rid})]

    # Stale generation in the card map refuses manager_operation('state') with 409 generation and 0 host calls.
    host.put_neon({**agy_mgr, 'generation': 2})
    store.follow()
    host.clear_calls()
    with pytest.raises(ReaderError) as caught:
        facade.manager_operation('state', agy_target, agy_mgr['execution_id'], 1)
    assert (caught.value.code, caught.value.status) == (409, 'generation')
    assert host.calls == []


def test_agy_context_two_checks_from_card_map_with_no_state_call(env):
    """W2.2 #5: _agy_context's two _authority_state checks both read the card map with zero antigravity state
    calls; a generation bump in the card map mid-walk causes the second check to refuse 409 stale-generation."""
    agy_mgr = neon_record(34, label='Context Neon Manager')
    facade, host, store, _, _, _ = env([], neon_rows=[agy_mgr], refuse_state=True)

    eid = agy_mgr['execution_id']
    # 205 events forces two 200-row pages so the second _authority_state check runs after multi-page read.
    host.agy_events_by_id[eid] = [
        {'seq': n, 'uuid': f'msg-{n}', 'kind': 'user' if n % 2 == 0 else 'assistant',
         'text': f'turn {n}', 'generation': 1, 'time': NOW - 300 + n}
        for n in range(205)
    ]
    agy_target, _, _ = _select_refs(facade, eid)
    store.watch_card(eid)
    store.follow()

    host.clear_calls()
    ctx = facade.context(agy_target, 1, historyMode='whole')
    assert ctx['backend'] == 'antigravity' and 'turn 204' in ctx['text']
    assert len(host.calls) == 2
    assert all(m == 'antigravity' and p.get('operation') == 'events' for m, p in host.calls), host.calls

    # Mid-walk generation change: between events page 1 and page 2, follower updates the card map to generation 2.
    def bump_generation_on_second_page(params):
        if params.get('offset', 0) > 0:
            host.put_neon({**agy_mgr, 'generation': 2})
            store.follow()

    host.on_agy_events = bump_generation_on_second_page
    host.clear_calls()
    with pytest.raises(ReaderError) as caught:
        facade.context(agy_target, 1, historyMode='whole')
    assert (caught.value.code, caught.value.status) == (409, 'stale-generation')
    assert all(not (m == 'antigravity' and p.get('operation') == 'state') for m, p in host.calls), host.calls


@pytest.mark.parametrize('code', ['account_mismatch', 'account_unknown', 'neon_gate_closed'])
def test_final_refusal_codes_are_not_retried(env, code):
    """P2 rev 2.6 A5: account_mismatch, account_unknown, and neon_gate_closed are final refusals, never retried."""
    agy_mgr = neon_record(35, label='Final Refusal Neon Manager')
    facade, host, store, _, _, _ = env([], neon_rows=[agy_mgr], refuse_state=True)
    host.agy_events_by_id[agy_mgr['execution_id']] = []
    agy_target, _, _ = _select_refs(facade, agy_mgr['execution_id'])
    store.watch_card(agy_mgr['execution_id'])
    store.follow()

    host.send_error = coded(RuntimeError(f'refused: {code}'), code)
    host.clear_calls()
    with pytest.raises(ReaderError) as caught:
        facade.manager_operation(
            'send', agy_target, agy_mgr['execution_id'], 1,
            messageUuid=str(uuid.uuid4()), original='hi', submitted='hi',
        )
    assert (caught.value.code, caught.value.status) == (409, 'refused')
    assert (caught.value.error or {}).get('code') == code
    assert len(host.reads('antigravity', operation='send')) == 1


# --------------------------------------------------------------------------------------------- W2.3 / NP5 test


def test_np5_desktop_and_phone_idle_neon_manager_120s_and_single_events_read_on_card_move(tmp_path, monkeypatch):
    """P3 §3 NP5 / §5 W2.3 / §6 W2 acceptance:
    One real desktop page (sessions.js + app.js) and one real phone page (m.js) on an idle Neon Manager for
    120 s make zero antigravity state calls and zero events reads; a new card version causes exactly one
    events read per page; while a turn is in progress, both read events on their existing clocks (600 ms / 1 s),
    and stop after one final events read when the turn finishes."""
    monkeypatch.setenv('OC_ENGINE_DIR', str(tmp_path / 'engine'))
    agy_mgr = neon_record(50, label='NP5 Neon Manager')
    eid = agy_mgr['execution_id']
    clock = [NOW]
    host = CardFixtureHost([], neon_rows=[agy_mgr], refuse_state=True)
    host.agy_events_by_id[eid] = [
        {'seq': 0, 'uuid': 'u-0', 'kind': 'user', 'text': 'hello', 'generation': 1, 'time': NOW - 40},
        {'seq': 1, 'uuid': 'a-1', 'kind': 'assistant', 'text': 'hi there', 'generation': 1, 'time': NOW - 30},
    ]
    settings = replace(load(), library_dir=str(tmp_path / 'library'), lock_dir=str(tmp_path / 'locks'))
    universe = UniverseEvidence(settings=settings, ledger=lambda: {})
    facade = ClaudeFacade(ClaudeReader([]), host, command_client=host, universe_state=universe,
                          clock=lambda: clock[0])
    store = facade.claude_list
    store.autostart = False
    store.watch_card(eid)
    store.follow()
    assert store.snapshot is not None

    httpd = server.PaneHTTPServer(('127.0.0.1', 0), server.Handler)
    httpd.daemon_threads = True
    httpd.claude_reader = facade
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    driver = Path(__file__).resolve().parent / 'np5_pages_driver.cjs'
    base_url = f'http://127.0.0.1:{httpd.server_port}'
    proc = subprocess.Popen(
        ['node', str(driver), base_url, eid],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, bufsize=1,
    )

    def send_cmd(obj):
        proc.stdin.write(json.dumps(obj) + '\n')
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            err = proc.stderr.read()
            raise AssertionError(f'np5 driver exited early (rc={proc.poll()}): {err}')
        return json.loads(line)

    try:
        ready_line = proc.stdout.readline()
        if not ready_line:
            raise AssertionError(f'np5 driver failed to start: {proc.stderr.read()}')
        ready = json.loads(ready_line)
        assert ready['phase'] == 'ready', ready
        assert ready['composerPhase'] == 'done'
        assert ready['phonePhase'] == 'done'

        # 1. 120 s idle window on both pages (+ quiet follower laps): ZERO antigravity state & ZERO events reads.
        host.clear_calls()
        store.follow()  # quiet lap while parked
        idle_res = send_cmd({'cmd': 'idle', 'seconds': 120})
        store.follow()  # another quiet lap
        assert idle_res['phase'] == 'idle_done'
        assert host.reads('antigravity', operation='state') == []
        assert host.reads('antigravity', operation='events') == [], host.calls
        assert idle_res['desktop'].get('/api/claude/events', 0) == 0, idle_res
        assert idle_res['desktop'].get('/api/claude/state', 0) == 0, idle_res
        assert idle_res['desktop_composer'].get('/api/claude/state', 0) == 0, idle_res
        assert idle_res['phone'].get('/api/claude/events', 0) == 0, idle_res
        assert idle_res['phone'].get('/api/claude/state', 0) == 0, idle_res
        assert idle_res['desktopMaxCardsInFlight'] <= 1
        assert idle_res['phoneMaxCardsInFlight'] <= 1

        # 2. Card version moves while idle -> EXACTLY ONE events read per page, then stops.
        host.clear_calls()
        host.agy_events_by_id[eid].append(
            {'seq': 2, 'uuid': 'a-2', 'kind': 'assistant', 'text': 'quiet update', 'generation': 1, 'time': NOW + 130}
        )
        host.put_neon({**agy_mgr, 'last_activity_at': NOW + 130})
        store.follow()
        move_res = send_cmd({'cmd': 'after_move', 'seconds': 30})
        assert move_res['phase'] == 'after_move_done'
        assert host.reads('antigravity', operation='state') == []
        assert move_res['desktop'].get('/api/claude/events', 0) == 1, move_res
        assert move_res['phone'].get('/api/claude/events', 0) == 1, move_res
        assert move_res['desktop'].get('/api/claude/state', 0) == 0, move_res
        assert move_res['desktop_composer'].get('/api/claude/state', 0) == 0, move_res
        assert move_res['phone'].get('/api/claude/state', 0) == 0, move_res
        assert len(host.reads('antigravity', operation='events')) == 2, host.calls

        # 3. Turn in progress -> events read on existing clocks (600 ms desktop, 1 s phone).
        host.clear_calls()
        host.put_neon({**agy_mgr, 'own_turn': 'running', 'active_response': True, 'last_activity_at': NOW + 170})
        store.follow()
        busy_res = send_cmd({'cmd': 'busy', 'seconds': 3})
        assert busy_res['phase'] == 'busy_done'
        assert busy_res['desktop'].get('/api/claude/events', 0) >= 3, busy_res
        assert busy_res['phone'].get('/api/claude/events', 0) >= 2, busy_res
        assert host.reads('antigravity', operation='state') == []

        # 4. Turn finishes -> one final events read per page, then stops.
        host.clear_calls()
        host.agy_events_by_id[eid].append(
            {'seq': 3, 'uuid': 'a-3', 'kind': 'assistant', 'text': 'turn done', 'generation': 1, 'time': NOW + 175}
        )
        host.put_neon({**agy_mgr, 'own_turn': 'idle', 'active_response': False, 'last_activity_at': NOW + 175})
        store.follow()
        done_res = send_cmd({'cmd': 'after_move', 'seconds': 15})
        assert done_res['phase'] == 'after_move_done'
        assert done_res['desktop'].get('/api/claude/events', 0) == 1, done_res
        assert done_res['phone'].get('/api/claude/events', 0) == 1, done_res
        assert host.reads('antigravity', operation='state') == []

        send_cmd({'cmd': 'quit'})
    finally:
        try:
            proc.kill()
        except Exception:
            pass
        proc.wait(timeout=5)
        store.close()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)

