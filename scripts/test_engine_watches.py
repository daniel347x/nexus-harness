"""The Manager on duty's watches (spec [ap:D0GOY0] §15, S-C), a reader of Meta's events (spec [ap:VXED27] §19, S0): a
watch rings only on a change of state.

The four no-op kinds of symptom 2 ([ap:X6YKXD]) as fixtures, the cause table on real send stamps of both backends
(read from the Claude host's receipts and OpenCode's user messages on 2026-11-30), doubt ringing, a stall after a
Manager's word ringing once on both runtimes, the boom's three lost inputs ([ap:0F7Z97] §3: the first after a
registration, the first after a followed handover, two in one pass), the fork doorbell's claim on the new rows, and
the batch record. A halt told by its question, never by its card's time: one unchanged open question rings once,
its re-stops after Dan's or a Manager's word rest, and the Docket's 12-04 day replays ([ap:0WO8YD], [ap:SXD4S0]).
Every scenario is played through Meta's in-memory feeds (the cards, sessions, records and write journal the keeper's
one look reads): the watches see only Meta's journal and views, as in production.
"""
from __future__ import annotations

import json
import os
import time
import weakref

import pytest

from engine.meta import Meta, rules
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.store import Store
from engine.switchboard import cause
from engine.switchboard import watches as W
from program_cards import ProgramCards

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


# ------------------------------------------------------------------ a world Meta's look reads, the watches decide on

OBSERVED = ("seat.started", "seat.ended", "leg.changed", "conductor.seated", "conductor.gone")   # Meta's own record
_FLEETS: dict = {}   # one store's in-memory fleet: every World on one store plays the same feeds (one Meta index)


def fleet(store) -> tuple[dict, bool]:
    """The feeds every World on ``store`` plays (made on first use → (feeds, new))."""
    for key, (ref, _) in list(_FLEETS.items()):
        if ref() is None:
            del _FLEETS[key]
    found = _FLEETS.get(id(store))
    if found and found[0]() is store:
        return found[1], False
    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
             "records": MemoryRecords()}
    _FLEETS[id(store)] = (weakref.ref(store), feeds)
    return feeds, True
QUICK = "```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: {state}\n{more}```\n"
TYPED_SECTIONS = ("stop", "waits", "milestones", "resumed_how")   # the card record's local sections (U04 §6.5)


class World:
    """A watched target's turns and its program's records as a test plays them, through Meta's in-memory feeds: each
    ``turn`` queues what happens (an input with its send stamp, the turn's phase, the program's facts), and each pass
    hands it to Meta's one look, whose journal events the watches then take (``step``). Every ring is recorded."""

    def __init__(self, target=COND, program=PROG, *, full=False):
        self.target, self.program, self.reasons, self.conductor = target, program, [], None
        self.facts = facts()
        self.rings, self.queue, self.meta, self.cursor = [], [], None, 0
        self.applied, self.seated, self.n, self.clock, self.feeds = None, None, 1, T0, None
        self.full, self.unpublished = full, []   # a full program (no quick_state); oc.sh card's files not yet published

    @property
    def root(self):
        return f"root-{self.program}"

    # -- the script
    def turn(self, phase, input_=None, stamp=None, **fact_changes):
        if input_ is not None:
            self.queue.append(("input", input_, stamp))
        self.queue.append(("phase", phase))
        if fact_changes:
            self.facts = facts(**{**self.facts_args, **fact_changes})
        return self

    def card(self, state, written, text="", *, late=False, owed=()):
        """``oc.sh card`` writes the 📇 card's Result (program_cards.ProgramCards.write): an edit of the card node, which
        the write journal records as production does (no parent; the root above it in its ancestors), then the Library
        file, published after that edit (``late``: only after the look that read the line). A later fact change
        rewrites the card from the facts."""
        self.queue.append(("card", state, written, text, late, owed))
        return self

    @property
    def facts_args(self):
        f = self.facts
        return {"state": f["state"], "result": f["result"], "landed": f["landed"], "heading": f["heading"],
                "owed": (f["card"] or {}).get("owed"), "question": f["question"], "why": f["why"],
                "card_state": (f["card"] or {}).get("state"), "card_at": (f["card"] or {}).get("at") or 0}

    def world(self):
        return {"ring": lambda w, ring, now: self.rings.append(ring) or {"n": len(self.rings), "to": "inbox",
                                                                        "summary": ring["kind"]},
                "settle": lambda now: {}, "restarts": lambda: []}

    # -- the passes
    def step(self, sb, at, world=None):
        """One keeper pass: Meta's look at ``at``, then the watches on the journal's new events."""
        self._bind(sb, at)
        self.clock = at
        self._typed()
        for item in self.queue:
            getattr(self, "_" + item[0])(at, *item[1:])
        self.queue = []
        if self.facts != self.applied:
            self._facts(at)
        if self.conductor and self.conductor != self.seated:
            self._seat(at)
        self.meta.step(at)
        for written in self.unpublished:              # oc.sh card's file, published after the look that read its edit
            self.feeds["records"].cards[self.program] = self._publish(written)
        self.unpublished = []
        events = [e for e in sb.store.events() if e["id"] > self.cursor]
        self.cursor = max([self.cursor] + [e["id"] for e in events])
        return sb.step(at, events, world=world or self.world())

    def _bind(self, sb, at):
        if self.meta is None:
            self.feeds, new = fleet(sb.store)
            self.feeds["records"].roots[self.program] = {"name": f"{self.program} ⚡ QUICK · Demo #prog", "note": "",
                                                         "id": self.root, "registry": [row(1, self.target)],
                                                         "children": []}
            self.cursor = max([0] + [e["id"] for e in sb.store.events()])   # this World's events from here on
            self.meta = Meta(sb.store, None, feeds=self.feeds, clock=lambda: self.clock)
            if new:
                self.meta.step(at - 20)                   # the look before the target started: the cursors exist
            self._start(at - 10)
        if sb.meta is None:
            sb.meta = self.meta

    def _start(self, at):
        """The target starts on its launch message (a new session, so Meta announces it and journals its input)."""
        if self.target.startswith("cc-"):
            self.feeds["claude"].receipts[(self.target, "u1")] = {"stamp": CLAUDE["launch"]}
            self.feeds["claude"].put(card(self.target, self.program, at, busy=True, last_input_uuid="u1"))
        else:
            self.feeds["opencode"].messages[self.target] = [user("m1", at, CLAUDE["launch"])]
            self.feeds["opencode"].write(session(self.target, self.program, at, at))
            self.feeds["opencode"].busy.add(self.target)
        self.meta.step(at)

    def _input(self, at, input_, stamp):
        self.n += 1
        if self.target.startswith("cc-"):
            uuid_ = f"u{self.n}"
            self.feeds["claude"].take_input(self.target, uuid_, stamp, busy=True)
        else:
            self.feeds["opencode"].messages[self.target].append(user(f"m{self.n}", at + self.n / 100, stamp))
            self.feeds["opencode"].busy.add(self.target)
            self.feeds["opencode"].write(session(self.target, self.program, T0 - 10, at + self.n / 100))

    def _phase(self, at, phase):
        busy = phase == "running"
        if self.target.startswith("cc-"):
            c = self.feeds["claude"]
            c.records[self.target] = {"phase": phase, "reasons": list(self.reasons)}
            # a gone Claude session is one its host archived: Meta reads its phase even after an idle turn end
            c.put({**c.session(self.target), "busy": busy, **({"archived": True} if phase == "gone" else {})})
        else:
            o = self.feeds["opencode"]
            (o.busy.add if busy else o.busy.discard)(self.target)
            o.phases[self.target] = (phase, "; ".join(self.reasons) or None)
            o.write(session(self.target, self.program, T0 - 10, at + 0.5))

    def _facts(self, at):
        """The program's records as a ring reads them: its root's quick_state, its 📇 card, its Result socket."""
        f, records = self.facts, self.feeds["records"]
        more = (f"  result: '{f['result']}'\n" if f["result"] else "") + (
            f"  question: \"{f['question']}\"\n" if f["question"] else "")
        records.roots[self.program]["note"] = "" if self.full else QUICK.format(state=f["state"], more=more)
        card_ = {"result": {"state": f["card"]["state"], "at": f["card"]["at"], "text": ""},
                 "owed": {"items": typed_owed(f["card"]["owed"])}}
        records.cards[self.program] = OSError(f["why"][0]) if f["why"] else self._publish(card_)
        if f["result"]:
            line, _, text = (f["heading"] or (f"0:## {f['landed']}" if f["landed"] in ("Result", "PARTIAL") else
                                              "")).partition(":")
            note = ("\n" * int(line) + text + "\n" if text else "the task\n") + (f.get("result_digest") or "")
            records.sockets[f["result"]] = {"name": f"{f['result']} Result #prog-result", "note": note}
        self.feeds["journal"].append({"kind": "edit", "outcome": "accepted", "target": self.root, "parent": None})
        self.applied = dict(f)

    def _card(self, at, state, written, text, late, owed=()):
        node = f"card-{self.program}"
        record = {"result": {"state": state, "at": written, "text": text}, "owed": {"items": typed_owed(owed)}}
        self.feeds["journal"].append({"kind": "edit", "outcome": "accepted", "target": node, "parent": None,
                                      "ancestors": ["dock", self.root, node], "tags": ["prog-card"]})
        if late:
            self.unpublished.append(record)
        else:
            self.feeds["records"].cards[self.program] = self._publish(record)

    def _publish(self, record):
        """The card record as ``oc.sh card`` writes it: ``ProgramCards.write`` carries the typed sections the record
        holds (U04 §6.5: stop, waits, milestones, resumed_how), and the record is the Library's local file, kept here in
        this test's scratch Library, where the watch's ``ProgramCards.stop`` finds it (U04 G3.1). The feed reads it."""
        core = W._core(self.program)
        cards = ProgramCards()
        held = cards.load(core, strict=True) or {}
        whole = {**record, **{k: held[k] for k in TYPED_SECTIONS if k in held}, "core": core, "root": f"[ap:{core}]"}
        cards.folder.mkdir(parents=True, exist_ok=True)
        cards._path(core).write_text(json.dumps(whole), encoding="utf-8")
        return whole

    def _typed(self):
        """Before Meta's look: the feed's card holds what ProgramCards wrote since (a stop, a decision), as the file
        does; Meta reads it at the program's next turn end, as in production."""
        found = self.feeds["records"].cards.get(self.program)
        held = ProgramCards().load(W._core(self.program), strict=True) or {}
        if isinstance(found, dict):
            self.feeds["records"].cards[self.program] = {**found, **{k: held[k] for k in TYPED_SECTIONS if k in held}}

    def _seat(self, at):
        """A successor Conductor bound in the registry (a self-resume): Meta reads the root and journals it."""
        self.feeds["claude"].put(card(self.conductor, self.program, at, busy=True))
        root = self.feeds["records"].roots[self.program]
        root["registry"] = root["registry"] + [row(len(root["registry"]) + 1, self.conductor)]
        self.feeds["journal"].append({"kind": "edit", "outcome": "accepted", "target": self.root, "parent": None})
        self.seated = self.conductor


