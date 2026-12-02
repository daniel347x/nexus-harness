"""The inbox's batch duty (spec [ap:D0GOY0] §13.3): a fake keeper advances the state machine one step per call —
compose at the stored window (at once for an urgent item), send to the primary idle (now when urgent), read the reply
once without waiting, ask once when it has no answer line, settle every answer line once (a role's address to its
holder NOW, a program's through the relay). A crash anywhere resumes at the stored state without a second message."""
from __future__ import annotations

import pytest

from engine.door import Door
from engine.seats import Seats, batch, load, queue
from engine.store import Store
from test_engine_seats import FakeBackend, wired

T0 = 1_000_000.0
INBOX_SESSION = "ses_inbox0000000001"
PRIMARY = "cc-11111111-2222-3333-4444-555555555555"
ALLOCATOR_1 = "cc-aaaaaaaa-0000-0000-0000-000000000001"
ALLOCATOR_2 = "cc-bbbbbbbb-0000-0000-0000-000000000002"
PROGRAM = "[ap:PROG01]"


# ------------------------------------------------------------------ the world the keeper meets

class Dying(BaseException):
    """A process dying mid-step: nothing after the raise runs (not an Exception, so the Door cannot catch it)."""


class DyingBackend(FakeBackend):
    """Admits the next message, then dies before its caller can record the receipt."""

    def __init__(self):
        super().__init__()
        self.die = True

    def send(self, session, message, *, message_id, stamp, when):
        native = super().send(session, message, message_id=message_id, stamp=stamp, when=when)
        if self.die:
            self.die = False
            raise Dying("the process died after the message was admitted")
        return native


class Relay:
    """A program relay that records every line and answers from its script."""

    def __init__(self, *answers):
        self.calls: list[dict] = []
        self.answers = list(answers) or [(0, "relayed")]

    def __call__(self, **line):
        self.calls.append(line)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def seated(backend=None, *, at=T0):
    """Fresh seats with the inbox seated (Inbox-001) and the primary adopted (Manager-Session-341)."""
    if backend is None:
        s, backend = wired()
    else:
        store = Store.memory()
        s = Seats(store, load(), door=Door(store, {"claude": backend, "opencode": backend}))
    s.hand_over("inbox", to=INBOX_SESSION, now=at)
    s.hand_over("primary", to=PRIMARY, title="Manager-Session-341", now=at)
    return s, backend


def hold(s, *bodies, at, every=900):
    """Admit each item as held (or the state its body names) behind one batch window due at + every → its numbers."""
    numbers = [queue.admit(s.store, "inbox", {"state": "held", **body}, now=at) for body in bodies]
    with queue.edit(s.store, "inbox") as doc:
        for n, body in zip(numbers, bodies):
            doc["items"][str(n)].update(summary=body.get("summary") or f"item {n}", held_at=at)
        doc["window"] = {"opened_at": at, "every": every, "why": "test", "due_at": at + every}
    return numbers


def advance(s, at, *, reader=None, relay=None):
    """One pass of the fake keeper's batch duty."""
    return batch.advance(s, "inbox", now=at, primary=lambda seats: seats.holder("primary"),
                         reader=reader or (lambda conversation, message_id: ("not yet", "")),
                         relay=relay or (lambda **line: (1, "no relay in this test")),
                         log=lambda *a, **k: None, publisher=lambda: None)


def answered(text):
    """A reader that already holds the primary's reply."""
    return lambda conversation, message_id: ("answered", text)


def a_sent_batch(s, body, *, at=T0):
    """One item held, its batch composed at the window and sent to the primary → the item's number."""
    n = hold(s, body, at=at)[0]
    assert advance(s, at + 900).startswith("B0001 composed")
    assert advance(s, at + 901).startswith("B0001 sent")
    return n


# ------------------------------------------------------------------ 1 · the window

