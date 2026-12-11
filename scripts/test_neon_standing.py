"""Neon Piece 2 standing seats under Dan's Neon exclusion (12-07 contract): a standing or background role never
launches or is adopted on Neon, whatever the host capability or posture, while the readers, deliveries and
retries of tenures that already existed keep working and Kimi and every other non-Neon route stay allowed.
Covered here: Q4 standing launch refusal, RealStarter --standing-role on a non-Neon seat, CLI --to agy-…
refusal (dry run included), recurring wake & busy-holder retry (clock arrival retry + batch role-relay retry)
over historical Neon tenures, oc_inbox_agent agy- target/guard/session_of, standing-role agy- steer routing,
warm-restart / resume / unknown / stop+close+hand-over, and pick_standing's refusal of Neon rungs.
"""
from __future__ import annotations

import asyncio
import copy
import os
import sys
import types
from types import SimpleNamespace
from unittest import mock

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
from fixtures.w1_fixtures import plant_heartbeat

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


def historical_neon_tenure(seats, role: str, session: str = AGY1, *, page: str | None = None,
                           title: str | None = None, ending: str = "handover", tell: bool = True,
                           now: float = T0):
    """Fixture data only: seed a tenure that already existed before Dan's Neon exclusion (12-07).

    The reader, delivery and retry tests need an old Neon holder to test against, and a new one can no longer be
    created. The policy is patched for this one store write and restored before anything under test runs, so no
    behavior test runs behind a bypass; the record is an ordinary tenure from there on."""
    import background_seat_policy
    with mock.patch.object(background_seat_policy, "check_launch", lambda **_kwargs: None):
        return seats.hand_over(role, to=session, page=page, title=title, ending=ending, tell=tell, now=now)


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


# ------------------------------------------------------------------ 1 · Q4 standing launch mode, off Neon

def test_q4_standing_launch_on_neon_refuses_before_any_first_input_or_host_contact(launch_host, capsys):
    """Dan's Neon exclusion (12-07): a standing role never launches on Neon, whatever the posture or host says."""
    rc = oc_seat.main([
        "quick", "--agent", ALIAS, "--socket", "[ap:INBX01]", "--row", "MGR_TOOL.inbox",
        "--title", "Inbox-001", "--target", "0.3", "--standing-role", "inbox", "--no-wait", "--json",
    ])
    assert rc == 1
    receipt = oc_receipt.read_receipt(capsys.readouterr().out)
    assert receipt["outcome"] == "failed" and receipt["session"] is None
    assert "Neon is forbidden for standing or background role inbox" in receipt["error"]["message"]
    assert launch_host.rows == {} and launch_host.calls == []
    assert list(oc_seat.first_input_path("agy-probe").parent.glob("agy-*.json")) == []


def test_q4_standing_role_on_a_kimi_seat_is_not_refused_by_the_policy(monkeypatch):
    """Every non-Neon route stays allowed: the policy refuses the model, never the standing role itself."""
    import background_seat_policy as policy
    policy.check_launch(agent="quick-kimi31-max", standing_role="allocator", row="MGR_TOOL.allocator")
    policy.check_launch(model="kimi-code-plan-global/k3.1-pro#max", standing_role="inbox")

    class Reached(Exception):
        """Raised from the ordinary backend choice: the start got past the Neon policy."""

    monkeypatch.setattr(oc_seat, "seat_backend", lambda agent, model=None: (_ for _ in ()).throw(Reached()))
    with pytest.raises(Reached):
        oc_seat.start_quick(agent="quick-kimi31-max", socket="[ap:ALLC01]", row="MGR_TOOL.allocator",
                            standing_role="allocator", lookup_conductor=False)


def test_q4_standing_role_flag_refused_with_fork_self_and_keeps_claude_unchanged(monkeypatch):
    with pytest.raises(SystemExit, match="--standing-role"):
        oc_seat.main(["quick", "--fork-self", "--title", "test", "--standing-role", "inbox"])
    seen = {}
    monkeypatch.setattr(oc_seat, "start_quick_claude", lambda **kw: seen.update(kw) or "cc-11111111-2222-4333-8444-555555555555")
    sid = oc_seat.start_quick(agent="quick-opus55-high", socket="[ap:INBX01]", standing_role="inbox")
    assert sid.startswith("cc-") and "standing_role" not in seen