def row(number, sid):
    return {"number": number, "execution": {"backend": "claude" if sid.startswith("cc-") else "opencode", "id": sid}}


def card(sid, program, at, **kw):
    return {"id": sid, "title": f"{program}-001 · Demo", "program": program, "created": at, "busy": False,
            "labels": {}, "role": "seat", "state": "ready", **kw}


def session(sid, program, created, updated):
    return {"id": sid, "title": f"{program}-001 · Demo", "time": {"created": created * 1000,
                                                                   "updated": updated * 1000},
            "metadata": {"program": program}}


def user(mid, at, stamp):
    return {"id": mid, "type": "user", "time": {"created": at * 1000}, "metadata": {"stamp": stamp} if stamp else {}}


def typed_owed(rows) -> list[dict]:
    """A card's Owed items as the store hands them over (``prog_owed`` rows, ``rules.card_records``): typed records.
    A World names each row by its words, so its ``owed_id`` is that line and a reworded row is a new row."""
    return [{"owed_id": line, "text": line, "owners": ["dan"], "action_kind": "action", "state": "open",
             "urgency": "batch", "version": 1} for line in rows]


def facts(*, state="working", result=None, landed=None, heading=None, owed=None, question=None, why=(),
          card_state=None, card_at=0):
    """A program's records as a World plays them; ``card_state``/``card_at``: its 📇 card's Result (oc.sh card)."""
    return {"kind": "quick", "state": state, "result": result, "landed": landed, "heading": heading,
            "question": question, "card": {"state": card_state, "at": card_at, "owed": list(owed or [])},
            "why": list(why)}


def watched(store, *, target=COND, conductor=True):
    w, _, _ = W.register(store, key="C0LKAC" if conductor else target, target=target, program=PROG,
                         conductor=conductor, by="oc.sh quick", now=T0)
    return w


def run(sb, world, at):
    """One pass now, and (a Conductor's turn end waits out the handover grace) one more after it. A wrapper with its
    own ``world()`` (test_engine_policy's Real: the inbox's real ring) plays its ``inner`` World."""
    inner = getattr(world, "inner", world)
    inner.step(sb, at, world.world())
    return inner.step(sb, at + W.HANDOVER_GRACE + 1, world.world())


def kinds(store):
    """The journal as the watches' verdicts and Meta's inputs: (kind, cause), Meta's other observations left out."""
    return [(e["kind"], e.get("cause")) for e in store.events() if e["kind"] not in OBSERVED]


# ------------------------------------------------------------------ the four no-op kinds of symptom 2

def test_c0lkac_a_relay_after_the_finish_rang_does_not_ring_again_though_owed_shrank():
    """C0LKAC, B0137: the Result rang; the inbox relayed the primary's answer; the Conductor took it, shrank its
    Owed and stopped. The relay changed nothing the facts hold (an Owed that only shrank is no news): logged only."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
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
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("waiting"), T0)                                  # launched a worker and waits on it
    run(sb, world.turn("running", "2:ask", CLAUDE["worker question"]), T0 + 600)
    run(sb, world.turn("done"), T0 + 700)
    assert world.rings == []
    assert ("seat.rested", "ask") in kinds(store) and ("seat.waiting", "resume") in kinds(store)


def test_bjnc65_the_inbox_relay_waking_a_resting_conductor_does_not_ring():
    """B0124: the inbox's own relay woke a Conductor resting after its finish; it acknowledged and stopped."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("done", result="[ap:RESLT1]", state="done", landed="Result", heading="9:## Result"), T0)
    run(sb, world.turn("running", "2:relay", CLAUDE["inbox relay"]), T0 + 600)
    run(sb, world.turn("done"), T0 + 700)
    assert [r["kind"] for r in world.rings] == ["result"] and kinds(store)[-1] == ("seat.rested", "relay")


def test_a_changed_owed_rings_once():
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("done", result="[ap:RESLT1]", state="done", landed="Result", heading="9:## Result", owed=["a"]), T0)
    run(sb, world.turn("running", "2:steer", CLAUDE["fork's steer"]), T0 + 600)
    run(sb, world.turn("done", owed=["a", "the Manager's call on the archive"]), T0 + 700)
    assert [r["kind"] for r in world.rings] == ["result", "owed"]
    run(sb, world, T0 + 800)                                             # the same facts again: never a second ring
    assert [r["kind"] for r in world.rings] == ["result", "owed"]
    assert kinds(store)[-1] == ("socket.landed", "manager")


def test_a_finish_first_seen_at_a_gone_turn_end_rings_as_the_finish_once_even_after_the_pending_one_was_replaced():
    """RT's finding 1 ([ap:5IBD5M]): the Conductor lands its Result and ends its turn (pending, inside the handover
    grace); its session goes before that turn end is decided, so the gone turn end replaces it. The decision reads the
    facts as they are then, so the finish not yet rung rings as the finish (socket.landed), once; never a rest."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    world.step(sb, T0)
    world.turn("done", result="[ap:RESLT1]", state="done", landed="Result", heading="9:## Result")
    world.step(sb, T0 + 5)                                       # its turn end: pending, waiting out the grace
    world.turn("gone")
    world.step(sb, T0 + 15)                                      # its session archived: the gone turn end replaces it
    world.step(sb, T0 + 15 + W.HANDOVER_GRACE + 1)
    world.step(sb, T0 + 600)
    assert [r["kind"] for r in world.rings] == ["result"] and world.rings[0]["event"] == "socket.landed"
    assert kinds(store)[-1] == ("socket.landed", "resume") and ("seat.rested", "resume") not in kinds(store)
    assert W.find(store, PROG, live_only=False)["state"] == "closed"   # its session is gone: nothing more to watch


def test_a_new_owed_first_seen_at_a_gone_turn_end_of_a_finished_program_rings_and_nothing_new_rests():
    """After the finish rang, a turn that adds an Owed entry and whose session goes before it is decided rings the
    Owed (what this watch has not said yet); the same facts at a later gone turn end are a rest."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("done", result="[ap:RESLT1]", state="done", landed="Result", heading="9:## Result", owed=["a"]),
        T0)
    run(sb, world.turn("running", "2:steer", CLAUDE["fork's steer"]).turn("done", owed=["a", "the seal"]).turn("gone"),
        T0 + 600)
    assert [r["kind"] for r in world.rings] == ["result", "owed"] and kinds(store)[-1] == ("socket.landed", "manager")
    store2, again = Store.memory(), World()
    sb2 = W.Watches(store2)
    watched(store2)
    run(sb2, again.turn("done", result="[ap:RESLT1]", state="done", landed="Result", heading="9:## Result"), T0)
    run(sb2, again.turn("running", "2:steer", CLAUDE["fork's steer"]).turn("gone"), T0 + 600)
    assert [r["kind"] for r in again.rings] == ["result"] and kinds(store2)[-1] == ("seat.rested", "manager")


