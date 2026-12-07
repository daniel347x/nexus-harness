"""Audit 2 A1: publication lag is not positive evidence that an item or its stays hold ended.

Keep the Opus probe's two sequences as correctness regressions. The feed case enters through Meta.step and the
production Neon row builder; the card-row case hands the real part-2 adapter's answer to the committed intake, also
on the released engine. The same tests run on E2.1, without a host change or a fabricated Claude flat-row proof.
"""
from __future__ import annotations

import copy

import pytest

import session_card as sc
from engine.meta import Meta, index
from engine.meta import feeds as F
from engine.meta import items as intake
from engine.seats import Seats, queue, watch
from engine.store import Store
from test_engine_meta import C1, P, QUICK_NOTE, T0

A = "agy-11111111-2222-4333-8444-555555555555"
DAY = 86400
BY = {"kind": "watch_seat", "ref": "item:1", "attested": False}
UNAVAILABLE = ("card_stale", "card_pending", "card1_missing")


def cause(reason="stalled:own_turn"):
    return sc.item(A, 1, reason, raised_at=T0 - 2 * DAY, detail={})


def entry(store, n):
    return queue.read(store, "watch")["items"][str(n)]


@pytest.fixture(params=("feed", "card row"))
def neon_input(request):
    """A real feed hand-in, or its card/1 row hand-in, both entirely in memory."""
    class PublishedNeon(F.MemoryAntigravity):
        # E2.1's general memory double republishes a card from phase. This scenario scripts the publication itself,
        # including the record-to-card lag, so keep the exact stored answer instead of rebuilding its levels.
        def _row(self, card):
            return dict(card)

    mem = PublishedNeon()
    feeds = {"claude": F.MemoryClaude(), "opencode": F.MemoryOpenCode(), "antigravity": F.HostAntigravity(mem),
             "journal": F.MemoryJournal(), "records": F.MemoryRecords()}
    feeds["records"].roots[P] = {"name": f"{P} Demo #prog", "note": QUICK_NOTE, "id": "root-uuid",
                                 "registry": [], "children": []}
    clock = {"now": T0}
    meta = Meta(Store.memory(), None, feeds=feeds, clock=lambda: clock["now"])
    index.ensure(meta.store)

    def put(*, items=(), holds=(), unavailable=None, at=T0):
        clock["now"] = at
        version = mem.head + 1
        fields = {"program": P, "generation": 1, "labels": {"lifetime_class": "job"}, "phase": "unknown",
                  "own_turn": "idle", "updated_at": at, "card_version": version, "card_pending": False, "reasons": []}
        if unavailable is None:
            # Unknown work is legitimate current evidence about the known items and holds, not publication lag.
            fields["card1"] = sc.card(id=A, runtime="neon", generation=1, lifetime_class="job",
                                      identity={"program": P}, labels=fields["labels"],
                                      process={"state": "alive"}, turn={"state": "idle"},
                                      episode={"state": "closed", "outcome": "succeeded"},
                                      work={"coverage": "unknown", "wake": "none"},
                                      items=items, holds=holds, updated_at=at,
                                      store={"kind": "host_neon", "identity": mem.store})
            assert sc.phase(fields["card1"]) == "unknown"
        else:
            # The real unsettled answer has no card1, even if an older publication existed.
            mem.cards.get(A, {}).pop("card1", None)
            fields["reasons"] = [unavailable]
            if unavailable == "card_stale":
                fields["card_version"] = version - 1
            elif unavailable == "card_pending":
                fields.update(card_version=None, card_pending=True)
        body = mem.put(A, **fields)
        if request.param == "feed":
            report = meta.step(at)
        else:
            card1 = sc.from_neon_body(body, version=body["version"], card_version=body["card_version"],
                                      card_pending=body["card_pending"], store_identity=mem.store)
            card1.pop("writer", None)      # E2.1 stores the adapter's facts, not its answer-time writer verdict.
            with meta.store.write("meta") as tx:
                index.put_sessions(tx, [{"id": A, "backend": "antigravity", "program": P, "updated_at": at,
                                         "facts": {"card1": card1, "reasons": body["reasons"]}}])
            report = {"did": [], "errors": []}
            intake.sync(meta, at, report)
        assert report["errors"] == []
        return index.session(meta.store, A)

    yield meta, put
    meta.store.close()


