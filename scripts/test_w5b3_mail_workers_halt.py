"""W5-B.3: durable engine-down Mail, independent alarm attempts and both PID 1 halt layers.

All operating-system edges are injected. No test installs sudoers, touches the live halt file or starts a service.
"""
from __future__ import annotations

import ast
import copy
from contextlib import contextmanager
import inspect
import json
import os
from pathlib import Path
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import oc_engine as engine
import oc_steer
import oc_tripwire as tw
from engine.msg import Mail, MailNotLive
from engine.msg import store as msg_store
from engine.room import Room
from engine.seats import Seats
from engine.store import FILE_NAME, Store, StoreError
from test_engine_guards import (
    w2c_engine_tripwire_io,
    w5b3_mail_halt_condition_gaps,
    w5b3_retired_mail_launcher,
)

SCRIPTS = Path(__file__).resolve().parent
T = 1_800_000_000.0
PRIMARY = {"claude": "cc-11111111-1111-4111-8111-111111111111", "opencode": "ses_primary_mail",
           "antigravity": "agy-22222222-2222-4222-8222-222222222222"}


class MailFacts:
    """Only canonical Room lifecycle evidence; no native reader or keeper is needed."""
    def _coverage(self):
        return {}

    def session(self, sid, **kwargs):
        return SimpleNamespace(lifecycle_state="open", phase="waiting", state_at=T, state_source="fixture",
                               end_reason=None, coverage={})


@pytest.fixture
def mailbox(tmp_path, monkeypatch):
    folder = tmp_path / "engine"
    monkeypatch.setenv("OC_ENGINE_DIR", str(folder))
    store = Store.open(folder / FILE_NAME)
    Mail.ensure(store)
    seats = Seats(store)
    seats.hand_over("primary", to=PRIMARY["claude"], title="Manager-Session-101", tell=False, now=T - 100)
    seats.hand_over("inbox", to="ses_covering_inbox", tell=False, now=T - 100)
    with store.write("msg") as tx:
        tx.execute("UPDATE msg_counters SET value=1, text_value='live' WHERE key='cutover_state'")
    meta = MailFacts()
    real_room = Room
    monkeypatch.setattr("engine.room.Room", lambda source: real_room(source, meta=meta))
    monkeypatch.setattr(engine, "MAIL_READBACK_S", 0.0)
    w = SimpleNamespace(store=store, seats=seats, mail=Mail(store, seats, clock=lambda: T),
                        room=Room(store, meta=meta), folder=folder)
    yield w
    store.close()


def notice(w, key, **changes):
    return w.mail.send(**{
        "key": key, "kind": "notice", "sender": "engine", "recipient": "role:primary",
        "body": "Engine health notice.", "authority": "system", "sender_actor": "engine",
        "sender_class": "system", "author_kind": "system_notice", "when": "now", "policy_kinds": ("notice",),
        **changes,
    })


def verdict(*, kind="hung", facts=None, again=False):
    return {"carry": {}, "state": kind or "ok", "kind": kind, "silent_since": T - 600, "reason": "Fixture fault",
            "facts": facts or {}, "last_pass_at": T + 60 if kind is None else None, "pass": 7, "again": again}


def pending_memory(w, *, what="alarm", seq=1, again=False, facts=None, told=False):
    row = notice(w, f"engine-{what}:keeper:{int(T * 1000)}:{seq}")
    slot = {"kind": "hung", "since": T - 600, "opened_at": T, "reason": "Fixture fault", "facts": facts or {},
            "send_seq": seq, "told": {"at": T - 60} if told else None, "pending": None}
    memory = {"outage": slot if what == "alarm" else None, "recovery": slot if what == "recovery" else None}
    due = {"what": what, "outage": slot, "again": again}
    sent = {"outcome": "pending", "message_id": f"M-{row['id']}", "mail_row_id": row["id"], "mail_key": row["key"]}
    engine._settle(memory, due, sent, T)
    return memory, row


def state(w, row, value):
    with w.store.write("msg") as tx:
        tx.execute("UPDATE msg_messages SET state=?, why=? WHERE id=?", (value, "Fixture receipt", row["id"]))


def attempt(w, row, status, *, taken_at=None, write_started_at=None, next_look_at=None):
    with w.store.write("msg") as tx:
        return tx.execute(
            "INSERT INTO msg_attempts(message,n,state,requested_by,worker_boot_id,worker_pid,worker_start_ticks,"
            "worker_unit,taken_at,session,adapter,native_message_id,body_sha,write_started_at,next_look_at) "
            "VALUES (?,1,?,'engine','fixture-boot',123,456,'oc-mail-claude.service',?,?,'claude',?,?,?,?)",
            (row["id"], status, T - 1000 if taken_at is None else taken_at,
             f"cc-attempt-{row['id']}", f"native-{row['id']}", row["body_sha"], write_started_at, next_look_at),
        ).lastrowid


