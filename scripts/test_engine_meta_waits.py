"""U04 P1 · Program Core waits, milestones and stop (spec [ap:06TT8A] rev 3 §5, §6.1–§6.5, §9 P1).

ProgramView.records keeps the eight keys it holds on the integrated tree (quick, resumed_at, card, why, seal, pause,
pause_dropped, read_at: U03's three included) and gains waits, milestones and stop: computed at index time by
rules.program_records from the same card read that fills records.card (one read per path, the row's earlier records as
previous) and finished at view time by rules.finish_records (the keeper's hand-in, the seal and done endings, the stop's
derived ending, coverage and revision). Legacy keys come from the one key grammar (rules.wait_key, wait_anchor,
reanchor); unknown is never empty; status and activity are untouched. In-memory store and fixture records, no
Workflowy; the card's typed sections and resumed_how are fixture dicts in the [binding] format of §6.5.
"""
from __future__ import annotations

import hashlib
import itertools
import json

import pytest

from engine.meta import Meta, rules
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.store import Store

T0 = 1_800_000_000.0
P, CORE = "[ap:PROG01]", "PROG01"
C1 = "cc-11111111-0000-0000-0000-000000000001"
FULL_NOTE = "A full program's root: no quick_state.\n"
ASK = "May I deploy the build?"
UPDATED = T0 + 40                    # quick_state's updated, as a Conductor writes it (ISO 8601, UTC)
A = int(T0 + 10)                     # the open episode's anchor in these fixtures: int(at) of its first stop
PAUSED = T0 + 100
ROOT_EDIT = {"kind": "edit", "outcome": "accepted", "target": "root-uuid", "parent": None}
CARD_EDIT = {"kind": "edit", "outcome": "accepted", "seam": "node.edit", "target": "card-uuid", "parent": None,
             "ancestors": ["dock-uuid", "root-uuid", "card-uuid"], "tags": ["prog-card"]}
UNREAD = "its card could not be read (OSError: the Library is not mounted)"


def iso(t: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def quick_note(state="running", question=None, updated=UPDATED) -> str:
    """A quick program's root note: its policy and quick_state (``updated`` an epoch time, written as ISO UTC, or the
    raw YAML text to write)."""
    lines = ["```yaml", "policy:", "  profile: quick", "quick_state:", f"  state: {state}"]
    if question is not None:
        lines.append(f"  question: {json.dumps(question)}")
    if isinstance(updated, float):
        lines.append(f'  updated: "{iso(updated)}"')
    elif updated is not None:
        lines.append(f"  updated: {updated}")
    return "\n".join(lines) + "\n```\n"


def quick(state="halted", question=ASK, updated=UPDATED) -> dict:
    """quick_records' reading of such a root."""
    return rules.quick_records(quick_note(state, question, updated))


def card(state=None, *, at=T0, text="", owed=(), resumed_at=None, how=None, stop=None, waits=None,
         milestones=None) -> dict:
    """A 📇 card record as ProgramCards.load returns it, its typed sections and resumed_how as §6.5 writes them."""
    c = {"schemaVersion": 1, "core": CORE, "root": P, "card": "card-uuid", "title": "Demo program",
         "purpose": {"text": "Demo", "at": T0 - 600, "by": "Conductor -001"},
         "owed": {"items": list(owed), "at": T0 - 600, "by": "Conductor -001"}}
    if state:
        c["result"] = {"state": state, "at": at, "text": text, "by": "Conductor -001"}
    if resumed_at is not None:
        c["resumed_at"] = resumed_at
    if how is not None:
        c["resumed_how"] = how
    for key, value in (("stop", stop), ("waits", waits), ("milestones", milestones)):
        if value is not None:
            c[key] = value
    return c


def stop(at=T0 + 10, *, identity=(), since=None, stops=1, last_at=None, ended=None, anchor=None) -> dict:
    """A card record's Stop section as ProgramCards.stop writes it (§6.1, §6.5)."""
    return {"since": since, "stops": stops, "last_at": at if last_at is None else last_at,
            "anchor": int(at) if anchor is None else anchor, "identity": sorted(identity), "ended": ended}


def typed(decision="D-0412", *, ref="[ap:FDRTH6]", since=T0 + 5, anchor="next", ended=None, from_key=None) -> dict:
    """A typed wait as ProgramCards.typed_wait writes it (§6.1): its id the decision as issued."""
    return {"id": decision, "decision": decision, "source": "typed", "ref": ref, "words": None, "since": since,
            "anchor": anchor, "ended": ended, "from": from_key}


def milestone(name="production-pass", *, on="02c6c021", at=T0 + 30, record="[ap:4NWM0T]", revision=1) -> dict:
    return {"name": name, "on": on, "at": at, "record": record, "by": "Conductor -003", "source": "typed",
            "revision": revision}


def keeper_item(decision, *, ref="[ap:ROW700]", since=T0, ended=None, **more) -> dict:
    """One wait as the Docket's hand-in would give it."""
    return {"id": decision, "decision": decision, "ref": ref, "since": since, "ended": ended, "from": None, **more}


def reading(quick_=None, card_=None, why=(), previous=None, *, at=T0 + 100, keeper=None, lifecycle=None,
            status="halted"):
    """Program Core's composition, pure: program_records at index time over one card read (``card_`` the raw record,
    ``why`` the reasons it could not be read), then finish_records at view time, over records shaped as Meta's row
    holds them. → (the row's records, the view's records)."""
    part = rules.program_records(quick_, card_, list(why), previous, core=CORE, read_at=at)
    records = {"quick": quick_, "card": None if why else rules.card_records(card_), "why": list(why), "read_at": at,
               **part}
    return records, rules.finish_records(records, keeper=keeper, lifecycle=lifecycle, status=status, read_at=at)


def items(records) -> dict:
    return {w["id"]: w for w in records["waits"]["items"]}


def cov(records, key="waits") -> dict:
    return records[key]["coverage"]


def session(sid=C1, **kw) -> dict:
    title = f"{P}-001 · Demo"
    return {"id": sid, "title": title, "role": "seat", "program": P, "socket": None, "parent": None,
            "model": "claude-opus-5-5", "created": T0 - 3600, "busy": False, "state": "ready",
            "labels": {"title": title, "kind": "conductor"}, "archived": False, "recency": T0 - 3600, **kw}


def build(note=FULL_NOTE, card_=None, *, children=None, **meta_kw):
    """The real Meta on in-memory adapters: one program (its root, registry, children and 📇 card) and its Conductor's
    session, so the step indexes it at first sight."""
    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
             "records": MemoryRecords()}
    feeds["records"].roots[P] = {"name": f"{P} 🔱 PROGRAM · Demo program #prog-root", "note": note, "id": "root-uuid",
                                 "registry": [{"number": 1, "execution": {"backend": "claude", "id": C1}}],
                                 "children": children or []}
    if card_ is not None:
        feeds["records"].cards[P] = card_
    feeds["claude"].put(session())
    clock = {"now": T0}
    meta = Meta(Store.memory(), None, feeds=feeds, clock=lambda: clock["now"], **meta_kw)
    return meta, feeds, clock


def step(meta, now: float) -> None:
    assert meta.step(now)["errors"] == []


