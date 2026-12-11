"""The inbox's batch duty (spec [ap:D0GOY0] §13.3): a fake keeper advances the state machine one step per call —
compose at the stored window (at once for an urgent item), send to the primary idle (now when urgent), read the reply
once without waiting, ask once when it has no answer line, settle every answer line once (a role's address to its
holder NOW, a program's through the relay). A crash anywhere resumes at the stored state without a second message.
After each settle the day's log page is published: a refusal raises to the heartbeat (never swallowed), and the page
itself is the day's digest ([ap:LIXS1L]) — counts, failures by name, log.jsonl's path and fingerprint."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine.door import Door
from engine.seats import Seats, batch, load, queue
from engine.store import Store
from test_engine_seats import FakeBackend, live_mail, mails, wired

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
        live_mail(store, s)
    backend.store = s.store                 # .sent then reads the committed Mail rows, in the Door's old shape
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


_ACTIVE_OFFER: tuple | None = None


def spawn_for_desk(s, desk, *, at: float):
    """Test spawn double driving the real detached Desk offer + wrapper folder contract (P3 E3.1)."""
    ran: list[bool] = []

    def _arg(argv, flag):
        return argv[argv.index(flag) + 1] if flag in argv else None

    def spawn(argv, **kwargs):
        global _ACTIVE_OFFER
        offer_dir = Path(_arg(argv, "--dir"))
        batch_file = _arg(argv, "--batch-file")
        token = _arg(argv, "--offer-token")
        role = _arg(argv, "--offer-role")
        bid = _arg(argv, "--offer-batch")
        unit = _arg(argv, "--unit")
        offer = {"token": token, "role": role, "batch": bid}
        prev = _ACTIVE_OFFER
        _ACTIVE_OFFER = (s.store, offer)
        try:
            try:
                rc, out, err = desk(batch_file)
            except OSError as error:
                rc, out, err = None, "", str(error)
        finally:
            _ACTIVE_OFFER = prev
        (offer_dir / "started").write_text(
            json.dumps({"pid": 999999, "start": 1, "unit": unit, "at": at}) + "\n", encoding="utf-8")
        (offer_dir / "stdout").write_text(out or "", encoding="utf-8")
        (offer_dir / "stderr").write_text(err or "", encoding="utf-8")
        (offer_dir / "exit").write_text(json.dumps({"code": rc, "at": at}) + "\n", encoding="utf-8")
        ran.append(True)
        return None

    return spawn, ran


def advance(s, at, *, reader=None, relay=None, desk=None, log=None):
    """One pass of the fake keeper's batch duty (plus the reconciling pass when ``desk`` runs a detached offer
    child to completion). No ``desk``: the default offer, which the suite's OC_ENGINE_SENDS=off keeps from ever
    starting a real Desk (the whole batch then goes to the primary, as before the Desk)."""
    spawn, ran = (spawn_for_desk(s, desk, at=at) if desk is not None else (None, []))
    kwargs = dict(primary=lambda seats: seats.holder("primary"),
                  reader=reader or (lambda conversation, message_id: ("not yet", "")),
                  relay=relay or (lambda **line: (1, "no relay in this test")),
                  log=log or (lambda *a, **k: None), publisher=lambda: None,
                  spawn=spawn, alive=lambda *a: False, stop_unit=lambda *a: None)
    first = batch.advance(s, "inbox", now=at, **kwargs)
    if not ran:
        return first
    second = batch.advance(s, "inbox", now=at, **kwargs)
    if first and second:
        return f"{first}; {second}"
    return second if second is not None else first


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
    assert advance(s, T0 + 1) == "B0001 sent to Manager-Session-341 (pending)"
    assert (backend.sent[-1].get("recipient"), backend.sent[-1]["when"]) == ("role:primary", "now")

    normal, normal_backend = seated()
    hold(normal, {"sender": "Conductor -001 of [ap:PROG01]", "summary": "One page"}, at=T0)
    assert advance(normal, T0 + 900).startswith("B0001 composed")
    assert normal_backend.sent == []
    assert advance(normal, T0 + 901).startswith("B0001 sent")
    assert normal_backend.sent[-1]["when"] == "idle"


# ------------------------------------------------------------------ 3 · composed → sent, once


# ------------------------------------------------------------------ 4 · a crash between composed and sent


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
    assert len([m for m in backend.sent if m.get("recipient") == "role:primary"]) == 1

    assert advance(s, T0 + 903, reader=answered("B0001.1 → allocator: Relayed to Dan.")) == "B0001 answered: 1 line"
    assert queue.read(s.store, "inbox")["batches"]["B0001"]["state"] == "replied"
    assert len([m for m in backend.sent if m.get("recipient") == "role:primary"]) == 1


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
    ask_row, = [r for r in mails(s) if r["key"] == "batch:B0001:ask"]
    assert ask_row["state"] == "pending"                 # the follow-up is a committed Mail row, not a Door send

    assert advance(s, T0 + 904, reader=answered("Still nothing formatted.")) == \
        "B0001: asked once, still no answer line: its items ride the next batch"
    doc = queue.read(s.store, "inbox")
    assert doc["batches"]["B0001"]["state"] == "unanswered"
    assert (doc["items"][str(n)]["state"], doc["items"][str(n)]["asked"]) == ("held", 1)
    assert doc["window"]["due_at"] == T0 + 904 + 900


# ------------------------------------------------------------------ 7 · settling after a handover (symptom 1)


# ------------------------------------------------------------------ 8 · the answer grammar's targets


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
RECORD_FAILED = ("✅ acknowledged\n❌ --record failed: the daemon answered an error  (the steer WAS delivered; "
                 "reconcile the record, do not resend the steer)")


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


# ------------------------------------------------------------------ the Desk takes the batch first ([ap:UPUFQU] §8.10)

RUN = "DK-20261202-111830"
ASK = {"sender": "Conductor -001 of [ap:PROG01]", "sender_kind": "conductor", "program": PROGRAM,
       "reply": f'oc.sh steer "{PROGRAM}"', "verb": "asks", "text": "Release now, or wait for F2?",
       "summary": "Release now or wait?", "recommends": "wait for F2"}
OTHER = {"sender": "Conductor -004 of [ap:PROG02]", "program": "[ap:PROG02]", "text": "Which spec governs?",
         "summary": "Which spec governs?"}
ALLOCATOR = {"sender": "Seat allocator", "sender_kind": "allocator", "reply": "role:allocator",
             "text": "Top-up confirmed?", "summary": "Top-up confirmed?"}
TO_ALLOCATOR = {"sender": "Conductor -002 of [ap:PROG03]", "sender_kind": "conductor", "program": "[ap:PROG03]",
                "reply": "role:allocator", "text": "May we start a second implementer?",
                "summary": "A second implementer?"}   # another program's message addressed to the allocator
PAGE = "[ap:GZEQFC]"                                  # the allocator holder's page (allocator_held)
URGENT_ALLOCATOR = {**ALLOCATOR, "state": "urgent", "text": "🎛️ Allocator-001 → Manager · money · overage possible",
                    "summary": "Paid overage possible"}
LOOSE = {"sender": "Standing seats", "text": "Inbox-002 holds the inbox now.",
         "summary": "Inbox-002 holds the inbox"}    # no address: only the primary answers it


def allocator_held(s, *, at=T0):
    """The allocator held now (Allocator-001 on PAGE): the Desk is then offered the allocator's own notices."""
    s.hand_over("allocator", to=ALLOCATOR_1, page=PAGE, now=at)
    return s


def real_desk(tmp_path, *, start=None):
    """The Desk's own command, unchanged, in-process (oc_desk.cmd_run on a private state folder; only its seat start
    is faked) → (advance's desk runner, the Desk's config, the first messages of the Desks it started)."""
    import contextlib
    import io
    import oc_desk
    cfg = {"nexus_data": str(tmp_path / "no-nexus"), "state_dir": str(tmp_path / "desk-state"), "fresh_days": 30,
           "engine_store_path": str(tmp_path / "desk-store.sqlite3"),
           "workflowy": {"permission_page": "[ap:9CZAZP]", "working_parent": "[ap:U3KYEY]"},
           "seats": {"desk": {"model": "fake/desk", "effort": "xhigh", "context_target": 0.6}}}
    # P2's live Desk gate: a private store, made exactly live the way the D-4 flip will.
    from engine.desk import Desk

    lived = Desk.open(cfg["engine_store_path"])
    make_desk_live(lived.store)
    lived.close()
    started = []

    def seat(kind, directory, first, **kwargs):
        eid = (kwargs.get("new_execution_id") or (lambda: "cc-desk"))()
        started.append(first(eid))
        return {"execution_id": eid}

    def runner(path):
        out = io.StringIO()
        argv = ["run", "--batch-file", path, "--json"]
        store = None
        if _ACTIVE_OFFER is not None:
            store, offer = _ACTIVE_OFFER
            make_desk_live(store)
            if store.path is not None:
                cfg["engine_store_path"] = str(store.path)   # the run lands beside the queue it claims
            argv += ["--offer-token", offer["token"], "--offer-role", offer["role"], "--offer-batch", offer["batch"]]
        with contextlib.redirect_stdout(out):
            rc = oc_desk.cmd_run(oc_desk.build_parser().parse_args(argv), cfg,
                                 start_seat=start or seat, caller_details=lambda: {"category": "terminal"},
                                 engine_store=store)
        return rc, out.getvalue(), ""
    return runner, cfg, started


def make_desk_live(store):
    """Put the Desk schema beside the seats queue and set the exact live protocol on that same store."""
    from engine.desk import Desk

    Desk(store)
    with store.write("desk") as tx:
        tx.execute("INSERT INTO desk_counters VALUES ('cutover_state',1,'live',0)"
                   " ON CONFLICT(key) DO UPDATE SET value=1, text_value='live'")


def desk_run(store, run_id=None):
    """The run row the Desk wrote, read from the store it was handed (run.json is retired)."""
    if run_id is None:
        rows = store.read("SELECT * FROM desk_runs ORDER BY started_at_ms DESC, run_id DESC LIMIT 1")
    else:
        rows = store.read("SELECT * FROM desk_runs WHERE run_id=?", (run_id,))
    assert rows, "no Desk run was written"
    return dict(rows[0])


class Desk:
    """A scripted Desk command: keeps each desk-batch/1 it is handed and answers (exit, desk-run/1 taking ``accept``)."""

    def __init__(self, rc=0, accept=(), *, out=None, err=""):
        self.calls: list[dict] = []
        self.rc, self.accept, self.out, self.err = rc, list(accept), out, err

    def __call__(self, path):
        import json
        offered = json.loads(open(path, encoding="utf-8").read())
        self.calls.append(offered)
        if self.out is not None:
            return self.rc, self.out, self.err
        given = [i["ref"] for i in offered["items"]]
        refs = given + [r for r in self.accept if r not in given]   # a ref it was never handed, claimed anyway
        record = {"format": "desk-run/1", "run": RUN, "desk": "Desk-014", "session": "cc-desk",
                  "state": "running", "batch": offered["batch"],
                  "items": [{"ref": r, "accepted": r in self.accept} for r in refs]}
        return self.rc, json.dumps(record), self.err