def test_an_empty_queue_composes_nothing_and_a_held_item_waits_for_its_window():
    s, backend = seated()
    assert advance(s, T0) is None
    assert queue.read(s.store, "inbox")["batches"] == {} and backend.sent == []

    first, second = hold(s, {"sender": "Seat allocator", "sender_kind": "allocator", "reply": "role:allocator",
                             "summary": "Top-up confirmed?"},
                         {"sender": "Conductor -001 of [ap:PROG01]", "program": PROGRAM,
                          "summary": "Two pages wait"}, at=T0)
    assert advance(s, T0 + 899) is None
    assert queue.read(s.store, "inbox")["batches"] == {}
    assert advance(s, T0 + 900) == "B0001 composed (2 items)"

    created = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert (created["state"], created["items"]) == ("composed", [first, second])
    assert created["text"].startswith("📦 Batch B0001 · 2 items · Inbox-001")
    assert "→ allocator" in created["text"]
    assert f"→ {PROGRAM}" in created["text"]
    assert backend.sent == []          # composed, never sent: the next pass sends it


# ------------------------------------------------------------------ 2 · urgent, and the send's when

def test_an_urgent_item_composes_at_once_and_a_normal_batch_goes_idle():
    s, backend = seated()
    hold(s, {"sender": "Conductor -001 of [ap:PROG01]", "state": "urgent", "summary": "Dan waits"}, at=T0)
    assert advance(s, T0) == "B0001 composed (1 item)"
    assert queue.read(s.store, "inbox")["batches"]["B0001"]["text"].startswith("⚡ Urgent B0001 · 1 item · Inbox-001")
    assert advance(s, T0 + 1) == "B0001 sent to Manager-Session-341 (delivered)"
    assert (backend.sent[-1]["session"], backend.sent[-1]["when"]) == (PRIMARY, "now")

    normal, normal_backend = seated()
    hold(normal, {"sender": "Conductor -001 of [ap:PROG01]", "summary": "One page"}, at=T0)
    assert advance(normal, T0 + 900).startswith("B0001 composed")
    assert normal_backend.sent == []
    assert advance(normal, T0 + 901).startswith("B0001 sent")
    assert normal_backend.sent[-1]["when"] == "idle"


# ------------------------------------------------------------------ 3 · composed → sent, once

def test_a_composed_batch_is_sent_to_the_primary_once_and_waits_out_its_busy_turn():
    s, backend = seated()
    hold(s, {"sender": "Conductor -001 of [ap:PROG01]", "summary": "One page"}, at=T0)
    assert advance(s, T0 + 900) == "B0001 composed (1 item)"

    backend.busy.add(PRIMARY)                       # the primary is mid-turn: an idle send is refused
    assert advance(s, T0 + 901) == "B0001 waits: busy: its own turn is open"
    assert queue.read(s.store, "inbox")["batches"]["B0001"]["state"] == "composed"
    assert [m for m in backend.sent if m["session"] == PRIMARY] == []

    backend.busy.discard(PRIMARY)
    assert advance(s, T0 + 902) is None            # a refused send is tried again 30 s later (clock.RETRY_AFTER)
    assert advance(s, T0 + 931) == "B0001 sent to Manager-Session-341 (delivered)"
    sent = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert (sent["state"], sent["conversation"], sent["number"]) == ("sent", PRIMARY, "341")
    receipt = s.door.receipt("batch:B0001")
    assert (receipt.key, receipt.state) == ("batch:B0001", "delivered")
    delivered = [m for m in backend.sent if m["session"] == PRIMARY]
    assert len(delivered) == 1 and receipt.message_id == delivered[0]["message_id"]


# ------------------------------------------------------------------ 4 · a crash between composed and sent

def test_a_crash_after_the_send_was_admitted_still_settles_sent_with_one_message():
    backend = DyingBackend()
    s, backend = seated(backend)
    hold(s, {"sender": "Conductor -001 of [ap:PROG01]", "summary": "One page"}, at=T0)
    assert advance(s, T0 + 900).startswith("B0001 composed")

    with pytest.raises(Dying):
        advance(s, T0 + 901)
    doc = queue.read(s.store, "inbox")
    assert doc["batches"]["B0001"]["state"] == "composed"          # nothing was recorded after the send
    assert len([m for m in backend.sent if m["session"] == PRIMARY]) == 1
    assert [p.key for p in s.store.intents_pending()] == ["batch:B0001"]

    assert advance(s, T0 + 902) == "B0001 sent to Manager-Session-341 (delivered)"
    doc = queue.read(s.store, "inbox")
    assert doc["batches"]["B0001"]["state"] == "sent"
    delivered = [m for m in backend.sent if m["session"] == PRIMARY]
    assert len(delivered) == 1                                   # the recorded id, never a second message
    assert s.door.receipt("batch:B0001").message_id == delivered[0]["message_id"]
    assert s.store.intents_pending() == []


