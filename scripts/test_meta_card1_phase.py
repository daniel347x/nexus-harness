"""P3 [ap:Y1I5DT] E2.1 · Meta reads ``phase(card)``: every reading Meta makes (busy · waiting · idle · ended · attention ·
UNKNOWN) comes from part 2's ``session_card.phase`` through one table in ``engine/meta/rules.py``, for every runtime;
Meta's second vocabulary (``_state``, ``_agy_state``, ``feeds._ended``) is gone (NP3).

The cards are part 2's own fixture cards (``test_session_card``: §3.7's rows for Neon, Claude and OpenCode, and one card
per phase rule), read through Meta's real index path: each card on a session row, answered by ``Meta.sessions``.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path

import pytest

import session_card as sc
import test_session_card as part2
from claude_headless.card_writer import claude_card
from engine.meta import Meta, index, rules
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.store import Store

T0 = 1_800_000_000.0
# The table this part's acceptance pins (P3 E2.1): seam 1's eight phases → Meta's reading
EXPECTED = {"starting": "busy", "running": "busy", "recovering": "busy", "waiting": "waiting", "done": "idle",
            "attention": "attention", "gone": "ended", "unknown": "UNKNOWN"}
BACKEND = {"claude": "claude", "neon": "antigravity", "opencode": "opencode"}


def fixture_cards():
    """Every card part 2's fixture tables build: §3.7's Neon, Claude and OpenCode rows, one card per phase rule, and
    the predicates' rows (send, close, socket, settled) → [(name, card)]."""
    out = [(f"neon · {row[0]}", part2.neon_card(**row[3])) for row in part2.NEON_ROWS]
    out += [(f"phase rule {rule} · {changes}", part2._card_with(changes)) for rule, changes, _ in part2.PHASE_RULES]
    out += [(f"opencode · {name}", part2.opencode_card(**groups)) for name, groups, _, _ in part2.OPENCODE_ROWS]
    for name, facts, _result, _phase, _settled, _changed in part2.CLAUDE_ROWS:
        record = {**copy.deepcopy(part2.CLAUDE_BASE), **copy.deepcopy(facts)}
        resident = record["owner"] in ("host", "draining")
        out.append((f"claude · {name}", claude_card(record, live=(int(resident), None, 0, None))))
    for i, (changes, *_rest) in enumerate([*part2.SEND_RULES, *part2.SOCKET_ROWS]):
        out.append((f"predicate row {i}", part2._card_with(changes)))
    for rule, changes, _code in part2.CLOSE_RULES:
        out.append((f"close rule {rule}", part2._card_with(changes)))
    return out


CARDS = fixture_cards()


def _ended(card) -> str | None:
    """The phase a turn end is told with (seat.ended), as this part pins it: the table's, failed for an attention card
    whose episode failed (the watches' seat.failed), none while no turn ended."""
    told = {"waiting": "waiting", "done": "done", "attention": "attention", "gone": "gone"}.get(sc.phase(card))
    return "failed" if told == "attention" and card["episode"]["outcome"] == "failed" else told


def _meta_with_rows(cards) -> tuple[Meta, list[str]]:
    """A Meta whose index holds one session row per card (``facts.card1``), every feed read just now, so each answer
    is the index's: the keeper's last pass."""
    store = Store.memory()
    index.ensure(store)
    rows, ids = [], []
    for i, (_, card) in enumerate(cards):
        backend = BACKEND[card["runtime"]]
        sid = {"claude": f"cc-00000000-0000-4000-8000-{i:012d}", "antigravity": f"agy-00000000-0000-4000-8000-{i:012d}",
               "opencode": f"ses_card_fixture_{i:04d}"}[backend]
        stored = {k: v for k, v in copy.deepcopy(card).items() if k != "writer"}   # a card's writer is never stored
        stored["id"] = sid
        rows.append({"id": sid, "backend": backend, "place": "UNPLACED", "tracked": 1, "busy": 0, "archived": 0,
                     "created": T0, "recency": T0, "updated_at": T0, "facts": {"card1": stored}})
        ids.append(sid)
    with store.write("meta") as tx:
        index.put_sessions(tx, rows)
        for name in ("claude", "opencode", "antigravity", "workflowy"):
            index.set_cursor(tx, name, "0", now=T0)
    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
             "records": MemoryRecords()}
    return Meta(store, None, feeds=feeds, clock=lambda: T0), ids


