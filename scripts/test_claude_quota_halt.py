"""Usage-limit lockout: a clean session halt for the weekly window, no automatic continuation or Manager alarm.

The fixture CLI replays the real 2026-10-22 frames (a rejected weekly window, one 429 api_retry sleeping to the reset,
and 2.1.300's aborted_streaming result on interrupt). Fixture waits are test budgets only."""
import asyncio
import json
import time
import uuid

import pytest

import oc_claude
from claude_headless.supervision import QUOTA_HALT_INTERRUPT_ATTEMPTS, classify_result, usage_lockout
from test_claude_headless_host import until
from test_claude_headless_supervision import cleanup, frame, held, setup
from test_oc_claude import Clock, FakeHost, done_receipt, eid_of, live, nosleep

NOW = time.time()
# The rate_limit_info of the 2026-10-22 lockout, retargeted to the weekly window (the reset kept ahead of the clock).
REAL = {"status": "rejected", "resetsAt": int(NOW) + 3 * 3600, "rateLimitType": "seven_day",
        "overageStatus": "rejected", "overageDisabledReason": "org_level_disabled", "isUsingOverage": False,
        "unifiedWindows": {"seven_day": {"utilization": 1.01, "resetsAt": int(NOW) + 3 * 3600}}}


@pytest.mark.parametrize("info,lockout", [
    (REAL, True),
    ({**REAL, "rateLimitType": "seven_day_opus"}, True),
    ({**REAL, "rateLimitType": "seven_day_sonnet"}, True),
    ({**REAL, "rateLimitType": "overage"}, True),
    ({**REAL, "resetsAt": (int(NOW) + 3600) * 1000}, True),                 # a millisecond epoch
    ({**REAL, "status": "allowed_warning", "utilization": 0.98}, False),    # the warnings before the wall
    ({**REAL, "status": "allowed"}, False),
    ({**REAL, "isUsingOverage": True}, False),                             # paid overage is carrying it
    ({**REAL, "overageStatus": "allowed"}, False),
    ({**REAL, "resetsAt": int(NOW) - 60}, False),                          # an old record, not a current lockout
    ({**REAL, "rateLimitType": "concurrency"}, False),                     # not a usage window
    ({k: v for k, v in REAL.items() if k != "rateLimitType"}, False),
    (None, False), ({}, False),                                            # a capacity 429 carries no window
])
def test_usage_lockout_signature(info, lockout):
    found = usage_lockout(info, NOW)
    assert bool(found) is lockout
    if found:
        assert found["rate_limit_type"] == info["rateLimitType"] and found["resets_at"] > NOW


def test_interrupt_result_of_a_retrying_turn_is_interrupted():
    # 2.1.300 ends an interrupted 429 retry with aborted_streaming and an ede_diagnostic error, no "interrupt" text.
    event = {"subtype": "error_during_execution", "is_error": True, "terminal_reason": "aborted_streaming",
             "errors": ["[ede_diagnostic] result_type=user last_content_type=n/a stop_reason=tool_use"]}
    assert classify_result(event, True)["category"] == "interrupted"
    assert classify_result(event, False)["category"] == "unknown"


async def halted(host, session, statuses=("closed",)):
    """Tick the supervisor (the fixture host runs no loop of its own) until the halt reaches one of `statuses`."""
    async def ticked():
        while ((session.record.get("quota_halt") or {}).get("status") not in statuses):
            await host.supervisor.tick()
            await asyncio.sleep(.02)
    await asyncio.wait_for(ticked(), 30)  # fixture budget only
    return session.record["quota_halt"]


def incidents(host, category):
    return [body for body in (json.loads(row[0]) for row in host.store.db.execute(
        'SELECT detail_json FROM escalations ORDER BY rowid'))
        if body.get("category") == category]