@pytest.mark.parametrize("phase, changed, rings", [
    ("done", {"result": "[ap:RESLT2]"}, "result"),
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
    same heading, new last words) is logged only. A second landing on one socket moves its marker line (R7)."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("done", result="[ap:RESLT1]", state="done", landed="Result", heading="9:## Result"), T0)
    run(sb, world.turn("running", "2:relay", CLAUDE["inbox relay"]), T0 + 600)
    changed = dict(changed)
    digest = changed.pop("result_digest", None)
    world.turn(phase, **changed)
    if digest:
        world.facts = {**world.facts, "result_digest": digest}           # the socket's body edited, its marker kept
    run(sb, world, T0 + 700)
    assert [r["kind"] for r in world.rings] == ["result"] + ([rings] if rings else [])
    if rings:
        assert world.rings[-1]["cause"] == "relay" and kinds(store)[-1][1] == "relay"
    else:
        assert kinds(store)[-1] == ("seat.rested", "relay")


def test_the_same_finish_read_without_its_landing_rings_nothing_either_way_and_a_second_landing_still_rings():
    """[ap:3TFNU7] (Read Aloud [ap:PS9E2E], JT1JA8 and EU5RD2 on 12-01): a finish rings once, whatever woke its
    Conductor and whatever its socket's reading shows. After it rang, a wake whose reading of the Result socket shows
    no landing (Meta's row from the root's listing, titles only) rings nothing and never unsays it; the landing read
    again later rings nothing either; a second landing on the same socket (its marker line moved) still rings."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("done", result="[ap:RESLT1]", state="done", landed="Result", heading="9:## Result"), T0)
    run(sb, world.turn("running", "2:peer", CLAUDE["Conductor's steer"]), T0 + 600)
    run(sb, world.turn("done", landed="none", heading=None), T0 + 700)          # read without its landing
    assert [r["kind"] for r in world.rings] == ["result"] and kinds(store)[-1] == ("seat.rested", "peer")
    run(sb, world.turn("running", "3:ask", CLAUDE["worker question"]), T0 + 800)
    run(sb, world.turn("done", landed="Result", heading="9:## Result"), T0 + 900)   # read whole again
    assert [r["kind"] for r in world.rings] == ["result"] and kinds(store)[-1] == ("seat.rested", "ask")
    run(sb, world.turn("running", "4:steer", CLAUDE["fork's steer"]), T0 + 1000)
    run(sb, world.turn("done", heading="30:## Result"), T0 + 1100)                 # a second landing
    assert [r["kind"] for r in world.rings] == ["result", "result"] and kinds(store)[-1] == ("socket.landed", "manager")


# ------------------------------------------------------------------ doubt rings; a stall rings once

def test_an_input_of_unknown_cause_rings_and_unreadable_facts_ring():
    store, world = Store.memory(), World()
    sb = W.Watches(store)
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
    no verdict; Meta reads its turn end again (never lost), and once it can be read it is classified, only once."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("running"), T0)
    run(sb, world.turn("unknown", result="[ap:RESLT1]", state="done", landed="Result", heading="9:## Result"), T0 + 600)
    assert world.rings == [] and kinds(store) == [("steer.arrived", "resume")]   # its launch, journalled by Meta
    assert world.meta.session(COND).state.value == "UNKNOWN"             # never idle by default
    run(sb, world.turn("done"), T0 + 700)
    run(sb, world, T0 + 800)
    assert [r["kind"] for r in world.rings] == ["result"]
    assert kinds(store) == [("steer.arrived", "resume"), ("socket.landed", "resume")]


@pytest.mark.parametrize("target", [COND, "ses_dd30f9d92ffek3uCv4qcgVhdMy"], ids=["claude", "opencode"])
def test_a_stall_after_a_managers_steer_with_no_background_wait_rings_once(target):
    store, world = Store.memory(), World(target)
    sb = W.Watches(store)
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


def opencode_shell_world(monkeypatch, shells):
    """OpenCode's API faked at its edge (``oc_client``'s own reads, which the card writer makes): one session in /work
    whose newest message is the closing idle marker, its running shells as given."""
    import oc_client
    monkeypatch.setattr(oc_client, "oc_session",
                        lambda sid: {"id": "ses_I", "location": {"directory": "/work"}})
    monkeypatch.setattr(oc_client, "oc_get",
                        lambda path, timeout=None: {} if path == "/api/session/active" else
                        {"id": "ses_I", "location": {"directory": "/work"}})
    monkeypatch.setattr(oc_client, "oc_inbox", lambda sid: [])
    monkeypatch.setattr(oc_client, "oc_recent_messages", lambda sid, n=20, **kw: [
        {"id": "msg_idle", "type": "idle", "outcome": "succeeded"}, {"id": "msg_a", "type": "assistant"},
        {"id": "msg_m", "type": "user"}])                    # newest first, as the server answers
    monkeypatch.setattr(oc_client, "oc_running_shells",
                        lambda **kw: {"ses_I": list(shells)} if kw.get("directories") else {})


def test_both_runtimes_report_an_idle_turn_on_its_own_background_work_as_waiting(monkeypatch):
    """P3 [ap:Y1I5DT] E2.1: the two production card writers, not a phase read. Claude's card_writer.claude_card over a
    host record idle on its background task (the part 2 fixtures build it) and ServerOpenCode.card over the server's
    own-shell rule (an idle marker, its own running shell): both cards read `waiting`, never a turn end that could
    stall; with the shell gone the OpenCode card reads done."""
    from claude_headless.card_writer import claude_card
    from engine.meta.feeds import ServerOpenCode
    from test_session_card import CLAUDE_BASE

    record = {**CLAUDE_BASE, "background_tasks": {"task one": {"status": "running"}}}
    card = claude_card(record, live=(1, None, 0, None))                  # resident: its own background task runs
    assert rules.reading(card) == "waiting"

    shell = {"id": "sh_1", "status": "running", "command": "bash oc_seat.sh wait ses_W --max 3000",
             "metadata": {"sessionID": "ses_I"}}
    opencode_shell_world(monkeypatch, [shell])
    assert rules.reading(ServerOpenCode().card("ses_I")) == "waiting"
    opencode_shell_world(monkeypatch, [])
    assert rules.reading(ServerOpenCode().card("ses_I")) == "idle"


def test_an_opencode_conductor_idle_on_its_own_background_shell_is_waiting_logged_and_never_rung(monkeypatch):
    """The OpenCode half of "waiting" from its production card writer to the verdict (P3 [ap:Y1I5DT] E2.1):
    ServerOpenCode.card over the server's own-shell rule (OpenCode's API faked at its edge, ``oc_client``'s reads),
    decided by the watches with the shipped table: seat.waiting, log only, naming the background work it waits on."""
    from engine.meta.feeds import MemoryOpenCode, ServerOpenCode
    shell = {"id": "sh_1", "status": "running", "command": "bash oc_seat.sh wait ses_W --max 3000",
             "metadata": {"sessionID": "ses_I"}}
    opencode_shell_world(monkeypatch, [shell])
    monkeypatch.setattr(MemoryOpenCode, "card", lambda self, sid, **kw: ServerOpenCode().card(
        sid, session=None, **{k: v for k, v in kw.items() if k != "session"}))   # the server's record, read at its edge
    store, world = Store.memory(), World("ses_I")
    sb = W.Watches(store)
    watched(store, target="ses_I")
    run(sb, world.turn("done"), T0)                                      # its idle marker, its own shell running
    waiting = [e for e in store.events() if e["kind"] == "seat.waiting"]
    assert world.rings == [] and kinds(store)[-1] == ("seat.waiting", "resume") and waiting[-1]["delivery"] == "log only"
    assert waiting[-1]["said"] == "1 background task running"   # P3 E2.1: the card's reason, never the host's words


def test_a_self_resumed_conductor_is_followed_never_rung_even_when_the_registry_lags_its_stop():
    """The program's registry binds a successor within the grace after the stop (Meta's conductor.seated): it is
    followed, with no ring, and the stop it ended is never decided."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    world.step(sb, T0)
    world.turn("done")
    world.step(sb, T0 + 5)                                       # the stop: the registry still names the old Conductor
    world.conductor = "cc-c01ac000-0000-4000-8000-000000000002"  # its successor's row lands within the grace
    world.step(sb, T0 + 10)
    world.step(sb, T0 + 10 + W.HANDOVER_GRACE + 1)
    w = W.find(store, PROG)
    assert world.rings == [] and w["target"] == world.conductor and w["handovers"][0][0] == COND
    assert not (w.get("mark") or {}).get("pending") and kinds(store) == [("steer.arrived", "resume")]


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


def test_a_watch_registered_from_inside_a_running_event_loop_still_finds_its_conductor(monkeypatch):
    """RT Done 5 ([ap:IPTGJH] item 3, point 7 of M1a's Leg 1 [ap:46TQOY]): a program's watch takes its Conductor from
    Meta read the safe way (oc_meta.program_now: its sources fresh, on a thread), even when registered by synchronous
    code inside a running event loop. Meta's records adapter opens an event loop per Workflowy read, so on the caller's
    loop it read the root as unreadable and the watch got no Conductor. Played through the real Meta over records that
    open their own loop as production's WorkflowyRecords._run does (test_engine_meta.meta_over)."""
    import asyncio

    import oc_inbox_agent as ia
    import oc_meta
    from test_engine_meta import card as meta_card, meta_over
    roots = {PROG: {"name": f"{PROG} ⚡ QUICK · Demo #prog", "note": "", "registry": [row(1, COND)]}}
    over = lambda **_: meta_over(roots=roots, claude=[meta_card(COND, program=PROG, title=f"{PROG}-001 · Demo")])  # noqa
    monkeypatch.setattr(oc_meta, "open_meta", over)                     # the opener of every command-line reader
    monkeypatch.setattr(Meta, "reader", classmethod(lambda cls, **kw: over()))   # the watch's own opener before RT

    async def a_launch():
        return ia.describe_target(PROG)                                  # synchronous, inside the launch's loop
    assert asyncio.run(a_launch()) == {"target": COND, "program": PROG, "conductor": True, "why": None}
    assert ia.describe_target(PROG)["target"] == COND                    # and from plain code (inbox_agent watch)


# ------------------------------------------------------------------ a halt rings once per question ([ap:0WO8YD])

QUESTION = "The earlier build-go question remains unanswered while Dan discusses the revised design."
WORD = {"dan": CLAUDE["Manager's Dan rules"], "manager": CLAUDE["fork's steer"]}


def snap(**kw):
    """A facts snapshot as ``W.snapshot`` makes it: a quick program at work, nothing landed, asked or owed."""
    return {"kind": "quick", "state": "running", "result": None, "landed": None, "heading": None, "question": None,
            "card_state": None, "card_at": 0, "owed": [], "unreadable": False, **kw}