@pytest.mark.parametrize("unavailable", UNAVAILABLE)
@pytest.mark.parametrize("reason", ("stalled:own_turn", "close_stuck"), ids=("owner card", "Dan card"))
def test_publication_lag_keeps_a_disposition_without_a_second_24_hour_card(neon_input, monkeypatch,
                                                                         unavailable, reason):
    meta, put = neon_input
    sent = []
    monkeypatch.setattr(watch, "_owner", lambda e, route, **kw: sent.append(("owner", e["n"])) or route)
    monkeypatch.setattr(watch, "_dan", lambda seats, e: sent.append(("dan", e["n"])))
    original = cause(reason)
    put(items=[original])
    [opened] = watch.indexed(meta.store, source="card")
    n = opened["n"]
    seats = Seats(meta.store)
    assert watch.escalate(seats, at=T0 + 1) == [n]
    before = copy.deepcopy(entry(meta.store, n))
    assert sent == [("dan" if reason == "close_stuck" else "owner", n)]

    put(unavailable=unavailable, at=T0 + 10)
    lagged = copy.deepcopy(entry(meta.store, n))
    assert watch.escalate(seats, at=T0 + 11) == []
    put(items=[original], at=T0 + 20)
    assert watch.escalate(seats, at=T0 + 21) == [], "unchanged old work must not be handed on a second time"
    assert len(sent) == 1
    [kept] = watch.indexed(meta.store, source="card")
    for actual in (lagged, kept):
        assert actual["n"] == n and actual["state"] == "settled"
        assert actual["item"] == before["item"]             # same key, original raising time and disposition
        assert actual["at"] == before["at"] and actual.get("reopened_at") is None
        assert actual["cleared_at"] is None
    assert list(queue.read(meta.store, "watch")["items"]) == [str(n)]


def stay(meta, put, monkeypatch, *, until=T0 + 7 * DAY):
    import seat_turn

    original = cause()
    put(items=[original])
    [opened] = watch.indexed(meta.store, source="card")
    n = opened["n"]
    seats = Seats(meta.store)
    seats.hand_over("inbox", to=C1, now=T0, tell=False)
    calls = []
    monkeypatch.setattr(seat_turn, "hold", lambda *a, **kw: calls.append((a, kw)) or {"ok": True})
    watch.act(seats, n, session=C1, how="stay", until=until, why="[ap:KEEP01]", at=T0 + 1)
    assert calls == [((A, "stays", f"item:{n}"), {"expiry": until})]
    held = sc.hold("stays", f"item:{n}", admitted_at=T0 + 1, admitted_by={**BY, "ref": f"item:{n}"}, expiry=until)
    put(items=[original], holds=[held], at=T0 + 2)
    assert entry(meta.store, n)["state"] == "settled"
    return original, n, held


@pytest.mark.parametrize("unavailable", UNAVAILABLE)
def test_publication_lag_does_not_release_a_stay_before_its_expiry(neon_input, monkeypatch, unavailable):
    meta, put = neon_input
    original, n, held = stay(meta, put, monkeypatch)
    before = copy.deepcopy(entry(meta.store, n))
    put(unavailable=unavailable, at=T0 + 10)
    lagged = copy.deepcopy(entry(meta.store, n))
    put(items=[original], holds=[held], at=T0 + 20)
    [kept] = watch.indexed(meta.store, source="card")
    for actual in (lagged, kept):
        assert actual["n"] == n and actual["state"] == "settled"
        assert actual["item"] == before["item"] and actual["at"] == before["at"]
        assert actual["until"] == T0 + 7 * DAY and actual.get("reopened_at") is None
        assert actual["cleared_at"] is None


@pytest.mark.parametrize("unavailable", UNAVAILABLE)
def test_explicit_stay_expiry_still_reopens_during_publication_lag(neon_input, monkeypatch, unavailable):
    meta, put = neon_input
    _original, n, _held = stay(meta, put, monkeypatch, until=T0 + 10)
    put(unavailable=unavailable, at=T0 + 10)
    [kept] = watch.indexed(meta.store, source="card")
    assert kept["n"] == n and kept["state"] == "new" and kept["reopened_at"] == T0 + 10
    assert kept["item"]["raised_at"] == T0 - 2 * DAY and kept["item"]["disposed"]["how"] == "stay"


def test_current_unknown_work_evidence_still_clears_a_cause_and_admits_a_new_one_once(neon_input):
    meta, put = neon_input
    put(items=[cause("work_unknown")])
    [opened] = watch.indexed(meta.store, source="card")
    n = opened["n"]
    put(items=[], at=T0 + 10)
    assert entry(meta.store, n)["cleared_at"] == T0 + 10
    assert watch.indexed(meta.store, source="card") == []
    different = cause("owner_uncertain")
    put(items=[different], at=T0 + 20)
    put(items=[different], at=T0 + 21)
    [new] = watch.indexed(meta.store, source="card")
    assert new["n"] == n + 1 and new["item"]["key"] == different["key"]


@pytest.mark.parametrize("release", ("absent", "recorded"))
def test_current_unknown_work_evidence_still_releases_a_stay_early(neon_input, monkeypatch, release):
    meta, put = neon_input
    original, n, held = stay(meta, put, monkeypatch)
    holds = [] if release == "absent" else [{**held, "released": {"at": T0 + 10, "decider": BY}}]
    put(items=[original], holds=holds, at=T0 + 10)
    [kept] = watch.indexed(meta.store, source="card")
    assert kept["n"] == n and kept["state"] == "new" and kept["reopened_at"] == T0 + 10
    assert kept["cleared_at"] is None
