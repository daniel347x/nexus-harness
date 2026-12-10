"""oc.sh inbox_agent offline: covering · starting · overdue · stopped on a fake clock, never two, the handoff, every
item's disposition (hold · done · reply), the batch as the primary reads it, the reply guard (only lines echoing the
batch's id; none → asked once, never guessed) and the fan-out, each line once under the primary's own words; the
engine's watches, a ring the keeper's Switchboard step decided, and a fork doorbell's claim on its stop.

The state directory is a temporary folder (conftest), and the launcher, the liveness read, the primary, its reply and
the relays are stubs: nothing here reaches Workflowy, OpenCode or the Claude host."""
from __future__ import annotations

import json
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_inbox_agent as inbox  # noqa: E402
from engine.seats import handover  # noqa: E402
from engine.seats import load as load_roles  # noqa: E402
from fixtures.w1_fixtures import plant_heartbeat  # noqa: E402
from test_engine_seats import wired  # noqa: E402

T0 = 1_795_000_000.0
MIN = 60.0
ONE, TWO = "ses_inbox000000000000000001", "ses_inbox000000000000000002"
PAGE = "[ap:INBX01]"
PRIMARY = "cc-11111111-2222-3333-4444-555555555555"


def alive(_session):
    return True, "alive (OpenCode)"


def dead(_session):
    return False, "its OpenCode session is gone"


def launcher_for(session):
    calls = []

    def launch(page, title, agent_name, target):
        calls.append((page, title, agent_name, target))
        return session
    return launch, calls


def started(tmp_path, now=T0, session=ONE, *, beat=True):
    launch, _ = launcher_for(session)
    if beat:
        plant_heartbeat(inbox.seats().store, at=now)   # the keeper's beat at this test's clock
    return inbox.start(PAGE, now=now, state_dir=tmp_path, launcher=launch, alive=alive)


def covering(tmp_path, *, beat=True):
    """A covering inbox: seated 31 minutes ago (past its 30-minute grace), nothing waiting."""
    started(tmp_path, now=T0 - 31 * MIN, beat=beat)


def use_seats(monkeypatch):
    """The inbox's own store and Door: a fresh memory Seats whose fake backend records every send."""
    s, backend = wired()
    monkeypatch.setattr(inbox, "seats", lambda: s)
    return s, backend


@pytest.fixture
def world(monkeypatch):
    return use_seats(monkeypatch)


def seated(s, *, at=T0, session=ONE, primary=PRIMARY, title="Manager-Session-341"):
    """Who holds the roles, in the store: the inbox (Inbox-001) and an adopted primary."""
    s.hand_over("inbox", to=session, page=PAGE, now=at)
    if primary:
        s.hand_over("primary", to=primary, title=title, ending="adopted", now=at)
    return s


def message(tmp_path, *, sender="Conductor -004 of [ap:PROGA1]", program="[ap:PROGA1]",
            reply='oc.sh steer "[ap:PROGA1]"', text="May I add one test file outside my write list?", now=T0,
            kind="conductor", session=ONE):
    """What oc_steer.run_inbox does around one delivery: admit (📥N), then arrived."""
    n = inbox.admit(session=session, sender=sender, sender_kind=kind, program=program, reply=reply, sid=None,
                    verb="writes", under=None, text=text, now=now, state_dir=tmp_path)
    inbox.arrived(n, message_id=f"msg_{n}", conversation=session, now=now, state_dir=tmp_path)
    return n


def report(tmp_path, now, **kw):
    kw.setdefault("alive", alive)
    plant_heartbeat(inbox.seats().store, at=now)        # a fresh beat at this reading's clock
    return inbox.status(now=now, state=inbox.load(tmp_path), **kw)


# ------------------------------------------------------------------------------------ lifecycle

def test_a_pending_relay_is_held_once_while_starting_and_not_when_nobody_covers(tmp_path):
    missing = inbox.pending_relay("[ap:RECEIPT]", "unlaunched", now=T0, state_dir=tmp_path)
    assert missing["filed"] is False and missing["why"] == "stopped"
    started(tmp_path)
    first = inbox.pending_relay("[ap:RECEIPT]", "Forklift ended STEERED pending. Nobody has launched.",
                                program="[ap:PROG1]", recommends="say no", now=T0 + 1, state_dir=tmp_path)
    assert first["filed"] is True and first["n"] == 1 and first["urgent"] is False
    item = inbox.load(tmp_path)["items"]["1"]
    assert item["state"] == "held" and item["sender_kind"] == "pending-relay" and item["sender"] == "forklift"
    again = inbox.pending_relay("[ap:RECEIPT]", "again", now=T0 + 2, state_dir=tmp_path)
    assert again["filed"] is False and again["why"] == "already"


def test_nobody_registered_reads_stopped(tmp_path):
    out = report(tmp_path, T0)
    assert out["status"] == "stopped" and inbox.EXIT["stopped"] == 5 and inbox.target(state={}) is None


def test_start_seats_the_ladder_seat_on_its_page_and_reads_starting_then_covering(tmp_path):
    launch, calls = launcher_for(ONE)
    plant_heartbeat(inbox.seats().store, at=T0)
    out = inbox.start(PAGE, now=T0, state_dir=tmp_path, launcher=launch, alive=alive)
    assert out["status"] == "starting" and inbox.EXIT["starting"] == 3
    assert calls == [(PAGE, "Inbox-001", "quick-grok47sub-high", "0.3")]
    assert report(tmp_path, T0 + 20 * MIN)["status"] == "starting"
    settled = report(tmp_path, T0 + 31 * MIN)          # past its grace, nothing waits: it covers
    assert settled["status"] == "covering" and "never settled" not in settled["reason"]
    assert inbox.target(state=inbox.load(tmp_path), check_host=False, now=T0 + MIN)["session"] == ONE   # starting
    assert inbox.target(state=inbox.load(tmp_path), check_host=False, now=T0 + 31 * MIN)["session"] == ONE


def test_never_two_and_the_handoff_moves_the_role_to_the_successor(tmp_path):
    started(tmp_path)
    n = message(tmp_path, now=T0 + MIN)
    launch, calls = launcher_for(TWO)
    with pytest.raises(ValueError, match="never two inbox agents"):
        inbox.start(PAGE, now=T0 + 2 * MIN, state_dir=tmp_path, launcher=launch, alive=alive)
    with pytest.raises(ValueError, match="the current inbox agent is"):
        inbox.start(PAGE, successor_of=TWO, now=T0 + 2 * MIN, state_dir=tmp_path, launcher=launch, alive=alive)
    assert calls == []
    out = inbox.start("[ap:INBX02]", successor_of=ONE, now=T0 + 3 * MIN, state_dir=tmp_path, launcher=launch,
                      alive=alive)
    assert out["session"] == TWO and out["title"] == "Inbox-002" and calls[0][1] == "Inbox-002"
    state = inbox.load(tmp_path)
    assert inbox.seats().holder("inbox").session == TWO      # the queue is the role's: the item needs no moving
    assert [i["n"] for i in inbox.open_items(state)] == [n] and state["items"][str(n)]["state"] == "new"
    with pytest.raises(ValueError, match="does not hold the inbox"):
        inbox.stop(ONE, now=T0 + 4 * MIN, state_dir=tmp_path)    # a retired holder cannot stand the role down
    after = inbox.stop(TWO, now=T0 + 4 * MIN, state_dir=tmp_path)
    assert after["status"] == "stopped" and after["session"] is None


def test_an_overdue_inbox_may_be_replaced_and_a_stopped_one_reads_stopped(tmp_path):
    started(tmp_path)
    inbox.beat(ONE, now=T0 + MIN, state_dir=tmp_path)
    assert report(tmp_path, T0 + 2 * MIN, alive=dead)["status"] == "overdue"
    launch, _ = launcher_for(TWO)
    out = inbox.start("[ap:INBX02]", now=T0 + 2 * MIN, state_dir=tmp_path, launcher=launch, alive=dead)
    assert out["session"] == TWO
    inbox.stop(TWO, now=T0 + 3 * MIN, state_dir=tmp_path)
    assert report(tmp_path, T0 + 4 * MIN)["status"] == "stopped"


def test_a_hand_launched_inbox_is_adopted_by_a_handover_and_beat_only_reports(tmp_path):
    out, warning = inbox.beat(ONE, PAGE, now=T0, state_dir=tmp_path)
    assert out["status"] == "stopped" and warning and "standing hand-over inbox --to" in warning
    plant_heartbeat(inbox.seats().store, at=T0)
    inbox.start(PAGE, now=T0, state_dir=tmp_path, launcher=launcher_for(ONE)[0], alive=alive)   # the handover adopts it
    out, warning = inbox.beat(ONE, now=T0 + MIN, state_dir=tmp_path)
    assert warning is None and out["status"] == "starting" and out["session"] == ONE and out["title"] == "Inbox-001"
    assert report(tmp_path, T0 + 6 * 60 * MIN)["status"] == "covering"   # no messages, no timer: still covering
    assert report(tmp_path, T0 + MIN, alive=dead)["status"] == "overdue"
    unknown = report(tmp_path, T0 + MIN, alive=lambda s: (None, "OpenCode unreadable (refused)"))
    # W1-C §5.2 Step 4b (T22/T42a) made an unread host fail closed: health.state is "unknown", which this untouched
    # legacy shim maps to "stopped" (its EXIT table has no "unknown").
    assert unknown["status"] == "stopped" and unknown["alive"] is None and unknown["host"].startswith("OpenCode unreadable")


def test_an_item_without_a_disposition_for_twenty_minutes_reads_overdue(tmp_path):
    covering(tmp_path)
    n = message(tmp_path, now=T0 + MIN)
    assert report(tmp_path, T0 + 20 * MIN)["status"] == "covering"
    late = report(tmp_path, T0 + 22 * MIN)
    assert late["status"] == "overdue" and f"item {n} from Conductor -004 of [ap:PROGA1]" in late["reason"]
    inbox.done(n, "ack: no reply needed", now=T0 + 23 * MIN, state_dir=tmp_path)
    assert report(tmp_path, T0 + 24 * MIN)["status"] == "covering"


def test_a_due_batch_not_out_ten_minutes_after_its_time_reads_overdue(tmp_path):
    covering(tmp_path)
    n = message(tmp_path, now=T0)
    inbox.hold(n, "asks a small grant", now=T0, state_dir=tmp_path)
    assert report(tmp_path, T0 + 24 * MIN)["status"] == "covering"      # due 11:15, not late yet
    late = report(tmp_path, T0 + 26 * MIN)
    assert late["status"] == "overdue" and "has not gone out" in late["reason"]
    inbox.done(n, "no reply needed", now=T0 + 27 * MIN, state_dir=tmp_path)
    assert report(tmp_path, T0 + 28 * MIN)["status"] == "covering"


@pytest.mark.parametrize("model, agent, warned", [
    (None, None, False), ("grok", "quick-grok47sub-high", False), ("kimi", "quick-kimi31-max", False),
    ("kimi31-max", "quick-kimi31-max", False), ("gpt", "quick-sol61-xhigh", False), ("sol61-xhigh", "quick-sol61-xhigh", False),
    ("sol62-xhigh", None, True),
    ("fable", None, True)])
def test_the_model_choice_warns_on_an_unknown_name_and_leaves_the_ladder_to_pick(model, agent, warned):
    chosen, warning = inbox.agent_for(model, None)
    assert chosen == agent and bool(warning) == warned
    if warned:
        assert "the inbox ladder picks" in warning
    assert inbox.agent_for("kimi", "quick-anything") == ("quick-anything", None)


@pytest.mark.parametrize("session", ["ses_2f1aBcD000", "cc-11111111-2222-4333-8444-555555555555"])
def test_the_seat_start_reads_an_opencode_or_claude_id(monkeypatch, session):
    import subprocess
    import oc_receipt

    class Done:
        def __init__(self, out):
            self.stdout, self.stderr, self.returncode = out, "", 0
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        receipt = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", session=session, socket="[ap:INBX01]", agent="quick-grok47sub-high",
            allocation="created", ignited=True))
        return Done(
            f"⚡ QUICK WORKER {session} · quick-grok47sub-high (xai/grok-4.7 · high) · socket [ap:INBX01]\n{receipt}\n"
        )
    monkeypatch.setattr(subprocess, "run", run)
    role = load_roles().role("inbox")
    assert handover.RealStarter().start(role, "[ap:INBX01]", "Inbox-001", "quick-grok47sub-high",
                                        explicit=True) == session
    assert calls[0][:2] == ["bash", str(inbox.OC_SH)] and "MGR_TOOL.inbox" in calls[0]
    assert "Inbox-001" in calls[0] and "0.3" in calls[0] and "--json" in calls[0]


