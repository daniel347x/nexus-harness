"""The Manager on duty's watches (spec [ap:D0GOY0] §15, S-C): a watch rings only on a change of state.

The four no-op kinds of symptom 2 ([ap:X6YKXD]) as fixtures, the cause table on real send stamps of both backends
(read from the Claude host's receipts and OpenCode's user messages on 2026-11-30), doubt ringing, a stall after a
Manager's word ringing once on both runtimes, the fork doorbell's claim on the new rows, and the batch record.
"""
from __future__ import annotations

import os
import time

import pytest

from engine.store import Store
from engine.switchboard import Switchboard, cause
from engine.switchboard import watches as W

T0 = 1_000_000.0
COND = "cc-c01ac000-0000-4000-8000-000000000001"
PROG = "[ap:C0LKAC]"

# ------------------------------------------------------------------ real stamps (2026-11-30, read-only probe)

CLAUDE = {   # a host receipt's `stamp` (the receipt of the record's last_input_uuid)
    "launch": {"v": 1, "kind": "launch", "sender": "ses_dd30f9d92ffek3uCv4qcgVhdMy", "sender_kind": "conductor",
               "leg": 1, "socket": "[ap:Q88ULW]"},
    "follow-up": {"v": 1, "kind": "follow-up", "sender": "cc-7561c2d5-5636-4aa9-b13c-2b1a41dac38c",
                  "sender_kind": "conductor", "leg": 2, "socket": "[ap:O7K5TR]"},
    "worker question": {"v": 1, "kind": "question", "sender": "cc-e511720e-6061-4a1c-9ca4-36ed5cfc5369",
                        "sender_kind": "worker"},
    "fork's Dan rules": {"v": 1, "kind": "relay", "sender": "cc-ecea87cf-8256-4e15-86e0-02cfafb6e5d3",
                         "sender_kind": "fork"},
    "Manager's Dan rules": {"v": 1, "kind": "relay", "sender": "cc-28b319ad-2807-4e81-963c-aee32bb32a24",
                            "sender_kind": "manager"},
    "inbox relay": {"v": 1, "kind": "steer", "sender": "ses_dd3820a9dffejxKoZyLBOl56OL", "sender_kind": "inbox"},
    "Conductor's steer": {"v": 1, "kind": "steer", "sender": "cc-2e29786b-fcdc-4d00-bf70-5f03807d3802",
                          "sender_kind": "conductor"},
    "worker's report": {"v": 1, "kind": "steer", "sender": "ses_dd38bb4c7ffeRwEkpbIGOV3MXJ", "sender_kind": "worker"},
    "host notice": {"v": 1, "kind": "notice", "sender": "host", "sender_kind": "host"},
    "fork's steer": {"v": 1, "kind": "steer", "sender": "cc-07b368bc-2ed9-47a2-baed-c9b60515a1e7",
                     "sender_kind": "fork"},
    "allocator": {"v": 1, "kind": "steer", "sender": "allocator", "sender_kind": "allocator"},
    "fork's question": {"v": 1, "kind": "question", "sender": "cc-3b956a2d-08ad-4ecf-b8f6-def3d63d40f1",
                        "sender_kind": "fork"},
}
OPENCODE = {   # the newest user message (its metadata.stamp), as oc_recent_messages(sid, 1, type="user") returns it
    "Manager's steer": {"v": 1, "kind": "steer", "sender": "cc-0d31524a-3332-475e-acb6-b14a610823a3",
                        "sender_kind": "manager"},
    "relay's follow-up": {"v": 1, "kind": "follow-up", "sender": "oc_relay", "sender_kind": "script", "leg": 2,
                          "socket": "[ap:C85Y7V]", "row": "IMPL.primary"},
    "worker question": {"v": 1, "kind": "question", "sender": "cc-26b29007-dd75-46f1-9d89-4db6427440bc",
                        "sender_kind": "worker"},
    "helper's report": {"v": 1, "kind": "steer", "sender": "ses_dd3944aeaffeVlurDuyo8v8MvP", "sender_kind": "helper"},
    "launch": {"v": 1, "kind": "launch", "sender": "cc-e511720e-6061-4a1c-9ca4-36ed5cfc5369", "sender_kind": "worker",
               "leg": 1, "socket": "[ap:MX481V]"},
}


