"""A session History has trimmed (its live copy deleted, its text in 📦 History): resume, --check-only included, and fork
exit 3, the documented "start a fresh seat" signal, with one refusal line, before anything is read further or sent;
`socket` names it trimmed. Synthetic: no host, OpenCode server or History database is touched."""
import sqlite3
from types import SimpleNamespace

import pytest

import oc_history
import oc_seat as S

EID = 'cc-11111111-2222-4333-8444-555555555555'
AT = 1790858096789   # 2026-10-01
TOMB = {'execution_id': EID, 'state': 'exited', 'owner': 'gone', 'role': 'worker', 'socket': '[ap:LEG1]',
        'archived': {'at': AT, 'key': 'claude:' + EID, 'by': 'forget'}}
SID = 'ses_trimmed1234567890abcdefgh'


def resume_args(**kw):
    return SimpleNamespace(**{**dict(sid=EID, socket='[ap:LEG2]', check_only=False, force=False, window=None,
                                     land_by=None, model=None, variant=None, extend=False, no_wait=True, timeout=1,
                                     row=None), **kw})


def fork_args(**kw):
    return SimpleNamespace(**{**dict(base=EID, socket='[ap:JOB]', variant=None, model=None, target=None, row=None,
                                     parent_seat=None, force=False, no_wait=True, timeout=1, title=None), **kw})


@pytest.fixture
def tomb(monkeypatch):
    def status(handle, wait=False):
        assert handle == EID
        return {'execution_id': handle, 'record': dict(TOMB), 'labels': {}, 'program': None}
    monkeypatch.setattr(S.oc_claude, 'status', status)
    for name in ('context_of', 'follow_up', 'start'):
        monkeypatch.setattr(S.oc_claude, name, lambda *a, _name=name, **kw: pytest.fail(_name + ' on a trimmed session'))


@pytest.fixture
def history(monkeypatch):
    """History's own trimmed mark for SID, in an in-memory archive (the lookup an OpenCode id needs)."""
    def archive(path, readonly=False):
        con = sqlite3.connect(':memory:')
        con.execute('CREATE TABLE sessions (key TEXT PRIMARY KEY, pruned_at INTEGER)')
        con.execute('INSERT INTO sessions VALUES (?, ?), (?, NULL)', ('opencode:' + SID, AT, 'opencode:ses_live12345678'))
        return con
    monkeypatch.setattr(oc_history, 'open_archive', archive)


def refused(out, key):
    return 'trimmed into 📦 History on 2026-10-01' in out and 'Start a fresh seat' in out and f'oc.sh peek --sid {key}' in out


@pytest.mark.parametrize('check_only', [True, False])
@pytest.mark.parametrize('force', [False, True])
def test_resume_of_a_trimmed_claude_seat_exits_3_and_reads_or_sends_nothing(tomb, capsys, check_only, force):
    assert S.cmd_resume(resume_args(check_only=check_only, force=force)) == 3
    assert refused(capsys.readouterr().out, 'claude:' + EID)


def test_fork_of_a_trimmed_claude_base_exits_3_before_any_guard_or_launch(tomb, capsys, monkeypatch):
    monkeypatch.setattr(S, 'guard_socket', lambda *a, **kw: pytest.fail('no socket guard for a trimmed base'))
    assert S.cmd_fork(fork_args()) == 3
    assert refused(capsys.readouterr().out, 'claude:' + EID)


@pytest.mark.parametrize('check_only', [True, False])
def test_resume_of_a_trimmed_opencode_seat_exits_3_from_historys_own_mark(history, capsys, monkeypatch, check_only):
    def gone(handle, *a, **kw):
        raise SystemExit(f"❌ no session on the server matches '{handle}'")
    monkeypatch.setattr(S, 'resolve_sid', gone)
    assert S.cmd_resume(resume_args(sid=SID, check_only=check_only)) == 3
    assert refused(capsys.readouterr().out, 'opencode:' + SID)
    with pytest.raises(SystemExit, match='no session on the server'):   # never trimmed: the lookup error stands
        S.cmd_resume(resume_args(sid='ses_live12345678', check_only=check_only))


def test_fork_of_a_trimmed_opencode_pre_pass_exits_3(history, capsys, monkeypatch):
    monkeypatch.setattr(S, 'busy_seats_on_socket', lambda socket: (True, []))
    def gone(bid):
        raise SystemExit(f'❌ pre-pass {bid} cannot be read (GET → 404); inspect that id before forking')
    monkeypatch.setattr(S, 'base_session', gone)
    assert S.cmd_fork(fork_args(base=SID)) == 3
    assert refused(capsys.readouterr().out, 'opencode:' + SID)


def test_an_ordinary_or_unknown_session_gets_no_trimmed_refusal(history):
    assert S.trimmed_refusal(EID, {**TOMB, 'archived': None}) is None
    assert S.trimmed_refusal('ses_live12345678') is None and S.trimmed_refusal('ses_neverseen0000') is None


def test_socket_lists_a_tombstone_as_trimmed_never_idle(monkeypatch):
    monkeypatch.setattr(S, 'claude_sessions_on_socket', lambda socket: [
        {'id': EID, 'created': 1, 'busy': False, 'archived': True, 'kind': 'worker', 'labels': {}, 'title': 'leg 1'},
        {'id': 'cc-22222222-2222-4333-8444-555555555555', 'created': 2, 'busy': False, 'kind': 'worker', 'labels': {},
         'title': 'leg 2'}])
    rows = {sid: state for _, sid, state, _, _ in S.socket_rows('[ap:LEG1]', [], True, {})}
    assert rows == {EID: 'trimmed into 📦 History', 'cc-22222222-2222-4333-8444-555555555555': 'idle'}