def to_primary(backend):
    """What reached the primary: its committed Mail rows (or, on the retained native path, its Door sends)."""
    return [m for m in backend.sent
            if m.get("recipient") == "role:primary" or m.get("session") == PRIMARY]


def test_exit_0_the_desk_keeps_what_it_accepted_and_the_primary_is_sent_the_rest_under_their_own_numbers(tmp_path):
    import oc_desk
    s, backend = seated()
    ask, addressed, other = hold(s, ASK, TO_ALLOCATOR, OTHER, at=T0)
    assert advance(s, T0 + 900) == "B0001 composed (3 items)"
    composed = queue.read(s.store, "inbox")["batches"]["B0001"]["text"]
    runner, cfg, started = real_desk(tmp_path)

    assert advance(s, T0 + 901, desk=runner) == "B0001 sent to Manager-Session-341 (pending); 2 with the Desk"
    run = desk_run(s.store)                                # the Desk's own copy of what it was handed
    directory = oc_desk.run_dir(cfg, run["run_id"])
    offered = oc_desk.read_json(directory / "batch.json")
    assert (offered["format"], offered["batch"], offered["source"]) == ("desk-batch/1", "B0001", "engine")
    assert [(i["ref"], i["inbox_n"], i["text"]) for i in offered["items"]] == [
        ("B0001.1", ask, ASK["text"]), ("B0001.3", other, OTHER["text"])]   # one addressed to the allocator: never
    assert offered["items"][0]["recommends"] == ASK["recommends"] and offered["items"][0]["reply"] == ASK["reply"]
    assert run["state"] == "running" and "## B0001.1 · Conductor -001 of [ap:PROG01]" in started[0]

    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert (row["state"], row["items"], row["desk"]["state"], row["desk"]["items"], row["desk"]["run"]) == (
        "sent", [ask, addressed, other], "accepted", [ask, other], run["run_id"])
    sent, = to_primary(backend)
    head, line = row["text"].splitlines()[0], next(x for x in composed.splitlines() if x.startswith("B0001.2 "))
    assert head.startswith("📦 Batch B0001 · 1 item · Inbox-001 · ")
    assert head.endswith(f"· 2 more with the Desk ({run['run_id']})")
    assert line in row["text"] and row["text"] in sent["message"]   # the rest exactly as composed, under its own number
    assert "B0001.1 ·" not in sent["message"] and "B0001.3 ·" not in sent["message"]
    items = queue.read(s.store, "inbox")["items"]
    assert [items[str(n)]["state"] for n in (ask, addressed, other)] == ["desk", "held", "desk"]
    assert items[str(ask)]["desk_run"] == run["run_id"]

    # the primary answers what it was sent; the Desk's items are never asked about or carried again
    assert advance(s, T0 + 902, reader=answered("B0001.2 → allocator: Confirmed.")) == "B0001 answered: 1 line"
    assert advance(s, T0 + 903).startswith("B0001 settled:")              # nobody holds the allocator here
    items = queue.read(s.store, "inbox")["items"]
    assert [items[str(n)]["state"] for n in (ask, other)] == ["desk", "desk"]
    # W2-B: a Desk-held item is never re-batched; only an unanswered primary item would ride on, and none is left
    assert advance(s, T0 + 5_000, desk=runner) is None
    assert "B0002" not in queue.read(s.store, "inbox")["batches"]


def test_exit_0_items_the_desk_declined_go_to_the_primary_and_the_offer_is_made_once_across_a_busy_primary():
    s, backend = seated()
    ask, other = hold(s, ASK, OTHER, at=T0)
    assert advance(s, T0 + 900).startswith("B0001 composed")
    desk = Desk(accept=["B0001.2"])
    backend.busy.add(PRIMARY)                       # a busy holder is MailWorker's own hold now, never the batch's
    assert advance(s, T0 + 901, desk=desk) == "B0001 sent to Manager-Session-341 (pending); 1 with the Desk"
    backend.busy.discard(PRIMARY)
    assert len(desk.calls) == 1                                       # offered once, before the first try
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert "B0001.1 · Conductor -001" in row["text"] and "B0001.2 ·" not in row["text"]
    assert row["text"] in to_primary(backend)[0]["message"]
    assert advance(s, T0 + 932, reader=answered("B0001.1 (noted)")) == "B0001 answered: 1 line"
    advance(s, T0 + 933)
    items = queue.read(s.store, "inbox")["items"]
    assert (items[str(ask)]["state"], items[str(other)]["state"]) == ("noted", "desk")


def test_exit_3_the_desk_could_not_start_and_the_whole_batch_goes_to_the_primary_as_composed(tmp_path):
    from oc_claude import SeatError
    s, backend = seated()
    numbers = hold(s, ASK, OTHER, at=T0)
    assert advance(s, T0 + 900).startswith("B0001 composed")
    composed = queue.read(s.store, "inbox")["batches"]["B0001"]["text"]
    tries = []

    def no_seat(*a, **k):
        tries.append(1)
        raise SeatError("No quota right now.")
    runner, _, _ = real_desk(tmp_path, start=no_seat)
    assert advance(s, T0 + 901, desk=runner) == "B0001 sent to Manager-Session-341 (pending)"
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert (row["desk"]["state"], row["desk"]["exit"], row["desk"]["items"]) == ("not started", 3, [])
    assert "No quota right now." in row["desk"]["why"] and len(tries) == 1
    assert row["text"] == composed and composed in to_primary(backend)[0]["message"]
    items = queue.read(s.store, "inbox")["items"]
    assert [items[str(n)]["state"] for n in numbers] == ["held", "held"]


@pytest.mark.parametrize("answer", [(2, "", "BAD INPUT: missing required fields: items"),
                                    (1, "REFUSED: caller category proxy may not write Desk records", ""),
                                    (None, "", "`oc.sh desk run` gave no answer in 120 s and was stopped"),
                                    (0, "not a desk-run/1 at all", ""), "raises"],
                         ids=["exit 2", "exit 1", "no exit", "exit 0 unreadable", "runner raises"])
def test_any_other_failure_sends_the_whole_batch_to_the_primary_and_invents_no_second_path(answer):
    s, backend = seated()
    numbers = hold(s, ASK, OTHER, at=T0)
    assert advance(s, T0 + 900).startswith("B0001 composed")
    composed = queue.read(s.store, "inbox")["batches"]["B0001"]["text"]
    calls = []

    def desk(path):
        calls.append(path)
        if answer == "raises":
            raise OSError("bash: not found")
        return answer
    events = []
    assert advance(s, T0 + 901, desk=desk, log=lambda event, **f: events.append((event, f))) == \
        "B0001 sent to Manager-Session-341 (pending)"
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert (row["state"], row["desk"]["state"], row["desk"]["items"]) == ("sent", "failed", [])
    assert row["text"] == composed and composed in to_primary(backend)[0]["message"] and len(to_primary(backend)) == 1
    assert [e for e, _ in events] == ["desk", "batched"] and events[0][1]["why"]
    assert "desk" not in events[1][1]
    items = queue.read(s.store, "inbox")["items"]
    assert all(items[str(n)]["state"] == "held" for n in numbers) and len(calls) == 1


def test_an_item_another_sender_addresses_to_a_standing_role_stays_with_the_primary_even_when_the_desk_claims_it():
    s, backend = seated()
    s.hand_over("allocator", to=ALLOCATOR_1, page="[ap:GZEQFC]", now=T0)
    arrow = {**TO_ALLOCATOR, "reply": "→ allocator"}
    page = {**OTHER, "program": "[ap:GZEQFC]"}                     # the allocator holder's own page
    inbox = {**OTHER, "reply": "role:inbox"}                       # another standing role
    ask, role, by_arrow, by_page, by_inbox = hold(s, ASK, TO_ALLOCATOR, arrow, page, inbox, at=T0)
    assert advance(s, T0 + 900).startswith("B0001 composed")
    desk = Desk(accept=[f"B0001.{k}" for k in range(1, 6)])        # it claims refs it was never handed
    assert advance(s, T0 + 901, desk=desk) == "B0001 sent to Manager-Session-341 (pending); 1 with the Desk"
    assert [i["ref"] for i in desk.calls[0]["items"]] == ["B0001.1"]
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert row["desk"]["items"] == [ask]
    for k in (2, 3, 4, 5):
        assert f"B0001.{k} · " in row["text"]
    assert "→ allocator" in row["text"] and row["text"] in to_primary(backend)[0]["message"]
    items = queue.read(s.store, "inbox")["items"]
    assert [items[str(n)]["state"] for n in (ask, role, by_arrow, by_page, by_inbox)] == ["desk"] + ["held"] * 4

    only, only_backend = seated()                    # a batch with nothing the Desk could take is never offered
    hold(only, TO_ALLOCATOR, at=T0)
    assert advance(only, T0 + 900).startswith("B0001 composed")
    untouched = Desk(accept=["B0001.1"])
    assert advance(only, T0 + 901, desk=untouched) == "B0001 sent to Manager-Session-341 (pending)"
    assert untouched.calls == [] and queue.read(only.store, "inbox")["batches"]["B0001"]["desk"]["state"] == "skipped"
    assert "→ allocator" in to_primary(only_backend)[0]["message"]


FINISH = {"sender": "Conductor -001 of [ap:PROG01]", "program": PROGRAM, "state": "urgent",
          "text": "Finished: the release is out.", "summary": "Finished (Dan waits on it)"}
QUESTION = {"sender": "Conductor -004 of [ap:PROG01]", "sender_kind": "conductor", "program": PROGRAM,
            "reply": f'oc.sh steer "{PROGRAM}"', "verb": "writes", "state": "urgent", "delivery_kind": "hold",
            "text": "May we own a bounded design at the MCI boundary? Recommendation: yes.",
            "summary": "Own a bounded design at the MCI boundary? (Dan waits on it)"}   # B0390.1: the `hold` row
HALT = {"sender": "doorbell", "sender_kind": "doorbell", "program": "[ap:PROG04]", "reply": 'oc.sh steer "[ap:PROG04]"',
        "verb": "rings", "state": "urgent", "kinds": ["seat.halted"], "delivery_kind": "seat.halted",
        "ring_kind": "halt", "text": "[ap:PROG04] halted: which schema?",
        "summary": "[ap:PROG04] halted: which schema?"}                             # a recorded HALT, rung at once


def no_read(conversation, message_id):
    raise AssertionError("a batch whose offer is unfinished is never read")


