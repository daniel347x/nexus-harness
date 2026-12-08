"""U05 H2: absolute observer recovery budgets, never semantic execution timeouts.

Deterministic clocks drive the real recovery owners; no live endpoint is used.
"""
import argparse
import asyncio
import json
from types import SimpleNamespace

import pytest

import oc_common
import oc_map_refresh as M
import oc_seat
import oc_socket_wait as W
import workflowy_invocation as I


class Clock:
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def __call__(self):
        return self.now

    async def sleep(self, delay):
        self.sleeps.append(delay)
        self.now += delay
        assert len(self.sleeps) < 20, "unbounded recovery escaped the observer"


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(I, "asyncio", SimpleNamespace(sleep=clock.sleep))
    monkeypatch.setattr(M, "asyncio", SimpleNamespace(sleep=clock.sleep))
    monkeypatch.setattr(M, "time", SimpleNamespace(monotonic=clock, time=lambda: 1700000000 + clock.now))
    return clock


def ok():
    return {"content": [{"type": "text", "text": "ok"}]}


class Client:
    _invocation_capable = True
    _session_generation = 0

    def __init__(self, replies):
        self.replies, self.sent, self.reopens = list(replies), [], 0

    async def _wait_connected(self):
        pass

    async def _reopen(self, generation=None):
        self.reopens += 1

    async def _send_tool(self, family, args):
        self.sent.append(args)
        value = self.replies.pop(0)
        if isinstance(value, BaseException):
            raise value
        return value


def bounded(clock, seconds):
    return I.observer_recovery_budget(I.ObservationBudget(clock.now + seconds, clock=clock))


def test_refused_initialization_clamps_sleep_and_later_unbounded_connect_works(clock):
    attempts = []

    async def refuse():
        attempts.append(clock.now)
        if len(attempts) <= 3:
            raise ConnectionRefusedError("private peer dark")
        return "connected"

    with bounded(clock, 2.5), pytest.raises(I.ObservationBudgetExpired):
        asyncio.run(I.connect_with_retry(refuse))
    assert attempts == [0, 1] and clock.sleeps == [1, 1.5] and clock.now == 2.5
    assert asyncio.run(I.connect_with_retry(refuse)) == "connected"
    assert I.current_observation_budget() is None


@pytest.mark.parametrize("failure", [ConnectionRefusedError("not sent"), ConnectionResetError("lost reply"),
                                   I.error_result({"outcome": "not_sent", "retryable": True, "retry_after": 30})],
                         ids=["refused-send", "lost-reply", "typed-retry-after"])
def test_recovery_sleep_spends_cap_without_reopen_or_resend_and_unbounded_call_finishes(clock, failure):
    client = Client([failure, ok()])
    with bounded(clock, .25), pytest.raises(I.ObservationBudgetExpired):
        asyncio.run(I.call_with_recovery(client, "node", "read"))
    assert clock.now == .25 and clock.sleeps == [.25]
    assert len(client.sent) == 1 and client.reopens == 0
    assert asyncio.run(I.call_with_recovery(client, "node", "read")) == ok()


def test_nested_reopen_inherits_deadline_and_lost_reply_keeps_recover_identity(clock):
    client = Client([ConnectionResetError("lost"), ok()])
    opens = []

    async def reopen(generation=None):
        client.reopens += 1

        async def refuse():
            opens.append(clock.now)
            raise ConnectionRefusedError("successor not listening")
        await I.connect_with_retry(refuse)

    one_key = I.derive_invocation_id("test-observer-budget", "one-key")
    write_key = I.derive_invocation_id("test-observer-budget", "write-key")
    client._reopen = reopen
    with bounded(clock, 1.25), pytest.raises(I.ObservationBudgetExpired):
        asyncio.run(I.call_with_recovery(client, "node", "read", invocation_id=one_key))
    assert opens == [1] and clock.now == 1.25 and clock.sleeps == [1, .25]
    assert len(client.sent) == 1 and client.sent[0]["params"]["_nexus"]["invocation_id"] == one_key
    # A separate unbounded lost-answer recovery still retains one key and recover intent.
    other = Client([ConnectionResetError("lost"), ok()])
    asyncio.run(I.call_with_recovery(other, "node", "append_note", invocation_id=write_key))
    assert [s["params"]["_nexus"] for s in other.sent] == [
        {"protocol": 1, "invocation_id": write_key, "intent": intent} for intent in ("invoke", "recover")]