@pytest.mark.parametrize("role,text", [("worker", "lockout"), ("conductor", "lockout-wake"), ("Manager", "lockout")])
def test_lockout_ends_the_turn_halts_and_closes_without_session_recovery(tmp_path, role, text):
    async def scenario():
        host, session, clock = await setup(tmp_path, role=role)
        try:
            mid = str(uuid.uuid4())
            await session.send(mid, text, "ORIGINAL")
            halt = await halted(host, session)
            sid = session.sid
            # The host ended the native retry itself: the interrupted result and the quota-halt close are the proof.
            assert halt["rate_limit_type"] == "seven_day" and halt["resets_at"] > NOW and halt["attempts"] == 1
            receipt = host.store.get("receipts", sid, mid)
            assert receipt["completed"] and receipt["results"][0]["category"] == "interrupted"
            record = host.state(sid)
            assert record["native_retry_active"] is False and not record.get("pending_message_uuids")
            # Halted, closed (EOF once provably idle), and one incident for Dan.
            assert record["close_reason"] == "quota_halt" and record["owner"] == "gone" and record["state"] == "exited"
            [incident] = incidents(host, "quota_halt")
            assert incident["handler"] == "alert_no_retry" and incident["escalation"]["target"] == "Dan"
            assert incident["incident_id"] in record["pending_escalations"]
            # No generic continuation or per-session recovery.
            stdin = host.store.path(sid, 1, "stdin").read_bytes()
            clock[0] += 30 * 86400
            for _ in range(5):
                await host.supervisor.tick()
            assert not host.store.records("recoveries") and sid not in host.sessions
            assert host.store.path(sid, 1, "stdin").read_bytes() == stdin
            assert host.state(sid)["generation"] == 1
            # `oc.sh seat wait/info/sessions`: attention, one line naming the reset and the way back.
            phase, reasons, _ = oc_claude._seat_phase_typed(host.state(sid))
            assert phase == "attention" and len(reasons) == 1
            assert "HALTED: Max usage limit reached (seven_day" in reasons[0] and "follow-up" in reasons[0]
        finally:
            await cleanup(host)
    asyncio.run(scenario())


def test_capacity_429_keeps_its_native_retry(tmp_path):
    async def scenario():
        host, session, clock = await setup(tmp_path, role="worker")
        try:
            mid = str(uuid.uuid4())
            await session.send(mid, "capacity-429", "ORIGINAL")
            await until(lambda: session.record.get("native_retry_active"))
            for _ in range(5):
                clock[0] += 600
                await host.supervisor.tick()
                await asyncio.sleep(.02)
            assert session.record.get("quota_halt") is None and session.record["native_retry_active"] is True
            assert not [c for c in host.store.records("controls", session.sid) if c.get("subtype") == "interrupt"]
            assert session.process.returncode is None and not incidents(host, "quota_halt")
            assert oc_claude._seat_phase_typed(host.state(session.sid))[0] == "running"
        finally:
            await cleanup(host)
    asyncio.run(scenario())


@pytest.mark.parametrize("info,retry", [
    (REAL, False),                                    # a rejected frame no 429 retry follows: the turn carries on
    ({**REAL, "resetsAt": int(NOW) - 60}, True),      # a stale rejection (its reset has passed)
    ({**REAL, "overageStatus": "allowed"}, True),     # overage pays for more
])
def test_no_halt_without_a_current_lockout_during_a_429_retry(tmp_path, info, retry):
    async def scenario():
        host, session, clock = await setup(tmp_path, role="worker")
        try:
            clock[0] = NOW
            mid = await held(session)
            frame(session, {"type": "rate_limit_event", "rate_limit_info": info})
            if retry:
                frame(session, {"type": "system", "subtype": "api_retry", "attempt": 1, "max_retries": 15,
                                "retry_delay_ms": 1000, "error_status": 429, "error": "rate_limit"})
                assert session.record["native_retry_active"] is True
            frame(session, {"type": "result", "uuid": "carried-on", "subtype": "success", "is_error": False,
                            "result": "done", "user_message_uuid": mid, "result_index": 0})
            assert session.record.get("quota_halt") is None and not incidents(host, "quota_halt")
            assert not [c for c in host.store.records("controls", session.sid) if c.get("subtype") == "interrupt"]
        finally:
            await cleanup(host)
    asyncio.run(scenario())


def test_terminal_lockout_error_halts_instead_of_scheduling_a_continue(tmp_path):
    async def scenario():
        host, session, clock = await setup(tmp_path, role="worker")
        try:
            mid = await held(session)
            frame(session, {"type": "rate_limit_event", "rate_limit_info": REAL})
            frame(session, {"type": "result", "uuid": "lockout-result", "subtype": "success", "is_error": True,
                            "api_error_status": 429, "result": "You've hit your session limit · resets 2:50pm", "user_message_uuid": mid,
                            "result_index": 0})
            assert not host.store.records("recoveries")       # an ordinary capacity error would schedule one here
            assert session.record["quota_halt"]["status"] == "halted"
            assert len(incidents(host, "quota_halt")) == 1
            await halted(host, session)
            clock[0] += 86400
            for _ in range(3):
                await host.supervisor.tick()
            assert not host.store.records("recoveries") and session.sid not in host.sessions
        finally:
            await cleanup(host)
    asyncio.run(scenario())


