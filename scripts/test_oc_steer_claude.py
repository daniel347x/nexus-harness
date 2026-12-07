"""Steering, sealing and preflighting a program whose Conductor or workers run on Claude Code (overnight build U2b),
offline. A Claude-conducted program is built with U2a's own `launch()` against a fake Workflowy root and a scripted fake
Claude host; OpenCode is patched. Covers: the steer gate read off a host record (idle or waiting in background → sent
now; mid-turn → steered at once through the host steer, queued then delivered, or --queue after its turn; a collected
process → resumed first; a scheduled recovery superseded; a Manager, unknown ownership or an escalation → refused; a
host that predates the steer → between turns only), busy Claude workers steered mid-turn, the seal's union across both
backends, and the preflight's Claude host / quota / level checks. Nothing reaches a live service."""
import asyncio
import functools
import io
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import oc_backend
import oc_binding
import oc_claude
import oc_common
import oc_managers
import oc_meta
import oc_preflight
import oc_seal
import oc_steer
from test_oc_claude import FakeHost, eid_of, live
from test_oc_launch_claude import PROG, env, env_meta, launch, rows_of, u04_card  # noqa: F401  (env: the shared fixture, with the real Meta)

STEER_TEXT = "Hold the second wave until the audit lands."
UNKNOWN = {"conversation": None, "backend": None, "manager": None, "numbers": [], "kind": "unknown"}


@pytest.fixture
def steer_env(env, tmp_path, monkeypatch):
    """U2a's Claude-program fixture plus what oc_steer reads: the root through oc_steer's Workflowy, OpenCode's session
    list, an unchecked stamp, instant host polls, and a captured --record."""
    monkeypatch.setattr(oc_steer, "Workflowy", lambda: env.wf)
    monkeypatch.setattr(oc_steer, "WorkflowyHTTP", lambda: env.wf)   # the record home's cache read: never the daemon
    monkeypatch.setattr(oc_steer, "oc_sessions", lambda: env.sessions)
    monkeypatch.setattr(oc_steer, "verify_manager_session", _verified)
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(UNKNOWN))   # never this test run's own session
    monkeypatch.setattr(oc_steer, "CLAUDE_POLL", 0.0)
    monkeypatch.setattr(oc_claude, "deliver", functools.partial(oc_claude.deliver, sleep=lambda s: None))
    monkeypatch.setattr(oc_claude, "steer", functools.partial(oc_claude.steer, sleep=lambda s: None))
    monkeypatch.setattr(oc_claude, "wait_ready", functools.partial(oc_claude.wait_ready, sleep=lambda s: None))
    env.recorded = []
    env.resumed = []
    monkeypatch.setattr(oc_steer, 'resume_card', lambda root, **kw: env.resumed.append((root, kw)))

    async def record(*a, **k):
        env.recorded.append((a, k))
        return '{"success": true, "ap_id": "STEER1"}'
    monkeypatch.setattr(oc_steer, "record_steer", record)
    env.steer_file = tmp_path / "steer.md"
    env.steer_file.write_text(STEER_TEXT, encoding="utf-8")
    return env


async def _verified(nnn, source, **k):
    return "ok", nnn



def steer(env, **kw) -> tuple[int, str]:
    base = dict(program=PROG, file=str(env.steer_file), rules=True, asks=False, sid=None, session="183",
                remember=False, record=False, socket=None, force=False, no_reminder=False, queue=False, max=3000.0,
                dry_run=False, deliver_wait=120.0)
    base.update(kw)
    out = io.StringIO()
    with redirect_stdout(out):
        code = asyncio.run(oc_steer.run(SimpleNamespace(**base)))
    return code, out.getvalue()


def conductor(env) -> tuple[str, dict]:
    """Seat a Claude Conductor through U2a's launch and leave it idle after its ignition turn."""
    assert launch()[0] == 0
    eid = oc_binding.row_session_id(rows_of(env.wf.note)[2])
    rec = env.host.records[eid]
    rec.update(state="ready", setting_control_pending=False, pending_message_uuids=[], native_session_state="idle",
               primary_turn_open=False, native_state_required=True)
    env.host.sent.clear()
    return eid, rec


MESSAGE = f"Dan rules: {STEER_TEXT} (relayed by Manager-Session-183)"


def test_confirmed_resume_line_carries_queue_words_and_record_prints_entry(steer_env, monkeypatch):
    import oc_allocator_queue
    conductor(steer_env)
    steer_env.steer_file.write_text("follow-up [ap:FOLLOW]: Resume it now.", encoding="utf-8")
    events = []
    async def event(program, args=None, **kw):
        events.append((program, args, kw))
    monkeypatch.setattr(oc_allocator_queue, "event", event)
    assert steer(steer_env, queue_note="Dan, 334: resume", record=True)[0] == 0
    assert any(kw.get("resume") for _, _, kw in events)
    assert not any(kw.get("show_rules") for _, _, kw in events)
    assert steer_env.resumed[-1][1] == {"halted_only": False}


def test_dans_words_record_by_default_but_a_conductors_words_still_need_the_flag(steer_env, monkeypatch):
    """Dan's words still leave a record; a Conductor's own words keep --record as given."""
    import oc_allocator_queue
    async def event(program, args=None, **kw):
        pass
    monkeypatch.setattr(oc_allocator_queue, "event", event)
    conductor(steer_env)
    code, out = steer(steer_env)                                # Dan's ruling relayed, no --record
    assert code == 0, out
    assert f"STEER → {PROG}-002 (" in out and "Dan rules · relayed by Manager-Session-183" in out
    assert len(steer_env.recorded) == 1 and steer_env.recorded[0][0][4] == MESSAGE and "📨 recorded under" in out
    assert oc_steer.dans_words(steer_env.recorded[0][0][4])
    who = {"kind": "conductor", "conversation": "cc-caller", "label": "Conductor -003 of [ap:PROG01]", "program": PROG}
    monkeypatch.setattr(oc_steer, "identify", lambda: who)
    code, out = steer(steer_env, rules=False, asks=True, session=None)   # the Conductor's own words
    assert code == 0, out
    assert len(steer_env.recorded) == 1 and "Dan's words always are" not in out and "📨 recorded under" not in out


@pytest.mark.parametrize("fork, under", [(False, None), (True, None), (False, "[ap:DELEG1]")])
@pytest.mark.parametrize("session", ["183", "183-a"])
def test_manager_words_record_by_default_on_claude_without_counting_as_dans(steer_env, monkeypatch, fork, session, under):
    conductor(steer_env)
    sender = {"kind": "session" if fork else "manager", "conversation": "cc-caller", "fork": fork,
              "stamp": session, "label": "session cc-caller"}
    monkeypatch.setattr(oc_steer, "identify", lambda: sender)
    code, out = steer(steer_env, rules=bool(under), asks=not under, session=session, under=under)
    assert code == 0, out
    assert "📨 recorded under" in out and len(steer_env.recorded) == 1
    message = steer_env.recorded[0][0][4]
    assert message.startswith("session cc-caller writes:" if fork else
                              f"Manager-Session-{session} " + ("rules, under [ap:DELEG1]:" if under else "writes:"))
    assert not oc_steer.dans_words(message)


def test_keep_hold_follow_up_keeps_the_hold_and_redates_it_after_the_card_stamp(steer_env, monkeypatch):
    import time
    import oc_allocator_queue
    import oc_posture as posture
    from test_oc_allocator_queue import Page
    conductor(steer_env)
    steer_env.steer_file.write_text("follow-up [ap:FOLLOW]: Resume it now.", encoding="utf-8")
    before = time.time()
    page = Page('```yaml\nallocator_queue:\n  - program: "[ap:PROG01]"\n    words: Scratch program\n'
                '    hold: Scratch hold\n    release: resume\n'
                f'    held_at: "{posture.iso(before - 3600)}"\n```\n')
    async def event(program, args=None, **kw):
        await oc_allocator_queue.lifecycle(page, program, args, page="[ap:SCRTCH]", **kw)
    monkeypatch.setattr(oc_allocator_queue, "event", event)
    assert steer(steer_env, keep_hold=True)[0] == 0
    kept = posture.parse_queue(page.note)["entries"][0]
    assert steer_env.resumed[-1][1] == {"halted_only": False}  # the card is stamped before the queue event
    assert kept["held"] and posture.parse_moment(kept["held_at"]) >= before


@pytest.mark.parametrize("mid_turn", [False, True])
@pytest.mark.parametrize("caller_kind", ["unknown", "conductor", "manager"])
def test_allocator_claude_delivery_keeps_its_label_and_stamp(steer_env, monkeypatch, mid_turn, caller_kind):
    eid, rec = conductor(steer_env)
    who = {"kind": caller_kind, "conversation": None if caller_kind == "unknown" else "cc-caller",
           "label": "Conductor -003 of [ap:PROG01]", "program": PROG}
    monkeypatch.setattr(oc_steer, "identify", lambda: who)
    monkeypatch.setattr(oc_steer, "manager_session_and_source", lambda *_: pytest.fail("no Manager stamp needed"))
    monkeypatch.setattr(oc_claude, "host_send_stamps", lambda *_: True)
    stamps = []
    owner = "steer" if mid_turn else "deliver"
    original = getattr(oc_claude, owner)
    def capture(*args, **kwargs):
        stamps.append(kwargs.pop("stamp"))
        return original(*args, **kwargs)
    monkeypatch.setattr(oc_claude, owner, capture)
    rec.update(primary_turn_open=mid_turn, native_session_state="running" if mid_turn else "idle")
    code, out = steer(steer_env, allocator=True, rules=False, asks=True, session=None, record=True)
    message = f"Seat allocator writes: {STEER_TEXT} (from Seat allocator, not Dan)"
    assert code == 0, out
    assert (steer_env.host.steered if mid_turn else steer_env.host.sent) == [message]
    assert stamps == [{"v": 1, "kind": "steer", "sender": "allocator", "sender_kind": "allocator"}]
    assert steer_env.recorded[0][0][3:5] == (eid, message)


# ------------------------------------------------------------------------------------ the gate (pure)