def pause_block(at: float = PAUSED, *, lifted: float | None = None) -> str:
    """Dan's program_pause block as oc.sh pause writes it (U03 [ap:2UPBBM] §5.1)."""
    unpause = (f'  unpaused_at: "{iso(lifted)}"\n  unpaused_by: Dan\n  unpaused_via: app:phone\n' if lifted is not None
               else "  unpaused_at: null\n  unpaused_by: null\n  unpaused_via: null\n")
    return ("```yaml\nprogram_pause:\n" f'  paused_at: "{iso(at)}"\n  by: Dan\n  via: app:desktop\n  why: null\n'
            "  ref: null\n" + unpause + "```\n")


# ------------------------------------------------------------------ the key grammar (P1's first commit, B31ZYM 1)

def test_wait_anchor_and_reanchor_keep_decision_ids_as_issued():
    """B31ZYM 1: wait_key builds w:‹CORE›:‹source›:‹anchor›:‹h› (h: the first eight hex digits of SHA-256 over the
    whitespace-collapsed quick_state question, - with none; always - for a card); wait_anchor reads a legacy key's
    integer anchor or next, None for a decision id, ValueError for an id shaped like a legacy key that wait_key could
    not have built; reanchor moves a legacy key to another anchor with its source and question hash kept, and returns
    any other id exactly as issued."""
    h = hashlib.sha256(ASK.encode("utf-8")).hexdigest()[:8]
    q = rules.wait_key(CORE, "quick_state", A, ASK)
    assert q == f"w:{CORE}:quick_state:{A}:{h}"
    assert rules.wait_key(P, "quick_state", A, "  May I\n deploy   the build? ") == q        # collapsed; [ap:] form
    assert rules.wait_key(CORE, "quick_state", "next", None) == f"w:{CORE}:quick_state:next:-"
    assert rules.wait_key(CORE, "quick_state", "next", " \n ") == f"w:{CORE}:quick_state:next:-"
    assert rules.wait_key(CORE, "card", A, "any prose of a Result") == f"w:{CORE}:card:{A}:-"
    assert rules.wait_anchor(q) == A and isinstance(rules.wait_anchor(q), int)
    assert rules.wait_anchor(f"w:{CORE}:card:next:-") == "next"
    for decision in ("D-0412", "DR-20261204-053", "", "x:w:PROG01:card:next:-"):
        assert rules.wait_anchor(decision) is None
        assert rules.reanchor(decision, A + 5) == decision                  # a decision id is never re-keyed
    for malformed in ("w:", f"w:{CORE}", f"w:{CORE}:typed:next:-", f"w:{CORE.lower()}:card:next:-",
                      f"w:{CORE}:card:next:{h}", f"w:{CORE}:quick_state:0{A}:{h}", f"w:{CORE}:quick_state:{A}:{h.upper()}",
                      f"w:{CORE}:quick_state:soon:-", f"w:{CORE}:quick_state:{A}:{h}:more"):
        with pytest.raises(ValueError):
            rules.wait_anchor(malformed)
        with pytest.raises(ValueError):
            rules.reanchor(malformed, A)
    moved = rules.reanchor(rules.wait_key(CORE, "quick_state", "next", ASK), A)
    assert moved == q and rules.wait_anchor(moved) == A
    assert rules.reanchor(q, "next") == rules.wait_key(CORE, "quick_state", "next", ASK)
    assert rules.reanchor(rules.wait_key(CORE, "card", "next", None), A) == rules.wait_key(CORE, "card", A, None)
    assert rules.reanchor(q, A) == q
    for bad in (-1, True, 1.5, "later", None):
        with pytest.raises(ValueError):
            rules.wait_key(CORE, "quick_state", bad, ASK)
        with pytest.raises(ValueError):
            rules.reanchor(q, bad)
    for source in ("typed", "keeper", "Card", ""):
        with pytest.raises(ValueError):
            rules.wait_key(CORE, source, A, ASK)
    with pytest.raises(ValueError):
        rules.wait_key("", "card", A, None)


# ------------------------------------------------------------------ the rest of P1

def test_records_keep_the_old_keys_and_gain_three():
    """§5 and §10.1 on the integrated tree: records keeps the eight keys it holds on main (quick, resumed_at, card, why,
    seal, pause, pause_dropped, read_at: U03's resumed_at, pause and pause_dropped included) with the values main gives
    (quick gains only updated), and gains waits, milestones and stop: eleven keys on every path that builds records
    (the step's root read, its card re-read and the cold read, program(p, fresh=True))."""
    raw = card("halted", text="Waiting on the Manager's call.", owed=["the call"], resumed_at=T0 - 600)
    meta, f, clock = build(quick_note("halted", ASK), raw)
    step(meta, T0)
    eight = {"quick": {"state": "halted", "result": None, "question": ASK, "updated": UPDATED},
             "resumed_at": T0 - 600, "why": [], "seal": None, "pause": None, "pause_dropped": None,
             "card": {"state": "halted", "at": T0, "text": "Waiting on the Manager's call.", "owed": ["the call"],
                      "resumed_at": T0 - 600, "seal_request": None}}
    clock["now"] = T0 + 1
    views = [(meta.program(P).records, T0), (meta.program(P, fresh=True).records, T0 + 1)]
    f["records"].cards[P] = {**raw, "owed": {"items": [], "at": T0 + 3}}
    f["journal"].append(dict(CARD_EDIT))
    step(meta, T0 + 5)
    views.append((meta.program(P).records, T0 + 5))
    for records, read_at in views:
        assert set(records) == set(eight) | {"read_at", "waits", "milestones", "stop"} and len(records) == 11
        expected = {**eight, "read_at": read_at}
        if read_at == T0 + 5:
            expected["card"] = {**eight["card"], "owed": []}
        assert {k: records[k] for k in expected} == expected
        for key in ("waits", "milestones"):
            assert set(records[key]) == {"items", "coverage", "revision", "read_at"}
            assert set(records[key]["coverage"]) == {"state", "since", "why", "sources"}
            assert records[key]["read_at"] == read_at
        assert records["stop"] is None


def test_quick_halt_derives_one_legacy_wait_with_null_decision():
    """§6.3: a quick program halted on its question has one legacy wait, from quick_state: a Program Core key, decision
    null, the question as evidence, the program root as its record, no since (no stop recorded) and next as its anchor;
    its card's halted Result gives no second wait (quick_state is a quick program's halt authority)."""
    meta, f, _ = build(quick_note("halted", ASK), card("halted", text="Halted: may I deploy?"))
    step(meta, T0)
    records = meta.program(P).records
    key = rules.wait_key(CORE, "quick_state", "next", ASK)
    assert records["waits"]["items"] == [{"id": key, "decision": None, "source": "quick_state", "ref": P, "words": ASK,
                                          "since": None, "anchor": "next", "ended": None, "from": None}]
    assert cov(records) == {"state": "ok", "since": T0, "why": None, "sources": {"typed": "ok", "quick_state": "ok"}}
    assert rules.open_waits(records) == (key,) and rules.open_waits(records, typed_identity=True) == (key,)
    assert records["stop"] is None and records["milestones"]["items"] == []


