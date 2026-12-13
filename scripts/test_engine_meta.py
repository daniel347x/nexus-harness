"""Meta (spec [ap:VXED27] §3–§7, §25 M0): the five questions from one place through in-memory adapters; a silent,
stale or contradictory source gives UNKNOWN and a named problem, never a pick; each authority row; ``running`` is a
list; the questions never write; and the budgets (a pass over 5,000 cards within 1 s, a cold ``program()`` within
3 s, an indexed one within 50 ms)."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from engine.meta import (Meta, NoSuchProgram, NoSuchSession, NoSuchSocket, coverage_entry, coverage_state,
                         format_coverage, index, is_silent, rules)
from engine.meta.feeds import MemoryClaude, MemoryHistory, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.store import FILE_NAME, Store

T0 = 1_800_000_000.0


def test_w1_f1_historical_lifecycle_projects_before_step_and_reclassifies_once():
    from fixtures.w1_fixtures import make_card1, make_meta_store
    cards = [make_card1("cc-0a0a0a0a-0a0a-4a0a-8a0a-000000000001", owner_gone=True, generation=0,
                        faults=[{"code": "launch_failed", "detail": {}}]),
             make_card1("agy-4540416c-0b0b-4b0b-8b0b-000000000002", owner_gone=True, native_id=None),
             make_card1("agy-0c0c0c0c-0c0c-4c0c-8c0c-000000000003", owner_gone=True, native_id="native-ok")]
    store = make_meta_store(sessions=cards)
    with store.write("meta") as tx:
        for c in cards:
            tx.execute("UPDATE meta_sessions SET state='closed', end_reason=NULL, ended_at=NULL WHERE id=?", (c["id"],))
        index.set_cursor(tx, "sessions.lifecycle6", "done", now=T0)
    _, feeds, _ = build(registry=[])
    meta = Meta(store, feeds=feeds, clock=lambda: T0)
    assert meta.session("cc-0a0a0a0a-0a0a-4a0a-8a0a-000000000001", index_only=True).lifecycle_state == "ended"
    assert meta.session("cc-0a0a0a0a-0a0a-4a0a-8a0a-000000000001", index_only=True).end_reason == "launch_failed"
    assert meta.session("agy-4540416c-0b0b-4b0b-8b0b-000000000002", index_only=True).lifecycle_state == "ended"
    assert index.session(store, "agy-4540416c-0b0b-4b0b-8b0b-000000000002")["state"] == "closed"
    assert meta.step(T0)["errors"] == []
    for sid, reason in (("cc-0a0a0a0a-0a0a-4a0a-8a0a-000000000001", "launch_failed"), ("agy-4540416c-0b0b-4b0b-8b0b-000000000002", "no_native_id")):
        assert (index.session(store, sid)["state"], index.session(store, sid)["end_reason"]) == ("ended", reason)
    assert index.session(store, "agy-0c0c0c0c-0c0c-4c0c-8c0c-000000000003")["state"] == "closed"
    assert index.cursors(store)["sessions.lifecycle_a1_fix1"]["cursor"] == "done"
    versions = {c["id"]: index.session(store, c["id"])["version"] for c in cards}
    statements = []
    store.db.set_trace_callback(statements.append)
    assert meta.step(T0 + 5)["errors"] == []
    assert versions == {c["id"]: index.session(store, c["id"])["version"] for c in cards}
    assert not any("INTO meta_sessions" in s or "UPDATE meta_sessions" in s for s in statements)


def test_w1_f1_reclassification_resumes_committed_cursor_after_crash(monkeypatch):
    import engine.meta as module
    from fixtures.w1_fixtures import make_card1, make_meta_store
    store = make_meta_store(sessions=[make_card1(f"agy-0d0d0d0d-0d0d-4d0d-8d0d-{n:012d}", owner_gone=True, native_id=None) for n in range(3)])
    with store.write("meta") as tx:
        tx.execute("UPDATE meta_sessions SET state='closed', end_reason=NULL, ended_at=NULL")
        index.set_cursor(tx, "sessions.lifecycle6", "done", now=T0)
    _, feeds, _ = build(registry=[])
    meta = Meta(store, feeds=feeds, clock=lambda: T0)
    monkeypatch.setattr(module, "BATCH", 1)
    original = index.set_cursor
    calls = []

    def cursor(tx, key, value, **kwargs):
        if key == "sessions.lifecycle_a1_fix1":
            calls.append(value)
            if len(calls) == 2:
                raise RuntimeError("simulated keeper crash")
        return original(tx, key, value, **kwargs)

    monkeypatch.setattr(index, "set_cursor", cursor)
    with pytest.raises(RuntimeError, match="simulated keeper crash"):
        meta.step(T0)
    assert index.cursors(store)["sessions.lifecycle_a1_fix1"]["cursor"] == "agy-0d0d0d0d-0d0d-4d0d-8d0d-000000000000"
    first_version = index.session(store, "agy-0d0d0d0d-0d0d-4d0d-8d0d-000000000000")["version"]
    assert index.session(store, "agy-0d0d0d0d-0d0d-4d0d-8d0d-000000000001")["state"] == "closed"
    monkeypatch.setattr(index, "set_cursor", original)
    assert meta.step(T0 + 5)["errors"] == []
    assert index.cursors(store)["sessions.lifecycle_a1_fix1"]["cursor"] == "done"
    assert index.session(store, "agy-0d0d0d0d-0d0d-4d0d-8d0d-000000000000")["version"] == first_version
    assert all(index.session(store, f"agy-0d0d0d0d-0d0d-4d0d-8d0d-{n:012d}")["state"] == "ended" for n in range(3))


def test_w1_f1_program_execution_excludes_retired_conductor_and_shared_listing(monkeypatch):
    from fixtures.w1_fixtures import make_card1, make_meta_store
    old = make_card1("ses_old", phase="waiting", program=P)
    current = make_card1("ses_current", program=P)
    current["turn"]["boundary_at"] = {"at": T0 - 1}
    store = make_meta_store(
        sessions=[{"id": old["id"], "program": P, "recency": T0 + 100, "facts": {"card1": old}},
                  {"id": current["id"], "program": P, "created": T0 - 20, "recency": T0 - 10,
                   "facts": {"card1": current}}],
        programs=[{"handle": P, "kind": "full", "records": {"card": {"state": "done"}}}],
        tenures=[{"program": P, "number": 1, "session": old["id"]},
                 {"program": P, "number": 2, "session": current["id"]}])
    meta = Meta(store, feeds={}, clock=lambda: T0)
    view = meta.program(P, index_only=True)
    assert view.status == "done" and view.turn_live is False and view.active_sessions == ()
    assert view.quiet_since == T0 - 1 and view.conductor["turn_live"] is False
    with store.write("meta") as tx:
        row = index.session(store, current["id"])
        index.put_sessions(tx, [{**row, "facts": {**row["facts"], "watched": 1}}])
    watched = meta.program(P, index_only=True)
    assert watched.status == "running" and watched.turn_live is True and watched.quiet_since is None
    assert watched.active_sessions == (current["id"],) and watched.conductor["phase"] == "waiting"
    listing = meta._listing
    calls = []

    def shared(coverage):
        calls.append(coverage)
        return listing(coverage)

    monkeypatch.setattr(meta, "_listing", shared)
    assert meta.programs()[0].active_sessions == (current["id"],)
    assert len(calls) == 1


def test_w1_schema6_normalizes_v5_sockets_and_adds_lifecycle():
    store = Store.memory()
    store.schema(index.SCHEMA_NAME, index.SCHEMA[:5])
    with store.write("meta") as tx:
        tx.execute("INSERT INTO meta_sessions(id,socket) VALUES ('ses_legacy','abc123')")
    index.ensure(store)
    index.ensure(store)
    row = index.session(store, "ses_legacy")
    assert row["socket"] == "[ap:ABC123]"
    assert all(k in row for k in ("state", "lifetime_class", "state_at", "state_source", "closed_at",
                                  "ended_at", "end_reason", "decider"))
    assert index.sessions(store, socket="abc123") == index.sessions(store, socket="[ap:ABC123]")


@pytest.mark.parametrize("phase,want", [("starting", True), ("running", True), ("done", True),
                                        ("gone", False), ("unknown", None)])
def test_w1_holder_live_is_index_only_and_lifecycle_aware(phase, want):
    from fixtures.w1_fixtures import make_card1, make_meta_store
    sid = "agy-00000000-0000-4000-8000-000000000001"
    card1 = make_card1(sid, phase=phase, owner_gone=phase == "done", lifetime_class="conductor")
    store = make_meta_store(sessions=[card1])
    meta = Meta(store, feeds={})
    assert meta.holder_live(sid) is want
    assert meta.holder_live("ses_missing") is None
    assert meta._live([sid])(sid) is want
    assert index.session(store, sid)["state"] != "unknown"
    with store.write("meta") as tx:
        index.set_silent(tx, "antigravity", "host is silent", now=T0)
    assert meta.holder_live(sid) is None
    assert meta.session(sid, index_only=True).lifecycle_state is None


def test_w1_lifecycle_backfill_is_bounded_once_and_preserves_state_at():
    from engine.meta import LIFECYCLE_COLUMNS
    from fixtures.w1_fixtures import make_card1
    meta, feeds, clock = build(registry=[])
    store = meta.store
    store.schema(index.SCHEMA_NAME, index.SCHEMA[:5])
    card1 = make_card1("cc-0e0e0e0e-0e0e-4e0e-8e0e-000000000004", owner_gone=True, lifetime_class="conductor")
    with store.write("meta") as tx:
        tx.execute("INSERT INTO meta_sessions(id,backend,socket,phase_at,updated_at,facts) VALUES (?,?,?,?,?,?)",
                   ("cc-0e0e0e0e-0e0e-4e0e-8e0e-000000000004", "claude", "abc123", T0 - 10, T0 - 5, index.dump({"card1": card1})))
        tx.execute("INSERT INTO meta_sessions(id,backend,updated_at,facts) VALUES (?,?,?,?)",
                   ("cc-0f0f0f0f-0f0f-4f0f-8f0f-000000000005", "claude", T0 - 5, index.dump({"card1": make_card1("cc-0f0f0f0f-0f0f-4f0f-8f0f-000000000005", phase="unknown")})))
        tx.execute("INSERT INTO meta_sessions(id,backend,updated_at,facts) VALUES (?,?,?,?)",
                   ("cc-1a1a1a1a-1a1a-4a1a-8a1a-000000000006", "claude", T0 - 5, "{}"))
    assert meta.step(T0)["errors"] == []
    row = index.session(store, "cc-0e0e0e0e-0e0e-4e0e-8e0e-000000000004")
    assert row["state"] == "closed" and row["state_at"] == T0 - 10
    assert row["state_source"]["stale"] is True
    assert row["socket"] == "[ap:ABC123]"
    for sid in ("cc-0f0f0f0f-0f0f-4f0f-8f0f-000000000005", "cc-1a1a1a1a-1a1a-4a1a-8a1a-000000000006"):
        unknown = index.session(store, sid)
        assert unknown["state"] is unknown["state_at"] is unknown["state_source"] is None
    version = row["version"]
    assert meta.step(T0 + 5)["errors"] == []
    again = index.session(store, "cc-0e0e0e0e-0e0e-4e0e-8e0e-000000000004")
    assert again["version"] == version
    assert {k: again[k] for k in LIFECYCLE_COLUMNS} == {k: row[k] for k in LIFECYCLE_COLUMNS}


def test_w1_session_state_truth_table_without_held_k1():
    from fixtures.w1_fixtures import make_card1
    assert rules.SESSION_STATES == ("starting", "open", "closed", "ended")
    for runtime, sid in (("claude", "cc-2b2b2b2b-2b2b-4b2b-8b2b-000000000007"), ("opencode", "ses_one"), ("neon", "agy-3c3c3c3c-3c3c-4c3c-8c3c-000000000008")):
        for phase, want in (("starting", "starting"), ("running", "open"), ("waiting", "open"),
                            ("recovering", "open"), ("unknown", None), ("gone", "ended")):
            card1 = make_card1(sid, runtime=runtime, phase=phase)
            assert rules.session_state(card1)[0] == want, (runtime, phase)
    closed = make_card1("agy-3c3c3c3c-3c3c-4c3c-8c3c-000000000008", owner_gone=True)
    assert rules.session_state(closed) == ("closed", None)
    assert rules.session_state(closed, fresh_socket_gone=True) == ("ended", "fresh_socket_gone")
    assert rules.session_state(closed, archived=True) == ("ended", "archived")
    trimmed = make_card1("agy-3c3c3c3c-3c3c-4c3c-8c3c-000000000008", forgotten=True, decider={"kind": "history", "ref": None, "attested": False})
    assert rules.session_state(trimmed) == ("ended", "trimmed")


def test_w1_lifecycle_transition_retains_prior_state_on_unknown():
    from engine.meta import _lifecycle
    from fixtures.w1_fixtures import make_card1
    row = {"id": "ses_one", "facts": {"card1": make_card1("ses_one")}}
    first = _lifecycle(row, now=T0)
    unchanged = _lifecycle(row, prior=first, now=T0 + 1)
    assert first["state_at"] == unchanged["state_at"] == T0
    unknown = _lifecycle({**row, "facts": {}}, prior=first, now=T0 + 2)
    assert unknown["state"] == "open" and unknown["state_source"] == first["state_source"]
    assert unknown["lifetime_class"] == "job"
    ended = _lifecycle({**row, "facts": {"card1": make_card1("ses_one", forgotten=True)}},
                       prior=first, now=T0 + 3)
    assert ended["state_at"] == ended["ended_at"] == T0 + 3
    collected = _lifecycle({"id": "cc-0e0e0e0e-0e0e-4e0e-8e0e-000000000004", "backend": "claude",
                            "facts": {"card1": make_card1("cc-0e0e0e0e-0e0e-4e0e-8e0e-000000000004", owner_gone=True),
                                      "close_reason": "collected"}}, now=T0)
    assert collected["decider"]["kind"] == "collector"


def test_w1_fresh_program_does_not_reuse_an_absent_indexed_holder():
    meta, feeds, clock = build()
    feeds["claude"].put(card(C1, title=f"{P}-001 · Demo"))
    meta.step(T0)
    assert meta.program(P, index_only=True).conductor["session"] == C1
    feeds["claude"].cards.pop(C1)
    current = meta.program(P, fresh=True)
    assert rules.acting_conductor(current).status == rules.ConductorStatus.NOT_LIVE
    assert current.tenures[-1]["lifecycle_state"] == "ended"
    assert meta.program(P, index_only=True).conductor["session"] == C1


def test_k1_shared_card_fixture_forwards_optional_latch():
    from fixtures.w1_fixtures import make_card1
    latch = {"decider": {"kind": "manager", "ref": None, "attested": True},
             "generation": 1, "mode": "forced", "at": T0}
    assert make_card1("agy-3c3c3c3c-3c3c-4c3c-8c3c-000000000008", operator_force_closed=latch)["operator_force_closed"] == latch
    assert "operator_force_closed" not in make_card1("agy-3c3c3c3c-3c3c-4c3c-8c3c-000000000008")


def test_k1_session_state_latch_is_after_unknown_and_before_other_endings():
    from fixtures.w1_fixtures import make_card1
    latch = {"decider": {"kind": "dan", "ref": None, "attested": True},
             "generation": 1, "mode": "forced", "at": T0}
    card1 = {**make_card1("agy-3c3c3c3c-3c3c-4c3c-8c3c-000000000008", forgotten=True), "operator_force_closed": latch}
    assert rules.session_state(card1, archived=True) == ("ended", "force_closed")
    assert rules.session_state(card1, fresh_socket_gone=True) == ("ended", "fresh_socket_gone")
    unknown = {**make_card1("agy-3c3c3c3c-3c3c-4c3c-8c3c-000000000008", phase="unknown"), "operator_force_closed": latch}
    assert rules.session_state(unknown) == (None, None)
    assert rules.session_state({**card1, "writer": {"stalled": True}}) == (None, None)
    assert rules.session_state({**card1, "format": "card/old"}) == (None, None)


@pytest.mark.parametrize("kind", ["dan", "manager"])
@pytest.mark.parametrize("close_decider", [None, "different"])
@pytest.mark.parametrize("owner_gone", [False, True])
def test_k1_lifecycle_latch_decider_and_explicit_reopen(kind, close_decider, owner_gone):
    from engine.meta import _lifecycle
    from fixtures.w1_fixtures import make_card1, make_meta_store
    sid = "agy-00000000-0000-4000-8000-000000000001"
    decider = {"kind": kind, "ref": "operator request", "attested": True}
    other = {"kind": "manager" if kind == "dan" else "dan", "ref": None, "attested": False}
    card1 = make_card1(sid, owner_gone=owner_gone, decider=other if close_decider else None)
    card1["operator_force_closed"] = {"decider": decider, "generation": 1, "mode": "forced", "at": T0 - 1}
    row = {"id": sid, "backend": "antigravity", "facts": {"card1": card1}}
    ended = _lifecycle(row, now=T0)
    assert (ended["state"], ended["end_reason"], ended["decider"]) == ("ended", "force_closed", decider)
    assert ended["ended_at"] == T0
    unchanged = _lifecycle(row, prior=ended, now=T0 + 1)
    assert unchanged["ended_at"] == unchanged["state_at"] == T0
    store = make_meta_store(sessions=[row])
    meta = Meta(store, feeds={})
    assert meta.holder_live(sid) is False and meta._live([sid])(sid) is False
    view = meta.session(sid, index_only=True)
    assert (view.lifecycle_state, view.end_reason, view.decider) == ("ended", "force_closed", decider)
    history = [{"operator_force_closed": card1.pop("operator_force_closed")}]
    card1["close"]["decider"] = None  # The new generation has no inherited close decision.
    reopened = _lifecycle(row, prior=ended, now=T0 + 2)
    assert reopened["state"] == ("closed" if owner_gone else "open")
    assert reopened["ended_at"] is reopened["end_reason"] is None
    assert reopened["decider"] == ({"kind": "unknown", "ref": None, "attested": False} if owner_gone else None)
    assert history[-1]["operator_force_closed"]["decider"] == decider
    with store.write("meta") as tx:
        index.put_sessions(tx, [reopened])
    assert meta.holder_live(sid) is True and meta._live([sid])(sid) is True

P = "[ap:PROG01]"
C1, C2 = "cc-11111111-0000-0000-0000-000000000001", "cc-22222222-0000-0000-0000-000000000002"
W1, H1 = "cc-33333333-0000-0000-0000-000000000003", "cc-44444444-0000-0000-0000-000000000004"
QUICK_NOTE = "```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: running\n```\n"


def card(sid, *, program=P, socket=None, busy=False, title="", parent=None, labels=None, created=T0, **kw):
    return {"id": sid, "title": title, "role": kw.pop("role", "seat"), "program": program, "socket": socket,
            "parent": parent, "model": "claude-opus-5-5", "created": created, "busy": busy, "state": "ready",
            "labels": {"title": title, **(labels or {})}, "archived": kw.pop("archived", False), "recency": created,
            **kw}


def socket_name(core, line, leg, status="", tag=True):
    return (f"[ap:{core}] ⚖️ DISPATCHED · RESULT · Demo · {line} · Leg {leg}" + (f" · {status}" if status else "")
            + (" #prog-result" if tag else ""))


def _with_registry(root: dict) -> dict:
    """W4-A: the reader takes a program's rows from its note's `program_interface.sessions` (the bounded mirror); a
    case that shapes `root["registry"]` gets the same rows in that block, as a pre-cutover root carried them."""
    registry = root.get("registry")
    from engine.meta import feeds as reader_feeds
    if not registry or reader_feeds.raw_mirror_rows(root.get("note") or ""):
        return root
    import yaml as _yaml
    block = "```yaml\n" + _yaml.safe_dump({"program_interface": {"schema_version": 1, "sessions": registry}},
                                          sort_keys=False) + "```\n"
    return {**root, "note": (root.get("note") or "") + block}


def build(*, registry=None, note=QUICK_NOTE, children=None, **meta_kw):
    store = Store.memory()
    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
             "records": MemoryRecords()}
    feeds["records"].roots[P] = _with_registry(
        {"name": f"{P} ⚡ QUICK · Demo program #prog", "note": note, "id": "root-uuid",
         "registry": registry if registry is not None else
         [{"number": 1, "execution": {"backend": "claude", "id": C1}}],
         "children": children or []})
    # W4-A: ``seats_tenures`` is the one tenure authority and the index reads it (``tenures_for`` and
    # ``tenures_by_program``), never the root's human mirror: a case's records registry rows are seeded there, as a
    # pre-cutover root's rows were backfilled.
    reg = feeds["records"].roots[P]["registry"]
    if reg:
        from engine.seats import tenures as seated
        from fixtures.w1_fixtures import put_tenures
        seated.ensure(store)
        with store.write("seats") as tx:
            put_tenures(tx, P, reg, now=T0)
    clock = {"now": T0}
    meta = Meta(store, None, feeds=feeds, clock=lambda: clock["now"], **meta_kw)
    return meta, feeds, clock


@pytest.fixture(autouse=True)
def _registry_rows_are_the_authority(monkeypatch):
    """Seed real W4-A tenure authority before the test's keeper pass, never substitute a read-time answer."""
    real = Meta.step

    def step(self, now=None):
        _seed_registry_tenures(self.store, self.feeds.get("records"), now=self.clock() if now is None else now)
        return real(self, now)

    monkeypatch.setattr(Meta, "step", step)