def test_sudoers_has_exactly_three_literal_commands_and_bootstrap_matches_docs():
    text = (SCRIPTS / "sudoers" / "92-oc-mail-workers").read_text()
    effective = " ".join(line.strip().rstrip("\\").strip() for line in text.splitlines()
                         if line.strip() and not line.lstrip().startswith("#"))
    lhs, rhs = effective.split("NOPASSWD:", 1)
    assert lhs.strip() == "@USER@ ALL=(root)"
    assert [part.strip() for part in rhs.split(",")] == [
        f"/usr/bin/systemctl start --no-block {unit}" for unit in engine.MAIL_UNITS]
    assert not any(char in effective for char in "*?[]")
    assert engine.MAIL_SUDOERS_BOOTSTRAP in (SCRIPTS.parent / "docs" / "install.md").read_text()


@pytest.mark.parametrize("present,rc,error", [(False, 0, None), (True, 1, None), (True, 0, OSError("missing sudo"))])
def test_install_preflight_fails_closed_without_sudoers_writes(tmp_path, monkeypatch, capsys, present, rc, error):
    path = tmp_path / "92-oc-mail-workers"
    if present:
        path.write_text("Fixture sudoers")
    monkeypatch.setattr(engine, "MAIL_SUDOERS", path)
    monkeypatch.setattr(engine.os, "getuid", lambda: 1000)
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        if error:
            raise error
        return subprocess.CompletedProcess(argv, rc, "", "Fixture refusal")

    monkeypatch.setattr(engine.subprocess, "run", run)
    assert engine.main(["install"]) == 1
    assert calls == [engine.install_commands()[0]]
    assert calls[0][:6] == ["sudo", "-n", "-l", "/usr/bin/systemctl", "start", "--no-block"]
    assert engine.MAIL_SUDOERS_BOOTSTRAP in capsys.readouterr().err


def test_install_preflight_passes_then_installs_every_unit(tmp_path, monkeypatch):
    path = tmp_path / "92-oc-mail-workers"
    path.write_text("Fixture sudoers")
    monkeypatch.setattr(engine, "MAIL_SUDOERS", path)
    monkeypatch.setattr(engine.os, "getuid", lambda: 1000)
    calls = []
    monkeypatch.setattr(engine.subprocess, "run", lambda argv, **kw: (
        calls.append((argv, kw)) or subprocess.CompletedProcess(argv, 0, "", "")))
    assert engine.main(["install"]) == 0
    assert [argv for argv, _ in calls] == engine.install_commands()
    assert len([argv for argv, _ in calls if argv[2] == "-l"]) == 3
    writes = [argv for argv, _ in calls if argv[2] in ("tee", "chmod")]
    assert all("/etc/systemd/system/" in argv[-1] for argv in writes)
    for argv, kw in calls:
        if argv[2] == "tee" and Path(argv[-1]).name in engine.MAIL_UNITS:
            assert "ConditionPathExists=!/var/lib/oc-tripwire/halt.lock" in kw["input"]


@pytest.mark.parametrize("invocation", [None, "fixture-invocation"])
@pytest.mark.parametrize("explicit_default", [False, True])
@pytest.mark.parametrize("runtime", ["claude", "opencode", "antigravity"])
def test_live_launch_always_uses_system_units(tmp_path, monkeypatch, invocation, explicit_default, runtime):
    path = tmp_path / FILE_NAME
    monkeypatch.setattr(msg_store, "default_store_path", lambda: path)
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    if invocation:
        monkeypatch.setenv("INVOCATION_ID", invocation)
    else:
        monkeypatch.delenv("INVOCATION_ID", raising=False)
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    popen = Mock(side_effect=AssertionError("No live process fallback"))
    monkeypatch.setattr(msg_store.subprocess, "run", run)
    monkeypatch.setattr(msg_store.subprocess, "Popen", popen)
    result = Mail.launch_worker(runtime, store_path=path if explicit_default else None)
    assert result["launched"] is True
    assert run.call_args.args[0] == [
        "sudo", "-n", "/usr/bin/systemctl", "start", "--no-block", f"oc-mail-{runtime}.service"]
    popen.assert_not_called()


@pytest.mark.parametrize("error", [None, OSError("missing systemctl")])
@pytest.mark.parametrize("invocation", [None, "fixture-invocation"])
def test_live_launch_refuses_without_any_fallback(monkeypatch, error, invocation):
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    if invocation:
        monkeypatch.setenv("INVOCATION_ID", invocation)
    else:
        monkeypatch.delenv("INVOCATION_ID", raising=False)
    run = Mock(side_effect=error) if error else Mock(return_value=subprocess.CompletedProcess([], 1, "", "x" * 250))
    monkeypatch.setattr(msg_store.subprocess, "run", run)
    popen = Mock(side_effect=AssertionError("No fallback"))
    monkeypatch.setattr(msg_store.subprocess, "Popen", popen)
    result = Mail.launch_worker("claude")
    assert result["launched"] is False and result["error"] == "systemctl_refused"
    assert result["exit_code"] == (None if error else 1)
    assert len(result["stderr"]) <= 200
    popen.assert_not_called()