def test_the_gate_mirrors_the_hosts_send_gate():
    g = oc_steer.claude_gate
    base = live(1, role="conductor", primary_turn_open=False, last_input_uuid="m1")
    assert g(base)[0] == "open" and "idle" in g(base)[1]
    waiting = {**base, "native_session_state": "running", "background_tasks": {"t": {}}}   # own turn closed
    verdict, why = g(waiting)
    assert verdict == "open" and "waiting in the background on 1 task" in why
    assert g({**base, "native_session_state": "running", "primary_turn_open": True})[0] == "steer"
    assert g({**base, "native_session_state": "requires_action", "primary_turn_open": None})[0] == "steer"
    assert g({**base, "native_session_state": None})[0] == "steer"                           # state not known yet
    assert g({**base, "pending_message_uuids": ["m2"]}) == ("steer", "mid-turn: answering an accepted message")
    verdict, why = g({**base, "pending_message_uuids": ["m2"]}, steers=False)                # a host before the steer
    assert verdict == "wait" and "predates mid-turn steering" in why
    retried = {**base, "pending_message_uuids": ["m2"], "native_retry_active": True}    # a retry never blocks a steer
    assert g(retried)[0] == "steer"
    assert g({**base, "native_session_state": "running", "primary_turn_open": True, "native_retry_active": True})[0] == "steer"
    assert g(retried, steers=False)[0] == "wait"
    assert g({**retried, "pending_recovery": "rec-1"}, {"recovery_id": "rec-1", "status": "claimed"})[0] == "wait"
    assert g({**base, "pending_message_uuids": ["m2"], "setting_control_pending": True})[0] == "wait"
    assert g({**base, "state": "initializing"})[0] == "wait"
    assert g({**base, "state": "input_closing"})[0] == "wait"
    assert g({**base, "owner": "draining"})[0] == "wait"
    assert g({**base, "native_retry_active": True})[0] == "wait"
    scheduled = {**base, "pending_recovery": "rec-1"}
    verdict, why = g(scheduled, {"recovery_id": "rec-1", "status": "scheduled"})
    assert verdict == "open" and "supersedes" in why
    assert g(scheduled, {"recovery_id": "rec-1", "status": "claimed"})[0] == "wait"
    gone = {**base, "owner": "gone", "state": "exited"}
    assert g(gone)[0] == "resume"
    assert g({**gone, "pending_recovery": "rec-2"})[0] == "wait"                              # the host resumes it
    assert g({**gone, "last_input_uuid": None})[0] == "refuse"                                # never started
    assert g({**base, "role": "Manager"})[0] == "refuse"
    assert g({**base, "owner": "unknown"})[0] == "refuse"
    # An open escalation never refuses (finding #8): the sender is its addressee, the host records it on the receipt.
    verdict, why = g({**base, "pending_escalations": ["inc-1"]})
    assert verdict == "open" and "1 open escalation(s) go on this message's receipt, not a block" in why
    assert g({**base, "pending_escalations": ["inc-1"], "native_session_state": "running",
              "primary_turn_open": True})[0] == "steer"
    # ... except on a host started before that change, which still refuses (until the guarded restart)
    verdict, why = g({**base, "pending_escalations": ["inc-1"]}, records_escalations=False)
    assert verdict == "refuse" and "seat resolve" in why and "guarded host restart" in why
    assert g({**base, "state": "launch_failed"})[0] == "refuse"


# ------------------------------------------------------------------------------------ steering a Claude Conductor

def test_u03_a_paused_claude_conductor_takes_no_resume_from_a_question_or_allocator_line(steer_env, monkeypatch):
    """U03 [ap:2UPBBM] §6.4 A2, on a Claude Conductor: while Program Core's index reads the program paused (the real
    Meta over this env's fake root plus Dan's block), a delivered question (--asks) and an --allocator line are sent but
    stamp nothing (resume_card never called; the queue event says resume: false), so the pause and the allocator's
    resume hold stand."""
    import time
    import oc_allocator_queue
    from test_engine_meta import pause_block
    events = []
    async def event(program, args=None, **kw):
        events.append((program, kw))
    monkeypatch.setattr(oc_allocator_queue, "event", event)
    _, rec = conductor(steer_env)
    events.clear()                                                # the launch's own entry is not this steer's
    steer_env.wf.note += pause_block(at=int(time.time()) + 1)     # Dan's press, after this Conductor's launch
    code, out = steer(steer_env, rules=False, asks=True, queue_note="hold the second wave")
    assert code == 0, out
    assert steer_env.host.sent == [f"Dan writes: {STEER_TEXT} (relayed by Manager-Session-183)"]
    assert not steer_env.resumed
    assert "⏸ [ap:PROG01] is paused (Program Core)" in out
    assert [kw["resume"] for _, kw in events] == [False]
    rec.update(pending_message_uuids=[], primary_turn_open=False)
    code, out = steer(steer_env, allocator=True, rules=False, asks=True, session=None, queue_note="hold")
    assert code == 0, out
    assert steer_env.host.sent[-1] == f"Seat allocator writes: {STEER_TEXT} (from Seat allocator, not Dan)"
    assert not steer_env.resumed and [kw["resume"] for _, kw in events] == [False, False]


def test_u03_a2_only_an_explicit_resume_stamps_a_paused_claude_conductor_and_any_steer_an_unpaused_one(steer_env):
    """U03 A2 as amended ([ap:9JMZ9A]): while the program is paused, a plain ruling (--rules) and a question stamp
    nothing, and only the explicit follow-up line (a ruling that opens `follow-up [ap:X]:`) stamps the card, as an
    accepted resume (halted_only False). Once the block is gone, the same plain ruling and question stamp it exactly as
    before the pause (halted_only)."""
    import time
    from test_engine_meta import pause_block
    conductor(steer_env)
    unpaused = steer_env.wf.note
    steer_env.wf.note += pause_block(at=int(time.time()) + 1)
    code, out = steer(steer_env)                                     # --rules, a plain ruling: paused, no stamp
    assert code == 0, out
    assert not steer_env.resumed and "⏸ [ap:PROG01] is paused (Program Core)" in out
    code, out = steer(steer_env, rules=False, asks=True)             # a question: paused, no stamp
    assert code == 0, out
    assert not steer_env.resumed
    steer_env.steer_file.write_text("follow-up [ap:FOLLOW]: Resume it now.", encoding="utf-8")
    code, out = steer(steer_env)                                     # the explicit resume
    assert code == 0, out
    assert steer_env.resumed == [(PROG, {"halted_only": False})] and "⏸" not in out
    steer_env.wf.note = unpaused                                     # Dan unpauses: no block
    steer_env.steer_file.write_text(STEER_TEXT, encoding="utf-8")
    code, out = steer(steer_env)
    assert code == 0, out
    code, out = steer(steer_env, rules=False, asks=True)
    assert code == 0, out
    assert steer_env.resumed[1:] == [(PROG, {"halted_only": True}), (PROG, {"halted_only": True})]


def u03_a2_paused_program(steer_env, monkeypatch, rec):
    """A halted program Dan paused a minute ago, after its Conductor started (so its start is no work after the pause):
    the real resume_card into this env's Library card, the real allocator lifecycle on a scratch queue page holding it
    for release on resume, and Program Core (the real Meta over this env) reading that same card's stamp. Returns
    (page, cards); Program Core reads the program paused."""
    import time
    from test_engine_meta import pause_block
    from test_oc_launch_claude import env_meta
    now = time.time()
    rec.update(first_launched_at=now - 120)
    page = u04_real_stamps(monkeypatch, held_at=now - 3600)
    cards = u04_card("halted")

    def program_core(**_):
        meta = env_meta(steer_env)
        meta.feeds["records"].card = lambda handle: cards.load(PROG, strict=True)
        return meta
    monkeypatch.setattr(oc_meta, "open_meta", program_core)
    steer_env.wf.note += pause_block(at=now - 60)
    assert oc_meta.open_meta().program(PROG).status == "paused"
    return page, cards


@pytest.mark.parametrize("restarted", [False, True])
def test_u03_a2_a_stay_idle_ruling_leaves_a_paused_programs_pause_and_its_resume_hold_standing(steer_env, monkeypatch,
                                                                                            restarted):
    """RE7EUZ's acceptance test ([ap:0YSS3Y] item 7; A2 as amended, [ap:9JMZ9A]): a stay-idle ruling delivered to a
    paused program's Conductor (live, or its ended process restarted by the host: transport) reaches it, yet its halted
    card keeps no resume stamp, the allocator's `release: resume` hold stays held, and Program Core still reads the
    program paused. Its one line says how to resume it when that is what Dan meant."""
    import oc_posture as posture
    _, rec = conductor(steer_env)
    page, cards = u03_a2_paused_program(steer_env, monkeypatch, rec)
    if restarted:
        rec.update(owner="gone", state="exited")
    steer_env.steer_file.write_text("Stay idle: start nothing until Dan says resume.", encoding="utf-8")
    code, out = steer(steer_env)                                     # --rules: Dan's ruling, relayed
    assert code == 0, out
    assert steer_env.host.sent[-1].startswith("Dan rules: Stay idle")
    assert ("resume" in steer_env.host.methods()) is restarted
    card = cards.load(PROG, strict=True)
    assert card["resumed_at"] is None and "resumed_how" not in card
    assert posture.parse_queue(page.note)["entries"][0]["held"]
    assert oc_meta.open_meta().program(PROG).status == "paused"
    assert "⏸ [ap:PROG01] is paused (Program Core)" in out
    assert "follow-up [ap:" in out and 'oc.sh pause "[ap:PROG01]" --undo --by Dan' in out


@pytest.mark.parametrize("restarted", [False, True])
def test_u03_a2_an_explicit_follow_up_line_still_ends_a_paused_programs_pause_and_lifts_its_hold(steer_env,
                                                                                               monkeypatch, restarted):
    """A2 as amended: the explicit resume, a relayed ruling that opens `follow-up [ap:X]:`, still stamps a paused
    program's card as an accepted resume, which ends the pause (Program Core no longer reads it paused) and lifts the
    allocator's `release: resume` hold, whether the Conductor's process was live or ended."""
    import oc_posture as posture
    _, rec = conductor(steer_env)
    page, cards = u03_a2_paused_program(steer_env, monkeypatch, rec)
    if restarted:
        rec.update(owner="gone", state="exited")
    steer_env.steer_file.write_text("follow-up [ap:FOLLOW]: Resume it now.", encoding="utf-8")
    code, out = steer(steer_env)
    assert code == 0, out
    card = cards.load(PROG, strict=True)
    assert card["resumed_how"] == "accepted" and card["resumed_at"] > card["result"]["at"]
    assert not posture.parse_queue(page.note)["entries"][0]["held"]
    assert oc_meta.open_meta().program(PROG).status != "paused" and "⏸" not in out


def test_u03_a_paused_claude_conductors_ended_process_is_not_resumed_by_a_question(steer_env):
    """U03 A2 on the host's own resume: a question to a paused program whose Conductor's process ended still reaches
    it (the host resumes the same conversation and the message is delivered) yet stamps nothing — the resume line
    counts only when may_resume allows."""
    import time
    from test_engine_meta import pause_block
    _, rec = conductor(steer_env)
    steer_env.wf.note += pause_block(at=int(time.time()) + 1)
    rec.update(owner="gone", state="exited")
    code, out = steer(steer_env, rules=False, asks=True)
    assert code == 0, out
    assert "resume" in steer_env.host.methods() and steer_env.host.sent[-1].startswith("Dan writes: ")
    assert not steer_env.resumed and "⏸ [ap:PROG01] is paused (Program Core)" in out


# ------------------------------------------------------------------------------------ U04: how a steer's stamp came

