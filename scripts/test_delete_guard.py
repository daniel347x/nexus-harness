"""The delete guard (docs/delete-guard.md): the shared vectors, the switch, the review flow, the reviewer, the
CLI, the approved-decision admission seam and the Claude host's hook. Command texts are only ever judged, never run;
the reviewer's model is faked, and every decision-store test uses a temporary home and decisions directory."""
import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time

import pytest

from backup import catalog as backup_catalog
from backup import decisions as backup_decisions
from claude_headless import delete_guard as guard
from claude_headless import delete_guard_review as reviewer
from claude_headless import delete_guard_shell as shell

SCRIPTS = Path(__file__).resolve().parent
VECTORS = json.loads((SCRIPTS / 'fixtures/delete_guard_vectors.json').read_text(encoding='utf-8'))
ENV = VECTORS['environment']
FIXTURE_ENV = guard.Env(home=ENV['home'], repos=ENV['repos_root'])
HOME_DELETE = 'rm -rf "$HOME"'


def expand(value):
    if isinstance(value, str):
        return value.replace('@REPOS@', ENV['repos_root']).replace('@HOME@', ENV['home'])
    if isinstance(value, list):
        return [expand(item) for item in value]
    return value


@pytest.mark.parametrize('vector', VECTORS['vectors'], ids=[v['id'] for v in VECTORS['vectors']])
def test_shared_vectors(vector):
    refusal = guard.judge(expand(vector['command']), expand(vector['cwd']), FIXTURE_ENV,
                          approved=expand(vector.get('approved')))
    assert ('refuse' if refusal else 'allow') == vector['expect'], vector['why']
    if 'paths' in vector:
        assert refusal.paths == expand(vector['paths'])


def test_the_first_vector_is_the_11_23_command_verbatim():
    first = VECTORS['vectors'][0]
    assert first['id'] == 'incident-1123-home' and first['command'].endswith('rm -rf "$HOME"; exit $rc')
    refusal = guard.judge(first['command'], expand(first['cwd']), FIXTURE_ENV)
    assert refusal.reason.startswith(ENV['home'] + ' (your home folder)')


def test_every_refused_vector_holds_a_delete_token():
    """The prefilter is the only gate in front of the parser: it must see every delete the vectors refuse."""
    for vector in VECTORS['vectors']:
        if vector['expect'] == 'refuse':
            assert guard.PREFILTER.search(expand(vector['command'])), vector['id']


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv(guard.STATE_ENV, str(tmp_path / 'state'))
    config = tmp_path / 'delete-guard.json'
    config.write_text((SCRIPTS.parent / 'config/delete-guard.json').read_text())
    monkeypatch.setattr(guard, 'CONFIG_PATH', config)

    def configure(**values):
        config.write_text(json.dumps({**json.loads(config.read_text()), **values}))
    spawned = []
    return {'dir': tmp_path / 'state', 'spawn': spawned.append, 'spawned': spawned, 'configure': configure}


def check(state, command=HOME_DELETE, cwd='/tmp', session='cc-1'):
    return guard.check(command, cwd, session=session, backend='claude', context={'role': 'worker'},
                       env=FIXTURE_ENV, spawn=state['spawn'])


def events(state):
    path = state['dir'] / 'events.jsonl'
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_a_fresh_install_enforces_without_a_switch(state):
    assert not (state['dir'] / 'mode.json').exists()
    conf = guard.settings()
    assert (conf['mode'], conf['mode_source']) == ('enforce', 'config')
    assert check(state).deny and len(state['spawned']) == 1


def test_an_explicit_off_switch_overrides_the_default(state):
    guard.set_mode('off')
    conf = guard.settings()
    assert (conf['mode'], conf['mode_source']) == ('off', 'switch')
    assert check(state) is None
    assert state['spawned'] == [] and [e['event'] for e in events(state)] == ['mode']


def test_a_command_without_a_delete_token_is_never_parsed(state, monkeypatch):
    guard.set_mode('enforce')
    monkeypatch.setattr(shell, 'analyze', lambda *a, **k: 1 / 0)
    assert check(state, 'git status && ls') is None