def test_isolated_launch_is_detached_and_keeps_store_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    monkeypatch.setattr(msg_store, "default_store_path", lambda: tmp_path / "live" / FILE_NAME)
    popen = Mock(return_value=SimpleNamespace(pid=123))
    monkeypatch.setattr(msg_store.subprocess, "Popen", popen)
    monkeypatch.setattr(msg_store.subprocess, "run", Mock(side_effect=AssertionError("No system unit for test store")))
    path = tmp_path / "isolated" / FILE_NAME
    assert Mail.launch_worker("opencode", store_path=path)["pid"] == 123
    assert popen.call_args.kwargs["start_new_session"] is True
    assert popen.call_args.kwargs["close_fds"] is True
    assert popen.call_args.kwargs["env"]["OC_ENGINE_DIR"] == str(path.parent)


def test_launch_sends_off_and_spawn_injection_precedence(monkeypatch):
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    assert Mail.launch_worker("claude") == {"launched": False, "reason": "sends_off"}
    called = []
    assert Mail.launch_worker("claude", spawn=lambda rt: called.append(rt))["launched"] is True
    assert called == ["claude"]


def test_mail_step_uses_public_launcher_and_preserves_argv_injection(mailbox, monkeypatch):
    from engine.seats.address import Resolved, ResolveStatus
    notice(mailbox, "step")
    runtime = "claude"
    resolved = Resolved(address="role:primary", status=ResolveStatus.LIVE, kind="role",
                        canonical="role:primary", session=PRIMARY[runtime])
    monkeypatch.setattr(mailbox.mail, "_resolve_addr", lambda *a, **kw: resolved)
    launches = []
    monkeypatch.setattr(Mail, "launch_worker", staticmethod(
        lambda rt, **kw: (launches.append((rt, kw)) or {"launched": True})))
    mailbox.mail.step(T)
    assert launches and launches[0][0] == runtime
    assert launches[0][1]["store_path"] == mailbox.store.path
    old_calls = []
    mailbox.mail.spawn = lambda argv, unit_name=None: old_calls.append((argv, unit_name))
    mailbox.mail.step(T)
    launches[-1][1]["spawn"](runtime)
    assert old_calls[0][0][-2:] == ["--runtime", "claude"] and old_calls[0][1] == "oc-mail-claude"
    assert "oc_usage_wake" not in inspect.getsource(Mail.step)


@pytest.mark.parametrize("runtime", ["claude", "opencode", "antigravity"])
def test_engine_down_send_commits_primary_and_immediately_kicks_its_runtime(mailbox, monkeypatch, runtime):
    if runtime != "claude":
        mailbox.seats.hand_over("primary", to=PRIMARY[runtime], title="Manager-Session-101", tell=False, now=T)
    calls = []

    def launch(rt, **kw):
        rows = mailbox.store.read("SELECT * FROM msg_messages")
        assert len(rows) == 1 and rows[0]["state"] == "pending"
        assert rows[0]["recipient"] == "role:primary"
        calls.append(rt)
        state(mailbox, rows[0], "delivered")
        return {"launched": True}

    monkeypatch.setattr(Mail, "launch_worker", staticmethod(launch))
    monkeypatch.setattr(oc_steer, "run_manager", Mock(side_effect=AssertionError("No native fallback")))
    monkeypatch.setattr(engine, "unit_state", Mock(side_effect=AssertionError("No keeper dependency")))
    key = f"engine-alarm:keeper:{int(T * 1000)}:1"
    result = engine.send("Engine is stopped.", key=key)
    assert result["outcome"] == "delivered" and result["worker_launch"] == {"launched": True}
    assert calls == [runtime] and result["mail_key"] == key
    assert result["message_id"] == f"M-{result['mail_row_id']}"
    row = mailbox.store.read("SELECT * FROM msg_messages")[0]
    assert [row[k] for k in ("sender", "authority", "sender_actor", "sender_class", "author_kind", "kind", "when")] == [
        "engine", "system", "engine", "system", "system_notice", "notice", "now"]
    assert json.loads(row["policy_kinds"]) == ["notice"]


def test_no_primary_holder_still_commits_pending_without_native_fallback(mailbox, monkeypatch):
    with mailbox.store.write("seats") as tx:
        tx.execute("UPDATE seats_tenures SET state='ended', ended_at=? WHERE role='primary'", (T,))
    launch = Mock(side_effect=AssertionError("No holder to kick"))
    monkeypatch.setattr(Mail, "launch_worker", launch)
    result = engine.send("Still owed to the primary.", key="engine-alarm:keeper:1:1")
    assert result["outcome"] == "pending" and result["detail"] == "no_primary_holder_to_kick"
    assert mailbox.store.read("SELECT state FROM msg_messages")[0]["state"] == "pending"
    launch.assert_not_called()


@pytest.mark.parametrize("live", [False, True])
def test_send_fails_closed_on_live_gate_or_unreadable_store(mailbox, monkeypatch, live):
    if live:
        monkeypatch.setattr(Store, "open", Mock(side_effect=StoreError("store unavailable")))
    else:
        with mailbox.store.write("msg") as tx:
            tx.execute("UPDATE msg_counters SET value=0 WHERE key='cutover_state'")
    launch = Mock(side_effect=AssertionError("No launch on refusal"))
    monkeypatch.setattr(Mail, "launch_worker", launch)
    result = engine.send("An engine notice.", key="engine-alarm:keeper:1:1")
    assert result["outcome"] == "refused" and result["code"] == 1 and result["mail_row_id"] is None
    assert mailbox.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == 0