# ------------------------------------------------------------------ 5 · a crash between sent and the reply

def test_a_crash_between_sent_and_the_reply_read_never_sends_the_batch_again():
    s, backend = seated()
    hold(s, {"sender": "Conductor -001 of [ap:PROG01]", "summary": "One page"}, at=T0)
    assert advance(s, T0 + 900).startswith("B0001 composed")
    assert advance(s, T0 + 901).startswith("B0001 sent")

    def dying_reader(conversation, message_id):
        raise Dying("the process died reading the reply")

    with pytest.raises(Dying):
        advance(s, T0 + 902, reader=dying_reader)
    assert queue.read(s.store, "inbox")["batches"]["B0001"]["state"] == "sent"
    assert len([m for m in backend.sent if m["session"] == PRIMARY]) == 1

    assert advance(s, T0 + 903, reader=answered("B0001.1 → allocator: Relayed to Dan.")) == "B0001 answered: 1 line"
    assert queue.read(s.store, "inbox")["batches"]["B0001"]["state"] == "replied"
    assert len([m for m in backend.sent if m["session"] == PRIMARY]) == 1


# ------------------------------------------------------------------ 6 · a reply with no answer line

def test_a_reply_with_no_answer_line_is_asked_about_once_then_the_batch_is_unanswered():
    s, backend = seated()
    n = hold(s, {"sender": "Conductor -001 of [ap:PROG01]", "summary": "One page"}, at=T0)[0]
    assert advance(s, T0 + 900).startswith("B0001 composed")
    assert advance(s, T0 + 901).startswith("B0001 sent")
    before = queue.read(s.store, "inbox")["batches"]["B0001"]

    assert advance(s, T0 + 902, reader=lambda conversation, message_id: ("not yet", "I am on it")) is None
    assert queue.read(s.store, "inbox")["batches"]["B0001"] == before      # still waiting, nothing changed

    assert advance(s, T0 + 903, reader=answered("I will answer properly in a moment.")) == \
        "B0001: no answer line; asked once"
    asked = queue.read(s.store, "inbox")["batches"]["B0001"]["asked_again"]
    assert asked["message_id"] and asked["at"] == T0 + 903
    follow = [m for m in backend.sent if "your reply had no answer line" in m["message"]]
    assert len(follow) == 1 and follow[0]["session"] == PRIMARY
    assert s.door.receipt("batch:B0001:ask").state == "delivered"

    assert advance(s, T0 + 904, reader=answered("Still nothing formatted.")) == \
        "B0001: asked once, still no answer line: its items ride the next batch"
    doc = queue.read(s.store, "inbox")
    assert doc["batches"]["B0001"]["state"] == "unanswered"
    assert (doc["items"][str(n)]["state"], doc["items"][str(n)]["asked"]) == ("held", 1)
    assert doc["window"]["due_at"] == T0 + 904 + 900


# ------------------------------------------------------------------ 7 · settling after a handover (symptom 1)

def test_settling_delivers_each_line_to_the_role_holder_now_and_redirects_an_ended_tenure_page():
    s, backend = seated()
    s.hand_over("allocator", to=ALLOCATOR_1, page="[ap:GZEQFC]", now=T0)
    first, second = hold(s, {"sender": "Seat allocator", "sender_kind": "allocator", "reply": "role:allocator",
                             "summary": "Relayed to Dan"},
                         {"sender": "Seat allocator", "sender_kind": "allocator", "reply": "role:allocator",
                          "summary": "Top-up question"}, at=T0)
    assert advance(s, T0 + 900).startswith("B0001 composed")
    assert advance(s, T0 + 901).startswith("B0001 sent")
    assert len([m for m in backend.sent if m["session"] == PRIMARY]) == 1

    s.hand_over("allocator", to=ALLOCATOR_2, page="[ap:K6O3E8]", now=T0 + 950)
    reply = ("B0001.1 → allocator: Relayed to Dan.\n"
             "B0001.2 → [ap:GZEQFC]: Top-up confirmed.")
    assert advance(s, T0 + 960, reader=answered(reply)) == "B0001 answered: 2 lines"
    assert advance(s, T0 + 970) == "B0001 settled: 2 sent, 0 noted, 0 failed, 0 still open"

    to_second = [m for m in backend.sent if m["session"] == ALLOCATOR_2]
    assert len(to_second) == 2
    assert any("Relayed to Dan." in m["message"] for m in to_second)
    assert any("Top-up confirmed." in m["message"] for m in to_second)
    to_first = [m for m in backend.sent if m["session"] == ALLOCATOR_1]
    assert len(to_first) == 1                                        # its stand-down line, nothing else
    assert to_first[0]["message"].startswith(
        "Standing seats writes: You are retired: Allocator-002 holds the allocator. End your turn.")

    doc = queue.read(s.store, "inbox")
    assert doc["items"][str(first)]["state"] == "relayed"
    assert doc["items"][str(second)]["state"] == "relayed"
    redirect = next(e for e in doc["batches"]["B0001"]["relays"].values() if e["target"] == "[ap:GZEQFC]")
    assert redirect["redirect"].startswith("[ap:GZEQFC] is Allocator-001's page")
    assert all(e["rc"] == 0 for e in doc["batches"]["B0001"]["relays"].values())

    sent = len(backend.sent)
    assert advance(s, T0 + 1_800) is None                            # nothing left waits: nothing new goes out
    assert len(backend.sent) == sent