def test_enforce_refuses_and_starts_one_review(state):
    guard.set_mode('enforce')
    decision = check(state)
    assert decision.deny and decision.record['outcome'] == 'refused'
    review_id = decision.record['review']
    assert state['spawned'] == [review_id]
    assert 'Refused by the delete guard: `rm -r ${HOME}`' in decision.message
    assert 'your home folder' in decision.message and 'Nothing in this command ran.' in decision.message
    assert f'delete_guard wait {review_id}' in decision.message
    record = guard.read_json(guard.review_path(review_id))
    assert (record['state'], record['command'], record['cwd'], record['session']) == ('pending', HOME_DELETE, '/tmp', 'cc-1')
    again = check(state)
    assert again.deny and again.record['outcome'] == 'refused_under_review' and 'still under review' in again.message
    assert state['spawned'] == [review_id]  # one review per command
    assert [e['event'] for e in events(state)] == ['mode', 'refused', 'refused']


def test_shadow_logs_and_reviews_but_never_denies(state):
    guard.set_mode('shadow')
    decision = check(state)
    assert not decision.deny and decision.message is None and decision.record['outcome'] == 'would_refuse'
    assert len(state['spawned']) == 1
    assert events(state)[-1]['event'] == 'would_refuse'


def test_allow_lets_the_identical_command_through_once(state):
    guard.set_mode('enforce')
    review_id = check(state).record['review']
    path = guard.review_path(review_id)
    guard.write_json(path, {**guard.read_json(path), 'state': 'allow', 'decided_at': guard.now_ms(),
                            'verdict': {'verdict': 'ALLOW', 'reason': 'scratch'}})
    assert check(state, session='cc-2').deny  # another session: its own review
    assert check(state, cwd='/var/tmp').deny  # another folder
    passed = check(state)
    assert not passed.deny and passed.record['outcome'] == 'allowed_after_review'
    assert guard.read_json(path)['used_at']
    after = check(state)
    assert after.deny and after.record['outcome'] == 'refused'  # used once: reviewed afresh


def test_an_allow_past_its_window_is_reviewed_afresh(state):
    guard.set_mode('enforce')
    review_id = check(state).record['review']
    path = guard.review_path(review_id)
    guard.write_json(path, {**guard.read_json(path), 'state': 'allow', 'decided_at': guard.now_ms() - 16 * 60_000})
    assert check(state).deny and len(state['spawned']) == 2


def test_deny_answers_at_once_without_a_second_review(state):
    guard.set_mode('enforce')
    review_id = check(state).record['review']
    path = guard.review_path(review_id)
    guard.write_json(path, {**guard.read_json(path), 'state': 'deny', 'decided_at': guard.now_ms(),
                            'verdict': {'verdict': 'DENY', 'reason': 'This is the real home folder.'}})
    decision = check(state)
    assert decision.deny and 'already DENIED' in decision.message and 'This is the real home folder.' in decision.message
    assert len(state['spawned']) == 1


def test_a_parser_crash_on_a_delete_is_refused_and_reviewed(state, monkeypatch):
    """Today's P0 failed open on exactly this (its Doubt exception returned no refusal)."""
    guard.set_mode('enforce')
    monkeypatch.setattr(shell, 'analyze', lambda *a, **k: 1 / 0)
    decision = check(state)
    assert decision.deny and decision.record['refusal']['kind'] == 'guard_error'
    assert 'could not read this command (ZeroDivisionError)' in decision.message
    assert len(state['spawned']) == 1


def test_the_hourly_cap_holds_without_a_review(state, monkeypatch):
    guard.set_mode('enforce')
    state['configure'](max_reviews_per_hour=1)
    assert check(state, 'rm -rf /mnt/e/a').deny and len(state['spawned']) == 1
    decision = check(state, 'rm -rf /mnt/e/b')
    assert decision.deny and 'hourly limit' in decision.message and len(state['spawned']) == 1


def test_a_store_failure_still_refuses(state, monkeypatch):
    guard.set_mode('enforce')
    monkeypatch.setattr(guard, 'write_json', lambda *a: 1 / 0)
    decision = check(state)
    assert decision.deny and 'could not be reached' in decision.message


def test_a_broken_switch_file_reads_as_the_repository_default(state):
    state['dir'].mkdir(parents=True)
    (state['dir'] / 'mode.json').write_text('{not json')
    assert guard.settings()['mode'] == 'enforce' and check(state).deny


