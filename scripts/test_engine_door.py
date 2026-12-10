"""The engine's one door (spec [ap:D0GOY0] §4): the message id recorded before the send, a retry reconciling that id
and never sending twice, labels and stamps from oc_steer's one composer, and the two real adapters reached through
oc_steer's exact-receipt sends (run here against a fake host and a fake OpenCode)."""
from __future__ import annotations

import itertools
import uuid

import pytest

import oc_backend
import oc_claude
import oc_client
import oc_steer
from engine.door import SEND_BUSY, ClaudeAdapter, Door, Native, OpenCodeAdapter, Receipt
from engine.store import FILE_NAME, OnceCancelled, Store

CLAUDE, OPENCODE = "cc-11111111-2222-3333-4444-555555555555", "ses_fakeopencode0001"


class Crash(BaseException):
    """A process dying mid-send: nothing after it runs (not an Exception, so the Door cannot catch it)."""


class FakeBackend:
    """One backend that admits a message id once, as the host and OpenCode do, and can misbehave on cue."""

    def __init__(self, backend: str, *, state: str = "delivered"):
        self.backend = backend
        self.state = state
        self.admitted: dict[str, dict] = {}   # message id → {session, message, stamp, when, state}
        self.sends: list[str] = []            # every send call's message id
        self.ids = itertools.count(1)
        self.script: list[str] = []           # the next sends: admit · refuse · busy · lost · fail · crash · crash-after
        self.on_send = None
        self.look_fails = False
        self.body: str | None = None          # a different body the backend claims to hold

    def mint(self) -> str:
        return f"{self.backend}-msg-{next(self.ids)}"

    def send(self, session, message, *, message_id, stamp, when):
        self.sends.append(message_id)
        if self.on_send:
            self.on_send(session, message_id)
        step = self.script.pop(0) if self.script else "admit"
        if step == "refuse":
            return Native("refused", "busy: its own turn is open")
        if step == "busy":                    # the adapter's typed busy holder, in prose without the word
            return Native("refused", "its own turn is open", code=SEND_BUSY)
        if step == "fail":
            raise ConnectionError("reply lost before admission")
        if step == "crash":
            raise Crash()
        self.admitted.setdefault(message_id, {"session": session, "message": message, "stamp": stamp, "when": when,
                                              "state": self.state})
        if step == "lost":
            raise TimeoutError("the reply was lost after admission")
        if step == "crash-after":
            raise Crash()
        return self.look(session, message_id)

    def look(self, session, message_id):
        if self.look_fails:
            raise ConnectionError("backend unreadable")
        got = self.admitted.get(message_id)
        if not got:
            return None
        return Native(got["state"], f"fake {got['state']}", self.body if self.body is not None else got["message"])


def door_with(store=None, **backends) -> tuple[Door, FakeBackend, FakeBackend]:
    claude, opencode = FakeBackend("claude", **backends), FakeBackend("opencode", **backends)
    return Door(store or Store.memory(), {"claude": claude, "opencode": opencode}), claude, opencode


def test_the_message_id_and_recipient_are_recorded_before_the_send(tmp_path):
    path = tmp_path / "engine" / FILE_NAME
    door, claude, _ = door_with(Store.open(path))
    seen = []

    def witness(session, message_id):   # another process's view of the store, at the moment of the send
        pending = {p.key: p.intent for p in Store.open(path).intents_pending()}
        seen.append((pending["wake:allocator:1"]["session"], pending["wake:allocator:1"]["message_id"]))
        assert (session, message_id) == seen[-1]

    claude.on_send = witness
    receipt = door.send(CLAUDE, "Allocator wake due: run one wake.", key="wake:allocator:1", label="Seat allocator")
    assert seen == [(CLAUDE, receipt.message_id)]
    assert receipt == Receipt("wake:allocator:1", "delivered", CLAUDE, "claude-msg-1", "fake delivered")
    assert Store.open(path).intents_pending() == []


def test_a_repeat_of_an_acted_key_returns_its_receipt_and_never_sends_again():
    door, claude, _ = door_with()
    first = door.send(CLAUDE, "hello", key="k", label="Seat allocator")
    again = door.send(CLAUDE, "hello", key="k", label="Seat allocator")
    assert again == first and claude.sends == ["claude-msg-1"] and len(claude.admitted) == 1


def test_a_lost_reply_is_reconciled_by_the_exact_id_never_a_second_message():
    door, claude, _ = door_with()
    claude.script = ["lost"]
    receipt = door.send(CLAUDE, "hello", key="k", label="Seat allocator")
    assert (receipt.state, receipt.message_id) == ("delivered", "claude-msg-1")
    assert door.send(CLAUDE, "hello", key="k", label="Seat allocator") == receipt
    assert claude.sends == ["claude-msg-1"]


def test_a_crash_between_intent_and_send_retries_the_same_id(tmp_path):
    path = tmp_path / "engine" / FILE_NAME
    door, claude, _ = door_with(Store.open(path))
    claude.script = ["crash"]
    with pytest.raises(Crash):
        door.send(CLAUDE, "hello", key="k", label="Seat allocator")
    assert [p.intent["message_id"] for p in Store.open(path).intents_pending()] == ["claude-msg-1"]
    assert door.receipt("k").state == "pending"   # intent kept, no trace yet: never a new message

    later, claude_later, _ = door_with(Store.open(path))   # a new process, a new door
    claude_later.ids = itertools.count(100)   # a fresh id from here could never pass for the recorded one
    receipt = later.send(CLAUDE, "hello", key="k", label="Seat allocator")
    assert (receipt.state, receipt.message_id) == ("delivered", "claude-msg-1")
    assert claude_later.sends == ["claude-msg-1"]   # the recorded id, not a fresh one
    assert Store.open(path).intents_pending() == []