def test_legacy_key_is_namespaced_and_anchored_to_the_open_episode():
    """§6.3: the key's anchor is the open episode's (the card record's stop.anchor) and its hash the question's,
    whitespace-collapsed; a wait in the episode's identity takes the episode's since, and its item's anchor is its
    key's."""
    h = hashlib.sha256(ASK.encode("utf-8")).hexdigest()[:8]
    key = f"w:{CORE}:quick_state:{A}:{h}"
    episode = stop(identity=[key], since=T0 + 2)
    _, view = reading(quick("halted", "  May I deploy\n the build?  "), card(stop=episode))
    assert list(items(view)) == [key] and rules.wait_key(CORE, "quick_state", A, ASK) == key
    assert (items(view)[key]["anchor"], items(view)[key]["since"], items(view)[key]["words"]) == (A, T0 + 2, ASK)
    assert view["stop"] == episode                                           # open: nothing ended it


def test_legacy_key_without_an_open_episode_is_next_anchored():
    """§6.3: with no episode open (no stop recorded, or the recorded one closed) the key's anchor is the literal next;
    a closed episode's identity leaves the list."""
    older = rules.wait_key(CORE, "quick_state", A, "Which branch?")
    closed = stop(identity=[older], ended={"at": T0 + 20, "why": "resumed", "ref": P})
    key = rules.wait_key(CORE, "quick_state", "next", ASK)
    for card_ in (card(), card(stop=closed)):
        _, view = reading(quick("halted", ASK), card_)
        assert list(items(view)) == [key]
        assert (items(view)[key]["anchor"], items(view)[key]["since"]) == ("next", None)
    _, full = reading(None, card("halted", text="Stopped: see Owed."))
    assert list(items(full)) == [rules.wait_key(CORE, "card", "next", None)]


def test_changed_question_supersedes_the_old_key_and_derives_a_new_one():
    """§6.3: quick_state halted on different words is a new halt: the episode's key ends superseded at quick_state's
    updated, naming the new key, which is open; with every id of its identity ended the episode reads ended."""
    old = rules.wait_key(CORE, "quick_state", A, "Which branch?")
    new = rules.wait_key(CORE, "quick_state", A, ASK)
    _, view = reading(quick("halted", ASK, updated=T0 + 50), card(stop=stop(identity=[old])))
    assert items(view)[old]["ended"] == {"at": T0 + 50, "why": "superseded", "ref": new}
    assert items(view)[new]["ended"] is None and items(view)[new]["since"] is None and items(view)[new]["words"] == ASK
    assert rules.open_waits(view) == (new,)
    assert view["stop"]["ended"] == {"at": T0 + 50, "why": "superseded", "ref": new}


def test_full_program_card_key_ignores_prose_and_card_time():
    """§6.3 and R8 (f): a full program's card key is w:‹CORE›:card:‹anchor›:- whatever its Result says or when it was
    written: a rewritten halted Result (new text, new time) is the same wait, its words the new evidence (collapsed, at
    most 240 characters); only the episode's anchor moves it."""
    key = rules.wait_key(CORE, "card", "next", None)
    long = "Rewritten: " + "x " * 300
    _, first = reading(None, card("halted", at=T0, text="Waiting on\n the Manager."))
    _, again = reading(None, card("halted", at=T0 + 900, text=long))
    assert list(items(first)) == list(items(again)) == [key]
    assert items(first)[key]["words"] == "Waiting on the Manager."
    assert items(again)[key]["words"] == " ".join(long.split())[:240]
    keyed = rules.wait_key(CORE, "card", A, None)
    _, episode = reading(None, card("halted", at=T0 + 900, text="Other words.", stop=stop(identity=[keyed])))
    assert list(items(episode)) == [keyed] and items(episode)[keyed]["ended"] is None


def test_open_waits_with_typed_identity_is_none_while_a_card_wait_is_open():
    """§5, R1 of [ap:Z0UC6S]: a full program's card wait has no typed identity, so open_waits(typed_identity=True) is
    None while one is open; a quick program's question and a decision id are typed identities."""
    key = rules.wait_key(CORE, "card", "next", None)
    _, full = reading(None, card("halted", text="Stopped."))
    assert rules.open_waits(full) == (key,) and rules.open_waits(full, typed_identity=True) is None
    _, quick_ = reading(quick("halted", ASK), card())
    assert rules.open_waits(quick_, typed_identity=True) == (rules.wait_key(CORE, "quick_state", "next", ASK),)
    _, decided = reading(None, card("running", waits=[typed()]))
    assert rules.open_waits(decided, typed_identity=True) == ("D-0412",)
    _, both = reading(None, card("halted", waits=[typed()]))
    assert rules.open_waits(both) == ("D-0412", key) and rules.open_waits(both, typed_identity=True) is None


def test_full_program_card_halt_ignores_a_delivery_resume_stamp():
    """§6.3: a resume stamp a steer's delivery left (resumed_how delivery) never ends the card wait, whenever it was
    stamped; the card source still reads ok."""
    keyed = rules.wait_key(CORE, "card", A, None)
    _, view = reading(None, card("halted", at=T0, resumed_at=T0 + 60, how="delivery", stop=stop(identity=[keyed])))
    assert items(view)[keyed]["ended"] is None and cov(view)["state"] == "ok"
    assert rules.open_waits(view) == (keyed,) and view["stop"]["ended"] is None


def test_accepted_resume_ends_the_card_wait_resumed():
    """§6.3: resumed_how accepted with resumed_at at or after the halted Result's time ends the card wait resumed (as
    does a later Result reading running); with no episode open nothing is left waiting, and the list says so (ok);
    a resume stamped before the halt ends nothing."""
    keyed = rules.wait_key(CORE, "card", A, None)
    resumed = {"at": T0 + 60, "why": "resumed", "ref": P}
    _, view = reading(None, card("halted", at=T0, resumed_at=T0 + 60, how="accepted", stop=stop(identity=[keyed])))
    assert items(view)[keyed]["ended"] == resumed and rules.open_waits(view) == ()
    assert view["stop"]["ended"] == resumed
    _, quiet = reading(None, card("halted", at=T0, resumed_at=T0 + 60, how="accepted"))
    assert quiet["waits"]["items"] == [] and cov(quiet)["state"] == "ok" and rules.open_waits(quiet) == ()
    _, before = reading(None, card("halted", at=T0, resumed_at=T0 - 60, how="accepted", stop=stop(identity=[keyed])))
    assert items(before)[keyed]["ended"] is None
    _, running = reading(None, card("running", at=T0 + 70, stop=stop(identity=[keyed])), status="running")
    assert items(running)[keyed]["ended"] == {"at": T0 + 70, "why": "resumed", "ref": P}


def test_pre_u04_resume_stamp_makes_the_card_source_unknown():
    """§6.3: a resumed_at at or after the halted Result's time with no resumed_how (stamped before U04) cannot say
    whether it was a delivery: the card source reads unknown, the wait stays listed as evidence and never ends, and
    open_waits says nothing; a stamp older than the halt says nothing about it."""
    keyed = rules.wait_key(CORE, "card", A, None)
    _, view = reading(None, card("halted", at=T0, resumed_at=T0 + 60, stop=stop(identity=[keyed])))
    assert cov(view)["sources"]["card"] == "unknown" and cov(view)["state"] == "unknown"
    assert "a resume stamped before U04 does not say whether it was a delivery" in cov(view)["why"]
    assert items(view)[keyed]["ended"] is None and view["stop"]["ended"] is None
    assert rules.open_waits(view) is None
    _, older = reading(None, card("halted", at=T0, resumed_at=T0 - 60))
    assert cov(older)["state"] == "ok"