def test_an_absent_or_invalid_repository_config_has_the_existing_off_fallback(state):
    assert guard.settings(config_path=state['dir'] / 'missing.json')['mode'] == 'off'
    state['configure'](mode='unknown')
    assert guard.settings()['mode'] == 'off'
    guard.set_mode('enforce')
    assert guard.settings()['mode'] == 'enforce'


def test_the_log_is_capped(state, monkeypatch):
    guard.set_mode('enforce')
    state['configure'](log_max_bytes=200)
    for n in range(5):
        check(state, f'rm -rf /mnt/e/x{n}')
    assert (state['dir'] / 'events.1.jsonl').exists()
    assert (state['dir'] / 'events.jsonl').stat().st_size < 4000


def test_mask_hides_tokens_and_keeps_paths():
    text = guard.mask('curl -H "Authorization: Bearer abcdefghijklmnopqrstuv" "x?token=1234567890" sk-ant-abcdefghijklmnop /mnt/e/a')
    assert 'abcdefghijklmnopqrstuv' not in text and '1234567890' not in text and 'sk-ant' not in text
    assert text.endswith('/mnt/e/a')


# ---------------------------------------------------------------- the reviewer (its model faked)

def pending(state, command=HOME_DELETE):
    guard.set_mode('enforce')
    return check(state, command).record['review']


def test_reviewer_allow(state):
    review_id = pending(state)
    seen = []
    def runner(message, model, effort, timeout):
        seen.append((model, effort, message))
        return 'Thinking done.\n{"verdict": "ALLOW", "reason": "A scratch cleanup."}'
    record = reviewer.review(review_id, runner=runner)
    assert record['state'] == 'allow' and record['verdict']['reason'] == 'A scratch cleanup.'
    assert seen[0][:2] == ('claude-opus-5-5', 'max')
    assert HOME_DELETE in seen[0][2] and 'your home folder' in seen[0][2] and 'role: worker' in seen[0][2]
    assert events(state)[-1]['event'] == 'verdict' and events(state)[-1]['state'] == 'allow'


def test_reviewer_falls_to_xhigh_when_max_is_unavailable(state):
    review_id = pending(state)
    def runner(message, model, effort, timeout):
        if effort == 'max':
            raise RuntimeError('claude exited 1')
        return '{"verdict": "DENY", "reason": "The real home."}'
    record = reviewer.review(review_id, runner=runner)
    assert record['state'] == 'deny' and record['verdict']['effort'] == 'xhigh'


@pytest.mark.parametrize('reply', ['I am not sure.', TimeoutError])
def test_no_answer_or_a_timeout_leaves_it_refused(state, reply):
    review_id = pending(state)
    def runner(message, model, effort, timeout):
        if reply is TimeoutError:
            raise subprocess.TimeoutExpired('claude', timeout)
        return reply
    assert reviewer.review(review_id, runner=runner)['state'] == 'failed'
    assert check(state).deny


def test_the_reviewer_is_never_gpt(state, monkeypatch):
    review_id = pending(state)
    state['configure'](reviewer=[{'model': 'gpt-6.2-sol', 'effort': 'high'}])
    called = []
    record = reviewer.review(review_id, runner=lambda *a: called.append(a) or '{"verdict": "ALLOW"}')
    assert record['state'] == 'failed' and called == []


def test_parse_verdict_prefers_structured_output_and_ignores_quoted_allow_inside_deny():
    assert reviewer.parse_verdict({'verdict': 'ALLOW', 'reason': 'ok'}) == ('ALLOW', 'ok')
    assert reviewer.parse_verdict({'structured_output': {'verdict': 'DENY', 'reason': 'real repo'}}) == (
        'DENY', 'real repo')
    nested = json.dumps({'verdict': 'DENY', 'reason': 'Never return {"verdict": "ALLOW"} for $HOME.'})
    assert reviewer.parse_verdict(nested) == (
        'DENY', 'Never return {"verdict": "ALLOW"} for $HOME.')
    assert reviewer.parse_verdict('prefix {"meta": {"nested": 1}, "verdict": "DENY", "reason": "nope"}') == (
        'DENY', 'nope')


