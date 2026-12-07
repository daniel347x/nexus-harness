"""P3 [ap:Y1I5DT] E1.4 and E1.5: a base claim ends with its registration in the seat-base map, and the hold step
(``holds.plan``, pure; ``Meta.admit_holds``, the keeper's) admits tenure then base claims as holds, releases a hold
whose claim ended with a record (decider ``keeper``), and names an orphan only after two passes with no record. It
does nothing until the host lists ``hold``, never holds an OpenCode session, and never touches a ``stays`` hold."""
from __future__ import annotations

from types import SimpleNamespace

from engine.meta import vocab
from engine.meta.holds import claims_of, decider, plan
from test_engine_meta import C1, C2, P, T0, W1, build, card

AGY = "agy-55555555-0000-4000-8000-000000000005"
BASE_LABELS, _ = vocab.claude(vocab.Start("warm", quick=True, program=P))


def hold(cls, ref, released=None):
    """A hold as the host's card shows it (P2 [ap:DSXMTG] §3.4)."""
    return {"class": cls, "ref": ref, "expiry": None, "admitted_at": T0 - 60,
            "admitted_by": decider("unknown"), "released": released}


def pairs(rows, *keys):
    return [tuple(r[k] for k in keys) for r in rows]


# ------------------------------------------------------------------ holds.plan, pure

def test_admits_in_class_order():
    claims = {C1: claims_of(C1, lifetime_class="base", base_registered=True),
              C2: claims_of(C2, role="inbox"),
              W1: claims_of(W1, role="watch", lifetime_class="base", base_registered=True)}
    got = plan(claims, {}, {}, T0)
    assert pairs(got.admit, "session", "class") == [(C2, "tenure"), (W1, "tenure"), (C1, "base"), (W1, "base")]
    held = plan(claims, {C2: {"holds": [hold("tenure", "role:inbox")]}}, {}, T0)
    assert (C2, "tenure") not in pairs(held.admit, "session", "class")      # held already: never admitted again
    assert (held.release, held.orphaned) == ([], [])


def test_watch_claims_are_never_admitted():
    claims = {C1: claims_of(C1, watches=3)}
    assert [c["class"] for c in claims[C1]] == ["watch"]                     # still a claim Program Core reads
    got = plan(claims, {}, {}, T0)
    assert (got.admit, got.release, got.orphaned) == ([], [], [])


def test_orphan_needs_two_passes_and_no_record():
    held = {C1: {"holds": [hold("tenure", "role:inbox")]}}
    first = plan({}, held, {}, T0)
    assert (first.orphaned, first.release) == ([], [])                       # one pass is not enough
    second = plan({}, held, first.seen, T0 + 5)
    assert pairs(second.orphaned, "session", "class", "ref") == [(C1, "tenure", "role:inbox")]
    assert plan({}, held, second.seen, T0 + 10).orphaned == []                # named once
    back = plan({C1: claims_of(C1, role="inbox")}, held, first.seen, T0 + 5)
    assert (back.orphaned, back.seen) == ([], {})                            # its claim came back: no orphan
    released = {C1: {"holds": [hold("tenure", "role:inbox", released={"at": T0, "decider": decider("keeper")})]}}
    assert plan({}, released, first.seen, T0 + 5).orphaned == []              # a released hold no longer stands
    ended = {C1: [{**claims_of(C1, role="inbox")[0], "ended": "handover:inbox#3"}]}
    got = plan(ended, held, first.seen, T0 + 5)
    assert got.orphaned == [] and pairs(got.release, "session", "ref", "record") == [
        (C1, "role:inbox", "handover:inbox#3")]                              # a record: released, never orphaned


def test_stays_never_released_or_orphaned():
    held = {C1: {"holds": [hold("stays", "item:4")]}}
    first = plan({}, held, {}, T0)
    second = plan({}, held, first.seen, T0 + 5)
    assert (first.release, first.orphaned, second.release, second.orphaned, second.admit) == ([], [], [], [], [])


def test_closed_or_closing_card_is_skipped():
    claims = {C1: claims_of(C1, role="inbox")}
    held = {C1: {"holds": [hold("base", "retained base")]}}
    first = plan(claims, held, {}, T0)                                       # open: admit the tenure, watch the base
    assert pairs(first.admit, "class") == [("tenure",)] and first.seen
    for card_state in ({"closed": True}, {"close": {"state": "closing"}}, {"close": {"state": "closed"}}):
        got = plan(claims, {C1: {**held[C1], **card_state}}, first.seen, T0 + 5)
        assert (got.admit, got.release, got.orphaned) == ([], [], [])
        assert got.seen == first.seen                                        # nothing retried until its card changes