def test_an_urgent_batch_reaches_the_primary_first_then_its_urgent_item_is_offered_and_is_the_desks(tmp_path):
    import oc_desk
    s, backend = seated()
    urgent, other, addressed = hold(s, FINISH, OTHER, TO_ALLOCATOR, at=T0)
    assert advance(s, T0) == "B0001 composed (3 items)"
    real, cfg, _ = real_desk(tmp_path)
    seen = []

    def runner(path):   # the Desk's own command, in-process: when it runs, the primary already has its copy
        seen.append([m["message"] for m in to_primary(backend)])
        return real(path)
    said = advance(s, T0 + 1, desk=runner)
    run = desk_run(s.store)
    assert said == ("B0001 sent to Manager-Session-341 (pending); its offer runs in a child; "
                    f"B0001 offered after its at-once copy: 2 with the Desk ({run['run_id']})")
    copy, = to_primary(backend)                                  # one message: the copy, and nothing after it
    assert seen == [[copy["message"]]] and copy["when"] == "now"
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert row["text"] in copy["message"]
    head = row["text"].splitlines()[0]
    assert head.startswith("⚡ Urgent B0001 · 2 items · Inbox-001 · ")
    assert head.endswith("· 1 more with the Desk; B0001.1 is with the Desk too: it answers the program, and this copy "
                         "is for Dan's eyes: answer it `(noted)`, or your own line overrules the Desk")
    assert "B0001.1 · Conductor -001 of [ap:PROG01]" in row["text"] and "B0001.3 · Conductor -002" in row["text"]
    assert "B0001.2 ·" not in row["text"]                       # what is not urgent stays with the Desk, unseen
    directory = oc_desk.run_dir(cfg, desk_run(s.store)["run_id"])
    offered = oc_desk.read_json(directory / "batch.json")
    assert [(i["ref"], i["inbox_n"], i["urgent"]) for i in offered["items"]] == [
        ("B0001.1", urgent, True), ("B0001.2", other, False)]   # one addressed to the allocator: never offered
    assert (row["state"], row["urgent"], row["desk"]["state"], row["desk"]["items"]) == (
        "sent", True, "accepted", [urgent, other])
    assert "reply_to" not in row and "note" not in row["desk"]
    items = queue.read(s.store, "inbox")["items"]
    assert [items[str(n)]["state"] for n in (urgent, other, addressed)] == ["desk", "desk", "held"]
    assert items[str(urgent)]["desk_run"] == run["run_id"]


@pytest.mark.parametrize("answer", [(3, "", "No quota right now."), (2, "", "BAD INPUT: missing required fields"),
                                    (None, "", "`oc.sh desk run` gave no answer in 120 s and was stopped"),
                                    (0, "not a desk-run/1 at all", ""), "raises"],
                         ids=["exit 3", "exit 2", "no answer", "exit 0 unreadable", "runner raises"])
def test_after_the_copy_a_desk_that_takes_nothing_leaves_the_whole_batch_to_the_primary_as_composed(answer):
    s, backend = seated()
    urgent, other = hold(s, FINISH, OTHER, at=T0)
    assert advance(s, T0) == "B0001 composed (2 items)"
    composed = queue.read(s.store, "inbox")["batches"]["B0001"]["text"]
    calls = []

    def desk(path):
        calls.append(len(to_primary(backend)))      # the copy is out before the Desk runs, whatever it then does
        if answer == "raises":
            raise OSError("bash: not found")
        return answer
    said = advance(s, T0 + 1, desk=desk)
    assert said.startswith("B0001 sent to Manager-Session-341 (pending); its offer runs in a child; "
                           "B0001 offered after its at-once copy: the Desk took none (")
    assert said.endswith("; B0001: what the Desk did not take went to the primary (pending); its reply is read from "
                         "that")
    assert calls == [1]
    rows = to_primary(backend)
    assert len(rows) == 2, [(r.get("recipient"), r.get("kind"), r.get("message", "")[:40]) for r in backend.sent]
    copy, note = rows
    assert copy["when"] == note["when"] == "now" and "B0001.2 ·" not in copy["message"]
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    text = row["desk"]["note"]["text"]
    assert text in note["message"] and text.split("\n", 1)[1] == composed.split("\n", 1)[1]   # every item, as composed
    assert text.startswith(composed.splitlines()[0] + " · the Desk did not take B0001.1, B0001.2 (")
    assert text.splitlines()[0].endswith("every item is yours, as composed; only your reply to this message is read")
    assert (row["reply_to"], row["desk"]["items"], row["desk"]["note"]["state"]) == (note["id"], [], "sent")
    items = queue.read(s.store, "inbox")["items"]
    assert (items[str(urgent)]["state"], items[str(other)]["state"]) == ("urgent", "held")
    asked = []
    assert advance(s, T0 + 2, reader=lambda conversation, message_id: asked.append(message_id) or ("not yet", "")) \
        is None
    assert asked == [note["id"]]                        # the reply is read from that message, never from the copy


def test_after_the_copy_an_item_the_desk_declined_goes_to_the_primary_under_its_own_number():
    s, backend = seated()
    urgent, other = hold(s, FINISH, OTHER, at=T0)
    assert advance(s, T0) == "B0001 composed (2 items)"
    assert advance(s, T0 + 1, desk=Desk(accept=["B0001.1"])).endswith(
        f"1 with the Desk ({RUN}); B0001: what the Desk did not take went to the primary (pending); its reply is "
        "read from that")
    rows = to_primary(backend)
    assert len(rows) == 2, [(r.get("recipient"), r.get("kind"), r.get("message", "")[:40]) for r in backend.sent]
    copy, note = rows
    text = queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]["note"]["text"]
    assert text in note["message"] and text.startswith("⚡ Urgent B0001 · 1 item · Inbox-001 · ")
    assert text.splitlines()[0].endswith(f"· 1 with the Desk ({RUN}); it did not take B0001.2: it is yours; only your "
                                         "reply to this message is read")
    assert "B0001.2 · Conductor -004 of [ap:PROG02]" in text and "B0001.1 ·" not in text
    items = queue.read(s.store, "inbox")["items"]
    assert (items[str(urgent)]["state"], items[str(other)]["state"]) == ("desk", "held")


def test_the_refs_a_copy_left_to_the_desk_keep_the_batchs_order_though_the_store_sorts_keys():
    assert list(batch._held_refs({"refs": {"B0001.10": 10, "B0001.2": 2, "B0001.1": 1}})) == [
        "B0001.1", "B0001.2", "B0001.10"]


def test_with_no_desk_to_start_an_urgent_batch_goes_once_as_composed():
    s, backend = seated()
    hold(s, FINISH, OTHER, at=T0)
    assert advance(s, T0) == "B0001 composed (2 items)"
    composed = queue.read(s.store, "inbox")["batches"]["B0001"]["text"]
    assert advance(s, T0 + 1) == "B0001 sent to Manager-Session-341 (pending)"   # the suite's OC_ENGINE_SENDS=off
    sent, = to_primary(backend)
    assert composed in sent["message"] and sent["when"] == "now"
    assert queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]["state"] == "failed"


def test_when_the_desk_takes_every_item_nothing_goes_to_the_primary(tmp_path):
    s, backend = seated()
    numbers = hold(s, ASK, OTHER, at=T0)
    assert advance(s, T0 + 900).startswith("B0001 composed")
    runner, _, _ = real_desk(tmp_path)
    said = advance(s, T0 + 901, desk=runner)
    assert said.startswith("B0001 with the Desk: all 2 items (DK-") and said.endswith("), none for the primary")
    doc = queue.read(s.store, "inbox")
    assert doc["batches"]["B0001"]["state"] == "desk" and to_primary(backend) == []
    assert [doc["items"][str(n)]["state"] for n in numbers] == ["desk", "desk"]
    assert advance(s, T0 + 5_000, desk=runner) is None                 # nothing waits, nothing is out


@pytest.mark.parametrize("body", [ASK, URGENT_ALLOCATOR, QUESTION],
                         ids=["a program's ask", "an urgent allocator notice", "a waited-on program's question"])
def test_an_offer_whose_process_died_waits_then_sends_the_whole_batch_to_the_primary(body):
    s, backend = seated()
    allocator_held(s)
    hold(s, body, at=T0)
    assert advance(s, T0 + 900).startswith("B0001 composed")
    composed = queue.read(s.store, "inbox")["batches"]["B0001"]["text"]

    def dying(path):
        raise Dying("the keeper died while the Desk was being started")
    with pytest.raises(Dying):
        advance(s, T0 + 901, desk=dying)
    assert queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]["state"] == batch.OFFERING

    never = Desk(accept=["B0001.1"])
    assert advance(s, T0 + 902, desk=never) is None                    # maybe still running elsewhere: it waits
    assert advance(s, T0 + 901 + batch.DESK_CLAIM, desk=never) == "B0001 sent to Manager-Session-341 (pending)"
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert row["desk"]["state"] == "unknown" and never.calls == []      # never offered a second time
    assert row["text"] == composed and composed in to_primary(backend)[0]["message"]
    sent, = to_primary(backend)                                          # one message: no copy went before the offer
    assert sent["when"] == ("now" if body.get("state") == "urgent" else "idle")


def test_the_default_offer_never_starts_a_real_desk_under_the_test_suite():
    assert batch._desk("/nonexistent/desk-batch.json") == (
        None, "", "not offered: the engine's live sends are off (OC_ENGINE_SENDS=off)")


# ------------------------------------------------------------------ the allocator's own notices ([ap:F8AWGW])

def test_the_allocators_own_notices_go_to_the_desk_with_role_allocator_and_the_stored_items_keep_their_address():
    s, backend = seated()
    allocator_held(s)
    role, arrow = hold(s, ALLOCATOR, {**ALLOCATOR, "reply": "→ allocator", "text": "Claude wall at 92%."}, at=T0)
    assert advance(s, T0 + 900) == "B0001 composed (2 items)"
    desk = Desk(accept=["B0001.1", "B0001.2"])
    assert advance(s, T0 + 901, desk=desk) == f"B0001 with the Desk: all 2 items ({RUN}), none for the primary"
    assert [(i["ref"], i["inbox_n"], i["sender"], i["sender_kind"], i["reply"]) for i in desk.calls[0]["items"]] == [
        ("B0001.1", role, "Seat allocator", "allocator", "role:allocator"),
        ("B0001.2", arrow, "Seat allocator", "allocator", "role:allocator")]
    doc = queue.read(s.store, "inbox")
    assert (doc["items"][str(role)]["reply"], doc["items"][str(arrow)]["reply"]) == ("role:allocator", "→ allocator")
    row = doc["batches"]["B0001"]
    assert (row["state"], row["desk"]["items"]) == ("desk", [role, arrow])
    assert row["desk"]["routed"] == {"B0001.2": "role:allocator"}
    assert [doc["items"][str(n)]["state"] for n in (role, arrow)] == ["desk", "desk"] and to_primary(backend) == []