@pytest.mark.parametrize("seam", ["reopen", "wait-connected", "forbidden-fallback"])
def test_finite_setup_overrun_cannot_begin_another_observer_send(clock, seam):
    client = Client([ConnectionResetError("lost"), ok()])
    if seam == "reopen":
        async def reopen(generation=None):
            clock.now += 10
        client._reopen = reopen
    elif seam == "wait-connected":
        async def wait():
            clock.now += 10
        client._wait_connected = wait
    else:
        async def send(family, args):
            client.sent.append(args)
            clock.now += 10
            return I.error_result({"code": "forbidden_parameter", "message": "_nexus refused",
                                   "extra": {"parameters": ["_nexus"]}})
        client._send_tool = send
    with bounded(clock, 2), pytest.raises(I.ObservationBudgetExpired):
        asyncio.run(I.call_with_recovery(client, "node", "read"))
    assert len(client.sent) == (0 if seam == "wait-connected" else 1)


def test_inflight_call_is_not_cancelled_at_cap_and_context_restores_after_expiry(clock):
    client = Client([ok()])

    async def send(family, args):
        client.sent.append(args)
        clock.now += 50  # finite in-flight read may exceed the observer deadline
        return ok()
    client._send_tool = send
    with bounded(clock, 1):
        assert asyncio.run(I.call_with_recovery(client, "node", "read")) == ok()
        with pytest.raises(I.ObservationBudgetExpired):
            asyncio.run(I.call_with_recovery(client, "node", "read"))
    assert len(client.sent) == 1
    assert asyncio.run(I.call_with_recovery(client, "node", "read")) == ok()
    assert len(client.sent) == 2 and I.current_observation_budget() is None


def test_budget_signal_is_not_reclassified_as_a_transport_error(clock):
    client = Client([I.ObservationBudgetExpired("session terminated"), ok()])
    with bounded(clock, 10), pytest.raises(I.ObservationBudgetExpired):
        asyncio.run(I.call_with_recovery(client, "node", "read"))
    assert len(client.sent) == 1 and client.reopens == 0 and clock.sleeps == []


def rpc_exception(code, message, data=None, wrapping='direct'):
    from mcp.shared.exceptions import MCPError
    error = MCPError(code, message, data)
    if wrapping == 'group':
        return ExceptionGroup('SDK task group', [error])
    if wrapping == 'cause':
        outer = RuntimeError('SDK task failed')
        outer.__cause__ = error
        return outer
    return error


@pytest.mark.parametrize('wrapping', ['direct', 'cause', 'group'])
def test_structured_session_rejection_spends_only_the_original_observer_budget(clock, wrapping):
    client = Client([rpc_exception(-32600, 'Session not found', wrapping=wrapping)])
    with bounded(clock, .25), pytest.raises(I.ObservationBudgetExpired):
        asyncio.run(I.call_with_recovery(client, 'node', 'read'))
    assert clock.sleeps == [.25] and clock.now == .25
    assert len(client.sent) == 1 and client.reopens == 0
    assert I.current_observation_budget() is None
    ordinary = Client([rpc_exception(-32600, 'Session not found'), ok()])
    assert asyncio.run(I.call_with_recovery(ordinary, 'node', 'read')) == ok()
    assert ordinary.sent[0] == ordinary.sent[1] and ordinary.reopens == 1