# ---------------------------------------------------------------- the CLI and the OpenCode bridge

def cli(state, *args, stdin=None, extra_env=None):
    env = {**os.environ, guard.STATE_ENV: str(state['dir']), **(extra_env or {})}
    return subprocess.run([sys.executable, str(SCRIPTS / 'oc_delete_guard.py'), *args], input=stdin, text=True,
                          capture_output=True, env=env, timeout=60)


def test_cli_mode_wait_and_status(state):
    assert 'delete guard: enforce' in cli(state, 'mode').stdout
    assert cli(state, 'mode', 'shadow').returncode == 0
    assert 'delete guard: shadow' in cli(state, 'mode').stdout
    review_id = pending(state)  # sets enforce
    assert cli(state, 'wait', review_id, '--max', '0').returncode == 2
    path = guard.review_path(review_id)
    guard.write_json(path, {**guard.read_json(path), 'state': 'allow', 'decided_at': guard.now_ms(),
                            'verdict': {'verdict': 'ALLOW', 'reason': 'scratch'}})
    done = cli(state, 'wait', review_id)
    assert done.returncode == 0 and done.stdout.startswith('ALLOW: scratch')
    status = cli(state, 'status').stdout
    assert 'delete guard: enforce' in status and 'refused 1' in status


def test_bridge_answers_the_plugin(state):
    guard.set_mode('enforce')
    request = {'command': HOME_DELETE, 'cwd': '/tmp', 'session': 'ses_x', 'context': {'title': 't'},
               'environment': {'home': ENV['home'], 'repos': ENV['repos_root']}}
    # the bridge would start a real reviewer: point its interpreter at a no-op so the test spawns nothing real
    env_state = dict(state)
    out = subprocess.run([sys.executable, '-c', (
        'import sys, json; sys.path.insert(0, %r); import oc_delete_guard as cli; from claude_headless import delete_guard as g; '
        'g.spawn_review = lambda rid: None; sys.argv = ["x", "bridge"]; cli.main()') % str(SCRIPTS)],
        input=json.dumps(request), text=True, capture_output=True, timeout=60,
        env={**os.environ, guard.STATE_ENV: str(env_state['dir'])})
    answer = json.loads(out.stdout)
    assert answer['deny'] is True and 'your home folder' in answer['message']
    judged = cli(state, 'bridge', stdin=json.dumps({**request, 'judge_only': True}))
    assert json.loads(judged.stdout)['refuse'] is True


# ---------------------------------------------------------------- the Claude host's hook

def test_host_hook_runs_the_delete_guard_on_bash(tmp_path, monkeypatch):
    """Enforce: a delete of the home is denied through the PreToolUse hook with the guard's message and journaled;
    a scratch delete passes; off: the same delete gets no opinion. The witness counts the deny."""
    from test_claude_headless_host import feed, hook_frame, setup, teardown, until
    monkeypatch.setenv(guard.STATE_ENV, str(tmp_path / 'guard-state'))
    spawned = []
    monkeypatch.setattr(guard, 'spawn_review', spawned.append)
    async def scenario():
        host, serving, client, row, session = await setup(tmp_path)
        try:
            guard.set_mode('enforce')
            feed(host, session, hook_frame('home', 'Bash', {'command': 'rm -rf "$HOME"'}, '/tmp'))
            feed(host, session, hook_frame('scratch', 'Bash', {'command': 'rm -rf /tmp/opencode/x'}, '/tmp'))
            denied = host.store.permission(session.sid, 1, 'home')
            assert denied['behavior'] == 'deny' and denied['delete_guard']['outcome'] == 'refused'
            reason = json.loads(denied['response_raw'])['response']['response']['hookSpecificOutput']['permissionDecisionReason']
            assert reason.startswith('Refused by the delete guard: `rm -r ${HOME}`')
            assert spawned == [denied['delete_guard']['review']]
            assert host.store.permission(session.sid, 1, 'scratch')['behavior'] == 'no_opinion'
            guard.set_mode('off')
            feed(host, session, hook_frame('home-off', 'Bash', {'command': 'rm -rf "$HOME"'}, '/tmp'))
            off = host.store.permission(session.sid, 1, 'home-off')
            assert off['behavior'] == 'no_opinion' and 'delete_guard' not in off
            assert session.record['root_search_hook']['denied'] == 1
            await until(lambda: session.writes.empty())
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_host_permission_path_judges_a_bash_call_the_hook_never_saw(tmp_path, monkeypatch):
    from test_claude_headless_host import feed, setup, teardown, until
    monkeypatch.setenv(guard.STATE_ENV, str(tmp_path / 'guard-state'))
    monkeypatch.setattr(guard, 'spawn_review', lambda rid: None)
    async def scenario():
        host, serving, client, row, session = await setup(tmp_path)
        try:
            guard.set_mode('enforce')
            feed(host, session, {'type': 'control_request', 'request_id': 'ask', 'request': {
                'subtype': 'can_use_tool', 'tool_name': 'Bash', 'tool_use_id': 'unseen',
                'input': {'command': 'rm -rf build_out'}}})
            asked = host.store.permission(session.sid, 1, 'ask')
            assert asked['behavior'] == 'deny' and 'folder the command runs in is unknown' in asked['delete_guard']['refusal']['reason']
            await until(lambda: session.writes.empty())
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