def test_the_desk_commands_own_entry_points_take_the_allocators_notice_and_route_its_ruling_to_role_allocator(
        tmp_path):
    import oc_desk
    import oc_steer
    s, backend = seated()
    allocator_held(s)
    notice, addressed = hold(s, ALLOCATOR, TO_ALLOCATOR, at=T0)
    assert advance(s, T0 + 900) == "B0001 composed (2 items)"
    runner, cfg, started = real_desk(tmp_path)
    assert advance(s, T0 + 901, desk=runner) == "B0001 sent to Manager-Session-341 (pending); 1 with the Desk"
    run = desk_run(s.store)
    directory = oc_desk.run_dir(cfg, run["run_id"])
    item, = oc_desk.read_json(directory / "batch.json")["items"]    # the Desk's own copy of what it was handed
    assert (item["ref"], item["inbox_n"], item["sender"], item["sender_kind"], item["reply"]) == (
        "B0001.1", notice, "Seat allocator", "allocator", "role:allocator")
    assert oc_desk.target_of(item) == {"role": "allocator"}
    assert [tuple(r) for r in s.store.read("SELECT item_ref, accepted FROM desk_run_items ORDER BY item_ref")] == [
        ("B0001.1", 1)]
    assert "## B0001.1 · Seat allocator" in started[0] and "Program: role:allocator" in started[0]
    # The address and voice argv are built by DeliverySeam from the delivery row, covered by the
    # acceptance file's P1 delivery routes; the CLI no longer exposes an argv helper.
    resolved = s.resolve("role:allocator")              # what oc.sh steer's standing route does with role:allocator
    assert (resolved.kind, resolved.role, resolved.holder.session, resolved.redirect) == (
        "role", "allocator", ALLOCATOR_1, None)
    sent, = to_primary(backend)                       # the program's message to the allocator: the primary's, as today
    assert "B0001.2 · Conductor -002 of [ap:PROG03] → allocator" in sent["message"]
    assert "B0001.1 ·" not in sent["message"]
    items = queue.read(s.store, "inbox")["items"]
    assert (items[str(notice)]["state"], items[str(notice)]["reply"]) == ("desk", "role:allocator")
    assert items[str(addressed)]["state"] == "held"


def test_the_offers_copy_of_an_allocator_notice_has_role_allocator_as_its_only_address():
    import oc_desk
    s, _ = seated()
    allocator_held(s)
    stored = {**ALLOCATOR, "program": "[ap:PROG01]", "sid": WORKER}    # a program or sid beside it would win the Desk
    given = batch._as_offered(s, stored)
    assert given["reply"] == "role:allocator" and "program" not in given and "sid" not in given
    assert oc_desk.target_of(given) == {"role": "allocator"}
    assert (given["sender"], given["sender_kind"], given["text"]) == ("Seat allocator", "allocator", ALLOCATOR["text"])
    assert (stored["reply"], stored["program"], stored["sid"]) == ("role:allocator", "[ap:PROG01]", WORKER)  # untouched
    assert batch._as_offered(s, TO_ALLOCATOR) is None and batch._as_offered(s, ASK) is ASK


def test_with_nobody_holding_the_allocator_its_notice_is_not_offered_and_reaches_the_primary_as_today():
    s, backend = seated()
    n = hold(s, ALLOCATOR, at=T0)[0]
    assert advance(s, T0 + 900).startswith("B0001 composed")
    desk = Desk(accept=["B0001.1"])
    assert advance(s, T0 + 901, desk=desk) == "B0001 sent to Manager-Session-341 (pending)"
    assert desk.calls == [] and queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]["state"] == "skipped"
    assert "B0001.1 · Seat allocator → allocator" in to_primary(backend)[0]["message"]   # no Desk started for nothing
    assert queue.read(s.store, "inbox")["items"][str(n)]["state"] == "held"


def test_an_urgent_allocator_notice_alone_has_no_copy_and_one_the_desk_takes_never_reaches_the_primary():
    s, backend = seated()
    allocator_held(s)
    n = hold(s, URGENT_ALLOCATOR, at=T0)[0]
    assert advance(s, T0) == "B0001 composed (1 item)"
    desk, seen = Desk(accept=["B0001.1"]), []

    def runner(path):
        seen.append(len(to_primary(backend)))
        return desk(path)
    assert advance(s, T0 + 1, desk=runner) == f"B0001 with the Desk: all 1 item ({RUN}), none for the primary"
    assert seen == [0] and to_primary(backend) == []                  # no copy at all, so never an empty one
    assert [(i["ref"], i["urgent"]) for i in desk.calls[0]["items"]] == [("B0001.1", True)]
    doc = queue.read(s.store, "inbox")
    assert (doc["batches"]["B0001"]["state"], doc["items"][str(n)]["state"]) == ("desk", "desk")
    assert advance(s, T0 + 2, desk=runner) is None and len(desk.calls) == 1   # nothing waits, nothing offered again


@pytest.mark.parametrize("answer, state", [
    ("declines", "none accepted"), ((3, "", "No quota right now."), "not started"),
    ((2, "", "BAD INPUT: missing required fields"), "failed"),
    ((None, "", "`oc.sh desk run` gave no answer in 120 s and was stopped"), "failed"),
    ((0, "not a desk-run/1 at all", ""), "failed"), ("raises", "failed")],
    ids=["declined", "exit 3", "exit 2", "no answer", "exit 0 unreadable", "runner raises"])
def test_an_urgent_allocator_notice_the_desk_does_not_take_reaches_the_primary_at_once_as_composed(answer, state):
    s, backend = seated()
    allocator_held(s)
    n = hold(s, URGENT_ALLOCATOR, at=T0)[0]
    assert advance(s, T0) == "B0001 composed (1 item)"
    composed = queue.read(s.store, "inbox")["batches"]["B0001"]["text"]

    def desk(path):
        if answer == "raises":
            raise OSError("bash: not found")
        return Desk(accept=[])(path) if answer == "declines" else answer
    assert advance(s, T0 + 1, desk=desk) == "B0001 sent to Manager-Session-341 (pending)"
    sent, = to_primary(backend)
    assert composed in sent["message"] and sent["when"] == "now"
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert (row["state"], row["text"], row["desk"]["state"], row["desk"]["items"]) == ("sent", composed, state, [])
    assert queue.read(s.store, "inbox")["items"][str(n)]["state"] == "urgent"


def test_a_mixed_urgent_batch_sends_the_other_urgent_items_copy_first_and_leaves_the_allocators_notice_to_the_desk():
    s, backend = seated()
    allocator_held(s)
    finish, notice, other = hold(s, FINISH, URGENT_ALLOCATOR, OTHER, at=T0)
    assert advance(s, T0) == "B0001 composed (3 items)"
    desk, seen = Desk(accept=["B0001.1", "B0001.2", "B0001.3"]), []

    def runner(path):   # when the Desk runs, the primary already has its copy
        seen.append([m["message"] for m in to_primary(backend)])
        return desk(path)
    assert advance(s, T0 + 1, desk=runner) == ("B0001 sent to Manager-Session-341 (pending); its offer runs in a child; "
                                               f"B0001 offered after its at-once copy: 3 with the Desk ({RUN})")
    copy, = to_primary(backend)                        # the copy, and nothing after it
    assert seen == [[copy["message"]]] and copy["when"] == "now"
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    head = row["text"].splitlines()[0]
    assert head.startswith("⚡ Urgent B0001 · 1 item · Inbox-001 · ")
    assert head.endswith("· 2 more with the Desk; B0001.1 is with the Desk too: it answers the program, and this copy "
                         "is for Dan's eyes: answer it `(noted)`, or your own line overrules the Desk")
    assert "B0001.1 · Conductor -001 of [ap:PROG01]" in copy["message"] and "Seat allocator" not in copy["message"]
    offered = desk.calls[0]["items"]
    assert [(i["ref"], i["inbox_n"], i["urgent"]) for i in offered] == [
        ("B0001.1", finish, True), ("B0001.2", notice, True), ("B0001.3", other, False)]
    assert offered[1]["reply"] == "role:allocator"
    assert (row["desk"]["items"], "note" in row["desk"]) == ([finish, notice, other], False)
    items = queue.read(s.store, "inbox")["items"]
    assert [items[str(n)]["state"] for n in (finish, notice, other)] == ["desk", "desk", "desk"]


def test_after_a_mixed_copy_a_desk_that_takes_nothing_leaves_the_allocators_notice_to_the_primary_too():
    s, backend = seated()
    allocator_held(s)
    finish, notice, other = hold(s, FINISH, URGENT_ALLOCATOR, OTHER, at=T0)
    assert advance(s, T0) == "B0001 composed (3 items)"
    composed = queue.read(s.store, "inbox")["batches"]["B0001"]["text"]
    said = advance(s, T0 + 1, desk=lambda path: (3, "", "No quota right now."))
    assert said.endswith("; B0001: what the Desk did not take went to the primary (pending); its reply is read from "
                         "that")
    rows = to_primary(backend)
    assert len(rows) == 2, [(r.get("recipient"), r.get("kind"), r.get("message", "")[:40]) for r in backend.sent]
    copy, note = rows
    assert "Seat allocator" not in copy["message"] and "B0001.2 · Seat allocator → allocator" in note["message"]
    text = queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]["note"]["text"]
    assert text in note["message"] and text.split("\n", 1)[1] == composed.split("\n", 1)[1]   # every item: none dropped
    items = queue.read(s.store, "inbox")["items"]
    assert [items[str(n)]["state"] for n in (finish, notice, other)] == ["urgent", "urgent", "held"]


def test_when_the_allocators_notices_are_its_only_urgent_items_there_is_no_copy_and_the_rest_goes_at_once_after():
    s, backend = seated()
    allocator_held(s)
    notice, loose = hold(s, URGENT_ALLOCATOR, LOOSE, at=T0)
    assert advance(s, T0) == "B0001 composed (2 items)"
    desk, seen = Desk(accept=["B0001.1"]), []

    def runner(path):
        seen.append(len(to_primary(backend)))
        return desk(path)
    assert advance(s, T0 + 1, desk=runner) == "B0001 sent to Manager-Session-341 (pending); 1 with the Desk"
    assert seen == [0] and [i["ref"] for i in desk.calls[0]["items"]] == ["B0001.1"]
    sent, = to_primary(backend)
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert row["text"] in sent["message"] and sent["when"] == "now"
    assert row["text"].splitlines()[0].endswith(f"· 1 more with the Desk ({RUN})")
    assert "B0001.2 · Standing seats" in row["text"] and "Seat allocator" not in row["text"]
    items = queue.read(s.store, "inbox")["items"]
    assert (items[str(notice)]["state"], items[str(loose)]["state"]) == ("desk", "held")