HALTED = snap(state="halted", question=QUESTION, card_state="halted", card_at=T0 + 1)


@pytest.mark.parametrize("base, now, changes", [
    (HALTED, {**HALTED, "card_at": T0 + 700}, []),
    (snap(question=QUESTION, card_state="running", card_at=T0 + 650), {**HALTED, "card_at": T0 + 800}, []),
    (snap(question=QUESTION, card_state="halted", card_at=T0 + 1), {**HALTED, "card_at": T0 + 800}, []),
    (snap(state="halted", card_state="halted", card_at=T0 + 1), snap(state="halted", card_state="halted",
                                                                    card_at=T0 + 700), []),
    (None, HALTED, ["halt"]),
    ({**HALTED, "question": "May I deploy?"}, HALTED, ["halt"]),
    (snap(), HALTED, ["halt"]),
    (snap(), snap(state="halted"), ["halt"]),
    (snap(card_state="running"), snap(state="halted", card_state="halted"), ["halt"]),
    (HALTED, {**HALTED, "question": None}, ["halt"]),
    (snap(question="Which schema?"), snap(question="Which schema, now?"), ["question"]),
], ids=["the card's time alone", "back from running, its card rewritten", "back from running, its card kept",
        "no question, the card's time alone", "a first read", "a changed question", "a question asked as it halts",
        "a silent first halt", "a silent halt after a running card", "its question withdrawn",
        "a question asked at work"])
def test_a_halt_is_told_by_its_question_never_by_the_cards_time(base, now, changes):
    """[ap:0WO8YD] on [ap:V6J5NV]: the old rule rang a halt whenever a halted program's card got a new Result time or
    it came back to halted from a stop that was not one, so one unchanged open question rang Dan again and again on
    12-04. A halt is a first read, a changed question, or a halt that names no question after a stop that was not one
    (it has no question to be told by, so it still rings); the same non-empty question across a re-stop is no news."""
    assert W.facts_changed(base, now) == changes


OWED = ["Dan: the revised design is ready for the ongoing discussion.", "Dan: the paused state remains a proposal."]
REWORDED = ["Dan: the two answers are ready for the ongoing discussion.", OWED[1]]
NEW_ROW = "the Manager: confirm the archive cut"


@pytest.mark.parametrize("base, now, changes", [
    ({**HALTED, "owed": OWED}, {**HALTED, "owed": REWORDED, "card_at": T0 + 700}, []),
    ({**HALTED, "owed": OWED}, {**HALTED, "owed": [f"Dan: answer — {QUESTION}"], "card_at": T0 + 700}, []),
    ({**HALTED, "owed": OWED}, {**HALTED, "owed": OWED + [NEW_ROW]}, ["owed"]),
    ({**HALTED, "owed": OWED}, {**HALTED, "owed": REWORDED + [NEW_ROW], "card_at": T0 + 700}, ["owed"]),
    (snap(question=QUESTION, owed=OWED), snap(question=QUESTION, owed=REWORDED), ["owed"]),
    ({**HALTED, "owed": OWED}, {**HALTED, "question": "May I deploy?", "owed": REWORDED}, ["halt", "owed"]),
    (snap(state="halted", owed=OWED), snap(state="halted", owed=REWORDED), ["owed"]),
], ids=["reworded one for one", "reworded and shrunk", "a net-new row", "a net-new row among rewordings",
        "reworded while at work", "reworded with a changed question", "reworded on a halt naming no question"])
def test_on_the_same_open_question_owed_rows_reworded_or_removed_are_no_news_and_a_net_new_row_rings(base, now,
                                                                                                    changes):
    """[ap:SXD4S0]: the Docket's Conductor reworded its card's Owed line at each re-stop on one question, so four of
    12-04's repeats rang as `owed` too. On a stop on the same non-empty open question, Owed rows only reworded or
    removed restate it: no news. A net-new row (more rows than before) still rings, and every other Owed keeps its
    rule: at work, with a changed question, on a halt that names no question."""
    assert W.facts_changed(base, now) == changes


def halted_once(store, world, sb, owed=()):
    """The Conductor ends its turn halted on its open question, its 📇 card halted too: the one ring it needs."""
    watched(store)
    run(sb, world.turn("done", state="halted", question=QUESTION, card_state="halted", card_at=T0 + 1,
                       owed=list(owed)), T0)
    assert [(r["kind"], r["event"]) for r in world.rings] == [("halt", "seat.halted")]


RESTOPS = {   # what the Conductor does after the word, ending halted on the same question again: one pass a turn
    "the card's time alone": [("done", {"card_at": T0 + 701})],
    "back from running": [("waiting", {"state": "running", "card_state": "running", "card_at": T0 + 650}),
                          ("done", {"state": "halted", "card_state": "halted", "card_at": T0 + 801})],
    "nothing new": [("done", {})],
}


@pytest.mark.parametrize("word", ["dan", "manager"])
@pytest.mark.parametrize("shape", list(RESTOPS))
def test_halted_again_on_the_same_question_after_dans_or_a_managers_word_rests_and_never_rings(shape, word):
    """[ap:0WO8YD]: after the halt rang, Dan's or a Manager's word wakes the Conductor, which stops again on the same
    open question: with only its card's time moved, after a stretch back at work (its quick_state and card running
    meanwhile), or with nothing new at all. The first two rang a second halt and the third a stall; each now rests
    (seat.rested, log only), and the one halt it rang stands."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    run(sb, world.turn("running", "2:word", WORD[word]), T0 + 600)
    for n, (phase, changes) in enumerate(RESTOPS[shape]):
        run(sb, world.turn(phase, **changes), T0 + 700 + 100 * n)
    assert [r["kind"] for r in world.rings] == ["halt"]
    rested = [e for e in store.events() if e["kind"] == "seat.rested"][-1]
    assert kinds(store)[-1] == ("seat.rested", word) and rested["delivery"] == "log only"
    assert rested["said"] == ("its open wait(s) were already told" if shape == "back from running" else
                              f"rested after {W.SAID[word]}, still waiting on the same open wait(s)")   # U04 §6.7


@pytest.mark.parametrize("phase, changes, rings", [
    ("done", {"question": "May I deploy the revised design?", "card_at": T0 + 701}, "halt"),
    ("done", {"state": "done", "result": "[ap:RESLT1]", "landed": "Result", "heading": "9:## Result",
              "card_state": "done", "card_at": T0 + 701}, "result"),
    ("gone", {}, "gone"),
    ("failed", {}, "failed"),
    ("attention", {}, "attention"),
    ("done", {"why": ["its root could not be read (timeout)"]}, "unreadable"),
], ids=["a new question", "its finish", "its death", "an error end", "a stop that needs attention",
        "unreadable facts"])
def test_after_dans_word_a_real_new_stop_on_a_halted_program_still_rings(phase, changes, rings):
    """What the rest must never swallow ([ap:0WO8YD]): after the halt rang and Dan's word woke the Conductor, a new
    question, its finish, its death, a turn that ended on an error, a stop that needs attention and facts that cannot
    be read each ring as themselves, as before."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn(phase, **changes), T0 + 700)
    assert [r["kind"] for r in world.rings] == ["halt", rings] and world.rings[-1]["cause"] == "dan"


@pytest.mark.parametrize("owed, rings", [
    (REWORDED, ["halt"]),
    ([f"Dan: answer — {QUESTION}"], ["halt"]),
    (OWED + [NEW_ROW], ["halt", "owed"]),
], ids=["reworded one for one", "shrunk", "a net-new row"])
def test_halted_again_on_the_same_question_its_owed_reworded_or_shrunk_rests_and_a_net_new_row_rings(owed, rings):
    """[ap:SXD4S0]: after the halt rang and Dan's word woke the Conductor, it stops again on the same question with its
    card rewritten. Its Owed reworded one for one, or shrunk, is that same stop: it rests. A net-new Owed row is a new
    request and rings (socket.landed, `owed`), as it always did."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb, owed=OWED)
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("done", owed=owed, card_at=T0 + 701), T0 + 700)
    assert [r["kind"] for r in world.rings] == rings
    if len(rings) == 1:
        assert kinds(store)[-1] == ("seat.rested", "dan")
    else:
        assert (world.rings[-1]["event"], world.rings[-1]["changes"]) == ("socket.landed", ["owed"])


def test_halted_again_on_the_same_question_after_an_input_of_unknown_cause_still_stalls():
    """Doubt rings: only Dan's or a Manager's word turns a stop on the same open question into a rest. After an input
    no stamp names, a stop that brings nothing new is still a stall (seat.stalled), as before."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    run(sb, world.turn("running", "2:typed", None), T0 + 600)
    run(sb, world.turn("done"), T0 + 700)
    assert [(r["kind"], r["cause"]) for r in world.rings] == [("halt", "resume"), ("stalled", "unknown")]