# ---------------------------------------------------------------- the approved-decision seam (§5.9 step 4)

@pytest.fixture
def decisions_store(tmp_path, monkeypatch):
    """An isolated fake home plus the shared decision store, for the step-4 admission seam.

    pytest's TMPDIR sits under /tmp, which step 3 admits as scratch; a real approved target is a child of ~/.config
    and never is. Narrowing TMP_ROOTS here makes step 4 the only way through, while the real /tmp policy stays
    covered by the shared vectors (their paths live under /home/daniel347x)."""
    monkeypatch.setattr(guard, 'TMP_ROOTS', ())
    home = tmp_path / 'home'
    (home / '.config').mkdir(parents=True)
    for name in ('vault-local', 'vault-library', 'state', 'decisions'):
        (tmp_path / name).mkdir()
    raw = json.loads((SCRIPTS.parent / 'config/backup.json').read_text(encoding='utf-8'))
    raw.update(home=str(home), local_root=str(tmp_path / 'vault-local'),
               library_root=str(tmp_path / 'vault-library'), state_dir=str(tmp_path / 'state'),
               decisions_dir=str(tmp_path / 'decisions'))
    config = tmp_path / 'backup.json'
    config.write_text(json.dumps(raw), encoding='utf-8')
    catalog = backup_catalog.load_catalog(config, decisions_dir=tmp_path / 'decisions')
    monkeypatch.setenv(backup_decisions.DECISIONS_DIR_ENV, str(tmp_path / 'decisions'))
    return {'home': home, 'decisions': tmp_path / 'decisions', 'cat': catalog, 'tmp': tmp_path,
            'env': guard.Env(home=str(home), repos=ENV['repos_root'])}


def config_child(store, name='google-chrome-for-testing-headless/scoped_dirzYRfAB'):
    """A real leftover-shaped child folder inside the fake ~/.config, with one data file."""
    target = store['home'] / '.config' / name
    (target / 'Default').mkdir(parents=True, exist_ok=True)
    (target / 'Default' / 'Preferences').write_text('{}', encoding='utf-8')
    return target


def approved_delete(store, target, reason='U5 approved-decision seam test'):
    request = backup_decisions.DecisionRequest('delete', [str(target)], 'dan', '[ap:OJIWMN]', reason)
    return backup_decisions.create_decision(request, store['cat'], store['decisions'])


def check_decided(state, store, command, cwd='/tmp', session='cc-1'):
    return guard.check(command, cwd, session=session, backend='claude', context={'role': 'worker'},
                       env=store['env'], spawn=state['spawn'])


def decision_json(store, decision_id, folder='active'):
    path = store['decisions'] / folder / f'{decision_id}.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else None


def receipts(store):
    folder = store['decisions'] / 'receipts'
    return sorted(p.name for p in folder.glob('*.json')) if folder.is_dir() else []


def consumed(store):
    folder = store['decisions'] / 'consumed'
    return sorted(p.name for p in folder.glob('*.json')) if folder.is_dir() else []