# ------------------------------------------------------------------ 2 · RealStarter & CLI adoption, off Neon

def test_real_starter_refuses_a_neon_seat_before_the_seat_start(monkeypatch):
    import subprocess

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("no seat start for a Neon standing seat"))
    role = load_roles().role("inbox")
    with pytest.raises(ValueError, match="Neon is forbidden for standing or background role inbox"):
        handover.RealStarter().start(role, "[ap:INBX01]", "Inbox-001", ALIAS, explicit=True)


def test_real_starter_passes_standing_role_on_a_kimi_seat(monkeypatch):
    import subprocess

    calls = []

    class Done:
        def __init__(self, out):
            self.stdout, self.stderr, self.returncode = out, "", 0

    def run(command, **kwargs):
        calls.append(command)
        rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", session="ses_kimi0000000000001", socket="[ap:INBX01]", agent="quick-kimi31-max",
            allocation="created", ignited=True))
        return Done(f"⚡ QUICK WORKER ses_kimi0000000000001\n{rec}\n")

    monkeypatch.setattr(subprocess, "run", run)
    role = load_roles().role("inbox")
    assert handover.RealStarter().start(role, "[ap:INBX01]", "Inbox-001", "quick-kimi31-max",
                                        explicit=True) == "ses_kimi0000000000001"
    assert "--standing-role" in calls[0]
    idx = calls[0].index("--standing-role")
    assert calls[0][idx + 1] == "inbox"


@pytest.mark.parametrize("extra", [[], ["--dry-run"]])
@pytest.mark.parametrize("record", [
    ready_agy_record(AGY1),
    ready_agy_record(AGY1, owner="gone", state="closed", phase="attention"),
    None,
])
def test_standing_hand_over_to_agy_refuses_before_host_read_or_tenure(monkeypatch, capsys, extra, record):
    """A Neon adoption refuses even in dry run, before the liveness read and with no tenure written."""
    host = MultiAgyHost(*([record] if record is not None else []))
    monkeypatch.setattr(oc_agy, "connect", lambda **_k: host)
    rc = standing.main(["hand-over", "allocator", "--to", AGY1, "--page", "[ap:AGYP01]", *extra])
    captured = capsys.readouterr()
    assert rc == 2, captured
    assert "Neon is forbidden for standing or background role allocator" in captured.err
    assert host.calls == []                                   # no liveness read either
    assert Seats.open().holder("allocator") is None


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
    historical_neon_tenure(s, "allocator", AGY1, page="[ap:AGYP01]")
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
    plant_heartbeat(store, at=T0)   # the keeper ran at this test's clock: the tenure, not W5's unknown, answers
    monkeypatch.setattr(inbox, "seats", lambda: s)
    historical_neon_tenure(s, "inbox", AGY1, page="[ap:INBX01]")

    tgt = inbox.target(check_host=False, now=T0 + M)
    assert tgt is not None and tgt["session"] == AGY1 and tgt["backend"] == "antigravity"

    monkeypatch.setattr(oc_doorbell, "nearest_runtime", lambda env: "antigravity")
    monkeypatch.setenv("AGY_CONTEXT_EXECUTION_ID", AGY1)
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CC_CONTEXT_EXECUTION_ID", raising=False)
    assert inbox._session_of(None) == AGY1

    historical_neon_tenure(s, "inbox", AGY2, page="[ap:INBX02]", tell=False, now=T0 + 2 * M)
    with pytest.raises(inbox.Retired, match="You are retired: Inbox-002 holds the inbox"):
        inbox._guard()
    assert inbox._session_of(None) == AGY1   # retired session's own id still identified for refusal