# ------------------------------------------------------------------------------------ items

def test_a_message_is_admitted_tagged_and_logged_only_once_delivered(tmp_path):
    started(tmp_path)
    n = inbox.admit(session=ONE, sender="Seat allocator", sender_kind="allocator", program=None, reply=None, sid=None,
                    verb="writes", under=None, text="stuck: Conductor -190 idle since 05:10", now=T0, state_dir=tmp_path)
    assert inbox.tagged(n, "x") == f"📥{n} · x"
    assert inbox.open_items(inbox.load(tmp_path)) == []                                       # sending: not yet in
    assert [e["event"] for e in inbox.read_log(tmp_path)] == ["start"]
    inbox.arrived(n, message_id="msg_1", conversation=ONE, now=T0 + 1, state_dir=tmp_path)
    assert [i["n"] for i in inbox.open_items(inbox.load(tmp_path))] == [n]
    (entry,) = [e for e in inbox.read_log(tmp_path) if e["event"] == "in"]
    assert entry["sender"] == "Seat allocator" and entry["n"] == n and entry["message_id"] == "msg_1"


def test_the_first_hold_opens_the_tables_fifteen_minute_window_whatever_claude_reads(tmp_path, monkeypatch):
    """Dan's ruling on call 2 ([ap:5SZ1TM]): the batch window is the delivery table's, 15 minutes, always; hold reads
    no posture (the hourly window while Claude ran hot is gone, with its 90-second posture read)."""
    import subprocess
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda argv, *a, **k: pytest.fail("hold read the posture")
                        if "posture" in map(str, argv) else real(argv, *a, **k))
    started(tmp_path)
    a, b = message(tmp_path), message(tmp_path, text="second")
    first = inbox.hold(a, "asks a grant", recommends="yes", now=T0, state_dir=tmp_path)
    assert first["due"] == T0 + 15 * MIN and first["delivery"] == "batch" and not first["urgent"]
    assert inbox.load(tmp_path)["window"]["every"] == 15 * MIN
    second = inbox.hold(b, "another", now=T0 + 5 * MIN, state_dir=tmp_path)
    assert second["due"] == T0 + 15 * MIN                      # it joins the open window
    d = message(tmp_path, text="urgent")
    assert inbox.hold(d, "HALT on a critical program", urgent=True, now=T0 + MIN, state_dir=tmp_path)["due"] == T0 + MIN


def test_a_settled_item_takes_no_second_disposition_and_an_unknown_one_is_named(tmp_path):
    started(tmp_path)
    n = message(tmp_path)
    inbox.done(n, "progress note", now=T0, state_dir=tmp_path)
    with pytest.raises(ValueError, match="already done"):
        inbox.hold(n, "x", now=T0, state_dir=tmp_path)
    with pytest.raises(ValueError, match="no inbox item 99"):
        inbox.done(99, state_dir=tmp_path)
    assert [e["event"] for e in inbox.read_log(tmp_path)] == ["start", "in", "done"]


@pytest.mark.parametrize("reply, expected", [
    ('oc.sh steer "[ap:PROGA1]"', ("[ap:PROGA1]", None)),
    ('oc.sh steer "[ap:PROGA1]" --sid cc-1234abcd', ("[ap:PROGA1]", "cc-1234abcd")),
    (None, (None, None))])
def test_a_reply_goes_to_the_senders_own_route(reply, expected):
    assert inbox.route_of({"reply": reply, "program": None}) == expected


def test_the_inbox_answers_bookkeeping_itself_through_the_senders_route(tmp_path):
    started(tmp_path)
    n = message(tmp_path, sender="worker on [ap:SOCK01]", reply='oc.sh steer "[ap:PROGA1]" --sid cc-1234abcd',
                kind="worker")
    sent = []
    rc = inbox.reply(n, "Your report is recorded; no reply is needed.", now=T0, state_dir=tmp_path,
                     send=lambda argv: (sent.append(argv), (0, "ok"))[1])
    assert rc == 0 and sent[0][:3] == ["[ap:PROGA1]", "--asks", "--record"] and sent[0][-2:] == ["--sid", "cc-1234abcd"]
    assert inbox.load(tmp_path)["items"][str(n)]["state"] == "answered"
    allocator = message(tmp_path, sender="Seat allocator", program=None, reply=None, kind="allocator")
    with pytest.raises(ValueError, match="takes no reply"):
        inbox.reply(allocator, "noted", state_dir=tmp_path, send=lambda argv: pytest.fail("never sent"))


# ------------------------------------------------------------------------------------ the batch and its reply

def held_batch(tmp_path, s=None):
    if s is None:
        started(tmp_path)
    else:
        seated(s)
    a = message(tmp_path, now=T0)
    b = message(tmp_path, sender="Conductor -011 of [ap:PROGB2]", program="[ap:PROGB2]",
                reply='oc.sh steer "[ap:PROGB2]"', text="HALT [ap:HALT01]: auditor vs Conductor", now=T0 + MIN)
    c = message(tmp_path, sender="Seat allocator", program=None, reply=None, kind="allocator",
                text="stuck: seat a successor?", now=T0 + 2 * MIN)
    inbox.hold(a, "asks a small grant: one test file outside its write list", recommends="yes", now=T0 + 3 * MIN,
               state_dir=tmp_path)
    inbox.hold(b, "HALT [ap:HALT01]: the auditor and the Conductor disagree", recommends="the auditor's option",
               now=T0 + 3 * MIN, state_dir=tmp_path)
    inbox.hold(c, "Conductor -190 of [ap:6MU3WV] idle since 05:10 with no handoff: seat a successor?",
               now=T0 + 3 * MIN, state_dir=tmp_path)
    return a, b, c


def test_the_batch_reads_as_one_message_with_the_reply_format(tmp_path):
    a, b, c = held_batch(tmp_path)
    items = inbox.waiting(inbox.load(tmp_path))
    text = inbox.compose_batch("B0007", items, title="Inbox-001", now=T0 + 18 * MIN)
    assert text.splitlines()[0].startswith("📦 Batch B0007 · 3 items · Inbox-001 · ")
    assert f"B0007.1 · Conductor -004 of [ap:PROGA1] → [ap:PROGA1] · 📥{a} " in text and "Recommends: yes" in text
    assert f"B0007.3 · Seat allocator → [ap:ALLOC2] · 📥{c} " not in text      # no route: no arrow on its line
    assert f"B0007.3 · Seat allocator · 📥{c} " in text
    assert "`B0007.N → TARGET: your words`" in text and "`B0007 (hold)`" in text and "I ignore the rest" in text
    assert inbox.compose_batch("B0008", items[:1], title="Inbox-001", now=T0, urgent=True).startswith(
        "⚡ Urgent B0008 · 1 item ·")


def test_an_allocator_item_displays_its_reply_page_without_claiming_a_program(tmp_path):
    started(tmp_path)
    n = message(tmp_path, sender="Seat allocator", program=None, reply='oc.sh steer "[ap:ALLOC2]"',
                kind="allocator")
    inbox.hold(n, "Asks about a wall.", now=T0, state_dir=tmp_path)
    text = inbox.compose_batch("B0007", inbox.waiting(inbox.load(tmp_path)), title="Inbox-001", now=T0)
    assert f"B0007.1 · Seat allocator → [ap:ALLOC2] · 📥{n} " in text


def test_the_reply_guard_takes_only_this_batchs_lines():
    reply = "\n".join([
        "Here is what I decided for Dan's programs:",
        "B0007.1 → [ap:PROGA1]: Yes, take the extra test file: your Brief's write grant covers it.",
        "- **B0007.2** -> [ap:PROGB2] (rules, under [ap:9YT8P2]): Decide it as the auditor recommends.",
        "B0007.3 (noted)",
        "B0006.1 → [ap:PROGA1]: an older batch's line",
        "→ [ap:PROGA1]: no batch id",
        "B0007.9 → [ap:PROGA1]: no such item",
        "B0007.2 → PROGB2: no handle",
        "*assistant message final*",
        "`B0007 → [ap:PROGC3] (Dan rules): Stop after this unit.`",
    ])
    lines, odd = inbox.parse_reply(reply, "B0007", 3)
    assert lines == [
        {"item": 1, "target": "[ap:PROGA1]", "kind": "writes", "under": None,
         "text": "Yes, take the extra test file: your Brief's write grant covers it."},
        {"item": 2, "target": "[ap:PROGB2]", "kind": "rules", "under": "[ap:9YT8P2]",
         "text": "Decide it as the auditor recommends."},
        {"item": 3, "settle": "noted"},
        {"item": None, "target": "[ap:PROGC3]", "kind": "dan", "under": None, "text": "Stop after this unit."}]
    assert odd == ["B0007.9 → [ap:PROGA1]: no such item", "B0007.2 → PROGB2: no handle"]
    assert inbox.parse_reply("B0007 (hold)", "B0007", 3)[0] == [{"item": None, "settle": "hold"}]
    assert inbox.parse_reply("Thanks, noted all of these.", "B0007", 3) == ([], [])