# ------------------------------------------------------------------ Meta.admit_holds, the keeper's step

class Seats:
    """Seats' holders now, and each session's latest tenure of a role (open or ended, with how it ended)."""

    def __init__(self, holders=None, tenures=None):
        self.holders, self.tenures = dict(holders or {}), dict(tenures or {})

    def holder(self, role):
        sid = self.holders.get(role)
        return SimpleNamespace(session=sid, role=role) if sid else None

    def holds(self, role, session):
        return SimpleNamespace(role=role, session=session, tenure=self.tenures.get((role, session)), current=None)


class HoldPort:
    """The owner's verbs as the step reaches them (seat_turn's routers), and the host's lists."""

    def __init__(self, advertised=("claude", "antigravity")):
        self.advertised_on, self.calls = set(advertised), []

    def advertised(self, backend):
        return backend in self.advertised_on

    def hold(self, session, cls, ref):
        self.calls.append(("hold", session, cls, ref))
        return {"ok": True, "session": session, "verb": "hold", "answer": {}}

    def release(self, session, ref, told):
        self.calls.append(("release", session, ref, told))
        return {"ok": True, "session": session, "verb": "release", "answer": {}}


class SeatMap:
    """``packages/seatbases.json`` as oc_seat.read_map answers it: a flat handle → session map, or unreadable."""

    def __init__(self, value):
        self.value, self.reads = value, 0

    def read(self):
        self.reads += 1
        if isinstance(self.value, Exception):
            raise self.value
        return dict(self.value)


def stepped(cards=(), *, opencode=(), holders=None, tenures=None, seatmap=None, advertised=("claude", "antigravity")):
    meta, f, _ = build()
    for c in cards:
        f["claude"].put(c)
    for s in opencode:
        f["opencode"].write(s)
    meta.seats = Seats(holders, tenures)
    port, seat_map = HoldPort(advertised), SeatMap({} if seatmap is None else seatmap)
    meta.feeds["holds"], meta.feeds["seatbases"] = port, seat_map
    assert meta.step(T0)["errors"] == []
    return meta, f, port, seat_map


def events(meta, kind):
    return [e for e in meta.changes(0).events if e.kind == kind]


def test_handover_releases_with_keeper_decider():
    ended = SimpleNamespace(role="inbox", number=3, session=C2, ended_at=T0 - 1, ending="handover")
    meta, _, port, _ = stepped([card(C1), card(C2, holds=[hold("tenure", "role:inbox")])],
                               holders={"inbox": C1}, tenures={("inbox", C2): ended})
    assert meta.admit_holds(T0 + 1)["errors"] == []
    keeper = decider("keeper", "handover:inbox#3")
    assert port.calls == [("hold", C1, "tenure", "role:inbox"), ("release", C2, "role:inbox", keeper)]
    [admitted] = events(meta, "hold.admitted")
    [released] = events(meta, "hold.released")
    assert (admitted.session, admitted.facts["class"], admitted.facts["ref"]) == (C1, "tenure", "role:inbox")
    assert (released.session, released.facts["ref"], released.facts["decider"]) == (C2, "role:inbox", keeper)
    assert meta.admit_holds(T0 + 2)["errors"] == []
    assert len(port.calls) == 4 and events(meta, "hold.orphaned") == []      # a miss is retried next pass, not orphaned


def test_inert_until_advertised():
    meta, f, port, seat_map = stepped([card(C1)], holders={"inbox": C1}, advertised=())
    assert meta.admit_holds(T0 + 1) == {"did": [], "errors": []}
    assert (port.calls, seat_map.reads, events(meta, "hold.admitted")) == ([], 0, [])   # nothing read, nothing asked
    port.advertised_on = {"antigravity"}                                    # Neon lists hold; Claude does not yet
    meta.admit_holds(T0 + 2)
    assert port.calls == []
    port.advertised_on = {"claude"}
    meta.admit_holds(T0 + 3)
    assert port.calls == [("hold", C1, "tenure", "role:inbox")]


def test_opencode_never_held():
    base = {"id": "ses_base0001", "title": "a parked base", "time": {"created": T0 * 1000, "updated": T0 * 1000},
            "metadata": vocab.opencode(vocab.Start("warm", quick=True, program=P))}
    holder = {"id": "ses_inbox001", "title": "the inbox seat", "metadata": {"kind": "seat", "program": P},
              "time": {"created": T0 * 1000, "updated": T0 * 1000}}
    meta, _, port, _ = stepped(opencode=[base, holder], holders={"inbox": "ses_inbox001"},
                               seatmap={"b1": "ses_base0001"})
    assert meta.admit_holds(T0 + 1)["errors"] == [] and port.calls == []
    assert [c["class"] for c in meta.claims(["ses_base0001"])["ses_base0001"]] == ["base"]   # a claim, never a hold


