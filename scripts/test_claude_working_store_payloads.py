"""Host line A payload contract proofs: canonical v2 permissions, outer-frame source_path,
atomic flat-routed incidents, metadata-only default feeds, v1 read compatibility, and negative storage checks.

All fixtures are isolated temporary Stores and raw files; never reads live state.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import uuid

import pytest

from claude_headless import adoption, controls, workflowy
from claude_headless.errors import RAW_UNAVAILABLE, error_code
from claude_headless.host import ROOT_SEARCH_HOOK
from claude_headless.rows import RowProjector, RowsSource, SqliteRows, project_through
from claude_headless.store import (Store, decode_incident, decode_permission,
                                   encode_incident, encode_permission, private_dir)
from claude_headless.supervision import Supervisor
from claude_headless.wire import member_raw
from test_claude_headless_host import setup, teardown, until
from test_claude_workflowy import CAPABLE, permission_session


def _journal_stdout(store: Store, sid: str, generation: int, text: str, *,
                    kind: str = 'native_frame', detail: dict | None = None) -> str:
    raw = (text + '\n').encode('utf-8')
    private_dir(store.path(sid, generation, 'stdout').parent)
    with store.batch():
        offset = store.append_bytes(sid, generation, 'stdout', raw)
        return store.event(sid, generation, kind, detail or {'type': json.loads(text).get('type')},
                           'stdout', offset, len(raw))


def _control_request(rid: str, *, subtype: str = 'can_use_tool', tool_name: str = 'Read',
                     tool_use_id: str = 'tool-1', input_raw: str | None = '{"path":"/fixture"}',
                     agent_id: str | None = None, callback_id: str | None = None) -> str:
    parts = [f'"subtype":{json.dumps(subtype)}']
    if subtype == 'hook_callback':
        parts.append(f'"callback_id":{json.dumps(callback_id or ROOT_SEARCH_HOOK)}')
        if input_raw is not None:
            parts.append(f'"input":{input_raw}')
        if tool_use_id is not None:
            parts.append(f'"tool_use_id":{json.dumps(tool_use_id)}')
    else:
        parts.append(f'"tool_name":{json.dumps(tool_name)}')
        parts.append(f'"tool_use_id":{json.dumps(tool_use_id)}')
        if agent_id is not None:
            parts.append(f'"agent_id":{json.dumps(agent_id)}')
        if input_raw is not None:
            parts.append(f'"input":{input_raw}')
    return '{"type":"control_request","request_id":' + json.dumps(rid) + ',"request":{' + ','.join(parts) + '}}'


def test_canonical_permissions_readback_paths_and_adoption(tmp_path, monkeypatch):
    """Contract §6.1 & §9.2: canonical v2 permissions across edge inputs, guards, Workflowy associations,
    exact outer-frame source_path (standalone + response/response.response multi-element arrays + hook redelivery
    + async workflowy_permission), decision-view cross-gen hash & adoption with zero raw reads, verified receipt
    hydration and coded raw_unavailable, v1 zero-write compatibility, and negative SQLite payload checks."""
    monkeypatch.setattr('claude_headless.host.probe_workflowy_invocation', lambda *args: CAPABLE, raising=False)

    async def ready(session):
        session.update(workflowy_ready=True)

    monkeypatch.setattr(controls, 'ensure_workflowy_ready', ready, raising=False)

    async def scenario():
        host, serving, _client, _row, session = await setup(tmp_path)
        try:
            store = host.store
            sid = session.sid
            session.update(workflowy_readiness_required=True)
            session.record['launch']['workflowy_url'] = 'http://fixture.invalid/mcp'

            # 1. Edge inputs: absent, null, empty {}, wide integer/precision/exp/escape/whitespace.
            edge_cases = [
                ('perm-absent', None),
                ('perm-null', 'null'),
                ('perm-empty', '{}'),
                ('perm-lexical', ' { "wide" : 900719925474099312345 , "frac": 1.00000000000000001, '
                                 '"exp": 1e309, "neg": -0.0, "esc": "\\u0061" } '),
            ]
            for rid, raw_in in edge_cases:
                text = _control_request(rid, tool_name='Read', tool_use_id='tu-' + rid, input_raw=raw_in)
                cur = _journal_stdout(store, sid, 1, text)
                session.permission(json.loads(text), text, cur)
                receipt = store.permission(sid, 1, rid)  # view='receipt'
                assert receipt['request_raw'] == member_raw(text, 'request')
                assert receipt['input_raw'] == (raw_in.strip() if raw_in is not None else None)
                assert receipt.get('updated_input_raw') is None
                if raw_in is not None and '900719925474099312345' in raw_in:
                    assert '900719925474099312345' in receipt['response_raw']
                    assert '1.00000000000000001' in receipt['response_raw']
                    assert '1e309' in receipt['response_raw']
                    assert '\\u0061' in receipt['response_raw']

            # 2. Root-search guard via PreToolUse hook_callback + duplicate hook redelivery.
            hook_in = ('{"hook_event_name":"PreToolUse","tool_name":"Grep",'
                       '"tool_input":{"pattern":"secret","path":"/mnt/e/__daniel347x/__Dan_Root/__repos"},'
                       '"cwd":"/mnt/e/__daniel347x/__Dan_Root/__repos"}')
            hook_text = _control_request('hook-guard-1', subtype='hook_callback', tool_use_id='tu-hook-1',
                                         input_raw=hook_in, callback_id=ROOT_SEARCH_HOOK)
            hook_cur = _journal_stdout(store, sid, 1, hook_text)
            session.permission(json.loads(hook_text), hook_text, hook_cur)
            hook_dec = store.permission(sid, 1, 'hook-guard-1', view='decision')
            assert hook_dec['behavior'] == 'deny'
            assert store.permission(sid, 1, 'hook-guard-1')['request_raw'] == member_raw(hook_text, 'request')
            # Redeliver identical hook_callback without needing raw reads.
            hook_cur2 = _journal_stdout(store, sid, 1, hook_text)
            session.permission(json.loads(hook_text), hook_text, hook_cur2)
            assert store.permission(sid, 1, 'hook-guard-1', view='decision')['response_raw'] == hook_dec['response_raw']

            # 3. Workflowy invocation: equal binding + genuinely different association input + recovery-unknown denial.
            wf_raw_a = '{"verb":"append_note","params":{"node_handle":"abcd1234","text":"\\u0061","n":900719925474099312345}}'
            wf_text_a = _control_request('wf-a', tool_name='mcp__workflowy__node', tool_use_id='wf-tu-a',
                                         input_raw=wf_raw_a, agent_id='agent-main')
            wf_cur_a = _journal_stdout(store, sid, 1, wf_text_a)
            session.permission(json.loads(wf_text_a), wf_text_a, wf_cur_a)
            await until(lambda: store.permission(sid, 1, 'wf-a', view='decision'))
            wf_receipt_a = store.permission(sid, 1, 'wf-a')
            inv_id = wf_receipt_a['workflowy_invocation']['invocation_id']
            assert wf_receipt_a['input_raw'] == wf_raw_a
            assert inv_id in wf_receipt_a['updated_input_raw']
            assert '900719925474099312345' in wf_receipt_a['updated_input_raw']

            # Reissue with SAME tool_use_id/agent_id but DIFFERENT incoming input_raw: prepare returns existing binding
            # whose original input_raw differs from incoming request_raw — canonical association.input_raw preserves it!
            wf_raw_diff = '{"verb":"append_note","params":{"node_handle":"abcd1234","text":"different"}}'
            wf_text_diff = _control_request('wf-diff', tool_name='mcp__workflowy__node', tool_use_id='wf-tu-a',
                                            input_raw=wf_raw_diff, agent_id='agent-main')
            wf_cur_diff = _journal_stdout(store, sid, 1, wf_text_diff)
            session.permission(json.loads(wf_text_diff), wf_text_diff, wf_cur_diff)
            await until(lambda: store.permission(sid, 1, 'wf-diff', view='decision'))
            wf_dec_diff = store.permission(sid, 1, 'wf-diff', view='decision')
            assert wf_dec_diff['workflowy_invocation']['invocation_id'] == inv_id
            assert wf_dec_diff['workflowy_invocation']['input_raw'] == wf_raw_a
            assert wf_dec_diff['workflowy_invocation']['signature'] == ['agent-main', 'mcp__workflowy__node', wf_raw_a]

            # Ambiguous tool loss -> recovery-unknown denial when capability probe returns empty.
            failed_ev = {'type': 'user', 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'wf-tu-a', 'is_error': True, 'content': 'Connection closed'}]}}
            session.project(failed_ev, json.dumps(failed_ev), 'fixture:loss')
            monkeypatch.setattr('claude_headless.host.probe_workflowy_invocation', lambda *args: {}, raising=False)
            wf_text_unk = _control_request('wf-unknown', tool_name='mcp__workflowy__node', tool_use_id='wf-tu-retry',
                                           input_raw=wf_raw_a, agent_id='agent-main')
            wf_cur_unk = _journal_stdout(store, sid, 1, wf_text_unk)
            session.permission(json.loads(wf_text_unk), wf_text_unk, wf_cur_unk)
            await until(lambda: store.permission(sid, 1, 'wf-unknown', view='decision'))
            unk_rec = store.permission(sid, 1, 'wf-unknown')
            assert unk_rec['behavior'] == 'deny' and unk_rec.get('updated_input_raw') is None
            assert json.loads(json.loads(unk_rec['response_raw'])['response']['response']['message'])['error']['code'] == 'upstream_outcome_unknown'
            monkeypatch.setattr('claude_headless.host.probe_workflowy_invocation', lambda *args: CAPABLE, raising=False)

            # 4. Exact outer-frame source_path across response-array AND nested response.response-array
            #    in NativeSession.project (multi-element arrays, hook_callback, async workflowy_permission).
            store.put('controls', sid, {'subtype': 'initialize', 'settlement_readback': True}, 'ctrl-readback')
            store.put('controls', sid, {'subtype': 'initialize'}, 'ctrl-init')

            elem0_non_matching = _control_request('rb-nonmatch', subtype='can_use_tool', tool_name='Read',
                                                  tool_use_id='rb-0', input_raw='{"a":1}')
            elem1_wf_async = _control_request('rb-wf-async', subtype='can_use_tool', tool_name='mcp__workflowy__node',
                                              tool_use_id='rb-wf-1', input_raw='{"verb":"capture","params":{"x":1e309}}',
                                              agent_id='rb-agent')
            elem2_hook = _control_request('rb-hook-2', subtype='hook_callback', tool_use_id='rb-hook-tu',
                                          input_raw='{"tool_name":"Read","tool_input":{"file_path":"/tmp/x"}}',
                                          callback_id=ROOT_SEARCH_HOOK)
            nested0 = _control_request('nested-0', subtype='can_use_tool', tool_name='Read',
                                       tool_use_id='nest-0', input_raw='{"n":10}')
            nested1_wf = _control_request('nested-1-wf', subtype='can_use_tool', tool_name='mcp__workflowy__node',
                                          tool_use_id='nest-1', input_raw='{"verb":"capture","params":{"z":900719925474099312345}}',
                                          agent_id='nest-agent')
            readback_text = (
                '{"type":"control_response","response":{"subtype":"success","request_id":"ctrl-readback",'
                '"pending_permission_requests":[' + elem0_non_matching + ',' + elem1_wf_async + ',' + elem2_hook + '],'
                '"response":{"claude_code_version":"2.1.316","session_state":"idle",'
                '"pending_user_dialog_requests":[' + nested0 + ',' + nested1_wf + ']}}}'
            )
            rb_cur = _journal_stdout(store, sid, 1, readback_text)
            session.project(json.loads(readback_text), readback_text, rb_cur)
            await until(lambda: store.permission(sid, 1, 'rb-wf-async', view='decision')
                        and store.permission(sid, 1, 'nested-1-wf', view='decision'))

            # Initialize envelope with nested response.response pending array.
            init_el0 = _control_request('init-el0', tool_name='Read', tool_use_id='i0', input_raw='{"k":"v"}')
            init_el1 = _control_request('init-el1', tool_name='Read', tool_use_id='i1', input_raw='{"wide":900719925474099312345}')
            init_text = (
                '{"type":"control_response","response":{"subtype":"success","request_id":"ctrl-init",'
                '"response":{"claude_code_version":"2.1.316","session_state":"idle",'
                '"account":{"subscriptionType":"max"},'
                '"pending_permission_requests":[' + init_el0 + ',' + init_el1 + ']}}}'
            )
            init_cur = _journal_stdout(store, sid, 1, init_text)
            session.project(json.loads(init_text), init_text, init_cur)

            # Verify exact recorded paths and lexical hydration via Store.request_raw.
            expected_paths = {
                'perm-lexical': ['request'],
                'hook-guard-1': ['request'],
                'rb-nonmatch': ['response', 'pending_permission_requests', 0, 'request'],
                'rb-wf-async': ['response', 'pending_permission_requests', 1, 'request'],
                'rb-hook-2': ['response', 'pending_permission_requests', 2, 'request'],
                'nested-0': ['response', 'response', 'pending_user_dialog_requests', 0, 'request'],
                'nested-1-wf': ['response', 'response', 'pending_user_dialog_requests', 1, 'request'],
                'init-el1': ['response', 'response', 'pending_permission_requests', 1, 'request'],
            }
            for rid, exp_path in expected_paths.items():
                raw_row = json.loads(store.db.execute(
                    'SELECT body FROM permissions WHERE sid=? AND rid=?', (sid, rid)).fetchone()[0])
                assert raw_row['storage_version'] == 2, rid
                assert raw_row['request_ref']['path'] == exp_path, (rid, raw_row['request_ref'])
                hydrated = store.permission(sid, 1, rid)  # view='receipt'
                assert hydrated['request_raw'] == store.request_raw(raw_row['request_ref'])
                if rid == 'rb-wf-async':
                    assert '1e309' in hydrated['input_raw']
                if rid == 'nested-1-wf':
                    assert '900719925474099312345' in hydrated['input_raw']
                if rid == 'init-el1':
                    assert '900719925474099312345' in hydrated['input_raw']

            # 5. Negative SQLite check on EVERY v2 row in permissions: zero stored request_raw,
            #    top-level input_raw/updated_input_raw, or duplicated association inputs.
            all_rows = store.db.execute('SELECT rid, body FROM permissions WHERE sid=?', (sid,)).fetchall()
            assert len(all_rows) >= len(expected_paths)
            for rid, raw_json in all_rows:
                stored = json.loads(raw_json)
                assert stored.get('storage_version') == 2, rid
                assert 'request_raw' not in stored and 'input_raw' not in stored and 'updated_input_raw' not in stored
                rcpt = stored['receipt']
                for forbidden in ('request_raw', 'input_raw', 'updated_input_raw', 'workflowy_invocation'):
                    assert forbidden not in rcpt, (rid, forbidden)
                assoc = stored.get('association')
                if assoc is not None:
                    assert 'signature' not in assoc['facts'] and 'input_raw' not in assoc['facts']
                    assert isinstance(assoc['signature_prefix'], list) and isinstance(assoc['input_raw'], str)

            # 6. Pre-existing v1 row stays readable via decode_permission / Store.permission / adoption
            #    with ZERO writes on read.
            v1_req_raw = '{"subtype":"can_use_tool","tool_name":"mcp__workflowy__node","tool_use_id":"v1-tu","agent_id":"v1-ag","input":{"verb":"ping"}}'
            v1_inv_id = 'nxi1-' + str(uuid.uuid4())
            v1_body = {
                'request_id': 'v1-legacy', 'request_cursor': f'{store.identity}:1',
                'tool_name': 'mcp__workflowy__node', 'tool_use_id': 'v1-tu',
                'behavior': 'allow', 'request_raw': v1_req_raw, 'input_raw': '{"verb":"ping"}',
                'updated_input_raw': '{"verb":"ping"}',
                'response_raw': '{"type":"control_response","response":{"subtype":"success","request_id":"v1-legacy","response":{"behavior":"allow"}}}',
                'workflowy_invocation': {
                    'invocation_id': v1_inv_id, 'tool_use_id': 'v1-tu', 'agent_id': 'v1-ag',
                    'tool_name': 'mcp__workflowy__node', 'input_raw': '{"verb":"ping"}',
                    'signature': ['v1-ag', 'mcp__workflowy__node', '{"verb":"ping"}'],
                    'state': 'pending', 'intent': 'invoke', 'attempt': 1,
                },
            }
            v1_json = json.dumps(v1_body, ensure_ascii=False)
            with store.batch():
                store.db.execute('INSERT INTO permissions VALUES (?,?,?,?)', (sid, 1, 'v1-legacy', v1_json))
            changes_before = store.db.total_changes
            v1_dec = store.permission(sid, 1, 'v1-legacy', view='decision')
            v1_rcpt = store.permission(sid, 1, 'v1-legacy', view='receipt')
            assert v1_dec['request_hash'] == hashlib.sha256(v1_req_raw.encode('utf-8')).hexdigest()
            assert v1_dec['workflowy_invocation']['invocation_id'] == v1_inv_id
            assert v1_rcpt['request_raw'] == v1_req_raw and v1_rcpt['input_raw'] == '{"verb":"ping"}'
            assert store.db.total_changes == changes_before
            assert store.db.execute('SELECT body FROM permissions WHERE sid=? AND rid=?',
                                    (sid, 'v1-legacy')).fetchone()[0] == v1_json

            # 7. Cross-generation duplicate hash comparison & adoption.invocation_facts work via view='decision'
            #    with ZERO raw reads, even after stdout.bin is deleted; view='receipt' raises coded raw_unavailable.
            raw_calls = []
            orig_request_raw = store.request_raw

            def traced_request_raw(ref):
                raw_calls.append(ref)
                return orig_request_raw(ref)

            monkeypatch.setattr(store, 'request_raw', traced_request_raw)

            # Remove stdout.bin completely to prove decision-view operations never open raw files!
            stdout_path = store.path(sid, 1, 'stdout')
            stdout_path.unlink()

            # Cross-generation duplicate replay (gen 2) & mismatch detection (different incoming request).
            gen2_sess, gen2_events, gen2_sends = permission_session(store, sid, 2)
            gen2_sess.permission(json.loads(wf_text_a), wf_text_a, 'gen2:dup')
            assert gen2_sends == [(wf_receipt_a['response_raw'] + '\n').encode('utf-8')]
            assert ('agent-main', 'wf-tu-a') in gen2_sess.workflowy_invocations.calls

            # Different payload on same rid must detect SHA-256 mismatch without reading raw.
            mismatch_text = _control_request('wf-a', tool_name='mcp__workflowy__node', tool_use_id='wf-tu-a',
                                             input_raw='{"verb":"DIFFERENT"}', agent_id='agent-main')
            gen2_sess.permission(json.loads(mismatch_text), mismatch_text, 'gen2:mismatch')
            assert any(k == 'permission_duplicate' and d.get('changed_request') is True for k, d in gen2_events)

            # Hook redelivery on gen 2 with raw file absent succeeds with zero raw reads.
            from claude_headless.host import NativeSession
            gen2_sess.hook_callback = NativeSession.hook_callback.__get__(gen2_sess)
            gen2_sess.bash_in_flight = set()
            gen2_sess.adopted_turn = False
            gen2_sess.root_search_hooked = {}
            gen2_sess.permission(json.loads(hook_text), hook_text, 'gen2:hook-dup')

            # adoption.invocation_facts reads both v1 and v2 rows via view='decision' with zero raw reads.
            adopted_calls, adopted_outcomes = adoption.invocation_facts(store, sid, 1)
            adopted_ids = {c['workflowy_invocation']['invocation_id'] for c in adopted_calls}
            assert inv_id in adopted_ids and v1_inv_id in adopted_ids
            assert raw_calls == [], f'decision/adoption must never hydrate raw: {raw_calls}'

            # Public view='receipt' on v2 row raises coded RAW_UNAVAILABLE while decision view still answers.
            with pytest.raises(ValueError) as exc_info:
                store.permission(sid, 1, 'wf-a', view='receipt')
            assert error_code(exc_info.value) == RAW_UNAVAILABLE
            assert store.permission(sid, 1, 'wf-a', view='decision')['response_raw'] == wf_receipt_a['response_raw']

            # Pure codec sanity: encode_permission rejects mismatched sha256.
            with pytest.raises(ValueError, match='sha256'):
                encode_permission({'request_raw': '{"x":1}', 'response_raw': '{}'},
                                  request_ref={'cursor': 's:1', 'path': ['request'], 'sha256': '0' * 64})
            assert decode_permission(v1_body, view='decision')['workflowy_invocation']['invocation_id'] == v1_inv_id
        finally:
            await teardown(host, serving)

    asyncio.run(scenario())


def test_atomic_incidents_flat_routing_and_metadata_only_feeds(tmp_path, monkeypatch):
    """Contract §6.1 & §9.2: atomic Supervisor.incident inside Store.batch with synchronous row projection,
    rollback safety, resolve_incident mutating only flat disposition/escalation while _event and detail stay
    immutable, flat json_extract SQL routing predicates, logical journal-hook records, zero raw reads on
    default feeds vs opt-in Store.incident(..., include_request_raw=True), negative SQLite checks, and v1 reads."""
    store = Store(tmp_path / 'state')
    try:
        sid = str(uuid.uuid4())
        record = {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1,
                  'role': 'worker', 'state': 'ready', 'owner': 'host', 'pending_escalations': []}
        store.put('sessions', sid, record)

        # Track logical records passed to journal_hook (agenda hook).
        hook_seen = []
        store.journal_hook = lambda table, s, rid, body, _rowid: hook_seen.append((table, s, rid, dict(body)))

        # Wire synchronous row projection hook onto Store.rows_writer.
        row_events_seen = []

        def sync_rows_writer(ev_sid, frames=None):
            if ev_sid != sid:
                return
            row_events_seen.append(frames)
            backend = SqliteRows(store, ev_sid)
            if backend.state() is None:
                backend.data['status'] = 'complete'
                backend.save()
            project_through(RowsSource(store), ev_sid, RowProjector(backend))

        store.rows_writer = sync_rows_writer

        class _StubHost:
            def __init__(self):
                self.sessions = {}
                self.changed = asyncio.Event()
                self.store = store

            def state(self, s):
                return store.get('sessions', s)

        sup = Supervisor(_StubHost(), clock=lambda: 1800000100.0)

        # Journal a real stdout permission request frame so request_ref is live and verifiable.
        req_text = _control_request('inc-req-1', tool_name='Bash', tool_use_id='tu-inc',
                                    input_raw='{"command":"echo hi","wide":900719925474099312345}')
        req_cursor = _journal_stdout(store, sid, 1, req_text)
        req_raw = member_raw(req_text, 'request')
        req_ref = {'cursor': req_cursor, 'path': ['request'],
                   'sha256': hashlib.sha256(req_raw.encode('utf-8')).hexdigest()}

        # 1. Atomic publication + synchronous row hook visibility.
        inc = sup.incident(
            record, 'permission_request', handler='escalate', source_cursor=req_cursor,
            mids=['m-1'], detail={'request_id': 'inc-req-1', 'request_ref': req_ref, 'tool_name': 'Bash'},
            attention=True, key='inc-1')
        assert inc['incident_id'] == 'inc-1' and inc['cursor']
        assert inc['detail'] == {'request_id': 'inc-req-1', 'request_ref': req_ref, 'tool_name': 'Bash'}
        assert 'request_raw' not in inc['detail']
        # Synchronous row hook observed the incident inside the same Store.batch.
        row_incs = [json.loads(r[0]) for r in store.db.execute(
            'SELECT body FROM row_incidents WHERE sid=? ORDER BY n', (sid,))]
        assert any(r.get('incident_id') == 'inc-1' and r.get('category') == 'permission_request' for r in row_incs)
        # Journal hook received logical current record (no internal _event / storage_version leakage).
        inc_hooks = [b for t, s, r, b in hook_seen if t == 'incidents' and r == 'inc-1']
        assert inc_hooks and all('_event' not in b and 'storage_version' not in b for b in inc_hooks)

        # 2. Rollback safety: an exception inside Store.batch leaves zero dangling incident/event/row_incidents.
        orig_writer = store.rows_writer

        def boom_writer(ev_sid, frames=None):
            if ev_sid == sid and store.db.execute(
                    "SELECT 1 FROM events WHERE sid=? AND kind='incident' AND detail LIKE '%inc-rolled-back%'",
                    (sid,)).fetchone() is not None:
                raise RuntimeError('simulated row hook crash')

        store.rows_writer = boom_writer
        with pytest.raises(RuntimeError, match='simulated row hook crash'):
            sup.incident(record, 'auth', handler='alert_no_retry', detail={'reason': 'boom'},
                         attention=True, key='inc-rolled-back')
        store.rows_writer = orig_writer
        assert store.get('incidents', sid, 'inc-rolled-back') is None
        assert store.db.execute("SELECT 1 FROM events WHERE sid=? AND kind='incident' AND detail LIKE '%inc-rolled-back%'",
                                (sid,)).fetchone() is None
        assert 'inc-rolled-back' not in (store.get('sessions', sid).get('pending_escalations') or [])

        # 3. Flat json_extract SQL routing predicates match v2 rows directly.
        found = store.db.execute(
            "SELECT rid FROM incidents WHERE sid=? AND json_extract(body, '$.category')=? "
            "AND json_extract(body, '$.handler')=? AND json_extract(body, '$.escalation.status')=?",
            (sid, 'permission_request', 'escalate', 'pending')).fetchall()
        assert [r[0] for r in found] == ['inc-1']

        # 4. Negative SQLite checks on v2 events.detail and incidents.body.
        ev_rows = store.db.execute("SELECT detail FROM events WHERE sid=? AND kind='incident'", (sid,)).fetchall()
        assert len(ev_rows) == 1
        ev_detail = json.loads(ev_rows[0][0])
        assert ev_detail == {'storage_version': 2, 'incident_id': 'inc-1'}
        stored_before = json.loads(store.db.execute(
            'SELECT body FROM incidents WHERE sid=? AND rid=?', (sid, 'inc-1')).fetchone()[0])
        assert stored_before['storage_version'] == 2
        assert 'request_raw' not in stored_before['detail']
        assert stored_before['detail']['request_ref'] == req_ref
        orig_event_snap = dict(stored_before['_event'])
        orig_detail_snap = dict(stored_before['detail'])

        # 5. resolve_incident mutates ONLY flat disposition and escalation.status; _event & detail stay immutable.
        resolved = sup.resolve_incident(sid, 'inc-1', 'approved by Dan')
        assert resolved['disposition'] == 'approved by Dan'
        assert resolved['escalation']['status'] == 'acknowledged'
        stored_after = json.loads(store.db.execute(
            'SELECT body FROM incidents WHERE sid=? AND rid=?', (sid, 'inc-1')).fetchone()[0])
        assert stored_after['_event'] == orig_event_snap
        assert stored_after['detail'] == orig_detail_snap
        assert stored_after['disposition'] == 'approved by Dan'
        assert stored_after['escalation']['status'] == 'acknowledged'
        # SQL predicate observes updated flat escalation status.
        ack_rows = store.db.execute(
            "SELECT rid FROM incidents WHERE sid=? AND json_extract(body, '$.escalation.status')='acknowledged'",
            (sid,)).fetchall()
        assert [r[0] for r in ack_rows] == ['inc-1']

        # Store.put('incidents', ...) preserves _event and strips hydrated request_raw back to request_ref.
        hydrated_copy = store.incident(sid, 'inc-1', include_request_raw=True)
        assert hydrated_copy['detail']['request_raw'] == req_raw
        hydrated_copy['disposition'] = 'updated note'
        store.put('incidents', sid, hydrated_copy, 'inc-1')
        re_stored = json.loads(store.db.execute(
            'SELECT body FROM incidents WHERE sid=? AND rid=?', (sid, 'inc-1')).fetchone()[0])
        assert re_stored['_event'] == orig_event_snap
        assert 'request_raw' not in re_stored['detail'] and re_stored['detail']['request_ref'] == req_ref

        # 6. Pre-existing v1 incident stays readable with zero write-on-read.
        v1_inc = {
            'incident_id': 'v1-inc', 'execution_id': 'cc-' + sid, 'native_uuid': sid, 'generation': 1,
            'time': 1800000001.0, 'category': 'silence', 'handler': 'retain', 'source_cursor': None,
            'message_uuids': [], 'detail': {'seconds': 60}, 'task_acceptance': 'unjudged', 'escalation': None,
        }
        v1_inc_json = json.dumps(v1_inc, ensure_ascii=False)
        with store.batch():
            store.db.execute('INSERT INTO incidents VALUES (?,?,?)', (sid, 'v1-inc', v1_inc_json))
            store.event(sid, 1, 'incident', v1_inc)
        v1_changes = store.db.total_changes
        assert store.get('incidents', sid, 'v1-inc')['category'] == 'silence'
        assert store.incident(sid, 'v1-inc')['detail'] == {'seconds': 60}
        assert decode_incident(v1_inc, view='original')['incident_id'] == 'v1-inc'
        assert store.db.total_changes == v1_changes
        assert store.db.execute('SELECT body FROM incidents WHERE sid=? AND rid=?',
                                (sid, 'v1-inc')).fetchone()[0] == v1_inc_json

        # 7. Instrument Store.request_raw: default replay, incidents, get/records, row projection,
        #    and Engine replay walks NEVER open raw; explicit include_request_raw=True hydrates or raises raw_unavailable.
        raw_calls = []
        orig_req_raw = store.request_raw

        def count_raw(ref):
            raw_calls.append(ref)
            return orig_req_raw(ref)

        monkeypatch.setattr(store, 'request_raw', count_raw)

        replayed = store.replay(sid=sid, limit=100)
        inc_events = [e for e in replayed['events'] if e['kind'] == 'incident']
        inc1_ev = next(e for e in inc_events if e['detail'].get('incident_id') == 'inc-1')
        assert inc1_ev['detail']['detail'] == orig_detail_snap
        assert 'disposition' not in inc1_ev['detail']  # original view, never mutated by resolve_incident
        assert 'request_raw' not in inc1_ev['detail']['detail']
        assert any(i['incident_id'] == 'inc-1' and 'disposition' not in i for i in store.incidents(sid=sid)['incidents'])
        assert store.get('incidents', sid, 'inc-1')['disposition'] == 'updated note'
        assert any(r['incident_id'] == 'inc-1' for r in store.records('incidents', sid))
        assert 'request_raw' not in store.incident(sid, 'inc-1')['detail']

        # Fresh row projection over the replayed store opens zero permission/incident raw via request_raw.
        fresh_backend = SqliteRows(store, sid)
        with store.batch():
            for tbl in ('rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents', 'row_sets'):
                store.db.execute(f'DELETE FROM {tbl} WHERE sid=?', (sid,))
            fresh_backend.reload()
            project_through(RowsSource(store), sid, RowProjector(fresh_backend))
        assert raw_calls == [], f'default feeds must not call request_raw: {raw_calls}'

        # Explicit opt-in include_request_raw=True hydrates exact lexical request_raw.
        opt_in = store.incident(sid, 'inc-1', include_request_raw=True)
        assert opt_in['detail']['request_raw'] == req_raw and len(raw_calls) == 1

        # Remove raw file -> opt-in raises coded RAW_UNAVAILABLE while metadata-only feeds keep working.
        store.path(sid, 1, 'stdout').unlink()
        with pytest.raises(ValueError) as exc_info:
            store.incident(sid, 'inc-1', include_request_raw=True)
        assert error_code(exc_info.value) == RAW_UNAVAILABLE
        assert store.incident(sid, 'inc-1', include_request_raw=False)['detail']['request_ref'] == req_ref
        assert store.replay(sid=sid, limit=100)['events']
        assert store.incidents(sid=sid)['incidents']
        assert encode_incident(v1_inc, cursor='s:1')['storage_version'] == 2
    finally:
        store.db.close()