def test_a_crash_after_the_backend_admitted_is_reconciled_without_a_second_send(tmp_path):
    path = tmp_path / "engine" / FILE_NAME
    door, claude, _ = door_with(Store.open(path))
    claude.script = ["crash-after"]
    with pytest.raises(Crash):
        door.send(CLAUDE, "hello", key="k", label="Seat allocator")
    assert len(claude.admitted) == 1
    later = Door(Store.open(path), {"claude": claude, "opencode": FakeBackend("opencode")})
    receipt = later.receipt("k")   # the keeper's reconciliation reads the session's own record
    assert (receipt.state, receipt.message_id) == ("delivered", "claude-msg-1")
    assert later.send(CLAUDE, "hello", key="k", label="Seat allocator") == receipt
    assert claude.sends == ["claude-msg-1"]


def test_a_refusal_sends_nothing_and_frees_the_key():
    door, claude, _ = door_with()
    claude.script = ["refuse"]
    refused = door.send(CLAUDE, "hello", key="k", label="Seat allocator", when="idle")
    assert (refused.state, refused.message_id) == ("refused", None) and "busy" in refused.detail
    assert claude.admitted == {} and door.receipt("k") is None
    receipt = door.send(CLAUDE, "hello", key="k", label="Seat allocator", when="idle")
    assert (receipt.state, receipt.message_id) == ("delivered", "claude-msg-2")
    assert claude.admitted["claude-msg-2"]["when"] == "idle"


def test_after_an_unknown_outcome_a_refusal_keeps_the_intent_and_its_id():
    door, claude, _ = door_with()
    claude.script, claude.look_fails = ["fail"], True
    unknown = door.send(CLAUDE, "hello", key="k", label="Seat allocator")
    assert (unknown.state, unknown.message_id) == ("pending", "claude-msg-1") and "unknown" in unknown.detail
    claude.look_fails, claude.script = False, ["refuse"]
    kept = door.send(CLAUDE, "hello", key="k", label="Seat allocator")
    assert (kept.state, kept.message_id) == ("pending", "claude-msg-1")   # never released: it may still land
    receipt = door.send(CLAUDE, "hello", key="k", label="Seat allocator")
    assert (receipt.state, receipt.message_id) == ("delivered", "claude-msg-1")
    assert claude.sends == ["claude-msg-1"] * 3 and list(claude.admitted) == ["claude-msg-1"]


# ------------------------------------------------------------- the caller's read-only guard (D-1 §6.2)