def test_readings_from_phase():
    """Every part-2 fixture card's reading is its phase through the one table, in ``rules`` and in Meta's own answers
    (each card on an index row, read by ``Meta.sessions`` and ``Meta.session``); a writer the read path finds stalled
    or behind reads UNKNOWN; a feed silent now reads every card on it UNKNOWN, whatever the card says; the turn end a
    card tells is the table's, failed for an attention card whose episode failed."""
    assert {sc.phase(card) for _, card in CARDS} == set(sc.PHASES)          # every phase value is exercised
    assert set(rules.PHASE_READINGS) == set(sc.PHASES)                      # the table covers seam 1, no more
    assert {name: rules.reading(card) for name, card in CARDS} == {name: EXPECTED[sc.phase(card)]
                                                                   for name, card in CARDS}
    assert {name: rules.turn_ended(card) for name, card in CARDS} == {name: _ended(card) for name, card in CARDS}
    assert rules.reading(None) == "UNKNOWN" and rules.turn_ended(None) is None

    current = [(name, card) for name, card in CARDS if not (card.get("writer") or {}).get("stalled")
               and not (card.get("writer") or {}).get("behind") and card.get("format") == sc.FORMAT]
    meta, ids = _meta_with_rows(current)
    views = meta.sessions(ids)
    assert {name: views[sid].state.value for (name, _), sid in zip(current, ids)} == {
        name: EXPECTED[sc.phase(card)] for name, card in current}
    assert all(meta.session(sid).state == views[sid].state for sid in ids[:5])
    for name, card in current:                                              # the stalled read path: phase rule 1
        assert rules.reading(card, stalled=True) == "UNKNOWN", name

    with meta.store.write("meta") as tx:                                     # the Claude feed silent since this pass
        index.set_silent(tx, "claude", "ConnectionError: the host does not answer", now=T0)
    silent = meta.sessions(ids)
    for (name, card), sid in zip(current, ids):
        want = "UNKNOWN" if card["runtime"] == "claude" else EXPECTED[sc.phase(card)]
        assert silent[sid].state.value == want, name


def test_np3_meta_defines_no_second_vocabulary():
    """NP3: ``engine/meta`` defines no ``_state``, ``_agy_state`` or ``_ended``; the readings have one table."""
    root = Path(__file__).resolve().parent / "engine" / "meta"
    found = [f"{path.name}:{n}" for path in sorted(root.glob("*.py"))
             for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
             if re.search(r"\bdef (_state|_agy_state|_ended)\(", line)]
    assert found == []
    tables = [path.name for path in sorted(root.glob("*.py")) if "PHASE_READINGS = {" in path.read_text("utf-8")]
    assert tables == ["rules.py"]


def test_a_done_session_owning_open_watches_reads_waiting():
    """Program Core's claim beside the table (VXED27 §18; the Conductor's ruling on [ap:T1D47M]): a done card whose
    session owns open Switchboard watches reads waiting and ends waiting; with none it reads idle and ends done."""
    done = part2.neon_card()
    assert sc.phase(done) == "done"
    assert (rules.reading(done, watched=2), rules.turn_ended(done, watched=2)) == ("waiting", "waiting")
    assert (rules.reading(done, watched=0), rules.turn_ended(done, watched=0)) == ("idle", "done")
    running = part2.neon_card(turn={"state": "in_progress"})
    assert rules.reading(running, watched=2) == "busy"                      # only a done card waits on its watches


def test_the_opencode_writer_reads_a_turns_error_as_oc_seat_does():
    """The card writer's outcome (engine.meta.opencode.outcome) and oc_seat._turn_error agree on every closing turn:
    an error on the newest assistant message or the marker, or a failed marker, is failed (interrupted when the marker
    says so); a clean marker is succeeded and no error."""
    import oc_seat
    from engine.meta import opencode
    user, idle = {"id": "u", "type": "user"}, {"id": "i", "type": "idle", "outcome": "succeeded"}
    cases = [[user, {"id": "a", "type": "assistant"}, idle],
             [user, {"id": "a", "type": "assistant", "error": {"type": "APIError", "status": 429}}, idle],
             [user, {"id": "a", "type": "assistant"}, {**idle, "outcome": "failed"}],
             [user, {**idle, "outcome": "failed", "error": {"type": "ProviderError", "message": "down"}}],
             [user, {"id": "a", "type": "assistant", "error": {"type": "MessageAbortedError"}},
              {**idle, "outcome": "interrupted"}],
             [user, {"id": "a", "type": "assistant"}, {**idle, "outcome": {"type": "interrupted"}}]]
    for history in cases:
        said, text = opencode.outcome(history)
        today = oc_seat._turn_error(history)
        assert (said in ("failed", "interrupted")) == (today is not None), history
        if today is not None:
            assert said == today["category"] and text
        else:
            assert text is None