def receipt(stamp):
    return {"message_uuid": "u", "completed": True, "stamp": stamp}


def message(stamp):
    return {"id": "msg_1", "type": "user", "text": "…", "time": {"created": 1}, "metadata": {"stamp": stamp}}


@pytest.mark.parametrize("source, expected", [
    (receipt(CLAUDE["launch"]), "resume"), (receipt(CLAUDE["follow-up"]), "resume"),
    (receipt(CLAUDE["worker question"]), "ask"), (receipt(CLAUDE["fork's question"]), "ask"),
    (receipt(CLAUDE["fork's Dan rules"]), "dan"), (receipt(CLAUDE["Manager's Dan rules"]), "dan"),
    (receipt(CLAUDE["inbox relay"]), "relay"), (receipt(CLAUDE["fork's steer"]), "manager"),
    (receipt(CLAUDE["Conductor's steer"]), "peer"), (receipt(CLAUDE["worker's report"]), "peer"),
    (receipt(CLAUDE["host notice"]), "notice"), (receipt(CLAUDE["allocator"]), "notice"),
    (message(OPENCODE["Manager's steer"]), "manager"), (message(OPENCODE["relay's follow-up"]), "resume"),
    (message(OPENCODE["worker question"]), "ask"), (message(OPENCODE["helper's report"]), "peer"),
    (message(OPENCODE["launch"]), "resume"),
    ({"message_uuid": "u"}, "unknown"), ({"id": "msg_2", "type": "user", "text": "Dan typed this"}, "unknown"),
    (None, "unknown"), ({"stamp": {"invalid": "too long"}}, "unknown"),
])
def test_the_cause_table_reads_real_stamps_of_both_backends(source, expected):
    assert cause(source) == expected


def test_the_inbox_relay_is_stamped_inbox_whichever_process_sends_it():
    """The keeper relays the primary's answers now, from no session: the relay's tail names the inbox, so its stamp
    (and so its wake cause) is the inbox's relay, never an unknown terminal's."""
    import oc_steer
    for rules in (False, True):
        text = oc_steer.compose("Noted, thanks.", rules, "343", sender=None if rules else "Manager-Session-343",
                                via="Inbox-040", reply="oc.sh steer --manager")
        stamp = oc_steer.steer_stamp(text, {"conversation": None, "kind": "unknown"})
        assert (stamp["sender"], stamp["sender_kind"]) == ("Inbox-040", "inbox")
        assert cause(stamp) == "relay"
    plain = oc_steer.steer_stamp(oc_steer.compose("Go.", False, "343", sender="Manager-Session-343"),
                                 {"conversation": "cc-0d31524a", "kind": "manager"})
    assert (plain["sender_kind"], cause(plain)) == ("manager", "manager")


# ------------------------------------------------------------------ a world the keeper's step looks at

class World:
    """A watched target's turns, and the program's facts, as the tests play them; every ring recorded."""

    def __init__(self):
        self.phase, self.input, self.stamp, self.reasons = "running", "1:launch", CLAUDE["launch"], []
        self.facts = facts()
        self.rings, self.conductor = [], None

    def turn(self, phase, input_=None, stamp=None, **fact_changes):
        self.phase = phase
        if input_ is not None:
            self.input, self.stamp = input_, stamp
        if fact_changes:
            self.facts = facts(**{**self.facts_args, **fact_changes})
        return self

    @property
    def facts_args(self):
        f = self.facts
        return {"state": f["state"], "result": f["result"], "landed": f["landed"], "heading": f["heading"],
                "owed": (f["card"] or {}).get("owed"), "question": f["question"], "why": f["why"]}

    def world(self):
        return {"look": lambda target: {"phase": self.phase, "input": self.input, "stamp": receipt(self.stamp)
                                        if self.stamp else None, "stamp_read": True, "reasons": self.reasons},
                "facts": lambda w: self.facts, "conductor_of": lambda program: self.conductor or COND,
                "ring": lambda w, ring, now: self.rings.append(ring) or {"n": len(self.rings), "to": "inbox",
                                                                        "summary": ring["kind"]},
                "settle": lambda now: {}}