def test_halt_cancels_a_scheduled_recovery(tmp_path):
    async def scenario():
        host, session, clock = await setup(tmp_path, role="worker")
        try:
            mid = await held(session)
            frame(session, {"type": "result", "uuid": "capacity", "subtype": "success", "is_error": True,
                            "api_error_status": 529, "result": "API Error: 529 INERT MOCK", "user_message_uuid": mid, "result_index": 0})
            [recovery] = host.store.records("recoveries")
            assert recovery["status"] == "scheduled"
            # A wake-up turn (no Send) runs into the lockout while that continue is still scheduled.
            frame(session, {"type": "rate_limit_event", "rate_limit_info": REAL})
            frame(session, {"type": "system", "subtype": "api_retry", "attempt": 1, "max_retries": 15,
                            "retry_delay_ms": 1000, "error_status": 429, "error": "rate_limit"})
            cancelled = host.store.get("recoveries", session.sid, recovery["recovery_id"])
            assert cancelled["status"] == "cancelled" and "usage-limit" in cancelled["operator_disposition"]
            assert session.record["pending_recovery"] is None
            await halted(host, session)
            clock[0] += 86400
            for _ in range(3):
                await host.supervisor.tick()
            assert all(r["status"] == "cancelled" for r in host.store.records("recoveries"))
        finally:
            await cleanup(host)
    asyncio.run(scenario())


def test_operator_send_after_resume_is_a_new_generation_and_clears_the_halt(tmp_path):
    async def scenario():
        host, session, clock = await setup(tmp_path, role="worker")
        try:
            await session.send(str(uuid.uuid4()), "lockout", "ORIGINAL")
            await halted(host, session)
            sid = session.sid
            row = await host.dispatch({"method": "resume", "params": {"execution_id": "cc-" + sid}})
            assert row["generation"] == 2
            fresh = host.sessions[sid]
            await until(lambda: fresh.record.get("initialized") and not fresh.record.get("setting_control_pending"))
            assert oc_claude._seat_phase_typed(host.state(sid))[0] == "attention"   # the escalation stays until answered
            mid = str(uuid.uuid4())
            await fresh.send(mid, "plain", "ORIGINAL")                       # any ordinary input answers it
            await until(lambda: host.store.get("receipts", sid, mid)["acknowledged"])
            record = host.state(sid)
            assert not record.get("pending_escalations") and not record.get("quota_halt")
            [incident] = incidents(host, "quota_halt")
            assert host.store.incident(sid, incident["incident_id"])["disposition"].startswith(
                "usage-limit halt answered by the next input")
        finally:
            await cleanup(host)
    asyncio.run(scenario())


def test_send_to_a_halted_live_process_is_never_refused(tmp_path):
    async def scenario():
        host, session, clock = await setup(tmp_path, role="Manager")
        try:
            await session.send(str(uuid.uuid4()), "lockout", "ORIGINAL")
            # No supervisor tick here, so the halted process is not closed yet: Dan's Send reaches it.
            await until(lambda: (session.record.get("quota_halt") or {}).get("status") == "halted")
            assert session.process.returncode is None and session.record["state"] == "ready"
            mid = str(uuid.uuid4())
            await session.send(mid, "plain", "ORIGINAL")
            assert session.record.get("quota_halt") is None and not session.record.get("pending_escalations")
            assert session.record["last_quota_halt"]["cleared_by_input"] == mid
            await until(lambda: host.store.get("receipts", session.sid, mid)["completed"])
            for _ in range(3):
                await host.supervisor.tick()
            assert session.process.returncode is None   # cleared: nothing closes it any more
        finally:
            await cleanup(host)
    asyncio.run(scenario())


@pytest.mark.parametrize("role", ["Manager", "worker"])
def test_send_to_a_halted_live_process_halts_again_without_a_repeated_rejection(tmp_path, role):
    # Claude Code repeats an unchanged rejection at most every 30 s, so a Send to the halted process right after the
    # halt meets only the 429 retry. The rejected window the Send kept must halt it again, never let it sleep.
    async def scenario():
        host, session, clock = await setup(tmp_path, role=role)
        try:
            await session.send(str(uuid.uuid4()), "lockout", "ORIGINAL")
            # No supervisor tick here, so the halted process is not closed yet: the Send reaches it.
            await until(lambda: (session.record.get("quota_halt") or {}).get("status") == "halted")
            first = session.record["quota_halt"]
            assert session.process.returncode is None
            mid = str(uuid.uuid4())
            await session.send(mid, "lockout-throttled", "ORIGINAL")
            assert session.record["last_rate_limit_info"]["status"] == "rejected"
            await until(lambda: host.store.get("receipts", session.sid, mid)["completed"])
            second = session.record["quota_halt"]
            assert second["halt_id"] != first["halt_id"] and second["status"] == "halted"
            assert session.record["native_retry_active"] is False
            interrupts = [c for c in host.store.records("controls", session.sid) if c.get("subtype") == "interrupt"]
            assert len(interrupts) == 2
            await halted(host, session)
            clock[0] += 86400
            for _ in range(3):
                await host.supervisor.tick()
            assert not host.store.records("recoveries") and session.sid not in host.sessions
        finally:
            await cleanup(host)
    asyncio.run(scenario())