def test_an_approved_child_of_config_passes_enforce_with_zero_reviewer_calls(state, decisions_store):
    guard.set_mode('enforce')
    target = config_child(decisions_store)
    record = approved_delete(decisions_store, target)
    decision = check_decided(state, decisions_store, f'rm -rf {target}')
    assert not decision.deny and decision.message is None
    assert decision.record['outcome'] == 'allowed_by_decision'
    assert decision.record['decisions'] == [record.decision_id]
    assert state['spawned'] == []  # the Opus reviewer is never started for an approved delete
    assert events(state)[-1]['event'] == 'allowed_by_decision'
    live = decision_json(decisions_store, record.decision_id)
    assert live['state'] == 'active' and live['targets'][0]['consumed_at'] is None
    assert live['targets'][0]['admitted_at']  # stamped, never consumed early (D24 retry stays possible)
    assert receipts(decisions_store) and consumed(decisions_store) == []


def test_danger_roots_are_never_lifted_by_approved():
    for path in (ENV['home'] + '/.config', ENV['home'], '/'):
        refusal = guard.judge(f'rm -rf {path}', '/tmp', FIXTURE_ENV, approved={path})
        assert refusal is not None and refusal.code == 'danger', path
        assert refusal.record()['code'] == 'danger'
    # the same child path with no approved set still refuses by default (the pre-change behaviour)
    child = ENV['home'] + '/.config/google-chrome-for-testing-headless/scoped_dirX'
    assert guard.judge(f'rm -rf {child}', '/tmp', FIXTURE_ENV).code == 'default'
    assert guard.judge(f'rm -rf {child}', '/tmp', FIXTURE_ENV, approved={child}) is None


def test_a_mixed_command_consumes_nothing_and_takes_the_review_path(state, decisions_store):
    guard.set_mode('enforce')
    approved = config_child(decisions_store, 'chromium')
    unapproved = config_child(decisions_store, 'other-tool')
    record = approved_delete(decisions_store, approved)
    decision = check_decided(state, decisions_store, f'rm -rf {approved} {unapproved}')
    assert decision.deny and decision.record['outcome'] == 'refused'
    assert len(state['spawned']) == 1  # the ordinary reviewer path, not an admission
    live = decision_json(decisions_store, record.decision_id)
    assert live['targets'][0]['admitted_at'] is None
    assert receipts(decisions_store) == [] and consumed(decisions_store) == []


def test_a_shm_mtime_bump_never_breaks_an_approved_witness(state, decisions_store):
    guard.set_mode('enforce')
    target = config_child(decisions_store)
    database = target / 'Default' / 'Reporting and NEL'
    database.write_bytes(b'journal')
    shm = target / 'Default' / 'Reporting and NEL-shm'
    shm.write_bytes(b'')
    approved_delete(decisions_store, target)
    future = time.time() + 3600
    os.utime(shm, (future, future))  # a read-only SQLite open must not invalidate the witness
    decision = check_decided(state, decisions_store, f'rm -rf {target}')
    assert decision.record['outcome'] == 'allowed_by_decision' and state['spawned'] == []


def test_a_live_singleton_lock_refuses_without_a_reviewer(state, decisions_store):
    guard.set_mode('enforce')
    target = config_child(decisions_store)
    record = approved_delete(decisions_store, target)
    (target / 'SingletonLock').symlink_to(f'{socket.gethostname()}-{os.getpid()}')
    decision = check_decided(state, decisions_store, f'rm -rf {target}')
    assert decision.deny and decision.record['outcome'] == 'refused_decision_mismatch'
    assert str(os.getpid()) in decision.message and 'oc.sh backup unaccounted' in decision.message
    assert state['spawned'] == []
    assert decision_json(decisions_store, record.decision_id)['targets'][0]['admitted_at'] is None


