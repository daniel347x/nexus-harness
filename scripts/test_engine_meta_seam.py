"""U04 P3 · Program Core's probe and rebuild seam (spec [ap:06TT8A] rev 3 §6.8–§6.10, §9 G3.3).

The Docket's two read-side doors over Program Core, locked before either one exists. ``rules.milestone_verdict`` is the
milestone probe: only a complete typed milestone whose name (and ``on``, when the caller names one) matches, whose
``at`` is strictly later than the caller's ``after`` and whose ``revision`` equals the caller's when one is given, is
``met``; a keeper item, prose, an incomplete candidate, a stale/unknown/conflict reading and a missing record never
satisfy it and never deny it either (unknown), and it never reads a clock or writes. ``rules.rebuild_reading`` is the
rebuild consumption contract: typed items only, the unresolved legacy waits listed as evidence, the envelope's
coverage/revision/read_at, the view's stop, status, lifecycle, acting Conductor and version.

Thirteen G3.3 tests drive the real paths: Meta's step over the in-memory feeds (P1's fixtures) and, where the card
record itself is the subject, a real ``ProgramCards`` over ``tmp_path`` read back through a Records adapter as
production's ``WorkflowyRecords.card`` reads it. Test-only: neither function exists at this head, so every test here is
red at the missing function (§9's fail-first).
"""
from __future__ import annotations

import json
import types

from engine.meta import Meta, rules
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.store import Store
from test_engine_meta_waits import (ASK, CARD_EDIT, CORE, FULL_NOTE, P, T0, build, card, keeper_item, milestone,
                                    quick_note, session, step, stop, typed)
from test_program_cards import store as card_store

P2, CORE2 = "[ap:PROG02]", "PROG02"
T1 = T0 + 60.5                     # the full program's open episode's first stop (its anchor: int(T1))
C2 = "cc-22222222-0000-0000-0000-000000000002"

_MISSING = object()


def verdict(view, expected, item=_MISSING, **probe):
    """One locked probe call: exactly ``{verdict, item, why}``, ``why`` a str, the expected verdict and (when given)
    item. Returns the answer so a test can inspect the selected item's fields."""
    got = rules.milestone_verdict(view, **probe)
    assert set(got) == {"verdict", "item", "why"}, got
    assert isinstance(got["why"], str), got
    assert got["verdict"] == expected, got
    if item is not _MISSING:
        assert got["item"] == item, got
    return got


def hand_view(records, *, status="halted", lifecycle=None):
    """A ProgramView-shaped reading for the two states Meta cannot produce in U04 (a milestones coverage of conflict, a
    keeper milestone): the probe reads only records, lifecycle and status."""
    return types.SimpleNamespace(handle=P, status=status, lifecycle=lifecycle or {"sealed": None}, records=records,
                                 coverage={}, version=0, conductor=None, tenures=())


class FileRecords(MemoryRecords):
    """MemoryRecords whose 📇 card read is the Library's local file, exactly as production's ``WorkflowyRecords.card``
    reads it (``ProgramCards.load``; mtime-cached, never Workflowy)."""

    def __init__(self, cards):
        super().__init__()
        self._library = cards

    def card(self, handle):
        self.card_reads += 1
        return self._library.load(handle)


def library(tmp_path, *, clock=None):
    """A real ProgramCards over tmp_path, its folder made ready for a fixture record written by path."""
    cards = card_store(tmp_path, clock=clock)
    cards.folder.mkdir(parents=True, exist_ok=True)
    return cards


def put_card(cards, record):
    """Write one fixture card record to the Library file the given ProgramCards reads."""
    path = cards.folder / f"{record['core']}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return path


def meta_with(cards, programs):
    """The real Meta over ``(handle, root note, session id)`` programs, each card read through ``cards``."""
    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
             "records": FileRecords(cards)}
    for handle, note, sid in programs:
        feeds["records"].roots[handle] = {
            "name": f"{handle} 🔱 PROGRAM · Demo program #prog-root", "note": note, "id": f"root-{handle}",
            "registry": [{"number": 1, "execution": {"backend": "claude", "id": sid}}], "children": []}
        feeds["claude"].put({**session(sid), "program": handle, "title": f"{handle}-001 · Demo"})
    return Meta(Store.memory(), None, feeds=feeds, clock=lambda: T0), feeds


# ------------------------------------------------------------------ the milestone probe (§6.8)