def test_busy_neon_inbox_arrival_queues_for_retry_and_delivers_once_idle_or_after_handover(monkeypatch):
    host = MultiAgyHost(ready_agy_record(AGY1, standing_role="inbox", own_turn="running"),
                        ready_agy_record(AGY2, standing_role="inbox", own_turn="idle"))
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
    store = Store.memory()
    s = Seats(store, load_roles(), door=Door(store, {"antigravity": AgyAdapter()}))
    plant_heartbeat(store, at=T0)   # the keeper ran at this test's clock: target reads the tenure, not unknown
    monkeypatch.setattr(inbox, "seats", lambda: s)
    monkeypatch.setattr(Seats, "open", classmethod(lambda cls, *a, **k: s))
    historical_neon_tenure(s, "inbox", AGY1, page="[ap:INBX01]")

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

    # Second item admitted while AGY1 is busy; the role then changes hands to AGY2 before retry fires (an older
    # tenure, seeded as fixture data: a Neon handover itself is refused now).
    host.records[AGY1]["own_turn"] = "running"
    monkeypatch.setattr("time.time", lambda: T0 + 100)
    assert asyncio.run(oc_steer.run_inbox(args, "Second notice.", {}, duty, who=who,
                                          allocator=False, sender=None, note=None)) == 0
    historical_neon_tenure(s, "inbox", AGY2, page="[ap:INBX02]", tell=False, now=T0 + 105)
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
    historical_neon_tenure(s, "allocator", AGY1, page="[ap:ALLC01]")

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
    historical_neon_tenure(s, "allocator", AGY1, page="[ap:ALLC01]")
    historical_neon_tenure(s, "allocator", AGY2, page="[ap:ALLC02]", tell=False, now=T0 + 60)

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
    historical_neon_tenure(s, "allocator", AGY1, page="[ap:ALLC01]")
    clock.record_done(s.store, "allocator", "wake", next_at=T0 + 50 * M, now=T0)

    # Warm restart keeps holder adopted (owner='owned', generation=1): recovery leaves it alone, wake delivers on gen 1.
    res = recover.step_result(s, now=T0 + 10 * M, wall=lambda *a: None)
    assert ("allocator", "alive") in res.outcomes
    assert s.holder("allocator").session == AGY1
    s.step(T0 + 50 * M)
    assert len(host.sends) == 1 and host.sends[0]["generation"] == 1


def test_proved_gone_standing_holder_is_refused_not_resumed_on_next_wake(monkeypatch):
    """A retained background Neon execution gets no new generation: the resume inside the send refuses, nothing is
    sent, and the wake reports the typed refusal instead of waking a retired holder."""
    host = MultiAgyHost(ready_agy_record(AGY1, standing_role="allocator", generation=1,
                                         owner="gone", state="closed", phase="attention"))
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_agy, "connect", lambda **_k: host)
    store = Store.memory()
    s = Seats(store, load_roles(), door=Door(store, {"antigravity": AgyAdapter()}))
    historical_neon_tenure(s, "allocator", AGY1, page="[ap:ALLC01]")
    clock.record_done(s.store, "allocator", "wake", next_at=T0 + 50 * M, now=T0)

    assert standing.read_session(AGY1, resumable=True).alive is True
    assert ("allocator", "alive") in recover.step_result(s, now=T0 + 10 * M, wall=lambda *a: None).outcomes
    did = s.step(T0 + 50 * M)["did"]
    assert any("waits:" in line and "Neon is forbidden" in line for line in did), did
    assert "resume" not in [op for op, _ in host.calls] and host.sends == []
    assert s.holder("allocator").session == AGY1
    assert host.records[AGY1]["generation"] == 1


def test_native_resume_and_load_refuse_a_retained_background_generation():
    """oc_agy.resume/load read the retained record and refuse it before any generation is created."""
    class RecordHost:
        health = {"antigravity_interface": 1, "antigravity_native_resume": 1, "antigravity_native_load": 1,
                  "antigravity_operations": ["state", "resume", "load"]}

        def __init__(self):
            self.calls = []

        def call(self, method, operation=None, **params):
            self.calls.append(operation)
            assert operation == "state", f"no mutating call may reach the host (got {operation!r})"
            return ready_agy_record(AGY1, standing_role="allocator", owner="gone", state="closed",
                                    phase="attention")

    for operation in (oc_agy.resume, oc_agy.load):
        host = RecordHost()
        with pytest.raises(oc_backend.SeatError, match="Neon is forbidden for standing or background"):
            operation(host, AGY1)
        assert host.calls == ["state"]