def test_send_pending_readback_is_bounded_and_idempotent(mailbox, monkeypatch):
    launch = Mock(return_value={"launched": False, "error": "systemctl_refused", "exit_code": 1})
    monkeypatch.setattr(Mail, "launch_worker", launch)
    first = engine.send("Pending notice.", key="engine-alarm:keeper:1:1")
    second = engine.send("Pending notice.", key="engine-alarm:keeper:1:1")
    assert first["outcome"] == second["outcome"] == "pending"
    assert first["mail_row_id"] == second["mail_row_id"]
    assert mailbox.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == 1
    assert first["worker_launch"]["error"] == "systemctl_refused"


def test_readback_clamps_even_an_injected_budget_to_ten_seconds(mailbox, monkeypatch):
    monkeypatch.setattr(Mail, "launch_worker", staticmethod(lambda runtime: {"launched": True}))
    monkeypatch.setattr(engine, "MAIL_READBACK_S", 100.0)
    clock = [0.0]
    monkeypatch.setattr(engine.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(engine.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))
    result = engine.send("A pending notice.", key="engine-alarm:keeper:1:1")
    assert result["outcome"] == "pending" and 9.9 <= clock[0] <= 10.0


def test_send_reports_a_returned_receipt_without_claiming_delivery(mailbox, monkeypatch):
    def launch(runtime):
        row = mailbox.store.read("SELECT * FROM msg_messages")[0]
        state(mailbox, row, "returned")
        return {"launched": True}

    monkeypatch.setattr(Mail, "launch_worker", staticmethod(launch))
    result = engine.send("A notice that cannot be delivered.", key="engine-alarm:keeper:1:1")
    assert result["outcome"] == "returned" and result["mail_row_id"] is not None


def test_advance_is_pure_and_sequences_escalations_and_symmetric_recovery(monkeypatch):
    monkeypatch.setattr(Store, "reader", Mock(side_effect=AssertionError("advance is pure")))
    monkeypatch.setattr(Store, "open", Mock(side_effect=AssertionError("advance is pure")))
    initial = {}
    memory, due = engine.advance(T, verdict(), initial)
    assert initial == {} and due["outage"]["send_seq"] == 1 and due["outage"]["pending"] is None
    assert engine._mail_key("keeper", due) == f"engine-alarm:keeper:{int(T * 1000)}:1"
    engine._settle(memory, due, {"outcome": "delivered"}, T)
    newer, escalation = engine.advance(T + 60, verdict(again=True), memory)
    assert memory["outage"]["send_seq"] == 1 and newer["outage"]["send_seq"] == 2
    assert engine._mail_key("keeper", escalation).endswith(":2")
    recovered, recovery = engine.advance(T + 120, verdict(kind=None), newer)
    assert recovered["outage"] is None
    assert recovery["outage"]["send_seq"] == 1 and recovery["outage"]["pending"] is None
    assert engine._mail_key("keeper", recovery) == f"engine-recovery:keeper:{int(T * 1000)}:1"


@pytest.mark.parametrize("what", ["alarm", "recovery"])
def test_pending_never_lies_about_delivery_or_baselines(mailbox, what):
    memory, row = pending_memory(mailbox, what=what, facts={"leaks": 80})
    slot = memory["outage" if what == "alarm" else "recovery"]
    assert slot["told"] is None and "count_told" not in memory and "last_alarm" not in memory
    _, due = engine.advance(T + 60, verdict(kind="hung" if what == "alarm" else None, again=True), memory)
    assert due is None
    state(mailbox, row, "delivered")
    engine._reconcile_pending(memory, T + 60, patience=0.1, dry_run=False)
    if what == "alarm":
        assert memory["outage"]["pending"] is None and memory["outage"]["told"]["outcome"] == "delivered"
        assert memory["count_told"]["count"] == 80
    else:
        assert memory["recovery"] is None and memory["last_recovery"]["outcome"] == "delivered"


@pytest.mark.parametrize("what", ["alarm", "recovery"])
@pytest.mark.parametrize("again", [False, True])
def test_returned_attempt_owes_exact_next_sequence(mailbox, what, again):
    memory, row = pending_memory(mailbox, what=what, seq=2, again=again, told=again)
    state(mailbox, row, "returned")
    engine._reconcile_pending(memory, T + 60, patience=0.1, dry_run=False)
    slot = memory["outage" if what == "alarm" else "recovery"]
    assert slot["send_seq"] == 3 and slot["pending"] is None
    newer, due = engine.advance(T + 60, verdict(kind="hung" if what == "alarm" else None, again=again), memory)
    assert due is not None and due["outage"]["send_seq"] == 3
    assert engine._mail_key("keeper", due).endswith(":3")
    assert newer["last_failure"]["outcome"] == "returned"