def test_quick_state_leaving_halted_ends_its_wait_resumed_or_finished():
    """§6.3: quick_state reading running or seeded ends its wait resumed, done ends it finished, at quick_state's
    updated; the ended wait keeps the words it was read with, and the episode it was all of reads ended."""
    key = rules.wait_key(CORE, "quick_state", A, ASK)
    episode = card(stop=stop(identity=[key]))
    earlier, _ = reading(quick("halted", ASK), episode)
    for state, why, status in (("running", "resumed", "running"), ("seeded", "resumed", "running"),
                               ("done", "finished", "done")):
        _, view = reading(quick(state, None, updated=T0 + 80), episode, previous=earlier, status=status)
        ended = {"at": T0 + 80, "why": why, "ref": P}
        assert items(view)[key]["ended"] == ended and items(view)[key]["words"] == ASK
        assert rules.open_waits(view) == () and view["stop"]["ended"] == ended


def test_seal_ends_every_wait_finished_whatever_its_coverage():
    """§6.3 and R2 of [ap:Z0UC6S]: Dan's own Seal is a terminal positive ending: every open wait ends finished at the
    seal's time with the seal's handle, whatever its source's coverage (unknown, stale), and so does the episode."""
    keyed = rules.wait_key(CORE, "card", A, None)
    sealed = {"sealed": "completed", "seal": "[ap:SEAL01]", "sealed_at": T0 + 900, "seal_requested": None,
              "problems": []}
    finished = {"at": T0 + 900, "why": "finished", "ref": "[ap:SEAL01]"}
    record = card("halted", at=T0, resumed_at=T0 + 60, waits=[typed(anchor=A)], stop=stop(identity=[keyed, "D-0412"]))
    _, view = reading(None, record, lifecycle=sealed, status="sealed")
    assert cov(view)["state"] == "unknown"
    assert {wid: w["ended"] for wid, w in items(view).items()} == {keyed: finished, "D-0412": finished}
    assert view["stop"]["ended"] == finished
    earlier, _ = reading(None, card("halted", at=T0, waits=[typed(anchor=A)], stop=stop(identity=[keyed, "D-0412"])))
    _, stale = reading(None, None, why=[UNREAD], previous=earlier, lifecycle=sealed, status="sealed", at=T0 + 950)
    assert cov(stale)["state"] == "stale"
    assert {wid: w["ended"] for wid, w in items(stale).items()} == {keyed: finished, "D-0412": finished}


def test_done_ends_only_waits_whose_source_reads_ok():
    """§6.4 and R2 of [ap:Z0UC6S]: a done status ends finished only the open waits whose source reads ok, at the done
    Result's time, else quick_state's updated; a stale or unknown source's ids stay open."""
    key = rules.wait_key(CORE, "quick_state", A, ASK)
    earlier, _ = reading(quick("halted", ASK), card(stop=stop(identity=[key, "D-0412"]), waits=[typed(anchor=A)]))
    _, view = reading(quick("halted", ASK, updated=T0 + 300), None, why=[UNREAD], previous=earlier, status="done",
                      at=T0 + 300)
    assert cov(view)["sources"] == {"typed": "stale", "quick_state": "ok"}
    assert items(view)[key]["ended"] == {"at": T0 + 300, "why": "finished", "ref": P}
    assert items(view)["D-0412"]["ended"] is None and view["stop"]["ended"] is None
    _, ok = reading(None, card("done", at=T0 + 400, waits=[typed(anchor=A)], stop=stop(identity=["D-0412"])),
                    status="done", at=T0 + 500)
    assert items(ok)["D-0412"]["ended"] == {"at": T0 + 400, "why": "finished", "ref": P}
    assert ok["stop"]["ended"] == {"at": T0 + 400, "why": "finished", "ref": P}


def test_stop_ended_is_not_derived_from_done_over_an_unknown_source():
    """§6.5's clearing rule: a done status over a source that is not ok ends none of its ids, so the episode is not
    derived ended: a card source unknown by the pre-U04 rule, or a keeper hand-in that raised."""
    keyed = rules.wait_key(CORE, "card", A, None)
    _, view = reading(None, card("halted", at=T0, resumed_at=T0 + 60, stop=stop(identity=[keyed])), status="done")
    assert cov(view)["sources"]["card"] == "unknown"
    assert items(view)[keyed]["ended"] is None and view["stop"]["ended"] is None
    _, raised = reading(quick("done", None), card(stop=stop(identity=["D-0099"])), keeper=ConnectionError("down"),
                        status="done")
    assert cov(raised)["sources"]["keeper"] == "unknown" and raised["stop"]["ended"] is None
    assert rules.open_waits(raised) is None


def test_unreadable_card_with_an_earlier_reading_keeps_items_stale():
    """§6.4 and F3, on the real Meta: a card that cannot be read keeps the items its last good reading gave (typed and
    card waits, milestones, the stop), stale since that reading's time, through every later failed read; nothing ends
    and open_waits says nothing."""
    keyed = rules.wait_key(CORE, "card", A, None)
    raw = card("halted", at=T0, text="Stopped.", waits=[typed(anchor=A)], milestones=[milestone()],
               stop=stop(identity=[keyed, "D-0412"]))
    meta, f, _ = build(FULL_NOTE, raw)
    step(meta, T0 + 20)
    before = meta.program(P).records
    assert cov(before)["state"] == "ok" and set(items(before)) == {keyed, "D-0412"}
    f["records"].cards[P] = OSError("the Library is not mounted")
    f["journal"].append(dict(CARD_EDIT))
    step(meta, T0 + 40)
    for now in (T0 + 40, T0 + 60):
        records = meta.program(P).records
        assert records["waits"]["items"] == before["waits"]["items"] and records["stop"] == before["stop"]
        assert records["milestones"]["items"] == before["milestones"]["items"]
        for key in ("waits", "milestones"):
            assert (cov(records, key)["state"], cov(records, key)["since"]) == ("stale", T0 + 20)
            assert UNREAD in cov(records, key)["why"]
        assert cov(records)["sources"] == {"typed": "stale", "card": "stale"} and rules.open_waits(records) is None
        assert records["read_at"] == now
        f["journal"].append(dict(ROOT_EDIT))                         # read again, still unreadable
        step(meta, T0 + 60)


def test_unreadable_card_without_an_earlier_reading_is_unknown_never_empty():
    """§6.4: a card that cannot be read with no earlier reading reads unknown and contributes nothing: never a list one
    may trust as empty; a quick program's quick_state wait is still listed, and open_waits says nothing."""
    meta, f, _ = build(quick_note("halted", ASK), OSError("the Library is not mounted"))
    step(meta, T0)
    records = meta.program(P).records
    assert records["why"] == [UNREAD]
    assert cov(records)["state"] == "unknown" and cov(records)["sources"] == {"typed": "unknown", "quick_state": "ok"}
    assert [w["source"] for w in records["waits"]["items"]] == ["quick_state"]
    assert rules.open_waits(records) is None and rules.open_waits(records, typed_identity=True) is None
    assert cov(records, "milestones")["state"] == "unknown" and records["milestones"]["items"] == []
    assert records["stop"] is None
    _, full = reading(None, None, why=[UNREAD])
    assert full["waits"]["items"] == [] and cov(full)["sources"] == {"typed": "unknown", "card": "unknown"}
    assert cov(full)["state"] == "unknown" and rules.open_waits(full) is None