# ------------------------------------------------------------------ 8 · the answer grammar's targets

def test_a_program_line_is_relayed_once_and_its_refusal_dan_hold_and_noted_lines_settle_as_the_grammar_says():
    body = {"sender": "Conductor -001 of [ap:PROG01]", "program": PROGRAM, "summary": "Run the check"}

    relay = Relay()
    s, _ = seated()
    n = a_sent_batch(s, body)
    assert advance(s, T0 + 902, reader=answered("B0001.1 → [ap:PROG01]: Run the check and report.")) == \
        "B0001 answered: 1 line"
    assert advance(s, T0 + 903, relay=relay) == "B0001 settled: 1 sent, 0 noted, 0 failed, 0 still open"
    assert len(relay.calls) == 1
    line = relay.calls[0]
    assert (line["target"], line["text"], line["kind"], line["number"]) == (
        PROGRAM, "Run the check and report.", "writes", "341")
    assert queue.read(s.store, "inbox")["items"][str(n)]["state"] == "relayed"

    refused = Relay((1, "refused"))
    s, _ = seated()
    n = a_sent_batch(s, body)
    advance(s, T0 + 902, reader=answered("B0001.1 → [ap:PROG01]: Run it."))
    assert advance(s, T0 + 903, relay=refused) == "B0001 settled: 0 sent, 0 noted, 1 failed, 1 still open"
    doc = queue.read(s.store, "inbox")
    assert doc["batches"]["B0001"]["state"] == "answered"
    assert (doc["items"][str(n)]["state"], doc["items"][str(n)]["asked"]) == ("held", 1)

    ruling = Relay()
    s, _ = seated()
    n = a_sent_batch(s, body)
    advance(s, T0 + 902, reader=answered(
        'B0001.1 → [ap:PROG01] (Dan rules): "Hold the release." — that decides it.\n'
        "B0001.1 → [ap:PROG01] (adds): my reading: the check waits until Monday."))
    assert advance(s, T0 + 903, relay=ruling) == "B0001 settled: 1 sent, 0 noted, 0 failed, 0 still open"
    assert len(ruling.calls) == 1
    assert (ruling.calls[0]["kind"], ruling.calls[0]["adds"]) == (
        "dan", "my reading: the check waits until Monday.")

    noted = Relay()
    s, _ = seated()
    n = a_sent_batch(s, body)
    advance(s, T0 + 902, reader=answered("B0001.1 (noted)"))
    advance(s, T0 + 903, relay=noted)
    doc = queue.read(s.store, "inbox")
    assert doc["items"][str(n)]["state"] == "noted"
    assert doc["batches"]["B0001"]["state"] == "answered"
    assert noted.calls == []

    held = Relay()
    s, _ = seated()
    first, second = hold(s, body, body, at=T0)
    assert advance(s, T0 + 900).startswith("B0001 composed")
    assert advance(s, T0 + 901).startswith("B0001 sent")
    advance(s, T0 + 902, reader=answered("B0001 (hold)"))
    advance(s, T0 + 903, relay=held)
    doc = queue.read(s.store, "inbox")
    assert doc["batches"]["B0001"]["state"] == "answered"
    for n in (first, second):
        assert doc["items"][str(n)]["state"] == "held"
        assert not doc["items"][str(n)].get("asked")
    assert held.calls == []