def _seed_registry_tenures(store, records, *, now):
    """Translate a legacy fixture's declared registry into real seats_tenures, as the keeper mirror owner would."""
    from engine.seats import tenures
    from fixtures.w1_fixtures import put_tenures
    if getattr(records, "registry_silent", False):
        return
    roots = getattr(records, "roots", {}) or {}
    if not any(isinstance(root, dict) and root.get("registry") for root in roots.values()):
        return
    tenures.ensure(store)
    with store.write("seats") as tx:
        for handle, root in roots.items():
            rows = root.get("registry") if isinstance(root, dict) else None
            if not rows:
                continue
            bound = [row for row in rows if row.get("session") or row.get("opencode_session_id")
                     or (isinstance(row.get("execution"), dict) and row["execution"].get("id"))]
            newest_open = max((row.get("number") or 0 for row in bound
                               if row.get("state") not in ("stopped", "ended")), default=0)
            tx.execute("UPDATE seats_tenures SET state='ended', ended_at=?, ending='superseded' "
                       "WHERE scope=? AND role='conductor' AND state='open' AND number!=?",
                       (now, f"program:{handle}", newest_open))
            put_tenures(tx, handle, bound, now=now)
            if newest_open:
                tx.execute("UPDATE seats_tenures SET state='open', ended_at=NULL, ending=NULL "
                           "WHERE scope=? AND role='conductor' AND number=?",
                           (f"program:{handle}", newest_open))


def kinds(meta, since=0):
    return [(e.kind, e.session, e.subject) for e in meta.changes(since).events]


def meta_over(*, roots=None, opencode=(), claude=(), silent=(), now=T0, history=None, tenures=None, store=None):
    """The real Meta on in-memory adapters holding these facts, for a rewired reader's own tests (never a stubbed
    answer): ``roots`` {handle: {name, note, registry, children}}, ``opencode`` the server's session dicts, ``claude``
    cards (``card()``'s shape: the host's records as the Catalog shows them), ``history`` History's pruned sessions
    by program ({handle: [{id, backend, …}]}; None: no History adapter), ``tenures`` program tenure rows
    ({handle: [{number, session, state?}]}) seeded into ``seats_tenures``, ``silent`` the sources whose every read
    raises (``claude`` · ``opencode`` · ``records`` · ``history``), so Meta's coverage reads them silent."""
    feeds = {"claude": MemoryClaude(claude), "opencode": MemoryOpenCode(opencode), "journal": MemoryJournal(),
             "records": MemoryRecords()}
    if history is not None:
        feeds["history"] = MemoryHistory(history)
    for handle, root in (roots or {}).items():
        feeds["records"].roots[rules.program_handle(handle) or handle] = _with_registry(
            {"id": f"root-{handle}", "children": [], **root})
    store = Store.memory() if store is None else store
    if "records" not in silent:
        _seed_registry_tenures(store, feeds["records"], now=now)
    if tenures:
        from engine.seats import tenures as seated
        from fixtures.w1_fixtures import put_tenures
        seated.ensure(store)
        with store.write("seats") as tx:
            for handle, rows in tenures.items():
                put_tenures(tx, handle, rows, now=now)
    elif "records" not in silent:
        # W4-A: a case that describes a program by its records feed (no ``tenures=``) has those registry rows in the
        # authority too, since the index reads ``seats_tenures`` and never the mirror. Each row keeps its own state
        # (``running``/``open`` is open, ``stopped``/``ended`` is ended), which is what the authority reads.
        from engine.seats import tenures as seated
        from fixtures.w1_fixtures import put_tenures
        seeded = {rules.program_handle(h) or h: r["registry"] for h, r in (roots or {}).items()
                  if isinstance(r, dict) and r.get("registry")}
        if seeded:
            seated.ensure(store)
            for handle, rows in seeded.items():
                with store.write("seats") as tx:
                    put_tenures(tx, handle, rows, now=now)
                    # ``put_tenures`` opens only the newest bound row overall; the schema allows one open Conductor
                    # per program, and a case's registry rows carry their own state: the newest row that is not
                    # stopped/ended is open, every other bound row ended.
                    bound = []
                    for row in rows:
                        execution = row.get("execution") if isinstance(row.get("execution"), dict) else {}
                        sid = row.get("session") or execution.get("id") or row.get("opencode_session_id")
                        if str(sid or "").strip() in ("", "null", "~"):
                            continue
                        live = str(row.get("state") or "").strip().lower() not in ("stopped", "ended")
                        bound.append((int(row.get("number") or 0), sid, live))
                    newest_live = max((number for number, _, live in bound if live), default=None)
                    for number, sid, live in bound:
                        opened = live and number == newest_live
                        tx.execute("UPDATE seats_tenures SET state=?, ending=? WHERE scope=? AND session=?",
                                   ("open" if opened else "ended", None if opened else "unknown_backfill",
                                    f"program:{handle}", sid))

    def down(*_, **__):
        raise ConnectionError("this source is down")
    for name in silent:
        for verb in ("select", "session", "page", "active", "changes", "inputs", "phase", "root", "registry",
                     "children", "socket", "card", "pruned"):
            if hasattr(feeds[name], verb):
                setattr(feeds[name], verb, down)
        if name == "records":
            feeds["records"].registry_silent = True   # the test bridge below must not invent rows a silent source holds
    # The production records adapter (feeds.WorkflowyRecords._run) runs each Workflowy read in its own event loop, so
    # a caller inside a running loop must hand Meta to a thread (asyncio.to_thread): these reads keep that property.
    for verb in ("root", "registry", "children", "socket"):
        def looped(*a, _read=getattr(feeds["records"], verb), **k):
            async def go():
                return _read(*a, **k)
            return asyncio.run(go())
        setattr(feeds["records"], verb, looped)
    return Meta(store, None, feeds=feeds, clock=lambda: now)


def meta_indexed(*, roots=None, opencode=(), claude=(), busy=(), seats=None, now=T0, history=None, tenures=None,
                 store=None):
    """``meta_over``'s real Meta with its index built: the keeper's step run over these facts until every root it can
    read is indexed (one first-seen root a pass), so ``overview()`` lists the programs and every answer reads the index,
    as a display reader on the live store does. ``busy``: the OpenCode sessions in the active set at the step."""
    meta = meta_over(roots=roots, opencode=opencode, claude=claude, now=now, history=history, tenures=tenures,
                     store=store)
    meta.seats = seats
    meta.feeds["opencode"].busy = set(busy)
    for _ in range(len(roots or {}) + 1):
        assert meta.step(now)["errors"] == []
    return meta