@pytest.mark.parametrize('first', ['stale', 'lost'])
def test_session_rejection_and_later_refusal_keep_nonread_uncertainty_sticky(clock, first):
    stale, lost = rpc_exception(-32600, 'Session not found'), ConnectionResetError('possible write')
    advice = I.error_result({'code': 'restarting', 'outcome': 'not_sent', 'retryable': True, 'retry_after': 7})
    client = Client(([stale, lost] if first == 'stale' else [lost, stale]) +
                    [ConnectionRefusedError('successor not listening'), advice, ok()])
    params = {'node_handle': 'private', 'text': 'once'}
    logical_key = I.derive_invocation_id('test-observer-budget', 'one-logical-write')
    assert asyncio.run(I.call_with_recovery(client, 'node', 'append_note', params,
                                          invocation_id=logical_key)) == ok()
    carriers = [args['params']['_nexus'] for args in client.sent]
    assert {c['invocation_id'] for c in carriers} == {logical_key}
    assert [c['intent'] for c in carriers] == (['invoke', 'invoke', 'recover', 'recover', 'recover']
                                              if first == 'stale' else ['invoke'] + ['recover'] * 4)
    assert clock.sleeps == [1, 2, 4, 7] and client.reopens == 4
    assert params == {'node_handle': 'private', 'text': 'once'}
    assert I.current_observation_budget() is None


@pytest.mark.parametrize('ending', ['rollback', 'forbidden'])
def test_stale_recovery_never_becomes_unkeyed_on_incapable_or_refusing_peer(clock, ending):
    client = Client([ConnectionResetError('accepted write answer lost'),
                     rpc_exception(-32600, 'Session not found'),
                     I.error_result({'code': 'forbidden_parameter', 'message': "forbidden parameter '_nexus'",
                                     'extra': {'parameters': ['_nexus']}})])

    async def reopen(generation=None):
        client.reopens += 1
        if ending == 'rollback' and client.reopens == 2:
            client._invocation_capable = False

    uncertain_key = I.derive_invocation_id('test-observer-budget', 'uncertain-write')
    client._reopen = reopen
    with pytest.raises(I.OutcomeUnknown) as caught:
        asyncio.run(I.call_with_recovery(client, 'node', 'append_note', invocation_id=uncertain_key))
    assert caught.value.error['outcome'] == 'unknown'
    assert caught.value.error['invocation_id'] == uncertain_key
    carriers = [args['params']['_nexus'] for args in client.sent]
    assert [c['intent'] for c in carriers] == ['invoke'] + ['recover'] * (1 if ending == 'rollback' else 2)
    assert {c['invocation_id'] for c in carriers} == {uncertain_key}


@pytest.mark.parametrize('code', ['upstream_outcome_unknown', 'invocation_key_conflict'])
def test_stale_session_recovery_terminal_answer_is_conclusive_without_resend(clock, code):
    uncertain_key = I.derive_invocation_id('test-observer-budget', 'uncertain-write')
    final = I.error_result({'code': code, 'retryable': False, 'invocation_id': uncertain_key,
                            'outcome': 'unknown' if code == 'upstream_outcome_unknown' else 'not_sent'})
    client = Client([ConnectionResetError('accepted write answer lost'),
                     rpc_exception(-32600, 'Session not found'), final])
    assert asyncio.run(I.call_with_recovery(client, 'node', 'append_note',
                                          invocation_id=uncertain_key)) is final
    assert client.last_result is final and client.reopens == 2
    carriers = [args['params']['_nexus'] for args in client.sent]
    assert [c['intent'] for c in carriers] == ['invoke', 'recover', 'recover']
    assert {c['invocation_id'] for c in carriers} == {uncertain_key}


@pytest.mark.parametrize('seam', ['nested-reopen', 'late-send', 'late-reopen'])
def test_structured_session_recovery_does_not_renew_deadline_or_add_postcap_work(clock, seam):
    client = Client([rpc_exception(-32600, 'Session not found'), ok()])
    budget = I.ObservationBudget(1.25, clock=clock)
    opened = []

    async def reopen(generation=None):
        client.reopens += 1
        assert I.current_observation_budget() is budget
        if seam == 'late-reopen':
            clock.now += 10  # existing finite setup is not cancelled at the cap
            return

        async def refuse():
            opened.append((clock.now, I.current_observation_budget().deadline))
            raise ConnectionRefusedError('private successor dark')
        await I.connect_with_retry(refuse)

    client._reopen = reopen
    if seam == 'late-send':
        async def send(family, args):
            client.sent.append(args)
            clock.now += 10
            raise rpc_exception(-32600, 'Session not found')
        client._send_tool = send
    with I.observer_recovery_budget(budget), pytest.raises(I.ObservationBudgetExpired):
        asyncio.run(I.call_with_recovery(client, 'node', 'read'))
    assert len(client.sent) == 1 and I.current_observation_budget() is None
    assert clock.sleeps == ([] if seam == 'late-send' else [1, .25] if seam == 'nested-reopen' else [1])
    assert opened == ([(1, 1.25)] if seam == 'nested-reopen' else [])
    assert client.reopens == (0 if seam == 'late-send' else 1)