# ------------------------------------------------------------------ a program's question goes to the Desk first ([ap:FY3KD0])
# B0390.1 ([ap:C7XHYT]): a question from a program Dan waits on, held by the inbox's `hold` row, reached Dan in the
# at-once copy before the Desk was offered it. Dan's rule: a question reaches the Desk before him. A message held by
# that row (`delivery_kind: hold`, written by the inbox's hold) and a watch's question ring (`ring_kind: question`) are
# left to the Desk as the allocator's own notices are: no copy, offered first, and what the Desk does not take reaches
# the primary at once. A finish, HALT, PARTIAL, death or error stop keeps its copy first, and so does an item held
# before the kinds were recorded.

ACTIVATION = {"sender": "Conductor -006 of [ap:F5V4YD]", "sender_kind": "conductor", "program": "[ap:F5V4YD]",
              "reply": 'oc.sh steer "[ap:F5V4YD]"', "verb": "writes", "delivery_kind": "hold",
              "text": "B4 setup is delivered on its branch: may it activate?", "summary": "Activation asked"}
STALL = {"sender": "doorbell", "sender_kind": "doorbell", "program": "[ap:4WO61Y]", "reply": 'oc.sh steer "[ap:4WO61Y]"',
         "verb": "rings", "kinds": ["seat.stalled"], "delivery_kind": "seat.stalled", "ring_kind": "stalled",
         "text": "[ap:4WO61Y]'s Conductor stopped without a next step",
         "summary": "[ap:4WO61Y]'s Conductor stopped without a next step"}
WORKER_GO = {"sender": "worker on [ap:M1QOGB]", "sender_kind": "worker", "program": "[ap:BJZ5G4]",
             "reply": 'oc.sh steer "[ap:BJZ5G4]" --sid ses_dbc92d2a0ffeMDbY4GSjkbJPOK', "verb": "writes",
             "state": "urgent", "delivery_kind": "hold", "text": "Behavioral acceptance, not deleted-owner parity: go?",
             "summary": "A go asked by the worker on [ap:M1QOGB] (Dan waits on [ap:BJZ5G4])"}   # B0398.3, 📥1156


@pytest.mark.parametrize("item, first", [
    ({"delivery_kind": "hold"}, True),                                   # a message the inbox held: a question
    ({"delivery_kind": "seat.halted", "ring_kind": "question"}, True),   # a watch's question ring
    ({"sender_kind": "allocator", "delivery_kind": "money"}, True),      # the allocator's own notice ([ap:F8AWGW])
    ({"delivery_kind": "seat.halted", "ring_kind": "halt"}, False),
    ({"delivery_kind": "seat.halted", "ring_kind": "partial"}, False),
    ({"delivery_kind": "socket.landed", "ring_kind": "finished"}, False),
    ({"delivery_kind": "seat.gone", "ring_kind": "gone"}, False),
    ({"delivery_kind": "seat.failed", "ring_kind": "failed"}, False),
    ({"delivery_kind": "seat.gone", "sender_kind": "engine"}, False),   # the engine's own alert
    ({"delivery_kind": "urgent"}, False),                                # hold --urgent: an at-once row in words
    ({"delivery_kind": "for-dan"}, False), ({"delivery_kind": "rtm-halt"}, False),
    ({"delivery_kind": "finding"}, False),
    ({"sender_kind": "conductor", "state": "urgent"}, False),            # held before the kinds were recorded
], ids=["hold", "rung question", "allocator", "halt", "partial", "landed", "gone", "failed", "engine alert", "urgent",
        "for-dan", "rtm-halt", "finding", "no field"])
def test_only_a_held_message_a_rung_question_and_the_allocators_notice_are_desk_first(item, first):
    assert batch._desk_first(item) is first


def test_b0390_a_waited_on_programs_question_is_offered_first_with_no_copy_and_one_the_desk_takes_never_reaches_dan():
    s, backend = seated()
    n = hold(s, QUESTION, at=T0)[0]
    assert advance(s, T0) == "B0001 composed (1 item)"                  # at once: it never waits for the window
    desk, seen = Desk(accept=["B0001.1"]), []

    def runner(path):
        seen.append(len(to_primary(backend)))
        return desk(path)
    assert advance(s, T0 + 1, desk=runner) == f"B0001 with the Desk: all 1 item ({RUN}), none for the primary"
    assert seen == [0] and to_primary(backend) == []                  # no copy at all: the primary is never woken
    offered, = desk.calls[0]["items"]
    assert (offered["ref"], offered["inbox_n"], offered["urgent"], offered["primary_copy"]) == (
        "B0001.1", n, True, False)
    doc = queue.read(s.store, "inbox")
    assert (doc["batches"]["B0001"]["state"], doc["items"][str(n)]["state"]) == ("desk", "desk")
    assert advance(s, T0 + 2, desk=runner) is None and len(desk.calls) == 1   # nothing waits, nothing offered again


@pytest.mark.parametrize("answer, state", [
    ("declines", "none accepted"), ((3, "", "No quota right now."), "not started"),
    ((2, "", "BAD INPUT: missing required fields"), "failed"),
    ((None, "", "`oc.sh desk run` gave no answer in 120 s and was stopped"), "failed"),
    ((0, "not a desk-run/1 at all", ""), "failed"), ("raises", "failed")],
    ids=["declined", "exit 3", "exit 2", "no answer", "exit 0 unreadable", "runner raises"])
def test_a_question_the_desk_does_not_take_reaches_the_primary_at_once_as_composed(answer, state):
    s, backend = seated()
    n = hold(s, QUESTION, at=T0)[0]
    assert advance(s, T0) == "B0001 composed (1 item)"
    composed = queue.read(s.store, "inbox")["batches"]["B0001"]["text"]
    seen = []

    def desk(path):
        seen.append(len(to_primary(backend)))           # offered before anything reaches the primary
        if answer == "raises":
            raise OSError("bash: not found")
        return Desk(accept=[])(path) if answer == "declines" else answer
    assert advance(s, T0 + 1, desk=desk) == "B0001 sent to Manager-Session-341 (pending)"
    sent, = to_primary(backend)                          # one message: the batch as composed, now
    assert seen == [0] and composed in sent["message"] and sent["when"] == "now"
    assert composed.startswith("⚡ Urgent B0001 · 1 item · Inbox-001 · ") and "with the Desk" not in composed
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert (row["state"], row["text"], row["desk"]["state"], row["desk"]["items"]) == ("sent", composed, state, [])
    assert "note" not in row["desk"] and "reply_to" not in row          # its reply is read from that one message
    assert queue.read(s.store, "inbox")["items"][str(n)]["state"] == "urgent"


def test_a_mixed_urgent_batch_sends_the_halts_copy_first_and_leaves_the_question_to_the_desk():
    s, backend = seated()
    halt, question, other = hold(s, HALT, QUESTION, OTHER, at=T0)
    assert advance(s, T0) == "B0001 composed (3 items)"
    desk, seen = Desk(accept=["B0001.1", "B0001.2", "B0001.3"]), []

    def runner(path):   # when the Desk runs, the primary already has the HALT's copy
        seen.append([m["message"] for m in to_primary(backend)])
        return desk(path)
    assert advance(s, T0 + 1, desk=runner) == ("B0001 sent to Manager-Session-341 (pending); its offer runs in a child; "
                                               f"B0001 offered after its at-once copy: 3 with the Desk ({RUN})")
    copy, = to_primary(backend)                        # the copy, and nothing after it
    assert seen == [[copy["message"]]] and copy["when"] == "now"
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    head = row["text"].splitlines()[0]
    assert head.startswith("⚡ Urgent B0001 · 1 item · Inbox-001 · ")
    assert head.endswith("· 2 more with the Desk; B0001.1 is with the Desk too: it answers the program, and this copy "
                         "is for Dan's eyes: answer it `(noted)`, or your own line overrules the Desk")
    assert "B0001.1 · doorbell → [ap:PROG04]" in copy["message"]
    assert "B0001.2 ·" not in copy["message"] and "B0001.3 ·" not in copy["message"]   # never the question
    offered = desk.calls[0]["items"]
    assert [(i["ref"], i["inbox_n"], i["urgent"], i["primary_copy"]) for i in offered] == [
        ("B0001.1", halt, True, True), ("B0001.2", question, True, False), ("B0001.3", other, False, False)]
    assert (row["desk"]["items"], "note" in row["desk"]) == ([halt, question, other], False)
    items = queue.read(s.store, "inbox")["items"]
    assert [items[str(n)]["state"] for n in (halt, question, other)] == ["desk", "desk", "desk"]


@pytest.mark.parametrize("taken", [None, ["B0001.1", "B0001.3"]], ids=["exit 3", "all but the question"])
def test_after_a_mixed_copy_a_question_the_desk_does_not_take_reaches_the_primary_at_once_in_its_note(taken):
    s, backend = seated()
    halt, question, other = hold(s, HALT, QUESTION, OTHER, at=T0)
    assert advance(s, T0) == "B0001 composed (3 items)"
    composed = queue.read(s.store, "inbox")["batches"]["B0001"]["text"]
    runner = Desk(accept=taken) if taken else (lambda path: (3, "", "No quota right now."))
    assert advance(s, T0 + 1, desk=runner).endswith(
        "; B0001: what the Desk did not take went to the primary (pending); its reply is read from that")
    rows = to_primary(backend)
    assert len(rows) == 2, [(r.get("recipient"), r.get("kind"), r.get("message", "")[:40]) for r in backend.sent]
    copy, note = rows
    assert "B0001.2 ·" not in copy["message"] and note["when"] == "now"
    text = queue.read(s.store, "inbox")["batches"]["B0001"]["desk"]["note"]["text"]
    assert text in note["message"] and "B0001.2 · Conductor -004 of [ap:PROG01] → [ap:PROG01]" in text
    items = queue.read(s.store, "inbox")["items"]
    if taken:   # it took the HALT and the other item: the note is the question alone, under its own number
        assert text.splitlines()[0].endswith(f"· 2 with the Desk ({RUN}); it did not take B0001.2: it is yours; only "
                                             "your reply to this message is read")
        assert "B0001.1 ·" not in text and "B0001.3 ·" not in text
        assert [items[str(n)]["state"] for n in (halt, question, other)] == ["desk", "urgent", "desk"]
    else:       # it took nothing: every item, as composed
        assert text.split("\n", 1)[1] == composed.split("\n", 1)[1]
        assert [items[str(n)]["state"] for n in (halt, question, other)] == ["urgent", "urgent", "held"]