def test_probe_met_needs_name_on_record_source_at_and_freshness():
    """§6.8: a complete typed milestone under ok coverage is met with that milestone as its item; another name or
    another on is unmet; after at or past its at is not fresh (strictly later evidence is); a matching revision probe
    is met, another revision unmet; with on omitted any on matches and the latest is selected."""
    first = milestone(name="production-pass", on="commit-a", at=T0 + 30, revision=1)
    second = milestone(name="production-pass", on="commit-b", at=T0 + 40, revision=None)
    other = milestone(name="other-name", on="commit-a", at=T0 + 50, revision=1)
    meta, _, _ = build(FULL_NOTE, card("halted", text="Stopped.", milestones=[first, second, other]))
    step(meta, T0)
    view = meta.program(P)
    assert view.records["milestones"]["coverage"]["state"] == "ok"
    assert view.records["milestones"]["items"] == [first, second, other]
    assert verdict(view, "met", first, name="production-pass", on="commit-a")
    assert verdict(view, "unmet", None, name="another-name", on="commit-a")
    assert verdict(view, "unmet", None, name="production-pass", on="commit-z")
    assert verdict(view, "unmet", None, name="production-pass", on="commit-a", after=T0 + 30)
    assert verdict(view, "unmet", None, name="production-pass", on="commit-a", after=T0 + 31)
    assert verdict(view, "met", first, name="production-pass", on="commit-a", after=T0 + 29)
    assert verdict(view, "met", first, name="production-pass", on="commit-a", revision=1)
    assert verdict(view, "unmet", None, name="production-pass", on="commit-a", revision=2)
    assert verdict(view, "met", second, name="production-pass")


def test_probe_missing_at_record_or_revision_is_unknown_never_met():
    """§6.8 step 4: a candidate missing at, one missing record, and one whose revision is null for a probe with a
    revision are incomplete, so the answer is unknown, never met (and never unmet); M8 (met without record) must turn
    this red, so the record-less candidate carries its at."""
    no_at = {**milestone(name="missing-at"), "at": None}
    no_record = {**milestone(name="missing-record", at=T0 + 31), "record": None}
    no_revision = milestone(name="revision-unknown", at=T0 + 32, revision=None)
    meta, _, _ = build(FULL_NOTE, card("halted", text="Stopped.", milestones=[no_at, no_record, no_revision]))
    step(meta, T0)
    view = meta.program(P)
    assert view.records["milestones"]["coverage"]["state"] == "ok"
    assert verdict(view, "unknown", None, name="missing-at")
    assert verdict(view, "unknown", None, name="missing-record")
    assert verdict(view, "unknown", None, name="revision-unknown", revision=1)


def test_probe_ok_and_no_match_is_unmet():
    """§6.8 step 5: ok coverage and no candidate of the name (a typed milestone of another name, and an empty list) is
    unmet with no item, never unknown."""
    meta, _, _ = build(FULL_NOTE, card("halted", text="Stopped.", milestones=[milestone(name="landed")]))
    step(meta, T0)
    assert verdict(meta.program(P), "unmet", None, name="production-pass", on="02c6c021")
    meta, _, _ = build(FULL_NOTE, card("halted", text="Stopped."))
    step(meta, T0)
    view = meta.program(P)
    assert view.records["milestones"]["items"] == []
    assert verdict(view, "unmet", None, name="production-pass")


def test_probe_done_or_sealed_and_unmet_is_unmeetable():
    """§6.8 step 5: the same no-match under a done status and under Dan's Seal is unmeetable (no evidence can arrive);
    a complete matching milestone already recorded on a done program is still met."""
    meta, _, _ = build(FULL_NOTE, card("done", at=T0 + 5, text="Done."))
    step(meta, T0 + 10)
    done = meta.program(P)
    assert done.status == "done"
    assert verdict(done, "unmeetable", None, name="production-pass")
    meta, f, _ = build(FULL_NOTE, card("halted", text="Stopped."))
    f["records"].seals[P] = {"state": "sealed", "outcome": "completed", "seal": "[ap:SEAL01]",
                             "sealed_at": (T0 + 100) * 1000}
    step(meta, T0)
    sealed = meta.program(P)
    assert sealed.lifecycle["sealed"] == "completed"
    assert verdict(sealed, "unmeetable", None, name="production-pass")
    meta, _, _ = build(FULL_NOTE, card("done", at=T0 + 5, text="Done.", milestones=[milestone()]))
    step(meta, T0 + 10)
    recorded = meta.program(P)
    assert recorded.status == "done"
    assert verdict(recorded, "met", milestone(), name="production-pass", on="02c6c021")