def test_sessions_is_question_one_for_many_at_once_reading_the_holders_and_coverage_once():
    """``Meta.sessions(ids)`` (M2: the snapshot's states for ~2,700 sessions): each indexed id's answer is
    ``session(id)``'s, read from the index with the four standing holders read once for the whole batch, never once a
    session; an id the index does not hold reads UNKNOWN, never idle; ``fresh=True`` reads each backend's busy now
    (OpenCode's active set, a Claude session by id) and a backend unread now reads UNKNOWN."""
    import types

    class Seats:
        reads = 0

        def holder(self, role):
            Seats.reads += 1
            return types.SimpleNamespace(session="ses_two") if role == "inbox" else None
    opencode = [{"id": sid, "title": sid, "time": {"created": T0 * 1000, "updated": T0 * 1000},
                 "metadata": {"program": P, "kind": "seat"}} for sid in ("ses_one", "ses_two")]
    meta = meta_indexed(roots={P: {"name": f"{P} Demo #prog", "note": QUICK_NOTE,
                                   "registry": [{"number": 1, "execution": {"backend": "claude", "id": C1}}]}},
                        opencode=opencode, claude=[card(C1, title=f"{P}-001 · Demo")], busy={"ses_two"}, seats=Seats())
    Seats.reads = 0
    views = meta.sessions(["ses_one", "ses_two", C1, "ses_never", "ses_one"])
    assert Seats.reads == 4 and list(views) == ["ses_one", "ses_two", C1, "ses_never"]   # four roles, once
    assert {sid: v.state.value for sid, v in views.items()} == {"ses_one": "idle", "ses_two": "busy", C1: "idle",
                                                                "ses_never": "UNKNOWN"}
    assert views["ses_two"].holds == "the inbox's holder" and views["ses_one"].program == P
    assert views["ses_never"].place == "UNKNOWN" and coverage_state(views["ses_never"].coverage["index"]) == "not_indexed"
    assert all(views[sid] == meta.session(sid) for sid in ("ses_one", "ses_two", C1))   # one answer per question
    meta.feeds["opencode"].busy = {"ses_one"}                                            # turned busy since the step
    meta.feeds["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    now = meta.sessions(["ses_one", "ses_two", C1], fresh=True)
    assert [now[s].state.value for s in ("ses_one", "ses_two", C1)] == ["busy", "idle", "busy"]
    assert now["ses_one"].coverage["opencode"] == {"state": "ok", "since": None, "fresh": True}
    assert now[C1].coverage["claude"] == {"state": "ok", "since": None, "fresh": True}
    assert meta.sessions(["ses_one"])["ses_one"].state.value == "idle"                  # the index is untouched

    def down(*_, **__):
        raise ConnectionError("the server is down")
    meta.feeds["opencode"].active = down
    unread = meta.sessions(["ses_one", C1], fresh=True)
    assert unread["ses_one"].state.value == "UNKNOWN" and is_silent(unread["ses_one"].coverage["opencode"])
    assert unread[C1].state.value == "busy"                                              # Claude was read: known


def test_a_programs_members_join_the_sessions_history_pruned_and_a_cold_read_says_whether_its_links_are_current():
    """M1-seal (spec VXED27 §5 M7, §30.8): ``program(p).members`` joins the sessions History pruned from their
    backends (Meta's History adapter; coverage ``history``), on the index and on a fresh read alike; a member a backend
    still lists keeps its own row. A cold read's ``linked`` coverage says whether the index its linked sessions come
    from is current: ``ok`` indexed and current, ``stale since T`` past the keeper's heartbeat, ``silent: never read``
    with no index. History unread is coverage, never an exception, and its members are then simply not listed."""
    roots = {P: {"name": f"{P} Demo #prog", "note": QUICK_NOTE,
                 "registry": [{"number": 1, "execution": {"backend": "claude", "id": C1}}]}}
    pruned = {P: [{"id": "ses_gone1", "backend": "opencode", "kind": "session", "title": "an old seat",
                   "created": T0 - 9e5, "pruned_at": T0 - 8e5},
                  {"id": C1, "backend": "claude", "kind": "session", "title": "restored since", "pruned_at": T0 - 8e5}]}
    claude = [card(C1, title=f"{P}-001 · Demo", busy=True)]
    cold = meta_over(roots=roots, claude=claude, history=pruned)
    view = cold.program(P, fresh=True)
    assert set(view.members) == {C1, "ses_gone1"} and view.coverage["history"] == {"state": "ok", "since": None}
    assert is_silent(view.coverage["linked"]) and view.coverage["linked"].get("never_read") is True
    assert view.status == "running" and view.conductor["session"] == C1             # C1 keeps the host's own row
    indexed = meta_indexed(roots=roots, claude=claude, history=pruned)
    assert indexed.program(P, fresh=True).coverage["linked"] == {"state": "ok", "since": None}
    assert set(indexed.program(P).members) == {C1, "ses_gone1"}                     # the index path joins them too
    with indexed.store.write("engine") as tx:                                        # the keeper stopped long ago
        tx.execute("INSERT INTO engine_heartbeat(id, pass, started_at, ended_at) VALUES (1, 9, ?, ?)",
                   (T0 - 900, T0 - 900))
    assert coverage_state(indexed.program(P, fresh=True).coverage["linked"]) == "stale"
    down = meta_over(roots=roots, claude=claude, history=pruned, silent=("history",))
    view = down.program(P, fresh=True)
    assert is_silent(view.coverage["history"]) and set(view.members) == {C1}
    assert "history" not in meta_over(roots=roots, claude=claude).program(P).coverage   # no History adapter at all


def test_a_fresh_read_of_sessions_reads_every_one_now_indexed_or_not():
    """``sessions(ids, fresh=True)``, the acting reader's last look (the seal's quiescence, a delete): a session the
    index lacks is read whole from its backend now (busy or idle, its place UNKNOWN), one no backend holds reads ended
    (a session History pruned), never UNKNOWN while its backend answers; a backend that cannot be read leaves its
    sessions UNKNOWN."""
    opencode = [{"id": "ses_old", "title": "an old seat", "time": {"created": T0 * 1000, "updated": T0 * 1000},
                 "metadata": {"program": P, "kind": "seat"}}]
    meta = meta_over(opencode=opencode, claude=[card(W1, busy=True)])
    said = meta.sessions(["ses_old", W1, "ses_pruned", "cc-55555555-0000-0000-0000-000000000005"], fresh=True)
    assert {sid: v.state.value for sid, v in said.items()} == {
        "ses_old": "idle", W1: "busy", "ses_pruned": "ended", "cc-55555555-0000-0000-0000-000000000005": "ended"}
    assert said["ses_old"].place == "UNKNOWN" and said["ses_old"].coverage["opencode"] == {
        "state": "ok", "since": None, "fresh": True}
    meta.feeds["opencode"].busy = {"ses_old"}
    assert meta.sessions(["ses_old"], fresh=True)["ses_old"].state.value == "busy"
    assert meta.sessions(["ses_old"])["ses_old"].state.value == "UNKNOWN"            # not fresh: the index alone
    blind = meta_over(opencode=opencode, silent=("opencode",))
    assert blind.sessions(["ses_old"], fresh=True)["ses_old"].state.value == "UNKNOWN"


def line(*, outcome=None, state=None, at=T0):
    """One seal index line (``oc_seal_ledger``'s shape) for P."""
    out = {"core": "PROG01", "sealed_at": at * 1000, "seal": "[ap:SEAL01]", "by": "oc_seal", "at": at * 1000}
    return {**out, **({"outcome": outcome} if outcome else {}), **({"state": state} if state else {})}


@pytest.mark.parametrize("state", ["open", "closed"])
@pytest.mark.parametrize("outcome", ["completed", "stopped"])
def test_wo1_index_only_program_keeps_seal_and_observes_local_reopen(monkeypatch, state, outcome):
    from test_engine_address import wo1_sealed_env, PROG, COND1
    store, _, meta, seals, external = wo1_sealed_env(monkeypatch, state=state, outcome=outcome)
    sealed = meta.program(PROG, index_only=True)
    assert sealed.status == "sealed" and sealed.lifecycle["sealed"] == outcome and sealed.conductor is None
    assert not any("the seal index has no line" in p for p in sealed.problems)
    seals["PROG01"]["state"] = "reopened"
    reopened = meta.program(PROG, index_only=True)
    assert reopened.lifecycle["sealed"] is None and reopened.status != "sealed"
    assert reopened.conductor["session"] == COND1 and reopened.conductor["lifecycle_state"] == state
    seals["PROG01"].pop("state")
    assert meta.program(PROG, index_only=True).status == "sealed"
    assert index.session(store, COND1)["state"] == state
    assert external == []


def test_a_programs_lifecycle_comes_from_the_seal_records_and_a_sealed_program_has_no_conductor():
    """R8 ([ap:R8L9XH]) and R9's sealed clause ([ap:S0QDQS]): the lifecycle is read from the Program Seal record (the
    seal index line: completed, or stopped; a reopen unseals) on the index and on a fresh read alike; a sealed program
    reads status sealed, activity sealed, and has no Conductor (the acting answer says why), while its last Conductor
    stays the program's Conductor again once it is reopened (the newest bound row, live). A root pointer the index
    lacks is a problem, never a pick."""
    roots = {P: {"name": f"{P} Demo #prog", "note": QUICK_NOTE,
                 "registry": [{"number": 1, "execution": {"backend": "claude", "id": C1}}]}}
    meta = meta_indexed(roots=roots, claude=[card(C1, title=f"{P}-001 · Demo")])
    view = meta.program(P)
    assert view.lifecycle["sealed"] is None and view.conductor["session"] == C1 and view.activity == "resting"
    meta.feeds["records"].seals[P] = line()
    for view in (meta.program(P), meta.program(P, fresh=True)):
        assert (view.status, view.activity, view.conductor) == ("sealed", "sealed", None)
        assert (view.lifecycle["sealed"], view.lifecycle["seal"], view.lifecycle["sealed_at"]) == (
            "completed", "[ap:SEAL01]", T0)
        assert rules.acting_conductor(view) == (None, "the program is sealed (completed): a sealed program takes nothing")
    meta.feeds["records"].seals[P] = line(outcome="stopped")
    assert meta.program(P).lifecycle["sealed"] == "stopped"
    meta.feeds["records"].seals[P] = line(state="reopened")                   # Unseal: its last Conductor again
    view = meta.program(P)
    assert view.lifecycle["sealed"] is None and view.conductor["session"] == C1 and view.status != "sealed"
    del meta.feeds["records"].seals[P]
    meta.feeds["records"].roots[P]["note"] = ('```yaml\nprogram_interface:\n  schema_version: 1\n'
                                              '  seal: "[ap:SEAL01]"\n```\n' + QUICK_NOTE)
    view = meta.program(P, fresh=True)
    assert view.lifecycle["sealed"] is None and view.records["seal"] == "[ap:SEAL01]"
    assert any("points at seal [ap:SEAL01]" in p for p in view.problems)
    assert rules.conductor_now([{"number": 1, "session": C1, "live": True}], sealed="stopped")[0] is None


def test_the_cards_typed_seal_request_is_fulfilled_by_a_seal_and_status_reads_the_cards_current_result():
    """R8 (c) and the status of [ap:JRXE4M]: the 📇 card's typed seal request (never an Owed line) reads as
    seal_requested, unfulfilled until a seal is recorded at or after it, then fulfilled with nothing written; a full or
    quick program's status reads done or halted from the card's current Result, and a resume after it supersedes it."""
    roots = {P: {"name": f"{P} Demo #prog", "note": QUICK_NOTE,
                 "registry": [{"number": 1, "execution": {"backend": "claude", "id": C1}}]}}
    meta = meta_over(roots=roots, claude=[card(C1, title=f"{P}-001 · Demo")])
    meta.feeds["records"].cards[P] = {"result": {"state": "done", "at": T0, "text": "done"}, "owed": {"items": []},
                                      "seal_request": {"by": "Conductor -001", "at": T0 + 10, "why": "finished"}}
    view = meta.program(P, fresh=True)
    assert view.status == "done" and view.lifecycle["seal_requested"] == {
        "by": "Conductor -001", "at": T0 + 10, "why": "finished", "fulfilled": False}
    assert view.records["card"]["owed"] == []                                  # the request is not an Owed item
    meta.feeds["records"].seals[P] = line(at=T0 + 20)
    view = meta.program(P, fresh=True)
    assert view.lifecycle["seal_requested"]["fulfilled"] is True and view.status == "sealed"
    meta.feeds["records"].seals[P] = line(at=T0 + 20, state="reopened")       # reopened: still fulfilled by that seal
    assert meta.program(P, fresh=True).lifecycle["seal_requested"]["fulfilled"] is True
    del meta.feeds["records"].seals[P]
    meta.feeds["records"].cards[P] = {"result": {"state": "halted", "at": T0, "text": "a question"}}
    assert meta.program(P, fresh=True).status == "halted"
    meta.feeds["records"].cards[P] = {"result": {"state": "done", "at": T0, "text": "done"}, "resumed_at": T0 + 5}
    assert meta.program(P, fresh=True).status == "running"                    # superseded: quick_state says running


def test_a_programs_activity_is_a_reading_over_its_status_conductor_and_sessions():
    """[ap:JRXE4M]: activity is read, never stored: sealed; working while anyone is busy; waiting while its Conductor's
    turn ended on its own work; resting while its Conductor is idle, a leg open or not; no live Conductor (R9's
    nobody home); UNKNOWN while its Conductor's backend cannot be read."""
    conductor = {"session": C1, "number": 1}
    CS = rules.ConductorStatus
    assert rules.program_activity("sealed", None, CS.SEALED, busy=True) == "sealed"
    assert rules.program_activity("running", {**conductor, "state": "idle"}, CS.LIVE, busy=True) == "working"
    assert rules.program_activity("running", {**conductor, "state": "busy"}, CS.LIVE, busy=False) == "working"
    assert rules.program_activity("running", {**conductor, "state": "waiting"}, CS.LIVE, busy=False) == "waiting"
    assert rules.program_activity("running", {**conductor, "state": "idle"}, CS.LIVE, busy=False) == "resting"
    assert rules.program_activity("done", None, CS.NOT_LIVE, busy=False) == "no live Conductor"
    assert rules.program_activity("done", None, CS.NO_ROW, busy=False) == "no live Conductor"
    assert rules.program_activity("running", None, CS.UNKNOWN, busy=False) == "UNKNOWN"
    assert rules.program_activity("running", None, "unrecognized prose", busy=False) == "UNKNOWN"


def test_the_five_questions_answer_from_one_place():
    children = [{"id": "sock-uuid", "name": socket_name("SOCK01", "build", 1), "created": T0}]
    meta, f, clock = build(children=children)
    meta.step(T0 - 5)                                               # the first look: the baseline
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    f["claude"].put(card(W1, socket="[ap:SOCK01]", parent=C1, busy=True, labels={"row": "IMPL.primary",
                                                                                   "line": "build", "stamp_v": 1,
                                                                                   "leg": 1, "launched_by": C1}))
    report = meta.step(T0)
    assert report["errors"] == [] and "observed" in report["did"][0]
    program = meta.program(P)
    assert program.kind == "quick" and program.conductor["session"] == C1 and program.conductor["number"] == 1
    assert program.status == "running" and set(program.members) == {C1, W1}
    assert [(r.socket, r.line, r.leg) for r in program.running] == [("[ap:SOCK01]", "build", 1)]
    worker = meta.session(W1)
    assert (worker.program, worker.socket, worker.line, worker.leg, worker.state.value, worker.place, worker.role) == (
        P, "[ap:SOCK01]", "build", 1, "busy", "PROGRAM", "IMPL.primary")
    assert worker.started_by == C1 and worker.coverage["claude"] == {"state": "ok", "since": None}
    sock = meta.socket("[ap:SOCK01]")
    assert sock.program == P and [s.id for s in sock.sessions] == [W1] and sock.status == "dispatched"
    overview = meta.overview()
    assert [c.handle for c in overview.programs] == [P] and overview.programs[0].status == "running"
    seen = kinds(meta)
    assert ("seat.started", C1, None) in seen and ("seat.started", W1, "SOCK01") in seen
    assert not any(k == "leg.changed" for k, _, _ in seen)          # a first-seen program's legs are history
    f["records"].roots[P]["children"].append({"id": "sock2", "name": socket_name("SOCK02", "test", 1)})
    f["journal"].append({"kind": "create", "outcome": "accepted", "parent": "root-uuid", "target": None})
    meta.step(T0 + 5)
    assert ("leg.changed", None, "[ap:SOCK02]") in kinds(meta)       # a leg dispatched since is news
    after = meta.changes().cursor
    assert meta.changes(after).events == () and meta.changes(after).cursor == after


def test_a_sessions_line_is_its_stamp_first_then_a_follow_ups_never_its_sockets_title():
    """§4 its socket, line and leg (M2, Meta's choice 2): the line a start stamped (engine.meta.vocab: a Claude label
    or OpenCode metadata) answers; a follow-up whose send stamp names another line replaces it; an unstamped session
    stays None (never guessed from its socket's title)."""
    children = [{"id": "sock-uuid", "name": socket_name("SOCK01", "build", 1), "created": T0}]
    meta, f, _ = build(children=children)
    meta.step(T0 - 5)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    f["claude"].put(card(W1, socket="[ap:SOCK01]", parent=C1, busy=True, last_input_uuid="u1",
                         labels={"row": "IMPL.primary", "line": "M2 the write side"}))
    f["claude"].put(card(H1, socket="[ap:SOCK01]", parent=W1, busy=True))
    f["opencode"].write({"id": "ses_w", "title": "w", "time": {"created": T0 * 1000, "updated": T0 * 1000},
                         "metadata": {"program": P, "kind": "seat", "socket": "[ap:SOCK01]", "line": "M2 on OpenCode"}})
    assert meta.step(T0)["errors"] == []
    assert (meta.session(W1).line, meta.session(H1).line) == ("M2 the write side", None)
    assert meta.session("ses_w").line == "M2 on OpenCode"
    f["claude"].take_input(W1, "u2", {"v": 1, "kind": "follow-up", "sender": C1, "sender_kind": "conductor",
                                      "leg": 2, "socket": "[ap:SOCK02]", "line": "M3 the shape"}, busy=True)
    assert meta.step(T0 + 5)["errors"] == []
    assert meta.session(W1).line == "M3 the shape"                   # the newest stamp's line
    assert meta.sessions([W1])[W1].line == "M3 the shape"


def test_a_sessions_conductor_number_and_parent_are_metas_answers_for_the_apps_tree():
    """§5 M13 (MA): the App's tree asks question 1 for program, Conductor number and parent. The number is the
    session's own registry tenure when the registry binds it, else the number its start stamped, else the tenure of the
    Conductor its start named, else a Conductor title's own; the parent is who started it (§4, ``rules.started_by``:
    the session that launched it, then the seat that started it, its native parent, the Conductor its start named)."""
    W2, C3, LAUNCHER = ("cc-55555555-0000-0000-0000-000000000005", "cc-77777777-0000-0000-0000-000000000007",
                        "cc-66666666-0000-0000-0000-000000000006")
    meta, f, _ = build(registry=[{"number": 1, "execution": {"backend": "claude", "id": C1}},
                                 {"number": 2, "execution": {"backend": "claude", "id": C2}}])
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", role="conductor", labels={"launched_by": LAUNCHER}))
    f["claude"].put(card(C2, title=f"{P}-002 · Demo", role="conductor", busy=True))
    f["claude"].put(card(C3, title=f"{P}-003 · Demo", role="conductor", labels={"registry_n": 3}))
    f["claude"].put(card(W1, socket="[ap:SOCK01]", labels={"conductor_n": 2, "conductor_id": C2}))
    f["claude"].put(card(H1, socket="[ap:SOCK01]", parent=W1, role="helper", labels={"conductor_id": C2}))
    f["claude"].put(card(W2, socket="[ap:SOCK02]"))                                  # an older start: none stamped
    f["opencode"].write({"id": "ses_seat", "title": "seat", "time": {"created": T0 * 1000, "updated": T0 * 1000},
                         "metadata": {"program": P, "kind": "seat", "conductor_sid": C1}})
    assert meta.step(T0)["errors"] == []
    views = meta.sessions([C1, C2, C3, W1, H1, W2, "ses_seat", "ses_never"])
    got = {sid: (v.program, v.conductor_n, v.started_by) for sid, v in views.items()}
    assert got == {C1: (P, 1, LAUNCHER), C2: (P, 2, None), C3: (P, 3, None), W1: (P, 2, C2), H1: (P, 2, W1),
                   W2: (P, None, None), "ses_seat": (P, 1, C1), "ses_never": (None, None, None)}
    assert rules.conductor_number({"id": "cc-4d4d4d4d-4d4d-4d4d-8d4d-000000000009", "title": f"{P}-009 · Demo", "role": "conductor"}) is None
    assert (meta.session(H1).conductor_n, meta.session(H1).started_by) == (2, W1)     # question 1 alone: the same


def test_a_legs_line_is_its_sessions_stamped_line_in_the_programs_lines_and_its_shape():
    """M2's finding 2, closed in MA: a leg's line in program(p).lines, its running list and the shape's lanes is the line
    its session's start stamped (§4: the stamp first), else its socket's title; an unstamped leg keeps its title's."""
    W2 = "cc-55555555-0000-0000-0000-000000000005"
    meta, f, _ = build()
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    assert meta.step(T0)["errors"] == []                                         # the program first seen
    f["records"].roots[P]["children"] = [{"id": "sock1", "name": socket_name("SOCK01", "build", 1), "created": T0},
                                         {"id": "sock2", "name": socket_name("SOCK02", "audit", 1), "created": T0}]
    f["journal"].append({"kind": "create", "outcome": "accepted", "target": "sock1", "parent": "root-uuid"})
    assert meta.step(T0 + 5)["errors"] == []                                     # both legs, on their titles' lines
    f["claude"].put(card(W1, socket="[ap:SOCK01]", busy=True, created=T0 + 6,
                         labels={"line": "MA the shape view", "conductor_id": C1}))
    f["claude"].put(card(W2, socket="[ap:SOCK02]", busy=True, created=T0 + 6))
    assert meta.step(T0 + 10)["errors"] == []
    program = meta.program(P, shape=True)
    assert {line["name"]: [leg["socket"] for leg in line["legs"]] for line in program.lines} == {
        "MA the shape view": ["[ap:SOCK01]"], "(no line)": ["[ap:SOCK02]"]}
    assert {r.socket: r.line for r in program.running} == {"[ap:SOCK01]": "MA the shape view", "[ap:SOCK02]": None}
    assert {lane["name"]: [leg["socket"] for leg in lane["legs"]] for lane in program.shape["lanes"]} == {
        "MA the shape view": ["SOCK01"], "(no line)": ["SOCK02"]}


def test_running_is_a_list_seven_lines_give_seven():
    children = [{"id": f"s{i}", "name": socket_name(f"SOCK0{i}", f"line {i}", 1), "created": T0 + i} for i in range(7)]
    meta, f, _ = build(children=children)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    for i in range(7):
        f["claude"].put(card(f"cc-1000000{i}-0000-0000-0000-00000000000{i}", socket=f"[ap:SOCK0{i}]", parent=C1,
                             busy=True, labels={"line": f"line {i}", "stamp_v": 1, "leg": 1}))
    meta.step(T0)
    running = meta.program(P).running
    assert isinstance(running, tuple) and len(running) == 7 and {r.line for r in running} == {f"line {i}"
                                                                                             for i in range(7)}


def test_a_silent_source_gives_unknown_and_decides_nothing():
    meta, f, clock = build()
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    meta.step(T0)
    phases = []
    f["claude"].phase = lambda sid: phases.append(sid) or ("done", [])

    def down(*a, **k):
        raise ConnectionError("the host is down")
    f["claude"].changes = down
    report = meta.step(T0 + 5)
    assert report["errors"] and report["errors"][0].startswith("claude: ConnectionError")
    view = meta.session(C1)
    assert view.state.value == "UNKNOWN" and is_silent(view.coverage["claude"])
    assert format_coverage(view.coverage["claude"]).startswith("silent since")
    program = meta.program(P)                                       # its Conductor is UNKNOWN, never a guess (R9)
    reading = rules.acting_conductor(program)
    assert program.conductor is None and reading.status == rules.ConductorStatus.UNKNOWN
    assert reading.why.startswith("UNKNOWN: row -001")
    assert index.program(meta.store, P)["conductor"] == C1 and phases == []      # nothing decided, nothing moved


def test_a_stale_keeper_makes_every_answer_stale():
    meta, f, clock = build()
    f["claude"].put(card(C1, title=f"{P}-001 · Demo"))
    meta.step(T0)
    with meta.store.write("engine") as tx:
        tx.execute("INSERT INTO engine_heartbeat(id, pass, started_at, ended_at) VALUES (1, 9, ?, ?)", (T0, T0))
    clock["now"] = T0 + 600
    assert coverage_state(meta.session(C1).coverage["claude"]) == "stale"
    assert format_coverage(meta.session(C1).coverage["claude"]).startswith("stale since")
    assert coverage_state(meta.program(P).coverage["opencode"]) == "stale"
    assert format_coverage(meta.program(P).coverage["opencode"]).startswith("stale since")


def test_sources_that_disagree_become_a_problem_never_a_silent_pick():
    other = "[ap:OTHER1]"
    meta, f, _ = build(registry=[{"number": 1, "execution": {"backend": "claude", "id": C1}}])
    meta.feeds["records"].roots[other] = {"name": f"{other} Other #prog", "note": "", "id": "other-uuid",
                                         "registry": [{"number": 1, "execution": {"backend": "claude", "id": C1}}]}
    f["claude"].put(card(C1, title=f"{P}-001 · Demo"))
    f["claude"].put(card(W1, program=other, socket="[ap:SOCKX1]"))
    f["claude"].put(card(H1, program=P, socket="[ap:SOCKX1]"))
    meta.step(T0)
    meta.step(T0 + 1)                                             # both roots indexed (one first-seen root a pass)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", recency=T0 + 2))
    meta.step(T0 + 3)
    assert "conflicting registry bindings" in " ".join(meta.session(C1).problems)
    assert meta.session(C1).program is None                      # never a pick between the two
    sock = meta.socket("[ap:SOCKX1]")
    assert sock.program is None
    assert sock.problems[0]["code"] == "conflicting_programs"
    assert "name different programs" in sock.problems[0]["detail"]["message"]


def test_one_ladder_on_both_paths_an_unstamped_registry_bound_session_is_a_member():
    """Point 2 of [ap:XIQ2GU] (§4 a session's program: the registry binding is the ladder's first rung; Meta._owners,
    the one place it is built): an unstamped Conductor its program's registry binds is a member on the fresh read (read
    by id, judged by the ladder with the registry read now) and on the index, even when it changed in the very pass that
    first saw the program (the registry read binds it at once: no event, a binding learned); the two paths agree."""
    registry = _claude_rows((1, C1, "running"))
    unstamped = card(C1, program=None, title="a Conductor with no stamp", busy=True)
    worker = card(W1, socket="[ap:SOCK01]", parent=C1, busy=True)
    roots = {P: {"name": f"{P} 🧰 PROGRAM: Demo", "note": QUICK_NOTE, "registry": registry}}
    fresh = meta_over(roots=roots, claude=[unstamped, worker]).program(P, fresh=True)
    assert set(fresh.members) == {C1, W1} and fresh.conductor["session"] == C1
    meta, f, _ = build(registry=registry)
    registered = f["records"].roots[P]["note"]
    f["records"].roots[P]["note"] = QUICK_NOTE        # the baseline reads no registry: P is not yet known
    meta.step(T0 - 5)                                 # the first look: the baseline
    f["records"].roots[P]["note"] = registered        # its registry is read in the pass that first sees the program
    f["claude"].put(unstamped)
    f["claude"].put(worker)
    meta.step(T0)                                     # W1's stamp names P: P first seen, its registry read this pass
    indexed = meta.program(P)
    assert set(indexed.members) == {C1, W1} and meta.session(C1).program == P and indexed.conductor["session"] == C1
    started = [(e.session, e.program) for e in meta.changes().events if e.kind == "seat.started"]
    # W4-A P3 reads a program's mirror in the pass that first sees it, so the session that read binds is indexed
    # with its program in that same pass and announced as started; the stamped worker follows. Still one row each,
    # and both paths name the same members and Conductor above.
    assert started == [(C1, P), (W1, P)]
    assert set(meta.program(P, fresh=True).members) == set(indexed.members)   # the same ladder: the same members


def test_the_authority_rows():
    note_full = "```yaml\npolicy:\n  profile: full\n```\n"
    meta, f, _ = build(note=note_full, registry=[{"number": 1, "execution": {"backend": "claude", "id": C1}},
                                                 {"number": 2, "execution": {"backend": "claude", "id": C2}}])
    f["claude"].put(card(C1, title=f"{P}-001 · Demo"))
    f["claude"].put(card(C2, title=f"{P}-002 · Demo", archived=True))   # the newest row's session is gone
    meta.step(T0)
    view = meta.program(P)
    assert view.kind == "full" and view.conductor is None    # the newest bound row's session is gone: never the older
    assert [t["number"] for t in view.tenures] == [1, 2]  # The joined index projects program tenure history oldest first.
    assert rules.program_of_row("[ap:STAMP1]", "[ap:ROOT01]") == "[ap:STAMP1]"
    assert rules.program_of_row(None, "[ap:ROOT01]") == "[ap:ROOT01]" and rules.program_of_row(None, "x") is None
    assert rules.role_group("IMPL.repair") == "doing" and rules.role_group("AUDIT_NEW.x") == "auditors"
    assert rules.role_group("PROMPT_AUTHOR") == "authors" and rules.role_group("") == "other"
    assert rules.leg_status("## Result\ndone") == ("done", "## Result")
    assert rules.leg_status("## Result\n## Continuation\n")[0] == "dispatched"
    assert rules.leg_status("x\n## PARTIAL\n", started=True) == ("partial", "## PARTIAL")
    assert rules.leg_status("## Result", socket_name("S", "l", 2, "continues"))[0] == "done"
    assert not hasattr(rules, "parse_title")


@pytest.mark.parametrize("row,seat_role,agent,title,expected", [
    ("AUDIT_IMPL.findings", "quick worker", None, None, ("AUDIT_IMPL.findings", False)),   # its own row, as given
    (None, "quick worker", None, None, ("IMPL", True)),            # the ledger's word, a row through LEDGER_ROWS
    (None, "Conductor", None, None, ("CONDUCTOR", True)),
    (None, "Manager", "manager", None, ("MANAGER", True)),
    (None, "spec author", None, None, ("SPEC_AUTHOR.write", True)),   # oc_stamp.ROLE_ROWS
    (None, "focused auditor", None, None, ("AUDIT_REMED.focused", True)),   # AUDIT_ROLES, a role that fixes its family
    (None, "findings auditor", None, None, ("AUDIT.findings", True)),       # no family known: its position only
    (None, "adjudicator / verdict", None, None, ("AUDIT.adjudicator", True)),
    (None, "pre-pass fork", None, None, ("PREPASS", True)),
    (None, "RECON", None, None, ("RECON_FALLBACK", True)),
    # the ledger holds a word: no title or agent words are read, even where they would name a role
    (None, "not a role", "conductor", "· IMPLEMENTER ·", ("unknown", True)),
    # the ledger holds neither (no word, or "unknown"): the agent's typed role only; titles are never parsed
    (None, "unknown", "conductor", None, ("CONDUCTOR", True)),
    (None, None, None, "▸ ⚡ quick worker · [ap:ABC123] · SPEC AUTHOR · U2", ("unknown", True)),
    (None, None, "build", "oc_cache_check", ("unknown", True)),
])
def test_a_sessions_role_is_its_row_else_one_derived_reading(row, seat_role, agent, title, expected):
    """§4 "its role" (ruling [ap:72T3YU] item 3): the session's own row as given; with none, one derived reading every
    role reader's no-row path takes, marked derived; posture's groups read it through ROLE_GROUPS."""
    assert rules.role_reading(row, seat_role, agent=agent, title=title) == expected
    assert rules.role_group(rules.role_reading(None, "series author")[0]) == "authors"
    assert not hasattr(rules, "title_role")
    assert rules.label_role("strictness pass") == "STRICTNESS PASS" and rules.label_role("whatever") is None


def test_label_role_has_one_home_every_reader_shares_and_title_parsing_is_gone():
    """Structured label parsing (rules.label_role) stays shared; title-based role parsers are removed."""
    import oc_telemetry
    import usage_db_sources
    assert oc_telemetry.role_of_label is usage_db_sources.role_of_label is rules.label_role
    assert not hasattr(oc_telemetry, "role_of_title") and not hasattr(usage_db_sources, "role_of_title")
    assert not hasattr(rules, "ROLE_RULES") and not hasattr(oc_telemetry, "ROLE_RULES")


def test_the_conductor_a_caller_may_act_on_is_unknown_past_a_newer_row_it_cannot_read():
    """rules.acting_conductor over the real Meta's cold read (§4: backend silent → UNKNOWN): an OpenCode row newer than
    the live Claude Conductor is read when OpenCode answers, and makes the answer UNKNOWN when it does not."""
    oc1, oc3 = "ses_one000000000000000001", "ses_three0000000000000003"
    registry = [{"number": 1, "execution": {"backend": "opencode", "id": oc1}},
                {"number": 2, "execution": {"backend": "claude", "id": C2}}]
    roots = {P: {"name": f"{P} 🧰 PROGRAM: Demo", "note": QUICK_NOTE, "registry": registry}}
    claude = [card(C2, title=f"{P}-002 · Demo")]
    opencode = [{"id": oc1, "title": f"{P}-001 · Demo", "metadata": {"program": P}}]
    view = meta_over(roots=roots, claude=claude, opencode=opencode).program(P, fresh=True)
    current, why = rules.acting_conductor(view)
    assert {key: current[key] for key in ("session", "number", "state")} == {
        "session": C2, "number": 2, "state": "idle"}
    assert why == "" and current["lifecycle_state"] == "open"
    assert current["state_source"]["store_kind"] == "host_claude"
    # OpenCode down: the Claude row is still the newest bound row, so it may be acted on
    view = meta_over(roots=roots, claude=claude, opencode=opencode, silent=("opencode",)).program(P, fresh=True)
    assert is_silent(view.coverage["opencode"]) and rules.acting_conductor(view)[0]["session"] == C2
    # a newer OpenCode row: read when OpenCode answers, UNKNOWN (never the older Claude row) when it does not
    newer = {P: {**roots[P], "registry": [*registry, {"number": 3, "execution": {"backend": "opencode", "id": oc3}}]}}
    opencode3 = [*opencode, {"id": oc3, "title": f"{P}-003 · Demo", "metadata": {"program": P}}]
    view = meta_over(roots=newer, claude=claude, opencode=opencode3).program(P, fresh=True)
    assert rules.acting_conductor(view)[0]["session"] == oc3
    view = meta_over(roots=newer, claude=claude, opencode=opencode3, silent=("opencode",)).program(P, fresh=True)
    found, why = rules.acting_conductor(view)
    assert found is None and why.startswith("UNKNOWN: row -003") and view.conductor is None   # one answer (R9)
    # nothing live, nothing bound
    gone = meta_over(roots=roots, claude=[card(C2, archived=True)]).program(P, fresh=True)
    assert rules.acting_conductor(gone) == (None, f"the newest bound row -002 ({C2}) has no live session")
    unbound = meta_over(roots={P: {**roots[P], "registry": [{"number": 1}]}}).program(P, fresh=True)
    assert rules.acting_conductor(unbound) == (None, "no registry row is bound to a session")


C3 = "cc-55555555-0000-0000-0000-000000000005"


def test_a_registry_that_could_not_be_read_is_unknown_never_unbound():
    """5a of [ap:AATW97], through the real Meta: Workflowy silent on a cold read (no index, so no tenures) never read
    the registry, so the Conductor a caller may act on is UNKNOWN, never "no registry row is bound"; the same program
    read with Workflowy answering names its Conductor, and a registry read with no bound row still says so."""
    roots = {P: {"name": f"{P} 🧰 PROGRAM: Demo", "note": QUICK_NOTE, "registry": _claude_rows((1, C1, "running"))}}
    claude = [card(C1, title=f"{P}-001 · Demo")]
    view = meta_over(roots=roots, claude=claude, silent=("records",)).program(P, fresh=True)
    assert is_silent(view.coverage["workflowy"]) and view.tenures == () and view.conductor is None
    reading = rules.acting_conductor(view)
    assert reading.tenure is None and reading.status == rules.ConductorStatus.UNKNOWN
    assert reading.why == ("UNKNOWN: its registry could not be read (Workflowy silent: ConnectionError)")
    assert rules.acting_conductor(meta_over(roots=roots, claude=claude).program(P, fresh=True))[0]["session"] == C1
    unbound = meta_over(roots={P: {**roots[P], "registry": [{"number": 1}]}}, claude=claude).program(P, fresh=True)
    assert rules.acting_conductor(unbound) == (None, "no registry row is bound to a session")


def _claude_rows(*rows):
    """Registry rows bound to Claude sessions: (number, session, state)."""
    return [{"number": n, "state": state, "execution": {"backend": "claude", "id": sid}} for n, sid, state in rows]


OC4 = "ses_four0000000000000000004"
IDLE2, IDLE3 = card(C2, title=f"{P}-002 · Demo"), card(C3, title=f"{P}-003 · Demo")
NOBODY3 = f"the newest bound row -003 ({C3}) has no live session"


@pytest.mark.parametrize("case,rows,claude,silent,expect", [
    # [ap:S0QDQS]'s table, row by row: (rows (number, session, state), live Claude sessions, silent backends, answer)
    ("B7: the newest's session gone, the handed-over predecessor idles", ((2, C2, "stopped"), (3, C3, "running")),
     (IDLE2,), (), NOBODY3),
    ("a newest open row not live, an older open row live: never an older row", ((2, C2, "running"), (3, C3, "running")),
     (IDLE2,), (), NOBODY3),
    ("self-resume: the successor bound and live", ((2, C2, "running"), (3, C3, "running")), (IDLE2, IDLE3), (), C3),
    ("self-resume: the predecessor closed, the successor live", ((2, C2, "stopped"), (3, C3, "running")),
     (IDLE2, IDLE3), (), C3),
    ("self-resume before the successor binds: an unbound row is no bound row", ((2, C2, "running"), (3, None, None)),
     (IDLE2,), (), C2),
    # W4-A P3: seats_tenures' OPEN row is the only holder; a program whose rows are all closed has no Conductor
    # (the locked contract of test_w4a_address_meta_room.py), and its live session is never revived by an older read.
    ("a Conductor stopped at a HALT: its row closed, its session waiting", ((3, C3, "stopped"),), (IDLE3,), (),
     "no open conductor tenure"),
    ("a finished program: its last row closed at the final stop, its session idle",
     ((2, C2, "stopped"), (3, C3, "stopped")), (IDLE2, IDLE3), (), "no open conductor tenure"),
    ("a finished program whose last session is gone", ((2, C2, "stopped"), (3, C3, "stopped")), (IDLE2,), (),
     "no open conductor tenure"),
    ("the newest bound row's backend cannot be read", ((2, C2, "running"), (4, OC4, "running")), (IDLE2,),
     ("opencode",), f"UNKNOWN: row -004 ({OC4}), the newest bound, is on the opencode backend, which cannot be read now"),
    # W4-A P3/F11: open state wins over number, so the open -002 decides even though -004 (ended) is newer.
    ("... its row closed or not, never the older live row", ((2, C2, "running"), (4, OC4, "stopped")), (IDLE2,),
     ("opencode",), C2),
])
def test_r9_amended_the_newest_bound_row_if_live_never_an_older_row(case, rows, claude, silent, expect):
    """R9 as amended by [ap:S0QDQS] (§4 its Conductor now), through the real Meta (meta_over, a fresh read of both
    backends): the newest registry row bound to a session, if its backend reports it live; never an older row; UNKNOWN
    when that backend cannot be read; a row's closed state does not enter it, so a HALT's Conductor and a finished
    program's last one are reached by the root. program().conductor and acting_conductor agree (one function). A
    sealed program's none arrives with M1-seal (R8): Meta reads no completed seal into a program's status yet."""
    registry = [{"number": n, "state": state, **({"execution": {"backend": rules.backend_of(sid), "id": sid}} if sid
                                                 else {})} for n, sid, state in rows]
    roots = {P: {"name": f"{P} 🧰 PROGRAM: Demo", "note": QUICK_NOTE, "registry": registry}}
    opencode = [{"id": OC4, "title": f"{P}-004 · Demo", "metadata": {"program": P}}]
    view = meta_over(roots=roots, claude=list(claude), opencode=opencode, silent=silent).program(P, fresh=True)
    found, why = rules.acting_conductor(view)
    if expect.startswith(("cc-", "ses_")):
        assert found["session"] == expect and why == "" and view.conductor["session"] == expect, case
    else:
        assert found is None and view.conductor is None and why == expect, case


def test_point_3_a_conductor_turn_end_moves_the_index_without_a_registry_write():
    """Point 3 of [ap:IPTGJH]: Meta's step, recording a turn end of a program's current Conductor, decides the
    program's Conductor again by the one rule (its index row follows at once, with no registry write and no fresh
    read). Under R9 as amended ([ap:S0QDQS]) an older row never takes it, open or closed, live or not: nobody is home,
    told once with open work."""
    for older, expect in (("running", None), ("stopped", None)):
        meta, f, _ = build(registry=_claude_rows((1, C1, older), (2, C2, "running")), open_work=lambda p: True)
        f["claude"].put(card(C1, title=f"{P}-001 · Demo"))
        f["claude"].put(card(C2, title=f"{P}-002 · Demo", busy=True))
        meta.step(T0)
        assert meta.program(P).conductor["session"] == C2 and index.program(meta.store, P)["conductor"] == C2
        f["claude"].phase = lambda sid: ("gone", ["its Claude session is gone"])
        f["claude"].put({**f["claude"].session(C2), "busy": False, "archived": True})
        meta.step(T0 + 5)
        assert index.program(meta.store, P)["conductor"] == expect        # the step's record moved: no registry write
        assert (meta.program(P).conductor or {}).get("session") == expect  # and the index's answer with it
        gone = [e.session for e in meta.changes().events if e.kind == "conductor.gone"]
        assert gone == ([] if expect else [C2])                            # someone home: no alert


def test_current_conductor_decides_through_the_one_rule(monkeypatch):
    """C1 (``current_conductor``, the re-export the Claude host imports) delegates to Meta's fresh read and decides by
    ``acting_conductor`` / ``conductor_now``: the newest bound row decides, never the older -001 (live on OpenCode),
    and a backend it cannot read is UNKNOWN (raised)."""
    import oc_meta
    rows = [{"number": 1, "state": "stopped", "opencode_session_id": "ses_old000000000000000001"},
            *_claude_rows((2, C2, "running"))]
    roots = {P: {"name": f"{P} 🧰 PROGRAM: Demo", "note": "", "registry": rows}}
    opencode = [{"id": "ses_old000000000000000001", "title": f"{P}-001 · Demo", "metadata": {"program": P}}]
    for claude, expect in (([card(C2, title=f"{P}-002 · Demo")], (C2, 2)), ([], None)):
        meta = meta_over(roots=roots, opencode=opencode, claude=claude)
        monkeypatch.setattr(oc_meta, "open_meta", lambda _m=meta, **_: _m)
        assert asyncio.run(rules.current_conductor(P)) == expect                         # never the closed -001
    meta = meta_over(roots=roots, opencode=opencode, silent=("claude",))                 # the host does not answer
    monkeypatch.setattr(oc_meta, "open_meta", lambda _m=meta, **_: _m)
    with pytest.raises(rules.ConductorUnknown, match="UNKNOWN: row -002"):
        asyncio.run(rules.current_conductor(P))
    meta = meta_over(roots=roots, opencode=opencode, claude=[card(C2, title=f"{P}-002 · Demo")], silent=("opencode",))
    monkeypatch.setattr(oc_meta, "open_meta", lambda _m=meta, **_: _m)
    assert asyncio.run(rules.current_conductor(P)) == (C2, 2)                            # OpenCode down: -002 decides


def test_a_journal_line_re_reads_the_registry_and_the_socket_once():
    children = [{"id": "sock-uuid", "name": socket_name("SOCK01", "build", 1), "created": T0}]
    meta, f, _ = build(children=children)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    f["claude"].put(card(W1, socket="[ap:SOCK01]", parent=C1, busy=True))
    meta.step(T0)
    start = meta.changes().cursor
    f["records"].sockets["[ap:SOCK01]"] = {"name": socket_name("SOCK01", "build", 1), "note": "task\n## Result\nok"}
    f["records"].roots[P]["registry"].append({"number": 2, "execution": {"backend": "claude", "id": C2}})
    from fixtures.w1_fixtures import put_tenures
    with meta.store.write("seats") as tx:                 # the authority follows the registry the root now carries
        tx.execute("DELETE FROM seats_tenures WHERE scope=?", (f"program:{P}",))
        put_tenures(tx, P, f["records"].roots[P]["registry"], now=T0 + 5)
    f["journal"].append({"kind": "edit", "outcome": "accepted", "target": "sock-uuid", "parent": None})
    f["journal"].append({"kind": "edit", "outcome": "accepted", "target": "sock-uuid", "parent": None})
    f["journal"].append({"kind": "edit", "outcome": "accepted", "target": "root-uuid", "parent": None})
    f["claude"].put(card(C2, title=f"{P}-002 · Demo", busy=True))
    reads = f["records"].reads
    meta.step(T0 + 5)
    seen = kinds(meta, start)
    assert ("leg.changed", W1, "[ap:SOCK01]") in seen and ("conductor.seated", C2, "-002") in seen
    assert f["records"].reads - reads == 2                          # one socket read and one root read (the registry is local)
    assert meta.socket("[ap:SOCK01]").status == "done" and meta.program(P).conductor["session"] == C2


QUICK_RESULT = ("```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: running\n  result: '[ap:SOCK01]'\n```\n")


def test_program_view_checks_conductor_membership_against_seats_tenures_not_the_two_row_mirror():
    """A1: a program's Conductor membership is the ``seats_tenures`` authority, never the root's two-row human
    mirror. A historical Conductor bound there but absent from the mirror is not reported as a warning, and its own
    member session is not spilled into ``support``; an id nothing binds still warns."""
    unknown = "cc-99999999-0000-0000-0000-000000000099"
    mirror = _claude_rows((2, C2, "running"), (3, C3, "running"))
    meta, f, _ = build(registry=mirror)
    from fixtures.w1_fixtures import put_tenures
    with meta.store.write("seats") as tx:            # the authority keeps every Conductor; the mirror keeps two rows
        put_tenures(tx, P, [{"number": 1, "session": C1, "state": "ended",
                             "started_at": T0 - 1000, "ended_at": T0 - 500}], now=T0)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", role="conductor", labels={"kind": "conductor"}))
    f["opencode"].write({"id": "ses_member_c1", "title": "a member naming -001",
                         "time": {"created": T0 * 1000, "updated": T0 * 1000},
                         "metadata": {"program": P, "kind": "seat", "conductor_sid": C1, "conductor_n": 1}})
    f["opencode"].write({"id": "ses_member_zz", "title": "a member naming nobody",
                         "time": {"created": T0 * 1000, "updated": T0 * 1000},
                         "metadata": {"program": P, "kind": "seat", "conductor_sid": unknown, "conductor_n": 9}})
    assert meta.step(T0)["errors"] == []
    view = meta.program(P)
    assert not any(f"names a Conductor {C1}" in problem for problem in view.problems)
    assert C1 not in view.support
    assert any(f"names a Conductor {unknown} the registry lacks" in problem for problem in view.problems)


def test_the_records_a_ring_reads_and_a_sockets_landing_marks_fill_where_the_step_re_reads():
    """R7 of [ap:2QSGA4]: ProgramView.records (quick_state's result and question, the 📇 card's state, time, text,
    Owed, Purpose and Progress) and SocketView.marker and .human, filled where the step already re-reads a root or a
    socket, never on a clock: a second landing on one socket moves its marker (no second leg.changed: its status did
    not move); a write under the root re-reads only the card's local file."""
    children = [{"id": "sock-uuid", "name": socket_name("SOCK01", "build", 1), "created": T0}]
    meta, f, _ = build(note=QUICK_RESULT, children=children)
    f["records"].cards[P] = {"result": {"state": "running", "at": T0 - 60, "text": "Leg 1 is building."},
                             "owed": {"items": ["the Manager's call on the backup"]}}
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    f["claude"].put(card(W1, socket="[ap:SOCK01]", parent=C1, busy=True))
    meta.step(T0)                                                   # the program first seen: its root read once
    records = meta.program(P).records
    assert records["quick"] == {"state": "running", "result": "[ap:SOCK01]", "question": None, "updated": None}
    assert records["card"] == {"state": "running", "at": T0 - 60, "text": "Leg 1 is building.",
                               "owed": ["the Manager's call on the backup"], "resumed_at": None, "seal_request": None,
                               "purpose": None, "progress": None}
    assert records["why"] == [] and meta.socket("[ap:SOCK01]").marker is None
    start = meta.changes().cursor
    f["records"].sockets["[ap:SOCK01]"] = {"name": socket_name("SOCK01", "build", 1), "id": "sock-uuid", "note":
                                           "## Task\nFor the human → [ap:EXAMPL]\n## Result\nok\nFor the human → "
                                           "[ap:HUMAN1]\n"}
    f["journal"].append({"kind": "edit", "outcome": "accepted", "target": "sock-uuid", "parent": "root-uuid"})
    meta.step(T0 + 5)
    sock = meta.socket("[ap:SOCK01]")
    assert (sock.status, sock.marker, sock.human) == ("done", "2:## Result", "[ap:HUMAN1]")
    assert {(k, s) for k, _, s in kinds(meta, start)} == {("leg.changed", "[ap:SOCK01]"),
                                                          ("program.changed", None)}
    landed_at = sock.landed
    f["records"].sockets["[ap:SOCK01]"]["note"] += "## Continuation\nnext leg\n## Result\nagain, no pointer\n"
    f["journal"].append({"kind": "edit", "outcome": "accepted", "target": "sock-uuid", "parent": "root-uuid"})
    meta.step(T0 + 10)
    sock = meta.socket("[ap:SOCK01]")
    assert (sock.status, sock.marker, sock.human, sock.landed) == ("done", "7:## Result", None, T0 + 10)
    assert landed_at == T0 + 5 and {k for k, _, _ in kinds(meta, start)} == {"leg.changed",
                                                                            "program.changed"}   # status did not move
    reads, card_reads = f["records"].reads, f["records"].card_reads
    f["records"].cards[P] = {"result": {"state": "done", "at": T0 + 12, "text": "Done. For the human → [ap:HUMAN1]"},
                             "owed": {"items": []}, "resumed_at": T0 - 600}
    f["journal"].append({"kind": "edit", "outcome": "accepted", "target": "card-uuid", "parent": "root-uuid"})
    meta.step(T0 + 15)
    assert meta.program(P).records["card"] == {"state": "done", "at": T0 + 12, "text": "Done. For the human → "
                                               "[ap:HUMAN1]", "owed": [], "resumed_at": T0 - 600, "seal_request": None,
                                               "purpose": None, "progress": None}
    # W4-A P3/P8.5: the step re-reads the root to observe the keeper's mirror; the card itself is the local file only.
    assert f["records"].reads - reads == 1 and f["records"].card_reads == card_reads + 1
    f["records"].roots[P]["note"] = QUICK_RESULT.replace("state: running", "state: halted\n  question: May I deploy?")
    f["records"].cards[P] = OSError("the Library is not mounted")
    f["journal"].append({"kind": "edit", "outcome": "accepted", "target": "root-uuid", "parent": None})
    meta.step(T0 + 20)
    records = meta.program(P).records
    assert records["quick"] == {"state": "halted", "result": "[ap:SOCK01]", "question": "May I deploy?", "updated": None}
    assert records["card"] is None and "its card could not be read (OSError" in records["why"][0]   # named, never a pick


# oc.sh card's edit of the 📇 card node as the write journal records it (2026-12-02, [ap:31RYU5]'s card): an edit names
# no parent (only a create or a move does); its ancestors run from the top to the target itself
CARD_EDIT = {"kind": "edit", "outcome": "accepted", "seam": "node.edit", "target": "card-uuid", "parent": None,
             "ancestors": ["dock-uuid", "root-uuid", "card-uuid"], "tags": ["prog-card"]}


def test_the_cards_edit_as_the_journal_records_it_and_its_writers_turn_end_each_read_the_card_again():
    """[ap:I0OST4]: a full program's finish is its 📇 card's Result, which oc.sh card writes as an edit of the card node
    and then publishes to the Library file. The edit's line re-reads the card's local file (never Workflowy); a look that
    read the line before the file was published keeps the old card, and the writer's turn end reads it again, so the
    finish is indexed before that turn end is decided. A look with neither reads no card."""
    meta, f, _ = build(note="A full program's root: no quick_state.\n")
    f["records"].cards[P] = {"result": {"state": "running", "at": T0 - 60, "text": "Building."}, "owed": {"items": []}}
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    meta.step(T0)
    assert meta.program(P).kind == "full" and meta.program(P).records["card"]["state"] == "running"
    reads, card_reads = f["records"].reads, f["records"].card_reads
    f["records"].cards[P] = {"result": {"state": "continues", "at": T0 + 3, "text": "Leg 2."}, "owed": {"items": []}}
    f["journal"].append(dict(CARD_EDIT))
    meta.step(T0 + 5)                                               # the edit, its file published before this look
    assert meta.program(P).records["card"]["state"] == "continues"
    assert f["records"].card_reads == card_reads + 1                # the local file, once
    f["journal"].append(dict(CARD_EDIT))                            # the finish's edit, its file not yet published
    meta.step(T0 + 10)
    f["records"].cards[P] = {"result": {"state": "done", "at": T0 + 9, "text": "Done."}, "owed": {"items": []}}
    card_reads = f["records"].card_reads
    meta.step(T0 + 15)                                              # published since: no line, no turn end, no read
    assert f["records"].card_reads == card_reads and meta.program(P).records["card"]["state"] == "continues"
    f["claude"].phase = lambda sid: ("done", [])
    f["claude"].put({**f["claude"].session(C1), "busy": False})    # the Conductor's finishing turn ends
    meta.step(T0 + 20)
    assert [e.facts["phase"] for e in meta.changes().events if e.kind == "seat.ended"] == ["done"]
    assert meta.program(P).records["card"] == {"state": "done", "at": T0 + 9, "text": "Done.", "owed": [],
                                               "resumed_at": None, "seal_request": None,
                                               "purpose": None, "progress": None}
    # W4-A P3/P8.5: each journal line under the root re-reads the root and its children for the keeper's mirror
    # observations; the card's own content still comes from the local file, never Workflowy.
    assert f["records"].reads - reads == 4


def test_a_socket_not_indexed_answers_its_marks_read_now():
    meta, f, _ = build()
    f["records"].sockets["[ap:LOOSE1]"] = {"name": socket_name("LOOSE1", "fix", 2), "note":
                                           "```\n## Result\nFor the human → [ap:FENCED]\n```\n## PARTIAL\nhalf\n"}
    sock = meta.socket("[ap:LOOSE1]")
    assert (sock.status, sock.marker, sock.human) == ("partial", "4:## PARTIAL", None)
    marks = rules.socket_marks("## Result\n### Detail\nFor the human → [ap:INSIDE]\n## Next\nFor the human → [ap:OUTSDE]")
    assert marks == {"landed": "Result", "marker": "0:## Result", "human": "[ap:INSIDE]"}   # its own section only


def test_a_turn_end_reads_the_phase_once_and_inputs_carry_their_cause():
    meta, f, _ = build()
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True, last_input_uuid="u1"))
    meta.step(T0)
    phases = []
    # P3 E2.1: Meta makes no host phase read of its own — its turn end is the row's card/1 (the feed's, read once).
    # The spy stays: a regression to a phase read would be caught here.
    f["claude"].phase = lambda sid: phases.append(sid) or ("done", [])
    f["claude"].take_input(C1, "u2", {"v": 1, "kind": "steer", "sender": "Manager-Session-342",
                                      "sender_kind": "manager"}, busy=True)
    meta.step(T0 + 5)
    f["claude"].put({**f["claude"].session(C1), "busy": False})
    meta.step(T0 + 10)
    meta.step(T0 + 15)                                              # nothing changed: no read
    steers = [e for e in meta.changes().events if e.kind == "steer.arrived"]
    assert [(e.facts["cause"], e.facts["input"]) for e in steers] == [("manager", "u2")]
    ended = [e for e in meta.changes().events if e.kind == "seat.ended"]
    assert phases == [] and [e.facts["phase"] for e in ended] == ["done"]