@pytest.mark.parametrize('wrapping', ['direct', 'cause', 'group'])
@pytest.mark.parametrize('code', ['restarting', 'upstream_outcome_unknown', 'invocation_key_conflict'])
def test_wrapped_structured_advice_and_terminal_outcomes_keep_their_meaning(clock, wrapping, code):
    original_key = I.derive_invocation_id('test-observer-budget', 'original')
    data = {'code': code, 'outcome': 'not_sent' if code != 'upstream_outcome_unknown' else 'unknown',
            'retryable': code == 'restarting', 'retry_after': 30, 'invocation_id': original_key}
    error = rpc_exception(-32000, 'structured peer response', data, wrapping)
    # The response's own envelope outranks an older connect failure in its cause.
    for leaf in I._leaves(error):
        leaf.__cause__ = ConnectionRefusedError('earlier attempt, not this response')
    client = Client([error, ok()])
    with bounded(clock, .25):
        if code == 'restarting':
            with pytest.raises(I.ObservationBudgetExpired):
                asyncio.run(I.call_with_recovery(client, 'node', 'append_note', invocation_id=original_key))
            assert clock.sleeps == [.25] and clock.now == .25
        else:
            answer = asyncio.run(I.call_with_recovery(client, 'node', 'append_note', invocation_id=original_key))
            assert I.tool_error(answer) == data and client.last_result is answer
            assert clock.sleeps == []
    assert len(client.sent) == 1 and client.reopens == 0 and I.current_observation_budget() is None
    if code == 'restarting':
        ordinary = Client([error, ok()])
        assert asyncio.run(I.call_with_recovery(ordinary, 'node', 'append_note',
                                              invocation_id=original_key)) == ok()
        assert clock.sleeps == [.25, 30] and ordinary.sent[0] == ordinary.sent[1]


class MapClient:
    def __init__(self, clock, stage):
        self.clock, self.stage, self.calls = clock, stage, []

    async def __aenter__(self):
        if self.stage == "initialize":
            async def refuse():
                raise ConnectionRefusedError("dark")
            await I.connect_with_retry(refuse)
        return self

    async def __aexit__(self, *args):
        pass

    async def read_note_text(self, handle):
        return "Observer fixture"

    async def call(self, family, verb, params, **kwargs):
        self.calls.append((family, verb, params))
        if verb == "map.refresh":
            assert I.current_observation_budget() is None
            if self.stage == "launch-lost-answer":
                reply = {"structuredContent": {"success": True, "job_id": "carto-refresh-folder-1234abcd"}}
                client = Client([ConnectionResetError("accepted launch answer lost"), reply])
                result = await I.call_with_recovery(client, family, verb, params, invocation_id=kwargs["invocation_id"])
                assert [s["params"]["_nexus"]["intent"] for s in client.sent] == ["invoke", "recover"]
                assert len({s["params"]["_nexus"]["invocation_id"] for s in client.sent}) == 1
                return I.result_text(result)
            if self.stage == "launch-overrun":
                self.clock.now += 5
            if self.stage == "adopt":
                return json.dumps({"success": True, "message": "job started"})
            if self.stage == "refused":
                return json.dumps({"success": False, "error": {"code": "overlap_conflict"}})
            return json.dumps({"success": True, "job_id": "carto-refresh-folder-1234abcd"})
        if verb == "job.status" and "job_id" not in params:
            if self.stage == "adopt":
                async def refuse():
                    raise ConnectionRefusedError("adoption peer dark")
                await I.connect_with_retry(refuse)
            return json.dumps({"detached_jobs": []})
        if verb == "job.status":
            return json.dumps({"status": "completed" if self.stage in {"sentinel", "blind"} else "running"})
        async def refuse():
            raise ConnectionRefusedError("sentinel peer dark")
        await I.connect_with_retry(refuse)