def test_probe_stale_unknown_or_conflict_is_unknown():
    """§6.8 step 1: a milestones envelope whose coverage is stale (a kept item would match), unknown (nothing kept),
    conflict (hand-built: Meta cannot produce one in U04), or absent (records None) reads unknown, never met or
    unmet."""
    item = milestone()
    meta, f, _ = build(FULL_NOTE, card("halted", text="Stopped.", milestones=[item]))
    step(meta, T0)
    assert meta.program(P).records["milestones"]["items"] == [item]
    f["records"].cards[P] = OSError("the Library is not mounted")
    f["journal"].append(dict(CARD_EDIT))
    step(meta, T0 + 40)
    stale = meta.program(P)
    assert stale.records["milestones"]["coverage"]["state"] == "stale"
    assert stale.records["milestones"]["items"] == [item]
    assert verdict(stale, "unknown", None, name="production-pass", on="02c6c021")
    meta, _, _ = build(FULL_NOTE, OSError("the Library is not mounted"))
    step(meta, T0)
    unknown = meta.program(P)
    assert unknown.records["milestones"]["coverage"]["state"] == "unknown"
    assert verdict(unknown, "unknown", None, name="production-pass", on="02c6c021")
    conflict = hand_view({"milestones": {"items": [item],
                                         "coverage": {"state": "conflict", "since": T0, "why": "typed and keeper disagree",
                                                      "sources": {"typed": "conflict"}},
                                         "revision": 0, "read_at": T0}})
    assert verdict(conflict, "unknown", None, name="production-pass", on="02c6c021")
    meta, f, _ = build(FULL_NOTE, card("halted", text="Stopped.", milestones=[item]))
    step(meta, T0)
    del f["records"].roots[P]
    empty = meta.program(P, fresh=True)
    assert empty.records is None
    assert verdict(empty, "unknown", None, name="production-pass")


def test_probe_ignores_keeper_items_and_prose():
    """§6.8 step 2: only typed items count. A matching item whose source is keeper never satisfies the probe, and prose
    saying the milestone was met (the card Result's text, an Owed line) is not evidence: both are unmet."""
    prose = "production-pass is met on 02c6c021; the build landed."
    meta, _, _ = build(FULL_NOTE, card("halted", text=prose, owed=["production-pass: met"]))
    step(meta, T0)
    view = meta.program(P)
    assert view.records["milestones"]["items"] == []
    assert verdict(view, "unmet", None, name="production-pass", on="02c6c021")
    keeper = hand_view({"milestones": {"items": [{**milestone(), "source": "keeper"}],
                                       "coverage": {"state": "ok", "since": T0, "why": None, "sources": {"typed": "ok"}},
                                       "revision": 1, "read_at": T0}})
    assert verdict(keeper, "unmet", None, name="production-pass", on="02c6c021")


def test_probe_evidence_not_later_than_the_condition_is_unmet():
    """§6.8 step 3: evidence must be strictly later than the condition (at > after). after equal to or later than the
    only candidate's at is unmet; strictly older evidence than the candidate is met."""
    item = milestone(at=T0 + 30)
    meta, _, _ = build(FULL_NOTE, card("halted", text="Stopped.", milestones=[item]))
    step(meta, T0)
    view = meta.program(P)
    assert verdict(view, "unmet", None, name="production-pass", on="02c6c021", after=T0 + 30)
    assert verdict(view, "unmet", None, name="production-pass", on="02c6c021", after=T0 + 30.5)
    assert verdict(view, "met", item, name="production-pass", on="02c6c021", after=T0 + 29.5)


# ------------------------------------------------------------------ the rebuild reading (§6.9, §6.10)

def test_rebuild_reading_has_typed_items_and_legacy_unresolved():
    """§6.9: a quick program halted on its question with a typed wait for another decision returns only the typed item
    in items and the unresolved legacy wait (decision null, still open) in legacy; coverage, revision and read_at are
    the envelope's."""
    typed_item = typed()
    meta, _, _ = build(quick_note("halted", ASK), card(waits=[typed_item]))
    step(meta, T0)
    view = meta.program(P)
    envelope = view.records["waits"]
    key = rules.wait_key(CORE, "quick_state", "next", ASK)
    assert [w["id"] for w in envelope["items"]] == ["D-0412", key]
    got = rules.rebuild_reading(view)
    assert set(got["waits"]) == {"items", "legacy", "coverage", "revision", "read_at"}
    assert got["waits"]["items"] == [typed_item]
    assert [w["id"] for w in got["waits"]["legacy"]] == [key]
    assert got["waits"]["legacy"][0]["decision"] is None and got["waits"]["legacy"][0]["ended"] is None
    assert got["waits"]["coverage"] == envelope["coverage"]
    assert got["waits"]["revision"] == envelope["revision"]
    assert got["waits"]["read_at"] == envelope["read_at"]
    assert set(got["milestones"]) == {"items", "coverage", "revision", "read_at"}