def test_a_question_held_before_its_kind_was_recorded_keeps_todays_copy_first():
    s, backend = seated()
    old = {k: v for k, v in QUESTION.items() if k != "delivery_kind"}   # B0390.1 as the inbox held it on 12-04
    n = hold(s, old, at=T0)[0]
    assert advance(s, T0) == "B0001 composed (1 item)"
    desk = Desk(accept=["B0001.1"])
    assert advance(s, T0 + 1, desk=desk) == ("B0001 sent to Manager-Session-341 (pending); its offer runs in a child; "
                                             f"B0001 offered after its at-once copy: 1 with the Desk ({RUN})")
    copy, = to_primary(backend)
    assert copy["when"] == "now" and ("B0001.1 is with the Desk: it answers the program, and this copy is for Dan's "
                                      "eyes") in copy["message"]
    offered, = desk.calls[0]["items"]
    assert (offered["urgent"], offered["primary_copy"]) == (True, True)
    assert queue.read(s.store, "inbox")["items"][str(n)]["state"] == "desk"


def test_b0398_a_workers_go_for_a_waited_on_program_beside_two_batch_items_goes_to_the_desk_with_no_copy():
    s, backend = seated()
    activation, stall, go = hold(s, ACTIVATION, STALL, WORKER_GO, at=T0)   # B0398: 📥1154, 1155 held; 1156 urgent
    assert advance(s, T0) == "B0001 composed (3 items)"
    desk, seen = Desk(accept=["B0001.1", "B0001.2", "B0001.3"]), []

    def runner(path):
        seen.append(len(to_primary(backend)))
        return desk(path)
    assert advance(s, T0 + 1, desk=runner) == f"B0001 with the Desk: all 3 items ({RUN}), none for the primary"
    assert seen == [0] and to_primary(backend) == []        # B0398 put the go before Dan first; now nothing does
    offered = desk.calls[0]["items"]
    assert [(i["ref"], i["inbox_n"], i["urgent"], i["primary_copy"]) for i in offered] == [
        ("B0001.1", activation, False, False), ("B0001.2", stall, False, False), ("B0001.3", go, True, False)]
    assert offered[2]["reply"] == WORKER_GO["reply"]         # its worker's own route, --sid and all


def test_the_desks_instruction_says_primary_copy_is_a_delivery_fact():
    from pathlib import Path
    text = (Path(batch.__file__).resolve().parents[3] / "agents" / "memory" / "desk.md").read_text(encoding="utf-8")
    assert "`primary_copy: true`" in text and "`primary_copy: false`" in text
    assert "never a sign that Dan has read it" in text and "a critical halt" not in text


# ------------------------------------------------------------------ a reply window that closes with no answer
# B0336 ([ap:64QP4F], [ap:NG7Q3I]): a batch delivered into a busy turn read `attention` on every pass for ten hours and
# held the whole queue behind it. Every sent batch now expires one delivery-table window after the message its reply
# is read from went out: its open items ride a new batch, and with none open it closes. Until then nothing changes.

ATTENTION = ("attention", "its turn ended with no text in chat")


def says(verdict, why=""):
    """A reader that keeps returning one verdict other than ``answered``."""
    return lambda conversation, message_id: (verdict, why)


def settle_by_hand(s, n, *, at):
    """What ``oc.sh inbox_agent done N`` leaves on an item (the Manager settled 📥960 so while B0336 held the queue)."""
    with queue.edit(s.store, "inbox") as doc:
        doc["items"][str(n)].update(state="done", note="settled by hand", settled_at=at)


def test_b0336_a_batch_whose_turn_ended_with_no_text_expires_and_its_open_items_ride_a_new_batch():
    s, backend = seated()
    first, second, third = hold(s, *({"sender": f"Conductor -00{k} of [ap:PROG0{k}]", "program": f"[ap:PROG0{k}]",
                                      "summary": f"Question {k}"} for k in (1, 2, 3)), at=T0)
    assert advance(s, T0 + 900) == "B0001 composed (3 items)"
    assert advance(s, T0 + 901) == "B0001 sent to Manager-Session-341 (pending)"
    later, = hold(s, {"sender": "Conductor -004 of [ap:PROG04]", "program": "[ap:PROG04]", "summary": "A HALT"},
                  at=T0 + 902, every=60)                   # its window falls due long before B0001's ends
    settle_by_hand(s, third, at=T0 + 1_000)
    events = []

    def log(event, **fields):
        events.append((event, fields))
    for at in (T0 + 902, T0 + 1_000, T0 + 901 + 899):     # inside its window: read exactly as before, nothing composed
        assert advance(s, at, reader=says(*ATTENTION), log=log) == \
            "B0001: attention: its turn ended with no text in chat"
    doc = queue.read(s.store, "inbox")
    assert doc["batches"]["B0001"]["state"] == "sent" and "B0002" not in doc["batches"] and \
        [e for e in events if e[0] != "batch-migrated"] == []      # the one-time legacy cohort migration is W2-B's

    assert advance(s, T0 + 901 + 900, reader=says(*ATTENTION), log=log) == (
        "B0001: expired after 15 min with no answer (attention: its turn ended with no text in chat); 2 open items "
        "ride the next batch")
    doc = queue.read(s.store, "inbox")
    row = doc["batches"]["B0001"]
    assert (row["state"], row["expired"]["verdict"], row["expired"]["since"]) == ("unanswered", "attention", T0 + 901)
    assert [(doc["items"][str(n)]["state"], doc["items"][str(n)].get("asked")) for n in (first, second, third)] == [
        ("held", 1), ("held", 1), ("done", None)]
    assert [e for e in events if e[0] != "batch-migrated"] == [
        ("unanswered", {"batch": "B0001", "expired": "attention",
                        "why": "its turn ended with no text in chat", "carried": [first, second]})]

    assert advance(s, T0 + 1_802) == "B0002 composed (3 items)"     # the window its later item opened is long due
    assert advance(s, T0 + 1_803) == "B0002 sent to Manager-Session-341 (pending)"
    assert queue.read(s.store, "inbox")["batches"]["B0002"]["items"] == [first, second, later]
    b0001, b0002 = to_primary(backend)                              # B0001 went once and never again
    assert "📦 Batch B0001 · 3 items" in b0001["message"] and "B0001" not in b0002["message"]
    assert "📦 Batch B0002 · 3 items" in b0002["message"] and b0002["message"].count("asked 1× before") == 2
    assert "Question 3" not in b0002["message"]                    # the item settled by hand is never sent again
    assert [r["id"] for r in mails(s) if r["kind"] == "batch"][-1] == b0002["id"] != b0001["id"]


def test_a_reply_that_never_comes_waits_out_its_window_then_its_item_rides_a_new_batch():
    s, backend = seated()
    n = a_sent_batch(s, {"sender": "Conductor -001 of [ap:PROG01]", "program": PROGRAM, "summary": "One page"})
    before = queue.read(s.store, "inbox")["batches"]["B0001"]
    assert advance(s, T0 + 901 + 899, reader=says("not yet")) is None
    assert queue.read(s.store, "inbox")["batches"]["B0001"] == before      # still waiting, nothing changed

    def dying_reader(conversation, message_id):
        raise Dying("the process died reading the reply")
    with pytest.raises(Dying):                                             # an interrupted read is never an expiry
        advance(s, T0 + 901 + 900, reader=dying_reader)
    assert queue.read(s.store, "inbox")["batches"]["B0001"] == before

    assert advance(s, T0 + 901 + 900, reader=says("not yet")) == \
        "B0001: expired after 15 min with no answer (not yet); 1 open item rides the next batch"
    doc = queue.read(s.store, "inbox")
    assert (doc["batches"]["B0001"]["state"], doc["items"][str(n)]["asked"]) == ("unanswered", 1)
    assert doc["window"]["due_at"] == T0 + 1_801 + 900                     # the unanswered path's own window
    assert advance(s, T0 + 1_801 + 899) is None
    assert advance(s, T0 + 1_801 + 900) == "B0002 composed (1 item)"
    assert advance(s, T0 + 1_801 + 901) == "B0002 sent to Manager-Session-341 (pending)"
    first, again = to_primary(backend)
    assert "📦 Batch B0001 · 1 item" in first["message"] and "📦 Batch B0002 · 1 item" in again["message"]
    assert "asked 1× before" in again["message"]
    assert [r["id"] for r in mails(s) if r["kind"] == "batch"] == [first["id"], again["id"]]


@pytest.mark.parametrize("left_by", ["the Desk", "the Manager by hand"])
def test_an_expired_batch_with_nothing_left_open_closes_answered_and_sends_nothing_again(left_by):
    s, backend = seated()
    if left_by == "the Desk":   # an urgent finish the Desk took: its copy is for Dan's eyes and owes no answer line
        n = hold(s, FINISH, at=T0)[0]
        assert advance(s, T0) == "B0001 composed (1 item)"
        assert advance(s, T0 + 1, desk=Desk(accept=["B0001.1"])).startswith("B0001 sent to Manager-Session-341")
        sent_at, (verdict, why), left = T0 + 1, ("unknown", "the host could not be read"), "desk"
    else:
        n = a_sent_batch(s, {"sender": "Conductor -001 of [ap:PROG01]", "program": PROGRAM, "summary": "One page"})
        settle_by_hand(s, n, at=T0 + 1_000)
        sent_at, (verdict, why), left = T0 + 901, ATTENTION, "done"
    assert advance(s, sent_at + 899, reader=says(verdict, why)) == f"B0001: {verdict}: {why}"   # as before
    events = []
    assert advance(s, sent_at + 900, reader=says(verdict, why), log=lambda e, **f: events.append((e, f))) == (
        f"B0001: expired after 15 min with no answer ({verdict}: {why}); nothing in it waits on the primary's answer: "
        "settled")
    doc = queue.read(s.store, "inbox")
    row = doc["batches"]["B0001"]
    assert (row["state"], row["left"], row["expired"]["verdict"]) == ("answered", [], verdict)
    assert (doc["items"][str(n)]["state"], doc["items"][str(n)].get("asked")) == (left, None)
    assert events == [("expired", {"batch": "B0001", "verdict": verdict, "why": why})]
    assert advance(s, sent_at + 5_000) is None                              # nothing waits and nothing is out
    assert len(to_primary(backend)) == 1 and list(queue.read(s.store, "inbox")["batches"]) == ["B0001"]


