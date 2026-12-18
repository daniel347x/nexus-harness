"""The delete guard (docs/delete-guard.md): shared vectors, static fail-closed config/delete-guard.json,
I-15 Room.session_chain lineage, Unit 8 backup.decisions admission seam with zero swallow, dual Claude-host /
bridge call signatures, and Desk routing (`oc.sh ask "role:desk"`).

Command texts are only ever judged, never run; every decision-store and Room test uses tmp_path.
"""
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time

import pytest

from backup import catalog as backup_catalog
from backup import decisions as backup_decisions
from claude_headless import delete_guard as guard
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
    if 'code' in vector:
        assert refusal is not None and refusal.code == vector['code'], vector['why']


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
def cfg(tmp_path, monkeypatch):
    from engine.operations import ensure as operations_ensure, set_delete_guard_mode
    from engine.state import schema as state_schema
    from engine.store import Store

    config = tmp_path / 'delete-guard.json'
    config.write_text((SCRIPTS.parent / 'config/delete-guard.json').read_text(encoding='utf-8'), encoding='utf-8')
    monkeypatch.setattr(guard, 'CONFIG_PATH', config)

    engine_dir = tmp_path / 'engine'
    engine_dir.mkdir(parents=True, exist_ok=True)
    db_path = engine_dir / 'engine.sqlite3'
    monkeypatch.setenv('OC_ENGINE_DIR', str(engine_dir))
    version = {'v': 0}

    store = Store.open(db_path, create=True)
    try:
        state_schema.ensure(store)
        operations_ensure(store)
        with store.write('state') as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, seat, holds_seat, covered_seq, close_on_done) "
                "VALUES ('mgr-test', 'opencode', 'manager', 'role:primary', 1, 0, 0)"
            )
        set_delete_guard_mode(store, mode='enforce', expected_version=0, caller='mgr-test', env={}, now=100.0)
        version['v'] = 1
    finally:
        store.close()

    def configure(**values):
        remaining = dict(values)
        if 'mode' in remaining:
            new_mode = remaining.pop('mode')
            s = Store.open(db_path)
            try:
                row = set_delete_guard_mode(s, mode=new_mode, expected_version=version['v'], caller='mgr-test', env={}, now=101.0)
                version['v'] = row['version']
            finally:
                s.close()
        if remaining:
            config.write_text(json.dumps({**json.loads(config.read_text(encoding='utf-8')), **remaining}), encoding='utf-8')

    return {'path': config, 'db_path': db_path, 'configure': configure}


def check(command=HOME_DELETE, cwd='/tmp', session='cc-1', **kwargs):
    return guard.check(command, cwd, session=session, backend='claude', env=FIXTURE_ENV, **kwargs)


def test_static_config_enforces_and_off_passes_without_sidecar(cfg):
    assert guard.read_mode() == ('enforce', None)
    decision = check()
    assert decision.deny and decision.record['outcome'] == 'refused'
    assert 'Refused by the delete guard: `rm -r ${HOME}`' in decision.message
    assert 'your home folder' in decision.message and 'Nothing in this command ran.' in decision.message
    assert 'oc.sh ask "role:desk"' in decision.message
    assert 'delete_guard wait' not in decision.message

    cfg['configure'](mode='off')
    assert guard.read_mode() == ('off', None)
    assert check() is None


def test_unreadable_or_invalid_config_fails_closed_to_deny(cfg, tmp_path):
    missing = tmp_path / 'missing.json'
    with pytest.raises(OSError):
        guard._load_path_declarations(missing)
    decision = check(config_path=missing)
    assert decision.deny and decision.record['outcome'] == 'guard_config_error'
    assert 'config/delete-guard.json' in decision.message

    cfg['path'].write_text('{broken json', encoding='utf-8')
    decision = check()
    assert decision.deny and decision.record['outcome'] == 'guard_config_error'

    # Invalid/missing N-3 mode row falls back to fail-closed enforce stating 'not known'.
    assert guard.read_mode(mode_reader=lambda: {'ok': True, 'data': {'mode': 'unknown'}})[0] == 'enforce'
    assert 'not known' in guard.read_mode(mode_reader=lambda: {'ok': False, 'code': 'not_found', 'message': 'absent'})[1]
    cfg['path'].write_text((SCRIPTS.parent / 'config/delete-guard.json').read_text(encoding='utf-8'), encoding='utf-8')
    decision = check(mode_reader=lambda: {'ok': False, 'code': 'not_found', 'message': 'absent'})
    assert decision.deny and decision.record['mode_status'] == 'not known'
    assert 'delete_guard_mode is not known' in decision.message


def test_shadow_logs_and_never_denies(cfg, caplog):
    cfg['configure'](mode='shadow')
    with caplog.at_level('WARNING'):
        decision = check()
    assert not decision.deny and decision.message is None and decision.record['outcome'] == 'would_refuse'
    assert any('delete_guard [shadow]' in rec.message for rec in caplog.records)


def test_a_command_without_a_delete_token_is_never_parsed(cfg, monkeypatch):
    monkeypatch.setattr(shell, 'analyze', lambda *a, **k: 1 / 0)
    assert check('git status && ls') is None


def test_a_parser_crash_on_a_delete_is_refused_fail_closed(cfg, monkeypatch):
    monkeypatch.setattr(shell, 'analyze', lambda *a, **k: 1 / 0)
    decision = check()
    assert decision.deny and decision.record['refusal']['kind'] == 'guard_error'
    assert 'could not read this command (ZeroDivisionError)' in decision.message
    assert 'oc.sh ask "role:desk"' in decision.message