def test_quick_and_card_disagreeing_is_conflict_never_empty():
    """§6.4: a quick program whose card's current Result reads halted while quick_state is not halted (or done while it
    is) reads conflict on the quick_state source, with one problem naming both; its quick wait is still derived from
    quick_state."""
    meta, f, _ = build(quick_note("running", None), card("halted", at=T0, text="May I deploy?"))
    step(meta, T0 + 5)
    view = meta.program(P)
    assert cov(view.records)["sources"]["quick_state"] == "conflict" and cov(view.records)["state"] == "conflict"
    assert rules.open_waits(view.records) is None
    named = [p for p in view.problems if "quick_state" in p]
    assert len(named) == 1 and "running" in named[0] and "halted" in named[0]
    _, done_card = reading(quick("halted", ASK), card("done", at=T0 + 9))
    assert cov(done_card)["sources"]["quick_state"] == "conflict"
    assert list(items(done_card)) == [rules.wait_key(CORE, "quick_state", "next", ASK)]


def test_typed_and_keeper_disagreeing_on_an_ending_is_conflict():
    """§6.4, on the real Meta's hand-in: the same id open in the card record and ended in the keeper's hand-in reads
    conflict on both sources, with one problem naming both; the typed item is the one listed."""
    applied = {"at": T0 + 70, "why": "applied", "ref": "[ap:FDRTH6]"}
    meta, f, _ = build(FULL_NOTE, card("running", waits=[typed()]),
                       waits=lambda p: [keeper_item("D-0412", ended=applied)] if p == P else None)
    step(meta, T0 + 5)
    view = meta.program(P)
    c = cov(view.records)
    assert (c["sources"]["typed"], c["sources"]["keeper"], c["state"]) == ("conflict", "conflict", "conflict")
    assert items(view.records)["D-0412"] == typed()
    named = [p for p in view.problems if "D-0412" in p]
    assert len(named) == 1 and "typed" in named[0] and "keeper" in named[0]
    assert rules.open_waits(view.records) is None


def test_keeper_items_are_source_keeper_and_never_override_typed():
    """§6.4: a typed item and a keeper item with the same id: the typed item is listed as written; a keeper-only id is
    listed with source keeper (decision its id, no words, the hand-in's anchor or none); the keeper source reads ok."""
    keeper = [keeper_item("D-0412", ref="[ap:OTHER1]", since=T0 + 99, anchor=123),
              keeper_item("D-0500", ref="[ap:ROW500]", since=T0 + 50)]
    _, view = reading(None, card("running", waits=[typed()]), keeper=keeper)
    assert items(view)["D-0412"] == typed()
    assert items(view)["D-0500"] == {"id": "D-0500", "decision": "D-0500", "source": "keeper", "ref": "[ap:ROW500]",
                                     "words": None, "since": T0 + 50, "anchor": None, "ended": None, "from": None}
    assert cov(view)["sources"] == {"typed": "ok", "card": "ok", "keeper": "ok"} and cov(view)["state"] == "ok"
    assert rules.open_waits(view) == ("D-0412", "D-0500")


def test_no_hand_in_omits_the_keeper_source():
    """§5, §6.4: Meta with no hand-in (production in U04), or a hand-in answering None (no Docket), leaves the keeper
    out of the sources; a hand-in answering a list, even empty, reads ok."""
    meta, f, _ = build(FULL_NOTE, card("running"))
    step(meta, T0)
    assert "keeper" not in cov(meta.program(P).records)["sources"]
    for answer, state in ((None, None), ([], "ok")):
        meta, f, _ = build(FULL_NOTE, card("running"), waits=lambda p, a=answer: a)
        step(meta, T0)
        assert cov(meta.program(P).records)["sources"].get("keeper") == state


def test_a_typed_wait_converting_a_legacy_key_replaces_it():
    """§6.3, §6.10: a legacy wait whose source has an open typed wait whose from names a key of that source is not
    listed: the decision represents it (a quick program's question, a full program's card wait), and a full program
    so converted has a typed identity; an episode holding the converted key stays open while the decision is."""
    key = rules.wait_key(CORE, "quick_state", "next", ASK)
    _, before = reading(quick("halted", ASK), card())
    assert rules.open_waits(before) == (key,)
    _, after = reading(quick("halted", ASK), card(waits=[typed(from_key=key)]))
    assert list(items(after)) == ["D-0412"] and items(after)["D-0412"]["from"] == key
    assert rules.open_waits(after) == ("D-0412",)
    ckey = rules.wait_key(CORE, "card", "next", None)
    _, full = reading(None, card("halted", waits=[typed(from_key=ckey)]))
    assert list(items(full)) == ["D-0412"] and rules.open_waits(full, typed_identity=True) == ("D-0412",)
    keyed = rules.wait_key(CORE, "quick_state", A, ASK)
    _, episode = reading(quick("halted", ASK), card(stop=stop(identity=[keyed]), waits=[typed(from_key=keyed, anchor=A)]))
    assert list(items(episode)) == ["D-0412"] and episode["stop"]["ended"] is None


def test_revision_is_equal_for_equal_content_and_differs_otherwise():
    """§6.4: the revision is the six-byte SHA-256 token over [items, coverage state], equal for equal content on every
    reader (indexed or fresh, whatever its read_at) and different when an item or the state changes."""
    meta, f, clock = build(quick_note("halted", ASK), card(waits=[typed()], milestones=[milestone()]))
    step(meta, T0)
    indexed = meta.program(P).records
    clock["now"] = T0 + 500
    fresh = meta.program(P, fresh=True).records
    for key in ("waits", "milestones"):
        env = indexed[key]
        token = json.dumps([env["items"], env["coverage"]["state"]], sort_keys=True, separators=(",", ":"))
        assert env["revision"] == int.from_bytes(hashlib.sha256(token.encode()).digest()[:6], "big")
        assert fresh[key]["revision"] == env["revision"] and (fresh[key]["read_at"], env["read_at"]) == (T0 + 500, T0)
    _, changed = reading(quick("halted", "Another question?"), card(waits=[typed()]))
    assert changed["waits"]["revision"] != indexed["waits"]["revision"]
    _, ok = reading(None, card("halted"))
    _, unknown = reading(None, card("halted", resumed_at=T0 + 60))
    assert ok["waits"]["items"] == unknown["waits"]["items"]
    assert ok["waits"]["revision"] != unknown["waits"]["revision"]


def test_open_waits_is_none_unless_coverage_is_ok():
    """§5 open_waits: the sorted ids of the open waits only when the waits' coverage reads ok; None otherwise (no
    records, no envelope, no coverage, stale, unknown, conflict, not_read): never an empty answer one may trust."""
    item = {"id": "D-1", "decision": "D-1", "source": "typed", "ended": None}
    ended = {"id": "D-0", "decision": "D-0", "source": "typed", "ended": {"at": None, "why": "withdrawn", "ref": None}}
    for records in (None, {}, {"waits": None}, {"waits": {"items": [item]}}):
        assert rules.open_waits(records) is None
    for state in ("stale", "unknown", "conflict", "not_read"):
        records = {"waits": {"items": [item], "coverage": {"state": state}}}
        assert rules.open_waits(records) is None and rules.open_waits(records, typed_identity=True) is None
    assert rules.open_waits({"waits": {"items": [ended, item], "coverage": {"state": "ok"}}}) == ("D-1",)
    assert rules.open_waits({"waits": {"items": [], "coverage": {"state": "ok"}}}) == ()