@pytest.mark.parametrize("stage", ["initialize", "launch-overrun", "launch-lost-answer", "adopt", "refused", "sentinel", "blind"])
def test_map_observer_stage_dispositions_and_probe_ownership(clock, monkeypatch, capsys, tmp_path, stage):
    wf = MapClient(clock, stage)
    monkeypatch.setattr(M, "Workflowy", lambda: wf)
    monkeypatch.setattr(M, "_cache_records", lambda: [])  # Observer stages do not exercise the disk range planner.
    probe = tmp_path / M.PROBE_NAME
    probe.write_text("previous probe")
    args = argparse.Namespace(node="abcd1234", mode="folder", repo_path=str(tmp_path), no_probe=False,
                              expect_symbol=None, timeout=.5, poll=0, dry_run=False)
    if stage == "blind":
        args.no_probe = True
    code = asyncio.run(M.main(args))
    text = capsys.readouterr()
    combined = text.out + text.err
    assert I.current_observation_budget() is None
    if stage in {"initialize", "adopt", "sentinel", "blind"}:
        assert clock.now == .5, "read-only recovery must stop adding sleeps at the original deadline"
    if stage == "initialize":
        assert code == M.EXIT_TIMEOUT and "no launch occurred" in combined
        assert wf.calls == [] and probe.read_text() == "previous probe"
    elif stage == "refused":
        assert code == M.EXIT_REFUSED and "REFUSED" in combined
        assert probe.read_text() == "previous probe"
    elif stage == "adopt":
        assert code == M.EXIT_TIMEOUT and "OUTCOME UNKNOWN" in combined
        assert "a launch was sent; its job was not observed before the cap" in combined
        assert "REFUSED" not in combined and "no job was launched" not in combined
        assert "do NOT re-fire" in combined and probe.read_text() != "previous probe"
    elif stage in {"sentinel", "blind"}:
        assert code == 0 and "WARNING" in combined
        assert "the refresh completed and its cache observation is still pending" in combined  # 7f5b23ca
        assert "· completed ·" in combined and "sentinel resolved " + ("no" if stage == "sentinel" else "blind") in combined
    else:
        assert code == M.EXIT_TIMEOUT and "still running detached" in combined
        assert "carto-refresh-folder-1234abcd" in combined and "do NOT re-fire" in combined
        assert probe.read_text() != "previous probe"
    assert len([c for c in wf.calls if c[1] == "map.refresh"]) == (0 if stage == "initialize" else 1)


def test_map_poll_and_sentinel_sleeps_are_clamped_to_original_deadline(clock, monkeypatch, capsys):
    wf = MapClient(clock, "running")
    monkeypatch.setattr(M, "Workflowy", lambda: wf)
    monkeypatch.setattr(M, "_cache_records", lambda: [])
    args = argparse.Namespace(node="abcd1234", mode="folder", repo_path=None, no_probe=True,
                              expect_symbol="sentinel", timeout=.5, poll=15, dry_run=False)
    assert asyncio.run(M.main(args)) == M.EXIT_TIMEOUT
    assert clock.sleeps == [.5] and clock.now == .5
    assert not [c for c in wf.calls if c[1] == "job.status"]


@pytest.mark.parametrize("reader", ["read_socket", "socket_created"])
def test_socket_readers_bound_actual_initialization_and_restore_context(clock, monkeypatch, reader):
    class WorkflowyHTTP:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            async def refuse():
                raise ConnectionRefusedError("private peer dark")
            await I.connect_with_retry(refuse)

        async def __aexit__(self, *args):
            pass

    monkeypatch.setattr(oc_common, "WorkflowyHTTP", WorkflowyHTTP)
    with bounded(clock, .5), pytest.raises(I.ObservationBudgetExpired):
        getattr(W, reader)("[ap:TEST]")
    assert clock.now == .5 and I.current_observation_budget() is None