def test_the_opencode_writer_classes_an_unstamped_manager_as_the_watch_does():
    """P3 rev 2.5 E2.1 (B5): no launcher stamps an OpenCode Manager, so Program Core's writer gives an unstamped session
    the one Manager test classifies as a Manager (its agent, and no ownership stamp) the class ``manager``, the class
    the watch's ``items.detail_of`` reads for it; a stamped session keeps its stamp, and a Manager's title alone, or a
    Manager agent under an ownership stamp, is never a Manager."""
    import types
    from engine.meta import items, opencode
    history = [{"id": "u", "type": "user"}, {"id": "a", "type": "assistant"},
               {"id": "i", "type": "idle", "outcome": "succeeded"}]

    def written(**session):
        session = {"id": "ses_b5000000000000000000000000", "time": {"created": T0 * 1000}, **session}
        card = opencode.observe(session, active=False, inbox=list, messages=lambda: history, shells=list,
                                now=T0 + 600).card
        detail = items.detail_of(types.SimpleNamespace(store=None), {"backend": "opencode", "program": None,
                                                                    "facts": {**session, "card1": card}})
        return card["class"], detail["class"]
    assert written(agent=rules.MANAGER_AGENTS[0]) == ("manager", "manager")
    assert written(agent=rules.MANAGER_AGENTS[0], metadata={"kind": "manager"}) == ("manager", "manager")
    assert written(agent="build", title="Manager-Session-999") == ("unknown", "unknown")     # never a title
    assert written(agent=rules.MANAGER_AGENTS[0], metadata={"quick": True, "kind": "seat"}) == ("job", "job")
    assert written(agent=rules.MANAGER_AGENTS[0], metadata={"program": "[ap:PROG01]"}) == ("unknown", "unknown")


def test_the_step_tells_turn_ends_from_cards_and_writes_opencode_cards():
    """The step reads no phase of its own: a Claude card that turned idle ends from its card (done), a Neon one that
    failed ends failed (the watches' seat.failed), with no host call beyond the feeds; an OpenCode row carries its
    writer's card (facts.card1), which part 2's from_meta_row reads back; a Neon row keeps its card's turn block and
    its stored context report as the host gave it (the E2.8 seam)."""
    from engine.meta.feeds import HostAntigravity, MemoryAntigravity
    from test_engine_meta import card
    cc, agy, oc = "cc-77777777-0000-4000-8000-000000000007", "agy-77777777-0000-4000-8000-000000000007", "ses_oc7"
    feeds = {"claude": MemoryClaude([card(cc, busy=True)]), "journal": MemoryJournal(), "records": MemoryRecords(),
             "opencode": MemoryOpenCode([{"id": oc, "title": oc, "time": {"created": T0 * 1000, "updated": T0 * 1000},
                                          "metadata": {"kind": "seat"}}]),
             "antigravity": HostAntigravity(host=MemoryAntigravity())}
    host = feeds["antigravity"]._conn
    host.put(agy, phase="running", context={"used": 12, "window": 100})
    feeds["opencode"].busy = {oc}
    meta = Meta(Store.memory(), None, feeds=feeds, clock=lambda: T0)
    meta.watched = lambda: {cc, agy, oc}
    assert meta.step(T0)["errors"] == []
    feeds["claude"].put(card(cc, busy=False))
    host.put(agy, phase="attention", terminal_error={"category": "failed", "message": "boom"})
    feeds["opencode"].busy = set()
    feeds["opencode"].write({**feeds["opencode"].sessions[oc], "time": {"created": T0 * 1000,
                                                                        "updated": (T0 + 5) * 1000}})
    assert meta.step(T0 + 5)["errors"] == []
    ended = {e.session: e.facts["phase"] for e in meta.changes().events if e.kind == "seat.ended"}
    assert ended == {cc: "done", agy: "failed", oc: "done"}
    assert {sid: meta.session(sid).state.value for sid in (cc, agy, oc)} == {cc: "idle", agy: "attention", oc: "idle"}
    row = index.session(meta.store, oc)
    assert sc.phase(sc.from_meta_row(row, index_identity="i")) == "done" and row["facts"]["card1"]["runtime"] == "opencode"
    neon = index.session(meta.store, agy)["facts"]
    assert neon["card1"]["turn"]["state"] == "idle" and neon["context"] == {"used": 12, "window": 100}