def test_send_after_the_reset_drops_the_old_window_so_a_capacity_429_keeps_retrying(tmp_path):
    async def scenario():
        host, session, clock = await setup(tmp_path, role="worker")
        try:
            await session.send(str(uuid.uuid4()), "lockout", "ORIGINAL")
            await until(lambda: (session.record.get("quota_halt") or {}).get("status") == "halted")
            clock[0] = session.record["quota_halt"]["resets_at"] + 60       # the window has reset
            await session.send(str(uuid.uuid4()), "capacity-429", "ORIGINAL")
            assert session.record.get("last_rate_limit_info") is None
            await until(lambda: session.record.get("native_retry_active"))
            assert session.record.get("quota_halt") is None
            assert len([c for c in host.store.records("controls", session.sid) if c.get("subtype") == "interrupt"]) == 1
        finally:
            await cleanup(host)
    asyncio.run(scenario())


def test_stale_retry_marker_cleared_by_authorized_interrupt_of_a_wake_turn(tmp_path):
    # [ap:DUQ08B] §5.3: an interrupted non-user-origin turn left native_retry_active set until process exit.
    async def scenario():
        host, session, clock = await setup(tmp_path, role="Manager")
        try:
            frame(session, {"type": "system", "subtype": "api_retry", "attempt": 1, "max_retries": 15,
                            "retry_delay_ms": 60000, "error_status": 529, "error": "overloaded"})
            assert session.record["native_retry_active"] is True
            session.update(interrupt_authorized="explicit fixture operator")
            frame(session, {"type": "result", "uuid": "wake-interrupted", "subtype": "error_during_execution",
                            "is_error": True, "terminal_reason": "aborted_streaming",
                            "errors": ["[ede_diagnostic] result_type=user"], "origin": {"kind": "task-notification"},
                            "result_index": 0})
            assert session.record["native_retry_active"] is False
            from claude_headless.settlement import settlement_blockers
            assert "native retry active" not in settlement_blockers(session.record, automatic=False)
            mid = str(uuid.uuid4())
            await session.send(mid, "plain", "ORIGINAL")                    # Send is no longer "busy: native retry"
            await until(lambda: host.store.get("receipts", session.sid, mid)["completed"])
            # An unauthorized terminal error of a wake-up turn still keeps the marker (no interrupt ended it).
            frame(session, {"type": "system", "subtype": "api_retry", "error_status": 529})
            session.update(interrupt_authorized=None)
            frame(session, {"type": "result", "uuid": "wake-error", "is_error": True, "result": "fixture failure",
                            "origin": {"kind": "task-notification"}, "result_index": 1})
            assert session.record["native_retry_active"] is True
        finally:
            await cleanup(host)
    asyncio.run(scenario())


def test_repeated_failed_interrupts_stop_after_the_attempt_budget(tmp_path):
    async def scenario():
        host, session, clock = await setup(tmp_path, role="worker")
        try:
            mid = await held(session)
            from claude_headless import controls

            async def refused(*args, **kwargs):
                raise RuntimeError("fixture refusal")
            original, controls.dispatch_control = controls.dispatch_control, refused
            try:
                for n in range(QUOTA_HALT_INTERRUPT_ATTEMPTS + 2):
                    frame(session, {"type": "rate_limit_event", "rate_limit_info": REAL})
                    frame(session, {"type": "system", "subtype": "api_retry", "attempt": 1, "max_retries": 15,
                                    "retry_delay_ms": 1000, "error_status": 429, "error": "rate_limit"})
                    await until(lambda: session.record["quota_halt"]["status"] == "failed")
            finally:
                controls.dispatch_control = original
            assert session.record["quota_halt"]["attempts"] == QUOTA_HALT_INTERRUPT_ATTEMPTS
            failed = incidents(host, "quota_halt_interrupt_failed")
            assert len(failed) == 1 and failed[0]["escalation"]
            assert failed[0]["detail"]["attempts"] == QUOTA_HALT_INTERRUPT_ATTEMPTS
            assert len(incidents(host, "quota_halt")) == 1
            # Any operator action still works: Dan's own interrupt ends the turn, and the session is halted.
            await host.dispatch({"method": "interrupt", "params": {"execution_id": "cc-" + session.sid,
                                 "generation": 1, "authority": "Dan, by hand"}})
            await until(lambda: host.store.get("receipts", session.sid, mid)["completed"])
            assert session.record["native_retry_active"] is False
            await halted(host, session)
        finally:
            await cleanup(host)
    asyncio.run(scenario())