def test_a_dead_conductor_with_open_work_is_noticed_once():
    meta, f, _ = build(open_work=lambda program: True)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    meta.step(T0)
    f["claude"].phase = lambda sid: ("gone", ["its Claude session is gone"])
    f["claude"].put({**f["claude"].session(C1), "busy": False, "archived": True})
    meta.step(T0 + 5)
    meta.step(T0 + 10)
    gone = [e for e in meta.changes().events if e.kind == "conductor.gone"]
    assert len(gone) == 1 and gone[0].program == P and gone[0].session == C1


def test_no_such_only_when_no_source_has_it_and_the_questions_never_write(tmp_path):
    meta, f, _ = build()
    with pytest.raises(NoSuchSession):
        meta.session("cc-99999999-0000-0000-0000-000000000009")
    with pytest.raises(NoSuchProgram):
        meta.program("[ap:NOPE01]")
    with pytest.raises(NoSuchSocket):
        meta.socket("[ap:NOPE02]")
    path = tmp_path / FILE_NAME
    with Store.open(path) as store:                               # real tenure authority, still no meta tables
        _seed_registry_tenures(store, f["records"], now=T0)
    reader = Meta(Store.reader(path), None, feeds=meta.feeds, clock=meta.clock)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo"))
    assert reader.program(P).conductor["session"] == C1            # answered fresh from the sources
    assert reader.session(C1).program == P and reader.overview().programs == ()
    assert not index.present(Store.open(path))                     # nothing was created on the read-only path