def test_rebuild_reading_never_returns_keeper_items():
    """§6.9: keeper items (the Docket's own hand-in) are never returned, in items or in legacy; M7 (keeper items in
    rebuild_reading) turns this red."""
    meta, _, _ = build(FULL_NOTE, card("running", waits=[typed()]), waits=lambda p: [keeper_item("D-0500")])
    step(meta, T0)
    view = meta.program(P)
    assert {w["id"]: w["source"] for w in view.records["waits"]["items"]} == {"D-0412": "typed", "D-0500": "keeper"}
    got = rules.rebuild_reading(view)
    assert [w["id"] for w in got["waits"]["items"]] == ["D-0412"]
    assert got["waits"]["legacy"] == []


def test_rebuild_reading_carries_stop_status_lifecycle_conductor_coverage_revision():
    """§6.9: the exact key set; stop is the record's open episode; status, lifecycle, coverage and version are the
    view's; conductor and conductor_why are rules.acting_conductor's answer; both envelopes keep the records'
    coverage, revision and read_at."""
    key = rules.wait_key(CORE, "card", int(T0 + 10), None)
    episode = stop(identity=[key], since=T0 + 11)
    meta, _, _ = build(FULL_NOTE, card("halted", text="Stopped.", stop=episode, milestones=[milestone()]))
    step(meta, T0 + 20)
    view = meta.program(P)
    got = rules.rebuild_reading(view)
    assert set(got) == {"program", "status", "lifecycle", "conductor", "conductor_why", "stop", "waits",
                        "milestones", "coverage", "version"}
    assert got["program"] == view.handle == P
    assert got["status"] == view.status and got["lifecycle"] == view.lifecycle
    assert (got["conductor"], got["conductor_why"]) == rules.acting_conductor(view)
    assert got["stop"] == view.records["stop"] and got["stop"] is not None
    assert got["stop"]["identity"] == [key] and got["stop"]["ended"] is None
    assert got["coverage"] == view.coverage and got["version"] == view.version
    for name in ("waits", "milestones"):
        assert got[name]["coverage"] == view.records[name]["coverage"]
        assert got[name]["revision"] == view.records[name]["revision"]
        assert got[name]["read_at"] == view.records[name]["read_at"]


def test_rebuild_reading_is_pure(tmp_path):
    """§6.9: two calls on one view are equal, and the store's engine_events and engine_once rows and the card file's
    bytes are unchanged by the calls: the rebuild reads, never writes, sends, starts or replays."""
    cards = library(tmp_path, clock=lambda: T0)
    put_card(cards, {**card("halted", text="Stopped.", waits=[typed()], milestones=[milestone()]), "written_at": T0})
    meta, _ = meta_with(cards, [(P, FULL_NOTE, "cc-11111111-0000-0000-0000-000000000001")])
    step(meta, T0)
    view = meta.program(P)
    events = [dict(r) for r in meta.store.read("SELECT * FROM engine_events ORDER BY id")]
    once = [dict(r) for r in meta.store.read("SELECT * FROM engine_once ORDER BY key")]
    before = {p.name: p.read_bytes() for p in cards.folder.iterdir()}
    first, second = rules.rebuild_reading(view), rules.rebuild_reading(view)
    assert first == second
    assert [dict(r) for r in meta.store.read("SELECT * FROM engine_events ORDER BY id")] == events
    assert [dict(r) for r in meta.store.read("SELECT * FROM engine_once ORDER BY key")] == once
    assert {p.name: p.read_bytes() for p in cards.folder.iterdir()} == before


# ------------------------------------------------------------------ the card writer's path into the seam (B31ZYM 2, B31ZYM 3)

