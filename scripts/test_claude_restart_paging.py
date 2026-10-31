"""P-1: large guarded restarts/switches and each guard use full bounded enumerations. No real host/signals."""
import json
import uuid

import pytest

from claude_headless import restart
from claude_headless.host import list_view
from test_claude_headless_restart import Harness, HOST_PID, rec, wit
from test_claude_restart_recovery import recovery  # noqa: F401 — isolated native account fixture, never real logins


def rows(count=18, **fields):
    return [rec(8000 + n, execution_id='cc-' + str(uuid.UUID(int=n)), native_uuid=str(uuid.UUID(int=n)),
                role='worker', launch={'argv': ['large-full-record'] * 80}, **fields) for n in range(1, count + 1)]


def page_harness(h, *, on_enumeration=None, budget=4000):
    """Keep Harness's exit effects per enumeration, not per page; each wire reply is explicitly checked."""
    dispatch = h.client.handler
    h.enumerations, h.pages = 0, []
    def call(method, params):
        if method != 'list':
            return dispatch(method, params)
        if params.get('cursor') is None:
            h.enumerations += 1
            if on_enumeration:
                on_enumeration(h)
            dispatch(method, params)  # Existing fake exit countdown/list_effects advance once per logical read.
        result = list_view(h.rows, params, ipc_limit=budget, cursor_scope=h.phase)
        size = len(json.dumps({'ok': True, 'result': result}, ensure_ascii=False, separators=(',', ':')).encode())
        if size > budget:
            raise RuntimeError('fixture unpaged response exceeds IPC_LIMIT')
        h.pages.append((h.phase, params, result, size))
        return result
    h.client.handler = call
    return h


@pytest.mark.parametrize('switch', [False, True])
def test_large_guarded_restart_and_full_account_switch_work_beyond_one_reply(recovery, switch, monkeypatch, capsys):
    h = recovery
    h.rows = rows()
    page_harness(h)
    assert len(json.dumps(h.rows).encode()) > 4000 * 6
    report = restart.guarded_restart(h.client, state_root=h.state_root, close_idle=True,
        account='work' if switch else None, operation_id='large-page-test', witness_fn=h.witness,
        kill_fn=h.kill, starter=h.starter, clock=h.clock, sleep=h.sleep, interval=1, timeout=3)
    assert report['requested_transition'] == 'succeeded' and report['service']['state'] == 'ready'
    assert h.kills == [HOST_PID] and h.starts == 1
    assert len(report['phases']['inspected']['sessions']) == len(h.rows)
    assert len([p for phase, _, p, _ in h.pages if phase == 'old']) > 10
    # Replacement readiness is one page, never a whole enumeration, even with all the retained records.
    new = [(params, page) for phase, params, page, _ in h.pages if phase == 'new']
    assert len(new) == 1 and new[0][0]['limit'] == 1 and new[0][1]['has_more']
    if switch:
        assert report['account']['label'] == 'work'
    monkeypatch.setattr(restart, 'open_client', lambda args: h.client)
    monkeypatch.setattr(restart, '_posix_witness', h.witness)
    before = len(h.pages)
    assert restart.main(['--state-root', h.state_root, '--status', 'large-page-test']) == 0
    assert len(h.pages) == before + 1 and h.pages[-1][1]['limit'] == 1
    assert json.loads(capsys.readouterr().out)['current_observation']['service']['state'] == 'ready'


def test_unsettled_last_page_still_refuses_before_any_stopping_effect(recovery):
    h = recovery
    h.rows = rows()
    h.rows[-1].update(owner='host', state='ready', pending_message_uuids=['unfinished'])
    page_harness(h)
    with pytest.raises(restart.RestartRefused, match='unsettled work'):
        h.restart(close_idle=True, state_root=h.state_root)
    assert h.kills == [] and h.starts == 0 and 'close_input' not in h.client.methods
    assert h.rows[-1]['execution_id'] in str(h.pages[-1][2])


def test_owner_exit_poll_reads_all_pages_and_final_guard_still_rejects_late_work(recovery):
    h = recovery
    h.rows = rows(owner='host', state='ready')
    h.witnesses.update({r['pid']: wit(r['pid']) for r in h.rows})
    def change(h):
        if h.enumerations == 3:  # Initial read, one owner-proved-gone poll, then the existing final guard.
            h.rows[-1].update(owner='host', state='ready', pending_message_uuids=['late-work'])
    page_harness(h, on_enumeration=change)
    with pytest.raises(restart.RestartRefused, match='work became unsettled'):
        h.restart(close_idle=True, state_root=h.state_root)
    assert h.enumerations == 3 and len(h.pages) > 20
    assert len(h.client.params_for('close_input')) == len(h.rows)
    assert h.kills == [] and h.starts == 0


def test_unknown_level_stop_exit_poll_and_reread_exhaust_the_pages(recovery):
    h = recovery
    h.rows = rows()
    target = h.rows[-1]
    target.update(owner='host', state='ready', native_state_required=True, native_session_state='idle',
                  primary_turn_open=False, background_level_known=False, background_level_cursor='observed-task-level')
    h.witnesses[target['pid']] = wit(target['pid'])
    h.implemented = ['settle_for_restart']
    def settle(row, harness):
        row.update(owner='gone', state='exited')
        harness.witnesses.pop(row['pid'])
        return {'outcome': 'stopped', 'proof': {'fixture': True}}
    h.settle_effect = settle
    page_harness(h)
    report = h.restart(close_idle=True, state_root=h.state_root)
    assert report['phases']['stopped_on_process_tree_proof']
    assert h.kills == [HOST_PID] and h.starts == 1 and h.enumerations == 5