def test_status_stays_running_with_an_open_wait_and_a_running_leg():
    """§6.6, invariant 3: a stopped Conductor whose program has a leg running reads status running, while records.waits
    holds its open wait and records.stop shows the halt: status is never "no open wait"."""
    keyed = rules.wait_key(CORE, "card", A, None)
    children = [{"id": "sock-uuid", "name": "[ap:SOCK01] ⚖️ DISPATCHED · RESULT · Demo · build · Leg 1 #prog-result",
                 "created": T0 - 60}]
    meta, f, _ = build(FULL_NOTE, card("halted", at=T0, text="Stopped: the Manager's call.",
                                       stop=stop(identity=[keyed], since=T0 + 10)), children=children)
    step(meta, T0 + 20)
    view = meta.program(P)
    assert view.status == "running" and [r.socket for r in view.running] == ["[ap:SOCK01]"]
    assert rules.open_waits(view.records) == (keyed,)
    assert (view.records["stop"]["since"], view.records["stop"]["stops"], view.records["stop"]["ended"]) == \
        (T0 + 10, 1, None)


# The §4.7 eleven-row table (W5-B.5 restored): rules.program_status and rules.program_activity over every combination
# below, program_status read with turn_live and open_legs both set from the open-work axis (Row 7's running Result
# included). rules.program_activity's answers still come from the U04 merge-base table.
TABLE_LIFECYCLES = (None, {"sealed": None}, {"sealed": "completed"}, {"sealed": "stopped"})
TABLE_CARDS = (None, {"state": "done", "at": T0}, {"state": "halted", "at": T0}, {"state": "running", "at": T0},
               {"state": "done", "at": T0, "resumed_at": T0 + 1}, {"state": "halted", "at": T0, "resumed_at": T0 + 1})
TABLE_QUICK = (None, "seeded", "running", "halted", "done", "sealed", "paused")
TABLE_PAUSES = (None, {"unknown": "is doubled (2 blocks)"},
                {"in_force": True, "since": T0, "by": "Dan", "via": "cli", "why": None, "ref": None, "ended": None},
                {"in_force": False, "since": T0, "by": "Dan", "via": "cli", "why": None, "ref": None,
                 "ended": {"by": "unpause", "at": T0 + 30}})
STATUS_CODE = {"S": "sealed", "P": "paused", "R": "running", "H": "halted", "D": "done", "U": "UNKNOWN"}
# one line per (lifecycle, open work, card) in product order; each line's 28 codes run over (quick_state, pause)
STATUS_TABLE = (
    "UUPURUPRRUPRHUPHDUPDUUPUUUPU" "DUPDDUPDDUPDDUPDDUPDDUPDDUPD" "HUPHHUPHHUPHHUPHHUPHHUPHHUPH"
    + "RUPRRUPRRUPRRUPRRUPRRUPRRUPR"
    + "UUPURUPRRUPRHUPHDUPDUUPUUUPU" "UUPURUPRRUPRHUPHDUPDUUPUUUPU"
    + "RUPRRUPRRUPRRUPRRUPRRUPRRUPR" * 6
    + "UUPURUPRRUPRHUPHDUPDUUPUUUPU" "DUPDDUPDDUPDDUPDDUPDDUPDDUPD" "HUPHHUPHHUPHHUPHHUPHHUPHHUPH"
    + "RUPRRUPRRUPRRUPRRUPRRUPRRUPR"
    + "UUPURUPRRUPRHUPHDUPDUUPUUUPU" "UUPURUPRRUPRHUPHDUPDUUPUUUPU"
    + "RUPRRUPRRUPRRUPRRUPRRUPRRUPR" * 6
    + "SSSSSSSSSSSSSSSSSSSSSSSSSSSS" * 24
)
TABLE_STATUSES = ("sealed", "paused", "running", "halted", "done", "UNKNOWN")
TABLE_CONDUCTORS = (None, {"state": "busy"}, {"state": "waiting"}, {"state": "idle"}, {"state": "UNKNOWN"})
TABLE_CONDUCTOR_STATUSES = (rules.ConductorStatus.NO_ROW, rules.ConductorStatus.UNKNOWN, rules.ConductorStatus.NOT_LIVE)
ACTIVITY_CODE = {"s": "sealed", "w": "working", "a": "waiting", "r": "resting", "n": "no live Conductor",
                 "u": "UNKNOWN"}
# one line per status; each line's 30 codes run over (conductor, conductor_status, busy)
ACTIVITY_TABLE = "ssssssssssssssssssssssssssssss" + "nwuwnwwwwwwwawawawrwrwrwuwuwuw" * 5


def test_program_status_is_untouched_by_u04():
    """§4.7's eleven-row table (W5-B.5 restored): program_status over every combination of lifecycle, open work
    (turn_live and open_legs from the same axis), card verdict, quick_state and pause (None, unknown, in force,
    ended: U03's axis), and program_activity over status, Conductor, conductor_status and busy, answer exactly this
    table; result_now and card_verdict likewise over the table's cards."""
    status_cases = itertools.product(TABLE_LIFECYCLES, (False, True), TABLE_CARDS, TABLE_QUICK, TABLE_PAUSES)
    assert len(STATUS_TABLE) == 4 * 2 * 6 * 7 * 4
    for (life, work, card_, q, pause), code in zip(status_cases, STATUS_TABLE, strict=True):
        got = rules.program_status(life, turn_live=work, open_legs=work, card=card_, quick_state=q, pause=pause)
        assert got == STATUS_CODE[code], (life, work, card_, q, pause)
    activity_cases = itertools.product(TABLE_STATUSES, TABLE_CONDUCTORS, TABLE_CONDUCTOR_STATUSES, (False, True))
    for (status, conductor, conductor_status, busy), code in zip(activity_cases, ACTIVITY_TABLE, strict=True):
        assert rules.program_activity(status, conductor, conductor_status, busy=busy) == ACTIVITY_CODE[code]
    assert [rules.result_now(c) for c in TABLE_CARDS] == [None, "done", "halted", "running", None, None]
    assert [rules.card_verdict(c) for c in TABLE_CARDS] == [None, "done", "halted", None, None, None]


def test_old_program_without_a_stop_section_reads_stop_none():
    """§6.5 Old records: a card record without stop reads records.stop None (no stop recorded; the first stop is unknown,
    never invented), its waits still read; an index row written before U04 (no envelopes) reads unknown until its next
    read, never an empty list one may trust."""
    meta, f, _ = build(FULL_NOTE, card("halted", text="Stopped."))
    step(meta, T0)
    records = meta.program(P).records
    assert records["stop"] is None and cov(records)["state"] == "ok"
    assert [w["since"] for w in records["waits"]["items"]] == [None]
    old = {"quick": None, "resumed_at": None, "card": rules.card_records(card("halted")), "why": [], "seal": None,
           "pause": None, "pause_dropped": None, "read_at": T0}
    view = rules.finish_records(old, keeper=None, lifecycle=None, status="halted", read_at=T0)
    assert view["stop"] is None and set(view) == set(old) | {"waits", "milestones", "stop"}
    for key in ("waits", "milestones"):
        assert view[key]["items"] == [] and view[key]["coverage"]["state"] == "unknown"
    assert rules.open_waits(view) is None