def u04_real_stamps(monkeypatch, *, held_at):
    """After the Conductor's launch (whose own queue event is not the steer's): the real resume_card, into this env's
    own Library (never the env's capturing double), and the real allocator queue lifecycle on a scratch queue page whose
    PROG01 entry is held at `held_at` for release on resume; returns the page."""
    import oc_allocator_queue
    import oc_card
    import oc_posture as posture
    from test_oc_allocator_queue import Page
    page = Page('```yaml\nallocator_queue:\n  - program: "[ap:PROG01]"\n    words: Scratch program\n'
                '    hold: Scratch hold\n    release: resume\n'
                f'    held_at: "{posture.iso(held_at)}"\n```\n')
    async def event(program, args=None, **kw):
        await oc_allocator_queue.lifecycle(page, program, args, page="[ap:SCRTCH]", **kw)
    monkeypatch.setattr(oc_allocator_queue, "event", event)
    monkeypatch.setattr(oc_steer, "resume_card", oc_card.resume_card)
    return page


@pytest.mark.parametrize("keep_hold", [False, True])
@pytest.mark.parametrize("state", ["halted", "running"])
@pytest.mark.parametrize("sender", ["asks", "allocator"])
def test_u04_a_question_or_allocator_line_after_a_host_restart_stamps_delivery_never_accepted(steer_env, monkeypatch,
                                                                                            sender, state, keep_hold):
    """[ap:U0JGAN] as narrowed by [ap:6PGUZF], on the Claude path: the host's restart of an ended Conductor process (gate
    verdict resume) is a transport fact, never an accepted resume. A delivered question (--asks) or allocator line to an
    unpaused program stamps a halted card as a delivery (resumed_how delivery: it ends no wait) and leaves a card that
    is not halted unstamped, exactly as the same steer to a live process does. Both outcomes on that one path: the
    allocator still sees the process resume, so its `release: resume` hold is released exactly as before, lifted, or
    kept and re-dated under --keep-hold (docs/REFERENCE.md)."""
    import time
    import oc_posture as posture
    _, rec = conductor(steer_env)
    before = time.time()
    page = u04_real_stamps(monkeypatch, held_at=before - 3600)
    cards = u04_card(state)
    rec.update(owner="gone", state="exited")
    kw = dict(rules=False, asks=True) if sender == "asks" else dict(allocator=True, rules=False, asks=True, session=None)
    code, out = steer(steer_env, keep_hold=keep_hold, **kw)
    assert code == 0, out
    assert "resume" in steer_env.host.methods() and "resumes the same conversation" in out
    card = cards.load(PROG, strict=True)
    if state == "halted":
        assert card["resumed_how"] == "delivery" and card["resumed_at"] > card["result"]["at"]
    else:
        assert card["resumed_at"] is None and "resumed_how" not in card
    entry = posture.parse_queue(page.note)["entries"][0]
    if keep_hold:
        assert entry["held"] and posture.parse_moment(entry["held_at"]) >= before   # kept, re-dated after the stamp
    else:
        assert not entry["held"]                                                    # lifted on the process resume


@pytest.mark.parametrize("restarted", [False, True])
def test_u04_a_follow_up_line_stamps_accepted_with_or_without_a_host_restart(steer_env, monkeypatch, restarted):
    """[ap:U0JGAN]: Dan's relayed `follow-up [ap:F]: …` line is the explicit resume on the Claude path, an accepted stamp
    (resumed_how accepted) whatever the card's Result, whether the Conductor's process was live or ended."""
    import time
    _, rec = conductor(steer_env)
    u04_real_stamps(monkeypatch, held_at=time.time() - 3600)
    cards = u04_card("running")
    if restarted:
        rec.update(owner="gone", state="exited")
    steer_env.steer_file.write_text("follow-up [ap:FOLLOW]: Resume it now.", encoding="utf-8")
    code, out = steer(steer_env)
    assert code == 0, out
    card = cards.load(PROG, strict=True)
    assert card["resumed_how"] == "accepted" and card["resumed_at"] > card["result"]["at"]


def test_a_conductor_waiting_in_background_gets_the_steer_now_acknowledged(steer_env):
    eid, rec = conductor(steer_env)
    rec.update(native_session_state="running", background_tasks={"t1": {"description": "oc_seat.sh wait"}})
    code, out = steer(steer_env, record=True)
    assert code == 0, out
    assert steer_env.host.sent == [MESSAGE]                                    # exactly one send, the composed relay
    assert f"STEER → {PROG}-002 ({eid})" in out
    assert "acknowledged" in out
    assert STEER_TEXT not in out and "=" * 20 not in out and "-" * 20 not in out and "Max quota" not in out
    (args, kwargs), = steer_env.recorded
    assert args[3] == eid and args[4] == MESSAGE and args[5] == "waiting in background"
    assert kwargs == {"worker_socket": None, "is_worker": False, "parent": PROG}   # no 📁 Working notes: the root
    assert steer_env.resumed == [(PROG, {'halted_only': True})]


def test_only_a_manager_relays_dans_ruling_into_a_claude_conductor(steer_env, monkeypatch):
    conductor(steer_env)
    caller = {"conversation": "ses_adhoc00000000000001", "backend": "opencode", "manager": False, "numbers": []}
    adhoc = oc_managers.identity_of(caller, {"id": caller["conversation"], "agent": "build"})   # an ad-hoc session
    fork = oc_managers.identity_of({**caller, "conversation": "cc-fork0001-0000", "backend": "claude"},
                                   {"role": "worker", "labels": {"kind": "fork", "manager_session": "183"}})
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(adhoc))
    code, out = steer(steer_env)
    assert code == 1 and steer_env.host.sent == [] and steer_env.recorded == []
    assert (f"REFUSED: only a Manager may relay a ruling of Dan's, and {adhoc['label']} is not a Manager: send it as "
            "a message instead (--asks). Nothing sent.") in out
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(fork))                 # a Manager's fork: as its Manager
    code, out = steer(steer_env, session=None)
    assert code == 0 and steer_env.host.sent == [MESSAGE], out


def test_an_older_live_opencode_row_is_never_steered_instead(steer_env):
    eid, _ = conductor(steer_env)
    steer_env.sessions = [{"id": "ses_old1", "title": f"{PROG}-001 · x", "metadata": {"program": PROG}}]   # -001 live
    target, _, _, row = asyncio.run(oc_steer.resolve_conductor(PROG, None, steer_env.sessions))
    assert target["backend"] == "claude" and target["id"] == eid and int(row["number"]) == 2
    target, _, _, row = asyncio.run(oc_steer.resolve_conductor(PROG, eid[:11], steer_env.sessions))
    assert target["id"] == eid and row is None                                        # --sid cc- + 8 hex: exact router


OPEN_OPENCODE_ROW = ('    - number: 3\n      opencode_session_id: "ses_new3"\n      entry_action: resume\n'
                     '      human_present: false\n      authority: "[ap:AUTH01]"\n      state: running\n'
                     '      report: null\n      briefs: []\n')


def newer_open_opencode_row(env):
    """An open OpenCode row (-003) newer than the Claude Conductor (-002): R9 reads an open row only (a closed one is
    history, whatever its backend)."""
    env.wf.note = env.wf.note.replace("  sessions:\n", "  sessions:\n" + OPEN_OPENCODE_ROW, 1)


def test_opencode_down_still_reaches_a_claude_newest_row_but_never_past_an_opencode_one(steer_env, monkeypatch):
    eid, _ = conductor(steer_env)
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: env_meta(steer_env, silent=("opencode",)))   # down for Meta too
    target, *_ = asyncio.run(oc_steer.resolve_conductor(PROG, None, None, "connection refused"))
    assert target["id"] == eid
    newer_open_opencode_row(steer_env)                                         # an open OpenCode row is newest
    with pytest.raises(SystemExit) as e:
        asyncio.run(oc_steer.resolve_conductor(PROG, None, None, "connection refused"))
    assert "OpenCode unavailable" in str(e.value.code)


def test_a_conductor_mid_turn_is_steered_at_once_queued_then_delivered(steer_env):
    eid, rec = conductor(steer_env)
    rec.update(native_session_state="running", primary_turn_open=True)
    code, out = steer(steer_env, record=True)
    assert code == 0, out
    assert steer_env.host.steered == [MESSAGE] and steer_env.host.sent == []         # the host steer, not a Send
    assert out.index("⏳ queued") < out.index("✅ delivered") and "(mid-turn)" in out
    (args, _), = steer_env.recorded
    assert args[5] == "mid-turn → steered" and args[6].startswith("delivered: Claude received message")


def test_a_steer_still_queued_after_the_watch_exits_0_with_its_receipt_and_is_never_resent(steer_env):
    _, rec = conductor(steer_env)
    rec.update(native_session_state="running", primary_turn_open=True)
    steer_env.host.deliver_steers = False
    code, out = steer(steer_env, deliver_wait=0.0)
    assert code == 0, out
    mid = list(steer_env.host.receipts)[-1]                                   # the steer (the ignition came first)
    assert "queued, not yet delivered: it lands when the current command finishes" in out and mid in out
    assert steer_env.host.steered == [MESSAGE] and steer_env.host.methods().count("steer") == 1
    assert not steer_env.resumed


def test_a_steer_that_became_uncertain_is_reported_not_resent(steer_env):
    eid, rec = conductor(steer_env)
    rec.update(native_session_state="running", primary_turn_open=True)
    steer_env.host.deliver_steers = False
    real = steer_env.host.m_receipt

    def uncertain(execution_id, message_uuid):
        steer_env.host.receipts[message_uuid]["status"] = "uncertain"
        return real(execution_id, message_uuid)
    steer_env.host.m_receipt = uncertain
    code, out = steer(steer_env)
    assert code == 1 and "uncertain before delivery" in out and steer_env.host.methods().count("steer") == 1


def test_a_host_that_predates_the_steer_keeps_the_between_turns_rule(steer_env):
    _, rec = conductor(steer_env)
    rec.update(native_session_state="running", primary_turn_open=True)
    steer_env.host.health["implemented"] = ["send", "receipt", "state"]
    code, out = steer(steer_env)
    assert code == 1 and steer_env.host.sent == [] and steer_env.host.steered == []
    assert "NOT SENT" in out and "predates mid-turn steering" in out and "--queue" in out


def test_queue_watches_until_its_turn_ends_then_sends(steer_env):
    eid, rec = conductor(steer_env)
    rec.update(native_session_state="running", primary_turn_open=True)
    # state reads: the id check, the target, the queue's first look (still mid-turn), then its turn ends
    steer_env.host.sequence[eid] = [{}, {}, {}, {"native_session_state": "idle", "primary_turn_open": False}]
    code, out = steer(steer_env, queue=True, record=True)
    assert code == 0, out
    assert steer_env.host.sent == [MESSAGE]
    assert "held HERE" in out and "still mid-turn: working on its own turn" in out and "its turn is over" in out
    assert steer_env.recorded[0][0][5].startswith("mid-turn → sent when its turn ended (--queue")