def facts(*, state="working", result=None, landed=None, heading=None, owed=None, question=None, why=()):
    return {"kind": "quick", "state": state, "result": result, "landed": landed, "heading": heading,
            "question": question, "card": {"state": None, "at": 0, "owed": list(owed or [])}, "why": list(why)}


def watched(store, *, target=COND, conductor=True):
    w, _, _ = W.register(store, key="C0LKAC" if conductor else target, target=target, program=PROG,
                         conductor=conductor, by="oc.sh quick", now=T0)
    return w


def run(sb, world, at):
    """One look now, and (a Conductor's turn end waits out the handover grace) one more after it."""
    sb.next_look.clear()
    sb.step(at, world=world.world())
    sb.next_look.clear()
    return sb.step(at + W.HANDOVER_GRACE + 1, world=world.world())


def kinds(store):
    return [(e["kind"], e.get("cause")) for e in store.events()]


# ------------------------------------------------------------------ the four no-op kinds of symptom 2

def test_c0lkac_a_relay_after_the_finish_rang_does_not_ring_again_though_owed_shrank():
    """C0LKAC, B0137: the Result rang; the inbox relayed the primary's answer; the Conductor took it, shrank its
    Owed and stopped. The relay changed nothing the facts hold (an Owed that only shrank is no news): logged only."""
    store, world = Store.memory(), World()
    sb = Switchboard(store)
    watched(store)
    run(sb, world.turn("done", result="[ap:DPRWZI]", state="done", landed="Result", heading="40:## Result",
                       owed=["the Manager's answer on the backup", "Dan's go on the timer"]), T0)
    assert [r["kind"] for r in world.rings] == ["result"]
    run(sb, world.turn("running", "2:relay", CLAUDE["inbox relay"]), T0 + 3600)
    run(sb, world.turn("done", owed=["Dan's go on the timer"]), T0 + 3700)
    assert [r["kind"] for r in world.rings] == ["result"]            # one ring, never two
    assert kinds(store)[-2:] == [("steer.arrived", "relay"), ("seat.rested", "relay")]


@pytest.mark.parametrize("program", ["[ap:92X9PY]", "[ap:EYKTCP]"])
def test_92x9py_and_eyktcp_a_question_answered_does_not_ring(program):
    """B0139: a quick worker's `oc.sh ask` woke two Conductors with no Result yet; each answered and stopped."""
    store, world = Store.memory(), World()
    sb = Switchboard(store)
    watched(store)
    run(sb, world.turn("waiting"), T0)                                  # launched a worker and waits on it
    run(sb, world.turn("running", "2:ask", CLAUDE["worker question"]), T0 + 600)
    run(sb, world.turn("done"), T0 + 700)
    assert world.rings == []
    assert ("seat.rested", "ask") in kinds(store) and ("seat.waiting", "resume") in kinds(store)


def test_bjnc65_the_inbox_relay_waking_a_resting_conductor_does_not_ring():
    """B0124: the inbox's own relay woke a Conductor resting after its finish; it acknowledged and stopped."""
    store, world = Store.memory(), World()
    sb = Switchboard(store)
    watched(store)
    run(sb, world.turn("done", result="[ap:R1]", state="done", landed="Result", heading="9:## Result"), T0)
    run(sb, world.turn("running", "2:relay", CLAUDE["inbox relay"]), T0 + 600)
    run(sb, world.turn("done"), T0 + 700)
    assert [r["kind"] for r in world.rings] == ["result"] and kinds(store)[-1] == ("seat.rested", "relay")


def test_a_changed_owed_rings_once():
    store, world = Store.memory(), World()
    sb = Switchboard(store)
    watched(store)
    run(sb, world.turn("done", result="[ap:R1]", state="done", landed="Result", heading="9:## Result", owed=["a"]), T0)
    run(sb, world.turn("running", "2:steer", CLAUDE["fork's steer"]), T0 + 600)
    run(sb, world.turn("done", owed=["a", "the Manager's call on the archive"]), T0 + 700)
    assert [r["kind"] for r in world.rings] == ["result", "owed"]
    run(sb, world, T0 + 800)                                             # the same facts again: never a second ring
    assert [r["kind"] for r in world.rings] == ["result", "owed"]
    assert kinds(store)[-1] == ("socket.landed", "manager")