def test_socket_watch_expiry_is_unknown_never_second_successful_read_or_done(clock):
    reads = []

    def read():
        reads.append(clock.now)
        if len(reads) == 1:
            return "## Result\nwhole"
        async def refuse():
            raise ConnectionRefusedError("dark on confirming read")
        return asyncio.run(I.connect_with_retry(refuse))

    lines = []
    code = W.watch("[ap:TEST]", 1.5, read=read, holders=lambda: [], poll=1, clock=clock,
                   sleep=lambda n: setattr(clock, "now", clock.now + n), out=lines.append)
    assert code == 5 and reads == [0, 1] and clock.now == 1.5
    assert "UNKNOWN" in "\n".join(lines) and "done ·" not in "\n".join(lines)
    assert I.current_observation_budget() is None
    clock.now = 0
    assert W.watch("[ap:TEST]", 2, read=lambda: "## Result\nwhole", holders=lambda: [], poll=1, clock=clock,
                   sleep=lambda n: setattr(clock, "now", clock.now + n), out=lambda *a: None) == 0


def test_socket_recheck_inherits_same_deadline(clock):
    def recheck(remaining):
        assert remaining == .5
        async def refuse():
            raise ConnectionRefusedError("handover dark")
        asyncio.run(I.connect_with_retry(refuse))
    lines = []
    assert W.watch("[ap:TEST]", 1.5, read=lambda: "working", holders=lambda: [], poll=1, clock=clock,
                   sleep=lambda n: setattr(clock, "now", clock.now + n), out=lines.append, recheck=recheck) == 5
    assert clock.now == 1.5 and "UNKNOWN" in "\n".join(lines)
    assert I.current_observation_budget() is None


def test_seat_setup_and_watch_share_one_deadline(clock, monkeypatch, capsys):
    monkeypatch.setattr(oc_seat, "time", SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(oc_seat, "_socket_sessions", lambda *a: ([], True, {}, None))
    monkeypatch.setattr(oc_seat, "_socket_pick", lambda *a: None)
    monkeypatch.setattr(W, "socket_created", lambda *a: setattr(clock, "now", .75))
    monkeypatch.setattr(W, "opencode_quick_child", lambda *a, **k: None)
    seen = []
    def watch(socket, remaining, **kwargs):
        seen.append((remaining, I.current_observation_budget().deadline))
        async def refuse():
            raise ConnectionRefusedError("dark after metadata")
        with pytest.raises(I.ObservationBudgetExpired):
            asyncio.run(I.connect_with_retry(refuse))
        return 5
    monkeypatch.setattr(W, "watch", watch)
    assert oc_seat.socket_wait("[ap:TEST]", 1) == 5
    assert seen == [(.25, 1)] and clock.now == 1
    assert I.current_observation_budget() is None


def test_seat_metadata_expiry_returns_unknown_without_watch(clock, monkeypatch, capsys):
    monkeypatch.setattr(oc_seat, "time", SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(oc_seat, "_socket_sessions", lambda *a: ([], True, {}, None))
    monkeypatch.setattr(oc_seat, "_socket_pick", lambda *a: None)
    def created(*args):
        async def refuse():
            raise ConnectionRefusedError("metadata dark")
        asyncio.run(I.connect_with_retry(refuse))
    monkeypatch.setattr(W, "socket_created", created)
    monkeypatch.setattr(W, "watch", lambda *a, **k: pytest.fail("metadata expiry reset the cap"))
    assert oc_seat.socket_wait("[ap:TEST]", 1) == 5
    assert "UNKNOWN" in capsys.readouterr().out and clock.now == 1
    assert I.current_observation_budget() is None


def test_seat_listing_overrun_does_not_start_metadata_or_delegate(clock, monkeypatch, capsys):
    monkeypatch.setattr(oc_seat, "time", SimpleNamespace(monotonic=clock))
    def listing(*args):
        clock.now += 2
        return ([], True, {}, None)
    monkeypatch.setattr(oc_seat, "_socket_sessions", listing)
    monkeypatch.setattr(oc_seat, "_socket_pick", lambda *a: pytest.fail("post-cap delegation"))
    monkeypatch.setattr(W, "socket_created", lambda *a: pytest.fail("post-cap metadata attempt"))
    assert oc_seat.socket_wait("[ap:TEST]", 1) == 5
    assert "UNKNOWN" in capsys.readouterr().out
    assert I.current_observation_budget() is None