def test_queue_gives_up_at_max_with_exit_2_and_nothing_sent(steer_env):
    _, rec = conductor(steer_env)
    rec.update(native_session_state="running", primary_turn_open=True)
    code, out = steer(steer_env, queue=True, max=0.0)
    assert code == 2 and steer_env.host.sent == [] and "Nothing sent" in out


@pytest.mark.parametrize("kind,expected", [("manager", 0), ("conductor", 2), ("worker", 2)])
def test_queue_deadline_is_clean_only_for_a_manager_notification(steer_env, monkeypatch, kind, expected):
    _eid, rec = conductor(steer_env)
    rec.update(primary_turn_open=True, native_session_state="running")
    monkeypatch.setattr(oc_steer, "identify", lambda: {"kind": kind, "conversation": "cc-caller", "program": PROG,
                                                     "label": "The caller"})
    code, out = steer(steer_env, queue=True, max=0, rules=False, asks=True)
    assert code == expected and not steer_env.host.sent
    assert "⏳ steer still waiting:" in out and "Nothing sent" in out


def test_a_turn_that_starts_between_look_and_send_is_never_delivered_twice(steer_env):
    eid, rec = conductor(steer_env)
    from claude_headless.errors import OWN_TURN_BUSY
    busy = oc_backend.SeatError("❌ Claude host send: RuntimeError: busy: the Manager is working on its own turn; "
                                "wait or interrupt", code=OWN_TURN_BUSY)
    steer_env.host.fail["send"] = busy                                       # refused, nothing delivered: steer instead
    code, out = steer(steer_env)
    assert code == 0 and "steering it instead" in out and steer_env.host.sent == []
    assert steer_env.host.steered == [MESSAGE]
    steer_env.host.steered.clear()
    rec.update(pending_message_uuids=[])                                     # that steer's turn has ended
    steer_env.host.fail["send"] = busy                                       # with --queue it watches again, then sends
    code, out = steer(steer_env, queue=True)
    assert code == 0 and "watching again" in out and steer_env.host.sent == [MESSAGE]
    steer_env.host.sent.clear()
    steer_env.host.health["implemented"] = ["send"]                          # a host before the steer: the old rule
    steer_env.host.fail["send"] = busy
    code, out = steer(steer_env)
    assert code == 1 and "NOT SENT" in out and "Re-run with --queue" in out and steer_env.host.sent == []


def test_a_collected_conductor_is_resumed_then_steered(steer_env):
    eid, rec = conductor(steer_env)
    rec.update(owner="gone", state="exited")
    before = len(steer_env.host.calls)
    code, out = steer(steer_env)
    assert code == 0, out
    methods = steer_env.host.methods()[before:]
    assert methods.index("resume") < methods.index("send") and steer_env.host.records[eid]["generation"] == 2
    assert "resumes the same conversation" in out and steer_env.host.sent == [MESSAGE]


def test_a_scheduled_recovery_is_superseded_and_said_so(steer_env):
    eid, rec = conductor(steer_env)
    rec.update(pending_recovery="rec-9")
    steer_env.host.recs[eid] = [{"recovery_id": "rec-9", "status": "scheduled", "reason": "terminal_error"}]
    code, out = steer(steer_env)
    assert code == 0 and "supersedes it" in out and steer_env.host.sent == [MESSAGE]


def test_refusals_nothing_a_wait_fixes(steer_env):
    eid, rec = conductor(steer_env)
    rec.update(pending_escalations=["inc-1"])
    code, out = steer(steer_env, queue=True)
    assert code == 1 and "seat resolve" in out and steer_env.host.sent == []
    rec.update(pending_escalations=[], owner="unknown", state="ownership_unknown")
    code, out = steer(steer_env)
    assert code == 1 and "ownership unknown" in out and steer_env.host.sent == []


def test_dry_run_sends_nothing_and_says_what_would_happen(steer_env):
    _, rec = conductor(steer_env)
    rec.update(native_session_state="running", primary_turn_open=True)
    code, out = steer(steer_env, dry_run=True, queue=True)
    assert code == 0 and "DRY RUN" in out and "wait here up to 3000s" in out and steer_env.host.sent == []
    code, out = steer(steer_env, dry_run=True)
    assert code == 0 and "steer it now: queued at once, delivered at its next tool step" in out
    assert steer_env.host.steered == []


# ------------------------------------------------------------------------------------ steering a Claude worker

def worker(env, n=7, **kw) -> str:
    fields = dict(role="worker", program=PROG, socket="[ap:SOCK01]", primary_turn_open=False, last_input_uuid="m1",
                  owning_conductor=eid_of(99), labels={"kind": "seat", "quick": True, "title": f"{PROG} ⚡ worker"})
    rec = live(n, **{**fields, **kw})
    env.host.records[rec["execution_id"]] = rec
    return rec["execution_id"]


def test_a_busy_claude_worker_is_steered_mid_turn_without_force(steer_env):
    wid = worker(steer_env, native_session_state="running", primary_turn_open=True)
    code, out = steer(steer_env, sid=wid, record=True)
    assert code == 0, out
    assert len(steer_env.host.steered) == 1 and oc_steer.WORKER_REMINDER in steer_env.host.steered[0]
    assert "✅ delivered" in out and steer_env.host.sent == []
    assert steer_env.recorded[0][1] == {"worker_socket": "[ap:SOCK01]", "is_worker": True}


def test_queue_on_a_busy_worker_needs_force_and_a_withheld_worker_is_not_sent(steer_env):
    wid = worker(steer_env, native_session_state="running", primary_turn_open=True)
    code, out = steer(steer_env, sid=wid, queue=True)
    assert code == 1 and "its run's end" in out and "add --force" in out
    steer_env.host.records[wid].update(setting_control_pending=True)
    code, out = steer(steer_env, sid=wid)
    assert code == 1 and "NOT SENT" in out and "settings readback" in out and "oc.sh seat resume" in out
    assert steer_env.host.sent == [] and steer_env.host.steered == []


def test_a_busy_worker_inside_a_native_retry_is_still_steered(steer_env):
    wid = worker(steer_env, native_session_state="running", primary_turn_open=True, native_retry_active=True)
    code, out = steer(steer_env, sid=wid)
    assert code == 0, out
    assert len(steer_env.host.steered) == 1 and steer_env.host.sent == []


def test_an_idle_claude_worker_is_refused_unless_force_and_its_socket_places_the_record(steer_env):
    wid = worker(steer_env)
    code, out = steer(steer_env, sid=wid)
    assert code == 1 and "the worker is idle" in out and steer_env.host.sent == []
    code, out = steer(steer_env, sid=wid, force=True, record=True)
    assert code == 0, out
    assert oc_steer.WORKER_REMINDER in steer_env.host.sent[0]
    assert steer_env.recorded[0][1] == {"worker_socket": "[ap:SOCK01]", "is_worker": True}


def test_batch_relay_to_the_allocator_by_page_goes_to_its_holder_now(steer_env, tmp_path, monkeypatch):
    """A batch's answer line naming the allocator's page is delivered by Seats to the role's holder now; a
    predecessor's page redirects to the holder, never waking the retired session."""
    import oc_inbox_agent
    from engine.seats import Seats
    from test_engine_seats import wired

    page, prior_page = "[ap:ALLOC2]", "[ap:ALLOC1]"
    wid = worker(steer_env, program=None, socket=None, native_session_state="idle")
    prior = worker(steer_env, n=6, program=None, socket=None, native_session_state="idle")
    s, backend = wired()
    s.hand_over("allocator", to=prior, page=prior_page, tell=False)    # Allocator-001
    s.hand_over("allocator", to=wid, page=page, tell=False)            # Allocator-002 holds it now
    monkeypatch.setattr(Seats, "open", classmethod(lambda cls, roles=None: s))   # the steer's Seats: this store, this Door

    def relay(target):
        return oc_inbox_agent.relay_send(target=target, sid=None, text=STEER_TEXT, kind="writes", under=None,
                                         number="316", via="Inbox-005", state_dir=tmp_path)

    message = (f"Manager-Session-316 writes: {STEER_TEXT} (from Manager-Session-316 via Inbox-005, not Dan; reply "
               f"with oc.sh steer --manager)")
    rc, out = relay(prior_page)
    assert rc == 0 and "is Allocator-001's page (handed over" in out and "delivered to the allocator" in out, out
    assert [(m["session"], m["message"]) for m in backend.sent] == [(wid, message)]
    rc, out = relay(page)
    assert rc == 0 and "delivered" in out, out
    assert [(m["session"], m["message"]) for m in backend.sent] == [(wid, message), (wid, message)]
    assert steer_env.host.sent == [] and steer_env.recorded == [] and steer_env.resumed == []


def test_a_claude_seat_started_by_oc_seat_dispatch_is_steered_as_a_worker(steer_env):
    # what start_dispatch_claude launches: host role `worker`, labels kind seat · fresh · seat_role, a socket
    wid = worker(steer_env, n=8, socket="[ap:SOCK02]",
                 labels={"kind": "seat", "fresh": True, "seat_role": "worker", "title": f"{PROG} ▸ worker · U3"})
    code, out = steer(steer_env, sid=wid)
    assert code == 1 and "the worker is idle" in out and steer_env.host.sent == []
    code, out = steer(steer_env, sid=wid, force=True, record=True)
    assert code == 0, out
    assert oc_steer.WORKER_REMINDER in steer_env.host.sent[0]
    assert steer_env.recorded[0][1] == {"worker_socket": "[ap:SOCK02]", "is_worker": True}


def test_a_claude_worker_waiting_on_its_helper_in_background_takes_the_steer(steer_env):
    wid = worker(steer_env, native_session_state="running", background_tasks={"t": {}})
    code, out = steer(steer_env, sid=wid, no_reminder=True)
    assert code == 0 and steer_env.host.sent == [MESSAGE] and f"STEER → worker [ap:SOCK01] in {PROG} ({wid})" in out


# ------------------------------------------------------------------------------------ steering a Manager conversation