class Reader:
    """The primary's scripted answers to each read: one (verdict, text) per call; none left = still mid-turn."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, conversation, message_id):
        self.calls.append((conversation, message_id))
        return self.answers.pop(0) if self.answers else ("not yet", "its turn on the question is still running")


def answered(text):
    return lambda conversation, message_id: ("answered", text)


class Relays:
    def __init__(self, rc=0):
        self.calls, self.rc = [], rc

    def __call__(self, **kw):
        self.calls.append(kw)
        return self.rc, f"📨 recorded under its Working notes as #prog-steer--expand → [ap:REL{len(self.calls):03d}]"


def run_tick(s, tmp_path, at=T0 + 20 * MIN, *, reader=None, relay=None, steps=8, force=False):
    """One by-hand pass of the role's batch duty, its world faked: the primary's tenure, its reply, the relay."""
    lines = []
    code = inbox.tick(now=at, steps=steps, now_flag=force, out=lines.append,
                      primary=lambda seats: seats.holder("primary"),
                      reader=reader or (lambda conversation, message_id: ("not yet", "")),
                      relay=relay or (lambda **line: (1, "no relay in this test")),
                      log=lambda event, **fields: inbox.log_event(event, state_dir=tmp_path, **fields),
                      publisher=lambda: None)
    return code, "\n".join(lines)


def test_tick_sends_one_batch_when_due_and_fans_out_each_line_under_the_primarys_words(world, tmp_path):
    s, backend = world
    a, b, c = held_batch(tmp_path, s)
    answer = ("B0001.1 → [ap:PROGA1]: Yes, take it.\n"
              "B0001.2 → [ap:PROGB2] (rules, under [ap:9YT8P2]): Decide it as the auditor recommends.\n"
              "B0001.3 (noted)\nI'll tell Dan about the rest myself.")
    relays = Relays()
    code, out = run_tick(s, tmp_path, reader=answered(answer), relay=relays)
    assert code == 0, out
    assert len(backend.sent) == 1 and backend.sent[0]["when"] == "idle"
    assert "📦 Batch B0001 · 3 items · Inbox-001" in backend.sent[0]["message"]
    assert [(r["target"], r["kind"], r["under"], r["number"], r["via"], r["sid"]) for r in relays.calls] == [
        ("[ap:PROGA1]", "writes", None, "341", "Inbox-001", None),
        ("[ap:PROGB2]", "rules", "[ap:9YT8P2]", "341", "Inbox-001", None)]
    items = inbox.load(tmp_path)["items"]
    assert (items[str(a)]["state"], items[str(b)]["state"], items[str(c)]["state"]) == ("relayed", "relayed", "noted")
    assert "📦 B0001 answered: 3 lines" in out
    assert "📦 B0001 settled: 2 sent, 1 noted, 0 failed, 0 still open" in out
    events = [e["event"] for e in inbox.read_log(tmp_path)]
    assert events.count("composed") == 1 and events.count("batched") == 1
    assert events.count("answered") == 1 and events.count("relayed") == 2
    assert inbox.load(tmp_path)["batches"]["B0001"]["state"] == "answered"
    # a later pass finds nothing to do: no line is relayed twice
    code, out = run_tick(s, tmp_path, T0 + 21 * MIN, relay=relays)
    assert code == 0 and "Nothing waits or is due" in out
    assert len(relays.calls) == 2


def test_a_worker_asker_gets_the_answer_in_its_own_session(world, tmp_path):
    s, _ = world
    seated(s)
    n = message(tmp_path, sender="worker on [ap:SOCK01]", reply='oc.sh steer "[ap:PROGA1]" --sid cc-1234abcd',
                kind="worker")
    inbox.hold(n, "asks which spec governs", now=T0, state_dir=tmp_path)
    relays = Relays()
    assert run_tick(s, tmp_path, reader=answered("B0001.1 → [ap:PROGA1]: The locked spec, rev 3."),
                    relay=relays)[0] == 0
    assert relays.calls[0]["sid"] == "cc-1234abcd"


def test_a_failed_relay_leaves_its_error_in_both_views_of_the_log(world, tmp_path):
    s, _ = world
    _, _, n = held_batch(tmp_path, s)
    error = "[ap:ALLOC1]: no `sessions` registry rows in the root note — give --sid"
    code, out = run_tick(s, tmp_path, reader=answered("B0001.3 → [ap:ALLOC1]: Leave the queue as it stands."),
                         relay=lambda **_: (1, f"{'x' * 2000}\n{error}\n"))
    assert code == 0 and "1 failed" in out
    events = inbox.read_log(tmp_path)
    failure, = (e for e in events if e["event"] == "relayed")
    assert (failure["item"], failure["rc"], failure["sid"]) == (n, 1, None)
    assert len(failure["output"]) <= 1500 and failure["output"].endswith(error)
    assert f"FAILED (exit 1) · {error}" in inbox.render_log(events)
    assert "output" not in {k for e in events if e["event"] == "answered" for k in e}
    assert inbox.load(tmp_path)["items"][str(n)]["state"] == "held"      # nothing is lost: it rides the next batch


def test_an_unanswered_item_rides_the_next_batch_with_its_count(world, tmp_path):
    s, _ = world
    a, b, c = held_batch(tmp_path, s)
    relays = Relays()
    code, out = run_tick(s, tmp_path, reader=answered("B0001.1 → [ap:PROGA1]: Yes."), relay=relays)
    assert code == 0 and "2 still open" in out
    state = inbox.load(tmp_path)
    assert [i["n"] for i in inbox.waiting(state)] == [b, c] and state["items"][str(b)]["asked"] == 1
    assert "asked 1× before" in inbox.compose_batch("B0002", inbox.waiting(state), title="Inbox-001", now=T0)


def test_a_reply_with_no_line_for_the_batch_is_asked_about_once_never_guessed(world, tmp_path):
    s, backend = world
    a, b, c = held_batch(tmp_path, s)
    reader = Reader(("answered", "Thanks; I'll look at these with Dan."), ("answered", "B0001 (hold)"))
    relays = Relays()
    code, out = run_tick(s, tmp_path, reader=reader, relay=relays)
    assert code == 0 and relays.calls == []
    assert len(backend.sent) == 2 and "📥 B0001: your reply had no answer line for it" in backend.sent[1]["message"]
    assert "no answer line; asked once" in out
    assert [i["n"] for i in inbox.waiting(inbox.load(tmp_path))] == [a, b, c]
    assert all(i.get("asked", 0) == 0 for i in inbox.waiting(inbox.load(tmp_path)))    # held, not unanswered


def test_two_replies_with_no_line_leave_the_items_for_the_next_batch(world, tmp_path):
    s, backend = world
    a, b, c = held_batch(tmp_path, s)
    reader = Reader(("answered", "Noted."), ("answered", "Still thinking."))
    code, out = run_tick(s, tmp_path, reader=reader, relay=Relays())
    assert code == 0 and "asked once, still no answer line" in out and len(backend.sent) == 2
    state = inbox.load(tmp_path)
    assert state["batches"]["B0001"]["state"] == "unanswered" and len(inbox.waiting(state)) == 3
    assert all(i.get("asked") == 1 for i in inbox.waiting(state))


def test_a_primary_still_mid_turn_keeps_the_items_and_a_quiet_tick_sends_nothing(world, tmp_path, monkeypatch):
    s, backend = world
    held_batch(tmp_path, s)
    backend.busy.add(PRIMARY)                          # the primary is mid-turn: an idle send is refused
    code, out = run_tick(s, tmp_path, steps=2)
    assert code == 0 and "B0001 waits: busy: its own turn is open" in out
    state = inbox.load(tmp_path)
    assert state["batches"]["B0001"]["state"] == "composed" and state["batches"]["B0001"]["items"] == [1, 2, 3]
    backend.busy.discard(PRIMARY)
    code, out = run_tick(s, tmp_path, T0 + 21 * MIN)
    assert "B0001 sent to Manager-Session-341 (delivered)" in out
    quiet, _ = use_seats(monkeypatch)                  # a role with nothing waiting
    assert run_tick(quiet, tmp_path / "quiet", T0 + 21 * MIN) == (0, "Nothing waits or is due: no batch step to take.")


def test_no_reply_yet_is_read_again_on_a_later_tick(world, tmp_path):
    s, _ = world
    held_batch(tmp_path, s)
    code, out = run_tick(s, tmp_path)
    assert code == 0 and "B0001 sent" in out
    assert inbox.load(tmp_path)["batches"]["B0001"]["state"] == "sent"
    relays = Relays()
    code, out = run_tick(s, tmp_path, T0 + 21 * MIN, reader=answered(
        "B0001.1 → [ap:PROGA1]: Yes.\nB0001.2 (noted)\nB0001.3 (noted)"), relay=relays)
    assert code == 0 and "B0001 settled" in out
    assert len(relays.calls) == 1 and inbox.waiting(inbox.load(tmp_path)) == []


def test_an_urgent_item_goes_at_once_as_urgent(world, tmp_path):
    s, backend = world
    seated(s)
    n = message(tmp_path, text="HALT on a critical program")
    inbox.hold(n, "HALT [ap:HALT02] on critical unified archiving", urgent=True, now=T0, state_dir=tmp_path)
    relays = Relays()
    assert run_tick(s, tmp_path, T0, reader=answered("B0001.1 → [ap:PROGA1] (Dan rules): Hold until morning."),
                    relay=relays)[0] == 0
    assert backend.sent[0]["when"] == "now" and "⚡ Urgent B0001" in backend.sent[0]["message"]
    assert relays.calls[0]["kind"] == "dan"


def test_the_log_reads_as_the_inbox_history(world, tmp_path):
    s, _ = world
    a, b, c = held_batch(tmp_path, s)
    run_tick(s, tmp_path, reader=answered("B0001.1 → [ap:PROGA1]: Yes.\nB0001.2 (noted)\nB0001.3 (noted)"))
    text = inbox.render_log(inbox.read_log(tmp_path))
    assert text.startswith("## ") and f"📥{a} in · Conductor -004 of [ap:PROGA1]" in text
    assert f"⏸ {a} held for the next batch" in text and "📦 B0001 → Manager-Session-341" in text
    assert "💬 B0001 answered by the primary · 3 line(s)" in text and "➜ B0001 → [ap:PROGA1] · writes · Yes." in text
    assert f"✓ {b} noted by the primary (B0001)" in text


def test_the_command_prints_status_and_exits_with_its_code(world, tmp_path, capsys):
    assert inbox.main(["status", "--no-host"]) == 5
    started(tmp_path, now=T0 - 31 * MIN)
    capsys.readouterr()
    plant_heartbeat(inbox.seats().store, at=time.time())
    assert inbox.main(["status", "--json", "--no-host"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["session"] == ONE and shown["page"] == PAGE and shown["title"] == "Inbox-001"
    assert inbox.main(["queue"]) == 0 and "No open items." in capsys.readouterr().out


@pytest.mark.parametrize("flags,selected", [
    ([], "quick-glm53sub-max"),
    (["--model", "gpt"], "quick-sol61-xhigh"),
    (["--model", "gpt", "--agent", "quick-kimi31-max"], "quick-kimi31-max"),
    (["--model", "mystery"], "quick-glm53sub-max"),
])
def test_start_cli_selects_unless_an_override_is_given(world, monkeypatch, capsys, flags, selected):
    import oc_seat_posture as posture

    def bands():
        assert not flags or "mystery" in flags, "an explicit override must not read the standing ladder"
        return {"grok": "hot", "glm": "cold"}, "14:19 UTC", None

    monkeypatch.delenv("OC_SEAT_POSTURE", raising=False)
    monkeypatch.setattr(posture, "read_bands", bands)
    monkeypatch.setattr(posture, "read_ladders", lambda: ({"inbox_agent": {
        "preferred": ["grok47sub-high"], "acceptable": ["glm53sub-max"]}}, posture.LADDERS_PAGE))
    starts = []

    def start(_self, _role, page, title, seat, *, explicit):
        starts.append((page, title, seat, explicit))
        assert seat == selected
        # a named seat or model keeps the underlying quick seat's posture warning; an unknown model is no pick:
        # the ladder chooses, so its check runs
        assert explicit == (bool(flags) and "mystery" not in flags)
        return ONE
    monkeypatch.setattr(handover.RealStarter, "start", start)
    assert inbox.main(["start", "--page", PAGE, *flags]) == 0
    out, err = capsys.readouterr()
    assert starts and starts[0][2] == selected
    assert ("grok47sub-high (grok hot)" in out) == (not flags or "mystery" in flags)
    assert ("not grok, kimi or gpt" in err) == ("mystery" in flags)


def test_a_successor_inherits_the_roles_outstanding_batch(world, tmp_path):
    s, _ = world
    seated(s)
    n = message(tmp_path)
    inbox.hold(n, "ask the Manager", state_dir=tmp_path, now=T0 + MIN)
    run_tick(s, tmp_path, T0 + 16 * MIN)                    # the window (T0+16) is due
    assert inbox.load(tmp_path)["batches"]["B0001"]["state"] == "sent"
    launch, _ = launcher_for(TWO)
    out = inbox.start("[ap:INBX02]", successor_of=ONE, now=T0 + 17 * MIN, state_dir=tmp_path,
                      launcher=launch, alive=alive)
    assert out["session"] == TWO
    state = inbox.load(tmp_path)
    assert not inbox.waiting(state)                        # a sent batch is out with the primary: never sent again
    relays = Relays()
    code, said = run_tick(s, tmp_path, T0 + 18 * MIN,
                          reader=answered("B0001.1 → [ap:PROGA1]: Yes."), relay=relays)
    assert code == 0 and "B0001 settled: 1 sent, 0 noted, 0 failed, 0 still open" in said
    assert len(relays.calls) == 1                          # the successor settled its predecessor's batch


def test_the_registered_session_is_known_as_itself(tmp_path):
    started(tmp_path)
    found = inbox.registered(ONE, inbox.load(tmp_path))
    assert found == {"session": ONE, "title": "Inbox-001", "page": PAGE, "current": True, "stopped": False}
    assert inbox.registered("ses_someone_else", inbox.load(tmp_path)) is None and inbox.registered(None) is None
    inbox.stop(ONE, now=T0, state_dir=tmp_path)
    assert inbox.registered(ONE, inbox.load(tmp_path))["stopped"] is True     # a stood-down inbox may not rule


def test_the_inbox_rules_a_halt_the_bar_clearly_answers_under_dans_permission_and_logs_it(tmp_path, monkeypatch, capsys):
    started(tmp_path)
    n = message(tmp_path, text="HALT [ap:HALT03]: may I reproduce the failure before choosing a fix?")
    sent = []

    def send(argv):
        sent.append(argv)
        return 0, "📨 recorded under 📁 Working notes of [ap:PROGA1] → [ap:RUL001]"
    ruling = "Under Dan's standing permission to decide halts: yes, reproduce it, as far as it takes."
    assert inbox.reply(n, ruling, rules=True, now=T0, state_dir=tmp_path, send=send) == 0
    assert sent[0][:5] == ["[ap:PROGA1]", "--rules", "--under", "[ap:9YT8P2]", "--record"]
    assert inbox.load(tmp_path)["items"][str(n)]["state"] == "ruled" and inbox.waiting(inbox.load(tmp_path)) == []
    last = inbox.read_log(tmp_path)[-1]
    assert (last["event"], last["n"], last["under"], last["record"], last["to"]) == (
        "ruled", n, "[ap:9YT8P2]", "[ap:RUL001]", "[ap:PROGA1]")
    assert f"⚖️ {n} ruled by the inbox, under [ap:9YT8P2] → [ap:PROGA1] · Under Dan's" in inbox.render_log([last])
    m = message(tmp_path, text="HALT [ap:HALT04]: may I widen my own route?")
    assert inbox.reply(m, "x", rules=True, state_dir=tmp_path, send=lambda argv: (1, "REFUSED: …")) == 1
    assert inbox.load(tmp_path)["items"][str(m)]["state"] == "new"          # a refused ruling settles nothing
    monkeypatch.setattr(inbox, "STATE_DIR", tmp_path)
    monkeypatch.setattr(inbox, "steer", send)
    assert inbox.main(["rule", str(m), "--text", "Yes: your route is yours to widen."]) == 0
    assert sent[-1][:4] == ["[ap:PROGA1]", "--rules", "--under", "[ap:9YT8P2]"]
    assert f"📥{m} ruled by the inbox." in capsys.readouterr().out
    allocator = message(tmp_path, sender="Seat allocator", program=None, reply=None, kind="allocator")
    with pytest.raises(ValueError, match="takes no ruling"):
        inbox.reply(allocator, "x", rules=True, state_dir=tmp_path, send=lambda argv: pytest.fail("never sent"))


# ------------------------------------------------------------------------------------ the hourly check-in's findings

def test_a_check_in_finding_is_held_once_per_key_and_its_successor_inherits_what_was_reported(capsys):
    import oc_inbox_agent as ia
    ia.start("[ap:INBX01]", launcher=lambda *a: "ses_a", check_host=False, now=1000)
    key = "[ap:PROG01] -003 stuck since 09:50"
    first = ia.finding(key, "Conductor -003 ended with no Result", program="[ap:PROG01]", now=1100)
    assert first["held"] and not first["urgent"] and first["due"] == 1100 + 15 * 60
    item = ia.load()["items"][str(first["n"])]
    assert (item["state"], item["sender"], item["sender_kind"], item["program"]) == (
        "held", "Inbox-001 check-in", "checkin", "[ap:PROG01]")
    assert not ia.finding(key, "the same, an hour later", now=1200)["held"]
    assert ia.finding("[ap:PROG02] on hold", "Dan's hold", known=True, now=1200)["known"]
    assert not ia.finding("[ap:PROG02] on hold", "still on hold", now=1300)["held"]
    ia.start("[ap:INBX02]", successor_of="ses_a", launcher=lambda *a: "ses_b", check_host=False, now=1400)
    assert not ia.finding(key, "the successor sees it too", now=1500)["held"]
    reminder = ia.finding(key, "still stuck after two wakes", again=True, now=1600)
    assert reminder["held"] and reminder["reminder"]
    assert ia.load()["items"][str(reminder["n"])]["summary"].startswith("Reminder (first reported 00:18 UTC)")
    events = [e["event"] for e in ia.read_log()]
    assert events.count("in") == 2 and events.count("held") == 2 and events.count("known") == 1
    text = ia.compose_batch("B0001", ia.waiting(ia.load()), title="Inbox-002", now=1700)
    assert "B0001.1 · Inbox-001 check-in → [ap:PROG01] · 📥1" in text
    assert ia.main(["finding", "[ap:PROG02] on hold", "--text", "x"]) == 0
    assert "Already known since 00:20 UTC: not held again" in capsys.readouterr().out
    state = ia.load()
    ia.prune(state, 1700 + ia.KEEP_DAYS * 86400 + 1)
    assert state["findings"] == {}


# ------------------------------------------------------------------------------------ the words, from a file (Desk-018)

DOLLARS = "Unit 3's reviewer spent $0.19; a second costs $4.3 an hour, $130 a month, over Dan's $100 (`oc.sh usage`)."
ADVICE = "Wait: it's $0.19 now; ask Dan before $100."


def written(folder: Path, name: str, words: str) -> str:
    """A file as the taught form writes it, with a quoted heredoc: the shell expands nothing in it."""
    folder.mkdir(exist_ok=True)
    path = folder / name
    subprocess.run(["bash", "-c", f"cat > {shlex.quote(str(path))} <<'EOF'\n{words}\nEOF\n"], check=True)
    return str(path)


def test_hold_finding_and_reply_take_their_words_from_a_file_and_every_dollar_survives(world, tmp_path, monkeypatch):
    s, _ = world
    seated(s)
    monkeypatch.setattr(inbox, "STATE_DIR", tmp_path)
    words = tmp_path / "words"
    n = message(tmp_path)
    assert inbox.main(["hold", str(n), "--text-file", written(words, "text.md", DOLLARS),
                       "--recommends-file", written(words, "advice.md", ADVICE)]) == 0
    item = inbox.load(tmp_path)["items"][str(n)]
    assert (item["state"], item["summary"], item["recommends"]) == ("held", DOLLARS, ADVICE)
    assert inbox.main(["finding", "claude spend", "--program", "[ap:PROGA1]",
                       "--text-file", written(words, "finding.md", DOLLARS),
                       "--recommends-file", written(words, "act.md", ADVICE)]) == 0
    found = inbox.load(tmp_path)["items"][str(inbox.load(tmp_path)["findings"]["claude spend"]["n"])]
    assert (found["sender_kind"], found["summary"], found["recommends"]) == ("checkin", DOLLARS, ADVICE)
    batch = inbox.compose_batch("B0001", inbox.waiting(inbox.load(tmp_path)), title="Inbox-001", now=T0 + MIN)
    assert batch.count(f"{DOLLARS} Recommends: {ADVICE}\n") == 2                 # one line per item, each dollar kept
    # the words as before, where nothing in them expands
    m = message(tmp_path, now=T0 + MIN)
    assert inbox.main(["hold", str(m), "--text", "May it add one test file?", "--recommends", "yes"]) == 0
    assert (inbox.load(tmp_path)["items"][str(m)]["summary"], inbox.load(tmp_path)["items"][str(m)]["recommends"]) == (
        "May it add one test file?", "yes")
    assert inbox.main(["finding", "[ap:PROGA1] -004 stuck", "--text", "stuck since 13:50",
                       "--recommends", "resume"]) == 0
    late = inbox.load(tmp_path)["items"][str(inbox.load(tmp_path)["findings"]["[ap:PROGA1] -004 stuck"]["n"])]
    assert (late["summary"], late["recommends"]) == ("stuck since 13:50", "resume")
    # reply (and rule) read their --file through the same reader, exactly as before
    sent = []

    def send(argv):
        sent.append(Path(argv[argv.index("--file") + 1]).read_text(encoding="utf-8"))
        return 0, "📨 recorded"
    monkeypatch.setattr(inbox, "steer", send)
    r = message(tmp_path, now=T0 + 2 * MIN)
    assert inbox.main(["reply", str(r), "--file", written(words, "reply.md", DOLLARS)]) == 0
    assert sent == [DOLLARS + "\n"]


# ------------------------------------------------------------------------------------ the engine's watches, and a ring

COND, COND2 = "ses_cond000000000000000001", "ses_cond000000000000000002"
RULE = "-" * 96


def stop_output(sid, final, pin=None):
    return (f"✅ {sid} idle · conductor · 3 turn(s) · outcome succeeded\n{RULE}\n{final}\n"
            + (f"📌 {pin}\n" if pin else ""))


def facts(**kw):
    base = {"kind": "quick", "state": None, "result": None, "question": None, "landed": None, "card": None, "why": []}
    return {**base, **kw}


def keeper_up(*, at=None):
    """The engine's keeper's last pass: one heartbeat row, as a live pass writes it (health.keeper reads it)."""
    import os
    import time
    now = time.time() if at is None else at
    with inbox.seats().store.write("engine") as tx:
        tx.execute("INSERT INTO engine_heartbeat(id, pass, started_at, ended_at, pid) VALUES (1, 1, ?, ?, ?) "
                   "ON CONFLICT(id) DO UPDATE SET started_at=excluded.started_at, ended_at=excluded.ended_at",
                   (now, now, os.getpid()))


def watched(tmp_path, sid=COND, program="[ap:PROGQ1]"):
    return inbox.watch(sid, program=program, conductor=True, by="oc.sh quick", now=T0 + MIN, state_dir=tmp_path,
                       alive=alive)


def meta_facts(watch, *, roots=None, sockets=None, cards=None, cards_=None, sessions=()):
    """The facts a turn end is decided on, as the keeper's watches read them from Meta's views (spec VXED27 §19, R7),
    over in-memory records: program roots, sockets, 📇 cards and the sessions the backends list."""
    from engine.meta import Meta
    from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
    from engine.store import Store
    from engine.switchboard import watches as sb
    records = MemoryRecords()
    records.roots.update(roots or {})
    records.sockets.update(sockets or {})
    records.cards.update(cards or {})
    claude = MemoryClaude([s for s in sessions if s["id"].startswith("cc-")])
    opencode = MemoryOpenCode([s for s in sessions if not s["id"].startswith("cc-")])
    meta = Meta(Store.memory(), None, feeds={"claude": claude, "opencode": opencode, "journal": MemoryJournal(),
                                             "records": records})
    return sb.Watches(meta.store, meta=meta)._facts(watch)


def ring_stop(tmp_path, *, kind="result", cause="manager", facts_=None, reasons=(), code=0, output=None,
              now=T0 + 2 * MIN, handle=COND, records=None):
    """One ring as the keeper's Switchboard step makes it: `ring` (the facts it decided on, from Meta's views, and its
    class), then the watch row marked as that step's `_classify` marks it (engine.switchboard.watches.update: rang,
    rang_at, rings, last_item and the ring's own kind)."""
    from engine.switchboard import watches as sb
    watch = inbox.load(tmp_path)["watches"][handle]
    output = stop_output(watch.get("target") or handle, "HALT: which schema?" if kind == "halt" else "Done.") \
        if output is None else output
    from engine.seats import health as seat_health
    cur = seat_health.keeper(inbox.seats().store)
    if cur is None or now - cur["at"] > seat_health.STALE_AFTER:
        plant_heartbeat(inbox.seats().store, at=now)   # never clobber a fresher wall-clock beat a test planted
    got = inbox.ring(watch, {"kind": kind, "cause": cause,
                             "facts": facts_ if facts_ is not None else meta_facts(watch, **(records or {})),
                             "reasons": list(reasons)},
                     now=now, state_dir=tmp_path,
                     words=lambda target: (code, output))
    sb.update(inbox.seats().store, watch["id"], state="rang", rang_at=now, rings=int(watch.get("rings") or 0) + 1,
              last_item=got["n"], kind=kind)
    return got