@pytest.mark.parametrize("phase, changed, rings", [
    ("done", {"result": "[ap:R2]"}, "result"),
    ("done", {"heading": "12:## Result"}, "result"),
    ("done", {"result": None, "landed": None, "heading": None}, "result"),
    ("done", {"landed": "PARTIAL", "heading": "15:## PARTIAL"}, "partial"),
    ("done", {"state": "halted", "question": "May I deploy?"}, "halt"),
    ("done", {"question": "Which schema?"}, "question"),
    ("attention", {}, "attention"),
    ("done", {"result_digest": "an edited body"}, None),
    ("done", {}, None),
], ids=["new handle", "new heading", "result gone", "partial", "halt", "question", "attention",
        "edited body, same heading", "nothing new"])
def test_after_a_relay_a_stop_with_new_information_still_rings_and_one_without_is_logged(phase, changed, rings):
    """What the bell's repeat filter guarded, on the new rows: after the finish rang and a relay woke the Conductor,
    a stop that brings anything the facts hold rings (its cause the relay); one that brings nothing (an edit under the
    same heading, new last words) is logged only."""
    store, world = Store.memory(), World()
    sb = Switchboard(store)
    watched(store)
    run(sb, world.turn("done", result="[ap:R1]", state="done", landed="Result", heading="9:## Result"), T0)
    run(sb, world.turn("running", "2:relay", CLAUDE["inbox relay"]), T0 + 600)
    changed = dict(changed)
    digest = changed.pop("result_digest", None)
    world.turn(phase, **changed)
    if digest:
        world.facts = {**world.facts, "result_digest": digest}           # program_facts reads it; a ring never does
    run(sb, world, T0 + 700)
    assert [r["kind"] for r in world.rings] == ["result"] + ([rings] if rings else [])
    if rings:
        assert world.rings[-1]["cause"] == "relay" and kinds(store)[-1][1] == "relay"
    else:
        assert kinds(store)[-1] == ("seat.rested", "relay")


# ------------------------------------------------------------------ doubt rings; a stall rings once

def test_an_input_of_unknown_cause_rings_and_unreadable_facts_ring():
    store, world = Store.memory(), World()
    sb = Switchboard(store)
    watched(store)
    run(sb, world.turn("waiting"), T0)
    run(sb, world.turn("running", "2:typed", None), T0 + 600)           # an input with no stamp
    run(sb, world.turn("done"), T0 + 700)
    assert [(r["kind"], r["cause"]) for r in world.rings] == [("stalled", "unknown")]
    run(sb, world.turn("running", "3:ask", CLAUDE["worker question"]), T0 + 800)
    run(sb, world.turn("done", why=["its root could not be read (timeout)"]), T0 + 900)
    assert [r["kind"] for r in world.rings] == ["stalled", "unreadable"]   # an ask, but the facts are unreadable


def test_a_running_or_unreadable_target_decides_nothing_and_its_turn_end_is_classified_once():
    """What the bell's re-arm guarded: a target still running, or one whose phase cannot be read, makes no ring and
    no journal row; once its turn end can be read it is classified, and only once."""
    store, world = Store.memory(), World()
    sb = Switchboard(store)
    watched(store)
    run(sb, world.turn("running"), T0)
    run(sb, world.turn("unknown", result="[ap:R1]", state="done", landed="Result", heading="9:## Result"), T0 + 600)
    assert world.rings == [] and kinds(store) == []                      # nothing decided from an unreadable source
    run(sb, world.turn("done"), T0 + 700)
    run(sb, world, T0 + 800)
    assert [r["kind"] for r in world.rings] == ["result"] and kinds(store) == [("socket.landed", "resume")]