def managers(env, monkeypatch, *, current="260", older="259") -> dict[str, str]:
    """Fake Manager conversations and directory: current and older primaries, another older primary, open and closed
    sub-sessions → {number: execution id}. Defaults are current 260 and older 259."""
    import oc_managers
    ids, convs = {}, {}
    for n, num in ((21, current), (22, "260-a"), (23, "258-b"), (24, older), (25, "258"), (26, "259-a")):
        rec = live(n, role="Manager", primary_turn_open=False, last_input_uuid="m1", socket=None,
                   labels={"title": f"Manager-Session-{num}"})
        env.host.records[rec["execution_id"]] = rec
        ids[num] = rec["execution_id"]
        convs[rec["execution_id"]] = {"id": rec["execution_id"], "backend": "claude", "numbers": [num], "title": "",
                                      "status": "idle", "busy": False, "active_at": n}
    pages = oc_common.sub_session_pages([
        {"name": "[ap:PG260A] 🟢 Sub-session 260-a · Residue + Board", "uuid": "u-260a"},
        {"name": "[ap:PG258B] 🔚 Sub-session 258-b · Residue + Board", "uuid": "u-258b"},
        {"name": "[ap:PG259A] 🔚 Sub-session 259-a · Residue + Board", "uuid": "u-259a"}])
    state = oc_managers.assemble((int(current), {"uuid": f"dock-{current}-0000"}), pages, convs,
                                 {"claude": True, "opencode": True},
                                 {"conversation": None, "backend": None, "manager": None, "numbers": []})

    async def fixed(**k):
        return state
    monkeypatch.setattr(oc_managers, "manager_state", fixed)
    real_read = env.wf.read_note

    async def read_note(handle):
        if handle == "u-258b":
            return "page", "- **Sub-Dock:** `5ab0d0c0-0000-4000-8000-000000000258` (Manager-Session-258-b)"
        return await real_read(handle)
    monkeypatch.setattr(env.wf, "read_note", read_note)
    return ids


def test_a_sub_session_steers_the_current_manager_labelled_as_itself(steer_env, monkeypatch):
    ids = managers(steer_env, monkeypatch)
    code, out = steer(steer_env, program=None, manager="260", session="260-a", rules=False, asks=True, record=True)
    assert code == 0, out
    assert steer_env.host.sent == [f"Manager-Session-260-a writes: {STEER_TEXT} (from Manager-Session-260-a, not Dan; "
                                   "reply with oc.sh steer --manager 260-a)"]
    assert "Dan writes" not in out and f"STEER → Manager-Session-260 ({ids['260']})" in out
    assert "acknowledged" in out and "🛎️" not in out and not steer_env.resumed
    (args, kwargs), = steer_env.recorded
    assert args[3] == ids["260"] and kwargs["parent"] == "dock-260-0000"
    assert kwargs["name"].startswith("📨 Steer · for Manager-Session-260 · from Manager-Session-260-a")
    assert "📨 recorded under Manager-Session-260's Dock dock-260" in out


def test_the_current_manager_tells_a_closed_sub_session_to_reopen(steer_env, monkeypatch):
    managers(steer_env, monkeypatch)
    code, out = steer(steer_env, program=None, manager="258-b", session="260", record=True)
    assert code == 0, out
    message, = steer_env.host.sent
    assert message.startswith("Dan rules: You are sub-session 258-b, and your page [ap:PG258B] is 🔚 closed. Reopen")
    assert message.endswith(f"{STEER_TEXT}\n\n(relayed by Manager-Session-260; reply with oc.sh steer --manager 260)")
    assert steer_env.recorded[0][1]["parent"] == "5ab0d0c0-0000-4000-8000-000000000258"   # its sub-Dock


@pytest.mark.parametrize("sender, target", [
    ("258-b", "259-a"), ("260-a", "258-b"), ("259", "258-b"),
])
def test_other_managers_reach_closed_sub_sessions_with_status_but_no_reopen_instruction(steer_env, monkeypatch,
                                                                                       sender, target):
    managers(steer_env, monkeypatch)
    code, out = steer(steer_env, program=None, manager=target, session=sender, rules=False, asks=True)
    assert code == 0, out
    message, = steer_env.host.sent
    assert message.startswith(f"Manager-Session-{sender} writes: You are sub-session {target}, and your page ")
    assert f"is 🔚 closed.\n\n{STEER_TEXT}" in message and "Reopen" not in message
    assert f"STEER → Manager-Session-{target} (" in out
    assert message.endswith(f"(from Manager-Session-{sender}, not Dan; reply with oc.sh steer --manager {sender})")


@pytest.mark.parametrize("sender, target", [
    ("259", "260"), ("260", "259"), ("259", "258"), ("260-a", "259"), ("258-b", "259"),
])
def test_managers_reach_current_and_older_primaries_with_honest_labels(steer_env, monkeypatch, sender, target):
    managers(steer_env, monkeypatch)
    code, out = steer(steer_env, program=None, manager=target, session=sender, rules=False, asks=True)
    assert code == 0 and "acknowledged" in out, out
    message, = steer_env.host.sent
    assert message.startswith(f"Manager-Session-{sender} writes: ")
    assert message.endswith(f"(from Manager-Session-{sender}, not Dan; reply with oc.sh steer --manager {sender})")
    if target != "260":
        assert f"You are Manager-Session-{target}, no longer the current Manager; Manager-Session-260 is current." in message
        assert f"STEER → Manager-Session-{target} (" in out
    else:
        assert message == (f"Manager-Session-{sender} writes: {STEER_TEXT} "
                           f"(from Manager-Session-{sender}, not Dan; reply with oc.sh steer --manager {sender})")


def test_manager_300_can_message_301_while_301_is_current(steer_env, monkeypatch):
    ids = managers(steer_env, monkeypatch, current="301", older="300")
    state = asyncio.run(oc_managers.manager_state())
    state["caller"] = {"conversation": ids["300"], "backend": "claude", "manager": True, "kind": "manager",
                       "numbers": ["300"]}
    code, out = steer(steer_env, program=None, manager="301", session="300", rules=False, asks=True)
    assert code == 0 and "acknowledged" in out and "REFUSED" not in out, out
    assert steer_env.host.sent == [f"Manager-Session-300 writes: {STEER_TEXT} (from Manager-Session-300, not Dan; "
                                   "reply with oc.sh steer --manager 300)"]


def test_an_older_primarys_record_lands_in_its_own_dock_not_the_current_one(steer_env, monkeypatch):
    ids = managers(steer_env, monkeypatch)
    reads = []

    async def children(wf, handle):
        reads.append(handle)
        return {}, [{"name": "Manager-Session-260 #wfy-ns--local", "uuid": "dock-260-0000"},
                    {"name": "Manager-Session-259 #wfy-ns--local", "uuid": "dock-259-0000"}]
    monkeypatch.setattr(oc_steer, "cached_children", children)
    code, out = steer(steer_env, program=None, manager="259", session="260", rules=False, asks=True, record=True)
    assert code == 0, out
    assert reads == [oc_managers.MANAGER_SESSIONS_DOCK]
    (args, kwargs), = steer_env.recorded
    assert args[3] == ids["259"] and kwargs["parent"] == "dock-259-0000"
    assert "recorded under Manager-Session-259's Dock dock-259" in out


@pytest.mark.parametrize("unreadable", [False, True])
def test_an_unavailable_older_dock_never_borrows_the_current_dock(steer_env, monkeypatch, unreadable):
    managers(steer_env, monkeypatch)

    async def children(wf, handle):
        if unreadable:
            raise RuntimeError("Workflowy unavailable")
        return {}, [{"name": "Manager-Session-260 #wfy-ns--local", "uuid": "dock-260-0000"}]
    monkeypatch.setattr(oc_steer, "cached_children", children)
    state = asyncio.run(oc_managers.manager_state())
    parent, where = asyncio.run(oc_steer.manager_record_home(state, oc_managers.classify(state, "259")))
    assert parent is None and where == "Manager-Session-259's Dock ?"
    code, out = steer(steer_env, program=None, manager="259", session="260", rules=False, asks=True)
    assert code == 0 and len(steer_env.host.sent) == 1, out


def test_manager_targets_still_need_a_conversation_and_refuse_folded_pages(steer_env, monkeypatch):
    managers(steer_env, monkeypatch)
    state = asyncio.run(oc_managers.manager_state())
    state["conversations"] = {cid: c for cid, c in state["conversations"].items() if c["numbers"] != ["259-a"]}
    code, out = steer(steer_env, program=None, manager="259-a", session="258-b")
    assert code == 1 and "no conversation carries Manager-Session-259-a" in out
    code, out = steer(steer_env, program=None, manager="257-z", session="260")
    assert code == 1 and "a folded page cannot be reopened" in out
    assert steer_env.host.sent == [] and steer_env.host.steered == []


def test_a_manager_sid_meets_the_same_rules_and_still_refuses_yourself(steer_env, monkeypatch):
    ids = managers(steer_env, monkeypatch)
    code, out = steer(steer_env, sid=ids["260"], session="260")              # --sid on a Manager: the same rules
    assert code == 1 and "Manager-Session-260 is you" in out
    code, out = steer(steer_env, sid=ids["260"], session="258-b")
    assert code == 0 and steer_env.host.sent[0].endswith("(relayed by Manager-Session-258-b; reply with oc.sh steer "
                                                          "--manager 258-b)")


def test_a_manager_mid_turn_is_steered_at_its_next_tool_step_and_a_dry_run_sends_nothing(steer_env, monkeypatch):
    ids = managers(steer_env, monkeypatch)
    steer_env.host.records[ids["260-a"]].update(native_session_state="running", primary_turn_open=True)
    code, out = steer(steer_env, program=None, manager="260-a", session="260", dry_run=True, record=True)
    assert code == 0 and "DRY RUN" in out and "record: in sub-session 260-a's page [ap:PG260A]" in out
    assert steer_env.host.steered == [] and steer_env.recorded == []
    code, out = steer(steer_env, program=None, manager="260-a", session="260")
    assert code == 0 and "✅ delivered" in out and len(steer_env.host.steered) == 1 and steer_env.host.sent == []
    assert oc_steer.claude_gate(steer_env.host.records[ids["260-a"]])[0] == "refuse"   # only the --manager path