def test_dual_call_signature_supports_claude_host_dict_and_session_id(cfg):
    """host.py:963, :997 calls check(tool_input_dict, cwd, session_id=...) without backend=."""
    denied = guard.check({'command': HOME_DELETE}, '/tmp', session_id='cc-host-1', env=FIXTURE_ENV)
    assert denied is not None and denied.deny
    assert denied.record['session'] == 'cc-host-1' and denied.record['backend'] == 'claude'
    assert guard.check({'command': 'rm -rf /tmp/ok'}, '/tmp', session_id='cc-host-1', env=FIXTURE_ENV) is None
    assert guard.check({'not_command': 'x'}, '/tmp', session_id='cc-host-1', env=FIXTURE_ENV) is None


def test_i15_session_chain_no_row_still_judges_path_rules_and_unknown_coverage_fails_closed(cfg):
    # 1. Rowed session still judged by path rules.
    rowed = check(
        HOME_DELETE,
        chain=['ses_helper', 'ses_leg'],
        session_chain_reader=lambda c: {'ok': True, 'data': {'found': True, 'id': 'ses_leg', 'role': 'worker', 'program': '[ap:T9Z3NQ]', 'parent': None, 'socket': '[ap:S1]'}},
    )
    assert rowed.deny and rowed.record['lineage']['coverage'] == 'rowed'
    assert rowed.record['lineage']['id'] == 'ses_leg'

    # 2. no_row (found: False) is NEVER "allowed" — path rules still refuse dangerous deletes and allow /tmp.
    no_row_deny = check(
        HOME_DELETE,
        chain=['ses_unrowed'],
        session_chain_reader=lambda c: {'ok': True, 'data': {'found': False}},
    )
    assert no_row_deny.deny and no_row_deny.record['lineage']['coverage'] == 'no_row'
    assert check(
        'rm -rf /tmp/ok',
        chain=['ses_unrowed'],
        session_chain_reader=lambda c: {'ok': True, 'data': {'found': False}},
    ) is None

    # 3. unknown_coverage and not_known fail closed in enforce mode and do not deny in shadow mode.
    for code in ('unknown_coverage', 'not_known'):
        err = check(
            'rm -rf /tmp/ok',
            chain=['ses_1'],
            session_chain_reader=lambda c, code=code: {'ok': False, 'code': code, 'message': 'engine DB unreadable'},
        )
        assert err.deny and err.record['outcome'] == 'refused_unknown_coverage' and err.record['code'] == code
        assert code in err.message

    cfg['configure'](mode='shadow')
    shadow_err = check(
        'rm -rf /tmp/ok',
        chain=['ses_1'],
        session_chain_reader=lambda c: {'ok': False, 'code': 'unknown_coverage', 'message': 'engine DB unreadable'},
    )
    assert not shadow_err.deny and shadow_err.record['outcome'] == 'would_refuse_unknown_coverage'


def test_mask_hides_tokens_and_keeps_paths():
    text = guard.mask('curl -H "Authorization: Bearer abcdefghijklmnopqrstuv" "x?token=1234567890" sk-ant-abcdefghijklmnop /mnt/e/a')
    assert 'abcdefghijklmnopqrstuv' not in text and '1234567890' not in text and 'sk-ant' not in text
    assert text.endswith('/mnt/e/a')


# ---------------------------------------------------------------- the approved-decision seam (Unit 8 backup.decisions)

@pytest.fixture
def decisions_store(tmp_path, monkeypatch):
    """An isolated fake home plus the shared decision store, for the step-4 admission seam."""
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
    return {'home': home, 'decisions': tmp_path / 'decisions', 'cat': catalog, 'tmp': tmp_path,
            'env': guard.Env(home=str(home), repos=ENV['repos_root'])}


def config_child(store, name='google-chrome-for-testing-headless/scoped_dirzYRfAB'):
    target = store['home'] / '.config' / name
    (target / 'Default').mkdir(parents=True, exist_ok=True)
    (target / 'Default' / 'Preferences').write_text('{}', encoding='utf-8')
    return target


def approved_delete(store, target, reason='U5 approved-decision seam test'):
    request = backup_decisions.DecisionRequest('delete', [str(target)], 'dan', '[ap:OJIWMN]', reason)
    return backup_decisions.create_decision(request, store['cat'], store['decisions'])


def check_decided(store, command, cwd='/tmp', session='cc-1'):
    return guard.check(command, cwd, session=session, backend='claude', env=store['env'],
                       decisions_dir=store['decisions'])


def decision_json(store, decision_id, folder='active'):
    path = store['decisions'] / folder / f'{decision_id}.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else None


def receipts(store):
    folder = store['decisions'] / 'receipts'
    return sorted(p.name for p in folder.glob('*.json')) if folder.is_dir() else []


def consumed(store):
    folder = store['decisions'] / 'consumed'
    return sorted(p.name for p in folder.glob('*.json')) if folder.is_dir() else []


def test_an_approved_child_of_config_passes_enforce(cfg, decisions_store):
    target = config_child(decisions_store)
    record = approved_delete(decisions_store, target)
    decision = check_decided(decisions_store, f'rm -rf {target}')
    assert not decision.deny and decision.message is None
    assert decision.record['outcome'] == 'allowed_by_decision'
    assert decision.record['decisions'] == [record.decision_id]
    live = decision_json(decisions_store, record.decision_id)
    assert live['state'] == 'active' and live['targets'][0]['consumed_at'] is None
    assert live['targets'][0]['admitted_at']
    assert receipts(decisions_store) and consumed(decisions_store) == []