def test_a_halt_that_names_no_question_still_rings_and_its_bare_restop_after_a_steer_still_stalls():
    """What the fix must not swallow: a halt that names no question has no identity to be told by. Its first stop
    rings (a halt after a stop that was not one); after a Manager's steer, the same silent halt with nothing new is a
    stall as before, never a rest; halting silently again after a stretch back at work rings again (no question
    says it is the same halt)."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("waiting"), T0)                                   # at work, waiting on its worker: logged
    run(sb, world.turn("done", state="halted", card_state="halted", card_at=T0 + 601), T0 + 600)
    assert [r["kind"] for r in world.rings] == ["halt"]                  # a silent first halt rings
    run(sb, world.turn("running", "2:steer", WORD["manager"]), T0 + 700)
    run(sb, world.turn("done"), T0 + 800)
    assert [(r["kind"], r["cause"]) for r in world.rings] == [("halt", "resume"), ("stalled", "manager")]
    run(sb, world.turn("running", "3:dan", WORD["dan"]), T0 + 900)
    run(sb, world.turn("waiting", state="running", card_state="running", card_at=T0 + 950), T0 + 1000)
    run(sb, world.turn("done", state="halted", card_state="halted", card_at=T0 + 1101), T0 + 1100)
    assert [r["kind"] for r in world.rings] == ["halt", "stalled", "halt"]


DOCKET, DOCKET_COND = "[ap:T10QLX]", "ses_dc0b9a2d4ffeJqoogDZzzlWAlP"
FIRST_GO = "Dan: may we proceed with the design and staged build?"
STAMP = {"ask": CLAUDE["worker question"], "relay": CLAUDE["inbox relay"], "dan": CLAUDE["Manager's Dan rules"],
         "manager": CLAUDE["fork's steer"], "notice": CLAUDE["host notice"], "peer": CLAUDE["worker's report"]}


def utc(clock):
    """12-04 HH:MM UTC on this replay's clock: T0 is 04:18, when the Docket's Conductor started and its watch opened."""
    hours, minutes = map(int, clock.split(":"))
    return T0 + ((hours - 4) * 60 + minutes - 18) * 60


def owes(line, result, card, **more):
    """A stop as the Docket's Conductor wrote it: quick_state halted, its Result socket landed, its 📇 card's halted
    Result written at ``card`` with one Owed line."""
    return {"state": "halted", "result": result, "landed": "Result", "heading": "40:## Result",
            "card_state": "halted", "card_at": utc(card), "owed": [line], **more}


# [ap:V6J5NV]'s seven rings of 12-04, as the engine journal (events 25700-33909, watch 1141) and the program's
# nexus-data history (README.md and CARD.md) record them: each of the Docket Conductor's looks as (clock, phase, the
# cause of the input that woke it, the records it changed). From 11:32 its question kept one text; each re-stop
# reworded its card's one Owed line and moved the card's time, and its quick_state went to running while it waited.
DOCKET_DAY = [
    ("05:06", "waiting", None, {"state": "running"}),
    ("05:10", "waiting", "ask", {}),
    ("06:21", "done", None, owes("Dan: review the interactive report [ap:FPSB36] and give the go or requested changes.",
                                 "[ap:M31G9S]", "06:20", question=FIRST_GO)),
    ("06:23", "done", "relay", {}),
    ("10:31", "waiting", "dan", {"state": "running"}),
    ("10:34", "waiting", "ask", {}),
    ("10:52", "waiting", None, {}),
    ("11:33", "done", None, owes("Dan: the revised design at [ap:FPSB36] is ready for the ongoing discussion.",
                                 "[ap:M66WR7]", "11:32", question=QUESTION)),
    ("11:47", "waiting", "dan", {"state": "running"}),
    ("11:55", "done", "manager", owes("Dan: the two answers are ready for the ongoing discussion at [ap:SUFRGN].",
                                      "[ap:6U9KL1]", "11:54")),
    ("12:04", "done", "dan", owes("Dan: the paused-state recommendation and the build authorization remain pending.",
                                  "[ap:6U9KL1]", "12:03")),
    ("12:10", "done", "notice", owes("Dan: the existing build-go card DR-20261204-053 remains open, unchanged.",
                                     "[ap:6U9KL1]", "12:09")),
    ("12:21", "done", "peer", {}),
    ("12:29", "waiting", "dan", {"state": "running"}),
    ("12:52", "waiting", "dan", {}),
    ("13:22", "done", None, {"state": "halted", "result": "[ap:S4E19C]", "card_at": utc("13:21")}),
    ("13:53", "waiting", "dan", {}),
    ("14:01", "done", None, owes(f"Dan: answer — {QUESTION}", "[ap:S4E19C]", "14:00")),
]


def docket_day():
    """DOCKET_DAY through Meta's feeds and the watches' real step, the program waited on as it was → its rings."""
    from engine.seats import policy
    store, world = Store.memory(), World(DOCKET_COND, DOCKET)
    sb = W.Watches(store)
    W.register(store, key="T10QLX", target=DOCKET_COND, program=DOCKET, conductor=True, by="oc.sh quick", now=T0)
    policy.wait_on(store, DOCKET, now=T0)
    for clock, phase, word, changes in DOCKET_DAY:
        if word:
            world.turn("running", f"{clock}:{word}", STAMP[word])
        run(sb, world.turn(phase, **changes), utc(clock))
    return store, [(r["kind"], r["cause"], r["changes"], r["class"]) for r in world.rings]


def test_the_docket_day_rings_its_first_halt_and_its_changed_question_and_rests_on_every_repeat():
    """[ap:V6J5NV]: on 12-04 the Docket rang Dan at once seven times (06:22, 11:34, 11:55, 12:04, 12:10, 13:22, 14:01),
    the last five on one unchanged question; the engine journal recorded each ring's changes as halt and owed (13:22:
    halt alone). The old rule replays those seven exactly. Now its first halt (06:22) and its changed question (11:34)
    ring at once, and the five repeats rest: after the Manager's or Dan's word on the same open question, and after
    the Desk's notice as any notice does ([ap:0WO8YD], [ap:SXD4S0])."""
    store, rings = docket_day()
    assert rings == [("halt", "ask", ["halt", "owed"], "at once"), ("halt", "ask", ["halt", "owed"], "at once")], \
        " · ".join(map(str, rings))
    rests = [(e["cause"], e["said"]) for e in store.events() if e["kind"] == "seat.rested"]
    again, same = "halted on the same open question", "still waiting on the same open wait(s)"   # U04 §6.7's words
    assert rests == [("relay", "rested after the inbox's relay of the primary's answer"),
                     ("manager", f"rested after a Manager's steer, {again}"),
                     ("dan", f"rested after Dan's ruling, {same}"),
                     ("notice", "rested after a notice"), ("peer", "rested after a message from its program"),
                     ("dan", f"rested after Dan's ruling, {again}"), ("dan", f"rested after Dan's ruling, {same}")]


# ------------------------------------------------------------------ the boom's three lost inputs ([ap:0F7Z97] §3)

def test_the_first_input_after_a_registration_is_journalled_and_decides_the_turn():
    """Unit 1 journalled no input it saw first after a watch was registered: a Manager's steer there was missing from
    the record P10's check reads. Meta journals every input; the turn it starts is decided on it."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    world.step(sb, T0 - 100)                                             # the Conductor runs before its watch exists
    watched(store)
    run(sb, world.turn("running", "2:steer", CLAUDE["fork's steer"]), T0)   # the first input after the registration
    run(sb, world.turn("done"), T0 + 60)
    assert ("steer.arrived", "manager") in kinds(store)
    assert [(r["kind"], r["cause"]) for r in world.rings] == [("stalled", "manager")]


def test_the_first_input_after_a_followed_handover_is_journalled_and_decides_the_turn():
    """Unit 1 reset a followed watch's record to {}, so its successor's first input was never journalled."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    successor = "cc-c01ac000-0000-4000-8000-000000000002"
    world.conductor = successor
    run(sb, world, T0)
    assert W.find(store, PROG)["target"] == successor                    # followed on conductor.seated
    world.target = successor                                             # the scripted turns are now the successor's
    run(sb, world.turn("running", "2:steer", CLAUDE["fork's steer"]), T0 + 60)
    run(sb, world.turn("done"), T0 + 120)
    steers = [(e["session"], e["cause"]) for e in store.events() if e["kind"] == "steer.arrived"]
    assert (successor, "manager") in steers
    assert [(r["kind"], r["cause"]) for r in world.rings] == [("stalled", "manager")]


@pytest.mark.parametrize("target", [COND, "ses_dd30f9d92ffek3uCv4qcgVhdMy"], ids=["claude", "opencode"])
def test_two_inputs_in_one_pass_are_both_journalled_and_the_most_ringing_decides(target):
    """Unit 1 saw only the newest of two inputs between two looks: a Manager's steer followed by a worker's question
    rested as the question's. Meta journals both, in order; the turn's cause is the most-ringing of them."""
    store, world = Store.memory(), World(target)
    sb = W.Watches(store)
    watched(store, target=target)
    run(sb, world.turn("waiting"), T0)
    world.turn("running", "2:steer", OPENCODE["Manager's steer"])
    world.turn("running", "3:ask", CLAUDE["worker question"])           # both before one pass
    run(sb, world.turn("done"), T0 + 600)
    assert [k for k in kinds(store) if k[0] == "steer.arrived"][-2:] == [("steer.arrived", "manager"),
                                                                          ("steer.arrived", "ask")]
    assert [(r["kind"], r["cause"]) for r in world.rings] == [("stalled", "manager")]


def test_the_watches_never_write_an_input_and_read_no_session_themselves():
    """steer.arrived is Meta's alone (spec VXED27 §7, §19), and the watches' own looks are gone."""
    from engine.store import WRITERS
    assert WRITERS["steer.arrived"] == ("meta",)
    for gone in ("look_claude", "look_opencode", "_look", "LOOK_OPEN", "LOOK_RESTING", "LOOK_LATER", "RESOLVE_EVERY",
                 "changes"):
        assert not hasattr(W, gone), gone
    assert set(W._WORLD) == {"ring", "settle"} and not hasattr(W.Watches(Store.memory()), "next_look")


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
    real = {**world.world(), "ring": lambda w, ring, now: ia.ring(w, ring, now=now, words=words)}
    sb = W.Watches(ia.seats().store)
    world.turn("done", result="[ap:LEG2]", state="done", landed="Result", heading="3:## Result")
    now = time.time()
    for at in (now, now + W.HANDOVER_GRACE + 1):
        world.step(sb, at, real)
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