def test_a_quick_finish_is_one_held_item_finished_result_ready_and_no_model_wake(tmp_path, world):
    s, backend = world
    seated(s, at=T0 - 31 * MIN)                     # the inbox covers: past its grace, nothing waiting
    assert watched(tmp_path)["registered"]
    got = ring_stop(tmp_path, output=stop_output(COND, "Done: Result in [ap:RESQ01].",
                                                 "result [ap:RESQ01] · quick_state done · program [ap:PROGQ1]"),
                    facts_=quick_finish(note="## Result\nFor the human → [ap:HUMAN1]\nPushed commit a012bc3."))
    state = inbox.load(tmp_path)
    (item,) = [i for i in state["items"].values()]
    assert got == {"n": item["n"], "to": "inbox", "summary": item["summary"], "delivery": "batch"}   # the queue
    assert backend.sent == []                       # a held finish wakes no model: the keeper sends the batch
    assert (item["state"], item["sender_kind"], item["summary"]) == (
        "held", "doorbell", "[ap:PROGQ1] finished, Result ready: [ap:RESQ01] · For the human → [ap:HUMAN1]")
    assert "📌" not in item["text"] and "Its last words:\nDone: Result in [ap:RESQ01]." in item["text"]
    assert state["watches"][COND]["state"] == "rang" and state["watches"][COND]["last_item"] == item["n"]
    text = inbox.compose_batch("B0001", inbox.waiting(state), title="Inbox-001", now=T0 + 5 * MIN)
    assert "B0001.1 · doorbell → [ap:PROGQ1] · 📥1" in text and item["summary"] in text
    assert "`(noted)` if no reply is needed; a reply wakes the Conductor." in text.splitlines()[2]