@pytest.mark.parametrize("status", ["pending", "delivering", "held"])
def test_pending_rekick_after_sixty_seconds_never_adds_a_row(mailbox, monkeypatch, status):
    memory, row = pending_memory(mailbox)
    state(mailbox, row, status)
    calls = []
    monkeypatch.setattr(Mail, "launch_worker", staticmethod(lambda runtime: calls.append(runtime) or {"launched": True}))
    engine._reconcile_pending(memory, T + 59, patience=0.1, dry_run=False)
    assert calls == []
    engine._reconcile_pending(memory, T + 60, patience=0.1, dry_run=True)
    assert calls == []
    engine._reconcile_pending(memory, T + 60, patience=0.1, dry_run=False)
    engine._reconcile_pending(memory, T + 61, patience=0.1, dry_run=False)
    assert calls == ["claude"]
    assert memory["outage"]["pending"]["last_kick_at"] == T + 60
    assert mailbox.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == 1


@pytest.mark.parametrize("error", [StoreError("locked"), OSError("unreadable"), __import__("sqlite3").OperationalError("busy")])
def test_reconcile_store_error_preserves_pending_byte_for_byte(mailbox, monkeypatch, error):
    memory, _ = pending_memory(mailbox)
    pending = copy.deepcopy(memory["outage"]["pending"])
    monkeypatch.setattr(Room, "mail_get", Mock(side_effect=error))
    engine._reconcile_pending(memory, T + 120, patience=0.1, dry_run=False)
    assert memory["outage"]["pending"] == pending
    assert memory["last_failure"]["detail"].startswith("pending_check_store_error: ")
    assert engine.advance(T + 120, verdict(again=True), memory)[1] is None


@pytest.mark.parametrize("population", ["leaks", "native"])
def test_check_reconciles_every_pending_escalation_before_both_judges(mailbox, monkeypatch, population):
    facts = {"leaks": 80} if population == "leaks" else {"open": ["native:a", "native:b"]}
    prior, row = pending_memory(mailbox, seq=2, again=True, facts=facts, told=True)
    if population == "native":
        prior["outage"]["kind"] = "unreviewed"
    job = next(j for j in engine.JOBS if j.unit == ("claude-host" if population == "leaks" else "native-surface"))
    memory = {"jobs": {job.unit: prior}}
    state(mailbox, row, "delivered")
    monkeypatch.setattr(engine, "JOBS", (job,))
    monkeypatch.setattr(engine, "recall", lambda: memory)
    monkeypatch.setattr(engine, "remember", lambda new: None)
    monkeypatch.setattr(engine, "_alone", lambda: __import__("contextlib").nullcontext(True))
    monkeypatch.setattr(engine, "_halt", lambda: None)
    monkeypatch.setattr(engine, "keeper_reading", lambda **kw: {})
    real_judge = engine.judge_jobs
    observations = []

    def keeper_judge(now, unit, reading, halt, known):
        settled = known["jobs"][job.unit]
        assert settled["outage"]["pending"] is None
        assert (settled["count_told"]["count"] == 80 if population == "leaks"
                else settled["keys_told"]["keys"] == ["native:a", "native:b"])
        observations.append("keeper")
        return verdict(kind=None)

    def jobs_judge(now, readings, halt, known):
        assert known[job.unit]["outage"]["pending"] is None
        observations.append("jobs")
        return real_judge(now, readings, halt, known)

    monkeypatch.setattr(engine, "judge", keeper_judge)
    monkeypatch.setattr(engine, "judge_jobs", jobs_judge)
    monkeypatch.setattr(engine, "send", Mock(side_effect=AssertionError("No duplicate sequence 3 escalation")))
    if population == "leaks":
        answer = {"ok": True, "processes": 90, "live": 10, "overdue": 0, "ineligible": 0, "ineligible_overdue": 0}
    else:
        answer = {"items": [{"key": k, "say": "Review fixture"} for k in facts["open"]], "unread": []}
    result = engine.check(T + 60, world={"unit": {}, "jobs": {job.unit: {"answer": answer}}})
    assert observations == ["keeper", "jobs"] and result["jobs_sent"] is None
    assert result["memory"]["jobs"][job.unit]["outage"]["send_seq"] == 2


@pytest.mark.parametrize("population", ["leaks", "native"])
def test_late_reconciliation_mutant_reproduces_duplicate_escalation(mailbox, monkeypatch, population):
    """Moving reconciliation below the judges really requests sequence 3; the production ordering prevents it."""
    facts = {"leaks": 80} if population == "leaks" else {"open": ["native:a", "native:b"]}
    memory, row = pending_memory(mailbox, seq=2, again=True, facts=facts, told=True)
    unit = "claude-host" if population == "leaks" else "native-surface"
    job = next(j for j in engine.JOBS if j.unit == unit)
    memory["outage"]["kind"] = "down" if population == "leaks" else "unreviewed"
    memory["trouble_since"] = T - 3600
    if population == "leaks":
        memory["count_told"] = {"count": 40, "basis": "leaks", "at": T - 60, "told": True}
        answer = {"ok": True, "processes": 90, "live": 10, "overdue": 0, "ineligible": 0, "ineligible_overdue": 0}
    else:
        memory["keys_told"] = {"keys": ["native:a"], "at": T - 60}
        answer = {"items": [{"key": k, "say": "Review fixture"} for k in facts["open"]], "unread": []}
    seen = {"answer": answer}
    stale = engine._job_verdict(T + 60, job, seen, None, memory)
    assert stale["again"] is True
    state(mailbox, row, "delivered")
    engine._reconcile_pending(memory, T + 60, patience=0.1, dry_run=False)
    current = engine._job_verdict(T + 60, job, seen, None, memory)
    assert not current.get("again")
    monkeypatch.setattr(engine, "JOBS", (job,))
    calls = []
    monkeypatch.setattr(engine, "send", lambda text, **kw: calls.append(kw["key"]) or {"outcome": "delivered"})
    engine._tell_jobs(T + 60, {unit: stale}, {unit: memory}, dry_run=False, patience=0.1)
    assert len(calls) == 1 and calls[0].endswith(":3")