def test_a_live_open_fd_refuses_without_a_reviewer(state, decisions_store):
    guard.set_mode('enforce')
    target = config_child(decisions_store)
    record = approved_delete(decisions_store, target)
    holder = target / 'Default' / 'Preferences'
    script = 'import sys, time; f = open(sys.argv[1], "rb"); print("ready", flush=True); time.sleep(120)'
    child = subprocess.Popen([sys.executable, '-c', script, str(holder)], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == 'ready'
        decision = check_decided(state, decisions_store, f'rm -rf {target}')
    finally:
        child.kill()
        child.wait()
    assert decision.deny and decision.record['outcome'] == 'refused_decision_mismatch'
    assert str(child.pid) in decision.message and 'oc.sh backup unaccounted' in decision.message
    assert state['spawned'] == []
    assert decision_json(decisions_store, record.decision_id)['targets'][0]['admitted_at'] is None


def test_shadow_would_allow_logs_and_never_stamps(state, decisions_store):
    guard.set_mode('shadow')
    target = config_child(decisions_store)
    record = approved_delete(decisions_store, target)
    decision = check_decided(state, decisions_store, f'rm -rf {target}')
    assert not decision.deny and decision.message is None
    assert decision.record['outcome'] == 'would_allow_by_decision'
    assert events(state)[-1]['event'] == 'would_allow_by_decision'
    assert decision_json(decisions_store, record.decision_id)['targets'][0]['admitted_at'] is None
    assert receipts(decisions_store) == [] and consumed(decisions_store) == []


def test_a_failed_or_killed_admitted_shell_delete_retries_cleanly(state, decisions_store):
    guard.set_mode('enforce')
    target = config_child(decisions_store)
    for name in ('a.txt', 'b.txt', 'c.txt'):
        (target / name).write_text(name, encoding='utf-8')
    record = approved_delete(decisions_store, target)
    first = check_decided(state, decisions_store, f'rm -rf {target}')
    assert first.record['outcome'] == 'allowed_by_decision'
    # the shell command failed or was killed: part of the tree is gone, the directory inode is the same
    (target / 'a.txt').unlink()
    (target / 'b.txt').unlink()
    second = check_decided(state, decisions_store, f'rm -rf {target}', session='cc-2')
    assert not second.deny and second.record['outcome'] == 'allowed_by_decision'  # D24: clean retry
    live = decision_json(decisions_store, record.decision_id)
    assert live is not None and live['state'] == 'active' and live['targets'][0]['consumed_at'] is None
    assert consumed(decisions_store) == []


def test_a_recreated_inode_reconciles_the_old_decision_and_refuses_the_new_object(state, decisions_store):
    guard.set_mode('enforce')
    target = config_child(decisions_store)
    record = approved_delete(decisions_store, target)
    assert check_decided(state, decisions_store, f'rm -rf {target}').record['outcome'] == 'allowed_by_decision'
    aside = target.with_name(target.name + '-old')
    os.replace(target, aside)  # the approved inode leaves the path (and stays allocated, so no inode reuse)
    target.mkdir()
    (target / 'fresh.txt').write_text('a different object', encoding='utf-8')
    decision = check_decided(state, decisions_store, f'rm -rf {target}', session='cc-2')
    assert decision.deny and decision.record['outcome'] == 'refused_decision_mismatch'
    assert state['spawned'] == []
    assert 'oc.sh backup unaccounted' in decision.message
    assert decision_json(decisions_store, record.decision_id) is None  # moved to consumed/
    assert record.decision_id + '.json' in consumed(decisions_store)


def test_the_reviewer_system_prompt_forbids_manual_delete_bounces_and_keeps_the_roots():
    system = reviewer.SYSTEM
    assert 'Never instruct the agent to ask Dan to delete files manually' in system
    assert 'ask Dan to confirm and delete them himself' in system  # quoted only as forbidden
    assert 'oc.sh backup unaccounted' in system
    assert 'oc.sh backup decide --action delete --apply' in system
    assert 'child folder INSIDE ~/.config' in system and '~/.config itself' in system
    assert 'may be ALLOWED' not in system  # the removed unapproved ~/.config-child ALLOW permission
    assert 'When in doubt, DENY' not in system  # the removed blanket rule
    assert 'folder directly in it' not in system  # the removed ~/.config blanket DENY
    assert 'decision store is the only one' in system


def test_the_reviewer_prompt_has_no_decision_store_io():
    import inspect
    source = inspect.getsource(reviewer.prompt)
    assert 'backup' not in source and 'decisions' not in source
    record = {'command': 'rm -rf x', 'cwd': '/tmp', 'refusal': {'form': 'rm -r', 'target': 'x', 'reason': 'r',
              'paths': ['/tmp/x']}, 'backend': 'claude', 'session': 'cc-1', 'context': {}}
    assert 'May this exact command run?' in reviewer.prompt(record)


def test_a_managed_refusal_never_consults_the_decision_store(state, monkeypatch):
    guard.set_mode('enforce')
    loaded = []
    monkeypatch.setattr(backup_decisions, 'load_active', lambda *a, **k: loaded.append(1))
    managed = guard.Refusal('rm -r', '~/.gemini/antigravity-cli/x', ['/home/daniel347x/.gemini/antigravity-cli/x'],
                            'a P4 MANAGED store', code='managed')
    monkeypatch.setattr(guard, 'judge', lambda *a, **k: managed)
    decision = check(state)
    assert decision.deny and decision.record['refusal']['code'] == 'managed'
    assert loaded == []


def test_step_zero_is_reserved_and_the_shared_store_refuses_managed_targets(decisions_store):
    assert guard.REFUSAL_CODES == ('managed', 'unresolved', 'danger', 'default', 'guard_error')
    assert guard.Refusal('x', 'y', None, 'z', code='managed').code == 'managed'
    assert guard.Refusal('x', 'y', None, 'z').record()['code'] == 'default'
    managed = decisions_store['home'] / '.gemini' / 'antigravity-cli' / 'conversations'
    managed.mkdir(parents=True)
    with pytest.raises(backup_decisions.GuardError):
        approved_delete(decisions_store, managed)  # step 0 absent here, but no decision can approve it


def test_the_approved_delete_verb_matches_zero_prefilter_tokens():
    command = ('bash scripts/oc.sh backup decide --action delete --apply '
               '/home/daniel347x/.config/google-chrome-for-testing-headless/scoped_dirX')
    assert guard.PREFILTER.search(command) is None


def test_the_plugin_prefilter_is_still_character_for_character():
    text = (SCRIPTS.parent / 'plugins/delete-guard.ts').read_text(encoding='utf-8')
    match = re.search(r'^export const PREFILTER = /(.*)/i$', text, re.MULTILINE)
    assert match is not None and match.group(1) == guard.PREFILTER.pattern


def test_cli_status_reports_allowed_by_decision_and_the_active_count(state, decisions_store):
    guard.set_mode('enforce')
    target = config_child(decisions_store)
    approved_delete(decisions_store, target)
    check_decided(state, decisions_store, f'rm -rf {target}')
    out = cli(state, 'status', extra_env={backup_decisions.DECISIONS_DIR_ENV: str(decisions_store['decisions'])})
    assert 'allowed by decision 1' in out.stdout
    assert 'active delete decisions: 1' in out.stdout


def test_bridge_judge_only_forwards_approved(state):
    child = ENV['home'] + '/.config/chromium'
    request = {'command': f'rm -rf {child}', 'cwd': '/tmp', 'judge_only': True, 'approved': [child],
               'environment': {'home': ENV['home'], 'repos': ENV['repos_root']}}
    passed = cli(state, 'bridge', stdin=json.dumps(request))
    assert json.loads(passed.stdout)['refuse'] is False
    denied = cli(state, 'bridge', stdin=json.dumps({**request, 'approved': None}))
    assert json.loads(denied.stdout)['refuse'] is True


def test_cmd_check_with_decisions_runs_the_full_admission_path(state, decisions_store, monkeypatch, capsys):
    import oc_delete_guard as cli_module
    guard.set_mode('enforce')
    monkeypatch.setenv('HOME', str(decisions_store['home']))
    monkeypatch.setattr(guard, 'spawn_review', lambda rid: None)
    target = config_child(decisions_store)
    record = approved_delete(decisions_store, target)
    code = cli_module.main(['check', '--with-decisions', '--cwd', '/tmp', 'rm -rf', str(target)])
    answer = json.loads(capsys.readouterr().out)
    assert code == 0 and answer['deny'] is False
    assert answer['outcome'] == 'allowed_by_decision' and answer['decisions'] == [record.decision_id]
    unapproved = config_child(decisions_store, 'other-tool')
    code = cli_module.main(['check', '--with-decisions', '--cwd', '/tmp', 'rm -rf', str(unapproved)])
    answer = json.loads(capsys.readouterr().out)
    assert code == 1 and answer['deny'] is True and answer['outcome'] == 'refused'