# ------------------------------------------------------------------ 9 · an item the inbox never disposed of

def test_an_item_the_inbox_never_disposed_of_is_carried_as_not_seen_by_the_inbox():
    s, _ = seated()
    n = queue.admit(s.store, "inbox", {"state": "new", "sender": "Conductor -001 of [ap:PROG01]",
                                       "text": "Two pages wait on the plan"}, now=T0)
    late = T0 + 41 * 60                        # twice the inbox's 20-minute nudge time, and it is still `new`

    assert advance(s, late) is None            # with no window open it opens one and waits for its due time
    doc = queue.read(s.store, "inbox")
    item = doc["items"][str(n)]
    assert (item["state"], item["unseen"]) == ("held", True)
    assert item["summary"].startswith("not seen by the inbox")
    assert doc["window"]["due_at"] == late + 900

    assert advance(s, late + 900) == "B0001 composed (1 item)"
    text = queue.read(s.store, "inbox")["batches"]["B0001"]["text"]
    assert "not seen by the inbox" in text


# ------------------------------------------------------------------ W5 [ap:RZ9HAO]: a delivery and its record

WORKER = "cc-0c0c0c0c-0000-4000-8000-00000000000c"
LINE = "B0001.1 → [ap:PROG01]: Run the check and report."
RECORD_FAILED = (f"✅ acknowledged\n❌ --record failed: the daemon answered an error  ({batch.DELIVERED}; reconcile "
                 "the record, do not resend the steer)")


class HookedRelay(Relay):
    """A program relay that reports through oc_steer's own receipt hooks, as relay_send does: it binds the exact message
    id before its first possible write (on_dispatch), the session admits it (``admit``: into the native backend's list,
    where the Door's look finds it by that id), and, when it says so, its delivery (on_delivered)."""

    def __init__(self, backend, *answers, admit=True, deliver=True, dispatch=True):
        super().__init__(*answers)
        self.backend, self.admit, self.deliver, self.dispatch = backend, admit, deliver, dispatch

    def __call__(self, **line):
        self.calls.append(line)
        mid = f"msg-{len(self.calls)}"
        if self.dispatch:
            line["on_dispatch"]({"conversation": WORKER, "backend": "claude", "message_id": mid})
        if self.admit:
            self.backend.sent.append({"session": WORKER, "message": line["text"], "message_id": mid, "when": "now"})
        if self.deliver:
            line["on_delivered"]({"conversation": WORKER, "message_id": mid, "detail": "acknowledged"})
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def replied(s):
    """One program item, its batch sent and answered with one line → (its item number, the line's once key)."""
    import hashlib
    n = a_sent_batch(s, {"sender": "Conductor -001 of [ap:PROG01]", "program": PROGRAM, "summary": "Run the check"})
    assert advance(s, T0 + 902, reader=answered(LINE)) == "B0001 answered: 1 line"
    return n, f"batch:B0001:1:{hashlib.sha1('Run the check and report.'.encode('utf-8')).hexdigest()[:12]}"


def again(s, key, relay):
    """The same line relayed again (a later pass, or the primary answering it once more): its once key decides."""
    return batch._relay_one(s, {"id": "B0001", "number": "341"}, {"item": 1, "target": PROGRAM, "kind": "writes",
                                                                  "text": "Run the check and report."},
                            {}, key=key, via="Inbox-001", relay=relay)


def to_worker(backend):
    return [m for m in backend.sent if m["session"] == WORKER]


def test_a_delivered_relay_whose_record_failed_is_settled_sent_once_and_its_record_debt_stays_visible():
    s, backend = seated()
    n, key = replied(s)
    relay = HookedRelay(backend, (1, RECORD_FAILED))                  # no keeper deadline was missed
    assert advance(s, T0 + 903, relay=relay) == ("B0001 settled: 1 sent, 0 noted, 0 failed, 0 still open, "
                                                 "1 delivered with no record (record debt)")
    doc = queue.read(s.store, "inbox")
    entry, = doc["batches"]["B0001"]["relays"].values()
    assert (entry["sent"], entry["rc"], entry["message_id"]) == ("sent", 0, "msg-1")
    assert "--record failed" in entry["record_debt"] and doc["items"][str(n)]["state"] == "relayed"
    with s.store.once(key) as act:
        assert (act.outcome, act.evidence["record"], act.evidence["message_id"]) == ("sent", "failed", "msg-1")
    for at in (T0 + 904, T0 + 905):                                  # later passes
        advance(s, at, relay=relay)
    assert again(s, key, relay)["sent"] == "sent"                     # a repeat of the same line
    assert len(relay.calls) == 1 and len(to_worker(backend)) == 1    # one native message