def test_a_handle_whose_sources_are_silent_answers_with_its_coverage_never_no_such():
    """Point 3 of [ap:XIQ2GU] (§3 Errors: only when no source has the handle; a dead source is coverage), through the
    real Meta: a program, a session and a socket whose sources are silent answer UNKNOWN with that coverage, never the
    exception, so a reader never mistakes "unread" for "none"; one silent source is enough (it might hold the handle)."""
    every = ("claude", "opencode", "records")
    view = meta_over(silent=every).program(P, fresh=True)
    assert (view.status, view.members, view.conductor) == ("UNKNOWN", (), None)
    assert all(is_silent(view.coverage[s]) for s in ("claude", "opencode", "workflowy"))
    assert rules.acting_conductor(view).status == rules.ConductorStatus.UNKNOWN
    assert rules.acting_conductor(view)[1].startswith("UNKNOWN: its registry could not be read")
    assert is_silent(meta_over(silent=every).program(P).coverage["opencode"])      # unindexed: the same read
    assert is_silent(meta_over(silent=("opencode",)).program("[ap:NOPE01]").coverage["opencode"])
    session = meta_over(silent=every).session(C1)
    assert (session.state.value, session.program, session.place) == ("UNKNOWN", None, "UNKNOWN")
    assert is_silent(session.coverage["claude"])
    sock = meta_over(silent=every).socket("[ap:SOCK01]")
    assert (sock.status, sock.sessions) == ("UNKNOWN", ()) and is_silent(sock.coverage["workflowy"])
    with pytest.raises(NoSuchProgram):                  # every source answered, and none has it
        meta_over().program("[ap:NOPE01]")
    with pytest.raises(NoSuchSocket):
        meta_over().socket("[ap:NOPE02]")