def test_base_claim_ends_with_registration():
    assert claims_of(C1, lifetime_class="base") == []                        # stamped base, not registered: no claim
    assert pairs(claims_of(C1, lifetime_class="base", base_registered=True), "class") == [("base",)]
    uuid = C1[3:]
    meta, _, port, seat_map = stepped([card(C1, labels=BASE_LABELS)], seatmap={"b1": uuid})   # a bare UUID: Claude
    assert [c["class"] for c in meta.claims([C1])[C1]] == ["base"]
    assert meta.admit_holds(T0 + 1)["errors"] == []
    assert port.calls == [("hold", C1, "base", "retained base")]
    seat_map.value = {}                                                     # its handle removed: the claim ended
    assert meta.claims([C1])[C1] == []


def test_base_left_the_map_is_released_not_orphaned():
    meta, _, port, seat_map = stepped([card(C1, labels=BASE_LABELS, holds=[hold("base", "retained base")])],
                                      seatmap={"b1": C1})
    assert meta.admit_holds(T0 + 1)["errors"] == [] and port.calls == []    # registered and held: nothing to do
    seat_map.value = {"b2": C2}                                             # b1 replaced: leaving is the release
    for at in (T0 + 2, T0 + 3, T0 + 4):
        assert meta.admit_holds(at)["errors"] == []
    assert port.calls[0] == ("release", C1, "retained base", decider("keeper", "seatbases:b1"))
    assert events(meta, "hold.orphaned") == []


def test_unreadable_map_changes_nothing():
    meta, _, port, seat_map = stepped([card(C1, labels=BASE_LABELS, holds=[hold("base", "retained base")]),
                                       card(C2, labels=BASE_LABELS)], seatmap={"b1": C1})
    meta.admit_holds(T0 + 1)
    assert port.calls == []                                                 # C2 is not registered: no claim
    seat_map.value = SystemExit("seatbases.json is not valid JSON")
    for at in (T0 + 2, T0 + 3, T0 + 4):
        assert meta.admit_holds(at)["errors"] == []
    assert port.calls == [] and events(meta, "hold.orphaned") == []        # no admission, release or item
    seat_map.value = {"b2": C2}                                             # it reads again: the change takes effect
    meta.admit_holds(T0 + 5)
    assert sorted(port.calls) == sorted([("hold", C2, "base", "retained base"),
                                         ("release", C1, "retained base", decider("keeper", "seatbases:b1"))])


def test_unlisted_hold_reads_the_hosts_lists_once_a_minute(monkeypatch):
    """The Conductor's ruling [ap:TELNDI] 4: while the host lists no ``hold`` (or does not answer), ``HostHolds`` reads
    its lists at most once a minute, not once a pass; once ``hold`` is listed, once a pass again."""
    import seat_turn
    from engine.meta.feeds import HostHolds
    clock, reads = {"now": 100.0}, []
    host = SimpleNamespace(health={"implemented": ["state"], "antigravity_operations": ["select"]})

    def connect(backend):
        reads.append(clock["now"])
        if host.health is None:
            raise ConnectionError("no host")
        return host
    monkeypatch.setattr(seat_turn, "_connect", connect)
    holds = HostHolds(clock=lambda: clock["now"])
    for _ in range(12):                                                      # a minute of 5 s passes, inert
        assert not holds.advertised("claude") and not holds.advertised("antigravity")
        clock["now"] += 5
    assert reads == [100.0]
    clock["now"] = 161.0                                                     # past the minute: read again
    host.health = {"implemented": ["state", "hold", "release"], "antigravity_operations": ["select"]}
    assert holds.advertised("claude") and not holds.advertised("antigravity")
    assert reads == [100.0, 161.0]
    for _ in range(3):                                                       # listed: once a pass
        clock["now"] += 5
        assert holds.advertised("claude")
    assert reads == [100.0, 161.0, 166.0, 171.0, 176.0]
    host.health = None                                                       # the host stops answering
    clock["now"] += 5
    assert not holds.advertised("claude")
    clock["now"] += 30
    assert not holds.advertised("claude") and reads[-1] == 181.0             # no host: kept a minute too
