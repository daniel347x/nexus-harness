"""Neon Piece 2 standing seats (contract [ap:IA22MR] §4 + [ap:483727] + [ap:17JJDA] + [ap:6SEDIG]):
Q4 standing launch mode, RealStarter --standing-role, CLI --to agy-… liveness validation,
recurring wake & busy-holder retry (clock arrival retry + batch role-relay retry),
oc_inbox_agent agy- target/guard/session_of, standing-role agy- steer routing,
warm-restart / resume / unknown / stop+close+hand-over lifecycle, and pick_standing capability gate.
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
import types
from types import SimpleNamespace
import uuid

import pytest

import oc_agy
import oc_backend
import oc_doorbell
import oc_inbox_agent as inbox
import oc_receipt
import oc_seat
import oc_seat_posture as posture
import oc_socket_wait
import oc_standing as standing
import oc_steer
from engine.door import AgyAdapter, Door
from engine.seats import Refused, Seats, batch, clock, handover, load as load_roles, queue, recover
from engine.store import Store

T0 = 1_800_000_000.0
M = 60.0
ALIAS = "quick-neon-xhigh"
AGY1 = "agy-11111111-2222-4333-8444-555555555551"
AGY2 = "agy-11111111-2222-4333-8444-555555555552"
PRIMARY = "cc-99999999-2222-4333-8444-555555555559"


def ready_agy_record(eid: str = AGY1, *, role: str = "worker", standing_role: str | None = "allocator",
                     generation: int = 1, **extra) -> dict:
    labels = {"kind": "seat", "quick": True}
    if standing_role:
        labels.update(standing_role=standing_role, result_required="false")
    record = {
        "execution_id": eid,
        "host_uuid": eid[4:],
        "backend": "antigravity",
        "role": role,
        "agent": ALIAS,
        "model": "gemini-4-neon",
        "effort": "xhigh",
        "owner": "owned",
        "state": "ready",
        "phase": "done",
        "ready": True,
        "setup_complete": True,
        "choices": {"verified": True, "model": "gemini-4-neon", "effort": "xhigh"},
        "durability": "verified",
        "own_turn": "idle",
        "active_response": None,
        "pending_inputs": [],
        "pending_message_uuids": [],
        "wake_pending": False,
        "tasks": {"coverage": "observed", "items": []},
        "generation": generation,
        "native_session_id": f"native-{eid[-4:]}",
        "last_input_uuid": "u0",
        "labels": labels,
        "delivery": {"hook_coverage": "observed", "required_incomplete": False, "results": []},
    }
    record.update(extra)
    return record


class MultiAgyHost:
    """In-memory Antigravity host supporting multiple executions, only_if_idle SendBusy, resume, and close."""

    def __init__(self, *records: dict, only_if_idle: bool = True):
        self.health = {
            "protocol_version": 1,
            "antigravity_interface": 1,
            "antigravity_send_only_if_idle": 1 if only_if_idle else 0,
            "antigravity_warm_adoption": True,
            "antigravity_native_resume": 1,
            "antigravity_operations": ["launch", "send", "state", "list", "receipt", "context", "close", "resume"],
        }
        self.records: dict[str, dict] = {r["execution_id"]: copy.deepcopy(r) for r in records}
        self.receipts: dict[tuple[str, str], dict] = {}
        self.calls: list[tuple[str, dict]] = []
        self.sends: list[dict] = []
        self.busy_on_send: set[str] = set()

    def call(self, method, operation=None, **params):
        assert method == "antigravity", f"unexpected host method {method!r}"
        self.calls.append((operation, copy.deepcopy(params)))
        eid = params.get("execution_id")
        if operation == "state":
            rec = self.records.get(eid)
            return copy.deepcopy(rec) if rec is not None else None
        if operation == "receipt":
            rec = self.receipts.get((eid, params.get("message_uuid")))
            return copy.deepcopy(rec) if rec is not None else None
        if operation == "resume":
            rec = self.records[eid]
            rec.update(owner="owned", state="ready", phase="done", ready=True, setup_complete=True,
                       choices={"verified": True}, own_turn="idle", active_response=None,
                       generation=int(rec["generation"]) + 1)
            return copy.deepcopy(rec)
        if operation == "close":
            rec = self.records[eid]
            rec.update(owner="gone", state="closed", phase="attention", ready=False)
            return {"execution_id": eid, "closed": True, "owner": "gone", "process_absent": True, "lock_held": False}
        if operation == "send":
            rec = self.records[eid]
            if params.get("only_if_idle") and (eid in self.busy_on_send or rec.get("own_turn") != "idle"):
                raise oc_backend.SeatBusy("busy", "own_turn")
            mid = params["message_uuid"]
            key = (eid, mid)
            if key in self.receipts:
                return copy.deepcopy(self.receipts[key])
            receipt = {
                "execution_id": eid,
                "generation": params["generation"],
                "message_uuid": mid,
                "original": params["original"],
                "submitted": params["submitted"],
                "consumed": True,
                "completed": True,
                "status": "completed",
            }
            self.receipts[key] = receipt
            self.sends.append(copy.deepcopy(params))
            rec["last_input_uuid"] = mid
            return copy.deepcopy(receipt)
        raise AssertionError(f"unexpected Antigravity op {operation!r}")


class LaunchRecordingHost:
    """Recording host for Q4 standing launch tests (permits omitted result_boundary)."""

    health = {"protocol_version": 1, "antigravity_interface": 1, "antigravity_send_only_if_idle": 1}

    def __init__(self):
        self.calls, self.rows, self.receipts, self.writes = [], {}, {}, []
        self.preload_failures = 0

    def call(self, method, **params):
        assert method == "antigravity"
        op = params.pop("operation")
        self.calls.append((op, copy.deepcopy(params)))
        if op == "launch":
            assert "role" not in params   # Q4: no host role param; host records worker
            eid = "agy-" + params["host_uuid"]
            rec = {
                **params, "execution_id": eid, "host_uuid": params["host_uuid"], "generation": 1,
                "backend": "antigravity", "role": "worker", "phase": "done", "state": "ready",
                "ready": True, "setup_complete": True, "choices": {"verified": True},
                "native_session_id": f"native-{eid[-4:]}", "owner": "owned", "durability": "verified",
                "own_turn": "idle", "active_response": None, "pending_inputs": [],
                "pending_message_uuids": [], "last_input_uuid": None, "wake_pending": False,
                "tasks": {"coverage": "observed", "items": []},
                "delivery": {"hook_coverage": "observed", "required_incomplete": False, "results": []},
            }
            if self.preload_failures > 0:
                self.preload_failures -= 1
                witness = {"pid": 900 + self.preload_failures, "start_ticks": "fixture"}
                run_dir = "/fixture/" + params["host_uuid"]
                rec.update(ready=False, phase="attention", owner="gone", state="setup failed",
                           run_dir=run_dir, process_witness=witness,
                           owner_evidence={"process_witness": witness, "generation": 1, "run_dir": run_dir,
                                           "process_checked": True, "process_absent": True, "lock_held": False},
                           start_failure={"code": "mcp_preload_failed", "never_written": True, "closed": True})
            self.rows[eid] = rec
            return copy.deepcopy(rec)
        if op == "list":
            return [copy.deepcopy(r) for r in self.rows.values()]
        eid = params["execution_id"]
        if op == "state":
            rec = self.rows.get(eid)
            return copy.deepcopy(rec) if rec is not None else None
        if op == "receipt":
            rec = self.receipts.get((eid, params["message_uuid"]))
            return copy.deepcopy(rec) if rec is not None else None
        if op == "send":
            rec = {**params, "status": "completed", "consumed": True, "completed": True}
            self.receipts[(eid, params["message_uuid"])] = rec
            self.writes.append(copy.deepcopy(params))
            self.rows[eid]["last_input_uuid"] = params["message_uuid"]
            return copy.deepcopy(rec)
        raise AssertionError(op)


@pytest.fixture
def launch_host(monkeypatch):
    fake = LaunchRecordingHost()
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: fake)
    composer = types.ModuleType("claude_headless.antigravity")
    composer.compose_quick_worker_prompt = lambda agent, **kw: {
        "text": "Doctrine\nOverlay\n", "kind": "antigravity-quick-worker", "prompt_sha256": "1" * 64,
        "sources": [{"path": str(kw["source"]), "sha256": "2" * 64}], "warnings": [], "drift": [],
    }
    monkeypatch.setitem(sys.modules, "claude_headless.antigravity", composer)
    for name, value in {
        "SocketRunNumber": lambda socket: None,
        "armed_commitment": lambda socket: None,
        "oc_status": lambda: (True, {}),
        "oc_sessions": lambda: [],
        "claude_busy_on_socket": lambda socket: [],
        "claude_sessions_on_socket": lambda socket: [],
        "manager_session": lambda: "361",
        "conductor_of": lambda program: None,
        "program_title_source": lambda socket: ("Inbox-001", "", ""),
        "quiet_socket_read": lambda socket: ("Inbox-001", "", ""),
        "seal_warning": lambda program: None,
        "resolve_maps": lambda maps: maps,
    }.items():
        monkeypatch.setattr(oc_seat, name, value)
    monkeypatch.setattr(oc_socket_wait, "read_socket", lambda socket: "Standing page note")
    monkeypatch.setattr(oc_doorbell, "identify_caller", lambda *a, **k: (None, None))
    return fake


# ------------------------------------------------------------------ 1 · Q4 standing launch mode

def test_q4_standing_launch_mode_sets_standing_labels_and_omits_result_boundary(launch_host, capsys):
    rc = oc_seat.main([
        "quick", "--agent", ALIAS, "--socket", "[ap:INBX01]", "--row", "MGR_TOOL.inbox",
        "--title", "Inbox-001", "--target", "0.3", "--standing-role", "inbox", "--no-wait", "--json",
    ])
    assert rc == 0
    receipt = oc_receipt.read_receipt(capsys.readouterr().out)
    eid = receipt["session"]
    assert eid.startswith("agy-")
    row = launch_host.rows[eid]
    labels = row["labels"]
    assert row["role"] == "worker"
    assert labels["standing_role"] == "inbox"
    assert labels["result_required"] == "false"
    assert labels["kind"] == "seat" and labels["quick"] is True
    assert labels["row"] == "MGR_TOOL.inbox"
    assert row["context_target"] == 0.3
    assert "result_boundary" not in labels
    first = json.loads(oc_seat.first_input_path(eid).read_text(encoding="utf-8"))
    assert "result_boundary" not in first
    assert "Result execution:" not in first["text"]
    assert "When you land this assignment's ## Result or PARTIAL" not in first["text"]
    code, detail = oc_agy.collection(row)
    assert code == oc_backend.EXIT_ERROR and "result_required=false" in detail


def test_q4_standing_launch_mcp_retry_preserves_standing_role(launch_host):
    launch_host.preload_failures = 1
    eid = oc_seat.start_quick(
        agent=ALIAS, socket="[ap:ALLC01]", row="MGR_TOOL.allocator", title="Allocator-001",
        target=0.3, standing_role="allocator",
    )
    assert len(launch_host.rows) == 2
    row = launch_host.rows[eid]
    assert row["labels"]["standing_role"] == "allocator"
    assert row["labels"]["result_required"] == "false"
    assert "result_boundary" not in row["labels"]


def test_q4_standing_role_flag_refused_with_fork_self_and_keeps_claude_unchanged(monkeypatch):
    with pytest.raises(SystemExit, match="--standing-role"):
        oc_seat.main(["quick", "--fork-self", "--title", "test", "--standing-role", "inbox"])
    seen = {}
    monkeypatch.setattr(oc_seat, "start_quick_claude", lambda **kw: seen.update(kw) or "cc-11111111-2222-4333-8444-555555555555")
    sid = oc_seat.start_quick(agent="quick-opus55-high", socket="[ap:INBX01]", standing_role="inbox")
    assert sid.startswith("cc-") and "standing_role" not in seen


# ------------------------------------------------------------------ 2 · RealStarter & CLI adoption

def test_real_starter_passes_standing_role_and_adopts_agy_receipt(monkeypatch):
    import subprocess

    calls = []

    class Done:
        def __init__(self, out):
            self.stdout, self.stderr, self.returncode = out, "", 0

    def run(command, **kwargs):
        calls.append(command)
        rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", session=AGY1, socket="[ap:INBX01]", agent=ALIAS, allocation="created", ignited=True))
        return Done(f"⚡ QUICK WORKER {AGY1}\n{rec}\n")

    monkeypatch.setattr(subprocess, "run", run)
    role = load_roles().role("inbox")
    assert handover.RealStarter().start(role, "[ap:INBX01]", "Inbox-001", ALIAS, explicit=True) == AGY1
    assert "--standing-role" in calls[0]
    idx = calls[0].index("--standing-role")
    assert calls[0][idx + 1] == "inbox"


@pytest.mark.parametrize("case, record, expected_rc", [
    ("alive-owned", ready_agy_record(AGY1), 0),
    ("closed-gone", ready_agy_record(AGY1, owner="gone", state="closed", phase="attention"), 2),
    ("unknown-owner", ready_agy_record(AGY1, owner="unknown", state="ownership_unknown", phase="unknown"), 2),
    ("absent", None, 2),
])
def test_standing_hand_over_to_agy_adopts_live_and_refuses_closed_gone_unknown(
        monkeypatch, capsys, case, record, expected_rc):
    host = MultiAgyHost(*([record] if record is not None else []))
    monkeypatch.setattr(oc_agy, "connect", lambda **_k: host)
    rc = standing.main(["hand-over", "allocator", "--to", AGY1, "--page", "[ap:AGYP01]"])
    assert rc == expected_rc, capsys.readouterr()
    holder = Seats.open().holder("allocator")
    if expected_rc == 0:
        assert holder is not None and holder.session == AGY1 and holder.backend == "antigravity"
    else:
        assert holder is None


def test_standing_hand_over_to_malformed_agy_id_refuses(monkeypatch, capsys):
    rc = standing.main(["hand-over", "allocator", "--to", "agy-not-a-uuid", "--page", "[ap:AGYP01]"])
    assert rc == 2
    assert Seats.open().holder("allocator") is None


# ------------------------------------------------------------------ 3 · Recurring wake, identical text, busy retry

def test_recurring_wake_delivers_identical_wake_text_twice_and_retries_busy_send(monkeypatch):
    host = MultiAgyHost(ready_agy_record(AGY1, own_turn="running"))
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
    store = Store.memory()
    s = Seats(store, load_roles(), door=Door(store, {"antigravity": AgyAdapter()}))
    s.hand_over("allocator", to=AGY1, page="[ap:AGYP01]", now=T0)
    clock.record_done(s.store, "allocator", "wake", next_at=T0 + 50 * M, now=T0)

    # First wake while holder is busy: refused cleanly, key freed, retried after 30 s.
    step1 = s.step(T0 + 50 * M)
    assert any("waits:" in line and "busy" in line for line in step1["did"])
    assert host.sends == []
    assert s.holder("allocator").session == AGY1
    assert s.step(T0 + 50 * M + 10)["did"] == []   # inside 30 s retry backoff

    # Holder goes idle: wake 1 delivers on generation 1 with only_if_idle=True.
    host.records[AGY1]["own_turn"] = "idle"
    step2 = s.step(T0 + 50 * M + 31)
    assert any("allocator:wake → Allocator-001 (delivered)" in line for line in step2["did"])
    assert len(host.sends) == 1
    assert host.sends[0]["only_if_idle"] is True

    # Holder reports done; next wake carries identical wake text under a new UUID and delivers cleanly.
    s.done("allocator", "wake", session=AGY1, now=T0 + 52 * M)
    step3 = s.step(T0 + 102 * M)
    assert any("allocator:wake → Allocator-001 (delivered)" in line for line in step3["did"])
    assert len(host.sends) == 2
    assert host.sends[0]["submitted"] == host.sends[1]["submitted"]
    assert host.sends[0]["message_uuid"] != host.sends[1]["message_uuid"]
    assert all(sc["generation"] == 1 for sc in host.sends)


# ------------------------------------------------------------------ 4 · oc_inbox_agent + busy inbox arrival retry

def test_oc_inbox_agent_target_guard_and_session_of_recognize_antigravity(monkeypatch):
    store = Store.memory()
    s = Seats(store, load_roles(), door=Door(store, {"antigravity": AgyAdapter()}))
    monkeypatch.setattr(inbox, "seats", lambda: s)
    s.hand_over("inbox", to=AGY1, page="[ap:INBX01]", now=T0)

    tgt = inbox.target(check_host=False, now=T0 + M)
    assert tgt is not None and tgt["session"] == AGY1 and tgt["backend"] == "antigravity"

    monkeypatch.setattr(oc_doorbell, "nearest_runtime", lambda env: "antigravity")
    monkeypatch.setenv("AGY_CONTEXT_EXECUTION_ID", AGY1)
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CC_CONTEXT_EXECUTION_ID", raising=False)
    assert inbox._session_of(None) == AGY1

    s.hand_over("inbox", to=AGY2, page="[ap:INBX02]", tell=False, now=T0 + 2 * M)
    with pytest.raises(inbox.Retired, match="You are retired: Inbox-002 holds the inbox"):
        inbox._guard()
    assert inbox._session_of(None) == AGY1   # retired session's own id still identified for refusal


def test_busy_neon_inbox_arrival_queues_for_retry_and_delivers_once_idle_or_after_handover(monkeypatch):
    host = MultiAgyHost(ready_agy_record(AGY1, standing_role="inbox", own_turn="running"),
                        ready_agy_record(AGY2, standing_role="inbox", own_turn="idle"))
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
    store = Store.memory()
    s = Seats(store, load_roles(), door=Door(store, {"antigravity": AgyAdapter()}))
    monkeypatch.setattr(inbox, "seats", lambda: s)
    monkeypatch.setattr(Seats, "open", classmethod(lambda cls, *a, **k: s))
    s.hand_over("inbox", to=AGY1, page="[ap:INBX01]", now=T0)

    duty = {"kind": "inbox", "how": "inbox", "inbox": inbox.target(check_host=False, now=T0 + 5), "warnings": []}
    who = {"kind": "conductor", "label": "Conductor -001 of [ap:PROG01]", "program": "[ap:PROG01]",
           "reply": 'oc.sh steer "[ap:PROG01]"', "conversation": "cc-11111111-2222-4333-8444-555555555555"}
    args = SimpleNamespace(rules=False, dry_run=False, record=False, automated_notice=True,
                           under=None, adds=None, program="[ap:PROG01]", sid=None)

    monkeypatch.setattr("time.time", lambda: T0 + 10)
    rc = asyncio.run(oc_steer.run_inbox(args, "Finished: check Result.", {}, duty, who=who,
                                        allocator=False, sender=None, note=None))
    assert rc == 0
    assert host.sends == []   # busy: nothing sent into the running turn
    item = queue.read(s.store, "inbox")["items"]["1"]
    assert item["state"] == "new" and isinstance(item.get("arrival_retry"), dict)
    assert item["arrival_retry"]["retry_at"] == pytest.approx(T0 + 10 + clock.RETRY_AFTER)

    # Before 30 s: keeper does not retry arrival yet.
    assert not any("arrive" in line for line in s.step(T0 + 20)["did"])
    assert host.sends == []

    # Holder goes idle and 30 s elapse: keeper retries once and clears arrival_retry.
    host.records[AGY1]["own_turn"] = "idle"
    step = s.step(T0 + 10 + clock.RETRY_AFTER + 1)
    assert any("inbox:arrive" in line and "delivered" in line for line in step["did"])
    assert len(host.sends) == 1
    assert "📥1 · Finished: check Result." in host.sends[0]["submitted"]
    item_after = queue.read(s.store, "inbox")["items"]["1"]
    assert "arrival_retry" not in item_after and item_after["message_id"] == host.sends[0]["message_uuid"]

    # Second item admitted while AGY1 is busy, then inbox hands over to AGY2 before retry fires.
    host.records[AGY1]["own_turn"] = "running"
    monkeypatch.setattr("time.time", lambda: T0 + 100)
    assert asyncio.run(oc_steer.run_inbox(args, "Second notice.", {}, duty, who=who,
                                          allocator=False, sender=None, note=None)) == 0
    s.hand_over("inbox", to=AGY2, page="[ap:INBX02]", tell=False, now=T0 + 105)
    step2 = s.step(T0 + 100 + clock.RETRY_AFTER + 1)
    assert any("Inbox-002" in line and "delivered" in line for line in step2["did"])
    assert host.sends[-1]["execution_id"] == AGY2
    assert "📥2 · Second notice." in host.sends[-1]["submitted"]

    # Third item queued while AGY2 busy, then disposed before retry fires: retry_arrivals sends nothing.
    duty2 = {"kind": "inbox", "how": "inbox", "inbox": inbox.target(check_host=False, now=T0 + 200), "warnings": []}
    host.records[AGY2]["own_turn"] = "running"
    monkeypatch.setattr("time.time", lambda: T0 + 200)
    assert asyncio.run(oc_steer.run_inbox(args, "Already handled.", {}, duty2, who=who,
                                          allocator=False, sender=None, note=None)) == 0
    inbox.done(3, "handled out of band", session=AGY2, now=T0 + 205)
    host.records[AGY2]["own_turn"] = "idle"
    sends_before = len(host.sends)
    assert not any("arrive" in line for line in s.step(T0 + 200 + clock.RETRY_AFTER + 1)["did"])
    assert len(host.sends) == sends_before

    # Non-busy refusal (owner='unknown') keeps item in state='sending' and returns exit 1.
    host.records[AGY2].update(owner="unknown", state="ownership_unknown", phase="unknown")
    rc_unk = asyncio.run(oc_steer.run_inbox(args, "While unknown.", {}, duty2, who=who,
                                            allocator=False, sender=None, note=None))
    assert rc_unk == 1
    assert queue.read(s.store, "inbox")["items"]["4"]["state"] == "sending"


# ------------------------------------------------------------------ 5 · Busy allocator / role relay retry in batch

def test_busy_neon_allocator_relay_waits_and_retries_without_failing_or_bouncing_batch(monkeypatch):
    from test_engine_seats import FakeBackend

    host = MultiAgyHost(ready_agy_record(AGY1, standing_role="allocator", own_turn="running"))
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
    store = Store.memory()
    claude = FakeBackend("claude")
    s = Seats(store, load_roles(), door=Door(store, {"claude": claude, "opencode": claude,
                                                     "antigravity": AgyAdapter()}))
    s.hand_over("inbox", to="ses_inbox0000000001", now=T0)
    s.hand_over("primary", to=PRIMARY, title="Manager-Session-341", ending="adopted", tell=False, now=T0)
    s.hand_over("allocator", to=AGY1, page="[ap:ALLC01]", now=T0)

    n1 = queue.admit(s.store, "inbox", {"state": "held", "held_at": T0, "sender": "Seat allocator",
                                        "sender_kind": "allocator", "reply": "role:allocator",
                                        "summary": "Top-up confirmed?"}, now=T0)
    n2 = queue.admit(s.store, "inbox", {"state": "held", "held_at": T0, "sender": "Conductor -001 of [ap:PROG01]",
                                        "program": "[ap:PROG01]", "summary": "Proceed?"}, now=T0)
    with queue.edit(s.store, "inbox") as doc:
        doc["window"] = {"opened_at": T0, "every": 900, "why": "test", "due_at": T0 + 900}

    relayed_programs = []

    def advance_at(at, *, reader=None):
        return batch.advance(
            s, "inbox", now=at, primary=lambda seats: seats.holder("primary"),
            reader=reader or (lambda conv, mid: ("not yet", "")),
            relay=lambda **line: relayed_programs.append(line) or (0, "relayed"),
            log=lambda *a, **k: None, publisher=lambda: None,
        )

    assert advance_at(T0 + 900).startswith("B0001 composed")
    assert advance_at(T0 + 901).startswith("B0001 sent")
    reply = "B0001.1 → allocator: Top-up approved.\nB0001.2 → [ap:PROG01]: Go ahead."
    assert advance_at(T0 + 902, reader=lambda c, m: ("answered", reply)) == "B0001 answered: 2 lines"

    # Allocator busy: program line settles once, allocator line waits, batch stays replied and item 1 is NOT bounced.
    wait_line = advance_at(T0 + 903)
    assert wait_line and "relay waits" in wait_line and "allocator" in wait_line
    assert len(relayed_programs) == 1
    assert host.sends == []
    doc = queue.read(s.store, "inbox")
    assert doc["batches"]["B0001"]["state"] == "replied"
    assert doc["items"][str(n1)]["state"] == "held" and not doc["items"][str(n1)].get("asked")

    # Inside 30 s backoff: nothing happens.
    assert advance_at(T0 + 915) is None
    assert len(relayed_programs) == 1 and host.sends == []

    # Allocator idle at +31 s: allocator line delivers once, program line NOT resent, batch settles answered.
    host.records[AGY1]["own_turn"] = "idle"
    settled = advance_at(T0 + 903 + clock.RETRY_AFTER + 1)
    assert settled == "B0001 settled: 1 sent, 0 noted, 0 failed, 0 still open" or (
        "B0001 settled:" in settled and "0 failed, 0 still open" in settled)
    assert len(relayed_programs) == 1
    assert len(host.sends) == 1 and "Top-up approved." in host.sends[0]["submitted"]
    final = queue.read(s.store, "inbox")
    assert final["batches"]["B0001"]["state"] == "answered"
    assert final["items"][str(n1)]["state"] == "relayed"
    assert final["items"][str(n2)]["state"] == "relayed"


# ------------------------------------------------------------------ 6 · Standing-role agy- routing in oc_steer

def test_oc_steer_standing_role_routes_current_and_ended_agy_session_or_page(monkeypatch):
    host = MultiAgyHost(ready_agy_record(AGY1, standing_role="allocator"),
                        ready_agy_record(AGY2, standing_role="allocator"))
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
    store = Store.memory()
    s = Seats(store, load_roles(), door=Door(store, {"antigravity": AgyAdapter()}))
    monkeypatch.setattr(Seats, "open", classmethod(lambda cls, *a, **k: s))
    s.hand_over("allocator", to=AGY1, page="[ap:ALLC01]", now=T0)
    s.hand_over("allocator", to=AGY2, page="[ap:ALLC02]", tell=False, now=T0 + 60)

    resolved_old_sid = oc_steer.standing_role(AGY1)
    assert resolved_old_sid is not None and resolved_old_sid.role == "allocator"
    assert resolved_old_sid.holder.session == AGY2 and resolved_old_sid.redirect is not None

    args = SimpleNamespace(rules=False, dry_run=False, under=None, adds=None)
    rc = asyncio.run(oc_steer.run_standing(args, resolved_old_sid, "Run one check.", "361", who=None))
    assert rc == 0
    assert len(host.sends) == 1 and host.sends[0]["execution_id"] == AGY2


# ------------------------------------------------------------------ 7 · Warm restart, resume, unknown, stop+close+hand-over

def test_warm_restart_kept_holder_stays_owned_and_takes_next_wake_without_handover(monkeypatch):
    host = MultiAgyHost(ready_agy_record(AGY1, standing_role="allocator", generation=1))
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_agy, "connect", lambda **_k: host)
    store = Store.memory()
    s = Seats(store, load_roles(), door=Door(store, {"antigravity": AgyAdapter()}))
    s.hand_over("allocator", to=AGY1, page="[ap:ALLC01]", now=T0)
    clock.record_done(s.store, "allocator", "wake", next_at=T0 + 50 * M, now=T0)

    # Warm restart keeps holder adopted (owner='owned', generation=1): recovery leaves it alone, wake delivers on gen 1.
    res = recover.step_result(s, now=T0 + 10 * M, wall=lambda *a: None)
    assert ("allocator", "alive") in res.outcomes
    assert s.holder("allocator").session == AGY1
    s.step(T0 + 50 * M)
    assert len(host.sends) == 1 and host.sends[0]["generation"] == 1


def test_proved_gone_standing_holder_resumes_on_next_wake_generation_2(monkeypatch):
    host = MultiAgyHost(ready_agy_record(AGY1, standing_role="allocator", generation=1,
                                         owner="gone", state="closed", phase="attention"))
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_agy, "connect", lambda **_k: host)
    store = Store.memory()
    s = Seats(store, load_roles(), door=Door(store, {"antigravity": AgyAdapter()}))
    s.hand_over("allocator", to=AGY1, page="[ap:ALLC01]", now=T0)
    clock.record_done(s.store, "allocator", "wake", next_at=T0 + 50 * M, now=T0)

    # Option 2 (Conductor [ap:6SEDIG]): proven-gone standing holder follows Claude's resume rule -> gen 2 on wake.
    assert standing.read_session(AGY1, resumable=True).alive is True
    assert ("allocator", "alive") in recover.step_result(s, now=T0 + 10 * M, wall=lambda *a: None).outcomes
    s.step(T0 + 50 * M)
    ops = [op for op, _ in host.calls]
    assert "resume" in ops and ops.index("resume") < ops.index("send")
    assert len(host.sends) == 1 and host.sends[0]["generation"] == 2


def test_unknown_owner_held_as_unknown_never_resumed_or_replaced(monkeypatch):
    host = MultiAgyHost(ready_agy_record(AGY1, standing_role="allocator", generation=1,
                                         owner="unknown", state="ownership_unknown", phase="unknown"))
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_agy, "connect", lambda **_k: host)
    store = Store.memory()
    s = Seats(store, load_roles(), door=Door(store, {"antigravity": AgyAdapter()}))
    s.hand_over("allocator", to=AGY1, page="[ap:ALLC01]", now=T0)
    clock.record_done(s.store, "allocator", "wake", next_at=T0 + 50 * M, now=T0)

    assert standing.read_session(AGY1, resumable=True).alive is None
    res = recover.step_result(s, now=T0 + 10 * M, wall=lambda *a: None)
    assert ("allocator", "unknown_liveness") in res.outcomes
    assert s.holder("allocator").session == AGY1
    s.step(T0 + 50 * M)
    assert host.sends == []
    assert all(op != "resume" for op, _ in host.calls)


def test_explicit_stop_close_and_hand_over_produces_fresh_successor(monkeypatch):
    host = MultiAgyHost(ready_agy_record(AGY1, standing_role="allocator", generation=1),
                        ready_agy_record(AGY2, standing_role="allocator", generation=1))
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_agy, "connect", lambda **_k: host)
    store = Store.memory()
    s = Seats(store, load_roles(), door=Door(store, {"antigravity": AgyAdapter()}))
    s.hand_over("allocator", to=AGY1, page="[ap:ALLC01]", now=T0)

    # Explicit stop -> bounded close -> fresh successor hand-over.
    ended = s.stand_down("allocator", now=T0 + 10)
    assert ended.ending == "stood_down" and s.holder("allocator") is None
    closed = oc_agy.close(host, AGY1)
    assert closed["closed"] is True and host.records[AGY1]["owner"] == "gone"
    assert standing.read_session(AGY1, resumable=False).alive is False

    from test_engine_seats import FakeStarter
    done = s.hand_over("allocator", starter=FakeStarter(AGY2), now=T0 + 20)
    assert done.tenure.session == AGY2 and done.tenure.title == "Allocator-002"
    clock.record_done(s.store, "allocator", "wake", next_at=T0 + 30, now=T0 + 25)
    s.step(T0 + 30)
    assert host.sends[-1]["execution_id"] == AGY2
    with pytest.raises(Refused, match="You are retired: Allocator-002 holds the allocator"):
        s.done("allocator", "wake", session=AGY1, now=T0 + 35)


# ------------------------------------------------------------------ 8 · pick_standing capability gate & live-role refusal

@pytest.mark.parametrize("live_role", ["inbox_agent", "inbox"])
def test_pick_standing_refuses_native_alias_on_inbox_even_when_host_advertises_capability(tmp_path, live_role):
    (tmp_path / "quick-sol62-high.md").write_text("model: openai/gpt-6.2#high\n", encoding="utf-8")
    ladders = {live_role: {"preferred": ["neon-xhigh", "sol62-high"]}}
    pick = posture.pick_standing(
        live_role, ladders, {"chatgpt": "cold"}, posture.call_families(),
        agents=tmp_path, native_standing=lambda: (True, ""),
    )
    assert pick is not None and pick.agent == "quick-sol62-high"
    assert "neon-xhigh" in pick.detail and "live role" in pick.detail


@pytest.mark.parametrize("role", ["allocator_agent", "allocator", "proof_standing"])
def test_pick_standing_gates_allocator_and_non_live_roles_on_antigravity_send_only_if_idle(
    tmp_path, monkeypatch, role
):
    (tmp_path / "quick-sol62-high.md").write_text("model: openai/gpt-6.2#high\n", encoding="utf-8")
    ladders = {role: {"preferred": ["neon-xhigh", "sol62-high"]}}
    families = posture.call_families()

    # 1. Host advertises antigravity_send_only_if_idle: native alias accepted.
    monkeypatch.setattr(oc_agy, "connect", lambda **_k: MultiAgyHost(only_if_idle=True))
    ok_pick = posture.pick_standing(role, ladders, {"chatgpt": "cold"}, families, agents=tmp_path)
    assert ok_pick is not None and ok_pick.agent == "quick-neon-xhigh"
    assert "neon" in ok_pick.detail

    # 2. Host lacks antigravity_send_only_if_idle: native alias skipped loudly.
    monkeypatch.setattr(oc_agy, "connect", lambda **_k: MultiAgyHost(only_if_idle=False))
    no_cap = posture.pick_standing(role, ladders, {"chatgpt": "cold"}, families, agents=tmp_path)
    assert no_cap is not None and no_cap.agent == "quick-sol62-high"
    assert "antigravity_send_only_if_idle" in no_cap.detail

    # 3. Host unreachable: native alias skipped loudly.
    monkeypatch.setattr(oc_agy, "connect", lambda **_k: (_ for _ in ()).throw(
        oc_backend.SeatError("no Antigravity host", oc_backend.EXIT_NO_HOST)))
    down = posture.pick_standing(role, ladders, {"chatgpt": "cold"}, families, agents=tmp_path)
    assert down is not None and down.agent == "quick-sol62-high"
    assert "unreachable" in down.detail.lower() or "no antigravity host" in down.detail.lower()


def test_conftest_clears_inherited_agy_context_env_family(monkeypatch):
    """Tests run inside a Neon worker never inherit its AGY_CONTEXT_* environment."""
    assert [k for k in os.environ if k.startswith("AGY_CONTEXT_")] == []
    import conftest
    for name in (
        "AGY_CONTEXT_EXECUTION_ID",
        "AGY_CONTEXT_GENERATION",
        "AGY_CONTEXT_BINDING",
        "AGY_CONTEXT_HOST_SOCKET",
        "AGY_CONTEXT_TOOL_CALL_ID",
        "AGY_CONTEXT_TOOL_CALL_BINDING",
    ):
        monkeypatch.setenv(name, "test-value")
    conftest._clear_caller_session_env(monkeypatch)
    assert [k for k in os.environ if k.startswith("AGY_CONTEXT_")] == []