def test_a_handle_with_no_ap_core_names_no_session_by_socket_never_every_one():
    """[ap:72T3YU] item 2 (Leg 5's spec point 1), through the real Meta: a socket handle with no ``[ap:]`` core (an 8-hex
    node prefix, as telemetry's handles are) names no session by socket, on the index and on the fresh read: an empty
    list with its coverage saying why, never every session the index holds, and no backend is asked (a stamp whose
    socket is that bare text names nothing); an ``[ap:]`` handle still names its own; ``oc_meta.on_sockets`` (on its
    worker thread) asks only a handle that can name any."""
    import oc_meta
    node = "3f3754e2"
    meta, f, _ = build()
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    f["claude"].put(card(W1, socket="[ap:SOCK01]", parent=C1, busy=True))
    meta.step(T0)
    assert {r["id"] for r in index.sessions(meta.store)} == {C1, W1}
    f["records"].sockets[f"[ap:{node}]"] = {"name": "a node read by its 8-hex handle", "note": ""}  # Memory's key
    view = meta.socket(node)
    assert view.sessions == () and coverage_state(view.coverage["sessions"]) == "none_named"
    assert format_coverage(view.coverage["sessions"]).startswith("none named: a handle with no [ap:] core")
    assert [s.id for s in meta.socket("[ap:SOCK01]").sessions] == [W1]
    assert oc_meta.on_sockets([node, "[ap:SOCK01]"], meta=meta) == ({W1}, [])
    fresh = meta_over(claude=[card(H1, socket=node), card(W1, socket="[ap:SOCK01]")])
    fresh.feeds["records"].sockets[f"[ap:{node}]"] = {"name": "the same node", "note": ""}
    view = fresh.socket(node)
    assert view.sessions == () and coverage_state(view.coverage["sessions"]) == "none_named"
    assert "claude" not in view.coverage or not view.coverage["claude"].get("fresh")   # never asked
    assert [s.id for s in fresh.socket("[ap:SOCK01]").sessions] == [W1]
    assert rules.socket_core(node) is None and rules.socket_core(f"{node}-0000-0000-0000-000000000000") is None
    assert rules.socket_core("[ap:sock01]") == rules.socket_core("SOCK01") == "SOCK01"


def test_budgets_a_pass_over_5000_cards_a_cold_and_an_indexed_program():
    meta, f, _ = build()
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    for i in range(4999):
        f["claude"].put(card(f"cc-{i:08x}-0000-0000-0000-000000000000", program=P if i % 10 == 0 else None,
                             socket=f"[ap:S{i % 50:05d}]", busy=i % 7 == 0, created=T0 + i))
    meta.feeds["claude"].changes = _all_pages(meta.feeds["claude"])
    began = time.monotonic()
    meta.step(T0)
    assert time.monotonic() - began < 1.0
    cold_meta, cold, _ = build()
    for i in range(500):
        cold["claude"].put(card(f"cc-{i:08x}-0000-0000-0000-000000000000", created=T0 + i))
    began = time.monotonic()
    assert cold_meta.program(P, fresh=True).handle == P
    assert time.monotonic() - began < 3.0
    began = time.monotonic()
    assert meta.program(P).conductor["session"] == C1
    assert time.monotonic() - began < 0.05


def _all_pages(port):
    real = port.changes
    return lambda since, limit: real(since, 5000)


def test_the_inbox_log_has_one_line_for_each_new_kind():
    import oc_inbox_agent
    base = {"at": T0, "program": P, "target": C1, "journal": True}
    lines = {kind: oc_inbox_agent.render_journal({**base, "event": kind, **fields}) for kind, fields in (
        ("seat.started", {"place": "PROGRAM", "role": "IMPL.primary", "key": "SOCK01"}),
        ("seat.ended", {"phase": "done"}), ("leg.changed", {"key": "[ap:SOCK01]", "status": "done",
                                                             "previous": "running", "heading": "## Result"}),
        ("conductor.seated", {"key": "-002"}), ("conductor.gone", {"cause": "its session is gone"}),
        ("timer.fired", {"rule": "context_watchdog"}), ("commitment.changed", {"key": "C-0041", "state": "armed"}),
        ("action.done", {"action": "start_seat", "outcome": "done", "to": "[ap:SOCK02]"}))}
    # pause.changed (U03, [ap:2UPBBM] §5.2) is Program Core's own record of a pause, read by meta changes and later the
    # Docket; the coarse lifecycle facts (U05, [ap:E7O4O0] §3.3) are the state machine's records: the inbox's log shows
    # none of them (oc_inbox_agent.RECORD_ONLY: render_journal answers None), so nothing new reaches the Manager; nor
    # the hold step's acts and orphan (P3 [ap:Y1I5DT] E1.5: hold.admitted, released, refused, orphaned)
    records = {"pause.changed", "session.closed", "session.captured", "session.forgotten", "session.context",
               "hold.admitted", "hold.released", "hold.refused", "hold.orphaned",
               # W4-E's change signals (program.changed, tenure.changed, session.changed) are RECORD_ONLY: meta changes
               # and the App followers read them, the Manager's inbox log shows none.
               "program.changed", "tenure.changed", "session.changed",
               # Typed program authority events are records, not extra inbox log lines.
               "prog.pause_changed", "prog.config_changed",
               "mark.changed", "mark.note_changed", "mark.view_changed", "mark.tag_def_changed", "mark.meta_changed",
               "relay.series_changed", "relay.leg_changed", "relay.piece_check_changed", "relay.audit_changed",
               "prog.card_changed", "prog.owed_changed", "prog.report_changed", "prog.row_changed",
               "fork.reported"}
    assert set(oc_inbox_agent.RECORD_ONLY) == records
    # The Delivery table's mail kinds, the allocator's policy records, the strand's record and the review retry are
    # records of their own tables, never inbox-log lines (render_journal answers None for each).
    not_lines = {"alloc.policy_changed", "alloc.look_recorded",
                 "alloc.queue_changed", "alloc.hold_changed", "alloc.spike_changed", "alloc.ladder_changed",
                 "alloc.directive_committed", "alloc.actuation_recorded", "alloc.actuation_resolved",
                 "alloc.look_checkpoint_committed", "alloc.price_run_recorded", "alloc.artifact_registered",
                 "alloc.notice_recorded", "alloc.reconciled",
                 "mail.sent", "mail.delivered", "mail.withdrawn",
                 "mail.returned", "mail.held", "mail.resolved", "mail.answered", "mail.handover_opened",
                 "mail.handover_resolved", "review_presentation_retry", "strand.recorded",
                 # the Docket's and the program record's own records: their tables and the Desk's card carry them,
                 # never the Manager's inbox log (render_journal answers None for each, as for the mail kinds above).
                 "decision.opened", "decision.answered", "decision.applied", "decision.closed",
                 "decision.resume_paid", "prog.sealed", "prog.reopened", "prog.record_changed",
                 "prog.seal_request_changed", "prog.wait_changed"}
    from engine.store import DK_KINDS, PROG_KINDS
    not_lines.update((*DK_KINDS, *PROG_KINDS))
    assert all(lines.values()) and set(lines) == set(rules_kinds()) - {"steer.arrived", "socket.landed", "seat.halted",
                                                                       "seat.gone", "seat.failed", "seat.rested",
                                                                       "seat.stalled", "seat.waiting",
                                                                       *records, *not_lines}
    assert all(oc_inbox_agent.render_journal({**base, "event": kind, "decider": {"kind": "keeper", "ref": "x",
                                                                              "attested": False}})
               is None for kind in records)
    assert all(oc_inbox_agent.render_journal({**base, "event": kind}) is None for kind in not_lines)
    assert "running → done" in lines["leg.changed"] and "seated Conductor -002" in lines["conductor.seated"]


def rules_kinds():
    from engine.store import EVENT_KINDS
    return EVENT_KINDS


def test_a_cold_start_indexes_every_session_and_announces_only_the_new():
    meta, f, _ = build()
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", created=T0 - 3600, last_input_uuid="old"))
    meta.step(T0)                                                   # cold: indexed, never announced
    assert [(e.kind, e.session) for e in meta.changes().events] == [
        ("session.changed", C1), ("program.changed", None)]
    import oc_inbox_agent
    assert "session.changed" in oc_inbox_agent.RECORD_ONLY
    assert oc_inbox_agent.render_journal({"event": "session.changed", "at": T0}) is None
    assert meta.session(C1).program == P
    f["claude"].put(card(W1, socket="[ap:SOCK01]", created=T0 + 1))
    meta.step(T0 + 5)
    assert [(e.kind, e.session) for e in meta.changes().events] == [
        ("session.changed", C1),             # Record-only baseline invalidation, never inbox news.
        ("program.changed", None),          # W4-E: the cold start materialized this program's summary
        ("seat.started", W1),
        ("program.changed", None)]          # W4-E: the new session changed this program's bundle


# ------------------------------------------------------------------ U03: a program's paused state ([ap:2UPBBM] §5, §9 P1)

PAUSED = T0 + 100                     # Dan's press, in whole seconds as the writer records it
ROOT_EDIT = {"kind": "edit", "outcome": "accepted", "target": "root-uuid", "parent": None}


def iso(t: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def pause_block(at: float = PAUSED, *, lifted: float | None = None, by: str = "Dan", ref: str = "null",
                extra: str = "") -> str:
    """A ``program_pause`` block as oc.sh pause writes it (§5.1): Dan's acts, never a state."""
    unpause = (f'  unpaused_at: "{iso(lifted)}"\n  unpaused_by: Dan\n  unpaused_via: app:phone\n' if lifted is not None
               else "  unpaused_at: null\n  unpaused_by: null\n  unpaused_via: null\n")
    return ("```yaml\nprogram_pause:\n  # Dan's acts only. Whether a pause is in force is Program Core's answer.\n"
            f'  paused_at: "{iso(at)}"\n  by: {by}\n  via: app:desktop\n  why: "coming back to it after the trial"\n'
            f"  ref: {ref}\n" + unpause + extra + "```\n")


def pause_record(at: float = PAUSED, **kw) -> dict:
    return rules.pause_record(pause_block(at, **kw))


def pauses(meta, since=0) -> list:
    return [e for e in meta.changes(since).events if e.kind == "pause.changed"]


def typed_pause(meta, *, at: float = PAUSED, lifted: float | None = None, **kw):
    """Dan's pause as the TYPED authority on this fixture's own store, past both gates (W6-Engine-Typed: SQLite's
    prog_records(kind='pause') is the one pause authority; a root note's block is never read)."""
    from engine.prog import ProgRecords
    ProgRecords.ensure(meta.store)
    owner = ProgRecords(meta.store, clock=lambda: PAUSED)
    owner.mark_migrated(at=PAUSED - 1)
    owner.mark_engine_typed_migrated(at=PAUSED)
    body = {"by": "Dan", "via": "app:desktop", "paused_at": at, "why": "coming back to it after the trial", **kw}
    if lifted is not None:
        owner.set_pause(P, **body)
        return owner.clear_pause(P, by="Dan", via="app:desktop", unpaused_at=lifted)
    return owner.set_pause(P, **body)


def typed_unpause(meta, *, at: float = PAUSED + 300):
    """Dan's unpause on the typed row (the record rules.pause_now reads as ended)."""
    from engine.prog import ProgRecords
    return ProgRecords(meta.store, clock=lambda: PAUSED + 400).clear_pause(
        P, by="Dan", via="app:desktop", unpaused_at=at)


def typed_events(meta) -> list:
    """The typed pause transitions: prog_records' own journal events (never a Workflowy-sourced pause.changed)."""
    return meta.store.events(kinds=["prog.pause_changed"], program=P)


def test_u03_the_pause_record_is_read_as_written_and_a_block_that_cannot_be_read_is_a_problem():
    """§5.1, §5.2 pause_record: the root's block as written, its eight fields as JSON text (an unquoted time or handle
    YAML reads as a datetime or a list is kept as the writer spells it, so the index's JSON copy compares equal on a
    re-read); None with no block; a block that cannot be read is a problem worded to follow "its program_pause block",
    never a pause read in force or lifted."""
    import json
    assert rules.pause_record(QUICK_NOTE) is None and rules.pause_record(None) is None and rules.pause_record("") is None
    record = rules.pause_record(QUICK_NOTE + pause_block(ref='"[ap:VTBBAP]"'))
    assert record == {"paused_at": iso(PAUSED), "by": "Dan", "via": "app:desktop",
                      "why": "coming back to it after the trial", "ref": "[ap:VTBBAP]", "unpaused_at": None,
                      "unpaused_by": None, "unpaused_via": None}
    assert json.loads(json.dumps(record)) == record
    assert rules.pause_record(pause_block(ref="[ap:VTBBAP]"))["ref"] == "[ap:VTBBAP]"       # YAML's list of one
    assert rules.pause_record(pause_block().replace(f'"{iso(PAUSED)}"', iso(PAUSED))) == pause_record()   # a datetime
    assert pause_record(lifted=PAUSED + 30)["unpaused_at"] == iso(PAUSED + 30)
    problems = {
        "is doubled (2 blocks)": pause_block() + pause_block(),
        "is not in a fenced yaml block": "program_pause:\n  paused_at: x\n",
        "does not parse as YAML": "```yaml\nprogram_pause:\n  paused_at: [unclosed\n  by: Dan\n```\n",
        "is not a mapping of its fields": "```yaml\nprogram_pause: yes\n```\n",
        "has no until as a UTC time (ISO 8601, …Z)": pause_block(extra="  until: tomorrow\n"),
        "has no paused_at as a UTC time": pause_block().replace(f'  paused_at: "{iso(PAUSED)}"\n', ""),
        "has no paused_at as a UTC time (": pause_block().replace(iso(PAUSED), iso(PAUSED)[:-1]),   # no zone
        "says by: Manager: a pause is Dan's word only": pause_block(by="Manager"),
        "holds half an unpause": pause_block().replace("unpaused_by: null", "unpaused_by: Dan"),
        "has its unpaused_at before its paused_at": pause_block(lifted=PAUSED - 60),
    }
    for words, note in problems.items():
        got = rules.pause_record(QUICK_NOTE + note)
        assert set(got) == {"problem"} and got["problem"].startswith(words), (words, got)


def test_u03_pause_now_is_the_one_rule_over_dans_record_and_three_record_times():
    """§5.2 and §6.4, row by row: never paused → None; in force; ended by the unpause the record holds (even in its own
    second); by a seal, a resume or work only in a later whole second than the pause (the same second, a time before
    it, or an unknown time leaves it in force); several ends: the earliest (a tie in the order unpause, seal, resume,
    work); a record that cannot be read → unknown, whatever else is known."""
    record = pause_record()
    assert rules.pause_now(None) is None
    assert rules.pause_now(record) == {"in_force": True, "since": PAUSED, "by": "Dan", "via": "app:desktop",
                                       "why": "coming back to it after the trial", "ref": None, "ended": None}
    assert rules.pause_now(pause_record(lifted=PAUSED + 30))["ended"] == {"by": "unpause", "at": PAUSED + 30}
    lifted_at_once = rules.pause_now(pause_record(lifted=PAUSED))
    assert lifted_at_once["in_force"] is False and lifted_at_once["ended"]["by"] == "unpause"
    for key, by in (("sealed_at", "seal"), ("resumed_at", "resume"), ("worked_at", "work")):
        assert rules.pause_now(record, **{key: PAUSED + 1})["ended"] == {"by": by, "at": PAUSED + 1}, key
        for still in (PAUSED + 0.9, PAUSED, PAUSED - 3600, None):          # the same second, before it, unknown
            assert rules.pause_now(record, **{key: still})["in_force"] is True, (key, still)
    both = rules.pause_now(pause_record(lifted=PAUSED + 50), sealed_at=PAUSED + 20, worked_at=PAUSED + 90)
    assert both["in_force"] is False and both["ended"] == {"by": "seal", "at": PAUSED + 20}
    assert rules.pause_now(record, resumed_at=PAUSED + 5, worked_at=PAUSED + 5)["ended"]["by"] == "resume"
    doubled = rules.pause_record(pause_block() + pause_block())
    assert rules.pause_now(doubled, sealed_at=PAUSED + 9) == {"unknown": doubled["problem"]}


def _status_without_pause(lifecycle_, *, turn_live, open_legs, card=None, quick_state=None):
    """``rules.program_status``'s no-pause order (§4.7's eleven rows, W5-B.5 restored), for the pause grid."""
    if (lifecycle_ or {}).get("sealed"):
        return "sealed"
    if turn_live is True:
        return "running"
    verdict = rules.card_verdict(card)
    if verdict:
        return verdict
    asked = (lifecycle_ or {}).get("seal_requested")
    if isinstance(asked, dict) and not asked.get("fulfilled"):
        return "waiting"
    if bool(open_legs) or rules.result_now(card) == "running":
        return "running"
    if quick_state == "seeded":
        return "running"
    return quick_state if quick_state in ("running", "halted", "done") else "UNKNOWN"


def test_u03_program_status_reads_paused_in_its_order_and_without_a_pause_exactly_as_before():
    """§5.2's order: sealed → UNKNOWN for a pause record that cannot be read → paused while in force → the §4.7
    eleven-row answer (W5-B.5 restored) for every other combination. Sealed beats paused; paused beats running, halted
    and done; an ended pause, or none, gives the same answer as no pause at all."""
    import itertools
    in_force = rules.pause_now(pause_record())
    ended = rules.pause_now(pause_record(), worked_at=PAUSED + 60)
    unknown = rules.pause_now(rules.pause_record(pause_block() * 2))
    lifecycles = (None, {"sealed": None}, {"sealed": "completed"}, {"sealed": "stopped"})
    cards = (None, {"state": "done", "at": T0}, {"state": "halted", "at": T0}, {"state": "running", "at": T0},
             {"state": "done", "at": T0, "resumed_at": T0 + 1})
    quick = (None, "seeded", "running", "halted", "done", "sealed", "paused")
    for life, work, card_, q in itertools.product(lifecycles, (False, True), cards, quick):
        before = _status_without_pause(life, turn_live=work, open_legs=work, card=card_, quick_state=q)
        facts = {"turn_live": work, "open_legs": work, "card": card_, "quick_state": q}
        assert rules.program_status(life, **facts) == before
        assert rules.program_status(life, pause=None, **facts) == before
        assert rules.program_status(life, pause=ended, **facts) == before
        sealed = bool((life or {}).get("sealed"))
        assert rules.program_status(life, pause=in_force, **facts) == ("sealed" if sealed else "paused")
        assert rules.program_status(life, pause=unknown, **facts) == ("sealed" if sealed else "UNKNOWN")
    assert "paused" not in {_status_without_pause(None, turn_live=False, open_legs=False, quick_state="paused")}


def test_u03_a_paused_program_reads_paused_with_its_underlying_status_and_its_problems():
    """§5.2 on the real Meta (index and fresh read alike): the TYPED pause (prog_records) makes it read paused, its pause
    carrying underlying (a halted card keeps its question in view: underlying halted); the overview's card reads paused; a
    member busy in a paused program is shown (the yet working problem), never treated either way; and a Workflowy
    program_pause block, doubled or not, is never read: SQLite truth stands."""
    meta, f, _ = build(note=QUICK_NOTE)
    typed_pause(meta)
    from engine.seats import tenures as seated
    from fixtures.w1_fixtures import put_tenures
    seated.ensure(meta.store)                                     # the tenure authority, so the Conductor is real
    with meta.store.write("seats") as tx:
        put_tenures(tx, P, [{"number": 1, "session": C1}], now=T0)
    f["records"].cards[P] = {"result": {"state": "halted", "at": T0, "text": "May I deploy?"}, "owed": {"items": []}}
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", created=T0 - 3600, labels={"kind": "conductor"}))
    assert meta.step(T0 + 200)["errors"] == []
    for view in (meta.program(P), meta.program(P, fresh=True)):
        assert view.status == "paused" and view.pause["in_force"] is True and view.pause["underlying"] == "halted"
        assert (view.pause["since"], view.pause["by"], view.pause["via"]) == (PAUSED, "Dan", "app:desktop")
        assert view.records["pause"] is None and not [p for p in view.problems if "paus" in p]
        assert view.activity == "resting"                     # its sessions are still read: activity is not status
    assert [(c.handle, c.status) for c in meta.overview().programs] == [(P, "paused")]
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", created=T0 - 3600, labels={"kind": "conductor"}, busy=True,
                         recency=T0 + 205))
    assert meta.step(T0 + 210)["errors"] == []
    view = meta.program(P)
    assert view.status == "paused" and view.pause["underlying"] == "running" and view.activity == "working"
    assert f"paused since {iso(PAUSED)}, yet working: {C1}" in view.problems
    f["records"].roots[P]["note"] = QUICK_NOTE + pause_block() + pause_block()   # a hand-written doubled block
    f["journal"].append(dict(ROOT_EDIT))
    assert meta.step(T0 + 220)["errors"] == []
    view = meta.program(P)
    assert view.status == "paused" and view.pause["in_force"] is True and set(view.pause) != {"unknown"}
    assert not [p for p in view.problems if "program_pause" in p]     # the doubled block is never read at all