@pytest.mark.parametrize("backend", ["opencode", "opencode legacy watch", "claude"])
def test_the_watched_seat_batch_names_its_socket_and_human_page_and_keeps_complete_sentences(
        tmp_path, monkeypatch, backend):
    import oc_claude
    import oc_client

    sid = ("cc-11111111-2222-3333-4444-555555555555" if backend == "claude"
           else "ses_dfbbdf819ffeknkpb5PdcHntFe")
    calls = []

    def state(method, **params):
        calls.append(params["execution_id"])
        assert method == "state" and params["execution_id"] == sid
        return {"role": "worker", "socket": "ap:ygeegv"}

    def session(path, **_):
        calls.append(path)
        assert path == f"/api/session/{sid}"
        return {"id": sid, "metadata": {"kind": "seat", "socket": "[ap:YGEEGV]"}}

    if backend == "claude":
        from types import SimpleNamespace

        monkeypatch.setattr(oc_claude, "connect", lambda **_: SimpleNamespace(call=state))
        monkeypatch.setattr(oc_claude, "exact_id", lambda handle, host: handle)
    else:
        monkeypatch.setattr(oc_client, "oc_get", session)

    note = ("## Task\nUse `For the human → [ap:DECOY1]`.\n\n## Result\nFor the human → [ap:DECOY2]\n"
            "## Continuation\nUpdated work.\n## Result\n```yaml\nFor the human → [ap:DECOY3]\n```\n\n"
            "For the human → [ap:NMBB1W]\nThe check passed.")
    seat = ({"id": sid, "socket": "[ap:YGEEGV]", "created": T0} if backend == "claude" else
            {"id": sid, "metadata": {"kind": "seat", "socket": "[ap:YGEEGV]"}, "time": {"created": T0 * 1000}})
    records = {"sockets": {"[ap:YGEEGV]": {"name": "[ap:YGEEGV] seat", "note": note}}, "sessions": [seat]}
    covering(tmp_path)
    registered = inbox.watch(sid, now=T0 + MIN, state_dir=tmp_path, alive=alive)
    assert registered["watch"]["socket"] == "[ap:YGEEGV]"
    if backend == "opencode legacy watch":     # saved before sockets were kept: the seat's own record is read once more
        from engine.switchboard import watches as sb

        sb.update(inbox.seats().store, registered["watch"]["id"], socket=None)
    final = ("OpenCode **2.3.2 passes `--check`**. Both alarms came from stale source patterns.")
    ring_stop(tmp_path, kind="stalled", cause="dan", handle=sid, records=records,
              output=stop_output(sid, final + " The rest of the message belongs in the source record and is not "
                                                       "repeated here at all."))
    assert len(calls) == 1          # the seat's own record is read once, at its registration; a legacy watch's socket
    #                                 comes from Meta's session (spec VXED27 §19), never a second read
    batch = inbox.compose_batch("B0080", inbox.waiting(inbox.load(tmp_path)), title="Inbox-001", now=T0)
    assert batch.splitlines()[2].split(" · ", 3)[3] == (
        f"{sid} (socket [ap:YGEEGV]) stopped without a next step after Dan's ruling · For the human → [ap:NMBB1W]; "
        f"last words: {final} …")


@pytest.mark.parametrize("note", [
    None,
    "## Task\nFor the human → [ap:DECOY1]\n## Result\nNo human page.\n## Example\nFor the human → [ap:DECOY2]",
    # a later Continuation means the work resumed: its Result is no longer the current one (oc_socket_wait.landed)
    "## Result\nFor the human → [ap:DECOY1]\n## Continuation\nWork resumed.",
])
def test_the_socket_stays_in_the_notice_without_an_available_current_human_pointer(note):
    watch = {"target": COND, "socket": "[ap:SOCK01]"}
    found = meta_facts(watch, sockets={} if note is None else {"[ap:SOCK01]": {"name": "[ap:SOCK01] s", "note": note}})
    stop = inbox.ring_facts(watch, 0, stop_output(COND, "Done."), facts_reader=lambda *_a, **_k: found, kind="stalled")
    assert stop["summary"] == (f"{COND} (socket [ap:SOCK01]) stopped without a next step after an input of unknown "
                               "cause; last words: Done.")


@pytest.mark.parametrize("text,budget,leading_cut,expected", [
    ("One sentence. Two!", 18, False, "One sentence. Two!"),
    ("One sentence. Two!", 16, False, "One sentence. …"),
    ("One sentence. The", 40, False, "One sentence. …"),
    ("One long sentence.", 14, False, "…"),
    ("Use e.g. OpenCode 2.3.2. The rest follows.", 26, False, "Use e.g. OpenCode 2.3.2. …"),
    ("**It passed!** More words.", 16, False, "**It passed!** …"),
    ("The tool printed `Wait. Keep going`. Done.", 38, False, "The tool printed `Wait. Keep going`. …"),
    ("middle of its first sentence. Kept.", 10, True, "… Kept."),
    ("", 160, False, ""),
])
def test_last_words_fit_only_whole_sentences(text, budget, leading_cut, expected):
    excerpt = inbox._sentence_excerpt(text, budget, leading_cut=leading_cut)
    assert excerpt == expected
    assert len(excerpt) <= budget


def test_a_finish_hint_is_not_given_to_an_ordinary_program_message_with_the_same_summary():
    finish = {"n": 1, "at": T0, "summary": "[ap:PROGQ1] finished, Result ready: [ap:RESQ01]", "clean_finish": True}
    text = inbox.compose_batch("B0001", [{**finish, "sender_kind": "doorbell"},
                                         {**finish, "n": 2, "sender_kind": "conductor"}], title="Inbox-001", now=T0)
    assert "a reply wakes the Conductor" in text.splitlines()[2]
    assert "a reply wakes the Conductor" not in text.splitlines()[3]


def test_finish_annotations_do_not_make_a_batch_too_long_to_send(monkeypatch):
    import oc_steer

    finish = {"n": 1, "at": T0, "sender_kind": "doorbell", "summary": "[ap:PROGQ1] finished, Result ready: [ap:RESQ01]"}
    base = inbox.compose_batch("B0001", [finish], title="Inbox-001", now=T0)
    monkeypatch.setattr(oc_steer, "INBOX_CAP", len(base))
    with_details = {**finish, "clean_finish": True, "stop_detail": " · Last words: The program remains closed."}
    assert inbox.compose_batch("B0001", [with_details], title="Inbox-001", now=T0) == base


def quick_finish(*, result="[ap:RESQ01]", note="## Result\nPushed commit a012bc3.", owed=(), since=None):
    root = f'```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: done\n  result: "{result}"\n```\n'
    card = {"result": {"at": T0, "state": "done", "text": "Pushed commit a012bc3."}, "owed": {"items": list(owed)}}
    return meta_facts({"conductor": True, "program": "[ap:PROGQ1]", "opened_at": since},
                      roots={"[ap:PROGQ1]": {"name": "[ap:PROGQ1] Demo", "note": root, "registry": []}},
                      sockets={result: {"name": f"{result} Result", "note": note}}, cards={"[ap:PROGQ1]": card})


def test_a_full_finish_reads_its_card_and_is_held_while_the_keeper_keeps_watching(tmp_path):
    covering(tmp_path)
    inbox.watch("[ap:PROGF1]", now=T0 + MIN, state_dir=tmp_path, alive=alive,
                describe=lambda h: {"target": COND, "program": "[ap:PROGF1]", "conductor": True, "why": None})
    card = {"result": {"at": T0, "state": "done", "text": "FINAL landed. For the human → [ap:HUMAN1]"}}
    got = ring_stop(tmp_path, kind="result", handle="PROGF1", output=stop_output(COND, "FINAL landed; sealed."),
                    facts_=meta_facts({"conductor": True, "program": "[ap:PROGF1]"},
                                      roots={"[ap:PROGF1]": {"name": "[ap:PROGF1] Full", "note": "A full program.",
                                                             "registry": []}}, cards={"[ap:PROGF1]": card}))
    (item,) = inbox.load(tmp_path)["items"].values()
    assert got["to"] == "inbox" and item["state"] == "held"
    assert item["summary"] == "[ap:PROGF1] finished, Result ready (card: FINAL landed.) · For the human → [ap:HUMAN1]"
    (w,) = inbox.watch_report()["watches"]                    # live: the keeper looks at it again next pass
    assert (w["key"], w["state"], w["last_item"]) == ("PROGF1", "rang", got["n"])


def test_a_stuck_stop_is_held_with_the_scripts_facts(tmp_path):
    covering(tmp_path)
    watched(tmp_path)
    ring_stop(tmp_path, kind="stalled", cause="manager", facts_=facts(state="running"),
              output=stop_output(COND, "Waiting for the worker; ending my turn."))
    (item,) = inbox.load(tmp_path)["items"].values()
    assert item["summary"].startswith("[ap:PROGQ1]'s Conductor ses_cond000000000000000001 stopped without a next step "
                                      "after a Manager's steer (quick_state running, no result); last words: Waiting "
                                      "for the worker")
    assert "- wait: exit 0" in item["text"] and "- quick_state running, no result" in item["text"]


def test_a_successor_keeps_the_roles_watches(tmp_path):
    covering(tmp_path)
    watched(tmp_path)
    launch, _ = launcher_for(TWO)
    inbox.start("[ap:INBX02]", successor_of=ONE, now=T0 + 3 * MIN, state_dir=tmp_path, launcher=launch, alive=alive)
    keeper_up()
    assert inbox.watching(COND)["key"] == COND                       # the watches are the role's: they stay
    report = inbox.watch_report()
    assert (report["keeper"]["live"], [w["key"] for w in report["watches"]]) == (True, [COND])


def test_one_watch_per_program(tmp_path):
    covering(tmp_path)
    first = watched(tmp_path)
    again = watched(tmp_path)
    by_root = inbox.watch("[ap:PROGQ1]", now=T0 + MIN, state_dir=tmp_path, alive=alive,
                          describe=lambda h: {"target": COND, "program": "[ap:PROGQ1]", "conductor": True, "why": None})
    assert first["registered"] and not first["already"] and again["already"] and by_root["already"]
    assert list(inbox.load(tmp_path)["watches"]) == [COND]


def test_a_halt_nudges_the_inbox_and_a_newer_ring_supersedes_the_older_held_stop(tmp_path, world):
    s, backend = world
    seated(s)
    watched(tmp_path)
    # each ring reads the Manager on duty at its own clock (a fake one here), never the real one: at the real clock
    # the window this stop opens would be long due, the inbox would read overdue and the next ring go to the primary
    ring_stop(tmp_path, kind="halt", facts_=facts(state="halted", question="May I widen the test list?"),
              output=stop_output(COND, "Halted: may I widen the test list?"), now=T0 + 2 * MIN)
    state = inbox.load(tmp_path)
    assert state["items"]["1"]["state"] == "held" and state["items"]["1"]["summary"].endswith(
        "halted: May I widen the test list?")
    (nudge,) = backend.sent                       # the halt bar is the inbox model's to apply: one nudge, no batch
    assert nudge["session"] == ONE and "📥1 is a HALT" in nudge["message"] and "apply the halt bar" in nudge["message"]
    assert '`oc.sh inbox_agent rule 1 --file F`' in nudge["message"]              # its ruling, ready to run
    # the program moves on and its next stop rings: the older held stop is superseded, never batched
    got = ring_stop(tmp_path, kind="result", facts_=facts(state="done", result="[ap:RESQ02]", landed="Result"),
                    output=stop_output(COND, "Done after the answer."), now=T0 + 3 * MIN)
    assert got["to"] == "inbox" and len(backend.sent) == 1                       # the inbox's batch, still
    state = inbox.load(tmp_path)
    assert got["n"] == 2 and state["items"]["1"]["state"] == "done" and "superseded by" in state["items"]["1"]["note"]
    assert len(state["items"]) == 2 and state["items"]["2"]["summary"].endswith("Result ready: [ap:RESQ02]")
    assert state["watches"][COND]["state"] == "rang" and state["watches"][COND]["last_item"] == 2


def test_a_check_in_finding_and_a_ring_for_one_halt_make_one_item_whichever_comes_first(tmp_path, monkeypatch):
    covering(tmp_path)
    watched(tmp_path)
    halted = facts(state="halted", question="Which schema?")
    ring_stop(tmp_path, kind="halt", facts_=halted, output=stop_output(COND, "HALT: which schema?"))
    seen = inbox.finding("[ap:PROGQ1] halted, no question asked", "a HALT nobody asked about", program="[ap:PROGQ1]",
                         now=T0 + 30 * MIN, state_dir=tmp_path)
    assert not seen["held"] and seen["seen"]["state"] == "rung" and seen["seen"]["n"] == 1
    assert len(inbox.load(tmp_path)["items"]) == 1
    # the other order: the check-in holds it first, then the keeper rings for the same program
    use_seats(monkeypatch)                       # a second role queue, with no holder yet
    other = tmp_path / "other"
    covering(other)
    watched(other, program="[ap:PROGQ2]")
    first = inbox.finding("[ap:PROGQ2] -002 halted", "HALT nobody asked about: which schema?", program="[ap:PROGQ2]",
                          now=T0 + 90, state_dir=other)
    ring_stop(other, kind="halt", facts_=halted, output=stop_output(COND, "HALT: which schema?"))
    items = inbox.load(other)["items"]
    assert list(items) == [str(first["n"])] and "Doorbell: [ap:PROGQ2] halted: Which schema?" in items["1"]["summary"]
    assert [e for e in inbox.read_log(other) if e["event"] == "merged"][0]["by"] == "doorbell"