def test_unknown_owner_held_as_unknown_never_resumed_or_replaced(monkeypatch):
    host = MultiAgyHost(ready_agy_record(AGY1, standing_role="allocator", generation=1,
                                         owner="unknown", state="ownership_unknown", phase="unknown"))
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_agy, "connect", lambda **_k: host)
    store = Store.memory()
    s = Seats(store, load_roles(), door=Door(store, {"antigravity": AgyAdapter()}))
    historical_neon_tenure(s, "allocator", AGY1, page="[ap:ALLC01]")
    clock.record_done(s.store, "allocator", "wake", next_at=T0 + 50 * M, now=T0)

    assert standing.read_session(AGY1, resumable=True).alive is None
    res = recover.step_result(s, now=T0 + 10 * M, wall=lambda *a: None)
    assert ("allocator", "unknown_liveness") in res.outcomes
    assert s.holder("allocator").session == AGY1
    s.step(T0 + 50 * M)
    assert host.sends == []
    assert all(op != "resume" for op, _ in host.calls)


def test_explicit_stop_close_then_a_non_neon_successor_takes_the_next_wake(monkeypatch):
    """Stopping and closing a retained Neon holder still works; its successor must be a non-Neon seat."""
    from test_engine_seats import FakeBackend, FakeStarter
    host = MultiAgyHost(ready_agy_record(AGY1, standing_role="allocator", generation=1))
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_agy, "connect", lambda **_k: host)
    store = Store.memory()
    successor = FakeBackend("opencode")
    s = Seats(store, load_roles(), door=Door(store, {"antigravity": AgyAdapter(), "opencode": successor}))
    historical_neon_tenure(s, "allocator", AGY1, page="[ap:ALLC01]")

    # Explicit stop -> bounded close of the old Neon execution.
    ended = s.stand_down("allocator", now=T0 + 10)
    assert ended.ending == "stood_down" and s.holder("allocator") is None
    assert [m["execution_id"] for m in host.sends] == [AGY1]          # only the stand-down line, once
    assert "You are stood down: nobody holds the allocator now" in host.sends[0]["submitted"]
    closed = oc_agy.close(host, AGY1)
    assert closed["closed"] is True and host.records[AGY1]["owner"] == "gone"
    assert standing.read_session(AGY1, resumable=False).alive is False

    # The fresh successor is a non-Neon seat: the ladder's pick, started on an OpenCode session.
    done = s.hand_over("allocator", starter=FakeStarter("ses_allocator00000002"), now=T0 + 20)
    assert done.tenure.session == "ses_allocator00000002" and done.tenure.title == "Allocator-002"
    assert done.tenure.backend == "opencode"
    sent_before = len(host.sends)
    clock.record_done(s.store, "allocator", "wake", next_at=T0 + 30, now=T0 + 25)
    s.step(T0 + 30)
    assert [row["session"] for row in successor.sent] == ["ses_allocator00000002"]
    assert len(host.sends) == sent_before                            # the Neon execution is never written to again
    assert not any("Allocator wake due" in m["submitted"] for m in host.sends)
    with pytest.raises(Refused, match="You are retired: Allocator-002 holds the allocator"):
        s.done("allocator", "wake", session=AGY1, now=T0 + 35)


def test_a_prepared_handover_refuses_a_neon_ladder_pick_before_the_page(monkeypatch):
    """The ladder's pick is checked before the session page is written or a seat started."""
    class NeonStarter:
        def pick(self, role):
            return "quick-neon-xhigh", "fake ladder: cold"

        def template(self, role):
            return "You are {number}: your page is {page}."

        def page(self, role, title, text):
            pytest.fail("a Neon pick must not reach the page write")

        def start(self, role, page, title, agent, *, explicit):
            pytest.fail("a Neon pick must not reach the seat start")

    s = Seats(Store.memory(), load_roles())
    with pytest.raises(ValueError, match="Neon is forbidden for standing or background role allocator"):
        s.hand_over("allocator", starter=NeonStarter(), now=T0)
    assert s.holder("allocator") is None