def test_u03_a_typed_pause_transition_emits_prog_pause_changed_and_a_root_edit_never_moves_it(tmp_path):
    """§5.2: with the typed authority live, Dan's pause transitions are prog_records' own ``prog.pause_changed`` events,
    one per write; a keeper re-read of the root (a block added, dropped or doubled) records no ``pause.changed`` and
    never moves the pause — SQLite truth wins over Workflowy YAML."""
    meta, f, _ = build(note=QUICK_NOTE, library=tmp_path / "library")
    typed_pause(meta)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", created=T0 - 3600))
    assert meta.step(T0 + 200)["errors"] == []
    assert pauses(meta) == [] and meta.program(P).status == "paused"           # first sight: indexed, not announced
    assert len(typed_events(meta)) == 1
    start = meta.changes().cursor
    for at, note in ((T0 + 405, QUICK_NOTE + pause_block()), (T0 + 410, QUICK_NOTE),
                     (T0 + 415, QUICK_NOTE + pause_block() + pause_block())):
        f["records"].roots[P]["note"] = note
        f["journal"].append(dict(ROOT_EDIT))
        assert meta.step(at)["errors"] == []
        assert pauses(meta, start) == []                                       # never a Workflowy-sourced pause.changed
        assert meta.program(P).status == "paused"                              # nor a Workflowy-sourced pause
    assert len(typed_events(meta)) == 1
    typed_unpause(meta)
    assert meta.program(P).status == "running" and meta.program(P).pause["ended"]["by"] == "unpause"
    assert len(typed_events(meta)) == 2
    shape = meta.program(P, shape=True).shape
    assert shape["shape_version"] == 1 and shape["lanes"] == []


def test_u03_a_pause_ends_by_a_later_seal_and_stays_ended_after_an_unseal():
    """§6.4 Seal, on the real Meta: a seal recorded in a later whole second than the typed pause ends it (sealed beats
    paused while it stands) and keeps ending it after an Unseal (the reopen line keeps its sealed_at); a seal recorded
    before the pause, or in its own second, ends nothing."""
    meta, f, _ = build(note=QUICK_NOTE)
    typed_pause(meta)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", created=T0 - 3600))
    assert meta.step(T0 + 200)["errors"] == []
    f["records"].seals[P] = line(at=PAUSED + 10)
    view = meta.program(P)
    assert view.status == "sealed" and view.pause["ended"] == {"by": "seal", "at": PAUSED + 10}
    f["records"].seals[P] = line(at=PAUSED + 10, state="reopened")            # Unseal: the seal still ended it
    view = meta.program(P)
    assert view.lifecycle["sealed"] is None and view.status == "running" and view.pause["ended"]["by"] == "seal"
    for at in (PAUSED - 600, PAUSED + 0.4):                                     # before the pause, or its own second
        f["records"].seals[P] = line(at=at, state="reopened")
        assert meta.program(P).status == "paused", at


def test_u03_a_resume_ends_a_pause_in_every_card_state_and_an_unread_card_keeps_the_last_resume():
    """§6.4 Resume, on the real Meta: the 📇 card's resumed_at in a later whole second ends the typed pause, whether or
    not the card holds a Result (oc.sh launch --resume stamps it in every card state: records' resumed_at); a card that
    cannot be read keeps the resume last read (named in why), never a pause read back in force from nothing."""
    meta, f, _ = build(note=QUICK_NOTE)
    typed_pause(meta)
    f["records"].cards[P] = {"purpose": {"text": "the trial"}, "owed": {"items": []}}       # no Result part
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", created=T0 - 3600))
    assert meta.step(T0 + 200)["errors"] == [] and meta.program(P).status == "paused"
    assert meta.program(P).records["card"] == {
        "state": None, "at": None, "text": "", "owed": [], "resumed_at": None,
        "seal_request": None, "purpose": {"text": "the trial", "at": None}, "progress": None}
    f["records"].cards[P] = {"purpose": {"text": "the trial"}, "owed": {"items": []}, "resumed_at": PAUSED + 30}
    f["journal"].append(dict(CARD_EDIT))                     # the card read again (a write under the root, a turn end)
    assert meta.step(T0 + 300)["errors"] == []
    view = meta.program(P)
    assert view.records["resumed_at"] == PAUSED + 30 and view.pause["ended"] == {"by": "resume", "at": PAUSED + 30}
    assert view.status == "running"
    f["records"].cards[P] = OSError("the Library is not mounted")
    f["journal"].append(dict(ROOT_EDIT))
    assert meta.step(T0 + 310)["errors"] == []
    view = meta.program(P)
    assert "its card could not be read (OSError" in view.records["why"][0] and view.records["resumed_at"] == PAUSED + 30
    assert view.pause["ended"]["by"] == "resume" and view.status == "running"


def test_u03_worked_at_reads_record_times_never_the_keepers_clock():
    """§5.2 worked_at (A1 of [ap:INI0Z6]), on the real Meta: (1) a landed leg indexed from its title whose socket
    receives an accepted write after the pause (a tag, a move to another parent, a child created under it) is re-read,
    its started_at and landed_at stamped with the pass's clock, and the pause stays in force; (4) a socket created under
    the root after the pause ends it by work at its node's created time, while one created in the pause's own second, or
    one whose created time the record does not give, does not."""
    children = [{"id": "sock-uuid", "name": socket_name("SOCK01", "build", 1, "done"), "created": T0}]
    meta, f, clock = build(note=QUICK_NOTE, children=children)
    typed_pause(meta)
    f["records"].sockets["[ap:SOCK01]"] = {"id": "sock-uuid", "name": children[0]["name"], "note": "## Result\nDone."}
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", created=T0 - 3600))
    assert meta.step(T0 + 200)["errors"] == []
    assert index.leg(meta.store, "[ap:SOCK01]")["landed_at"] is None and meta.program(P).status == "paused"
    for n, write in enumerate(({"kind": "tag", "outcome": "accepted", "target": "sock-uuid", "parent": None},
                               {"kind": "move", "outcome": "accepted", "target": "sock-uuid", "parent": "elsewhere"},
                               {"kind": "create", "outcome": "accepted", "target": "kid-uuid", "parent": "sock-uuid"})):
        f["journal"].append(write)
        assert meta.step(T0 + 300 + n)["errors"] == []
        leg = index.leg(meta.store, "[ap:SOCK01]")
        assert leg["landed_at"] is not None and leg["landed_at"] > PAUSED and leg["started_at"] > PAUSED, write
        view = meta.program(P)
        assert view.status == "paused" and view.pause["ended"] is None, write          # the pass's clock ends nothing
    f["records"].roots[P]["children"] = [*children,
                                         {"id": "s2", "name": socket_name("SOCK02", "build", 2), "created": PAUSED + 0.5},
                                         {"id": "s3", "name": socket_name("SOCK03", "build", 3)}]   # no created time
    f["journal"].append({"kind": "create", "outcome": "accepted", "target": "s3", "parent": "root-uuid"})
    assert meta.step(T0 + 400)["errors"] == []
    assert index.leg(meta.store, "[ap:SOCK03]")["dispatched_at"] is None               # never the pass's clock
    assert meta.program(P).status == "paused"
    f["records"].roots[P]["children"].append({"id": "s4", "name": socket_name("SOCK04", "build", 4),
                                              "created": PAUSED + 30})
    f["journal"].append({"kind": "create", "outcome": "accepted", "target": "s4", "parent": "root-uuid"})
    assert meta.step(T0 + 500)["errors"] == []
    view = meta.program(P)
    assert view.pause["ended"] == {"by": "work", "at": PAUSED + 30} and view.status == "running"


def test_u03_worked_at_counts_a_program_session_started_never_one_that_only_reads_the_program():
    """§5.2 worked_at (b), on the real Meta: (3) a boom or a Manager's fork or forklift naming the program (by its
    launch stamp, or by a title), started after the pause, leaves it in force, though each is a member; (2) a program
    with no root-level leg whose worker session (the program's own stamp) starts after the pause reads ended by work,
    at that session's created time; a Conductor launched or a Conductor's fork counts alike."""
    B1, F2 = "cc-66666666-0000-0000-0000-000000000006", "cc-77777777-0000-0000-0000-000000000007"
    meta, f, _ = build(note=QUICK_NOTE)
    typed_pause(meta)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", created=T0 - 3600, labels={"kind": "conductor"}))
    assert meta.step(T0 + 200)["errors"] == [] and meta.program(P).status == "paused"
    readers = [
        {"id": "ses_boom", "title": f"Boom answer · {P} what is it doing",
         "time": {"created": (PAUSED + 60) * 1000, "updated": (PAUSED + 60) * 1000},
         "metadata": {"program": P, "kind": "seat", "quick": True,
                      "stamp_v": 1, "row": "MGR_TOOL.boom", "launcher": "oc_view.answer"}},
        {"id": "ses_mfork", "title": "⚡ quick fork worker · a look at the trial",
         "time": {"created": (PAUSED + 70) * 1000, "updated": (PAUSED + 70) * 1000},
         "metadata": {"program": P, "kind": "fork", "quick": True, "fork_source": "manager",
                      "forked_from": "ses_manager00000000000001", "manager_session": "359"}}]
    for s in readers:
        f["opencode"].write(s)
    f["claude"].put(card(B1, program=None, title=f"{P} ▸ boom · what now", created=PAUSED + 80,
                         labels={"kind": "seat"}))                                      # names it by its title only
    f["claude"].put(card(F2, program=P, title="🚜 forklift · seeding", created=PAUSED + 90,
                         labels={"kind": "fork", "row": "FORKLIFT.seed_launch"}))
    assert meta.step(T0 + 300)["errors"] == []
    view = meta.program(P)
    assert {"ses_boom", "ses_mfork", F2} <= set(view.members) and B1 not in view.members  # title-only is not a member
    assert view.status == "paused" and view.pause["ended"] is None
    assert rules.worked_at([], [index.session(meta.store, s) for s in ("ses_boom", "ses_mfork", B1, F2)], P) is None
    f["claude"].put(card(W1, created=PAUSED + 120, labels={"kind": "seat", "row": "IMPL.primary"}))
    assert meta.step(T0 + 400)["errors"] == []
    view = meta.program(P)
    assert view.pause["ended"] == {"by": "work", "at": PAUSED + 120} and view.status == "running"
    worker = index.session(meta.store, W1)
    for kind, row in (("conductor", "CONDUCTOR"), ("fork", "CONDUCTOR.fork"), ("helper", "HELPER.seat")):
        assert rules.program_work({**worker, "kind": kind, "role": row,
                                   "facts": {**worker["facts"], "metadata": {**worker["facts"]["metadata"],
                                                                             "kind": kind}}}, P), kind
    assert not rules.program_work(worker, "[ap:OTHER1]") and not rules.program_work({**worker, "place": "INBOX"}, P)


def test_u03_the_fold_tolerates_pause_changed_without_changing_the_shape():
    """§5.2: fold.step accepts pause.changed and leaves the shape exactly as it was (its time included); a journal
    event or a diary line of the kind gives no fact, so the folded shape is the shape without it (MA draws paused
    intervals later, §4)."""
    import copy
    from engine.meta import fold
    shape = fold.empty()
    fold.step(shape, {"t": T0, "k": "program.opened", "program": P, "name": "Demo", "kind": "quick"})
    before = copy.deepcopy(shape)
    assert fold.step(shape, {"t": T0 + 50, "k": "pause.changed", "now": None, "before": {}}) is shape
    assert shape == before
    events = [{"id": 1, "kind": "leg.changed", "at": T0 + 1, "program": P, "subject": "[ap:SOCK01]",
               "status": "dispatched", "line": "build", "leg": 1},
              {"id": 2, "kind": "seat.started", "at": T0 + 2, "program": P, "session": W1, "subject": "SOCK01"}]
    paused = {"id": 3, "kind": "pause.changed", "at": T0 + 3, "program": P, "now": pause_record(), "before": None}
    assert fold.facts_of(paused) == [] and fold.facts_of({"t": T0 + 3, "k": "pause.changed"}) == []
    assert fold.fold([*events, paused], as_of=T0 + 9) == fold.fold(events, as_of=T0 + 9)