def test_status_keeps_its_keys_and_counts_the_watched_programs(tmp_path):
    covering(tmp_path)
    before = set(report(tmp_path, T0 + 2 * MIN))
    assert {"status", "session", "page", "title", "agent", "last_wake_at", "next_wake_at", "due_at", "wakes", "host",
            "reason", "open", "unhandled", "out"} <= before and "bell" not in before
    watched(tmp_path)
    out = report(tmp_path, T0 + 2 * MIN)
    assert (out["status"], out["watching"]) == ("covering", 1)
    assert inbox.line(out).startswith("covering · Inbox-001 ") and "bell" not in inbox.line(out)


def test_a_watch_registers_whether_or_not_anybody_covers_and_the_log_tells_the_watches_story(tmp_path):
    out = inbox.watch(COND, program="[ap:PROGQ1]", conductor=True, by="oc.sh quick", now=T0, state_dir=tmp_path,
                      alive=alive)
    assert out["registered"] and out["keeper"] is False and "arms its own doorbell too" in inbox.watch_line(out)
    covering(tmp_path, beat=False)                   # the keeper has still never run: that is what is measured
    keeper_up()
    assert inbox.watch_line(watched(tmp_path)).startswith(
        "📥 The engine already watches [ap:PROGQ1] (Conductor ses_cond")
    # the keeper's own step rings its stop (a turn end after its launch, a new Result) through the real `ring`
    from engine.switchboard import watches as sb
    from test_engine_watches import World
    launch = {"v": 1, "kind": "launch", "sender": "cc-conductor", "sender_kind": "conductor"}
    world = World(COND, "[ap:PROGQ1]").turn("done", "1:u1", launch, state="done", result="[ap:RESQ01]",
                                            landed="Result")
    world_ = {**world.world(), "ring": lambda w, ring, now: inbox.ring(w, ring, now=now, state_dir=tmp_path,
                                                                       words=lambda target: (0, stop_output(COND,
                                                                                                            "Done.")))}
    keeper = sb.Watches(inbox.seats().store)
    for at in (T0 + 2 * MIN, T0 + 2 * MIN + sb.HANDOVER_GRACE + 1):
        world.step(keeper, at, world_)
    inbox.unwatch("[ap:PROGQ1]", now=T0 + 9 * MIN, state_dir=tmp_path)
    text = inbox.render_log(inbox.read_log(tmp_path))
    assert "🔔 watching [ap:PROGQ1] (ses_cond000000000000000001) · by oc.sh quick" in text
    assert ("🔔 [ap:PROGQ1] rang · socket.landed · [ap:PROGQ1] finished, Result ready: [ap:RESQ01] → inbox · 📥1 · "
            "batch · after its launch or resume") in text           # the ring's own line, its class: the journal
    assert "⏸ 1 held for the next batch · [ap:PROGQ1] finished, Result ready: [ap:RESQ01]" in text
    assert "🔕 no longer watching [ap:PROGQ1]" in text


def _finish():
    return facts(state="done", result="[ap:RESQ01]", landed="Result")


# ------------------------------------------------- a fork's claimed stop, settled only on a Manager-side receipt

CALL = {"runtime": "claude", "manager": "cc-mgr", "task_id": "btask1"}


def claimed_stop(tmp_path):
    """Covering, watched, the engine's keeper alive, claimed by this process, then the stop rung → the item."""
    covering(tmp_path)
    watched(tmp_path)
    keeper_up()
    assert inbox.claim(COND, fork="cc-lift", call=CALL, receipt="[ap:RCPT01]", now=T0 + MIN, state_dir=tmp_path)[
        "claimed"]
    ring_stop(tmp_path, facts_=_finish())
    (item,) = inbox.load(tmp_path)["items"].values()
    return item


def reader(verdict, calls=None):
    def read(call, **kw):
        if calls is not None:
            calls.append((call, kw))
        return {"verdict": verdict, "why": f"stand-in {verdict}",
                "evidence": {"record": "user", "uuid": "u-notice"} if verdict == "received" else {}}
    return read


def gone(entry):
    return False


def running(entry):
    return bool(entry)


def taken(tmp_path, *, printed=True):
    """A claimed stop taken by its claimant (delivering), its report printed or not → the item number."""
    n = claimed_stop(tmp_path)["n"]
    assert inbox.begin_delivery(COND, n, fork="cc-lift", now=T0 + 30 * MIN, state_dir=tmp_path)["state"] == "delivering"
    if printed:
        assert inbox.delivered_printed(n, now=T0 + 30 * MIN, state_dir=tmp_path)
    return n


def _gone_pid():
    import subprocess
    return int(subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True,
                              text=True, check=True).stdout)


def item_of(tmp_path, n):
    return inbox.load(tmp_path)["items"][str(n)]


def test_a_claim_needs_the_engines_keeper_and_its_watch(tmp_path):
    assert not inbox.claim(COND, fork="cc-lift", call=CALL, now=T0, state_dir=tmp_path)["claimed"]
    covering(tmp_path, beat=False)                   # no keeper beat yet: the claim must still refuse
    refused = inbox.claim(COND, fork="cc-lift", call=CALL, now=T0 + 2 * MIN, state_dir=tmp_path)
    assert not refused["claimed"] and refused["why"] == "the engine's keeper has never run on this store"
    keeper_up()
    assert inbox.claim(COND, fork="cc-lift", call=CALL, state_dir=tmp_path)["why"] == "the engine keeps no watch on it"
    watched(tmp_path)
    got = inbox.claim(COND, fork="cc-lift", call=CALL, receipt="[ap:RCPT01]", now=T0 + 3 * MIN, state_dir=tmp_path)
    assert got["claimed"] and got["key"] == COND and got["item"] is None and got["title"] == "the engine"
    assert inbox.load(tmp_path)["watches"][COND]["claim"]["call"] == CALL
    report = inbox.watch_report()
    assert report["watches"][0]["claimed_by"] == "cc-lift"
    assert "its stop goes to fork cc-lift's doorbell" in inbox.render_watches(report)


def test_the_watches_view_is_read_only_and_a_write_to_it_refuses_loudly_never_drops_silently(tmp_path):
    covering(tmp_path)
    watched(tmp_path)
    keeper_up()
    assert inbox.claim(COND, fork="cc-lift", call=CALL, now=T0 + 2 * MIN, state_dir=tmp_path)["claimed"]
    with pytest.raises(TypeError):                             # a field of a watch, inside the queue's transaction
        with inbox.transaction(tmp_path) as st:
            st["watches"][COND]["state"] = "closed"
    with pytest.raises(AttributeError):                        # a nested record of it (its claim)
        with inbox.transaction(tmp_path) as st:
            st["watches"][COND]["claim"].update(pid=1)
    with pytest.raises(TypeError):                             # the view itself, read or written
        inbox.load(tmp_path)["watches"][COND2] = {}
    with pytest.raises(AttributeError):
        inbox.load(tmp_path)["watches"][COND].pop("claim")
    w = inbox.load(tmp_path)["watches"][COND]                 # nothing moved: the row is as the verbs wrote it
    assert (w["state"], w["claim"]["fork"], w["claim"]["call"]) == ("open", "cc-lift", CALL)
    assert inbox.release(COND, state_dir=tmp_path)["released"]   # the verbs still write it
    assert not inbox.load(tmp_path)["watches"][COND].get("claim")


def test_a_claimed_stop_is_never_batched_or_disposed_of_while_its_claimant_lives(tmp_path):
    import os
    item = claimed_stop(tmp_path)
    assert item["state"] == "claimed" and item["claim"]["fork"] == "cc-lift" and item["summary"]
    state = inbox.load(tmp_path)
    assert inbox.waiting(state) == [] and inbox.open_items(state) == []
    # older inbox code (a tick or bell started before this change) batches only OPEN held/urgent items: never these
    assert "claimed" not in inbox.OPEN and "delivering" not in inbox.OPEN
    assert inbox.tick(now=T0 + 40 * MIN, steps=1, out=lambda *_: None,
                      primary=lambda seats: seats.holder("primary"),
                      reader=lambda *a, **k: pytest.fail("a claimed stop was batched"),
                      relay=lambda **k: pytest.fail("a claimed stop was relayed"),
                      log=lambda *a, **k: None, publisher=lambda: None) == 0
    for verb in (lambda: inbox.done(item["n"], state_dir=tmp_path), lambda: inbox.hold(item["n"], "x", state_dir=tmp_path)):
        with pytest.raises(ValueError, match="doorbell, which brings it to the Manager"):
            verb()
    assert inbox.claimed(COND, pid=os.getppid(), state_dir=tmp_path)["state"] == "lost"
    look = inbox.claimed(COND, state_dir=tmp_path)
    assert look["state"] == "ready" and look["item"]["n"] == item["n"]
    assert inbox.begin_delivery(COND, item["n"], fork="cc-lift", pid=os.getppid(), state_dir=tmp_path) is None


def test_taking_the_stop_is_not_delivery_only_a_receipt_for_the_printed_report_settles_it(tmp_path):
    n = taken(tmp_path)
    item = item_of(tmp_path, n)
    assert item["state"] == "delivering" and item["delivery"]["call"] == CALL and item["delivery"]["printed_at"]
    assert not inbox.load(tmp_path)["watches"][COND].get("claim")
    seen = []
    assert inbox.settle_claims(state_dir=tmp_path, now=T0 + 31 * MIN, receipt=reader("received", seen),
                               alive=running)["waiting"] == []
    assert seen == [] and item_of(tmp_path, n)["state"] == "delivering"      # its call runs: never even asked
    out = inbox.settle_claims(state_dir=tmp_path, now=T0 + 32 * MIN, receipt=reader("received"), alive=gone)
    assert out["settled"] == [n]
    item = item_of(tmp_path, n)
    assert (item["state"], item["delivered_by"], item["receipt"]["uuid"]) == ("done", "cc-lift", "u-notice")
    log = inbox.render_log(inbox.read_log(tmp_path))
    assert "taken by fork cc-lift's doorbell" in log and "delivered to the Manager by fork cc-lift's doorbell" in log


def test_a_receipt_for_a_report_never_marked_printed_returns_the_stop_to_the_batch(tmp_path):
    n = taken(tmp_path, printed=False)          # killed after taking it, before its report was flushed
    out = inbox.settle_claims(state_dir=tmp_path, now=T0 + 32 * MIN, receipt=reader("received"), alive=gone)
    assert out["returned"] == [n]
    item = item_of(tmp_path, n)
    assert item["state"] == "held" and "reached the Manager unfinished" in item["returned_why"]
    assert [i["n"] for i in inbox.waiting(inbox.load(tmp_path))] == [n]


@pytest.mark.parametrize("verdict", ["pending", "unknown"])
def test_pending_or_unreadable_waits_and_only_past_receipt_wait_rides_the_batch(tmp_path, verdict):
    n = taken(tmp_path)
    for at in (31, 60, 100):
        out = inbox.settle_claims(state_dir=tmp_path, now=T0 + at * MIN, receipt=reader(verdict), alive=gone)
        assert out["waiting"] == [n] and item_of(tmp_path, n)["state"] == "delivering"
    assert item_of(tmp_path, n)["delivery"]["ended_seen_at"] == T0 + 31 * MIN
    out = inbox.settle_claims(state_dir=tmp_path, now=T0 + 31 * MIN + inbox.RECEIPT_WAIT, receipt=reader(verdict),
                              alive=gone)
    assert out["returned"] == [n] and item_of(tmp_path, n)["state"] == "held"
    assert "no receipt 120 min after its doorbell ended" in item_of(tmp_path, n)["returned_why"]