@pytest.mark.parametrize("bound", [False, True], ids=["refused before binding", "bound, then refused"])
def test_a_relay_that_sent_nothing_frees_its_key_and_the_item_rides_the_next_batch(bound):
    s, backend = seated()
    n, key = replied(s)
    refused = HookedRelay(backend, (1, "NOT SENT: it began a new turn just before the send. Nothing was delivered."),
                          admit=False, deliver=False, dispatch=bound)
    assert advance(s, T0 + 903, relay=refused) == "B0001 settled: 0 sent, 0 noted, 1 failed, 1 still open"
    entry, = queue.read(s.store, "inbox")["batches"]["B0001"]["relays"].values()
    assert (entry["sent"], entry["rc"]) == ("not sent", 1) and queue.read(s.store, "inbox")["items"][str(n)][
        "state"] == "held"
    with s.store.once(key) as act:
        assert act.intent is None                                     # free: nothing went out
    assert again(s, key, HookedRelay(backend, (0, "✅ acknowledged")))["sent"] == "sent"
    assert len(to_worker(backend)) == 1


def test_a_relay_whose_outcome_is_unknown_keeps_its_exact_message_id_and_is_reconciled_by_it_never_sent_again():
    s, backend = seated()
    n, key = replied(s)
    lost = HookedRelay(backend, (1, "❌ the host's reply was lost\nNOT confirmed. Inspect `oc.sh seat info` before "
                                    "retrying; do not send twice blindly."), admit=False, deliver=False)
    assert advance(s, T0 + 903, relay=lost).startswith("B0001 settled: 1 sent, 0 noted, 0 failed, 0 still open, "
                                                       "1 handed over unconfirmed (never resent)")
    entry, = queue.read(s.store, "inbox")["batches"]["B0001"]["relays"].values()
    assert (entry["sent"], entry["message_id"]) == ("unknown", "msg-1") and "never sent again" in entry["output"]
    with s.store.once(key) as act:                                    # the exact native identity, kept for the keeper
        assert (act.outcome, act.intent["session"], act.intent["message_id"]) == (None, WORKER, "msg-1")
    assert again(s, key, lost)["sent"] == "unknown" and len(lost.calls) == 1   # still unconfirmed: never resent
    backend.sent.append({"session": WORKER, "message": "Run the check and report.", "message_id": "msg-1",
                         "when": "now"})                              # the session's own record now shows that id
    assert s.door.settle(key, gone=lambda session: False).state == "delivered"   # the keeper's step 1, by that id
    assert again(s, key, lost)["sent"] == "sent" and len(lost.calls) == 1
    assert len(to_worker(backend)) == 1


def test_relay_send_passes_oc_steers_own_receipt_hooks_through_and_a_plain_steer_has_none():
    import argparse
    import oc_inbox_agent
    import oc_steer
    seen = []

    def fake_steer(argv, *, relay=None, on_dispatch=None, on_delivered=None, **_):
        seen.append((on_dispatch, on_delivered))
        return 0, ""
    mark = (lambda info: None, lambda info: None)
    real, oc_inbox_agent.steer = oc_inbox_agent.steer, fake_steer
    try:
        oc_inbox_agent.relay_send(target=PROGRAM, sid=None, text="x", kind="writes", under=None, number="341",
                                  via="Inbox-001", on_dispatch=mark[0], on_delivered=mark[1])
    finally:
        oc_inbox_agent.steer = real
    assert seen == [mark]
    assert oc_steer.program_hooks(argparse.Namespace()) is None
    hooks = oc_steer.program_hooks(argparse.Namespace(on_dispatch=mark[0], on_delivered=None))
    bound = []
    hooks["on_dispatch"] = bound.append
    got = oc_steer.dispatch_hook(hooks, WORKER, "claude")
    assert list(got) == ["message_uuid"] and bound[0]["message_id"] == got["message_uuid"]
    assert bound[0]["conversation"] == WORKER and bound[0]["backend"] == "claude"