def test_flat_only_production_claude_row_ingests_through_meta_without_unknown():
    """DR-111 Condition 2 (H2.1-wire 226d22d8 / [ap:W43TUI]): real flat-only production Claude Catalog rows (derived by
    catalog.cards.derive + catalog.questions._card_row with the five flat currency keys and NO nested 'card' key) ingest
    through session_card.from_claude_row and merged Meta without reading UNKNOWN, while stale record_rowid != session_rowid
    still reads UNKNOWN (FA-5.2) and a real agy_reads.tombstone_card reads ended/gone."""
    import json
    from claude_headless import agy_reads
    from claude_headless.catalog import cards as cat_cards, questions as cat_questions
    from engine.meta import _antigravity_row, _claude_row
    from engine.meta.feeds import HostAntigravity, MemoryAntigravity

    def flat_claude(sid: str, *, busy: bool, version: int, record_rowid: int, session_rowid: int,
                    role: str = "manager", title: str = "Manager-Session-377") -> dict:
        rec = copy.deepcopy(part2.CLAUDE_BASE)
        rec.update(
            id=sid, execution_id=sid, role=role, owner="host", state="ready",
            native_session_state="running" if busy else "idle",
            busy=busy, labels={"title": title, "kind": role},
        )
        live = (1, None if busy else T0 - 10, 0, 0)
        cols, body = cat_cards.derive(rec, live=live)
        entry = {
            "version": version, "record_rowid": record_rowid, "resident": cols["resident"],
            "settled_at": cols["settled_at"], "card": json.dumps(body),
        }
        row = cat_questions._card_row(entry, session_rowid)
        row["writer"] = {"tick_age_ms": 120.0, "stalled": False}
        assert "card" not in row, "production Catalog row must be flat-only (no nested 'card' key)"
        assert set(cat_questions.CURRENCY).issubset(row.keys())
        return row

    mgr_id = "cc-501a72a0-dd4a-4e74-afbe-02c605a47e4e"
    cond_id = "cc-599f6be4-1def-4591-9e94-8ea8925bb631"
    stale_id = "cc-99999999-1def-4591-9e94-8ea8925bb699"
    mgr_flat = flat_claude(mgr_id, busy=False, version=101, record_rowid=501, session_rowid=501,
                           role="manager", title="Manager-Session-377")
    cond_flat = flat_claude(cond_id, busy=True, version=102, record_rowid=502, session_rowid=502,
                            role="conductor", title="[ap:2250HK]-010")
    stale_flat = flat_claude(stale_id, busy=False, version=103, record_rowid=503, session_rowid=504,
                             role="worker", title="stale card")

    # 1. Direct adapter check on strictly flat-only rows
    assert sc.phase(sc.from_claude_row(mgr_flat, store_identity="live-store")) == "done"
    assert sc.phase(sc.from_claude_row(cond_flat, store_identity="live-store")) == "running"
    stale_c1 = sc.from_claude_row(stale_flat, store_identity="live-store")
    assert stale_c1["writer"]["behind"] is True and sc.phase(stale_c1) == "unknown"

    # 2. Through merged Meta step + indexed + fresh reads using a strictly flat-only feed double
    class FlatOnlyClaudeFeed:
        def __init__(self, rows: dict[str, dict]):
            self.rows = rows

        def changes(self, since, limit):
            items = [r for r in self.rows.values() if since is None or r["version"] > int(since)]
            items.sort(key=lambda r: r["version"])
            return {"rows": items[:limit], "version": max((r["version"] for r in self.rows.values()), default=0),
                    "store": "live-store", "has_more": False}

        def session(self, sid: str):
            return copy.deepcopy(self.rows.get(sid))

        def select(self, by: str, value: str):
            return [copy.deepcopy(r) for r in self.rows.values() if r.get(by) == value]

        def inputs(self, sid, seen, newest, *, after=None):
            return [], True

    agy_id = "agy-12345678-1234-4123-8123-123456789abc"
    tomb = agy_reads.tombstone_card({
        "execution_id": agy_id, "host_uuid": agy_id[4:], "native_session_id": "nat-tomb", "generation": 1,
        "owner": "gone", "occupied": False, "state": "exited", "own_turn": "idle", "fully_idle": True,
        "labels": {"title": "vanished neon", "kind": "seat"}, "created_at": T0 - 200, "updated_at": T0 - 100,
        "forgotten": {"at": T0 - 50, "decider": {"kind": "history", "ref": "prune"}, "pending": False},
    })
    tomb_row = {**tomb, "id": agy_id, "version": 7, "card_version": 7, "card_pending": False}
    assert rules.reading(_antigravity_row(tomb_row, store_identity="live-store")["facts"]["card1"]) == "ended"
    assert rules.turn_ended(_antigravity_row(tomb_row, store_identity="live-store")["facts"]["card1"]) == "gone"

    flat_rows = {mgr_id: mgr_flat, cond_id: cond_flat, stale_id: stale_flat}
    feeds = {
        "claude": FlatOnlyClaudeFeed(flat_rows),
        "opencode": MemoryOpenCode(),
        "antigravity": HostAntigravity(host=MemoryAntigravity()),
        "journal": MemoryJournal(),
        "records": MemoryRecords(),
    }
    meta = Meta(Store.memory(), None, feeds=feeds, clock=lambda: T0)
    assert meta.step(T0)["errors"] == []
    assert meta.session(mgr_id).state.value == "idle"
    assert meta.session(cond_id).state.value == "busy"
    assert meta.session(stale_id).state.value == "UNKNOWN"
    assert meta.session(mgr_id, fresh=True).state.value == "idle"
    assert meta.session(cond_id, fresh=True).state.value == "busy"
    batch = meta.sessions([mgr_id, cond_id, stale_id], fresh=True)
    assert {k: v.state.value for k, v in batch.items()} == {mgr_id: "idle", cond_id: "busy", stale_id: "UNKNOWN"}
    assert _claude_row(mgr_flat, store_identity="live-store")["busy"] == 0