def test_keeper_pending_is_reconciled_before_keeper_judge(mailbox, monkeypatch):
    memory, row = pending_memory(mailbox, seq=2, again=True, facts={"leaks": 80}, told=True)
    state(mailbox, row, "delivered")
    monkeypatch.setattr(engine, "recall", lambda: memory)
    monkeypatch.setattr(engine, "remember", lambda new: None)
    monkeypatch.setattr(engine, "_alone", lambda: __import__("contextlib").nullcontext(True))
    monkeypatch.setattr(engine, "_halt", lambda: None)
    monkeypatch.setattr(engine, "keeper_reading", lambda **kw: {})
    monkeypatch.setattr(engine, "JOBS", ())

    def judge(now, unit, reading, halt, known):
        assert known["outage"]["pending"] is None and known["count_told"]["count"] == 80
        return verdict()

    monkeypatch.setattr(engine, "judge", judge)
    monkeypatch.setattr(engine, "send", Mock(side_effect=AssertionError("No duplicate keeper send")))
    result = engine.check(T + 60, world={"unit": {}, "jobs": {}})
    assert result["sent"] is None


def test_per_job_sends_have_independent_keys_pending_and_deterministic_order(monkeypatch):
    jobs = (engine.Job("job-a", "Fixture A"), engine.Job("job-b", "Fixture B"))
    monkeypatch.setattr(engine, "JOBS", jobs)
    calls = []

    def send(text, *, key, **kw):
        calls.append(key)
        return {"outcome": "pending", "message_id": f"M-{len(calls)}", "mail_row_id": len(calls), "mail_key": key}

    monkeypatch.setattr(engine, "send", send)
    memory, told, sent = engine._tell_jobs(T, {"job-b": verdict(), "job-a": verdict()}, {},
                                         dry_run=False, patience=0.1)
    assert told == [("job-a", "alarm"), ("job-b", "alarm")]
    assert calls == [f"engine-alarm:{j.unit}:{int(T * 1000)}:1" for j in jobs]
    assert [s["unit"] for s in sent] == ["job-a", "job-b"]
    assert memory["job-a"]["outage"]["pending"]["mail_row_id"] == 1
    assert memory["job-b"]["outage"]["pending"]["mail_row_id"] == 2


@pytest.mark.parametrize("refused_index", [0, 1])
def test_check_checks_refused_across_every_job_result(monkeypatch, refused_index):
    jobs = (engine.Job("job-a", "Fixture A"), engine.Job("job-b", "Fixture B"))
    monkeypatch.setattr(engine, "JOBS", jobs)
    monkeypatch.setattr(engine, "recall", lambda: {})
    monkeypatch.setattr(engine, "remember", lambda new: None)
    monkeypatch.setattr(engine, "_alone", lambda: __import__("contextlib").nullcontext(True))
    monkeypatch.setattr(engine, "_halt", lambda: None)
    monkeypatch.setattr(engine, "keeper_reading", lambda **kw: {})
    monkeypatch.setattr(engine, "judge", lambda *args: verdict(kind=None))
    monkeypatch.setattr(engine, "judge_jobs", lambda *args: {j.unit: verdict() for j in jobs})
    calls = []

    def send(text, **kwargs):
        index = len(calls)
        calls.append(kwargs)
        return {"outcome": "refused" if index == refused_index else "delivered"}

    monkeypatch.setattr(engine, "send", send)
    result = engine.check(T, world={"unit": {}, "jobs": {}})
    assert result["owed"] is True and len(calls) == 2


@pytest.mark.parametrize("status", ["pending", "delivered", "returned"])
def test_mail_commit_never_calls_delivery_hook_for_admission(mailbox, status):
    row = notice(mailbox, "commit")
    state(mailbox, row, status)
    dispatch, delivered = Mock(), Mock()
    identity = {"sender": "engine", "authority": "system", "sender_actor": "engine",
                "sender_class": "system", "author_kind": "system_notice"}
    oc_steer._mail_commit(mailbox.store, mailbox.mail, recipient="role:primary", text="Probe.", kind="notice",
                          when="now", program=None, about=None, repeats=None, key="commit", identity=identity,
                          on_dispatch=dispatch, on_delivered=delivered)
    assert dispatch.call_count == (1 if status == "pending" else 0)
    delivered.assert_not_called()