@pytest.mark.parametrize("target", [COND, "ses_dd30f9d92ffek3uCv4qcgVhdMy"], ids=["claude", "opencode"])
def test_a_stall_after_a_managers_steer_with_no_background_wait_rings_once(target):
    store, world = Store.memory(), World()
    sb = Switchboard(store)
    watched(store, target=target)
    run(sb, world.turn("waiting"), T0)
    run(sb, world.turn("running", "2:steer", OPENCODE["Manager's steer"]), T0 + 600)
    run(sb, world.turn("waiting"), T0 + 700)                             # it started a background wait: no stall
    assert world.rings == [] and kinds(store)[-1] == ("seat.waiting", "manager")
    run(sb, world.turn("done"), T0 + 800)                                # its wait ended and it stopped: a stall
    run(sb, world, T0 + 900)
    run(sb, world, T0 + 4000)
    assert [(r["kind"], r["cause"]) for r in world.rings] == [("stalled", "manager")]
    assert kinds(store)[-1] == ("seat.stalled", "manager")


def test_both_runtimes_report_an_idle_turn_on_its_own_background_work_as_waiting(monkeypatch):
    """busy_reasons for Claude (background tasks, native idle, no pending input), wait_phase's own-shell rule for
    OpenCode (idle marker, its own running shell): both are `waiting`, never a turn end that could stall."""
    import oc_claude
    import oc_seat
    import oc_client

    class Host:
        def call(self, verb, **kw):
            if verb == "state":
                return {"owner": "host", "state": "ready", "generation": 3, "last_input_uuid": "u9",
                        "native_session_state": "idle", "background_tasks": {"b1": {}}, "native_state_required": True}
            return {"message_uuid": "u9", "completed": True, "stamp": CLAUDE["Manager's Dan rules"]}
    monkeypatch.setattr(oc_claude, "connect", lambda **kw: Host())
    seen = W.look_claude(COND)
    assert (seen["phase"], seen["input"], cause(seen["stamp"])) == ("waiting", "3:u9", "dan")

    monkeypatch.setattr(oc_seat, "wait_phase", lambda sid: ("running", [], "idle, waiting on its own background shell "
                                                                       "sh1 `oc.sh seat wait ses_W`"))
    monkeypatch.setattr(oc_client, "oc_recent_messages", lambda sid, n, type=None: [message(OPENCODE["launch"])])
    seen = W.look_opencode("ses_dd30f9d92ffek3uCv4qcgVhdMy")
    assert (seen["phase"], seen["input"], cause(seen["stamp"])) == ("waiting", "msg_1", "resume")
    monkeypatch.setattr(oc_seat, "wait_phase", lambda sid: ("done", [], ""))
    assert W.look_opencode("ses_dd30f9d92ffek3uCv4qcgVhdMy")["phase"] == "done"


def test_a_self_resumed_conductor_is_followed_never_rung_even_when_the_registry_lags_its_stop():
    """The program's registry is read after the handover grace, never at the stop: a successor's row that lands
    within the grace is followed, with no ring."""
    store, world = Store.memory(), World()
    sb = Switchboard(store)
    watched(store)
    sb.step(T0, world=world.turn("done").world())               # the stop: the registry still names the old Conductor
    world.conductor = "cc-c01ac000-0000-4000-8000-000000000002"  # its successor's row lands within the grace
    sb.next_look.clear()
    sb.step(T0 + W.HANDOVER_GRACE + 1, world=world.world())
    w = W.find(store, PROG)
    assert world.rings == [] and w["target"] == world.conductor and w["handovers"][0][0] == COND


def test_every_conductor_start_registers_its_watch_owned_by_the_manager_whether_or_not_the_inbox_covers(
        tmp_path, monkeypatch):
    import oc_inbox_agent as ia
    monkeypatch.setattr(ia, "STATE_DIR", tmp_path / "inbox-agent")
    result = ia.watch(COND, program=PROG, conductor=True, by="oc.sh launch")
    assert result["registered"] and result["watch"]["owner"] == "manager" and result["keeper"] is False
    assert "arms its own doorbell too" in ia.watch_line(result)        # nothing looks at it until the keeper runs
    alive()
    again = ia.watch(COND, program=PROG, conductor=True, by="oc.sh launch")
    assert again["already"] and again["keeper"] and "for the Manager on duty" in ia.watch_line(again)