def test_app_launched_manager_with_typed_session_names_is_reachable_by_primary_and_cc_id(steer_env, tmp_path, monkeypatch):
    """P19: a running App-launched Manager (labels=None on host) with typed SessionNames.manager_session
    resolves through real oc_managers.read_conversations -> oc_doorbells.manager_scopes and accepts steers
    addressed via both --manager primary and --manager cc-…."""
    import sys
    sys.path.append(str(oc_managers.REPO / "transcription-pane"))
    from claude_launch import SessionNames
    uid = "3f550099-d7c8-4117-bd31-bbfa42d54b45"
    eid = "cc-" + uid
    store = SessionNames(tmp_path / "session-names.json", tmp_path / "session-names.lock")
    store.set(uid, "Manager-Session-363", manager_session="363")
    steer_env.host.records[eid] = {
        "execution_id": eid, "native_uuid": uid, "role": "Manager", "owner": "host", "state": "ready",
        "labels": None, "first_launched_at": 100.0, "last_activity_at": 200.0, "native_session_state": "idle",
        "primary_turn_open": False, "generation": 1,
    }
    monkeypatch.setattr(oc_managers, "_pane_readers",
                        lambda notes: (store.all(), lambda path: None, store.manager_sessions()))
    import oc_client
    monkeypatch.setattr(oc_client, "oc_list", lambda *a, **k: [])
    monkeypatch.setattr(oc_client, "oc_get", lambda *a, **k: {})
    monkeypatch.setattr(oc_managers, "read_inbox_agent", lambda: {"status": "stopped", "session": None, "reason": "none"})
    monkeypatch.setattr(oc_managers, "adopt_primary", lambda *a, **k: None)
    monkeypatch.setattr(oc_managers, "elect_watch", lambda *a, **k: None)
    monkeypatch.setattr(oc_managers, "read_standing", lambda *a, **k: {"roles": {}, "keeper": None})
    monkeypatch.setattr(oc_managers, "read_allocator", lambda *a, **k: {"status": "stopped"})

    async def pages():
        return (363, {"uuid": "c2ec67d2-fa1c-44dd-a02b-3a77c6515d30"}), []
    monkeypatch.setattr(oc_managers, "read_pages", pages)
    real_read_convs = oc_managers.read_conversations
    monkeypatch.setattr(oc_managers, "read_conversations", lambda: real_read_convs(records=[steer_env.host.records[eid]]))
    conductor_who = {"conversation": "cc-cond0001-0000-4000-8000-000000000001", "backend": "claude",
                     "manager": False, "kind": "conductor", "program": PROG, "conductor_n": 3,
                     "label": f"Conductor -003 of {PROG}", "reply": f'oc.sh steer "{PROG}"', "numbers": []}
    for var in ("AGY_CONTEXT_EXECUTION_ID", "CC_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(oc_steer, "identify", lambda: conductor_who)
    monkeypatch.setattr(oc_managers, "caller_identity", lambda *a, **k: conductor_who)
    code_p, out_p = steer(steer_env, program=None, manager="primary", session=None, rules=False, asks=True)
    assert code_p == 0 and "acknowledged" in out_p, out_p
    steer_env.host.records[eid]["pending_message_uuids"] = []
    code_id, out_id = steer(steer_env, program=None, manager=eid, session=None, rules=False, asks=True)
    assert code_id == 0 and "acknowledged" in out_id, out_id
    assert len(steer_env.host.sent) == 2


@pytest.mark.parametrize("ends_while_waiting", [False, True])
def test_expiry_notice_does_not_reopen_an_ended_manager(steer_env, monkeypatch, ends_while_waiting):
    ids = managers(steer_env, monkeypatch)
    record = steer_env.host.records[ids["260"]]
    ended = {**record, "owner": "gone", "state": "exited"}
    if ends_while_waiting:
        record.update(primary_turn_open=True, native_session_state="running")
        monkeypatch.setattr(oc_steer, "claude_queue", lambda *a, **k: ("resume", "ended", ended))
    else:
        record.update(ended)
    options = dict(program=None, manager="260", session="260-a", rules=False, asks=True, queue=True)
    code, out = steer(steer_env, live_recipient_only=True, **options)
    assert code == 1 and "does not reopen" in out
    assert not steer_env.host.sent and "resume" not in steer_env.host.methods()
    # The private flag does not change ordinary Manager steering.
    record.update(ended)
    code, out = steer(steer_env, **options)
    assert code == 0, out
    assert steer_env.host.methods().count("resume") == 1 and len(steer_env.host.sent) == 1


# ------------------------------------------------------------------------------------ the seal, both backends

def test_a_seal_refused_for_a_busy_claude_seat_names_the_hosts_own_reasons(env, monkeypatch):
    """Program Core decides which member is busy (test_oc_seal); the refusal's words for a busy Claude member are the
    host's own, read from its record (oc_claude.busy_reasons), a scheduled recovery's cancel line included; a host that
    does not answer then leaves the verdict standing without them."""
    eid, rec = conductor(env)
    seat = live(11, role="worker", program=PROG, owning_conductor=eid, last_input_uuid="m1",
                native_session_state="running")
    env.host.records[seat["execution_id"]] = seat
    member = SimpleNamespace(id=seat["execution_id"], backend="claude")
    assert "native turn running" in oc_seal._why_busy(member)
    seat.update(native_session_state="idle", pending_recovery="rec-3")       # a recovery would wake it later
    assert "seat cancel" in oc_seal._why_busy(member) and "rec-3" in oc_seal._why_busy(member)
    assert oc_seal._why_busy(SimpleNamespace(id="ses_x", backend="opencode")) == ""

    def absent(*a, **k):
        raise oc_backend.SeatError("❌ no Claude host", oc_backend.EXIT_NO_HOST)
    monkeypatch.setattr(oc_claude, "connect", absent)
    assert oc_seal._why_busy(member) == ""


# ------------------------------------------------------------------------------------ the preflight

def run_report(fn, *a, **k) -> tuple[oc_preflight.Report, str]:
    r, out = oc_preflight.Report(), io.StringIO()
    with redirect_stdout(out):
        fn(r, *a, **k)
    return r, out.getvalue()


def prior(env, sessions=(), *, status_ok=True, status=None, who=None) -> tuple[oc_preflight.Report, str]:
    rows = oc_common.registry_rows(env.wf.note)
    r, out = oc_preflight.Report(), io.StringIO()
    with redirect_stdout(out), patch.object(oc_managers, "caller_identity", return_value=who or UNKNOWN):
        asyncio.run(oc_preflight.prior_session(r, PROG, rows, model=None, oc_up=True, by_id={s["id"]: s for s in sessions},
                                               sessions=list(sessions), status_ok=status_ok, status=status or {}))
    return r, out.getvalue()


@pytest.mark.parametrize("backend", ["opencode", "claude"])
def test_preflight_own_live_conductor_is_a_note_and_is_not_counted(env, backend):
    if backend == "claude":
        sid, rec = conductor(env)
        rec.update(native_session_state="running", primary_turn_open=True)
        number, sessions, status = 2, [], {}
    else:
        sid, number = "ses_old1", 1
        env.wf.note = env.wf.note.replace("state: stopped", "state: running")
        sessions = [{"id": sid, "metadata": {"kind": "conductor", "program": PROG, "conductor_n": 1}}]
        env.sessions, status = sessions, {sid: "busy"}
    who = {"kind": "conductor", "program": PROG.lower(), "conversation": sid}
    r, out = prior(env, sessions, status=status, who=who)
    assert r.fail == 0, out
    assert out.count(f"prior conductor -{number:03d} is the caller (this program's own Conductor): not counted") == 1
    assert "❌" not in out


@pytest.mark.parametrize("change", [{"kind": "worker"}, {"program": "[ap:OTHER1]"}, {"conversation": "ses_someone"}])
def test_preflight_does_not_exempt_anyone_else_from_the_busy_prior_check(env, change):
    sid, rec = conductor(env)
    rec.update(native_session_state="running", primary_turn_open=True)
    who = {"kind": "conductor", "program": PROG, "conversation": sid, **change}
    r, out = prior(env, who=who)
    assert r.fail == 1 and "not counted" not in out and "❌ prior conductor -002" in out


def test_preflight_own_row_still_counts_an_older_busy_conductor(env):
    sid, rec = conductor(env)
    rec.update(native_session_state="running", primary_turn_open=True)
    old = {"id": "ses_old1", "metadata": {"kind": "conductor", "program": PROG, "conductor_n": 1}}
    env.sessions = [old]
    r, out = prior(env, [old], status={"ses_old1": "busy"},
                   who={"kind": "conductor", "program": PROG, "conversation": sid})
    assert r.fail == 1 and "not counted" in out and "older conductor registry -001 ses_old1 still running" in out


def test_the_preflights_prior_conductor_is_metas_answer_and_unknown_past_an_unreadable_newer_row(steer_env, monkeypatch):
    """C5: the prior Conductor is Meta's acting Conductor (the real Meta over the env, on a thread), asked idle on the
    host; with OpenCode silent and an OpenCode row newer than the Claude one, it is UNKNOWN, a failure, never the
    older Claude row."""
    eid, _ = conductor(steer_env)
    old = {"id": "ses_old1", "title": f"{PROG}-001 · x", "metadata": {"program": PROG}}
    steer_env.sessions = [old]
    r, out = prior(steer_env, [old])
    assert r.fail == 0, out
    assert f"prior conductor -002 {eid} (Claude Code)" in out
    newer_open_opencode_row(steer_env)                                         # an open OpenCode row is newest
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: env_meta(steer_env, silent=("opencode",)))
    r, out = prior(steer_env, [old])
    assert r.fail >= 1 and "prior conductor session" in out and "UNKNOWN: row -003 (ses_new3)" in out, out
    assert f"prior conductor -002 {eid}" not in out


def test_a_claude_cast_row_must_name_its_level_and_be_admitted(monkeypatch):
    r, out = run_report(oc_preflight.thinking_level_check, "cast impl · opus55", "opus55", "", seat=False)
    assert r.fail == 1 and "NOT NAMED (Claude Code)" in out and r.claude == ["cast impl · opus55"]
    r, out = run_report(oc_preflight.thinking_level_check, "cast impl · opus55", "opus55", "xhigh", seat=False)
    assert r.fail == 0 and "→ Claude Code on Max" in out and "claude-opus-5-5 · xhigh" in out
    r, out = run_report(oc_preflight.thinking_level_check, "cast spec · fable51", "fable51", "high", seat=False)
    assert r.fail == 0 and "→ Claude Code on Max" in out and "claude-fable-5-1 · high" in out   # Fable on Max
    r, out = run_report(oc_preflight.thinking_level_check, "cast spec · fable52-xhigh", "fable52-xhigh", "xhigh", seat=False)
    assert r.fail == 0 and "→ Claude Code on Max" in out and "claude-fable-5-2 · xhigh" in out
    r, out = run_report(oc_preflight.thinking_level_check, "cast audit · opus55-or", "opus55-or", "", seat=False)
    assert r.fail == 0 and r.claude == [] and "NOT NAMED" in out               # OpenRouter twin: OpenCode, a note
    monkeypatch.setenv("OC_CLAUDE_BACKEND", "opencode")
    r, out = run_report(oc_preflight.thinking_level_check, "helpers", "quick-opus55-high", "high", seat=True)
    assert r.fail == 1 and "exists only in Claude Code" in out


def test_the_conductor_model_routes_and_needs_a_level():
    r, out = run_report(oc_preflight.conductor_route, "anthropic/claude-opus-5-5", None)
    assert r.fail == 1 and "no thinking level" in out and r.claude
    r, out = run_report(oc_preflight.conductor_route, "anthropic/claude-opus-5-5", "xhigh")
    assert r.fail == 0 and "Claude Code on Max" in out
    r, out = run_report(oc_preflight.conductor_route, "openai/gpt-6.1-sol", "high")
    assert r.fail == 0 and r.claude == [] and "runs on OpenCode" in out