def test_reading_old_records_writes_nothing(tmp_path):
    """No physical backfill (invariant 6): Meta's step, a card re-read and a cold read over old-shaped records (cards
    with no stop, waits, milestones or resumed_how, read through the real ProgramCards.load from their Library files)
    leave every card file byte-identical and the folder with no new file, add no schema step and no meta_* column; the
    readings live inside the index row's existing records JSON."""
    from engine.meta import index
    from program_cards import ProgramCards
    folder = tmp_path / "cards"
    folder.mkdir()
    cards = ProgramCards(folder=folder, lock_dir=tmp_path / "locks")
    old = {"PROG01": card("halted", text="Stopped: the call.", resumed_at=T0 - 900),
           "PROG02": {**card("done", at=T0 - 50), "core": "PROG02", "root": "[ap:PROG02]"}}
    for core, record in old.items():
        (folder / f"{core}.json").write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    before = {p.name: p.read_bytes() for p in folder.iterdir()}

    class FileRecords(MemoryRecords):
        def card(self, handle):
            self.card_reads += 1
            return cards.load(handle)

    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
             "records": FileRecords()}
    second = "cc-22222222-0000-0000-0000-000000000002"
    for handle, note, sid in ((P, quick_note("halted", ASK), C1), ("[ap:PROG02]", FULL_NOTE, second)):
        feeds["records"].roots[handle] = {"name": f"{handle} 🔱 PROGRAM · Old #prog-root", "note": note,
                                          "id": f"root-{handle}", "children": [],
                                          "registry": [{"number": 1, "execution": {"backend": "claude", "id": sid}}]}
        feeds["claude"].put({**session(sid), "program": handle, "title": f"{handle}-001 · Old"})
    store = Store.memory()
    meta = Meta(store, None, feeds=feeds, clock=lambda: T0)
    for _ in range(3):
        step(meta, T0)
    feeds["journal"].append({**CARD_EDIT, "ancestors": ["dock-uuid", f"root-{P}", "card-uuid"]})
    step(meta, T0 + 5)
    for handle in (P, "[ap:PROG02]"):
        assert set(meta.program(handle).records) >= {"waits", "milestones", "stop"}
        assert meta.program(handle, fresh=True).records["stop"] is None
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
    # no step beyond the index's own declared schema (3 when U04 landed; U05's attributed landing is step 4)
    assert [dict(r) for r in store.read("SELECT name, version FROM engine_schema WHERE name=?",
                                        (index.SCHEMA_NAME,))] == [{"name": "meta.index", "version": len(index.SCHEMA)}]
    row = index.program(store, P)                   # the index row as stored (its columns, records JSON parsed)
    assert list(row) == ["handle", "core", "root_id", "name", "kind", "promoted", "status", "registry", "conductor",
                         "conductor_n", "launched_by", "read_at", "version", "updated_at", "records"]
    assert {"waits", "milestones", "stop"} <= set(row["records"])


def test_wait_ended_by_a_wake_or_a_running_leg_never():
    """Invariant 5, positive endings only, on the real Meta: a halted quick program's wait and its stop episode stay
    open across a wake (its Conductor's session working again) and a new open leg; status and activity move, the wait
    and its revision do not."""
    key = rules.wait_key(CORE, "quick_state", A, ASK)
    meta, f, _ = build(quick_note("halted", ASK), card("halted", text=ASK, stop=stop(identity=[key], since=T0 + 10)))
    step(meta, T0 + 20)
    before = meta.program(P).records
    assert rules.open_waits(before) == (key,)
    f["claude"].put(session(busy=True, recency=T0 + 30))
    f["records"].roots[P]["children"] = [{"id": "sock1", "created": T0 + 31,
                                          "name": "[ap:SOCK01] ⚖️ DISPATCHED · RESULT · Demo · build · Leg 2 #prog-result"}]
    f["journal"].append({"kind": "create", "outcome": "accepted", "target": "sock1", "parent": "root-uuid"})
    step(meta, T0 + 40)
    view = meta.program(P)
    assert view.status == "running" and view.activity == "working" and view.running
    assert rules.open_waits(view.records) == (key,) and items(view.records)[key]["ended"] is None
    assert view.records["stop"]["ended"] is None
    assert view.records["waits"]["revision"] == before["waits"]["revision"]


def test_every_wait_item_carries_its_anchor_as_metadata():
    """B31ZYM 1: a legacy item's anchor is its key's (an integer or next); a typed item's is the one its record holds;
    a keeper item's is the hand-in's, else null; no typed or keeper id or decision carries an anchor."""
    key = rules.wait_key(CORE, "quick_state", A, ASK)
    keeper = [keeper_item("D-0700", anchor=A), keeper_item("D-0701")]
    record = card(stop=stop(identity=[key, "D-0412"]), waits=[typed(anchor=A), typed("D-0413", anchor="next")])
    _, view = reading(quick("halted", ASK), record, keeper=keeper)
    got = items(view)
    assert got[key]["anchor"] == rules.wait_anchor(key) == A
    assert (got["D-0412"]["anchor"], got["D-0413"]["anchor"]) == (A, "next")
    assert (got["D-0700"]["anchor"], got["D-0701"]["anchor"]) == (A, None)
    for wid in ("D-0412", "D-0413", "D-0700", "D-0701"):
        assert got[wid]["id"] == got[wid]["decision"] == wid and str(A) not in wid and "next" not in wid
    _, unanchored = reading(quick("halted", ASK), card())
    assert [w["anchor"] for w in unanchored["waits"]["items"]] == ["next"]


def test_legacy_key_takes_the_anchor_from_the_stop_record_not_an_id():
    """B31ZYM 1: an open episode whose identity holds only a decision id still keys a new legacy wait at its
    stop.anchor; and the episode's anchor is always stop.anchor, never an anchor read back from an id."""
    _, view = reading(quick("halted", ASK), card(stop=stop(identity=["D-0412"]), waits=[typed(anchor=A)]))
    assert rules.wait_key(CORE, "quick_state", A, ASK) in items(view)
    elsewhere = rules.wait_key(CORE, "quick_state", A - 3600, "Which branch?")
    _, view = reading(quick("halted", ASK), card(stop=stop(identity=[elsewhere])))
    assert rules.wait_key(CORE, "quick_state", A, ASK) in items(view)