def test_room_mail_health_one_snapshot_and_exact_fault_predicates(mailbox, monkeypatch):
    overdue = notice(mailbox, "overdue")
    legacy = notice(mailbox, "legacy", legacy=True)
    with mailbox.store.write("seats") as tx:
        tx.execute("UPDATE seats_tenures SET state='ended', ended_at=? WHERE role='inbox'", (T,))
    unheld = notice(mailbox, "unheld", recipient="role:inbox")
    idle = notice(mailbox, "idle", when="idle")
    with mailbox.store.write("msg") as tx:
        tx.execute("UPDATE msg_messages SET created_at=? WHERE id IN (?,?,?,?)",
                   (T - 901, overdue["id"], legacy["id"], unheld["id"], idle["id"]))
    stuck = notice(mailbox, "stuck")
    fallback_stuck = notice(mailbox, "fallback-stuck")
    recent_write = notice(mailbox, "recent-write")
    overdue_probe = notice(mailbox, "overdue-probe")
    parked = notice(mailbox, "parked")
    future = notice(mailbox, "future")
    grace = notice(mailbox, "grace")
    attempt(mailbox, stuck, "sending", write_started_at=T - 601)
    attempt(mailbox, fallback_stuck, "sending", taken_at=T - 601)
    attempt(mailbox, recent_write, "sending", write_started_at=T - 599)
    attempt(mailbox, overdue_probe, "uncertain", next_look_at=T - 601)
    attempt(mailbox, parked, "uncertain")
    attempt(mailbox, future, "uncertain", next_look_at=T + 1)
    attempt(mailbox, grace, "uncertain", next_look_at=T - 599)
    for row in (overdue_probe, parked, future, grace):
        state(mailbox, row, "uncertain")
    snapshots = []
    original = mailbox.store.read_snapshot

    @contextmanager
    def snapshot():
        snapshots.append(True)
        with original() as snap:
            yield snap

    monkeypatch.setattr(mailbox.store, "read_snapshot", snapshot)
    before = mailbox.store.read("SELECT COUNT(*) FROM engine_events")[0][0]
    answer = mailbox.room.mail_health(now=T)
    data = engine._mail_data(answer)
    assert snapshots == [True]
    assert [r["id"] for r in data["overdue_pending"]] == [overdue["id"]]
    assert [r["message"] for r in data["stuck_sending"]] == [stuck["id"], fallback_stuck["id"]]
    assert [r["message"] for r in data["actionable_uncertain"]] == [overdue_probe["id"]]
    assert data["durable_uncertain_count"] == 2
    assert mailbox.store.read("SELECT COUNT(*) FROM engine_events")[0][0] == before


@pytest.mark.parametrize("fault", ["overdue_pending", "stuck_sending", "actionable_uncertain", "failed_units", None])
def test_mail_health_answer_alarms_only_on_actionable_faults(mailbox, monkeypatch, fault):
    health = {"overdue_pending": [], "stuck_sending": [], "actionable_uncertain": [], "durable_uncertain_count": 23}
    if fault and fault != "failed_units":
        health[fault] = [{"id": 7}]
    monkeypatch.setattr(Room, "mail_health", lambda self: self._answer(data=health, coverage={}))
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        failed = fault == "failed_units" and argv[-1] == engine.MAIL_UNITS[0]
        return subprocess.CompletedProcess(argv, 0 if failed else 1, "failed\n" if failed else "inactive\n", "")

    monkeypatch.setattr(engine.subprocess, "run", run)
    job = next(j for j in engine.JOBS if j.unit == "mail-health")
    assert job.every == 60 and job.answers in engine.WATCHDOG_ANSWERS
    result = engine.answer(job)
    assert result["ok"] is (fault is None) and result["durable_uncertain_count"] == 23
    assert calls == [["systemctl", "is-failed", unit] for unit in engine.MAIL_UNITS]


def test_mail_health_unreadable_room_is_unknown_not_green(mailbox, monkeypatch):
    monkeypatch.setattr(Room, "mail_health", Mock(side_effect=StoreError("unreadable")))
    result = engine.answer(next(j for j in engine.JOBS if j.unit == "mail-health"))
    assert result["ok"] is False and result["state"] == "unknown" and "off" not in result


def test_mail_health_nonraising_error_envelope_and_unreadable_unit_are_unknown(mailbox, monkeypatch):
    job = next(j for j in engine.JOBS if j.unit == "mail-health")
    monkeypatch.setattr(Room, "mail_health", lambda self: self._answer(
        data={"state": "unknown"}, coverage={"store": "silent"}, error=("unknown_coverage", "Fixture failure")))
    assert engine.answer(job)["state"] == "unknown"
    monkeypatch.setattr(Room, "mail_health", lambda self: self._answer(data={
        "overdue_pending": [], "stuck_sending": [], "actionable_uncertain": [], "durable_uncertain_count": 0},
        coverage={}))
    monkeypatch.setattr(engine.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "no bus"))
    assert engine.answer(job)["state"] == "unknown"