def test_socket_fresh_overlay_uses_card1_for_gone_and_opencode_workers():
    """U06-L2 + E2.1 reconciliation: Meta.socket(fresh=True) writes a gone card1 when an indexed session disappears from
    an ok backend (so _reading reads ended rather than stale indexed card1) and observes fresh OpenCode card1 via
    port.card on socket/session cold reads so live OpenCode workers never degrade to UNKNOWN."""
    from engine.meta.feeds import HostAntigravity, MemoryAntigravity
    from engine.seats import Seats, address as addr_mod

    sock = "[ap:SOCKOC]"
    oc_live = "ses_oc_live_socket_1"
    oc_cold = "ses_oc_cold_socket_2"
    agy_gone = "agy-88888888-0000-4000-8000-000000000088"
    oc_feed = MemoryOpenCode([
        {"id": oc_live, "title": "OC live worker", "time": {"created": (T0 - 50) * 1000, "updated": T0 * 1000},
         "metadata": {"kind": "seat", "socket": sock}},
    ])
    agy_host = MemoryAntigravity()
    agy_host.put(agy_gone, socket=sock, created=T0 - 10, phase="done", busy=False,
                 owner="owned", occupied=True, labels={"title": "Neon newer", "socket": sock})
    feeds = {
        "claude": MemoryClaude(),
        "opencode": oc_feed,
        "antigravity": HostAntigravity(host=agy_host),
        "journal": MemoryJournal(),
        "records": MemoryRecords(),
    }
    store = Store.memory()
    seats = Seats(store)
    meta = Meta(store, seats, feeds=feeds, clock=lambda: T0)
    assert meta.step(T0)["errors"] == []

    # Live OpenCode worker indexed on socket: fresh socket read keeps real card1 (never UNKNOWN)
    sv_both = meta.socket(sock, fresh=True)
    by_sid = {s.id: s.state for s in sv_both.sessions}
    assert by_sid[oc_live] == "idle" and by_sid[agy_gone] == "idle"

    # Vanished newer Neon worker: overlay marks gone card1 -> reads ended, never stale idle
    del agy_host.cards[agy_gone]
    sv_after = meta.socket(sock, fresh=True)
    by_sid_after = {s.id: s.state for s in sv_after.sessions}
    assert by_sid_after[agy_gone] == "ended" and by_sid_after[oc_live] == "idle"

    # Cold unindexed OpenCode worker: socket(fresh=True) and cold session() both build card1 -> LIVE, not UNKNOWN
    sock2 = "[ap:SOCKC2]"
    oc_feed.write({"id": oc_cold, "title": "OC cold", "time": {"created": T0 * 1000, "updated": T0 * 1000},
                   "metadata": {"kind": "seat", "socket": sock2}})
    oc_feed.busy.add(oc_cold)
    res = seats.resolve(f"socket:{sock2}", meta=meta, fresh=True)
    assert res.status == addr_mod.ResolveStatus.LIVE and res.session == oc_cold
    assert meta.session(oc_cold).state.value == "busy"