# ------------------------------------------------------------------ U04 G3.1 ([ap:06TT8A] §6.7): identity, one telling, the stop

Q2 = "May I widen the build to the shape repair?"


def stopped(program=PROG):
    """The program's Stop as ProgramCards keeps it in this test's scratch Library (the watch's one write)."""
    return (ProgramCards().load(W._core(program), strict=True) or {}).get("stop")


def key(question, anchor, program=PROG, source="quick_state"):
    return rules.wait_key(W._core(program), source, anchor, question)


def told(store, wid, program=PROG):
    """The told once key's outcome for one wait (None: the watch never told it)."""
    with store.once(f"told:{wid}:halt:{program}") as act:
        return act.outcome


def held(store, program=PROG):
    return W.find(store, program, live_only=False)["facts"]


def decide(program=PROG, decision="D-0412", **kw):
    """The Docket's typed wait, written through its one writer (ProgramCards.typed_wait, §6.5)."""
    return ProgramCards().typed_wait(program, decision=decision, ref="[ap:ROW412]", since=T0 + 5, by="Docket", **kw)


def rested_said(store):
    return [e for e in store.events() if e["kind"] == "seat.rested"][-1]["said"]


@pytest.mark.parametrize("word, after", [("dan", "stalled"), ("manager", "stalled"), ("relay", None)])
def test_full_program_restop_with_only_a_card_wait_keeps_todays_classification(word, after):
    """Preserved (R1 of [ap:Z0UC6S]): a full program's card wait has no typed identity, so its re-stop is classified as
    today: stalled after Dan's or a Manager's word, rested after a relay."""
    store, world = Store.memory(), World(full=True)
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("done", card_state="halted", card_at=T0 + 1), T0)
    run(sb, world.turn("running", "2:word", STAMP[word]), T0 + 600)
    run(sb, world.turn("done"), T0 + 700)
    assert [r["kind"] for r in world.rings] == ["halt"] + ([after] if after else [])


def test_full_program_new_matter_on_its_card_is_never_suppressed():
    """R1: a rewritten halted Result (new text, a new time, the same Owed) is never rested by identity nor filtered by
    the one-telling rule (the held facts carry no typed identity: waits None, its card key open), so after Dan's word
    it stalls as today; a net-new Owed row rings owed."""
    store, world = Store.memory(), World(full=True)
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("done", card_state="halted", card_at=T0 + 1, owed=["Dan: choose"]), T0)
    facts = held(store)
    assert facts["waits"] is None and facts["open"] == [key(None, stopped()["anchor"], source="card")]
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.card("halted", T0 + 701, "A new matter: may I widen the build?", owed=["Dan: choose"])
        .turn("done"), T0 + 700)
    assert [r["kind"] for r in world.rings] == ["halt", "stalled"]
    run(sb, world.turn("running", "3:dan", WORD["dan"]), T0 + 800)
    run(sb, world.card("halted", T0 + 901, "Still that matter.", owed=["Dan: choose", NEW_ROW]).turn("done"), T0 + 900)
    assert [r["kind"] for r in world.rings] == ["halt", "stalled", "owed"]


def test_full_program_stop_is_recorded_without_typed_identity():
    """§6.7: the stop transition counts a full program's card wait (open, coverage ok) though it has no typed
    identity: a first stop opens the episode, a re-stop counts it, the anchor kept."""
    store, world = Store.memory(), World(full=True)
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("done", card_state="halted", card_at=T0 + 1), T0)
    first = stopped()
    assert first["stops"] == 1 and first["identity"] == [key(None, first["anchor"], source="card")]
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("done"), T0 + 700)
    again = stopped()
    assert (again["stops"], again["anchor"], again["identity"]) == (2, first["anchor"], first["identity"])


def test_an_unreadable_turn_end_counts_no_stop_and_rings_in_doubt():
    """[ap:2VHB9B]: an unreadable turn end decides nothing: it rings in doubt and counts no stop."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    assert stopped()["stops"] == 1
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("done", why=["its root could not be read (timeout)"]), T0 + 700)
    assert [r["kind"] for r in world.rings] == ["halt", "unreadable"] and stopped()["stops"] == 1


def test_an_error_stop_with_open_waits_still_rings():
    """[ap:Q6S2S2]: a turn that ended on an error rings at once whatever the open waits say, and is no stop."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("failed"), T0 + 700)
    assert [r["kind"] for r in world.rings] == ["halt", "failed"] and stopped()["stops"] == 1


@pytest.mark.parametrize("word", ["dan", "manager"])
def test_quick_program_restop_on_the_same_open_waits_rests(word):
    """Preserved behaviour, now through identity: halted again on the same open wait after the word rests."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    run(sb, world.turn("running", "2:word", WORD[word]), T0 + 600)
    run(sb, world.turn("done", card_at=T0 + 701), T0 + 700)
    assert [r["kind"] for r in world.rings] == ["halt"] and kinds(store)[-1] == ("seat.rested", word)


def test_a_new_wait_joining_rings_once():
    """A decision the Docket opened is no news to the watch; the program's own question joining it rings once,
    told under the question's once key at its episode's anchor, and its re-stop rests."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("waiting"), T0)
    decide()
    run(sb, world.turn("done", card_state="running", card_at=T0 + 601), T0 + 600)
    assert world.rings == [] and held(store)["waits"] == ["D-0412"]
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 700)
    run(sb, world.turn("done", state="halted", question=QUESTION, card_state="halted", card_at=T0 + 801), T0 + 800)
    anchor = stopped()["anchor"]
    assert [r["kind"] for r in world.rings] == ["halt"] and told(store, key(QUESTION, anchor)) == "told"
    run(sb, world.turn("running", "3:dan", WORD["dan"]), T0 + 900)
    run(sb, world.turn("done", card_at=T0 + 1001), T0 + 1000)
    assert [r["kind"] for r in world.rings] == ["halt"]


def test_a_changed_question_rings_once():
    """Preserved: a changed question is a new halt and rings once; halted again on it rests."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("done", question=Q2, card_at=T0 + 701), T0 + 700)
    run(sb, world.turn("running", "3:dan", WORD["dan"]), T0 + 800)
    run(sb, world.turn("done", card_at=T0 + 901), T0 + 900)
    assert [r["kind"] for r in world.rings] == ["halt", "halt"]


def test_a_removed_or_reordered_wait_never_rings():
    """§6.7: only a new id joining the open waits rings; one leaving (the Docket's decision applied) or a reordered
    list never does."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    world.step(sb, T0 - 100)                                            # its card record exists
    decide()
    run(sb, world.turn("done", state="halted", question=QUESTION, card_state="halted", card_at=T0 + 1), T0)
    anchor = stopped()["anchor"]
    assert held(store)["waits"] == ["D-0412", key(QUESTION, anchor)] and len(world.rings) == 1
    decide(ended={"at": T0 + 650, "why": "applied", "ref": "[ap:ROW412]"})
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("done", card_at=T0 + 701), T0 + 700)
    assert len(world.rings) == 1 and held(store)["waits"] == [key(QUESTION, anchor)]
    assert W.facts_changed({**HALTED, "waits": ["b", "a"]}, {**HALTED, "waits": ["a", "b"]}) == []
    assert W.facts_changed({**HALTED, "waits": ["a", "b"]}, {**HALTED, "waits": ["a"]}) == []