def test_danger_roots_are_never_lifted_by_approved():
    for path in (ENV['home'] + '/.config', ENV['home'], '/'):
        refusal = guard.judge(f'rm -rf {path}', '/tmp', FIXTURE_ENV, approved={path})
        assert refusal is not None and refusal.code == 'danger', path
        assert refusal.record()['code'] == 'danger'
    child = ENV['home'] + '/.config/google-chrome-for-testing-headless/scoped_dirX'
    assert guard.judge(f'rm -rf {child}', '/tmp', FIXTURE_ENV).code == 'default'
    assert guard.judge(f'rm -rf {child}', '/tmp', FIXTURE_ENV, approved={child}) is None


def test_a_mixed_command_consumes_nothing_and_refuses_to_desk(cfg, decisions_store):
    approved = config_child(decisions_store, 'chromium')
    unapproved = config_child(decisions_store, 'other-tool')
    record = approved_delete(decisions_store, approved)
    decision = check_decided(decisions_store, f'rm -rf {approved} {unapproved}')
    assert decision.deny and decision.record['outcome'] == 'refused'
    assert 'oc.sh ask "role:desk"' in decision.message
    live = decision_json(decisions_store, record.decision_id)
    assert live['targets'][0]['admitted_at'] is None
    assert receipts(decisions_store) == [] and consumed(decisions_store) == []


def test_a_shm_mtime_bump_never_breaks_an_approved_witness(cfg, decisions_store):
    target = config_child(decisions_store)
    database = target / 'Default' / 'Reporting and NEL'
    database.write_bytes(b'journal')
    shm = target / 'Default' / 'Reporting and NEL-shm'
    shm.write_bytes(b'')
    approved_delete(decisions_store, target)
    future = time.time() + 3600
    os.utime(shm, (future, future))
    decision = check_decided(decisions_store, f'rm -rf {target}')
    assert decision.record['outcome'] == 'allowed_by_decision'


def test_a_live_singleton_lock_refuses(cfg, decisions_store):
    target = config_child(decisions_store)
    record = approved_delete(decisions_store, target)
    (target / 'SingletonLock').symlink_to(f'{socket.gethostname()}-{os.getpid()}')
    decision = check_decided(decisions_store, f'rm -rf {target}')
    assert decision.deny and decision.record['outcome'] == 'refused_decision_mismatch'
    assert str(os.getpid()) in decision.message and 'oc.sh backup unaccounted' in decision.message
    assert decision_json(decisions_store, record.decision_id)['targets'][0]['admitted_at'] is None