def test_a_positive_ending_read_once_survives_the_next_halted_reading():
    """A1 ([ap:S3ICPQ], [ap:QR6JQE] F1), pure: an ending Program Core read for a legacy wait of the open episode is kept
    through later readings until the next stop closes that episode, so a newer halted record never reopens it: a full
    program's running Result (resumed) or done Result (finished); quick_state done or running once it no longer names
    the wait's question (a Conductor clears its question when it is answered). The kept ending stays on the episode's
    key and derives the stop's ending; the new halt is keyed at next, a new wait. quick_state still naming the same
    question is the same halt (the halt-rest rule), and a superseded key is read from the live question: neither is
    kept. The kept ending lapses once the card record's stop moves to a new episode, and never reaches the view."""
    ckey = rules.wait_key(CORE, "card", A, None)
    episode = stop(identity=[ckey])
    halted, _ = reading(None, card("halted", at=T0, stop=episode))
    for state, why, status in (("running", "resumed", "running"), ("done", "finished", "done")):
        moved, view = reading(None, card(state, at=T0 + 60, stop=episode), previous=halted, status=status)
        ended = {"at": T0 + 60, "why": why, "ref": P}
        assert view["stop"]["ended"] == ended
        _, again = reading(None, card("halted", at=T0 + 120, stop=episode), previous=moved, at=T0 + 200)
        assert items(again)[ckey]["ended"] == ended and again["stop"]["ended"] == ended
        assert rules.open_waits(again) == (rules.wait_key(CORE, "card", "next", None),)
        assert set(again["waits"]) == {"items", "coverage", "revision", "read_at"}
    qkey = rules.wait_key(CORE, "quick_state", A, ASK)
    episode = card(stop=stop(identity=[qkey]))
    asked, _ = reading(quick("halted", ASK), episode)
    for state, question, why, kept in (("done", None, "finished", True), ("running", None, "resumed", True),
                                       ("running", ASK, "resumed", False),
                                       ("running", "  May I  deploy\tthe build? ", "resumed", False)):
        moved, view = reading(quick(state, question, updated=T0 + 80), episode, previous=asked,
                              status="done" if state == "done" else "running")
        assert view["stop"]["ended"] == {"at": T0 + 80, "why": why, "ref": P}       # read as ended at once, either way
        _, again = reading(quick("halted", ASK, updated=T0 + 150), episode, previous=moved, at=T0 + 200)
        if kept:
            assert items(again)[qkey]["ended"] == {"at": T0 + 80, "why": why, "ref": P}
            assert again["stop"]["ended"]["why"] == why
            assert rules.open_waits(again) == (rules.wait_key(CORE, "quick_state", "next", ASK),)
        else:
            assert items(again)[qkey]["ended"] is None and again["stop"]["ended"] is None
            assert rules.open_waits(again) == (qkey,)
    moved, view = reading(quick("halted", "Which branch?", updated=T0 + 80), episode, previous=asked)
    assert view["stop"]["ended"]["why"] == "superseded"
    _, back = reading(quick("halted", ASK, updated=T0 + 150), episode, previous=moved, at=T0 + 200)
    assert items(back)[qkey]["ended"] is None and rules.open_waits(back) == (qkey,)
    finished, _ = reading(quick("done", None, updated=T0 + 80), episode, previous=asked, status="done")
    later = rules.wait_key(CORE, "quick_state", int(T0 + 300), ASK)
    _, after = reading(quick("halted", ASK, updated=T0 + 350), card(stop=stop(at=T0 + 300, identity=[later])),
                       previous=finished, at=T0 + 400)
    assert rules.open_waits(after) == (later,) and after["stop"]["ended"] is None


# ------------------------------------------------------------------ U03 composition and the read paths (beyond §9's names)

def test_a_pause_over_an_underlying_done_ends_no_wait_by_status():
    """The Conductor's integration reading ([ap:Y9S7LU]; U03 [ap:2UPBBM] §6.2, §6.4: a pause ends no wait): Program Core
    hands finish_records the view's actual status, paused while a pause is in force, never pause["underlying"], so the
    status-keyed done ending does not fire on a paused done record; once unpaused, done ends the ok-source waits.
    Per-source positive endings still apply under a pause; U03's pause.changed is still recorded on a re-read and
    never at first sight."""
    record = card("done", at=T0 + 50, text="Done.", waits=[typed(anchor=A)], stop=stop(identity=["D-0412"]))
    meta, f, _ = build(FULL_NOTE + pause_block(), record)
    step(meta, T0 + 200)
    view = meta.program(P)
    assert view.status == "paused" and view.pause["underlying"] == "done"
    assert items(view.records)["D-0412"]["ended"] is None and view.records["stop"]["ended"] is None
    assert [e for e in meta.changes().events if e.kind == "pause.changed"] == []
    f["records"].roots[P]["note"] = FULL_NOTE + pause_block(lifted=PAUSED + 300)
    f["journal"].append(dict(ROOT_EDIT))
    step(meta, T0 + 450)
    view = meta.program(P)
    finished = {"at": T0 + 50, "why": "finished", "ref": P}
    assert view.status == "done" and items(view.records)["D-0412"]["ended"] == finished
    assert view.records["stop"]["ended"] == finished
    assert len([e for e in meta.changes().events if e.kind == "pause.changed"]) == 1
    key = rules.wait_key(CORE, "quick_state", A, ASK)
    meta, f, _ = build(quick_note("done", None, updated=T0 + 90) + pause_block(), card(stop=stop(identity=[key])))
    step(meta, T0 + 200)
    view = meta.program(P)
    assert view.status == "paused" and view.pause["underlying"] == "done"
    assert items(view.records)[key]["ended"] == {"at": T0 + 90, "why": "finished", "ref": P}


def test_one_card_read_per_path_feeds_records_and_the_three_readings():
    """§6.4 where they are computed: the step's root read, its card re-read and the cold read each read the card once
    and compute the three readings from that read; a card re-read that finds nothing changed leaves the row as it was."""
    meta, f, clock = build(FULL_NOTE, card("halted", text="Stopped."))
    step(meta, T0)
    reads = f["records"].card_reads
    f["journal"].append(dict(CARD_EDIT))
    step(meta, T0 + 5)
    assert f["records"].card_reads == reads + 1 and meta.program(P).records["read_at"] == T0
    f["records"].cards[P] = card("halted", text="Stopped.", waits=[typed()])
    f["journal"].append(dict(CARD_EDIT))
    step(meta, T0 + 10)
    records = meta.program(P).records
    assert f["records"].card_reads == reads + 2 and records["read_at"] == T0 + 10 and "D-0412" in items(records)
    reads = f["records"].card_reads
    clock["now"] = T0 + 20
    fresh = meta.program(P, fresh=True).records
    assert f["records"].card_reads == reads + 1 and "D-0412" in items(fresh) and fresh["read_at"] == T0 + 20


def test_quick_records_gains_updated_parsed_as_the_card_writer_parses_it():
    """§6.3: quick_records gains updated, epoch seconds parsed as program_cards._state parses quick_state's updated
    (ISO text, Z as UTC and a time with no zone as Eastern; a YAML timestamp; a number as written); null when absent or
    unparseable; the other three fields as before."""
    from program_cards import _state
    for raw in (f'"{iso(T0)}"', iso(T0), '"2026-12-05T00:55:00"', "2026-12-05 00:55:00", "1800000123",
                '"yesterday"', '"2026-12-05 00:55 EST"'):
        note = quick_note("halted", ASK, updated=raw)
        assert rules.quick_records(note)["updated"] == _state({"note": note})[1]["at"], raw
    assert rules.quick_records(quick_note("halted", ASK, updated=f'"{iso(T0)}"'))["updated"] == T0
    assert rules.quick_records(quick_note("halted", ASK, updated='"yesterday"'))["updated"] is None
    assert rules.quick_records(quick_note("running", None, updated=None)) == {"state": "running", "result": None,
                                                                              "question": None, "updated": None}
    assert rules.quick_records(FULL_NOTE) is None