def test_net_new_owed_rings_on_the_same_open_waits():
    """Preserved ([ap:SXD4S0]): on the same open waits a net-new Owed row still rings."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb, owed=OWED)
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("done", owed=OWED + [NEW_ROW], card_at=T0 + 701), T0 + 700)
    assert [r["kind"] for r in world.rings] == ["halt", "owed"]


@pytest.mark.parametrize("owed, back", [(REWORDED, False), ([f"Dan: answer — {QUESTION}"], False), (REWORDED, True)],
                         ids=["reworded", "shrunk", "reworded after a stretch at work"])
def test_owed_reworded_or_shrunk_rests_on_the_same_open_waits(owed, back):
    """Preserved ([ap:SXD4S0]): Owed rows reworded or removed on the same open waits rest, also when the program
    went back to work in between (its told halt is in the stop's identity)."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb, owed=OWED)
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    if back:
        run(sb, world.turn("waiting", state="running", card_state="running", card_at=T0 + 650), T0 + 650)
    run(sb, world.turn("done", state="halted", card_state="halted", owed=owed, card_at=T0 + 701), T0 + 700)
    assert [r["kind"] for r in world.rings] == ["halt"]


def test_typed_owed_items_are_held_and_compared_by_owed_id():
    """Ticket [ap:P27F2O]: a card's Owed items are typed records, and sorting or hashing the records themselves raised
    on every pass, so the watch decided nothing. The snapshot keeps each row's ``owed_id`` (the prog_owed key its one
    writer stores), sorted; a net-new id rings, the same rows reworded do not."""
    choose = {"owed_id": "b2", "text": "Dan: choose", "owners": ["dan"], "action_kind": "decision", "state": "open"}
    review = {"owed_id": "a1", "text": "Dan: review", "owners": ["dan"], "action_kind": "review", "state": "open"}
    two = W.snapshot(facts(owed=[choose, review]))
    assert two["owed"] == ["a1", "b2"]
    assert W.facts_changed(W.snapshot(facts(owed=[choose])), two) == ["owed"]
    assert W.facts_changed(two, W.snapshot(facts(owed=[{**choose, "text": "Dan: choose one"}, review]))) == []


@pytest.mark.parametrize("phase, changes, rings", [
    ("done", {"state": "done", "result": "[ap:RESLT1]", "landed": "Result", "heading": "9:## Result",
              "card_state": "done", "card_at": T0 + 701}, "result"),
    ("gone", {}, "gone"), ("failed", {}, "failed")], ids=["finish", "death", "error"])
def test_finish_death_and_error_still_ring_with_open_waits(phase, changes, rings):
    """Preserved: with the open waits unchanged, a finish, a death and an error stop each ring as themselves."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn(phase, **changes), T0 + 700)
    assert [r["kind"] for r in world.rings] == ["halt", rings]


def test_unknown_stale_or_conflict_falls_back_to_todays_classification():
    """§6.7 and D8: with the waits' coverage not ok (quick_state and the card disagree: conflict) the identity rest and
    the told filter do not run: today's rule decides, with today's words; an unreadable card rings in doubt."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("done", state="running"), T0 + 700)            # its card still halted: conflict
    facts = held(store)
    assert "waits" in facts and facts["waits"] is None and facts["open"] is None
    assert [r["kind"] for r in world.rings] == ["halt"]
    assert rested_said(store) == "rested after Dan's ruling, halted on the same open question"
    run(sb, world.turn("running", "3:dan", WORD["dan"]), T0 + 800)
    run(sb, world.turn("done", state="halted", why=["its card could not be read (OSError)"]), T0 + 900)
    assert [r["kind"] for r in world.rings] == ["halt", "unreadable"]


def test_a_wait_carrying_a_decision_is_never_told_by_the_watch():
    """Invariant 8: the watch never tells a wait that carries a decision id (the Docket tells its own decisions)."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("waiting"), T0)
    decide()
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("done", card_state="running", card_at=T0 + 701), T0 + 700)
    assert world.rings == [] and told(store, "D-0412") is None
    assert rested_said(store) == "the Docket tells decisions"


def test_store_restore_does_not_retell_a_halt_in_the_stop_identity():
    """F4: the engine store restored to before a telling (its once keys and watch rows gone): the halt's id in the card
    record's stop identity keeps it told."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    restored, again = Store.memory(), World()
    sb2 = W.Watches(restored)
    watched(restored)
    run(sb2, again.turn("done", state="halted", question=QUESTION, card_state="halted", card_at=T0 + 1), T0 + 600)
    assert again.rings == [] and rested_said(restored) == "its open wait(s) were already told"


def test_card_record_restore_does_not_retell_a_halt_with_a_told_key():
    """F5: the card record restored to before the stop that took the question into its episode: the told once key
    (at that episode's anchor) keeps the halt told when the program halts on it again after a stretch at work."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("waiting"), T0)
    decide()
    run(sb, world.turn("done", card_state="running", card_at=T0 + 1), T0 + 100)
    path = ProgramCards()._path(W._core(PROG))
    before = path.read_bytes()                                          # the record after its first stop
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("done", state="halted", question=QUESTION, card_state="halted", card_at=T0 + 601), T0 + 600)
    anchor = stopped()["anchor"]
    assert [r["kind"] for r in world.rings] == ["halt"] and key(QUESTION, anchor) in stopped()["identity"]
    path.write_bytes(before)                                            # restored: the question not in its identity
    run(sb, world.turn("running", "3:dan", WORD["dan"]), T0 + 700)
    run(sb, world.turn("waiting", state="running", card_state="running", card_at=T0 + 701), T0 + 700)
    run(sb, world.turn("done", state="halted", card_state="halted", card_at=T0 + 801), T0 + 800)
    assert key(QUESTION, anchor) not in stopped()["identity"] or stopped()["stops"] > 1
    assert [r["kind"] for r in world.rings] == ["halt"] and told(store, key(QUESTION, anchor)) == "told"


def test_a_successor_conductors_first_decision_on_a_told_halt_rests():
    """F9: a Conductor handover whose successor's watch decides first with no facts held, on a halt already told:
    it rests (the ids are in the stop identity)."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    W.close(store, PROG)
    W.register(store, key="C0LKAC", target=COND, program=PROG, conductor=True, by="oc.sh launch", now=T0 + 500)
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("done", card_at=T0 + 701), T0 + 700)
    assert [r["kind"] for r in world.rings] == ["halt"] and rested_said(store) == "its open wait(s) were already told"


@pytest.mark.parametrize("first", ["at work", "an error end"])
def test_the_stop_transition_records_through_programcards_with_since(first):
    """§6.7: since = the turn end's time for a halt begun in that turn (the held facts' open waits, re-keyed alike,
    hold none of its ids), else None (a halt first seen under its next key at an error end is not begun later, M28);
    a re-stop keeps it; close is passed when the episode derived ended, so a changed question opens a new episode."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    if first == "at work":
        run(sb, world.turn("waiting"), T0)
        run(sb, world.turn("done", state="halted", question=QUESTION, card_state="halted", card_at=T0 + 601), T0 + 600)
        assert stopped()["since"] == stopped()["last_at"] and stopped()["stops"] == 1
    else:
        run(sb, world.turn("failed", state="halted", question=QUESTION, card_state="halted", card_at=T0 + 1), T0)
        assert stopped() is None and held(store)["open"]
        run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 300)
        run(sb, world.turn("done", card_at=T0 + 601), T0 + 600)
        assert stopped()["since"] is None and stopped()["stops"] == 1
    since, anchor = stopped()["since"], stopped()["anchor"]
    run(sb, world.turn("running", "3:dan", WORD["dan"]), T0 + 700)
    run(sb, world.turn("done", card_at=T0 + 801), T0 + 800)
    assert (stopped()["stops"], stopped()["since"], stopped()["anchor"]) == (2, since, anchor)
    run(sb, world.turn("running", "4:dan", WORD["dan"]), T0 + 900)
    run(sb, world.turn("done", question=Q2, card_at=T0 + 1001), T0 + 1000)
    new = stopped()
    assert new["anchor"] != anchor and new["stops"] == 1 and new["since"] == new["last_at"]
    assert new["identity"] == [key(Q2, new["anchor"])]


def test_the_stop_transition_keeps_decision_ids_and_rekeys_legacy_keys():
    """B31ZYM 1: with a typed wait and the program's question open, the first stop passes the decision id as issued
    and the question's key re-keyed at int(at); the told key uses that re-keyed id; at a later episode the decision id
    is still as issued, anchored to the new episode as metadata."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    world.step(sb, T0 - 100)                                            # its card record exists
    decide()
    run(sb, world.turn("done", state="halted", question=QUESTION, card_state="halted", card_at=T0 + 1), T0)
    first = stopped()
    a = first["anchor"]
    assert first["identity"] == ["D-0412", key(QUESTION, a)] and told(store, key(QUESTION, a)) == "told"
    assert told(store, key(QUESTION, "next")) is None and told(store, "D-0412") is None
    item = ProgramCards().load(W._core(PROG), strict=True)["waits"][0]
    assert (item["id"], item["decision"], item["anchor"]) == ("D-0412", "D-0412", a)
    decide(ended={"at": T0 + 650, "why": "applied", "ref": "[ap:ROW412]"})   # the episode ends: D applied, the
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)            # question superseded by a new one
    run(sb, world.turn("done", question=Q2, card_at=T0 + 701), T0 + 700)
    second = stopped()
    assert second["anchor"] != a and second["identity"] == [key(Q2, second["anchor"])]
    item = ProgramCards().load(W._core(PROG), strict=True)["waits"][0]
    assert (item["id"], item["decision"], item["anchor"]) == ("D-0412", "D-0412", a)   # as issued, never re-keyed


def test_a_new_halt_after_a_positive_ending_is_told_again():
    """§6.3: every key is scoped to one halt episode. The question told in one episode, superseded, then asked again
    in a later episode (after its episode ended positively) is a new halt and is told again, under its new key."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    a1 = stopped()["anchor"]
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("done", question=Q2, card_at=T0 + 701), T0 + 700)
    run(sb, world.turn("running", "3:dan", WORD["dan"]), T0 + 800)
    run(sb, world.turn("done", question=QUESTION, card_at=T0 + 901), T0 + 900)
    a3 = stopped()["anchor"]
    assert [r["kind"] for r in world.rings] == ["halt", "halt", "halt"] and a3 != a1
    assert told(store, key(QUESTION, a1)) == told(store, key(QUESTION, a3)) == "told"


def test_the_live_seven_ring_day_rings_once_per_halt():
    """D5 ([ap:V6J5NV] l.75): the Docket's 12-04 day through the watch, now with its stops recorded: the 06:22 first
    halt and the 11:34 changed question ring, every other re-stop rests. The first halt is told under its once key; the
    changed question follows a conflicted reading (quick_state running, its card halted), so today's rule rings it and
    its key is held in the stop's identity."""
    store, rings = docket_day()
    assert [(r[0], r[1]) for r in rings] == [("halt", "ask"), ("halt", "ask")]
    episode = stopped(DOCKET)
    assert episode["identity"] == [key(QUESTION, episode["anchor"], DOCKET)] and episode["stops"] >= 5
    told_keys = [r["key"] for r in store.read("SELECT key FROM engine_once WHERE key LIKE 'told:%'")]
    assert len(told_keys) == 1 and told_keys[0].endswith(f":halt:{DOCKET}")