def test_a_new_standing_tenure_cannot_be_adopted_on_neon():
    """The retained-record check: a Neon session is never registered as a role's holder."""
    s = Seats(Store.memory(), load_roles())
    with pytest.raises(ValueError, match="Neon is forbidden for standing or background role allocator"):
        s.hand_over("allocator", to=AGY2, page="[ap:ALLC02]", now=T0)
    assert s.holder("allocator") is None


# ------------------------------------------------------------------ 8 · pick_standing never picks Neon

@pytest.mark.parametrize("role", ["inbox_agent", "inbox", "allocator_agent", "allocator", "proof_standing"])
@pytest.mark.parametrize("capability", [lambda: (True, ""), lambda: (False, "no antigravity_send_only_if_idle")])
def test_pick_standing_never_picks_a_neon_rung_whatever_the_host_capability(tmp_path, role, capability):
    """[ap:IA22MR] §4/§6 superseded by Dan's 12-07 instruction: Neon is excluded before the ladder is read."""
    (tmp_path / "quick-sol62-high.md").write_text("model: openai/gpt-6.2#high\n", encoding="utf-8")
    ladders = {role: {"preferred": ["neon-xhigh", "sol62-high"]}}
    pick = posture.pick_standing(role, ladders, {"chatgpt": "cold"}, posture.call_families(),
                                 agents=tmp_path, native_standing=capability)
    assert pick is not None and pick.agent == "quick-sol62-high"
    assert "neon-xhigh (Neon forbidden for standing or background work)" in pick.detail


@pytest.mark.parametrize("role", ["inbox_agent", "allocator_agent"])
def test_pick_standing_keeps_kimi_and_every_non_neon_route(tmp_path, role):
    """The Kimi and non-Neon assertions stay: only Neon is excluded, never the role or another family."""
    for name, model in {"quick-kimi31-max": "kimi-code-plan-global/k3.1-pro#max",
                        "quick-sol62-high": "openai/gpt-6.2#high",
                        "quick-opus55-max": "anthropic/claude-opus-5-5#max"}.items():
        (tmp_path / f"{name}.md").write_text(f"model: {model}\n", encoding="utf-8")
    bands = {"kimi": "cold", "chatgpt": "hot", "claude": "wall"}
    kimi = posture.pick_standing(role, {role: {"preferred": ["kimi31-max"]}}, bands,
                                 posture.call_families(), agents=tmp_path)
    assert kimi is not None and kimi.agent == "quick-kimi31-max"
    mixed = posture.pick_standing(role, {role: {"preferred": ["neon-xhigh", "kimi31-max", "sol62-high"]}},
                                  bands, posture.call_families(), agents=tmp_path)
    assert mixed is not None and mixed.agent == "quick-kimi31-max"


def test_pick_standing_with_only_neon_rungs_picks_nothing(tmp_path):
    (tmp_path / "quick-sol62-high.md").write_text("model: openai/gpt-6.2#high\n", encoding="utf-8")
    assert posture.pick_standing("allocator", {"allocator": {"preferred": ["neon-xhigh"]}},
                                 {"chatgpt": "cold"}, posture.call_families(), agents=tmp_path) is None


def test_conftest_clears_inherited_agy_context_env_family(monkeypatch):
    """Tests run inside a Neon worker never inherit its AGY_CONTEXT_* environment."""
    assert [k for k in os.environ if k.startswith("AGY_CONTEXT_")] == []
    # A run that collects several test roots can import another folder's conftest.py as ``conftest`` first (the
    # transcription pane has one too), so read this root's conftest by path whenever the plain module is not it.
    import conftest
    if not hasattr(conftest, "_clear_caller_session_env"):
        import importlib.util
        from pathlib import Path
        spec = importlib.util.spec_from_file_location("scripts_conftest", Path(__file__).with_name("conftest.py"))
        conftest = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(conftest)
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
