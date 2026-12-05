"""§10.3a: one completion after the real pre-spawn refusal, never after possible effects."""
import asyncio
from types import SimpleNamespace

import pytest

import oc_backend as B
import oc_claude as C
from claude_headless.host import Host
from test_oc_claude import FakeHost, live, eid_of, start, nosleep, Clock


class AdmissionHost(FakeHost):
    def __init__(self, root, modes, *records):
        super().__init__(root, *records)
        self.root, self.modes = root, list(modes)
        self.health['account_admission'] = 1
        self.account = {'label': 'personal', 'identity': 'p' * 64, 'epoch': 1}
        self.tickets, self.admissions, self.births = {}, [], []

    def m_admit_account(self, execution_id):
        ticket = 'ticket-' + str(len(self.admissions) + 1)
        answer = {'admission_id': ticket, 'account': dict(self.account)}
        self.admissions.append((execution_id, answer))
        self.tickets[ticket] = (execution_id, answer['account'])
        return answer

    def m_release_account_admission(self, admission_id):
        self.tickets.pop(admission_id, None)

    def _effect(self, method, eid, admission_id, make):
        mode = self.modes.pop(0) if self.modes else 'ok'
        if mode.startswith('missing'):
            # This is the Leg 1 reproducer's REAL refusal, before any lock/Store/spawn.
            self.tickets.clear()
            self.account = {'label': 'work', 'identity': 'w' * 64, 'epoch': 2}
            successor = SimpleNamespace(root=self.root, stopping=False, account_admissions={})
            with pytest.raises(ValueError, match='account admission must name this exact launch UUID') as refused:
                asyncio.run(Host.launch(successor, native_uuid=eid[3:], cwd=str(self.root), model='haiku', effort='low',
                                        system_prompt='scratch', resume=method == 'resume', admission_id=admission_id))
            if mode == 'missing-found':
                self.records[eid] = live(execution_id=eid, native_uuid=eid[3:], account=dict(self.account))
            from claude_headless.errors import error_code, error_dict
            raise B.SeatError(f'❌ Claude host {method}: ValueError: {refused.value}',
                              lost=mode == 'missing-ambiguous',
                              code=error_code(refused.value), error=error_dict(refused.value))
        if mode == 'lost-before':
            raise B.SeatError(f'❌ Claude host {method}: IPC response lost', B.EXIT_UNKNOWN, lost=True)
        if mode == 'other-refusal':
            raise B.SeatError(f'❌ Claude host {method}: RuntimeError: account admission must name this exact launch UUID')
        admitted_eid, account = self.tickets.pop(admission_id)
        assert admitted_eid == eid
        row = make()
        self.records[eid]['account'] = dict(account)
        self.births.append((eid, self.records[eid]['generation'], account))
        if mode == 'lost-after':
            raise B.SeatError(f'❌ Claude host {method}: IPC response lost', B.EXIT_UNKNOWN, lost=True)
        return {**row, 'account': dict(account)}

    def m_launch(self, native_uuid, admission_id=None, **params):
        return self._effect('launch', 'cc-' + native_uuid, admission_id,
                            lambda: FakeHost.m_launch(self, native_uuid, **params))

    def m_resume(self, execution_id, admission_id=None):
        return self._effect('resume', execution_id, admission_id,
                            lambda: FakeHost.m_resume(self, execution_id))


def launch_or_resume(tmp_path, modes, monkeypatch, *, resume=False, precheck=None):
    host = AdmissionHost(tmp_path, modes, *([live(owner='gone', state='exited', initialized=True)] if resume else []))
    guards = []
    monkeypatch.setattr(C, 'quota_guard', lambda *args, **kw: guards.append(kw['account']['label']))
    def run():
        if resume:
            return C.follow_up(eid_of(), 'follow-up job', host=host, check_context=False,
                               out=lambda line: None, sleep=nosleep, clock=Clock())
        return start(host, tmp_path, out=lambda line: None, precheck=precheck)
    return host, guards, run


@pytest.mark.parametrize('resume', [False, True])
def test_proved_missing_ticket_queries_same_uuid_then_admits_and_checks_current_default_once(tmp_path, monkeypatch, resume):
    prechecks = []
    host, guards, run = launch_or_resume(tmp_path, ['missing'], monkeypatch, resume=resume,
                                         precheck=lambda host: prechecks.append(True))
    result = run()
    eid = result['execution_id']
    assert result['acknowledged'] and len(host.births) == len(host.sent) == 1
    assert [key for key, _ in host.admissions] == [eid, eid]
    assert guards == ['personal', 'work'] and host.births[0][2]['label'] == 'work'
    assert len(prechecks) == (0 if resume else 1)  # a Manager-fork claim/precheck is never repeated
    methods = host.methods()
    failed = methods.index('resume' if resume else 'launch')
    fresh = methods.index('admit_account', failed)
    assert 'state' in methods[failed + 1:fresh]
    assert result['generation'] == (2 if resume else 1)


@pytest.mark.parametrize('resume', [False, True])
@pytest.mark.parametrize('mode', ['lost-before', 'lost-after', 'missing-ambiguous'])
def test_lost_or_ambiguous_reply_never_readmits_even_if_its_text_matches(tmp_path, monkeypatch, resume, mode):
    host, guards, run = launch_or_resume(tmp_path, [mode], monkeypatch, resume=resume)
    if mode == 'lost-after':
        assert run()['acknowledged']
        assert len(host.births) == len(host.sent) == 1
    else:
        with pytest.raises(B.SeatError) as error:
            run()
        assert error.value.exit_code == B.EXIT_UNKNOWN
        assert not host.births and not host.sent
    assert len(host.admissions) == 1 and guards == ['personal']
    assert host.methods().count('resume' if resume else 'launch') == 1


@pytest.mark.parametrize('resume', [False, True])
def test_second_proved_refusal_reports_without_an_admission_loop(tmp_path, monkeypatch, resume):
    host, guards, run = launch_or_resume(tmp_path, ['missing', 'missing', 'ok'], monkeypatch, resume=resume)
    with pytest.raises(B.SeatError, match='account admission must name this exact launch UUID'):
        run()
    assert len(host.admissions) == 2 and guards == ['personal', 'work']
    assert host.modes == ['ok'] and not host.births and not host.sent


def test_existing_uuid_after_proved_refusal_is_observed_not_readmitted(tmp_path, monkeypatch):
    host, guards, run = launch_or_resume(tmp_path, ['missing-found'], monkeypatch)
    assert run()['acknowledged']
    assert len(host.admissions) == 1 and guards == ['personal'] and not host.births
    assert len(host.sent) == 1 and host.methods().count('launch') == 1


@pytest.mark.parametrize('resume', [False, True])
def test_similar_but_not_exact_host_refusal_cannot_trigger_completion(tmp_path, monkeypatch, resume):
    host, guards, run = launch_or_resume(tmp_path, ['other-refusal'], monkeypatch, resume=resume)
    with pytest.raises(B.SeatError, match='RuntimeError: account admission'):
        run()
    assert len(host.admissions) == 1 and guards == ['personal'] and not host.births