def test_two_pid1_layers_and_both_protections_removed(monkeypatch):
    """Executable PID 1 model: test command outcomes and ExecStart counts, not a live machine drill."""
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    observed = SimpleNamespace(masked=False, condition=False, halt=True, runs=0, condition_result=None)

    def systemd(argv, **kwargs):
        assert argv == ["sudo", "-n", "/usr/bin/systemctl", "start", "--no-block", "oc-mail-claude.service"]
        if observed.masked:
            return subprocess.CompletedProcess(argv, 1, "", "Unit oc-mail-claude.service is masked.")
        if observed.condition and observed.halt:
            observed.condition_result = {"ConditionResult": "no", "ActiveState": "inactive", "ExecMainStartTimestamp": 0}
        else:
            observed.runs += 1
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(msg_store.subprocess, "run", systemd)
    assert Mail.launch_worker("claude")["launched"] is True and observed.runs == 1
    observed.runs = 0
    observed.masked = True
    assert Mail.launch_worker("claude")["error"] == "systemctl_refused" and observed.runs == 0
    observed.masked = False
    observed.condition = True
    assert Mail.launch_worker("claude")["exit_code"] == 0 and observed.runs == 0
    assert observed.condition_result == {"ConditionResult": "no", "ActiveState": "inactive", "ExecMainStartTimestamp": 0}


def test_pause_masks_after_stop_freeze_and_restore_unmasks_first(tmp_path, monkeypatch):
    from test_oc_tripwire import make_cfg
    cfg = make_cfg(tmp_path, timers={"system": ["oc-engine", "oc-mail-claude"], "user": []})
    calls = []
    monkeypatch.setattr(tw, "unit_states", lambda cfg, scope, units: {u: "active" for u in units})
    monkeypatch.setattr(tw, "systemctl", lambda cfg, scope, *args: (
        calls.append((scope, *args)) or subprocess.CompletedProcess(args, 0, "", "")))
    paused = tw.pause_timers(cfg, dry_run=False)
    assert calls[-1] == ("system", "mask", "--runtime", *engine.MAIL_UNITS)
    assert set(paused["masked"]) == set(engine.MAIL_UNITS)
    assert paused["commands"][-1] == "systemctl mask --runtime " + " ".join(engine.MAIL_UNITS)
    calls.clear()
    tw.restore_timers(cfg, paused)
    assert calls[0] == ("system", "unmask", "--runtime", *engine.MAIL_UNITS)
    assert any(c[1] == "thaw" for c in calls[1:]) and any(c[1] == "start" for c in calls[1:])
    calls.clear()
    drill = tw.pause_timers(cfg, dry_run=True)
    assert calls == [] and drill["masked"] == []


@pytest.mark.parametrize("drill", [False, True])
def test_halt_lock_is_atomic_before_freeze_and_drill_never_touches_it(tmp_path, monkeypatch, drill):
    from test_oc_tripwire import make_cfg
    cfg = make_cfg(tmp_path, drill={"scope_pid": os.getpid()} if drill else {})
    cfg.drill = drill
    Path(cfg.state_dir, "incidents").mkdir(parents=True, exist_ok=True)
    lock = tmp_path / "gate" / "halt.lock"
    monkeypatch.setattr(tw, "HALT_LOCK", str(lock))
    events = []
    real_write = tw.write_atomic

    def write(path, data, mode=0o644):
        if str(path) == str(lock):
            events.append("lock")
        return real_write(path, data, mode)

    def freeze(*args, **kwargs):
        events.append("freeze")
        assert lock.exists() is (not drill)
        return [], {}

    monkeypatch.setattr(tw, "write_atomic", write)
    monkeypatch.setattr(tw, "freeze", freeze)
    monkeypatch.setattr(tw, "pause_timers", lambda cfg, dry_run: events.append(("pause", dry_run)) or {})
    monkeypatch.setattr(tw.threading, "Thread", lambda **kw: SimpleNamespace(start=lambda: None))
    watcher = tw.Watcher.__new__(tw.Watcher)
    watcher.cfg, watcher.incident, watcher.lock = cfg, None, threading.RLock()
    watcher.log, watcher.save = lambda *args: None, lambda *args: None
    watcher.zone_for = lambda trips: []
    watcher.trip([{"path": "Fixture sentinel", "how": "Fixture loss", "at_epoch": T, "at": "Fixture time"}])
    assert events == (["freeze", ("pause", True)] if drill else ["lock", "freeze", ("pause", False)])
    if drill:
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("Existing real halt must survive a drill resume")
    monkeypatch.setattr(tw, "place", lambda cfg: [])
    tw.resume(cfg, kill_culprits=False, force=True)
    assert lock.exists() is drill
    if drill:
        assert lock.read_text() == "Existing real halt must survive a drill resume"


def test_c23_static_guards_cover_mail_launch_private_halt_and_all_units():
    assert w5b3_retired_mail_launcher(SCRIPTS / "engine" / "msg") == []
    assert w2c_engine_tripwire_io(SCRIPTS / "engine") == []
    assert w5b3_mail_halt_condition_gaps(SCRIPTS / "systemd") == []
    tree = ast.parse(inspect.getsource(engine.advance))
    assert not any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in ast.walk(tree))