def test_a_lost_notice_returns_the_stop_to_the_batch_naming_the_forks_receipt(tmp_path):
    n = taken(tmp_path)
    out = inbox.settle_claims(state_dir=tmp_path, now=T0 + 32 * MIN, receipt=reader("lost"), alive=gone)
    assert out["returned"] == [n]
    state = inbox.load(tmp_path)
    item = state["items"][str(n)]
    assert item["state"] == "held" and item["summary"].endswith(
        "· its fork's receipt [ap:RCPT01] (its doorbell's notice never reached the Manager: stand-in lost)")
    assert [i["n"] for i in inbox.waiting(state)] == [n]
    assert inbox.due_at(state) is None          # a returned stop carries no window: the duty opens one
    assert inbox.tick(now=T0 + 33 * MIN, steps=1, out=lambda *_: None) == 0
    assert inbox.load(tmp_path)["window"]["due_at"] == T0 + 33 * MIN + 15 * MIN   # the next keeper pass sets it
    # the one duplicate: a notice that arrives after all is never settled twice and never takes the stop back
    assert inbox.settle_claims(state_dir=tmp_path, now=T0 + 34 * MIN, receipt=reader("received"), alive=gone) == {
        "lapsed": [], "settled": [], "returned": [], "waiting": []}
    assert item_of(tmp_path, n)["state"] == "held"
    assert "returns to the batch" in inbox.render_log(inbox.read_log(tmp_path))


def test_a_claimant_gone_before_taking_its_stop_returns_it_to_the_batch(tmp_path):
    from engine.switchboard import watches as sb

    n = claimed_stop(tmp_path)["n"]
    store = inbox.seats().store
    (w,) = sb.live(store)                            # the doorbell's process ends (a restart, TaskStop) unheard
    sb.update(store, w["id"], claim={**w["claim"], "pid": _gone_pid(), "witness": None})
    with inbox.transaction(tmp_path) as st:          # the item's own copy of the claim
        st["items"][str(n)]["claim"].update(pid=_gone_pid(), witness=None)
    out = inbox.settle_claims(state_dir=tmp_path, now=T0 + 10 * MIN)
    assert out["lapsed"] == [n]
    state = inbox.load(tmp_path)
    item = state["items"][str(n)]
    assert item["state"] == "held" and not item.get("claim") and not state["watches"][COND].get("claim")
    assert item["summary"].endswith("· its fork's receipt [ap:RCPT01] (that doorbell ended before this stop)")
    assert [i["n"] for i in inbox.waiting(state)] == [n] and state["watches"][COND]["claim_lapsed"]["fork"] == "cc-lift"


def test_a_gone_claim_before_the_stop_never_holds_it_back(tmp_path):
    covering(tmp_path)
    watched(tmp_path)
    keeper_up()
    inbox.claim(COND, fork="cc-lift", call=CALL, receipt="[ap:RCPT01]", pid=_gone_pid(), now=T0 + MIN,
                state_dir=tmp_path)
    got = ring_stop(tmp_path, facts_=_finish())
    state = inbox.load(tmp_path)
    (item,) = state["items"].values()
    assert got["to"] == "inbox" and item["state"] == "held" and not item.get("claim")
    assert state["watches"][COND]["state"] == "rang" and inbox.waiting(state) == [item]
    assert "its fork's receipt [ap:RCPT01]" in item["summary"]


def test_a_stop_rung_before_the_claim_is_claimed_unless_a_batch_has_taken_it(tmp_path):
    covering(tmp_path)
    watched(tmp_path)
    keeper_up()
    ring_stop(tmp_path, facts_=_finish())
    got = inbox.claim(COND, fork="cc-lift", call=CALL, now=T0 + 3 * MIN, state_dir=tmp_path)
    assert got["item"] == 1 and inbox.claimed(COND, state_dir=tmp_path)["state"] == "ready"
    released = inbox.release(COND, state_dir=tmp_path)
    assert released["released"] and released["item"] == 1
    assert [i["n"] for i in inbox.waiting(inbox.load(tmp_path))] == [1]
    with inbox.transaction(tmp_path) as st:
        st["batches"] = {"B0001": {"id": "B0001", "session": ONE, "items": [1], "state": "sent"}}
    got = inbox.claim(COND, fork="cc-lift", call=CALL, now=T0 + 4 * MIN, state_dir=tmp_path)
    assert got["claimed"] and got["item"] is None and inbox.claimed(COND, state_dir=tmp_path)["state"] == "theirs"
    assert inbox.begin_delivery(COND, 1, fork="cc-lift", state_dir=tmp_path) is None


def test_release_returns_a_claimed_stop_but_leaves_a_taken_one_to_its_receipt(tmp_path):
    n = taken(tmp_path)
    assert inbox.release(COND, state_dir=tmp_path) == {"released": False, "item": None}
    assert item_of(tmp_path, n)["state"] == "delivering"
    assert inbox.delivered_printed(n, pid=_gone_pid(), state_dir=tmp_path) is False


def test_an_inbox_successor_takes_over_claimed_and_delivering_stops_and_prune_keeps_them(tmp_path):
    n = taken(tmp_path)
    launch, _ = launcher_for(TWO)
    inbox.start("[ap:INBX02]", successor_of=ONE, now=T0 + 40 * MIN, state_dir=tmp_path, launcher=launch,
                alive=alive)
    state = inbox.load(tmp_path)
    assert inbox.seats().holder("inbox").session == TWO and state["items"][str(n)]["state"] == "delivering"
    inbox.prune(state, T0 + 30 * 86400)
    assert str(n) in state["items"]                       # a stop a fork's doorbell holds is never pruned
    inbox.settle_claims(state_dir=tmp_path, now=T0 + 41 * MIN, receipt=reader("lost"), alive=gone)
    assert [i["n"] for i in inbox.waiting(inbox.load(tmp_path))] == [n]


def test_prune_is_the_role_queues_own_rule_and_keeps_a_sending_item_and_any_batch_still_out(tmp_path):
    """The queue's half is engine.seats.queue.prune: KEEP (sending, claimed, delivering) and OUT (composed, sent,
    replied) stay; a settled item and a settled batch leave state.json."""
    old = T0 - 30 * 86400
    state = inbox.load(tmp_path)
    state["items"] = {"1": {"n": 1, "state": "sending", "at": old, "settled_at": old, "summary": "in flight"},
                      "2": {"n": 2, "state": "done", "at": old, "settled_at": old, "summary": "settled"},
                      "3": {"n": 3, "state": "new", "at": old, "summary": "still owed"}}
    state["batches"] = {b: {"id": b, "state": s, "created_at": old}
                        for b, s in (("B0001", "composed"), ("B0002", "sent"), ("B0003", "replied"),
                                     ("B0004", "settled"))}
    inbox.prune(state, T0 + 86400)
    assert sorted(state["items"]) == ["1", "3"]              # sending is never settled; new is still owed
    assert sorted(state["batches"]) == ["B0001", "B0002", "B0003"]   # every batch still out with the primary


def test_a_program_moving_on_supersedes_a_claimed_stop_with_its_newer_ring(tmp_path):
    from engine.switchboard import watches as sb
    n = claimed_stop(tmp_path)["n"]
    sb.update(inbox.seats().store, inbox.load(tmp_path)["watches"][COND]["id"], state="open")   # new input (_one)
    assert inbox.claimed(COND, state_dir=tmp_path)["state"] == "waiting"        # the claimant keeps waiting
    assert item_of(tmp_path, n)["state"] == inbox.CLAIMED and inbox.waiting(inbox.load(tmp_path)) == []   # unbatched
    got = ring_stop(tmp_path, kind="result", facts_=facts(state="done", result="[ap:RESQ02]", landed="Result"),
                    output=stop_output(COND, "A new Result: [ap:RESQ02]."), now=T0 + 20 * MIN)
    assert got["n"] == 2
    assert item_of(tmp_path, n)["state"] == "done" and "superseded by 📥2" in item_of(tmp_path, n)["note"]
    look = inbox.claimed(COND, state_dir=tmp_path)      # the claimant's next stop is already its own
    assert look["state"] == "ready" and look["item"]["n"] == 2