# ------------------------------------------------------------------------------------ oc.sh seat wait

def halted_record(**halt):
    return live(last_input_uuid="m", quota_halt={"status": "closed", "generation": 1, "rate_limit_type": "seven_day",
                                                 "resets_at": NOW + 3600, **halt},
                owner="gone", state="exited", pending_escalations=["q" * 64])


@pytest.mark.parametrize("record", [
    halted_record(),
    halted_record(status="interrupting") | {"owner": "host", "state": "ready", "native_retry_active": True,
                                            "pending_message_uuids": ["m"], "native_session_state": "running"},
])
def test_seat_wait_on_a_halted_worker_needs_attention(tmp_path, record):
    host = FakeHost(tmp_path, record)
    eid = eid_of()
    done_receipt(host, eid)
    if record["quota_halt"]["status"] == "interrupting":
        # A pending input is not settled merely because a quota interrupt was requested.
        # Observe it once, then supply the native completion that the old fake omitted.
        host.sequence[eid] = [{}, {"native_session_state": "idle", "pending_message_uuids": [],
                                  "native_retry_active": False,
                                  "quota_halt": {**record["quota_halt"], "status": "halted"}}]
    host.incs["q" * 64] = {"category": "quota_halt", "handler": "alert_no_retry", "detail": {"reason": "lockout"},
                           "escalation": {"target": "Dan"}}
    lines = []
    assert oc_claude.wait(eid, host=host, out=lines.append, sleep=nosleep, clock=Clock()) == 4
    assert any(line.startswith(f"⚠️  {eid} NEEDS ATTENTION") for line in lines), lines
    assert any("escalations_pending" in line for line in lines), lines


def test_seat_phase_of_a_resumed_generation_is_not_halted():
    record = halted_record() | {"generation": 2, "owner": "host", "state": "ready", "pending_escalations": []}
    assert oc_claude._seat_phase_typed(record, receipt={"completed": True})[0] == "done"


# --------------------------------------------------- shared notice-delivery helpers (inert CLI/fake clock)

async def launch_fixture(host, tmp_path, role="Manager", **labels):
    row = await host.launch(native_uuid=str(uuid.uuid4()), cwd=str(tmp_path), model="haiku", effort="low",
                            system_prompt="fixture", role=role, labels=labels)
    session = host.sessions[row["native_uuid"]]
    await until(lambda: session.record.get("initialized") and not session.record.get("setting_control_pending"))
    return session


async def quota_tick(host):
    await host.supervisor.tick()
    await asyncio.gather(*host.supervisor.quota_wake.tasks.values())
    await asyncio.sleep(.02)


async def notice_sent(host):
    for _ in range(100):  # fixture observation budget, never a product delivery deadline
        await quota_tick(host)
        checks = host.store.records("quota_checks")
        if checks and all(e["status"] == "sent" for e in checks):
            return checks
    raise AssertionError(host.store.records("quota_checks"))


def input_lines(host, sid, generation=1):
    return [json.loads(x) for x in host.store.path(sid, generation, "stdin").read_bytes().splitlines()
            if json.loads(x)["type"] == "user"]


def test_weekly_halt_arms_nothing_and_claims_no_automatic_recovery(tmp_path):
    async def scenario():
        host, session, clock = await setup(tmp_path, role="worker")
        try:
            mid = await held(session)
            frame(session, {"type": "rate_limit_event", "rate_limit_info": REAL})
            frame(session, {"type": "result", "uuid": "weekly-limit", "is_error": True,
                            "api_error_status": 429, "result": "You've hit your weekly limit",
                            "user_message_uuid": mid, "result_index": 0})
            halt = await halted(host, session)
            assert "nothing resumes it automatically" in halt["authority"]
            assert not host.store.records("quota_checks") and not host.store.records("recoveries")
        finally:
            await cleanup(host)
    asyncio.run(scenario())