def test_the_claude_host_and_the_quota_guard(tmp_path, monkeypatch):
    host = FakeHost(tmp_path)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)

    def checked() -> tuple[oc_preflight.Report, str]:
        r = oc_preflight.Report()
        r.claude.append("cast impl · opus55")
        out = io.StringIO()
        with redirect_stdout(out):
            oc_preflight.check_claude_host(r)
        return r, out.getvalue()
    r, out = checked()
    assert r.fail == 0 and "✅ Claude host" in out and "✅ Max quota guard admits a launch" in out
    frame = {"status": "allowed", "unifiedWindows": {"seven_day": {"utilization": .98, "resetsAt": 4_000_000_000}}}
    host.records[eid_of(3)] = live(3, last_rate_limit_info=frame, last_rate_limit_cursor="id:4")
    r, out = checked()
    assert r.fail == 1 and "❌ Max quota guard" in out and "seven-day" in out

    def absent(*a, **k):
        raise oc_backend.SeatError("❌ no Claude host at /x (FileNotFoundError)", oc_backend.EXIT_NO_HOST)
    monkeypatch.setattr(oc_claude, "connect", absent)
    r, out = checked()
    assert r.fail == 1 and "❌ Claude host" in out


def test_a_missing_claude_host_is_unknown_and_the_preflight_read_stays_fast(monkeypatch, tmp_path):
    """§10.3: a preflight is a report — one fast attempt, never a host restart's wait — and a missing socket is
    UNKNOWN, so a Claude-bound row is "cannot say", never idle (a live Conductor can outlive its host)."""
    seen = []

    def absent(*args, **kw):
        seen.append(kw)
        raise oc_backend.SeatError("❌ no Claude host at /x (FileNotFoundError)", oc_backend.EXIT_NO_HOST)

    monkeypatch.setattr(oc_claude, "connect", absent)
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(tmp_path / "never-created" / "host.sock"))
    rows = [{"number": 1, "execution": {"backend": "claude", "id": "cc-00000000-0000-0000-0000-000000000001"}}]
    found = oc_preflight.other_busy_conductors(rows, None, {}, True, {})
    assert found and "(Claude Code)" in found[0][0] and "cannot say" in found[0][1]
    r = oc_preflight.Report()
    r.claude.append("cast impl · opus55")
    out = io.StringIO()
    with redirect_stdout(out):
        oc_preflight.check_claude_host(r)
    assert r.fail == 1 and "Claude host" in out.getvalue()
    assert [kw.get("wait") for kw in seen] == [False, False]


def test_an_older_running_conductor_of_either_backend_is_found(env):
    eid, rec = conductor(env)
    rows = oc_common.registry_rows(env.wf.note)
    by_id = {"ses_old1": {"id": "ses_old1"}}
    newest = next(r for r in rows if int(r["number"]) == 2)
    older = next(r for r in rows if int(r["number"]) == 1)
    found = oc_preflight.other_busy_conductors(rows, newest, by_id, True, {"ses_old1": "busy"})
    assert [label for label, _ in found] == ["registry -001 ses_old1"]
    rec.update(background_tasks={"t": {}})                                   # the Claude row is the older one now
    found = oc_preflight.other_busy_conductors(rows, older, by_id, True, {})
    assert found and "(Claude Code)" in found[0][0] and "background task" in found[0][1]


@pytest.mark.parametrize("native", ["idle", "running", "requires_action"])
def test_preflight_warns_for_stopped_background_waits_but_keeps_open_turn_failures(env, capsys, native):
    eid, rec = conductor(env)
    rec.update(native_session_state=native, background_tasks={"wait-a": {}, "wait-b": {}})
    assert launch(self_resume=True)[0] == 0
    rows = oc_common.registry_rows(env.wf.note)
    newest = rows[-1]
    capsys.readouterr()

    assert oc_preflight.other_busy_conductors(rows, newest, {}, True, {}) == []
    assert capsys.readouterr().out == (
        f"⚠️ registry row -002 Claude Conductor {eid} has only 2 background task(s) (wait-a, wait-b); "
        f"its own turn is closed; successor -003 ({oc_binding.row_session_id(newest)}) owns its workers\n")

    rec.update(native_session_state="running", primary_turn_open=True)
    found = oc_preflight.other_busy_conductors(rows, newest, {}, True, {})
    assert len(found) == 1 and eid in found[0][0] and "native turn running" in found[0][1]
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("extra", [
    {"pending_message_uuids": ["accepted-input"]},
    {"pending_recovery": "recovery-1"},
    {"native_retry_active": True},
    {"native_queued_turns": 1},
    {"native_wake_pending": True},
    {"owner": "unknown", "state": "ownership_unknown"},
])
def test_stopped_background_waits_do_not_hide_other_existing_busy_reasons(env, capsys, extra):
    eid, rec = conductor(env)
    assert launch(self_resume=True)[0] == 0
    rec.update(background_tasks={"wait-a": {}}, **extra)
    rows = oc_common.registry_rows(env.wf.note)
    capsys.readouterr()

    found = oc_preflight.other_busy_conductors(rows, rows[-1], {}, True, {})
    assert len(found) == 1 and eid in found[0][0]
    assert capsys.readouterr().out == ""


# ------------------------------------------------------------------------------------ the host gap (warm restart)

class QueueHost:
    """The host behind oc_steer.claude_queue: scripted answers, and every call's transport policy recorded."""

    def __init__(self, answers):
        self.answers, self.calls, self.health = list(answers), [], {}

    def call(self, method, **params):
        self.calls.append((method, params))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def host_gap() -> oc_backend.SeatError:
    """The exact refusal a host restart gives a fast lap: no socket to connect to, nothing written."""
    return oc_backend.SeatError("❌ no Claude host at /tmp/x/host.sock (FileNotFoundError)", oc_backend.EXIT_NO_HOST)


def turn(open_: bool) -> dict:
    return live(1, role="conductor", last_input_uuid="m1", primary_turn_open=open_,
                native_session_state="running" if open_ else "idle")


def test_a_queue_lap_is_one_fast_attempt_and_a_gap_ends_unknown_not_a_turn():
    host = QueueHost([host_gap()])
    out = []
    got = oc_steer.claude_queue(host, live(1)["execution_id"], deadline=0.0, out=out.append, sleep=lambda s: None)
    assert got[0] == "unknown" and "no Claude host" in got[1] and got[2] == {}
    assert [(method, params.get("wait")) for method, params in host.calls] == [("state", False)]
    assert any("UNKNOWN" in line and "held HERE" in line for line in out)


def test_a_reader_gap_on_a_queue_lap_is_a_gap_never_a_verdict_or_a_resend():
    """Items 92-93: an observer's ReaderUnavailable (UNKNOWN, not lost: a read never ran) is a host gap here."""
    reader_gap = oc_backend.SeatError("❌ Claude host state: its Reader is unavailable (ReaderUnavailable: busy); "
                                      "nothing was read", oc_backend.EXIT_UNKNOWN, lost=False)
    assert oc_steer._host_gap(reader_gap)
    host = QueueHost([reader_gap])
    out = []
    got = oc_steer.claude_queue(host, live(1)["execution_id"], deadline=0.0, out=out.append, sleep=lambda s: None)
    assert got[0] == "unknown" and "Reader is unavailable" in got[1] and got[2] == {}
    assert [method for method, _ in host.calls] == ["state"]
    host = QueueHost([reader_gap, turn(False)])
    got = oc_steer.claude_queue(host, live(1)["execution_id"], deadline=1e12, out=out.append, sleep=lambda s: None)
    assert got[0] == "open" and [method for method, _ in host.calls] == ["state", "state"]


def test_a_queue_watch_crosses_a_host_restart_inside_its_own_max():
    host = QueueHost([host_gap(), turn(True), turn(False)])
    out = []
    got = oc_steer.claude_queue(host, live(1)["execution_id"], deadline=1e12, out=out.append, sleep=lambda s: None)
    assert got[0] == "open" and got[2]["primary_turn_open"] is False
    assert any("does not answer" in line for line in out) and any("answers again" in line for line in out)
    assert len(host.calls) == 3 and all(params.get("wait") is False for _, params in host.calls)


def test_a_queue_gap_that_never_clears_is_unknown_and_sends_nothing(steer_env, monkeypatch):
    eid, rec = conductor(steer_env)
    rec.update(native_session_state="running", primary_turn_open=True)
    monkeypatch.setattr(oc_steer, "claude_queue", lambda *a, **k: ("unknown", "no host", {}))
    code, out = steer(steer_env, queue=True, max=1.0)
    assert code == oc_backend.EXIT_UNKNOWN and steer_env.host.sent == [] and steer_env.host.steered == []
    assert "UNKNOWN" in out and "NOTHING SENT" in out and "never handed to the host" in out


def test_claude_target_waits_out_a_host_restart(steer_env, monkeypatch):
    eid, _ = conductor(steer_env)
    seen = {}
    fake = steer_env.host

    def connect(*args, **kw):
        seen.update(kw)
        return fake

    monkeypatch.setattr(oc_claude, "connect", connect)
    target = oc_steer.claude_target(eid)
    assert target["id"] == eid and target["host"] is fake
    assert seen == {"require_seats": False, "wait": True}


# ------------------------------------------------------- only_if_idle passed through (oc_ask's question, piece 5)

class SendOnly:
    """A host that takes one Send: `health` decides whether it advertises send_only_if_idle; `refuse` is raised."""

    def __init__(self, tmp_path, health, refuse=None):
        self.socket_path, self.health, self.refuse, self.sends = tmp_path / "h.sock", health, refuse, []

    def call(self, method, *, wait=None, **params):
        assert method == "send"
        self.sends.append(params)
        if self.refuse:
            raise self.refuse
        return {"message_uuid": params["mid"], "acknowledged": True}


def test_deliver_and_claude_send_pass_only_if_idle_only_to_a_host_that_advertises_it(tmp_path):
    old, new = SendOnly(tmp_path, {}), SendOnly(tmp_path, {"send_only_if_idle": 1})
    oc_claude.deliver(old, "cc-1", 1, "q", only_if_idle=True)               # an older host: today's exact call
    oc_claude.deliver(new, "cc-1", 1, "q")                                  # no parameter: today's exact call
    oc_steer.claude_send(new, "cc-1", "open", {"generation": 1}, "q", only_if_idle=True, out=lambda *a: None)
    assert "only_if_idle" not in old.sends[0] and "only_if_idle" not in new.sends[0]
    assert new.sends[1]["only_if_idle"] is True
    busy = oc_backend.SeatBusy("❌ Claude host send: SendBusy: busy: own_turn: working on its own turn", "own_turn")
    with pytest.raises(oc_backend.SeatBusy) as caught:
        oc_claude.deliver(SendOnly(tmp_path, {"send_only_if_idle": 1}, busy), "cc-1", 1, "q", only_if_idle=True)
    assert caught.value.reason == "own_turn" and caught.value.exit_code == 4 and "nothing was delivered" in str(caught.value)