def test_a_converted_decision_ending_while_its_question_stays_halted_never_retells_it():
    """[ap:U0JGAN]'s carried regression: the watch tells the program's question; the Docket converts it to a decision
    (typed_wait from its key); the decision ends while quick_state stays halted on that same question, so its legacy
    key reappears, in a new episode. That logical halt was told: the told key at the episode the decision belonged to
    keeps it told, and it never rings again."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    a1 = stopped()["anchor"]
    decide(from_key=key(QUESTION, a1))
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("done", card_at=T0 + 701), T0 + 700)
    assert stopped()["identity"] == ["D-0412"] and len(world.rings) == 1
    decide(from_key=key(QUESTION, a1), ended={"at": T0 + 750, "why": "applied", "ref": "[ap:ROW412]"})
    run(sb, world.turn("running", "3:dan", WORD["dan"]), T0 + 800)
    run(sb, world.turn("done", card_at=T0 + 901), T0 + 900)
    episode = stopped()
    assert episode["anchor"] != a1 and episode["identity"] == [key(QUESTION, episode["anchor"])]
    assert [r["kind"] for r in world.rings] == ["halt"] and rested_said(store) == "its open wait(s) were already told"
    run(sb, world.turn("running", "4:dan", WORD["dan"]), T0 + 1000)
    run(sb, world.turn("done", card_at=T0 + 1101), T0 + 1100)
    assert [r["kind"] for r in world.rings] == ["halt"]


def test_a_quick_halt_naming_no_question_carries_no_typed_identity():
    """The Conductor's ruling on G3.1: a quick halt that names no question has no typed identity
    (rules.open_waits(..., typed_identity=True) answers None), so its stops take today's rule (the existing silent-halt
    test stays as it is), while its wait is still open for the stop record."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("done", state="halted", card_state="halted", card_at=T0 + 1), T0)
    facts = held(store)
    assert facts["waits"] is None and facts["open"] == [key(None, stopped()["anchor"])]


# ------------------------------------------------------------------ U04 audit repair ([ap:S3ICPQ] A1 and A2)

def test_a_full_program_halting_after_a_positive_running_result_opens_a_new_episode():
    """A1 ([ap:S3ICPQ], [ap:QR6JQE] F1): a full program's halt opens episode A; Program Core reads its positive running
    Result as A ended resumed, and keeps that ending when its next halted Result is read, so that halt opens episode B
    at its own stop's anchor with one stop, never A's anchor or count, and no since (nothing says when B began); a
    re-stop counts B alone. The view, which the CLI and the Docket seam read, shows B. Its rings stay today's (a card
    wait carries no typed identity, R1)."""
    store, world = Store.memory(), World(full=True)
    sb = W.Watches(store)
    watched(store)
    run(sb, world.turn("done", card_state="halted", card_at=T0 + 1), T0)
    a = stopped()
    run(sb, world.turn("running", "2:dan", WORD["dan"], card_state="running", card_at=T0 + 601), T0 + 600)
    assert world.meta.program(PROG).records["stop"]["ended"] == {"at": T0 + 601, "why": "resumed", "ref": PROG}
    run(sb, world.turn("done", card_state="halted", card_at=T0 + 701), T0 + 700)
    b = stopped()
    assert b["anchor"] != a["anchor"] and (b["anchor"], b["stops"], b["since"]) == (int(b["last_at"]), 1, None)
    assert b["identity"] == [key(None, b["anchor"], source="card")]
    run(sb, world.turn("running", "3:dan", WORD["dan"]), T0 + 800)
    run(sb, world.turn("done", card_at=T0 + 901), T0 + 900)
    again = stopped()
    assert (again["anchor"], again["stops"], again["since"], again["identity"]) == (b["anchor"], 2, None, b["identity"])
    view = world.meta.program(PROG)
    assert view.records["stop"]["anchor"] == rules.rebuild_reading(view)["stop"]["anchor"] == b["anchor"]
    assert [r["kind"] for r in world.rings] == ["halt", "stalled", "stalled"]


def test_a_quick_program_halting_on_its_question_after_its_finish_opens_a_new_episode():
    """A1 ([ap:S3ICPQ], [ap:QR6JQE] F1): a quick program halts on its question in episode A, then genuinely finishes
    (quick_state done with a Result, its question cleared), read as A finished; later authorized work halts on the same
    question: a new halt, told once under episode B's key, its Stop B at that stop's own anchor with one stop and its
    since (the watch held no open wait before that turn). A's anchor, count and key never reach B; a re-stop counts B
    alone and rests."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    a = stopped()
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("done", state="done", question=None, result="[ap:RESLT1]", landed="Result",
                       heading="9:## Result", card_state="done", card_at=T0 + 701), T0 + 700)
    assert world.meta.program(PROG).records["stop"]["ended"]["why"] == "finished"
    run(sb, world.turn("running", "3:dan", WORD["dan"], state="running", question=None, result=None, landed=None,
                       heading=None, card_state="running", card_at=T0 + 801), T0 + 800)
    run(sb, world.turn("done", state="halted", question=QUESTION, card_state="halted", card_at=T0 + 901), T0 + 900)
    b = stopped()
    assert [r["kind"] for r in world.rings] == ["halt", "result", "halt"]
    assert b["anchor"] != a["anchor"] and (b["anchor"], b["stops"], b["since"]) == (int(b["last_at"]), 1, b["last_at"])
    assert b["identity"] == [key(QUESTION, b["anchor"])] and told(store, key(QUESTION, b["anchor"])) == "told"
    run(sb, world.turn("running", "4:dan", WORD["dan"]), T0 + 1000)
    run(sb, world.turn("done", card_at=T0 + 1101), T0 + 1100)
    again = stopped()
    assert (again["anchor"], again["stops"], again["since"]) == (b["anchor"], 2, b["since"])
    assert len(world.rings) == 3 and rested_said(store) == ("rested after Dan's ruling, still waiting on the same "
                                                            "open wait(s)")


def test_a_question_answered_and_asked_again_is_a_new_halt():
    """A1 with A2: a Conductor clears its question when it is answered ([ap:XUWU84]). Halted on its question, answered
    (back at work, quick_state running with its question cleared, read at a turn end), then halted on the same words:
    a new halt in a new episode, told once under its new key. A stretch at work that still names the question is the
    same unanswered halt and rests (the preserved back-from-running case)."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    a = stopped()
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("waiting", state="running", question=None, card_state="running", card_at=T0 + 651), T0 + 650)
    run(sb, world.turn("done", state="halted", question=QUESTION, card_state="halted", card_at=T0 + 701), T0 + 700)
    b = stopped()
    assert [r["kind"] for r in world.rings] == ["halt", "halt"] and b["anchor"] != a["anchor"] and b["stops"] == 1
    assert b["identity"] == [key(QUESTION, b["anchor"])]


def test_a_whitespace_only_question_rewrite_never_retells_the_same_wait():
    """A2 ([ap:S3ICPQ], [ap:QR6JQE] F2): in identity mode a told quick halt is told through its open wait, Program Core's
    canonical key (its question whitespace-collapsed), never through the raw question's text. Rewriting only the
    question's whitespace, then restoring it, keeps the normalized key, the open wait set, the episode and the Owed,
    with coverage ok and no restore: one telling, then rests, never halt, question, question."""
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb, owed=OWED)
    anchor = stopped()["anchor"]
    spaced = QUESTION.replace(" ", "  ")
    assert rules.wait_key(W._core(PROG), "quick_state", anchor, spaced) == key(QUESTION, anchor)
    for n, question in ((2, spaced), (3, QUESTION)):
        run(sb, world.turn("running", f"{n}:dan", WORD["dan"]), T0 + 200 * n)
        run(sb, world.turn("done", question=question, card_at=T0 + 200 * n + 101), T0 + 200 * n + 100)
        records = world.meta.program(PROG).records
        assert records["waits"]["coverage"]["state"] == "ok" and records["stop"]["anchor"] == anchor
        assert rules.open_waits(records, typed_identity=True) == (key(QUESTION, anchor),)
        assert held(store)["waits"] == [key(QUESTION, anchor)] and held(store)["owed"] == sorted(OWED)
        assert [r["kind"] for r in world.rings] == ["halt"]
        assert rested_said(store) == "rested after Dan's ruling, still waiting on the same open wait(s)"
    assert (stopped()["anchor"], stopped()["stops"]) == (anchor, 3)


def test_a_genuinely_different_question_still_rings_once():
    """A2: in identity mode a halted reading's question is its open wait (Program Core's canonical key), so a different
    normalized question is a new wait and rings once, as a halt, and that question's own whitespace rewrite then rests;
    a different question asked at work, which no wait carries, still rings as a question."""
    k1, k2 = key(QUESTION, int(T0)), key(Q2, int(T0))
    told_ = {**HALTED, "waits": [k1], "open": [k1]}
    assert W.facts_changed(told_, {**told_, "question": QUESTION.replace(" ", "  ")}) == []
    assert W.facts_changed(told_, {**told_, "question": Q2, "waits": [k2], "open": [k2]}) == ["halt"]
    assert W.facts_changed(snap(question="Which schema?", waits=[], open=[]),
                           snap(question="Which schema, now?", waits=[], open=[])) == ["question"]
    store, world = Store.memory(), World()
    sb = W.Watches(store)
    halted_once(store, world, sb)
    run(sb, world.turn("running", "2:dan", WORD["dan"]), T0 + 600)
    run(sb, world.turn("done", question=Q2, card_at=T0 + 701), T0 + 700)
    b = stopped()
    assert [r["kind"] for r in world.rings] == ["halt", "halt"] and b["identity"] == [key(Q2, b["anchor"])]
    run(sb, world.turn("running", "3:dan", WORD["dan"]), T0 + 800)
    run(sb, world.turn("done", question=Q2.replace(" ", "  "), card_at=T0 + 901), T0 + 900)
    assert [r["kind"] for r in world.rings] == ["halt", "halt"]
    assert (stopped()["anchor"], stopped()["stops"]) == (b["anchor"], 2)