def test_u03_oc_meta_program_prints_the_paused_line(monkeypatch, capsys):
    """DoD 5: oc.sh meta program prints one ⏸ paused line for a paused program (Program Core's answer: since, by, via,
    underlying, why) and, once the pause has ended, what ended it; --json carries the pause."""
    import json
    import oc_meta
    meta, f, _ = build(note=QUICK_NOTE)
    typed_pause(meta, ref="[ap:VTBBAP]")
    f["records"].cards[P] = {"result": {"state": "halted", "at": T0, "text": "May I deploy?"}, "owed": {"items": []}}
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", created=T0 - 3600))
    assert meta.step(T0 + 200)["errors"] == []
    monkeypatch.setattr(oc_meta, "open_meta", lambda **kw: meta)
    assert oc_meta.main(["program", P]) in (0, 3)
    out = capsys.readouterr().out
    assert out.startswith(f"Program {P} · ") and " · quick · paused" in out.splitlines()[0]
    assert (f"  ⏸ paused since {oc_meta._at(PAUSED)} by Dan (via app:desktop) · underlying halted · why: coming back "
            "to it after the trial · ref [ap:VTBBAP]") in out
    assert oc_meta.main(["program", P, "--json"]) in (0, 3)
    said = json.loads(capsys.readouterr().out)
    assert said["status"] == "paused" and said["pause"]["underlying"] == "halted" and said["pause"]["since"] == PAUSED
    typed_unpause(meta, at=PAUSED + 60)                          # Dan's unpause on the typed record
    assert oc_meta.main(["program", P]) in (0, 3)
    out = capsys.readouterr().out
    assert f"  Pause: ended by unpause {oc_meta._at(PAUSED + 60)} (paused since {oc_meta._at(PAUSED)} by Dan (via " \
           "app:desktop))" in out and "⏸" not in out
    calm, g, _ = build()                                         # never paused: no pause line, no pause in the answer
    g["claude"].put(card(C1, title=f"{P}-001 · Demo", created=T0 - 3600))
    assert calm.step(T0 + 200)["errors"] == []
    assert calm.program(P).pause is None and "paus" not in oc_meta.show_program(calm.program(P)).lower()


def test_p22_meta_session_fresh_and_busy_now_parity_across_three_backends(monkeypatch, capsys):
    """P22 §8 & §10.2 #5: Meta.session(sid, fresh=True) reads via feed.phase without mutating SQLite,
    oc.sh meta session --fresh wires through, and Meta._busy_now refreshes agy- row['phase'], OpenCode
    shells() (failing closed to silent) + owned_watches, and Claude is_waiting + owned_watches."""
    import json
    import oc_meta
    from engine.meta import feeds as F
    from claude_headless.catalog import rules as cc_rules

    # Claude catalog rules.is_waiting & card_of['waiting']
    assert cc_rules.RULES_VERSION == 3
    rec_wake = {"execution_id": C1, "native_uuid": C1[3:], "owner": "host", "state": "ready",
                "native_session_state": "idle", "native_wake_pending": True, "last_input_uuid": "u1"}
    assert cc_rules.is_waiting(rec_wake) is True
    assert cc_rules.card_of(rec_wake)["waiting"] is True
    rec_idle = {**rec_wake, "native_wake_pending": False}
    assert cc_rules.is_waiting(rec_idle) is False and cc_rules.card_of(rec_idle)["waiting"] is False

    agy_id = "agy-11111111-2222-4333-8444-555555555555"
    mem_agy = F.MemoryAntigravity()
    mem_agy.put(agy_id, program=P, phase="gone", owner="gone", occupied=False,
                labels={"title": "Neon worker"}, created=T0, recency=T0)
    feeds = {
        "claude": MemoryClaude([card(C1, title=f"{P}-001 · Demo", busy=False, waiting=False)]),
        "opencode": MemoryOpenCode([{"id": "ses_oc1", "title": "OC", "time": {"created": T0 * 1000, "updated": T0 * 1000},
                                     "metadata": {"program": P, "kind": "seat"}}]),
        "antigravity": F.HostAntigravity(mem_agy),
        "journal": MemoryJournal(),
        "records": MemoryRecords(),
    }
    feeds["records"].roots[P] = {"name": f"{P} Demo #prog", "note": QUICK_NOTE, "id": "root-uuid",
                                 "registry": [{"number": 1, "execution": {"backend": "claude", "id": C1}}],
                                 "children": []}
    store = Store.memory()
    meta = Meta(store, None, feeds=feeds, clock=lambda: T0)
    assert meta.step(T0)["errors"] == []

    # SQLite index now holds stale phase="gone" for agy_id, idle for C1 and ses_oc1
    assert meta.session(agy_id).state.value == "ended"
    assert meta.session(C1).state.value == "idle"
    assert meta.session("ses_oc1").state.value == "idle"

    # Mutate live backend state WITHOUT stepping the index:
    mem_agy.put(agy_id, program=P, phase="waiting", owner="owned", own_turn="idle", fully_idle=False,
                occupied=True, delivery_attention=True, labels={"title": "Neon worker"}, created=T0, recency=T0 + 5)
    feeds["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=False, waiting=True))
    feeds["opencode"].running_shells = {"ses_oc1": [{"id": "sh_1", "status": "running"}]}

    # 1. Meta.session(sid, fresh=True) reads fresh phase via feed.phase without mutating SQLite
    before_sessions = store.read("SELECT * FROM meta_sessions ORDER BY id")
    before_events = store.events()
    assert meta.session(agy_id, fresh=True).state.value == "waiting"
    assert meta.session(C1, fresh=True).state.value == "waiting"
    assert meta.session("ses_oc1", fresh=True).state.value == "waiting"
    assert store.read("SELECT * FROM meta_sessions ORDER BY id") == before_sessions
    assert store.events() == before_events                                  # zero SQLite mutation

    # oc.sh meta session --fresh CLI passes fresh=True
    monkeypatch.setattr(oc_meta, "open_meta", lambda **kw: meta)
    assert oc_meta.main(["session", agy_id, "--fresh", "--json"]) == 0
    cli_doc = json.loads(capsys.readouterr().out)
    assert cli_doc["state"]["value"] == "waiting"

    # 2. Meta.sessions(..., fresh=True) -> _busy_now updates agy- row['phase'], OC shells(), Claude is_waiting
    batch = meta.sessions([agy_id, C1, "ses_oc1"], fresh=True)
    assert batch[agy_id].state.value == "waiting"            # stale row['phase'] == 'gone' did NOT override fresh card
    assert batch[C1].state.value == "waiting"                # Claude card waiting=True preserved
    assert batch["ses_oc1"].state.value == "waiting"         # OpenCode shells() picked up

    # 3. OpenCode shells() error fails closed to silent (UNKNOWN, never idle)
    def shells_down():
        raise ConnectionError("shell endpoint unreachable")
    feeds["opencode"].shells = shells_down
    failed = meta.sessions(["ses_oc1", C1], fresh=True)
    assert failed["ses_oc1"].state.value == "UNKNOWN" and is_silent(failed["ses_oc1"].coverage["opencode"])
    assert failed[C1].state.value == "waiting"


@pytest.fixture
def quick_worker_home(tmp_path, monkeypatch):
    """The managed quick-worker folder as a private fixture: an offline start reads its AGENTS.md, and Claude uses the
    folder as the session's cwd, so no test needs or writes the live composer folder."""
    import oc_seat
    quick = tmp_path / "quick-worker"
    quick.mkdir()
    (quick / "AGENTS.md").write_text("fixture quick-worker doctrine\n", encoding="utf-8")
    monkeypatch.setattr(oc_seat, "QUICK_DIR", str(quick))
    monkeypatch.setattr(oc_seat, "QUICK_RULES", str(quick / "AGENTS.md"))


def test_opencode_quick_start_row_reaches_program_core_and_blank_stays_none(tmp_path, monkeypatch, capsys,
                                                                             quick_worker_home):
    """OpenCode quick start stamps flat launch-stamp keys (oc_stamp / vocab.opencode); Program Core's _opencode_row
    and oc.sh meta session read that flat row, while a start without a row or declared role stays role None."""
    import json
    import oc_client
    import oc_meta
    import oc_seat
    from engine.meta import _opencode_row
    from test_oc_seat_first_input import OpenCodeWire, offline_starter

    monkeypatch.setenv("OC_FIRST_INPUT_DIR", str(tmp_path / "first-inputs"))
    offline_starter(monkeypatch)
    monkeypatch.setattr(oc_seat, "program_title_source", lambda socket: ("Plain task", "Just do the task.\n", ""))
    monkeypatch.setattr(oc_seat, "socket_name", lambda socket: "Plain task")
    wire = OpenCodeWire()
    monkeypatch.setattr(oc_client, "oc_raw", wire)

    sid_row = oc_seat.start_quick(agent="quick-sol61-xhigh", socket="[ap:SOCK01]", program=P, row="ANALYST.wallclock")
    sid_none = oc_seat.start_quick(agent="quick-sol61-xhigh", socket="[ap:SOCK02]", program=P)
    s_row = {**wire.sessions[sid_row], "time": {"created": T0 * 1000, "updated": T0 * 1000}}
    s_none = {**wire.sessions[sid_none], "time": {"created": (T0 + 1) * 1000, "updated": (T0 + 1) * 1000}}

    assert s_row["metadata"]["stamp_v"] == 1 and s_row["metadata"]["row"] == "ANALYST.wallclock"
    assert "stamp" not in s_row["metadata"]
    assert s_none["metadata"]["stamp_v"] == 1 and s_none["metadata"]["row"] is None

    assert _opencode_row(s_row, set())["role"] == "ANALYST.wallclock"
    assert _opencode_row(s_none, set())["role"] is None

    meta, f, _ = build()
    f["opencode"].write(s_row)
    f["opencode"].write(s_none)
    assert meta.step(T0 + 10)["errors"] == []
    assert meta.session(sid_row).role == "ANALYST.wallclock"
    assert meta.session(sid_none).role is None

    capsys.readouterr()
    monkeypatch.setattr(oc_meta, "open_meta", lambda **kw: meta)
    assert oc_meta.main(["session", sid_row, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["role"] == "ANALYST.wallclock"
    assert oc_meta.main(["session", sid_none, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["role"] is None


def test_opencode_dispatch_boom_and_dropped_nested_stamp_roles(tmp_path, monkeypatch):
    """_opencode_row reads flat launch-stamp row ahead of seat_role (dispatch row wins over worker/lead, row-less
    dispatch keeps seat_role, flat MGR_TOOL.boom keeps program_work False), and drops the dead nested metadata.stamp
    fallback."""
    import oc_client
    import oc_seat
    from engine.meta import _opencode_row
    from test_oc_seat_first_input import OpenCodeWire, offline_starter

    monkeypatch.setenv("OC_FIRST_INPUT_DIR", str(tmp_path / "first-inputs"))
    offline_starter(monkeypatch)
    monkeypatch.setattr(oc_seat, "validate_cast_runtime", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "program_title_source", lambda socket: ("Plain task", "Just do the task.\n", ""))
    monkeypatch.setattr(oc_seat, "socket_name", lambda socket: "Plain task")
    wire = OpenCodeWire()
    monkeypatch.setattr(oc_client, "oc_raw", wire)

    sid_disp_row = oc_seat.start_dispatch(agent="sol61-xhigh", socket="[ap:SOCK03]", program=P,
                                          row="SPEC_AUTHOR.write")
    sid_disp_lead = oc_seat.start_dispatch(agent="sol61-xhigh", socket="[ap:SOCK04]", program=P, lead=True)
    s_disp_row = {**wire.sessions[sid_disp_row], "time": {"created": T0 * 1000, "updated": T0 * 1000}}
    s_disp_lead = {**wire.sessions[sid_disp_lead], "time": {"created": (T0 + 1) * 1000, "updated": (T0 + 1) * 1000}}
    s_boom = {"id": "ses_boom_flat", "title": f"Boom answer · {P}",
              "time": {"created": (T0 + 2) * 1000, "updated": (T0 + 2) * 1000},
              "metadata": {"program": P, "kind": "seat", "quick": True,
                           "stamp_v": 1, "row": "MGR_TOOL.boom", "launcher": "oc_view.answer"}}
    s_nested = {"id": "ses_nested_only", "title": "Legacy nested only",
                "time": {"created": (T0 + 3) * 1000, "updated": (T0 + 3) * 1000},
                "metadata": {"program": P, "kind": "seat", "stamp": {"row": "ANALYST.wallclock"}}}

    assert s_disp_row["metadata"]["seat_role"] == "worker" and s_disp_row["metadata"]["row"] == "SPEC_AUTHOR.write"
    assert _opencode_row(s_disp_row, set())["role"] == "SPEC_AUTHOR.write"
    assert s_disp_lead["metadata"]["seat_role"] == "lead" and s_disp_lead["metadata"]["row"] is None
    assert _opencode_row(s_disp_lead, set())["role"] == "lead"
    assert _opencode_row(s_boom, set())["role"] == "MGR_TOOL.boom"
    assert _opencode_row(s_nested, set())["role"] is None

    meta, f, _ = build()
    for s in (s_disp_row, s_disp_lead, s_boom, s_nested):
        f["opencode"].write(s)
    assert meta.step(T0 + 10)["errors"] == []
    assert meta.session(sid_disp_row).role == "SPEC_AUTHOR.write"
    assert meta.session(sid_disp_lead).role == "lead"
    assert meta.session("ses_boom_flat").role == "MGR_TOOL.boom"
    assert meta.session("ses_nested_only").role is None
    assert not rules.program_work(index.session(meta.store, "ses_boom_flat"), P)


def test_claude_and_neon_quick_starts_keep_roles_unchanged(tmp_path, monkeypatch, quick_worker_home):
    """Claude and Neon (Antigravity) quick starts carry their flat launch-stamp row into Program Core unchanged, and
    stay role None when started without a row or declared socket role."""
    import claude_headless.antigravity as agy_mod
    from claude_headless.catalog import rules as cc_rules
    from engine.meta import _antigravity_row, _claude_row, feeds as F
    import oc_backend
    import oc_claude
    import oc_seat
    from test_oc_claude import FakeHost
    from test_oc_seat_agy import RecordingHost
    from test_oc_seat_first_input import offline_starter

    monkeypatch.setenv("OC_FIRST_INPUT_DIR", str(tmp_path / "first-inputs"))
    offline_starter(monkeypatch)
    monkeypatch.setattr(oc_seat, "program_title_source", lambda socket: ("Plain task", "Just do the task.\n", ""))
    monkeypatch.setattr(oc_seat, "socket_name", lambda socket: "Plain task")
    monkeypatch.setattr(oc_seat, "quiet_socket_read", lambda socket: ("Plain task", "Just do the task.\n", ""))

    # Claude quick starts
    fake_claude = FakeHost(tmp_path)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: fake_claude)
    cc_row = oc_seat.start_quick(agent="quick-opus55-high", socket="[ap:SOCK05]", program=P, row="ANALYST.wallclock")
    cc_none = oc_seat.start_quick(agent="quick-opus55-high", socket="[ap:SOCK06]", program=P)
    cc_card_row = cc_rules.card_of(fake_claude.records[cc_row])
    cc_card_none = cc_rules.card_of(fake_claude.records[cc_none])
    assert _claude_row(cc_card_row)["role"] == "ANALYST.wallclock"
    assert _claude_row(cc_card_none)["role"] is None

    # Neon (Antigravity) quick starts
    fake_agy = RecordingHost()
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: fake_agy)
    doctrine = tmp_path / "doctrine.md"
    doctrine.write_text("Complete doctrine fixture\n", encoding="utf-8")
    monkeypatch.setattr(agy_mod, "compose_quick_worker_prompt", lambda agent: {
        "text": "Complete doctrine fixture\n", "kind": "antigravity-quick-worker", "prompt_sha256": "1" * 64,
        "sources": [{"path": str(doctrine), "sha256": "2" * 64}], "warnings": [], "drift": [],
        "doctrine_source": str(doctrine)})
    agy_row = oc_seat.start_quick(agent="quick-neon-xhigh", socket="[ap:SOCK07]", program=P, row="IMPL.primary")
    agy_none = oc_seat.start_quick(agent="quick-neon-xhigh", socket="[ap:SOCK08]", program=P)

    def _agy_card(rec):
        return {**rec, "id": rec["execution_id"], "created": T0, "recency": T0, "busy": True, "archived": False}

    agy_card_row = _agy_card(fake_agy.rows[agy_row])
    agy_card_none = _agy_card(fake_agy.rows[agy_none])
    assert _antigravity_row(agy_card_row)["role"] == "IMPL.primary"
    assert _antigravity_row(agy_card_none)["role"] is None

    mem_agy = F.MemoryAntigravity()
    mem_agy.put(agy_row, **{k: v for k, v in agy_card_row.items() if k != "id"})
    mem_agy.put(agy_none, **{k: v for k, v in agy_card_none.items() if k != "id"})
    feeds = {
        "claude": MemoryClaude([cc_card_row, cc_card_none]),
        "opencode": MemoryOpenCode(),
        "antigravity": F.HostAntigravity(mem_agy),
        "journal": MemoryJournal(),
        "records": MemoryRecords(),
    }
    feeds["records"].roots[P] = {"name": f"{P} ⚡ QUICK · Demo program #prog", "note": QUICK_NOTE, "id": "root-uuid",
                                 "registry": [{"number": 1, "execution": {"backend": "claude", "id": C1}}],
                                 "children": []}
    meta = Meta(Store.memory(), None, feeds=feeds, clock=lambda: T0)
    assert meta.step(T0 + 10)["errors"] == []
    assert meta.session(cc_row).role == "ANALYST.wallclock"
    assert meta.session(cc_none).role is None
    assert meta.session(agy_row).role == "IMPL.primary"
    assert meta.session(agy_none).role is None