def test_the_hosts_sendbusy_reply_is_seatbusy_and_every_other_busy_stays_a_seaterror(tmp_path):
    from claude_headless.client import HostError
    from claude_headless.errors import RETRY_ACTIVE, SEND_BUSY

    class Refusing:
        def __init__(self, text, *, code=None, extra=None):
            self.text, self.code, self.extra = text, code, extra

        def call(self, method, **params):
            raise HostError(self.text, code=self.code, extra=self.extra)
    typed = oc_backend.HostConnection(tmp_path / "h.sock",
        Refusing("SendBusy: busy: wake_due: a wake-up turn is due", code=SEND_BUSY, extra={"reason": "wake_due"}))
    with pytest.raises(oc_backend.SeatBusy) as caught:
        typed.call("send", execution_id="cc-1")
    assert caught.value.reason == "wake_due" and isinstance(caught.value, oc_backend.SeatError)
    plain = oc_backend.HostConnection(tmp_path / "h.sock",
        Refusing("RuntimeError: busy: native retry unsettled", code=RETRY_ACTIVE))
    with pytest.raises(oc_backend.SeatError) as caught:
        plain.call("send", execution_id="cc-1")
    assert not isinstance(caught.value, oc_backend.SeatBusy) and caught.value.exit_code == oc_backend.EXIT_ERROR


# ------------------------------------------------------------------------------------ Dan's words, the Manager's reading

def test_dans_words_and_the_managers_reading_arrive_in_one_message_each_labelled(steer_env, tmp_path):
    conductor(steer_env)
    steer_env.steer_file.write_text('*"Hold the second wave until the audit lands."* (Dan, 14:02)', encoding="utf-8")
    adds = tmp_path / "adds.md"
    adds.write_text("I read the second wave as units 4 to 6 only.\n", encoding="utf-8")
    code, out = steer(steer_env, adds_file=str(adds))
    assert code == 0, out
    assert steer_env.host.sent == [
        'Dan rules: *"Hold the second wave until the audit lands."* (Dan, 14:02)\n\n'
        "Manager-Session-183 adds (its reading, not Dan's): I read the second wave as units 4 to 6 only.\n\n"
        "(relayed by Manager-Session-183)"]
    assert oc_steer.UNQUOTED_RULES not in out


def test_a_ruling_that_quotes_nothing_is_sent_as_written_with_a_warning(steer_env, monkeypatch):
    conductor(steer_env)
    code, out = steer(steer_env)
    assert code == 0 and steer_env.host.sent == [MESSAGE] and oc_steer.UNQUOTED_RULES in out
    code, out = steer(steer_env, rules=False, asks=True, dry_run=True)       # not a ruling: no warning
    assert code == 0 and "Dan writes: " in out and oc_steer.UNQUOTED_RULES not in out


def test_a_steer_to_a_programs_conductor_carries_the_switchboards_digest_taken_only_once_the_host_holds_it(steer_env):
    """Spec [ap:VXED27] §17 on a Manager's steer to a program (oc_steer.run's real send path, the scripted host): the
    program's queued digest rides inside the label, and is taken under the message's id once the host accepted it; a
    dry run (nothing sent) leaves it queued."""
    from engine.store import Store
    from engine.switchboard import digest
    conductor(steer_env)
    with Store.open() as store:
        digest.add(store, PROG, "C-0001 is suspended because a Manager's message arrived.")
    assert steer(steer_env, dry_run=True)[0] == 0 and steer_env.host.sent == []
    with Store.open() as store:
        assert len(digest.queued(store, PROG)) == 1                    # nothing sent: still queued
    code, out = steer(steer_env)
    sent = steer_env.host.sent[-1]
    assert code == 0 and digest.HEADER in sent and "C-0001 is suspended" in sent and STEER_TEXT in sent
    assert oc_steer.LABEL_TAIL.search(sent) and sent.index(digest.HEADER) < oc_steer.LABEL_TAIL.search(sent).start()
    mid = next(m for m, r in steer_env.host.receipts.items() if r["submitted"] == sent)
    with Store.open() as store:
        assert digest.queued(store, PROG) == []
        assert [r["taken_key"] for r in store.read("SELECT taken_key FROM sb_digest")] == [mid]
    assert digest.HEADER not in steer(steer_env)[1].split("STEER →")[-1]   # taken once: the next steer is plain


def test_compact_steer_receipt_omits_echo_bars_quota_and_queue_json(steer_env, monkeypatch):
    """Contract [ap:S0CH1Y] C2: live steer prints a concise receipt (no message echo, no bars, no quota, no queue JSON);
    --dry-run keeps the composed message, status and record preview without bars or quota."""
    import oc_allocator_queue
    events = []
    async def event(program, args=None, **kw):
        events.append((program, args, kw))
    monkeypatch.setattr(oc_allocator_queue, "event", event)
    eid, _ = conductor(steer_env)
    steer_env.steer_file.write_text('Dan said: "Ship the concise receipt."', encoding="utf-8")
    code, dry = steer(steer_env, dry_run=True)
    assert code == 0, dry
    assert "DRY RUN" in dry and "Ship the concise receipt." in dry and "status:" in dry and "record:" in dry
    assert "=" * 10 not in dry and "-" * 10 not in dry and "Max quota" not in dry
    code, out = steer(steer_env)
    assert code == 0, out
    assert f"STEER → {PROG}-002 ({eid}) · Dan rules · relayed by Manager-Session-183" in out
    assert "✅ acknowledged: Claude echoed message " in out
    assert "📨 recorded under " in out and "→ [ap:" in out
    assert "Ship the concise receipt." not in out
    assert "=" * 10 not in out and "-" * 10 not in out
    assert "Max quota" not in out and "🎛️" not in out and "allocator_queue set" not in out
    assert not any(kw.get("show_rules") for _, _, kw in events)


def test_manager_header_fields_handles_records_without_target_or_optional_keys():
    """C2 Leg 3 regression: direct callers passing minimal manager dicts without `target` or optional keys never crash."""
    label, warns, rec, extra = oc_steer._manager_header_fields(
        {"message": "Notice", "header": [], "kind": "notice"}, "Manager-Session-260", "Native Manager",
    )
    assert label == "Manager-Session-260" and warns == [] and rec is None and extra == []

    label, _, _, _ = oc_steer._manager_header_fields({}, "", "Native Manager")
    assert label == "Native Manager"

    label, _, _, _ = oc_steer._manager_header_fields({"target": "Manager-Session-260"}, "", None)
    assert label == "Manager-Session-260"

    label, _, _, _ = oc_steer._manager_header_fields({"target": "260-a"}, "Manager-Session-260-a", None)
    assert label == "Manager-Session-260-a"

    label, _, _, _ = oc_steer._manager_header_fields({"inbox_item": 7}, "Inbox-001", None)
    assert label == "Inbox-001 📥7"

    label, warns, rec, extra = oc_steer._manager_header_fields(
        {"header": ["⚠️ stale", "record: in Dock", "conversation: live"]}, "Manager-Session-260", None,
    )
    assert label == "Manager-Session-260" and warns == ["⚠️ stale"] and rec == "in Dock" and extra == ["conversation: live"]


def test_manager_receipt_without_target_key_works_across_claude_and_opencode(steer_env, monkeypatch, capsys):
    """C2 Leg 3 regression: run_claude and run_opencode accept minimal manager dicts lacking target/header/kind."""
    from types import SimpleNamespace
    eid = eid_of(9)
    rec = live(9, role="Manager", title="Native Manager", native_session_state="idle", primary_turn_open=False)
    steer_env.host.records[eid] = rec
    a = SimpleNamespace(
        program=None, rules=False, asks=True, socket=None, force=False, no_reminder=False,
        queue=False, max=60.0, deliver_wait=30.0, deliver_wait_explicit=False, dry_run=True,
        record=False, model=None, variant=None,
    )
    minimal = {"message": "A retained Manager notice"}
    code = asyncio.run(oc_steer.run_claude(
        a, {"host": steer_env.host, "id": eid, "title": "Native Manager", "record": rec},
        "Manager-Session-260", None, "body", "183", manager=minimal,
        who={"kind": "session", "label": "session ses_fixture"},
    ))
    out_cc = capsys.readouterr().out
    assert code == 0 and f"STEER → Manager-Session-260 ({eid}) · " in out_cc

    monkeypatch.setattr(oc_steer, "oc_status", lambda: (True, {"ses_mgr9": "idle"}))
    code_oc = asyncio.run(oc_steer.run_opencode(
        a, {"id": "ses_mgr9", "title": "Native Manager", "metadata": {}},
        "Manager-Session-260", None, "body", "183", manager=minimal,
        who={"kind": "session", "label": "session ses_fixture"},
    ))
    out_oc = capsys.readouterr().out
    assert code_oc == 0 and "STEER → Manager-Session-260 (ses_mgr9) · " in out_oc


def test_compact_receipt_keeps_open_escalations_and_deduplicates_with_recovery(steer_env):
    """C2 Leg 4 regression: open escalations on a recording host appear as one warning line (on open, steer, and
    resume), without duplicating when a superseded scheduled recovery is also reported."""
    eid, rec = conductor(steer_env)
    steer_env.host.health = {**(steer_env.host.health or {}), "escalations_at_send": "recorded"}
    rec.update(pending_escalations=["inc-1"])

    code, out = steer(steer_env)
    assert code == 0, out
    esc_lines = [line for line in out.splitlines() if "open escalation(s)" in line]
    assert len(esc_lines) == 1
    assert esc_lines[0].lstrip().startswith("⚠️ ")
    assert f"oc.sh seat info {eid}" in esc_lines[0] and "oc.sh seat resolve" in esc_lines[0]
    assert "✅ acknowledged" in out and STEER_TEXT not in out and "=" * 10 not in out

    # Combined with a superseded scheduled recovery: both lines appear once, with no duplication.
    rec.update(native_session_state="idle", primary_turn_open=False, pending_message_uuids=[], pending_recovery="rec-9")
    steer_env.host.recs[eid] = [{"recovery_id": "rec-9", "status": "scheduled", "reason": "terminal_error"}]
    code, out = steer(steer_env)
    assert code == 0, out
    assert out.count("supersedes it") == 1
    assert out.count("open escalation(s)") == 1
    assert any(line.lstrip().startswith("ℹ️ ") and "supersedes it" in line and "open escalation(s)" not in line
               for line in out.splitlines())
    assert any(line.lstrip().startswith("⚠️ ") and "open escalation(s)" in line for line in out.splitlines())

    # Mid-turn steer with open escalation still warns.
    rec.update(pending_recovery=None, native_session_state="running", primary_turn_open=True, pending_message_uuids=[])
    code, out = steer(steer_env)
    assert code == 0, out
    assert out.count("open escalation(s)") == 1 and "✅ delivered" in out

    # Ended process resume with open escalation still warns.
    rec.update(owner="gone", state="exited", native_session_state="idle", primary_turn_open=False,
               pending_message_uuids=[])
    code, out = steer(steer_env)
    assert code == 0, out
    assert out.count("open escalation(s)") == 1 and "resumes the same conversation" in out and "✅ acknowledged" in out