def test_its_one_follow_up_gets_a_window_of_its_own_then_the_batch_expires_as_any_other():
    s, backend = seated()
    n = a_sent_batch(s, {"sender": "Conductor -001 of [ap:PROG01]", "program": PROGRAM, "summary": "One page"})
    assert advance(s, T0 + 1_700, reader=answered("I will answer properly in a moment.")) == \
        "B0001: no answer line; asked once"
    assert advance(s, T0 + 901 + 900, reader=says("not yet")) is None       # its own send's window, not the batch's
    assert advance(s, T0 + 1_700 + 899, reader=says(*ATTENTION)) == \
        "B0001: attention: its turn ended with no text in chat"
    assert advance(s, T0 + 1_700 + 900, reader=says(*ATTENTION)) == (
        "B0001: expired after 15 min with no answer (attention: its turn ended with no text in chat); 1 open item "
        "rides the next batch")
    doc = queue.read(s.store, "inbox")
    assert (doc["batches"]["B0001"]["state"], doc["batches"]["B0001"]["expired"]["since"]) == ("unanswered", T0 + 1_700)
    assert doc["items"][str(n)]["asked"] == 1
    assert len([m for m in to_primary(backend) if "your reply had no answer line" in m["message"]]) == 1


@pytest.mark.parametrize("kept, since", [(("created_at",), T0 + 900), ((), 0.0)],
                         ids=["no send time: from when it was composed", "no time at all: already past"])
def test_a_legacy_sent_row_without_its_send_time_expires_from_the_time_it_keeps(kept, since):
    s, _ = seated()
    a_sent_batch(s, {"sender": "Conductor -001 of [ap:PROG01]", "program": PROGRAM, "summary": "One page"})
    with queue.edit(s.store, "inbox") as doc:
        for field in {"sent_at", "created_at"} - set(kept):
            doc["batches"]["B0001"].pop(field)
    if since:
        assert advance(s, since + 899, reader=says("not yet")) is None
    assert advance(s, max(since + 900, T0 + 902), reader=says("not yet")) == \
        "B0001: expired after 15 min with no answer (not yet); 1 open item rides the next batch"
    assert queue.read(s.store, "inbox")["batches"]["B0001"]["expired"]["since"] == since


# ------------------------------------------------------------------ the day's log page publish ([ap:LIXS1L])

def test_a_refused_publish_after_a_settle_is_seen_on_the_heartbeat_never_swallowed():
    """The day's log page is published after each settled batch, and log.jsonl stays the record. A refused publish is
    never swallowed: the settle itself has already landed (its state is written before the publish runs), and the
    refusal reaches the keeper's heartbeat as the seats step's error — the row `oc.sh engine status` prints."""
    from test_engine_keeper import keeper

    def refused():
        raise RuntimeError("not published: Workflowy refused; log.jsonl stays the record")

    s, _ = seated()
    n = a_sent_batch(s, {"sender": "Conductor -001 of [ap:PROG01]", "program": PROGRAM, "summary": "Run the check"})
    assert advance(s, T0 + 902, reader=answered("B0001.1 → [ap:PROG01]: Run it.")) == "B0001 answered: 1 line"

    k = keeper(s, seats={"batch": {"primary": lambda seats: seats.holder("primary"),
                                   "reader": answered("B0001.1 → [ap:PROG01]: Run it."),
                                   "relay": Relay(), "log": lambda *a, **kw: None, "publisher": refused}})
    k.run_pass(T0 + 903)
    errors = [error for name, said in (k.heartbeat()["errors"] or {}).items() for error in said]
    assert any("inbox:batch" in error and "not published" in error and "log.jsonl stays the record" in error
               for error in errors), errors
    doc = queue.read(s.store, "inbox")                     # the settle landed anyway: the record is on disk
    assert doc["batches"]["B0001"]["state"] == "answered" and doc["items"][str(n)]["state"] == "answered"


def test_the_published_page_is_the_day_s_digest_not_the_copied_history(tmp_path):
    """The page holds what [ap:LIXS1L] keeps of a day's log: the event counts, every failure by name, the open items
    now, and, when a pre-cutover file is still on disk, the read-only log.jsonl's path and sha256 fingerprint — never
    the events themselves: those remain one `oc.sh inbox_agent log` away (the live record is engine_events +
    msg_messages)."""
    import oc_inbox_agent as ia

    events = [
        {"at": 1733180000.0, "event": "in", "n": 41, "sender": "Conductor -001 of [ap:PROG01]",
         "text": "Two pages wait on the plan"},
        {"at": 1733180100.0, "event": "batched", "batch": "B0001", "items": [41], "to": "Manager-Session-341"},
        {"at": 1733180200.0, "event": "answered", "batch": "B0001", "lines": 1},
        {"at": 1733180300.0, "event": "relayed", "batch": "B0001", "target": PROGRAM, "kind": "writes",
         "text": "Run it.", "rc": 0},
        {"at": 1733180400.0, "event": "relayed", "batch": "B0001", "target": "[ap:OTHER]", "kind": "rules",
         "text": "Hold the release.", "rc": 1, "output": "refused at the door\nexit 1"},
    ]
    log = tmp_path / "log.jsonl"
    log.write_text('{"event": "in", "n": 41}\n{"event": "batched"}\n', encoding="utf-8")

    body = ia.render_digest("2026-12-03", events, state_dir=tmp_path, open_now=2)

    assert "in 1 · batched 1 · answered 1 · relayed 2" in body and "Failures (1):" in body
    assert "FAILED (exit 1)" in body and "Hold the release." in body   # quoting a failure is authoring
    assert (f"pre-cutover log.jsonl (read-only history): {log} · "
            f"sha256 {hashlib.sha256(log.read_bytes()).hexdigest()}") in body
    assert "Open items now: 2" in body
    assert "Two pages wait on the plan" not in body                     # the history itself is not copied


# ------------------------------------------------------------------ a held relay line never blocks the inbox (keeper bound part 2, Leg 3)

ASKING = {"sender": "Conductor -001 of [ap:PROG01]", "program": PROGRAM, "summary": "Run the check?",
          "reply": f'oc.sh steer "{PROGRAM}"'}


def still_starting():
    """A program relay whose Claude Conductor is still starting: oc_steer sends nothing and says so (its STILL_STARTING
    line), so the batch holds the line like a busy holder's (Leg 2)."""
    import oc_steer
    return Relay((1, f"NOT SENT: the Conductor is {oc_steer.CLAUDE_STARTING}. Re-run with --queue …\n"
                     f"{oc_steer.STILL_STARTING}"))


# ------------------------------------------------------------------ the Door's typed busy code (design [ap:E7O4O0] §6.3)

def door_said(detail, code=None):
    """``seats.deliver`` as a standing-role relay meets the Door's refusal: the receipt's prose and its typed code."""
    receipt = SimpleNamespace(state="refused", detail=detail, code=code, message_id=None)
    return lambda target, text, **kw: SimpleNamespace(state="refused", receipt=receipt, session=ALLOCATOR_1,
                                                      resolved=SimpleNamespace(redirect=None))


def an_allocator_line(s):
    """One allocator item sent to the primary and answered with one line to the allocator: its relay is next."""
    s.hand_over("allocator", to=ALLOCATOR_1, page="[ap:GZEQFC]", now=T0)
    hold(s, {"sender": "Seat allocator", "sender_kind": "allocator", "reply": "role:allocator",
             "summary": "Top-up question"}, at=T0)
    assert advance(s, T0 + 900).startswith("B0001 composed")
    assert advance(s, T0 + 901).startswith("B0001 sent")
    assert advance(s, T0 + 902, reader=answered("B0001.1 → allocator: Top-up confirmed.")) == "B0001 answered: 1 line"


# ------------------------------------------------------------------ U06-L2 · canonical addresses & socket discriminator

def test_u06_reply_target_preserves_socket_prefix_and_precedence():
    # Socket discriminator MUST NOT be stripped into bare [ap:S] (pre-fix stripped socket: -> [ap:SOCK01]!).
    item_sock = {"reply": "socket:[ap:SOCK01]", "program": "[ap:PROG01]", "sid": "cc-11111111-1111-4000-8000-000000000001"}
    assert batch.reply_target(item_sock) == ("socket:[ap:SOCK01]", None)
    assert batch.reply_spec(item_sock) == {
        "target": "socket:[ap:SOCK01]", "sid": None, "fallback_program": "[ap:PROG01]",
    }

    # Precedence: role: > socket:[ap:S] > session:<sid> > program:[ap:P] on multi-field rows.
    item_role = {"reply": "role:allocator", "program": "[ap:PROG01]", "socket": "[ap:SOCK01]", "sid": "cc-1"}
    assert batch.reply_target(item_role) == ("role:allocator", None)

    item_legacy_sock = {
        "reply": 'oc.sh steer "[ap:PROG01]" --sid cc-1 --socket "[ap:SOCK01]"',
        "program": "[ap:PROG01]",
        "sid": "cc-1",
    }
    assert batch.reply_target(item_legacy_sock) == ("socket:[ap:SOCK01]", None)
    assert batch.reply_spec(item_legacy_sock)["fallback_program"] == "[ap:PROG01]"

    item_sess = {"reply": "session:cc-22222222-2222-4000-8000-000000000002", "program": "[ap:PROG01]"}
    assert batch.reply_target(item_sess) == ("session:cc-22222222-2222-4000-8000-000000000002",
                                             "cc-22222222-2222-4000-8000-000000000002")
    assert batch.reply_spec(item_sess)["fallback_program"] == "[ap:PROG01]"

    item_prog_sid = {"program": "[ap:PROG01]", "sid": "cc-33333333-3333-4000-8000-000000000003"}
    assert batch.reply_target(item_prog_sid) == ("session:cc-33333333-3333-4000-8000-000000000003",
                                                 "cc-33333333-3333-4000-8000-000000000003")
    assert batch.reply_spec(item_prog_sid)["fallback_program"] == "[ap:PROG01]"

    assert batch.reply_target({"reply": "program:[ap:PROG01]"}) == ("program:[ap:PROG01]", None)

    # parse_reply accepts canonical socket:/program:/session:/role: targets without dropping socket: prefix.
    lines, odd = batch.parse_reply("B0001.1 → socket:[ap:SOCK01]: Proceed with Step 2.", "B0001", 1)
    assert odd == [] and lines[0]["target"] == "socket:[ap:SOCK01]"

    # compose_batch shows socket:[ap:SOCK01] verbatim while keeping allocator and [ap:PROG01] readable.
    rendered = batch.compose_batch(
        "B0001",
        [{"n": 1, "at": T0, "sender": "worker on [ap:SOCK01]", "reply": "socket:[ap:SOCK01]",
          "program": "[ap:PROG01]", "summary": "Needs ruling."}],
        title="Inbox-001",
        now=T0,
    )
    assert "→ socket:[ap:SOCK01]" in rendered


# ------------------------------------------- the queue's Desk retention barrier (D-1 §6.3)

def desk_runs(store):
    """The Desk's run table as D-1 §6.4 defines it, columns the barrier reads (the desk package owns the real schema)."""
    with store.write("desk") as tx:
        tx.execute("CREATE TABLE desk_runs (run_id TEXT PRIMARY KEY, state TEXT NOT NULL, "
                   "offer_accepted_at_ms INTEGER)")


