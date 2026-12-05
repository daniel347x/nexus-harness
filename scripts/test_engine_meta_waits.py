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