def test_a_live_open_fd_refuses(cfg, decisions_store):
    target = config_child(decisions_store)
    record = approved_delete(decisions_store, target)
    holder = target / 'Default' / 'Preferences'
    script = 'import sys, time; f = open(sys.argv[1], "rb"); print("ready", flush=True); time.sleep(120)'
    child = subprocess.Popen([sys.executable, '-c', script, str(holder)], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == 'ready'
        decision = check_decided(decisions_store, f'rm -rf {target}')
    finally:
        child.kill()
        child.wait()
    assert decision.deny and decision.record['outcome'] == 'refused_decision_mismatch'
    assert str(child.pid) in decision.message and 'oc.sh backup unaccounted' in decision.message
    assert decision_json(decisions_store, record.decision_id)['targets'][0]['admitted_at'] is None


def test_shadow_would_allow_logs_and_never_stamps(cfg, decisions_store):
    cfg['configure'](mode='shadow')
    target = config_child(decisions_store)
    record = approved_delete(decisions_store, target)
    decision = check_decided(decisions_store, f'rm -rf {target}')
    assert not decision.deny and decision.message is None
    assert decision.record['outcome'] == 'would_allow_by_decision'
    assert decision_json(decisions_store, record.decision_id)['targets'][0]['admitted_at'] is None
    assert receipts(decisions_store) == [] and consumed(decisions_store) == []


def test_a_failed_or_killed_admitted_shell_delete_retries_cleanly(cfg, decisions_store):
    target = config_child(decisions_store)
    for name in ('a.txt', 'b.txt', 'c.txt'):
        (target / name).write_text(name, encoding='utf-8')
    record = approved_delete(decisions_store, target)
    first = check_decided(decisions_store, f'rm -rf {target}')
    assert first.record['outcome'] == 'allowed_by_decision'
    (target / 'a.txt').unlink()
    (target / 'b.txt').unlink()
    second = check_decided(decisions_store, f'rm -rf {target}', session='cc-2')
    assert not second.deny and second.record['outcome'] == 'allowed_by_decision'
    live = decision_json(decisions_store, record.decision_id)
    assert live is not None and live['state'] == 'active' and live['targets'][0]['consumed_at'] is None
    assert consumed(decisions_store) == []


def test_a_recreated_inode_reconciles_the_old_decision_and_refuses_the_new_object(cfg, decisions_store):
    target = config_child(decisions_store)
    record = approved_delete(decisions_store, target)
    assert check_decided(decisions_store, f'rm -rf {target}').record['outcome'] == 'allowed_by_decision'
    aside = target.with_name(target.name + '-old')
    os.replace(target, aside)
    target.mkdir()
    (target / 'fresh.txt').write_text('a different object', encoding='utf-8')
    decision = check_decided(decisions_store, f'rm -rf {target}', session='cc-2')
    assert decision.deny and decision.record['outcome'] == 'refused_decision_mismatch'
    assert 'oc.sh backup unaccounted' in decision.message
    assert decision_json(decisions_store, record.decision_id) is None
    assert record.decision_id + '.json' in consumed(decisions_store)


def test_broken_or_corrupt_backup_decisions_store_fails_closed_naming_error(cfg, decisions_store, monkeypatch):
    """Zero swallow on backup.decisions errors: broken store returns explicit fail-closed DENY naming the error."""
    target = config_child(decisions_store)
    # 1. Corrupt active decision file reported by load_active().corrupt_files.
    active_dir = decisions_store['decisions'] / 'active'
    active_dir.mkdir(exist_ok=True)
    (active_dir / 'corrupt.json').write_text('{bad json', encoding='utf-8')
    decision = check_decided(decisions_store, f'rm -rf {target}')
    assert decision.deny and decision.record['outcome'] == 'guard_decision_error'
    assert 'corrupt.json' in decision.message
    (active_dir / 'corrupt.json').unlink()

    # 2. Exception raised by load_active() is NOT swallowed into ordinary refusal.
    def boom(*_a, **_k):
        raise PermissionError('decisions dir unreadable')

    monkeypatch.setattr(backup_decisions, 'load_active', boom)
    decision2 = check_decided(decisions_store, f'rm -rf {target}')
    assert decision2.deny and decision2.record['outcome'] == 'guard_decision_error'
    assert 'PermissionError' in decision2.message and 'decisions dir unreadable' in decision2.message


def test_a_managed_refusal_never_consults_the_decision_store(cfg, monkeypatch):
    loaded = []
    monkeypatch.setattr(backup_decisions, 'load_active', lambda *a, **k: loaded.append(1))
    managed = guard.Refusal('rm -r', '~/.gemini/antigravity-cli/x', ['/home/daniel347x/.gemini/antigravity-cli/x'],
                            'a P4 MANAGED store', code='managed')
    monkeypatch.setattr(guard, 'judge', lambda *a, **k: managed)
    decision = check()
    assert decision.deny and decision.record['refusal']['code'] == 'managed'
    assert loaded == []


def test_step_zero_is_reserved_and_the_shared_store_refuses_managed_targets(decisions_store):
    assert guard.REFUSAL_CODES == ('managed', 'unresolved', 'danger', 'default', 'guard_error')
    assert guard.Refusal('x', 'y', None, 'z', code='managed').code == 'managed'
    assert guard.Refusal('x', 'y', None, 'z').record()['code'] == 'default'
    managed = decisions_store['home'] / '.gemini' / 'antigravity-cli' / 'conversations'
    managed.mkdir(parents=True)
    with pytest.raises(backup_decisions.GuardError):
        approved_delete(decisions_store, managed)


def test_the_approved_delete_verb_matches_zero_prefilter_tokens():
    command = ('bash scripts/oc.sh backup decide --action delete --apply '
               '/home/daniel347x/.config/google-chrome-for-testing-headless/scoped_dirX')
    assert guard.PREFILTER.search(command) is None


def test_the_plugin_prefilter_is_still_character_for_character():
    text = (SCRIPTS.parent / 'plugins/delete-guard.ts').read_text(encoding='utf-8')
    match = re.search(r'^export const PREFILTER = /(.*)/i$', text, re.MULTILINE)
    assert match is not None and match.group(1) == guard.PREFILTER.pattern


def test_judge_approved_set_admits_only_matching_default_path():
    child = ENV['home'] + '/.config/chromium'
    assert guard.judge(f'rm -rf {child}', '/tmp', FIXTURE_ENV, approved=[child]) is None
    refusal = guard.judge(f'rm -rf {child}', '/tmp', FIXTURE_ENV, approved=None)
    assert refusal is not None and refusal.code == 'default'


def test_full_admission_path_admits_approved_and_refuses_unapproved(cfg, decisions_store):
    target = config_child(decisions_store)
    record = approved_delete(decisions_store, target)
    admitted = check_decided(decisions_store, f'rm -rf {target}')
    assert admitted is not None and admitted.deny is False
    assert admitted.record['outcome'] == 'allowed_by_decision'
    assert admitted.record['decisions'] == [record.decision_id]

    unapproved = config_child(decisions_store, 'other-tool')
    refused = check_decided(decisions_store, f'rm -rf {unapproved}')
    assert refused is not None and refused.deny is True
    assert refused.record['outcome'] == 'refused'
    assert 'oc.sh ask "role:desk"' in refused.message


def test_managed_home_rel_refused_as_managed_exact_descendant_ancestor_and_globs(tmp_path):
    """managed_home_rel refuses exact roots, descendants, non-protected ancestors, and overlapping globs as code='managed'."""
    managed_commands = [
        # Exact roots
        ('rm -rf ~/.gemini/antigravity-cli', '/tmp'),
        ('rm -rf ~/.local/state/opencode-companion/claude-headless', '/tmp'),
        # Descendants (absolute and relative after cd)
        ('rm -rf ~/.gemini/antigravity-cli/brain/58fcfebb/scratch', '/tmp'),
        ('cd ~/.gemini/antigravity-cli/brain/58fcfebb && rm -rf scratch', '/tmp'),
        ('rm -rf ~/.local/state/opencode-companion/claude-headless/run-1', '/tmp'),
        # Non-protected ancestors containing a managed root
        ('rm -rf ~/.gemini', '/tmp'),
        ('rm -rf ~/.local/state', '/tmp'),
        ('rm -rf ~/.local/state/opencode-companion', '/tmp'),
        # Overlapping globs (descendant, direct wildcard, prefix, ancestor prefix, pass-through)
        ('rm -rf ~/.gemini/antigravity-cli/brain/*/scratch', '/tmp'),
        ('rm -rf ~/.gemini/*', '/tmp'),
        ('rm -rf ~/.gemini/anti*', '/tmp'),
        ('rm -rf ~/.local/st*', '/tmp'),
        ('rm -rf ~/.gemini/*/brain/foo', '/tmp'),
    ]
    for command, cwd in managed_commands:
        refusal = guard.judge(command, cwd, FIXTURE_ENV)
        assert refusal is not None and refusal.code == 'managed', (command, refusal)
        assert 'overlaps History-managed store' in refusal.reason, (command, refusal.reason)

    # Non-matching siblings stay default (zero false prefix match).
    for command in (
        'rm -rf ~/.gemini/antigravity-cli-other',
        'rm -rf ~/.gemini/other*',
        'rm -rf ~/.local/state/opencode-companion/backup',
    ):
        refusal = guard.judge(command, '/tmp', FIXTURE_ENV)
        assert refusal is not None and refusal.code == 'default', (command, refusal)

    # Protected roots and ancestors stay code='danger' (danger_hit precedes managed_hit).
    for command in (
        'rm -rf /',
        'rm -rf "$HOME"',
        'rm -rf ~/.local',
        'rm -rf ~/*',
        'rm -rf /*',
    ):
        refusal = guard.judge(command, '/tmp', FIXTURE_ENV)
        assert refusal is not None and refusal.code == 'danger', (command, refusal)

    # approved, same-command mktemp, and git worktree remove never lift managed.
    managed_child = ENV['home'] + '/.gemini/antigravity-cli/brain/58fcfebb/scratch'
    ref_approved = guard.judge(f'rm -rf {managed_child}', '/tmp', FIXTURE_ENV, approved={managed_child})
    assert ref_approved is not None and ref_approved.code == 'managed'

    ref_mktemp = guard.judge('D=$(mktemp -d "$HOME/.gemini/antigravity-cli/tmp.XXXXXX"); rm -rf "$D"', '/tmp', FIXTURE_ENV)
    assert ref_mktemp is not None and ref_mktemp.code == 'managed'

    ref_mktemp_p = guard.judge('D=$(mktemp -d -p "$HOME/.gemini/antigravity-cli"); rm -rf "$D"', '/tmp', FIXTURE_ENV)
    assert ref_mktemp_p is not None and ref_mktemp_p.code == 'managed'

    ref_wt = guard.judge('git worktree remove ~/.gemini/antigravity-cli/wt-1', '/tmp', FIXTURE_ENV)
    assert ref_wt is not None and ref_wt.code == 'managed'

    # Custom config_path drives managed_hit with zero hardcoded fallback list.
    base_cfg = json.loads((SCRIPTS.parent / 'config/delete-guard.json').read_text(encoding='utf-8'))
    custom_cfg = tmp_path / 'custom-delete-guard.json'
    custom_cfg.write_text(json.dumps({**base_cfg, 'managed_home_rel': ['.custom-managed']}), encoding='utf-8')
    ref_custom = guard.judge('rm -rf ~/.custom-managed/sub', '/tmp', FIXTURE_ENV, config_path=custom_cfg)
    assert ref_custom is not None and ref_custom.code == 'managed'
    ref_old = guard.judge('rm -rf ~/.gemini/antigravity-cli/brain/58fcfebb/scratch', '/tmp', FIXTURE_ENV,
                          config_path=custom_cfg)
    assert ref_old is not None and ref_old.code == 'default'


def test_managed_refusal_message_skips_decisions_and_desk_notice(cfg, decisions_store, monkeypatch, caplog):
    """Managed refusal emits purge hint without backup decide/Desk, skips load_active on initial hit, and sends zero Desk notices."""
    load_calls = []
    orig_load_active = backup_decisions.load_active

    def spy_load_active(*args, **kwargs):
        load_calls.append((args, kwargs))
        return orig_load_active(*args, **kwargs)

    monkeypatch.setattr(backup_decisions, 'load_active', spy_load_active)

    notice_calls = []

    def spy_notice(**kw):
        notice_calls.append(kw)
        return {'sent': True, 'key': f"delete-guard:{kw['session']}:{kw['call_id']}"}

    home = decisions_store['home']
    managed_scratch = home / '.gemini' / 'antigravity-cli' / 'brain' / 'abc' / 'scratch'

    # 1. Initial managed refusal: zero load_active I/O, zero notice_sender calls, truthful purge guidance.
    dec_managed = guard.check(
        f'rm -rf {managed_scratch}',
        '/tmp',
        session='agy-1',
        backend='antigravity',
        env=decisions_store['env'],
        decisions_dir=decisions_store['decisions'],
        call_id='call_mgd_1',
        notice_sender=spy_notice,
    )
    assert dec_managed is not None and dec_managed.deny is True
    assert dec_managed.record['outcome'] == 'refused'
    assert dec_managed.record['refusal']['code'] == 'managed'
    assert 'oc.sh history purge --key K [--apply]' in dec_managed.message
    assert 'oc.sh backup decide' not in dec_managed.message
    assert 'oc.sh ask "role:desk"' not in dec_managed.message
    assert 'Nothing in this command ran.' in dec_managed.message
    assert 'Never rephrase a refused delete to get past the guard.' in dec_managed.message
    assert load_calls == []
    assert notice_calls == []
    assert 'notice' not in dec_managed.record

    # 2. danger and default refusals still invoke notice_sender.
    dec_danger = guard.check(
        'rm -rf "$HOME"',
        '/tmp',
        session='agy-1',
        backend='antigravity',
        env=decisions_store['env'],
        decisions_dir=decisions_store['decisions'],
        call_id='call_dng_1',
        notice_sender=spy_notice,
    )
    assert dec_danger is not None and dec_danger.deny is True
    assert dec_danger.record['refusal']['code'] == 'danger'
    assert len(notice_calls) == 1 and dec_danger.record['notice']['sent'] is True

    other_child = config_child(decisions_store, 'other-tool')
    dec_default = guard.check(
        f'rm -rf {other_child}',
        '/tmp',
        session='agy-1',
        backend='antigravity',
        env=decisions_store['env'],
        decisions_dir=decisions_store['decisions'],
        call_id='call_def_1',
        notice_sender=spy_notice,
    )
    assert dec_default is not None and dec_default.deny is True
    assert dec_default.record['refusal']['code'] == 'default'
    assert len(notice_calls) == 2 and dec_default.record['notice']['sent'] is True

    # 3. Mixed <approved-default> <managed>: denies as managed before witness/stamp/consume, with zero Desk notice.
    approved = config_child(decisions_store, 'approved-dir')
    record = approved_delete(decisions_store, approved)
    notice_calls.clear()
    load_calls.clear()
    dec_mixed = guard.check(
        f'rm -rf {approved} {managed_scratch}',
        '/tmp',
        session='agy-1',
        backend='antigravity',
        env=decisions_store['env'],
        decisions_dir=decisions_store['decisions'],
        call_id='call_mix_1',
        notice_sender=spy_notice,
    )
    assert dec_mixed is not None and dec_mixed.deny is True
    assert dec_mixed.record['outcome'] == 'refused'
    assert dec_mixed.record['refusal']['code'] == 'managed'
    assert 'oc.sh history purge --key K [--apply]' in dec_mixed.message
    assert 'oc.sh backup decide' not in dec_mixed.message
    assert 'oc.sh ask "role:desk"' not in dec_mixed.message
    assert notice_calls == []
    assert 'notice' not in dec_mixed.record
    live = decision_json(decisions_store, record.decision_id)
    assert live['targets'][0]['admitted_at'] is None
    assert receipts(decisions_store) == [] and consumed(decisions_store) == []

    # Mixed <managed-first> <approved-second> skips load_active completely.
    load_calls.clear()
    dec_mixed_first = guard.check(
        f'rm -rf {managed_scratch} {approved}',
        '/tmp',
        session='agy-1',
        backend='antigravity',
        env=decisions_store['env'],
        decisions_dir=decisions_store['decisions'],
        call_id='call_mix_2',
        notice_sender=spy_notice,
    )
    assert dec_mixed_first is not None and dec_mixed_first.deny is True
    assert dec_mixed_first.record['refusal']['code'] == 'managed'
    assert load_calls == []
    assert notice_calls == []

    # 4. Shadow mode logs would_refuse with code='managed' and zero Desk notices.
    cfg['configure'](mode='shadow')
    load_calls.clear()
    notice_calls.clear()
    with caplog.at_level('WARNING'):
        dec_shadow = guard.check(
            f'rm -rf {managed_scratch}',
            '/tmp',
            session='agy-1',
            backend='antigravity',
            env=decisions_store['env'],
            decisions_dir=decisions_store['decisions'],
            call_id='call_shd_1',
            notice_sender=spy_notice,
        )
    assert dec_shadow is not None and dec_shadow.deny is False and dec_shadow.message is None
    assert dec_shadow.record['outcome'] == 'would_refuse'
    assert dec_shadow.record['refusal']['code'] == 'managed'
    assert load_calls == []
    assert notice_calls == []
    assert 'notice' not in dec_shadow.record
    assert any('managed' in rec.message for rec in caplog.records)


def test_mktemp_unquoted_tilde_managed_parent_cleanup_refused():
    """WorkOrder [ap:2L1AI4] F1: unquoted tilde in a mktemp template expands via expand_word so dirname parent cleanup refuses as managed."""
    env = guard.Env(home='/home/audit-user', repos='/audit/repos')
    command = (
        'D=$(mktemp -d ~/.gemini/antigravity-cli/brain/audit/scratch/tmp.XXXXXX)\n'
        'P=$(dirname "$D")\n'
        'rm -rf "$P"'
    )
    sh = shell.analyze(command, '/tmp', home=env.home)
    assert sh.findings[-1]['targets'][0][1][0].text == '/home/audit-user/.gemini/antigravity-cli/brain/audit/scratch'

    refusal = guard.judge(command, '/tmp', env)
    assert refusal is not None and refusal.code == 'managed'
    assert refusal.paths == ['/home/audit-user/.gemini/antigravity-cli/brain/audit/scratch']
    assert 'overlaps History-managed store /home/audit-user/.gemini/antigravity-cli' in refusal.reason

    notice_calls = []
    decision = guard.check(
        command,
        '/tmp',
        env=env,
        session='audit-session',
        call_id='audit-tilde-parent',
        mode_reader=lambda: {'ok': True, 'data': {'mode': 'enforce'}},
        notice_sender=lambda **kw: notice_calls.append(kw) or {'sent': True},
    )
    assert decision is not None and decision.deny is True
    assert decision.record['outcome'] == 'refused'
    assert decision.record['refusal']['code'] == 'managed'
    assert 'oc.sh history purge --key K [--apply]' in decision.message
    assert 'oc.sh backup decide' not in decision.message
    assert 'oc.sh ask "role:desk"' not in decision.message
    assert 'notice' not in decision.record
    assert notice_calls == []

    # Non-protected managed ancestor via dirname (~/.gemini/tmp.XXXXXX -> ~/.gemini) also refuses as managed.
    ancestor_cmd = 'D=$(mktemp -d ~/.gemini/tmp.XXXXXX); P=$(dirname "$D"); rm -rf "$P"'
    anc_ref = guard.judge(ancestor_cmd, '/tmp', env)
    assert anc_ref is not None and anc_ref.code == 'managed'
    assert anc_ref.paths == ['/home/audit-user/.gemini']


def test_mktemp_unquoted_tilde_direct_managed_cleanup_refused():
    """Direct rm -rf of an unquoted-tilde managed mktemp directory refuses as managed with purge guidance and zero Desk notice."""
    env = guard.Env(home='/home/audit-user', repos='/audit/repos')
    for template in (
        '~/.gemini/antigravity-cli/brain/audit/scratch/tmp.XXXXXX',
        '~/.gemini/antigravity-cli/tmp.XXXXXX',
        '~/.local/state/opencode-companion/claude-headless/tmp.XXXXXX',
    ):
        command = f'D=$(mktemp -d {template}); rm -rf "$D"'
        sh = shell.analyze(command, '/tmp', home=env.home)
        target = sh.findings[-1]['targets'][0][1][0].text
        assert target.startswith('/home/audit-user/'), (template, target)
        refusal = guard.judge(command, '/tmp', env)
        assert refusal is not None and refusal.code == 'managed', (template, refusal)

    direct_cmd = 'D=$(mktemp -d ~/.gemini/antigravity-cli/brain/audit/scratch/tmp.XXXXXX); rm -rf "$D"'
    notice_calls = []
    decision = guard.check(
        direct_cmd,
        '/tmp',
        env=env,
        session='audit-session',
        call_id='audit-tilde-direct',
        mode_reader=lambda: {'ok': True, 'data': {'mode': 'enforce'}},
        notice_sender=lambda **kw: notice_calls.append(kw) or {'sent': True},
    )
    assert decision is not None and decision.deny is True
    assert decision.record['refusal']['code'] == 'managed'
    assert 'oc.sh history purge --key K [--apply]' in decision.message
    assert 'oc.sh backup decide' not in decision.message
    assert 'oc.sh ask "role:desk"' not in decision.message
    assert notice_calls == []


def test_mktemp_unquoted_tilde_parent_does_not_inherit_mktemp_allowance():
    """Unquoted tilde mktemp preserves non-managed scratch cleanup, parent non-inheritance, danger precedence, ~user, and shadow mode."""
    env = guard.Env(home='/home/audit-user', repos='/audit/repos')

    # 1. Ordinary non-managed same-command mktemp cleanup stays allowed at the expanded home path.
    direct_non_managed = 'D=$(mktemp -d ~/non-managed/tmp.XXXXXX); rm -rf "$D"'
    sh_direct = shell.analyze(direct_non_managed, '/tmp', home=env.home)
    assert sh_direct.findings[-1]['targets'][0][1][0].text.startswith('/home/audit-user/non-managed/')
    assert guard.judge(direct_non_managed, '/tmp', env) is None

    # 2. Parent dirname must NOT inherit permission from child's mktemp allowance.
    parent_non_managed = 'D=$(mktemp -d ~/non-managed/tmp.XXXXXX); P=$(dirname "$D"); rm -rf "$P"'
    ref_parent = guard.judge(parent_non_managed, '/tmp', env)
    assert ref_parent is not None and ref_parent.code == 'default'
    assert ref_parent.paths == ['/home/audit-user/non-managed']

    # Non-managed sibling of a managed root: child mktemp allowed, parent refused as default.
    assert guard.judge('D=$(mktemp -d ~/.gemini/antigravity-cli-other/tmp.XXXXXX); rm -rf "$D"', '/tmp', env) is None
    ref_sib_parent = guard.judge(
        'D=$(mktemp -d ~/.gemini/antigravity-cli-other/tmp.XXXXXX); P=$(dirname "$D"); rm -rf "$P"', '/tmp', env
    )
    assert ref_sib_parent is not None and ref_sib_parent.code == 'default'

    # Allowed non-managed parent under ~/.cache stays allowed.
    assert guard.judge('D=$(mktemp -d ~/.cache/work/tmp.XXXXXX); P=$(dirname "$D"); rm -rf "$P"', '/tmp', env) is None

    # 3. Danger-before-managed precedence and Desk notice preserved when parent resolves to $HOME.
    home_parent = 'D=$(mktemp -d ~/tmp.XXXXXX); P=$(dirname "$D"); rm -rf "$P"'
    notice_calls = []
    dec_danger = guard.check(
        home_parent,
        '/tmp',
        env=env,
        session='audit-session',
        call_id='audit-tilde-home-parent',
        mode_reader=lambda: {'ok': True, 'data': {'mode': 'enforce'}},
        notice_sender=lambda **kw: notice_calls.append(kw) or {'sent': True},
    )
    assert dec_danger is not None and dec_danger.deny is True
    assert dec_danger.record['refusal']['code'] == 'danger'
    assert dec_danger.record['refusal']['paths'] == ['/home/audit-user']
    assert len(notice_calls) == 1

    # 4. Explicit ~owner expands to home; ~otheruser stays fail-closed unresolved.
    owner_cmd = 'D=$(mktemp -d ~audit-user/.gemini/antigravity-cli/brain/audit/scratch/tmp.XXXXXX); P=$(dirname "$D"); rm -rf "$P"'
    ref_owner = guard.judge(owner_cmd, '/tmp', env)
    assert ref_owner is not None and ref_owner.code == 'managed'

    other_cmd = 'D=$(mktemp -d ~otheruser/.gemini/antigravity-cli/tmp.XXXXXX); rm -rf "$D"'
    ref_other = guard.judge(other_cmd, '/tmp', env)
    assert ref_other is not None and ref_other.code == 'unresolved'

    # 5. Shadow mode on unquoted-tilde managed parent logs would_refuse without denying or notifying Desk.
    shadow_notices = []
    managed_parent = 'D=$(mktemp -d ~/.gemini/antigravity-cli/brain/audit/scratch/tmp.XXXXXX); P=$(dirname "$D"); rm -rf "$P"'
    dec_shadow = guard.check(
        managed_parent,
        '/tmp',
        env=env,
        session='audit-session',
        call_id='audit-tilde-shadow',
        mode_reader=lambda: {'ok': True, 'data': {'mode': 'shadow'}},
        notice_sender=lambda **kw: shadow_notices.append(kw) or {'sent': True},
    )
    assert dec_shadow is not None and dec_shadow.deny is False and dec_shadow.message is None
    assert dec_shadow.record['outcome'] == 'would_refuse'
    assert dec_shadow.record['refusal']['code'] == 'managed'
    assert shadow_notices == []


def test_mktemp_tilde_preserves_quoted_literals_and_non_managed_controls():
    """Quoted literal tildes do not home-expand; normal mktemp, $HOME, and -p forms remain unchanged."""
    env = guard.Env(home='/home/audit-user', repos='/audit/repos')

    # 1. Quoted/escaped literal tildes remain cwd-relative (matching Bash), NOT home-expanded.
    for quoted_tpl in (
        "'~/.gemini/antigravity-cli/brain/audit/scratch/tmp.XXXXXX'",
        '"~/.gemini/antigravity-cli/brain/audit/scratch/tmp.XXXXXX"',
        r'\~/.gemini/antigravity-cli/brain/audit/scratch/tmp.XXXXXX',
    ):
        cmd = f'D=$(mktemp -d {quoted_tpl}); P=$(dirname "$D"); rm -rf "$P"'
        sh = shell.analyze(cmd, '/tmp', home=env.home)
        assert sh.findings[-1]['targets'][0][1][0].text == '/tmp/~/.gemini/antigravity-cli/brain/audit/scratch', quoted_tpl
        assert guard.judge(cmd, '/tmp', env) is None, quoted_tpl

    # Quoted literal tilde in a non-/tmp cwd: child mktemp allowed, parent refused as default (not managed).
    quoted_direct = "D=$(mktemp -d '~/.gemini/antigravity-cli/brain/audit/scratch/tmp.XXXXXX'); rm -rf \"$D\""
    assert guard.judge(quoted_direct, '/home/audit-user', env) is None
    quoted_parent = "D=$(mktemp -d '~/.gemini/antigravity-cli/brain/audit/scratch/tmp.XXXXXX'); P=$(dirname \"$D\"); rm -rf \"$P\""
    ref_q_parent = guard.judge(quoted_parent, '/home/audit-user', env)
    assert ref_q_parent is not None and ref_q_parent.code == 'default'
    assert ref_q_parent.paths == ['/home/audit-user/~/.gemini/antigravity-cli/brain/audit/scratch']

    # Quoted relative template with unknown cwd stays fail-closed unresolved.
    ref_q_unk = guard.judge(quoted_direct, None, env)
    assert ref_q_unk is not None and ref_q_unk.code == 'unresolved'

    # 2. Normal non-managed mktemp and /tmp parent cleanup remain allowed.
    assert guard.judge('D=$(mktemp -d); rm -rf "$D"', '/tmp', env) is None
    assert guard.judge('D=$(mktemp -d /tmp/work/tmp.XXXXXX); P=$(dirname "$D"); rm -rf "$P"', '/tmp', env) is None

    # 3. Existing $HOME and -p / -dp managed forms remain refused as managed (both direct and parent).
    for cmd in (
        'D=$(mktemp -d "$HOME/.gemini/antigravity-cli/brain/audit/scratch/tmp.XXXXXX"); P=$(dirname "$D"); rm -rf "$P"',
        'D=$(mktemp -d "$HOME/.gemini/antigravity-cli/tmp.XXXXXX"); rm -rf "$D"',
        'D=$(mktemp -d -p ~/.gemini/antigravity-cli/brain/audit/scratch); P=$(dirname "$D"); rm -rf "$P"',
        'D=$(mktemp -d -p ~/.gemini/antigravity-cli); rm -rf "$D"',
        'D=$(mktemp -dp ~/.gemini/antigravity-cli); rm -rf "$D"',
        'D=$(mktemp -d -p "$HOME/.gemini/antigravity-cli"); rm -rf "$D"',
    ):
        ref = guard.judge(cmd, '/tmp', env)
        assert ref is not None and ref.code == 'managed', (cmd, ref)