# ------------------------------------------------------------------ the fork doorbell's claim, on the new rows

def alive():
    import oc_inbox_agent as ia
    with ia.seats().store.write("engine") as tx:
        tx.execute("INSERT INTO engine_heartbeat(id, pass, started_at, ended_at, pid) VALUES (1, 1, ?, ?, ?) "
                   "ON CONFLICT(id) DO UPDATE SET started_at=excluded.started_at, ended_at=excluded.ended_at",
                   (time.time(), time.time(), os.getpid()))


def test_the_fork_doorbells_claim_still_takes_a_stop(tmp_path, monkeypatch):
    import oc_inbox_agent as ia
    monkeypatch.setattr(ia, "STATE_DIR", tmp_path / "inbox-agent")
    ia.start("[ap:INBX01]", launcher=lambda page, title, agent, target: "ses_inbox1", check_host=False)
    alive()
    ia.watch(COND, program=PROG, conductor=True, by="oc.sh quick")
    got = ia.claim(COND, fork="cc-fork", call={"runtime": "claude", "manager": "cc-mgr"}, program=PROG)
    assert got["claimed"] and ia.claimed(got["key"])["state"] == "waiting"
    world = World()
    words = lambda target: (0, f"✅ {COND} idle · conductor\n{'-' * 96}\nDone: Result in [ap:LEG2].\n")  # noqa: E731
    real = {**world.world(), "ring": lambda w, ring, now: ia.ring(w, ring, now=now, words=words,
                                                                 band_reader=lambda: ("cold", "test"))}
    sb = Switchboard(ia.seats().store)
    world.turn("done", result="[ap:LEG2]", state="done", landed="Result", heading="3:## Result")
    for at in (time.time(), time.time() + W.HANDOVER_GRACE + 1):
        sb.next_look.clear()
        sb.step(at, world=real)
    look = ia.claimed(got["key"])
    assert look["state"] == "ready" and look["item"]["state"] == ia.CLAIMED
    assert "finished, Result ready: [ap:LEG2]" in look["item"]["summary"] and ia.waiting(ia.load()) == []
    taken = ia.begin_delivery(got["key"], look["item"]["n"], fork="cc-fork")
    assert taken["state"] == ia.DELIVERING and not (W.find(ia.seats().store, got["key"]) or {}).get("claim")


# ------------------------------------------------------------------ the batch record (the Manager's condition)

def test_every_batch_the_keeper_sent_prints_whole_from_the_store_and_the_log(tmp_path, monkeypatch):
    import oc_inbox_agent as ia
    monkeypatch.setattr(ia, "STATE_DIR", tmp_path / "inbox-agent")
    with ia.transaction() as st:
        st["batches"]["B0141"] = {"id": "B0141", "items": [397, 398], "state": "answered", "created_at": T0,
                                  "sent_at": T0 + 5, "replied_at": T0 + 300, "text": "📦 Batch B0141 · 2 items …",
                                  "reply": "B0141.1 → allocator: yes"}
    ia.log_event("batched", now=T0 + 5, batch="B0141", items=[397, 398], to="Manager-Session-343", text="…")
    ia.log_event("answered", now=T0 + 300, batch="B0141", lines=1, text="B0141.1 → allocator: yes")
    ia.log_event("relayed", now=T0 + 301, batch="B0141", target="allocator", kind="writes", text="yes", rc=0)
    ia.seats().store.event("sb", "seat.rested", at=T0 + 400, program=PROG, session=COND, subject="C0LKAC",
                           cause="relay", said="rested after the inbox's relay")
    page = ia.render_batch("b0141")
    assert "📦 B0141 · items 397, 398 · answered" in page and "to Manager-Session-343" in page
    assert "📦 Batch B0141 · 2 items" in page and "B0141.1 → allocator: yes" in page and "➜ B0141 → allocator" in page
    shown = ia.render_log(ia.read_log(since=T0 - 1))
    assert "📦 B0141 → Manager-Session-343 · items 397, 398" in shown and "💬 B0141 answered by the primary" in shown
    assert f"{PROG} seat.rested: logged, not rung" in shown