def test_a_guard_that_refuses_the_first_intent_cancels_it_with_zero_rows_and_no_send():
    store = Store.memory()
    door, claude, _ = door_with(store)
    seen = []

    def guard(snap):   # a real read-only snapshot: the table is there and readable under the writer lock
        seen.append([tuple(row) for row in snap.read(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='engine_once'")])
        return False

    with pytest.raises(OnceCancelled, match="caller guard refused before intent"):
        door.send(CLAUDE, "hello", key="k", label="Seat allocator", guard=guard)
    assert seen == [[(1,)]] and claude.sends == []
    assert store.read("SELECT * FROM engine_once") == [] and door.receipt("k") is None


def test_a_resend_the_session_holds_no_trace_of_is_not_sent_when_the_guards_read_refuses():
    store = Store.memory()
    door, claude, _ = door_with(store)
    claude.script = ["crash"]          # the intent is written, the send never happened
    with pytest.raises(Crash):
        door.send(CLAUDE, "hello", key="k", label="Seat allocator")
    refused = door.send(CLAUDE, "hello", key="k", label="Seat allocator", guard=lambda snap: False)
    assert (refused.state, refused.message_id, refused.session) == ("pending", "claude-msg-1", CLAUDE)
    assert refused.detail == ("caller guard refused resend on existing intent; intent kept for query-only "
                              "Door.receipt reconciliation")
    assert claude.sends == ["claude-msg-1"]   # nothing resent …
    assert [p.intent["message_id"] for p in store.intents_pending()] == ["claude-msg-1"]   # … and nothing released
    allowed = door.send(CLAUDE, "hello", key="k", label="Seat allocator", guard=lambda snap: True)
    assert (allowed.state, allowed.message_id) == ("delivered", "claude-msg-1")   # the kept intent, its own id
    assert claude.sends == ["claude-msg-1", "claude-msg-1"]   # the one recorded id, never a new one
    assert list(claude.admitted) == ["claude-msg-1"]


def test_a_retry_the_session_shows_the_message_for_settles_without_asking_the_guard():
    door, claude, _ = door_with()
    claude.script = ["crash-after"]    # admitted, then the process died before the outcome was recorded
    with pytest.raises(Crash):
        door.send(CLAUDE, "hello", key="k", label="Seat allocator")
    asked = []
    receipt = door.send(CLAUDE, "hello", key="k", label="Seat allocator",
                        guard=lambda snap: asked.append(snap) or False)
    assert (receipt.state, receipt.message_id) == ("delivered", "claude-msg-1")
    assert asked == [] and claude.sends == ["claude-msg-1"]   # the exact id's own evidence settles it: no new send


def test_receipt_refreshes_an_admitted_message_and_knows_nothing_of_an_unused_key():
    door, _, opencode = door_with(state="pending")
    pending = door.send(OPENCODE, "hello", key="k", label="Seat allocator")
    assert (pending.state, pending.detail) == ("pending", "fake pending")
    opencode.admitted[pending.message_id]["state"] = "delivered"
    assert door.receipt("k").state == "delivered"
    del opencode.admitted[pending.message_id]
    assert door.receipt("k").state == "uncertain"   # admitted, then gone from the session: never replayed
    assert door.receipt("never-used") is None


def test_a_different_body_under_the_message_id_is_never_acknowledged():
    door, claude, _ = door_with()
    claude.body = "someone else's words"
    receipt = door.send(CLAUDE, "hello", key="k", label="Seat allocator")
    assert receipt.state == "uncertain" and "different body" in receipt.detail
    assert door.send(CLAUDE, "hello", key="k", label="Seat allocator").state == "uncertain"
    assert claude.sends == ["claude-msg-1"]


def test_the_label_and_the_stamp_are_the_one_composers():
    door, claude, opencode = door_with()
    door.send(CLAUDE, "Allocator wake due: run one wake.", key="a", label="Seat allocator")
    sent = claude.admitted["claude-msg-1"]
    assert sent["message"] == oc_steer.compose("Allocator wake due: run one wake.", False, None,
                                               sender="Seat allocator")
    assert sent["message"] == "Seat allocator writes: Allocator wake due: run one wake. (from Seat allocator, not Dan)"
    assert (sent["stamp"]["kind"], sent["stamp"]["sender_kind"]) == ("steer", "allocator")

    relay = {"rules": True, "nnn": "341", "via": "Inbox-037", "who": {"conversation": "ses_inbox", "kind": "inbox"}}
    door.send(OPENCODE, '"Go ahead."', key="b", label=relay)
    sent = opencode.admitted["opencode-msg-1"]
    assert sent["message"] == 'Dan rules: "Go ahead." (relayed by Manager-Session-341 via Inbox-037)'
    # the inbox's relay is stamped by its tail (`via Inbox-037`), whichever process sends it (the keeper has no
    # session of its own): sender the relaying inbox's title, sender_kind inbox (oc_steer.steer_stamp, spec §15.2)
    assert (sent["stamp"]["kind"], sent["stamp"]["sender"], sent["stamp"]["sender_kind"]) == (
        "relay", "Inbox-037", "inbox")

    door.send(OPENCODE, "Check-in due.", key="c", label="Inbox-037")
    assert opencode.admitted["opencode-msg-2"]["stamp"]["sender_kind"] == "script"   # the engine speaks as a script

    with pytest.raises(ValueError, match="has no colour"):
        door.send(CLAUDE, "x", key="d", label={"colour": "red"})
    with pytest.raises(ValueError, match="names its sender"):
        door.send(CLAUDE, "x", key="d", label=" ")


def test_one_key_names_one_message_to_one_session():
    door, claude, _ = door_with()
    claude.script = ["fail"]
    door.send(CLAUDE, "hello", key="k", label="Seat allocator")
    with pytest.raises(ValueError, match="different message or recipient"):
        door.send(CLAUDE, "goodbye", key="k", label="Seat allocator")
    with pytest.raises(ValueError, match="different message or recipient"):
        door.send(OPENCODE, "hello", key="k", label="Seat allocator")


def test_the_session_id_chooses_the_adapter():
    door, claude, opencode = door_with()
    door.send(CLAUDE, "a", key="1", label="Seat allocator")
    door.send(OPENCODE, "b", key="2", label="Seat allocator")
    assert (claude.sends, opencode.sends) == (["claude-msg-1"], ["opencode-msg-1"])
    with pytest.raises(ValueError, match="not an exact session id"):
        door.send("Inbox-037", "c", key="3", label="Seat allocator")
    with pytest.raises(ValueError, match="when is one of"):
        door.send(CLAUDE, "c", key="3", label="Seat allocator", when="later")


# ---------------------------------------------------------------------------- the real adapters, on fake backends

class FakeHost:
    """The Claude host's IPC as the adapter calls it: state, receipt, send and steer."""

    def __init__(self, record: dict | None = None, *, health: dict | None = None):
        self.health = health if health is not None else {"send_stamp": True, "send_only_if_idle": True}
        self.record = record or {"execution_id": CLAUDE, "owner": "host", "state": "ready", "role": "Inbox",
                                 "generation": 3, "last_input_uuid": "u0", "native_session_state": "idle"}
        self.receipts: dict[str, dict] = {}
        self.calls: list[tuple[str, dict]] = []
        self.refuse_busy = False
        self.refuse_code: str | None = None   # a coded host refusal before any write (HostConnection's SeatError)

    def call(self, method, *, wait=None, **params):
        self.calls.append((method, params))
        if method == "state":
            return dict(self.record)
        if method == "receipt":
            return self.receipts.get(params["message_uuid"])
        if method == "recoveries":
            return []
        if method in ("send", "steer"):
            if self.refuse_busy:
                raise oc_backend.SeatBusy("busy", "own_turn")
            if self.refuse_code:
                raise oc_backend.SeatError(f"❌ Claude host {method}: mid-turn: working on its own turn; wait or "
                                           "interrupt", oc_backend.EXIT_ERROR, code=self.refuse_code)
            mid = params["mid"]
            self.receipts.setdefault(mid, {"message_uuid": mid, "submitted": params["submitted"],
                                           "acknowledged": method == "send", "delivered": method == "steer"})
            return self.receipts[mid]
        raise AssertionError(f"unexpected host call {method}")


@pytest.fixture
def host(monkeypatch):
    fake = FakeHost()
    monkeypatch.setattr(oc_claude, "connect", lambda **kw: fake)
    return fake


def test_the_claude_adapter_sends_through_claude_send_with_the_pinned_uuid(host):
    door = Door(Store.memory(), {"claude": ClaudeAdapter(), "opencode": FakeBackend("opencode")})
    receipt = door.send(CLAUDE, "Check-in due.", key="k", label="Inbox-037", when="idle")
    assert receipt.state == "delivered"
    send = next(params for method, params in host.calls if method == "send")
    assert send["mid"] == receipt.message_id and send["execution_id"] == CLAUDE and send["generation"] == 3
    assert send["only_if_idle"] is True and send["stamp"]["kind"] == "steer"
    assert send["submitted"] == "Inbox-037 writes: Check-in due. (from Inbox-037, not Dan)"
    assert door.send(CLAUDE, "Check-in due.", key="k", label="Inbox-037", when="idle") == receipt
    assert [m for m, _ in host.calls].count("send") == 1


def test_the_claude_adapter_steers_mid_turn_and_refuses_idle_sends_into_a_turn(host, monkeypatch):
    monkeypatch.setattr(oc_steer, "claude_gate", lambda record, recovery, **kw: ("steer", "mid-turn"))
    door = Door(Store.memory(), {"claude": ClaudeAdapter(), "opencode": FakeBackend("opencode")})
    refused = door.send(CLAUDE, "batch", key="idle", label="Inbox-037", when="idle")
    assert refused.state == "refused" and "never sent into a turn in progress" in refused.detail
    steered = door.send(CLAUDE, "nudge", key="now", label="Inbox-037", when="now")
    assert steered.state == "delivered"
    assert [m for m, _ in host.calls if m in ("send", "steer")] == ["steer"]
    monkeypatch.setattr(oc_steer, "claude_gate", lambda record, recovery, **kw: ("refuse", "launch_failed"))
    assert door.send(CLAUDE, "x", key="gate", label="Inbox-037").detail == "refuse: launch_failed"


def test_the_claude_adapter_reads_a_busy_host_and_an_unreachable_host_as_nothing_sent(host, monkeypatch):
    door = Door(Store.memory(), {"claude": ClaudeAdapter(), "opencode": FakeBackend("opencode")})
    host.refuse_busy = True
    busy = door.send(CLAUDE, "x", key="busy", label="Inbox-037", when="idle")
    assert busy.state == "refused" and "own_turn" in busy.detail and door.receipt("busy") is None

    def unreachable(**kw):
        raise oc_backend.SeatError("no Claude host", oc_backend.EXIT_NO_HOST)
    monkeypatch.setattr(oc_claude, "connect", unreachable)
    down = door.send(CLAUDE, "x", key="down", label="Inbox-037")
    assert down.state == "refused" and "could not be read before the send" in down.detail


def test_the_claude_adapter_reads_an_uncertain_receipt_as_uncertain(host):
    door = Door(Store.memory(), {"claude": ClaudeAdapter(), "opencode": FakeBackend("opencode")})
    adapter = door._adapter(CLAUDE)
    host.receipts["u1"] = {"message_uuid": "u1", "submitted": "x", "status": "uncertain"}
    assert adapter.look(CLAUDE, "u1").state == "uncertain"
    host.receipts["u2"] = {"message_uuid": "u2", "submitted": "x", "status": "admitted"}
    assert adapter.look(CLAUDE, "u2").state == "pending"
    assert adapter.look(CLAUDE, "u3") is None


def test_the_opencode_adapter_prompts_with_the_pinned_id_and_reads_its_evidence(monkeypatch):
    prompts, held = [], {}

    def prompt(sid, text, delivery=None, resume=None, *, id=None, metadata=None):
        prompts.append({"sid": sid, "delivery": delivery, "id": id, "metadata": metadata})
        if sid.endswith("gone"):
            return 404, {"message": "no such session"}
        held.setdefault(id, {"id": id, "payload": {"text": text}})
        return 200, held[id]

    monkeypatch.setattr(oc_client, "oc_prompt", prompt)
    monkeypatch.setattr(oc_client, "prompt_evidence",
                        lambda sid, mid: ("pending", held[mid]) if mid in held else ("missing", None))
    door = Door(Store.memory(), {"claude": FakeBackend("claude"), "opencode": OpenCodeAdapter()})
    queued = door.send(OPENCODE, "batch", key="idle", label="Inbox-037", when="idle")
    steered = door.send(OPENCODE, "nudge", key="now", label="Inbox-037")
    assert (queued.state, steered.state) == ("pending", "pending")
    assert [(p["delivery"], p["id"]) for p in prompts] == [("queue", queued.message_id), ("steer", steered.message_id)]
    assert queued.message_id.startswith("msg_") and prompts[0]["metadata"]["stamp"]["kind"] == "steer"
    gone = door.send("ses_gone", "x", key="gone", label="Inbox-037")
    assert gone.state == "refused" and "404" in gone.detail and door.receipt("gone") is None


# --------------------------------------------------------------------- the Antigravity adapter, on a fake native host

AGY = "agy-11111111-2222-4333-8444-555555555555"
OTHER_AGY = "agy-99999999-2222-4333-8444-555555555555"


class FakeAgyHost:
    """The native host ABI the adapter reaches through oc_agy: state, receipt, send and resume, with the receipts the
    host holds for exact message UUIDs (never a synthetic ACP process)."""

    def __init__(self, record: dict | None = None):
        self.health = {"antigravity_interface": True, "antigravity_send_only_if_idle": True,
                       "antigravity_native_resume": True}
        self.record = dict(record or {"execution_id": AGY, "owner": "owned", "state": "ready", "role": "Manager",
                                      "generation": 3, "durability": "verified", "own_turn": "idle",
                                      "ready": True, "setup_complete": True, "choices": {"verified": True},
                                      "last_input_uuid": "u0"})
        self.receipts: dict[str, dict] = {}     # message uuid → the host's exact receipt
        self.receipt_flags: dict = {"consumed": True}   # consumed · completed · consumption_unknown · status …
        self.receipt_submitted: str | None = None   # a body the host claims to hold, when it is not ours
        self.calls: list[tuple[str | None, dict]] = []
        self.send_calls: list[dict] = []
        self.busy = False                       # the host's typed SendBusy on an only-if-idle send
        self.lose_reply = False                 # the reply is lost after durable admission

    def call(self, method, operation=None, **params):
        assert method == "antigravity", f"unexpected host call {method!r}"
        self.calls.append((operation, dict(params)))
        if operation == "state":
            return dict(self.record) if params.get("execution_id") == self.record["execution_id"] else None
        if operation == "receipt":
            receipt = self.receipts.get(params.get("message_uuid"))
            return dict(receipt) if receipt is not None else None
        if operation == "resume":
            assert params.get("execution_id") == self.record["execution_id"]
            self.record = {**self.record, "owner": "owned", "state": "ready", "own_turn": "idle", "ready": True,
                           "setup_complete": True, "choices": {"verified": True},
                           "generation": self.record["generation"] + 1}
            return dict(self.record)
        if operation == "send":
            if self.busy:
                raise oc_backend.SeatBusy("busy", "own_turn")
            self.send_calls.append(dict(params))
            mid = params["message_uuid"]
            submitted = self.receipt_submitted if self.receipt_submitted is not None else params["submitted"]
            receipt = {"execution_id": params["execution_id"], "message_uuid": mid,
                       "original": params["original"], "submitted": submitted}
            receipt.update(self.receipt_flags)
            self.receipts[mid] = receipt
            if self.lose_reply:
                raise TimeoutError("the reply was lost after admission")
            return dict(receipt)
        raise AssertionError(f"unexpected Antigravity operation {operation!r}")


def agy_door(monkeypatch, record: dict | None = None) -> tuple[Door, FakeAgyHost]:
    from engine.door import AgyAdapter

    host = FakeAgyHost(record)
    monkeypatch.setattr(oc_backend, "connect", lambda *args, **kw: host)
    return Door(Store.memory(), {"antigravity": AgyAdapter()}), host


def test_the_antigravity_adapter_sends_the_minted_uuid_through_the_idle_gate(monkeypatch):
    door, host = agy_door(monkeypatch)
    receipt = door.send(AGY, "Check-in due.", key="k", label="Inbox-037", when="idle")
    assert (receipt.state, receipt.session, receipt.key) == ("delivered", AGY, "k")
    assert str(uuid.UUID(receipt.message_id)) == receipt.message_id      # the Door's pre-chosen native UUID
    send = host.send_calls[0]
    assert (send["execution_id"], send["message_uuid"], send["generation"]) == (AGY, receipt.message_id, 3)
    assert send["only_if_idle"] is True
    assert send["submitted"] == "Inbox-037 writes: Check-in due. (from Inbox-037, not Dan)"
    assert send["stamp"]["kind"] == "steer"
    assert door.send(AGY, "Check-in due.", key="k", label="Inbox-037", when="idle") == receipt
    assert len(host.send_calls) == 1


@pytest.mark.parametrize("when", ["now", "idle"])
def test_the_antigravity_adapter_never_sends_into_a_busy_turn_and_frees_the_first_key(monkeypatch, when):
    door, host = agy_door(monkeypatch, {"execution_id": AGY, "owner": "owned", "state": "ready", "role": "Manager",
                                        "generation": 3, "durability": "verified", "own_turn": "running",
                                        "setup_complete": True, "choices": {"verified": True}})
    refused = door.send(AGY, "x", key="k", label="Inbox-037", when=when)
    assert (refused.state, refused.message_id) == ("refused", None) and "busy" in refused.detail
    assert host.send_calls == [] and door.receipt("k") is None
    host.record["own_turn"] = "idle"
    receipt = door.send(AGY, "x", key="k", label="Inbox-037", when=when)
    assert (receipt.state, receipt.session) == ("delivered", AGY)
    assert host.send_calls[0]["only_if_idle"] is True


def test_the_antigravity_hosts_own_busy_refusal_frees_the_key_and_sends_nothing(monkeypatch):
    door, host = agy_door(monkeypatch)
    host.busy = True
    refused = door.send(AGY, "x", key="k", label="Inbox-037", when="idle")
    assert refused.state == "refused" and "busy" in refused.detail and "own_turn" in refused.detail
    assert host.send_calls == [] and host.receipts == {} and door.receipt("k") is None
    host.busy = False
    assert door.send(AGY, "x", key="k", label="Inbox-037", when="idle").state == "delivered"
    assert len(host.send_calls) == 1


# ------------------------------------------------------------- the typed busy code (design [ap:E7O4O0] §6.3)

def test_a_first_refusal_carries_the_adapters_typed_code_and_a_retried_one_stays_pending_without_it():
    from claude_headless.errors import SEND_BUSY as HOST_SEND_BUSY
    assert SEND_BUSY == HOST_SEND_BUSY == "send_busy"                   # the host's own word for it, one code
    backend = FakeBackend("claude")
    door = Door(Store.memory(), {"claude": backend, "opencode": FakeBackend("opencode")})
    backend.script = ["busy", "refuse"]
    busy = door.send(CLAUDE, "x", key="busy", label="Inbox-037")
    assert (busy.state, busy.code, busy.detail) == ("refused", SEND_BUSY, "its own turn is open")
    assert door.receipt("busy") is None                                  # the key is free for the caller's retry
    other = door.send(CLAUDE, "x", key="other", label="Inbox-037")
    assert (other.state, other.code) == ("refused", None) and "busy" in other.detail   # the word alone types nothing
    backend.script = ["fail", "busy"]                                    # an unknown outcome, then a busy refusal
    assert door.send(CLAUDE, "y", key="retried", label="Inbox-037").state == "pending"
    retried = door.send(CLAUDE, "y", key="retried", label="Inbox-037")
    assert (retried.state, retried.code) == ("pending", None)            # its intent is kept: never a refusal
    assert door.send(CLAUDE, "z", key="sent", label="Inbox-037").code is None


def test_the_claude_adapter_types_every_busy_holder_send_busy_and_nothing_else(host, monkeypatch):
    door = Door(Store.memory(), {"claude": ClaudeAdapter(), "opencode": FakeBackend("opencode")})
    host.refuse_busy = True                                              # the host's own SendBusy
    assert door.send(CLAUDE, "x", key="a", label="Inbox-037", when="idle").code == SEND_BUSY
    host.refuse_busy, host.refuse_code = False, "own_turn_busy"          # a host refusal coded busy (NotSent)
    coded = door.send(CLAUDE, "x", key="b", label="Inbox-037")
    assert (coded.state, coded.code) == ("refused", SEND_BUSY) and "busy" not in coded.detail.lower()
    host.refuse_code = "settings_pending"                                # coded, and not busy
    unbusy = door.send(CLAUDE, "x", key="c", label="Inbox-037")
    assert (unbusy.state, unbusy.code) == ("refused", None)
    host.refuse_code = None
    monkeypatch.setattr(oc_steer, "claude_gate", lambda record, recovery, **kw: ("steer", "mid-turn"))
    assert door.send(CLAUDE, "x", key="d", label="Inbox-037", when="idle").code == SEND_BUSY   # never into a turn
    monkeypatch.setattr(oc_steer, "claude_gate", lambda record, recovery, **kw: ("wait", oc_steer.CLAUDE_STARTING))
    starting = door.send(CLAUDE, "x", key="e", label="Inbox-037")
    assert (starting.state, starting.code) == ("refused", None)          # still starting: its own reading, not busy

    def unreadable(**kw):
        raise oc_backend.SeatError("sqlite3.OperationalError: database is busy", oc_backend.EXIT_NO_HOST)
    monkeypatch.setattr(oc_claude, "connect", unreadable)
    down = door.send(CLAUDE, "x", key="f", label="Inbox-037")
    assert down.state == "refused" and "busy" in down.detail and down.code is None


def test_the_antigravity_adapter_types_its_busy_refusals_send_busy_and_its_other_refusals_none(monkeypatch):
    door, host = agy_door(monkeypatch, {"execution_id": AGY, "owner": "owned", "state": "ready", "role": "Manager",
                                        "generation": 3, "durability": "verified", "own_turn": "running",
                                        "setup_complete": True, "choices": {"verified": True}})
    assert door.send(AGY, "x", key="a", label="Inbox-037").code == SEND_BUSY          # the gate's wait
    host.record["own_turn"], host.busy = "idle", True
    assert door.send(AGY, "x", key="b", label="Inbox-037").code == SEND_BUSY          # the host's SendBusy
    host.busy, host.record["durability"] = False, "unverified"
    refused = door.send(AGY, "x", key="c", label="Inbox-037")
    assert (refused.state, refused.code) == ("refused", None) and host.send_calls == []   # the gate's refuse


@pytest.mark.parametrize("flags, state", [
    ({"consumed": True}, "delivered"),
    ({"completed": True}, "delivered"),
    ({"consumption_unknown": True}, "uncertain"),
    ({"status": "accepted"}, "pending"),
])
def test_the_antigravity_receipt_translation_is_exact(monkeypatch, flags, state):
    door, host = agy_door(monkeypatch)
    host.receipt_flags = dict(flags)
    receipt = door.send(AGY, "hello", key="k", label="Inbox-037")
    assert (receipt.state, receipt.message_id) == (state, host.send_calls[0]["message_uuid"])


def test_the_antigravity_receipt_keeps_the_submitted_bytes_so_a_different_body_is_never_acknowledged(monkeypatch):
    door, host = agy_door(monkeypatch)
    host.receipt_submitted = "someone else's words"
    receipt = door.send(AGY, "hello", key="k", label="Inbox-037")
    assert receipt.state == "uncertain" and "different body" in receipt.detail
    seen = door._adapter(AGY).look(AGY, receipt.message_id)
    assert seen is not None and seen.text == "someone else's words"
    assert door.send(AGY, "hello", key="k", label="Inbox-037").state == "uncertain"
    assert len(host.send_calls) == 1


@pytest.mark.parametrize("field, wrong", [("execution_id", OTHER_AGY), ("message_uuid", "agy-not-the-sent-uuid")])
def test_a_receipt_for_another_execution_or_message_uuid_is_never_acknowledged(monkeypatch, field, wrong):
    door, host = agy_door(monkeypatch)
    host.receipt_flags = {"status": "accepted"}
    pending = door.send(AGY, "hello", key="k", label="Inbox-037")
    assert pending.state == "pending"
    host.receipts[pending.message_id][field] = wrong
    assert door.receipt("k").state in ("pending", "uncertain")      # never delivered, and never re-sent
    assert len(host.send_calls) == 1


def test_the_antigravity_lost_reply_is_reconciled_by_the_exact_receipt_never_another_uuid(monkeypatch):
    door, host = agy_door(monkeypatch)
    host.lose_reply = True
    receipt = door.send(AGY, "hello", key="k", label="Inbox-037")
    assert (receipt.state, receipt.message_id) == ("delivered", host.send_calls[0]["message_uuid"])
    lookups = [params for operation, params in host.calls if operation == "receipt"]
    assert lookups and {params.get("message_uuid") for params in lookups} == {receipt.message_id}
    assert door.send(AGY, "hello", key="k", label="Inbox-037") == receipt
    assert len(host.send_calls) == 1


def test_an_old_generation_receipt_stays_reachable_after_a_resume(monkeypatch):
    door, host = agy_door(monkeypatch)
    first = door.send(AGY, "hello", key="first", label="Inbox-037")
    assert first.state == "delivered"
    host.record.update(owner="gone", state="closed")
    second = door.send(AGY, "again", key="second", label="Inbox-037")
    assert second.state == "delivered" and host.send_calls[-1]["generation"] == 4
    seen = door._adapter(AGY).look(AGY, first.message_id)      # the pre-resume generation's receipt, still readable
    assert seen is not None and seen.state == "delivered"
    lookups = [params for operation, params in host.calls if operation == "receipt"]
    assert lookups and all("generation" not in params for params in lookups)


def test_a_gone_antigravity_manager_is_resumed_before_the_one_send(monkeypatch):
    door, host = agy_door(monkeypatch, {"execution_id": AGY, "owner": "gone", "state": "closed", "role": "Manager",
                                        "generation": 3, "durability": "verified", "own_turn": "idle",
                                        "last_input_uuid": "u0"})
    receipt = door.send(AGY, "hello", key="k", label="Inbox-037")
    assert receipt.state == "delivered"
    operations = [operation for operation, _ in host.calls]
    assert "resume" in operations and operations.index("resume") < operations.index("send")
    assert [params.get("execution_id") for operation, params in host.calls if operation == "resume"] == [AGY]
    assert host.send_calls[0]["execution_id"] == AGY and host.send_calls[0]["generation"] == 4


def test_native_receipt_unknown_state_or_missing_exact_body_is_uncertain_not_an_admission():
    from engine.door import _agy_native
    mid = str(uuid.uuid4())
    exact = {"execution_id": AGY, "message_uuid": mid, "original": "Exact words", "submitted": "Exact words"}
    assert _agy_native({**exact, "status": "unknown"}, AGY, mid).state == "uncertain"
    assert _agy_native({"execution_id": AGY, "message_uuid": mid, "consumed": True}, AGY, mid).state == "uncertain"


@pytest.mark.parametrize("code", [200, 204, 404, 503])
def test_w1_g_shell_delete_uses_the_measured_location_and_typed_status(monkeypatch, code):
    calls = []
    def request(method, path, **kwargs):
        calls.append((method, path, kwargs))
        return code, None
    monkeypatch.setattr(oc_client, "oc_request", request)
    result = oc_client.oc_delete_shell("sh_exact", "/home/a directory", timeout=3)
    assert calls == [("DELETE", "/api/shell/sh_exact?location%5Bdirectory%5D=%2Fhome%2Fa+directory", {"timeout": 3})]
    assert result["ok"] is (code != 503)
    if code == 404:
        assert result["already_absent"] is True and result["deleted"] is False
    elif code in (200, 204):
        assert result["deleted"] is True
    else:
        assert "HTTP 503" in result["error"]


def test_w1_g_retirement_deletes_only_owned_shells_and_preserves_the_calling_tree(monkeypatch):
    import engine.door as module
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    monkeypatch.setattr(module, "calling_ancestry", lambda pid=None: (500, 400) if pid is None else (pid,))
    shells = [
        {"id": "sh_wait", "pid": 200, "status": "running", "metadata": {"sessionID": OPENCODE}},
        {"id": "sh_self", "pid": 400, "status": "running", "metadata": {"sessionID": OPENCODE}},
        {"id": "sh_foreign", "pid": 900, "status": "running", "metadata": {"sessionID": "ses_someone_else"}},
    ]
    active, actions = {OPENCODE: {}}, []
    def get(path, timeout=20):
        assert timeout > 0
        if path == "/api/debug/location":
            return [{"directory": "/loaded folder"}]
        if path.startswith("/api/shell?"):
            return list(shells)
        if path == "/api/session/active":
            return dict(active)
        if path.endswith("/inbox"):
            return []
        raise AssertionError(path)
    def request(method, path, **kwargs):
        actions.append((method, path))
        if method == "DELETE":
            sid = path.split("/api/shell/", 1)[1].split("?", 1)[0]
            shells[:] = [s for s in shells if s["id"] != sid]
            return 204, None
        assert path == f"/api/session/{OPENCODE}/interrupt"
        active.pop(OPENCODE, None)
        return 200, {}
    monkeypatch.setattr(oc_client, "oc_get", get)
    monkeypatch.setattr(oc_client, "oc_request", request)
    door = Door(Store.memory())
    first = door.retire_session(OPENCODE, exclude_pids=(400,))
    assert first["ok"] and first["deleted_shells"] == ["sh_wait"] and first["excluded_shells"] == ["sh_self"]
    assert first["remaining_shells"] == ["sh_self"] and first["interrupted"] is False
    assert all("sh_foreign" not in path and "sh_self" not in path for method, path in actions)
    assert actions[0] == ("DELETE", "/api/shell/sh_wait?location%5Bdirectory%5D=%2Floaded+folder")
    # The caller exits; the level-triggered next retirement may now interrupt a zombie wake.
    shells[:] = [s for s in shells if s["id"] != "sh_self"]
    second = door.close_session(OPENCODE, generation=0, close_id=f"close:{OPENCODE}:0",
                                mode="handover", decider={"kind": "keeper", "ref": "handover", "attested": True})
    assert second["status"] == "already_absent" and second["absence_proved"] is True
    assert second["release"]["outstanding"] == [] and second["release"]["released_at"] is not None
    assert shells[0]["id"] == "sh_foreign" and ("POST", f"/api/session/{OPENCODE}/interrupt") in actions


def test_w1_g_unread_shell_registry_never_certifies_retirement(monkeypatch):
    import engine.door as module
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    def unavailable(*args, **kwargs):
        raise TimeoutError("registry unavailable")
    monkeypatch.setattr(oc_client, "oc_running_shells", unavailable)
    door = Door(Store.memory())
    result = door.close_session(OPENCODE, generation=0, close_id=f"close:{OPENCODE}:0", mode="handover", decider={})
    assert result["status"] == "host_unreachable" and not result["ok"] and "unavailable" in result["error"]


@pytest.mark.parametrize("sid", [CLAUDE, AGY])
def test_w1_g_close_transport_preserves_the_frozen_wire_and_identity(monkeypatch, sid):
    import engine.door as module
    calls = []
    def host(method, **params):
        calls.append((method, params))
        return {"ok": False, "status": "preempted", "code": "close_preempted:pending_input",
                "close_id": params["close_id"], "generation": params["generation"], "absence_proved": False,
                "finished_by": None, "exited_at": None, "release": None}
    monkeypatch.setattr(module, "_host_lifecycle", host)
    door = Door(Store.memory(), {"claude": module.ClaudeAdapter(), "antigravity": module.AgyAdapter()})
    told = {"kind": "dan", "ref": "fixture", "attested": False}
    result = door.close_session(sid, generation=3, close_id=f"close:{sid}:3", mode="force", decider=told)
    assert calls == [("close_session", {"execution_id": sid, "generation": 3, "close_id": f"close:{sid}:3",
                                       "mode": "force", "decider": told, "timeout": 10.0})]
    assert result["status"] == "preempted" and result["code"] == "close_preempted:pending_input"


def test_w1_g_seed_is_a_separate_claude_request_and_future_returns_without_waiting(monkeypatch):
    import threading
    import engine.door as module
    calls = []
    monkeypatch.setattr(module, "_host_lifecycle",
                        lambda method, **params: calls.append((method, params)) or {"ok": True, "status": "queued"})
    door = Door(Store.memory(), {"claude": module.ClaudeAdapter()})
    assert door.seed_readback(CLAUDE, generation=4)["status"] == "queued"
    assert door.seed_readback(AGY, generation=4)["status"] == "error"
    assert calls == [("seed_readback", {"execution_id": CLAUDE, "generation": 4, "timeout": 10.0})]
    entered, release = threading.Event(), threading.Event()
    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(2)
        return {"status": "admitted"}
    monkeypatch.setattr(door, "close_session", blocked)
    try:
        future = door.begin_close(CLAUDE, generation=4, close_id="fixture", mode="operator", decider={})
        assert entered.wait(1) and not future.done()
    finally:
        release.set()
        door._lifecycle_pool.shutdown(wait=True)
    assert future.result()["status"] == "admitted"


def test_w1_g_fresh_opencode_pending_input_preempts_before_shell_deletion(monkeypatch):
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    monkeypatch.setattr(oc_client, "oc_running_shells", lambda **kw: {
        OPENCODE: [{"id": "sh_protected", "pid": 222, "status": "running", "metadata": {"sessionID": OPENCODE}}]})
    monkeypatch.setattr(oc_client, "oc_get", lambda path, **kw: [{"id": "new input"}])
    def forbidden(*a, **kw):
        raise AssertionError("a fresh input must preempt before any native deletion or interrupt")
    monkeypatch.setattr(oc_client, "oc_request", forbidden)
    result = Door(Store.memory()).close_session(OPENCODE, generation=0, close_id="close:fixture:0",
                                                mode="handover", decider={})
    assert result["status"] == "preempted" and result["code"] == "close_preempted:pending_input"
    assert result["retirement"]["remaining_shells"] == ["sh_protected"]