def test_a_conductor_start_registers_its_program_and_the_watch_line_only_when_the_keeper_runs(
        world, tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace
    import oc_launch
    monkeypatch.setattr(inbox, "STATE_DIR", tmp_path)
    args = SimpleNamespace(self_resume=False, quick=True)
    assert oc_launch.inbox_watch(COND, "[ap:PROGQ1]", args) is None
    said = capsys.readouterr()
    assert said.out == "" and "the caller arms its own doorbell too" in said.err     # registered, but no keeper
    keeper_up()
    said = oc_launch.inbox_watch(COND, "[ap:PROGQ1]", args)
    assert said.startswith("📥 The engine already watches [ap:PROGQ1] (Conductor ses_cond") and "arm no doorbell" in said
    w = inbox.load(tmp_path)["watches"][COND]
    assert (w["program"], w["conductor"], w["by"], w["state"]) == ("[ap:PROGQ1]", True, "oc.sh quick", "open")
    resumed = oc_launch.inbox_watch(COND2, "[ap:PROGQ1]", SimpleNamespace(self_resume=True, quick=False))
    assert resumed and inbox.load(tmp_path)["watches"][COND]["target"] == COND2   # one watch, retargeted


# ------------------------------------------------------------------------------------ Dan's words, the primary's reading

def test_an_adds_line_rides_its_dan_rules_line_and_alone_is_the_primarys_own():
    reply = "\n".join([
        'B0007.1 → [ap:PROGA1] (Dan rules): *"Hold until morning."* (Dan, 02:10)',
        "B0007.1 → [ap:PROGA1] (adds): I read morning as 09:00 UTC.",
        "B0007.1 → [ap:proga1] (Adds): The audit goes on meanwhile.",
        "B0007.2 → [ap:PROGB2] (adds): No ruling of his here, only my note.",
    ])
    lines, odd = inbox.parse_reply(reply, "B0007", 3)
    assert lines == [
        {"item": 1, "target": "[ap:PROGA1]", "kind": "dan", "under": None,
         "text": '*"Hold until morning."* (Dan, 02:10)',
         "adds": "I read morning as 09:00 UTC.\n\nThe audit goes on meanwhile."},
        {"item": 2, "target": "[ap:PROGB2]", "kind": "writes", "under": None,
         "text": "No ruling of his here, only my note."}]
    assert odd == []


def test_the_batch_tells_the_primary_how_to_keep_dans_words_apart_from_its_own(tmp_path):
    held_batch(tmp_path)
    text = inbox.compose_batch("B0007", inbox.waiting(inbox.load(tmp_path)), title="Inbox-001", now=T0)
    assert "`(Dan rules)` for Dan's own: his words, quoted" in text and "with `(adds)`" in text


def test_a_dan_rules_line_and_its_adds_go_out_as_one_relay_once(world, tmp_path):
    s, _ = world
    held_batch(tmp_path, s)
    answer = ('B0001.1 → [ap:PROGA1] (Dan rules): *"Hold until morning."* (Dan, 02:10)\n'
              "B0001.1 → [ap:PROGA1] (adds): I read morning as 09:00 UTC.\n"
              "B0001.2 (noted)\nB0001.3 (noted)")
    relays = Relays()
    code, out = run_tick(s, tmp_path, reader=answered(answer), relay=relays)
    assert code == 0, out
    call, = relays.calls
    assert (call["kind"], call["text"], call["adds"]) == (
        "dan", '*"Hold until morning."* (Dan, 02:10)', "I read morning as 09:00 UTC.")
    assert "📦 B0001 settled: 1 sent, 2 noted, 0 failed, 0 still open" in out
    assert "the primary adds: I read morning as 09:00 UTC." in inbox.render_log(inbox.read_log(tmp_path))
    code, out = run_tick(s, tmp_path, T0 + 21 * MIN, relay=relays)
    assert code == 0 and "Nothing waits or is due" in out
    assert len(relays.calls) == 1                     # the line is relayed once, whatever later passes run


def test_relay_send_hands_the_adds_to_oc_steer_only_below_a_dan_rules_line(tmp_path, monkeypatch):
    seen = []

    def fake_steer(argv, *, relay=None, **_):
        seen.append((argv, relay))
        return 0, ""
    monkeypatch.setattr(inbox, "steer", fake_steer)
    common = dict(target="[ap:PROGA1]", sid=None, text="x", under=None, number="306", via="Inbox-001",
                  state_dir=tmp_path, adds="my reading")
    inbox.relay_send(kind="dan", **common)
    inbox.relay_send(kind="writes", **common)
    (dan, relay), (writes, _) = seen
    assert "--rules" in dan and Path(dan[dan.index("--adds-file") + 1]).read_text(encoding="utf-8") == "my reading"
    assert relay["dan"] is True and "--adds-file" not in writes and "--asks" in writes


# ------------------------------------------------------------------------------------ a test's own store

_EARLIER_STORE: list = []


def test_the_inbox_seats_a_test_opens_are_on_its_own_store(tmp_path):
    """(1 of 2) The inbox keeps its Seats one per store path for the life of a process (seats()); conftest gives each
    test its own store, so the Seats on it are the test's own too, and the next test finds them closed."""
    from engine.store import default_path
    from test_engine_store import _open_under
    s = inbox.seats()
    assert default_path().parent == tmp_path / "engine"   # conftest's OC_ENGINE_DIR: this test's own
    assert s is inbox.seats() and s.store.path == default_path().resolve()
    assert _open_under(tmp_path.resolve())
    _EARLIER_STORE.append(tmp_path.resolve())


def test_the_inbox_seats_of_an_earlier_test_were_closed_when_it_ended():
    """(2 of 2) Kept, every test's store would stay open (the file, -wal and -shm) to the end of the run: a long run
    passes descriptor 1023, select() refuses a socket numbered above it, and the payload proxy's tests fail and hang."""
    from test_engine_store import _open_under
    if not _EARLIER_STORE:
        pytest.skip("runs after its pair, test_the_inbox_seats_a_test_opens_are_on_its_own_store")
    assert _open_under(_EARLIER_STORE[-1]) == []


# ------------------------------------------------------------------------------------ the inbox's store across threads

_EXECUTOR_STORE: list = []


def test_the_inbox_seats_opened_on_an_executor_thread_admit_on_the_event_loops(tmp_path, monkeypatch):
    """(1 of 2) The steer crash at the inbox's own seam (KAGHVA's post-release hotfix): seats() keeps one Seats per
    store path for the process; oc_managers reads the inbox on an executor thread (asyncio.to_thread) and run_inbox
    admits on the event loop's. A steer's first seats() opened the store on the executor thread, so admit's write raised
    sqlite3.ProgrammingError and nothing was sent. Status, admission and delivery now work on either thread, on the one
    cached Seats; threads asking for it at once, before it exists, get one between them."""
    import asyncio
    import threading
    from engine.seats import Seats, health
    monkeypatch.setattr(health, "_alive", alive)   # the holder's liveness, never a backend read
    seed = Seats.open()
    seed.hand_over("inbox", to=ONE, page=PAGE, tell=False, now=T0)   # seated through a store of its own
    plant_heartbeat(seed.store, at=T0 + MIN)                         # the keeper's beat at this test's clock
    seed.store.close()                                               # its own handle closes: never a leaked descriptor
    assert inbox._SEATS == {}
    now = T0 + MIN

    async def steer():
        before = await asyncio.to_thread(inbox.status, now=now)   # manager_state's read: the store opens here
        n = inbox.admit(session=ONE, sender="Conductor -004 of [ap:PROGA1]", sender_kind="conductor",
                        program="[ap:PROGA1]", reply='oc.sh steer "[ap:PROGA1]"', sid=None, verb="writes", under=None,
                        text="May I add one test file outside my write list?", now=now, state_dir=tmp_path)
        inbox.arrived(n, message_id="msg_1", conversation=ONE, now=now, state_dir=tmp_path)   # once delivered
        after = await asyncio.to_thread(inbox.status, now=now)
        return before, n, after
    before, n, after = asyncio.run(steer())
    assert (before["status"], before["unhandled"], n) == ("starting", 0, 1)
    assert (after["status"], after["unhandled"]) == ("starting", 1)
    assert inbox.load()["items"]["1"]["state"] == "new"   # read back on this thread too

    [cached] = inbox._SEATS.values()
    inbox._SEATS.clear()
    gate, got = threading.Barrier(6), []

    def ask():
        gate.wait(10)
        got.append(inbox.seats())
    askers = [threading.Thread(target=ask) for _ in range(6)]
    for t in askers:
        t.start()
    for t in askers:
        t.join(30)
    assert len(got) == 6 and len({id(s) for s in got}) == 1 and got[0] is not cached
    cached.store.close()
    _EXECUTOR_STORE.append(tmp_path.resolve())


def test_the_inbox_seats_opened_on_an_executor_thread_were_closed_when_its_test_ended():
    """(2 of 2) A store an executor thread opened is closed with its test like any other (conftest), never left to
    the collector, whose next full pass may come a thousand descriptors later."""
    from test_engine_store import _open_under
    if not _EXECUTOR_STORE:
        pytest.skip("runs after its pair, test_the_inbox_seats_opened_on_an_executor_thread_admit_on_the_event_loops")
    assert _open_under(_EXECUTOR_STORE[-1]) == []


# ------------------------------------------------------------------------------------ bounded inbox_agent log (W1-B)

def test_log_cli_bounds_default_window_caps_tail_and_drops_heartbeats_and_record_only(tmp_path, monkeypatch, capsys):
    """Default `inbox_agent log` shows the newest 50 inbox + watch-outcome events from the last 6h with oc_common's
    cap line; drops return_clock heartbeats and RECORD_ONLY rows everywhere (never raw-JSON fallback); hides
    high-volume engine journal chatter unless -v/--verbose; and keeps --json uncapped for the App."""
    now = T0 + 12 * 3600
    monkeypatch.setattr(inbox.time, "time", lambda: now)

    # 1. Older than 6h (excluded by default --since 6h, included by --since 24h)
    inbox.log_event("in", now=now - 10 * 3600, n=1, sender="Conductor -001 of [ap:OLD001]", text="Old item 10h ago")
    # 2. 60 inbox items inside the last 6h (default --limit 50 keeps newest 50, omits oldest 10)
    for idx in range(2, 62):
        inbox.log_event("in", now=now - (70 - idx) * 60, n=idx, sender="Conductor -001 of [ap:ACT001]",
                        text=f"Item #{idx:02d}")
    inbox.log_event("composed", now=now - 5 * 60, batch="B0100", items=[60, 61], urgent=False)
    inbox.log_event("desk", now=now - 4 * 60, batch="B0100", label="Desk-10", state="accepted",
                    items=[60, 61], left=[], run="DK-20261207-120000")

    # 3. Journal rows inside the last 6h:
    #    - return_clock heartbeat (ALWAYS dropped, even under -v and --json)
    #    - RECORD_ONLY (ALWAYS dropped, never falls through to raw JSON)
    #    - high-volume chatter (omitted by default, shown under -v)
    #    - watch outcome (shown by default)
    store = inbox.seats().store
    store.event("sb", "timer.fired", at=now - 3 * 60, subject="return_clock", rule="return_clock",
                programs=["[ap:ACT001]"])
    store.event("sb", "timer.fired", at=now - 2 * 60, subject="context_watchdog", rule="context_watchdog",
                programs=["[ap:ACT001]"])
    store.event("meta", "session.captured", at=now - 2 * 60, program="[ap:ACT001]", session=COND,
                archive_version=3, backend="antigravity")
    store.event("meta", "seat.ended", at=now - 2 * 60, program="[ap:ACT001]", session=COND, phase="done")
    store.event("sb", "seat.waiting", at=now - 90, program="[ap:ACT001]", session=COND,
                cause="notice", delivery="log only", said="2 background task(s)")
    store.event("sb", "socket.landed", at=now - 60, program="[ap:ACT001]", session=COND,
                cause="notice", delivery="batch", item=61, to="inbox",
                summary="[ap:ACT001] finished, Result ready: [ap:RES061]")

    # Default text call: last 6h, newest 50, cap line at end; 60 in + composed + desk + socket.landed = 63 events -> 13 omitted
    assert inbox.main(["log"]) == 0
    out = capsys.readouterr().out
    assert "Old item 10h ago" not in out
    assert "Item #02" not in out and "Item #14" not in out and "Item #15" in out and "Item #61" in out
    assert "📦 B0100 composed · items 60, 61" in out
    assert "⚖️ B0100 → Desk-10 · accepted · items 60, 61 · DK-20261207-120000" in out
    assert "🔔 [ap:ACT001] rang · socket.landed" in out
    assert "return_clock" not in out and "session.captured" not in out
    assert "context_watchdog" not in out and "turn ended" not in out and "seat.waiting" not in out
    assert out.strip().splitlines()[-1] == "+13 more events · --all"

    # --all removes the 50-row cap within the 6h window (still excludes >6h, return_clock, RECORD_ONLY, verbose chatter)
    assert inbox.main(["log", "--all"]) == 0
    out_all = capsys.readouterr().out
    assert "Item #02" in out_all and "Item #61" in out_all and "Old item 10h ago" not in out_all
    assert "+13 more events" not in out_all
    assert "return_clock" not in out_all and "session.captured" not in out_all and "turn ended" not in out_all

    # --since 24h --all includes the 10h-old event
    assert inbox.main(["log", "--since", "24h", "--all"]) == 0
    assert "Old item 10h ago" in capsys.readouterr().out

    # -v / --verbose includes low-level engine journal chatter, but STILL drops return_clock and RECORD_ONLY
    assert inbox.main(["log", "-v", "--all"]) == 0
    out_v = capsys.readouterr().out
    assert "timer context_watchdog came due" in out_v
    assert "turn ended · done" in out_v
    assert "seat.waiting: logged, not rung" in out_v
    assert "return_clock" not in out_v and "session.captured" not in out_v

    # --json stays a machine contract: uncapped across --since 24h (standing_agents.py), dropping heartbeats & RECORD_ONLY
    assert inbox.main(["log", "--json", "--since", "24h"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert isinstance(rows, list) and len(rows) == 64  # 1 old + 60 in + composed + desk + socket.landed
    assert not any(e.get("event") in inbox.RECORD_ONLY for e in rows)
    assert not any(e.get("rule") == "return_clock" for e in rows)
    assert not any(e.get("event") in inbox.VERBOSE_JOURNAL for e in rows)

    # Explicit --limit caps --json when asked; negative --limit exits 2
    assert inbox.main(["log", "--json", "--limit", "5"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 5
    assert inbox.main(["log", "--limit", "-1"]) == 2
    assert "--limit must be >= 0" in capsys.readouterr().err


def test_render_log_skips_record_only_and_return_clock_without_orphan_date_headings():
    """RECORD_ONLY and return_clock events must never fall through to render_event JSON or leave an empty date header."""
    events = [
        {"at": T0, "journal": True, "event": "session.captured", "backend": "antigravity"},
        {"at": T0 + 5, "journal": True, "event": "timer.fired", "rule": "return_clock", "key": "return_clock"},
    ]
    assert inbox.render_journal(events[1]) is None
    assert inbox.render_log(events) == "(no inbox history yet)"
    assert inbox.render_log(events, verbose=True) == "(no inbox history yet)"
    # Only the day with an actual renderable event gets a date heading
    events.append({"at": T0 + 86400, "event": "start", "title": "Inbox-099", "agent": "quick-grok", "page": "[ap:P1]"})
    rendered = inbox.render_log(events)
    assert rendered.count("## ") == 1 and "▶ started Inbox-099 · quick-grok · page [ap:P1]" in rendered


def test_render_watches_shows_active_only_by_default_and_caps_rang_and_finished(monkeypatch, capsys):
    report = {
        "keeper": {"live": True, "why": "the engine's keeper runs (pass 42)", "pid": 999},
        "watches": [
            {"program": "[ap:ACTIVE1]", "target": "cc-active", "state": "open", "waiting": True, "kind": None, "rang_at": None, "by": "oc.sh quick"},
            {"program": "[ap:HALT01]", "target": "cc-halt", "state": "open", "waiting": True, "kind": "halt", "rang_at": T0, "last_item": 10, "by": "self-resume"},
            {"program": "[ap:DONE01]", "target": "cc-done", "state": "open", "waiting": True, "kind": "result", "rang_at": T0 - 60, "last_item": 9, "by": "oc.sh quick"},
            {"program": "[ap:RANG01]", "target": "cc-rang", "state": "rang", "waiting": False, "kind": "finished", "rang_at": T0 - 120, "last_item": 8, "by": "oc.sh quick"},
        ],
    }
    monkeypatch.setattr(inbox, "watch_report", lambda: report)
    assert inbox.main(["watches"]) == 0
    out = capsys.readouterr().out
    assert "2 active, 1 idle-open, 1 rang" in out
    assert "[ap:ACTIVE1]" in out and "[ap:HALT01]" in out
    assert "[ap:DONE01]" not in out and "[ap:RANG01]" not in out
    assert "the keeper looks at it" not in out
    assert "+2 more rang/finished watches · --all" in out

    assert inbox.main(["watches", "--all"]) == 0
    all_out = capsys.readouterr().out
    assert "[ap:DONE01]" in all_out and "[ap:RANG01]" in all_out and "+2 more" not in all_out

    assert inbox.main(["watches", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["watches"]) == 4