def test_probe_selects_the_latest_complete_fresh_match(tmp_path):
    """B31ZYM 2 (§6.5, §6.8): two verifications of one (name, on, record), revision 1 at t1 then revision 2 at t2 > t1,
    both written through the real ProgramCards.milestone, are read back through Meta as two items. A revision-2 probe
    with after between them is met with the revision-2 item; a probe with no revision and no after is met with the
    later item; a revision-1 probe with that after is unmet. M25 (a repeat) and M26 (the first candidate) each turn
    this red."""
    t1, t2 = T0 + 30, T0 + 90
    name, on, record = "production-pass", "02c6c021bde2d26c424ad090e4d8487dd7afef6c", "[ap:4NWM0T]"
    cards = library(tmp_path, clock=lambda: T0)
    put_card(cards, {**card("running"), "written_at": T0})
    cards.milestone(P, name=name, on=on, at=t1, record=record, by="Conductor -003", revision=1)
    cards.milestone(P, name=name, on=on, at=t2, record=record, by="Conductor -003", revision=2)
    assert [(m["at"], m["revision"]) for m in cards.load(P, strict=True)["milestones"]] == [(t1, 1), (t2, 2)]
    meta, _ = meta_with(cards, [(P, FULL_NOTE, "cc-11111111-0000-0000-0000-000000000001")])
    step(meta, T0 + 100)
    view = meta.program(P)
    assert [(m["at"], m["revision"]) for m in view.records["milestones"]["items"]] == [(t1, 1), (t2, 2)]
    between = (t1 + t2) / 2
    got = verdict(view, "met", name=name, on=on, after=between, revision=2)
    assert (got["item"]["at"], got["item"]["revision"], got["item"]["record"]) == (t2, 2, record)
    got = verdict(view, "met", name=name, on=on)
    assert (got["item"]["at"], got["item"]["revision"]) == (t2, 2)
    assert verdict(view, "unmet", None, name=name, on=on, after=between, revision=1)


def test_a_quiet_stopped_record_converts_through_from_key_on_first_reconciliation(tmp_path):
    """B31ZYM 3 (§6.10): a quick program halted on its question with no stop recorded, and a full program halted on its
    card with an open episode, neither with a turn end afterwards, are read through rebuild_reading and converted at
    once with ProgramCards.typed_wait(..., from_key=...): no stop call, no turn end and no new question. The next
    reading lists the typed item with the key's from and anchor ("next" for the quick program, the episode's integer
    for the full one), legacy empty and stop unchanged; every other card field, every once key and the journal are
    untouched. M27 (a from_key refused unless an open stop episode exists) turns this red."""
    cards = library(tmp_path, clock=lambda: T0)
    key1 = rules.wait_key(CORE, "quick_state", "next", ASK)
    key2 = rules.wait_key(CORE2, "card", int(T1), None)
    put_card(cards, {**card(), "written_at": T0})
    put_card(cards, {**card("halted", at=T0 - 100, text="Waiting on Dan."), "core": CORE2, "root": P2,
                     "written_at": T0})
    cards.stop(P2, at=T1, identity=[key2], since=T1, by="engine watch")
    meta, _ = meta_with(cards, [(P, quick_note("halted", ASK), "cc-11111111-0000-0000-0000-000000000001"),
                                (P2, FULL_NOTE, C2)])
    step(meta, T0)
    once = [dict(r) for r in meta.store.read("SELECT * FROM engine_once ORDER BY key")]
    events = [dict(r) for r in meta.store.read("SELECT * FROM engine_events ORDER BY id")]
    for handle, key, decision, anchor in ((P, key1, "D-QUICK1", "next"), (P2, key2, "D-FULL1", int(T1))):
        opened = rules.rebuild_reading(meta.program(handle, fresh=True))
        assert [w["id"] for w in opened["waits"]["legacy"]] == [key]
        assert opened["waits"]["legacy"][0]["decision"] is None
        before = cards.load(handle, strict=True)
        stop_before = opened["stop"]
        cards.typed_wait(handle, decision=decision, ref="[ap:ROW001]", since=T0 + 130, by="Docket", from_key=key)
        after = cards.load(handle, strict=True)
        assert {k: v for k, v in after.items() if k not in ("waits", "written_at")} == \
               {k: v for k, v in before.items() if k not in ("waits", "written_at")}
        converted = rules.rebuild_reading(meta.program(handle, fresh=True))
        assert [w["id"] for w in converted["waits"]["items"]] == [decision]
        item = converted["waits"]["items"][0]
        assert (item["decision"], item["source"], item["from"], item["anchor"], item["ended"]) == \
               (decision, "typed", key, anchor, None)
        assert converted["waits"]["legacy"] == []
        assert converted["stop"] == stop_before
    assert [dict(r) for r in meta.store.read("SELECT * FROM engine_once ORDER BY key")] == once
    assert [dict(r) for r in meta.store.read("SELECT * FROM engine_events ORDER BY id")] == events