def offer_batch(store, bid, desk, *, at=T0):
    """One old batch carrying a Desk record, as batch.offer_to_desk / claim_offer / accept_offer leave it."""
    with queue.edit(store, "inbox") as doc:
        doc["batches"][bid] = {"state": "desk", "created_at": at, "desk": desk}


def prune_now(store, *, now=T0 + 8 * 86400, keep_days=7):
    """The keeper's own shape: prune the role's document inside the queue.edit whose transaction holds it."""
    with queue.edit(store, "inbox") as doc:
        return queue.prune(doc, now - keep_days * 86400, store=store)


@pytest.mark.parametrize("desk, run, kept", [
    ({"state": batch.OFFERING, "token": "t0k3n"}, None, True),        # the offer runs: never age it out
    ({"state": batch.CLAIMED}, None, True),                           # no run id: nothing proves the Desk took it
    ({"state": batch.ACCEPTED}, None, True),
    ({"state": batch.CLAIMED, "run": "DK-1"}, ("starting", None), True),   # the run has not stamped the offer
    ({"state": batch.ACCEPTED, "run": "DK-1"}, ("running", None), True),
    ({"state": batch.CLAIMED, "run": "DK-1"}, ("running", 1_000), False),  # offer accepted: the Desk owns it
    ({"state": batch.ACCEPTED, "run": "DK-1"}, ("finished", None), False),  # terminal run: nothing waits on it
    ({"state": batch.CLAIMED, "run": "DK-404"}, None, False),          # a run the table never had: nothing to keep
    ({"state": "released", "exit": 1}, None, False),                   # not an offer in flight: the age rule it had
])
def test_queue_prune_retains_only_a_batch_the_desk_may_still_take(desk, run, kept):
    s, _ = wired()
    desk_runs(s.store)
    if run:
        with s.store.write("desk") as tx:
            tx.execute("INSERT INTO desk_runs(run_id, state, offer_accepted_at_ms) VALUES (?,?,?)", ("DK-1", *run))
    offer_batch(s.store, "B0001", desk)
    assert prune_now(s.store) == (0 if kept else 1)
    assert ("B0001" in queue.read(s.store, "inbox")["batches"]) is kept


def test_queue_prune_prunes_by_age_alone_without_a_store_or_without_the_desk_runs_table():
    s, _ = wired()
    offer_batch(s.store, "B0001", {"state": batch.OFFERING, "token": "t0k3n"})
    assert prune_now(s.store) == 1                                   # no desk_runs table: the barrier is off
    assert queue.read(s.store, "inbox")["batches"] == {}
    doc = {"batches": {"B0002": {"state": "desk", "created_at": T0, "desk": {"state": batch.OFFERING}}}}
    assert queue.prune(doc, T0 + 1) == 1 and doc["batches"] == {}    # a pure unit caller keeps its old rule


def test_both_seats_prune_paths_hand_the_queue_their_store_and_keep_an_active_offer(capsys):
    s, _ = wired()
    desk_runs(s.store)
    offer_batch(s.store, "B0001", {"state": batch.OFFERING, "token": "t0k3n"})
    old = T0 + 8 * 86400
    assert s.prune_queue("inbox", old) == ""                         # Seats.prune_queue: nothing pruned
    assert "B0001" in queue.read(s.store, "inbox")["batches"]
    assert s.housekeeping(old) == ""                                 # Seats.housekeeping: nothing pruned either
    assert "B0001" in queue.read(s.store, "inbox")["batches"]
    err = capsys.readouterr().err
    assert err.count("queue.prune: batch B0001 retained") == 2 and "still in flight" in err


def test_the_inbox_agents_prune_hands_the_queue_the_store_transaction_holds(capsys):
    import oc_inbox_agent
    s, _ = wired()
    desk_runs(s.store)
    offer_batch(s.store, "B0001", {"state": batch.OFFERING, "token": "t0k3n"})
    with queue.edit(s.store, "inbox") as doc:                        # exactly oc_inbox_agent.transaction()'s shape
        oc_inbox_agent.prune(doc, T0 + 8 * 86400, store=s.store)
    assert "B0001" in queue.read(s.store, "inbox")["batches"]
    assert "queue.prune: batch B0001 retained" in capsys.readouterr().err


# ------------------------------------------------------------------ W2-B Chain 1 · WO-5 and WO-6 on the real seam

def pre_cutover(store):
    """The W2-C Step 4 restart window: the Mail is wired and the authority reads (0, 'pre_cutover')."""
    with store.write("msg") as tx:
        tx.execute("UPDATE msg_counters SET value=0, text_value='pre_cutover' WHERE key='cutover_state'")


def quiet(*args, **kwargs):
    """A log that records nothing."""
    return None


def world(store):
    """Everything a pre-cutover producer must leave exactly as it found it."""
    doc = queue.read(store, "inbox")
    return {
        "messages": [dict(r) for r in store.read("SELECT * FROM msg_messages ORDER BY id")],
        "batches": doc["batches"], "items": doc["items"],
        "replies": [dict(r) for r in store.read("SELECT * FROM seats_batch_replies ORDER BY batch_id, item_id")],
        "duties": [dict(r) for r in store.read("SELECT * FROM seats_duties ORDER BY role, duty")],
    }


def test_wo5_seats_batch_producers_fail_closed_pre_cutover():
    """W2-B WO-5 (F1's Seats half): with cutover_state (0, 'pre_cutover') every batch producer that would write a Mail
    row returns its waits line first and writes nothing at all — no msg_messages row, no batch, desk, item or duty
    state, and the stall notice is never enqueued."""
    s, backend = seated()
    n = hold(s, {"sender": "Conductor -001 of [ap:PROG01]", "program": PROGRAM, "summary": "One page",
                 "unanswered_asked": 0}, at=T0)[0]
    assert advance(s, T0 + 900) == "B0001 composed (1 item)"
    assert advance(s, T0 + 901) == "B0001 sent to Manager-Session-341 (pending)"
    pre_cutover(s.store)                                   # the restart window: nothing may be written now
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    owed = {"id": "B0002", "items": [n], "state": "sent", "created_at": T0, "conversation": PRIMARY,
            "desk": {"note": {"state": "owed", "text": "The rest is yours."}}}
    with queue.edit(s.store, "inbox") as doc:
        doc["batches"]["B0002"] = owed
    before = world(s.store)

    assert batch._send(s, "inbox", row, now=T0 + 1_000, primary=lambda seats: seats.holder("primary"),
                       log=quiet) == "B0001 waits: Mail cutover_state is not live"
    assert batch._desk_note(s, "inbox", owed, now=T0 + 1_001, log=quiet) == \
        "B0002: waits: Mail cutover_state is not live"
    assert batch._read(s, "inbox", row, now=T0 + 1_002, reader=answered("I will answer properly in a moment."),
                       log=quiet) == "B0001: waits: Mail cutover_state is not live"
    assert world(s.store) == before                        # not one Mail row, batch, desk note or duty moved

    with queue.edit(s.store, "inbox") as doc:              # one more unanswered ask would stall it and send a notice
        doc["items"][str(n)]["unanswered_asked"] = batch.MAX_UNANSWERED_REASKS - 1
    staged = world(s.store)
    assert batch._carry_over(s, "inbox", row, now=T0 + 1_003) == []
    assert world(s.store) == staged
    assert not [m for m in mails(s) if m["key"] == f"inbox-stalled-unanswered:{n}"]
    assert queue.read(s.store, "inbox")["items"][str(n)]["state"] == "held"


def test_wo6_batch_read_resolves_mail_delivered_to_and_native_message_id_after_handover(monkeypatch):
    """W2-B WO-6 (F2): the reply is read from what the mailbox recorded about the delivery — the conversation that
    actually took the batch (a primary handover included) and its native message id, never the integer SQLite row id —
    and an undelivered batch waits with no read and no expiry against mail that never landed."""
    import oc_claude

    s, backend = seated()
    n = hold(s, {"sender": "Conductor -001 of [ap:PROG01]", "program": PROGRAM, "summary": "One page",
                 "unanswered_asked": 0}, at=T0)[0]
    assert advance(s, T0 + 900) == "B0001 composed (1 item)"
    assert advance(s, T0 + 901) == "B0001 sent to Manager-Session-341 (pending)"
    row = queue.read(s.store, "inbox")["batches"]["B0001"]
    mid = row["message_id"]
    assert isinstance(mid, int)                            # what the batch stores: the Mail row's own integer id
    new_cc = "cc-99999999-8888-7777-6666-555555555555"     # the primary that took it after the handover
    native = "22222222-3333-4444-5555-666666666666"
    s.mail.settle(mid, attempt_id=None, state="delivered", delivered_to=new_cc, native_message_id=native)

    seen = []

    def reader(conversation, message_id):
        seen.append((conversation, message_id))
        return "not yet", ""
    with monkeypatch.context() as patcher:                 # the rule, without a host: what the read is handed
        patcher.setattr(batch, "_reader", reader)
        assert batch._read(s, "inbox", row, now=T0 + 902, reader=None, log=quiet) is None
    assert seen == [(new_cc, native)]                      # never (old conversation, integer id)

    queried = []

    class ExactNativeReceipts:
        def call(self, operation, **params):
            queried.append(params["message_uuid"])
            return {}                                      # one fast look, no native turn to read

    monkeypatch.setattr(oc_claude, "connect", lambda **kwargs: ExactNativeReceipts())
    batch._read(s, "inbox", row, now=T0 + 903, reader=None, log=quiet)
    assert queried == [native]                             # the host is asked for the native id, exactly once

    pending = s.mail.send(key="batch:B0002", kind="batch", when="idle", sender="role:inbox",
                          recipient="role:primary", body="One more batch.", authority="system",
                          sender_actor="engine", sender_class="system", author_kind="system_notice",
                          wake_landed=False)
    n2 = queue.admit(s.store, "inbox", {"state": "held", "sender": "Conductor -002 of [ap:PROG02]",
                                        "program": "[ap:PROG02]", "summary": "Another page",
                                        "unanswered_asked": 0}, now=T0)
    with queue.edit(s.store, "inbox") as doc:
        doc["batches"]["B0002"] = {"id": "B0002", "items": [n2], "state": "sent", "created_at": T0,
                                   "sent_at": T0, "conversation": PRIMARY, "message_id": pending["id"]}
    undelivered = queue.read(s.store, "inbox")["batches"]["B0002"]
    with monkeypatch.context() as patcher:                 # an undelivered batch is never read at all
        patcher.setattr(batch, "_reader", lambda *args: pytest.fail("an undelivered batch must not be read"))
        assert batch._read(s, "inbox", undelivered, now=T0 + 901 + 5_000, reader=None, log=quiet) is None
    assert queue.read(s.store, "inbox")["batches"]["B0002"] == undelivered   # never expired, never touched
    assert not [m for m in mails(s) if m["key"] == "batch:B0002:ask"]
