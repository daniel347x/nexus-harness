"""Unit U06-L2 tests: unified engine address resolver (engine/seats/address.py), Meta explicit read modes
(index_only / fresh overlay / default cold adoption), and Switchboard._resolve / _wake / _deferred_wakes
including real os._exit(99) crash recovery and overlapping-drain wake_claim controls.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from engine.door import Door, Native
from engine.meta import Meta, index
from engine.meta.feeds import (
    HostAntigravity,
    MemoryAntigravity,
    MemoryClaude,
    MemoryHistory,
    MemoryJournal,
    MemoryOpenCode,
    MemoryRecords,
)
from engine.meta.views import coverage_entry
from engine.seats import Seats, address as addr_mod
from engine.store import Store
from engine.switchboard import Switchboard, actions, commitments, digest, return_actions

SCRIPTS = Path(__file__).resolve().parent
T0 = 1_900_000_000.0
PROG = "[ap:PROG01]"
PROG2 = "[ap:PROG02]"
SOCK = "[ap:SOCK01]"
A_ALLOC = "cc-0b902e77-1111-4000-8000-000000000127"
B_ALLOC = "cc-0b902e77-2222-4000-8000-000000000128"
COND1 = "cc-c0000000-0000-4000-8000-000000000001"
COND2 = "cc-c0000000-0000-4000-8000-000000000002"
WORK_A = "cc-a0000000-0000-4000-8000-00000000000a"
WORK_B = "agy-b0000000-0000-4000-8000-00000000000b"
WORK_C = "ses_workerC01"


class FakeAdapter:
    def __init__(self, backend="claude", state="delivered"):
        self.backend = backend
        self.state = state
        self.sent = []
        self.seen = {}

    def mint(self):
        return f"mid-{len(self.sent) + len(self.seen) + 1}"

    def send(self, session, message, *, message_id, stamp, when):
        self.sent.append((session, message, message_id))
        self.seen[message_id] = Native(self.state, "ok", message)
        return self.seen[message_id]

    def look(self, session, message_id):
        return self.seen.get(message_id)


def make_feeds(*, agy_feed=True):
    claude = MemoryClaude()
    opencode = MemoryOpenCode()
    agy_host = MemoryAntigravity(feed=agy_feed)
    agy = HostAntigravity(agy_host)
    journal = MemoryJournal()
    records = MemoryRecords()
    history = MemoryHistory()
    return {
        "claude": claude,
        "opencode": opencode,
        "antigravity": agy,
        "journal": journal,
        "records": records,
        "history": history,
    }, agy_host


def reg_row(number, sid, *, backend="claude", state="running"):
    return {"number": number, "execution": {"backend": backend, "id": sid}, "state": state}


def seed_registry_tenures(store, program, rows):
    """W4-A: the registry rows a case seeds are the tenure authority's rows."""
    from engine.seats import tenures as seated
    from fixtures.w1_fixtures import put_tenures
    seated.ensure(store)
    converted = [{"number": row.get("number"),
                  "session": (row.get("execution") or {}).get("id") or row.get("opencode_session_id"),
                  "state": row.get("state"),
                  "model": (row.get("execution") or {}).get("model"),
                  "variant": (row.get("execution") or {}).get("variant")} for row in rows]
    with store.write("seats") as tx:
        put_tenures(tx, program, converted)


@pytest.fixture(autouse=True)
def _registry_rows_are_the_authority(monkeypatch):
    """W4-A retired the registry reader: a case's records registry rows ARE the tenure authority's rows here.

    The Meta projection reads ``seats_tenures``; these cases describe a pre-cutover program by its records feed, so
    the store's own rows win and the feed's registry stands in only where the case seeded no tenure."""
    real = Meta._read_seats_tenures

    def read(self, *, scope=None, session=None, role=None):
        rows = real(self, scope=scope, session=session, role=role)
        if rows:
            return rows
        out = []
        records = (getattr(self, "feeds", None) or {}).get("records")
        for handle, root in (getattr(records, "roots", {}) or {}).items():
            if not isinstance(root, dict):
                continue
            for row in root.get("registry") or []:
                execution = row.get("execution") if isinstance(row.get("execution"), dict) else {}
                sid = execution.get("id") or row.get("opencode_session_id")
                if not row.get("number") or not sid:
                    continue
                if scope is not None and f"program:{handle}" != scope:
                    continue
                if session is not None and sid != session:
                    continue
                state = "open" if row.get("state") not in ("stopped", "ended") else "ended"
                out.append({"scope": f"program:{handle}", "role": "conductor", "number": row.get("number"),
                            "sub_ordinal": row.get("sub_ordinal") or "", "session": sid,
                            "backend": execution.get("backend") or rules.backend_of(sid), "state": state,
                            "tenure_state": state, "ending": None if state == "open" else "unknown_backfill",
                            "title": f"Conductor -{row.get('number'):03d}", "page": None, "dock_ap": None,
                            "record_dock_uuid": None, "source": "backfill", "version": 1,
                            "report_ap": row.get("report"), "briefs": row.get("briefs") or [],
                            "authority": row.get("authority"), "entry_action": row.get("entry_action"),
                            "human_present": row.get("human_present"), "model": execution.get("model"),
                            "variant": execution.get("variant")})
        return [row for row in out if role is None or row["role"] == role]

    monkeypatch.setattr(Meta, "_read_seats_tenures", read)


def claude_card(sid, *, program=None, socket=None, created=100.0, archived=False, busy=False, role="worker", kind=None):
    labels = {"title": f"seat {sid}"}
    if kind:
        labels["kind"] = kind
    return {
        "id": sid,
        "role": role,
        "program": program,
        "socket": socket,
        "agent": "conductor" if role == "conductor" else "quick-haiku55-high",
        "model": "claude-opus",
        "effort": "high",
        "created": created,
        "recency": created,
        "archived": archived,
        "busy": busy,
        "owner": "host" if not archived else "gone",
        "state": "ready" if not archived else "exited",
        "native_session_state": "running" if busy else "idle",
        "labels": labels,
    }


def make_env(*, store=None, agy_feed=True):
    store = store or Store.memory()
    feeds, agy_host = make_feeds(agy_feed=agy_feed)
    door = Door(store, {"claude": FakeAdapter("claude"), "antigravity": FakeAdapter("antigravity"),
                        "opencode": FakeAdapter("opencode")})
    seats = Seats(store, door=door)
    meta = Meta(store, seats, feeds=feeds, clock=lambda: T0)
    return store, seats, meta, feeds, agy_host


# ------------------------------------------------------------------ 1. ResolveStatus + standing roles (Case 1)

def test_resolve_status_default_unresolved_without_meta_and_session_prefix_standing():
    store, seats, _, _, _ = make_env()
    seats.hand_over("allocator", to=A_ALLOC, page="[ap:ALLOC1]", now=1_000, tell=False)
    seats.hand_over("allocator", to=B_ALLOC, page="[ap:ALLOC2]", now=19_080, tell=False)

    # Without meta, non-standing targets MUST return UNRESOLVED, session=None (NEVER LIVE).
    for raw in ("[ap:PROG01]", "program:[ap:PROG01]", "socket:[ap:SOCK01]", f"session:{WORK_A}", WORK_A):
        res = seats.resolve(raw)
        assert res.status == addr_mod.ResolveStatus.UNRESOLVED
        assert res.session is None

    # Standing role: bare id and session:<id> take the EXACT same Step 3 path with visible .redirect (Case 1).
    bare = seats.resolve(A_ALLOC)
    prefixed = seats.resolve(f"session:{A_ALLOC}")
    for res in (bare, prefixed):
        assert res.kind == "role"
        assert res.role == "allocator"
        assert res.status == addr_mod.ResolveStatus.LIVE
        assert res.session == B_ALLOC
        assert res.canonical == "role:allocator"
        assert res.redirect and "Allocator-001" in res.redirect and "Allocator-002" in res.redirect

    # Unheld role -> UNHELD, session=None.
    unheld = seats.resolve("role:inbox")
    assert unheld.status == addr_mod.ResolveStatus.UNHELD
    assert unheld.session is None
    assert unheld.canonical == "role:inbox"


# ------------------------------------------------------------------ 2. Step 5: socket partial coverage & ended-B non-revival

def test_step5_partial_coverage_returns_unknown_never_routes_to_older_live_worker():
    store, seats, meta, feeds, agy_host = make_env()
    feeds["claude"].put(claude_card(WORK_A, program=PROG, socket=SOCK, created=100.0))
    feeds["records"].roots[SOCK] = {"name": "worker socket", "note": "session_role: IMPLEMENTER", "id": "u-sock"}
    agy_host.down = True   # Antigravity backend silent while Claude holds live WORK_A

    res = seats.resolve(f"socket:{SOCK}", meta=meta, fresh=True)
    assert res.status == addr_mod.ResolveStatus.UNKNOWN
    assert res.session is None
    assert "antigravity" in res.reason.lower()


def test_step5_ended_newer_b_missing_from_fresh_select_never_revives_older_a():
    store, seats, meta, feeds, agy_host = make_env()
    # Program has live Conductor COND1.
    feeds["records"].roots[PROG] = {
        "name": "Prog",
        "note": "",
        "id": "u-prog",
        "registry": [reg_row(1, COND1)],
    }
    feeds["claude"].put(claude_card(COND1, program=PROG, role="conductor", kind="conductor", created=50.0))
    # Socket initially has older live Claude worker A (created=100) and newer Neon worker B (created=200).
    feeds["claude"].put(claude_card(WORK_A, program=PROG, socket=SOCK, created=100.0))
    agy_host.put(WORK_B, program=PROG, socket=SOCK, created=200.0, owner="owned", occupied=True, phase="done",
                 busy=False, labels={"title": "B", "program": PROG, "socket": SOCK})
    meta.step(T0)

    # Now B is pruned/removed from Antigravity host while A is still live on Claude!
    del agy_host.cards[WORK_B]
    res = seats.resolve(f"socket:{SOCK}", meta=meta, fresh=True)
    # B (newest, created=200) must be marked gone from the index overlay -> fallback to COND1, NEVER revive A!
    assert res.status == addr_mod.ResolveStatus.LIVE
    assert res.session == COND1
    assert res.canonical == f"program:{PROG}"
    assert res.redirect and SOCK in res.redirect and "-001" in res.redirect


def test_step5_both_live_picks_newest_and_raw_id_of_a_redirects_to_b_and_conflict():
    store, seats, meta, feeds, agy_host = make_env()
    feeds["claude"].put(claude_card(WORK_A, program=PROG, socket=SOCK, created=100.0))
    agy_host.put(WORK_B, program=PROG, socket=SOCK, created=200.0, owner="owned", occupied=True, phase="done",
                 busy=False, labels={"title": "B", "program": PROG, "socket": SOCK})
    meta.step(T0)

    res_sock = seats.resolve(f"socket:{SOCK}", meta=meta, fresh=True)
    assert res_sock.status == addr_mod.ResolveStatus.LIVE
    assert res_sock.session == WORK_B
    assert res_sock.canonical == f"socket:{SOCK}"
    assert res_sock.redirect is None

    # Raw session ID of older worker A delegates to Step 5 and redirects visibly to newer live worker B!
    res_a = seats.resolve(WORK_A, meta=meta, fresh=True)
    assert res_a.status == addr_mod.ResolveStatus.LIVE
    assert res_a.session == WORK_B
    assert res_a.canonical == f"socket:{SOCK}"
    assert res_a.redirect and WORK_B in res_a.redirect

    # Conflicting programs on one socket -> CONFLICT (session=None).
    feeds["claude"].put(claude_card(WORK_A, program=PROG2, socket=SOCK, created=100.0))
    res_conflict = seats.resolve(f"socket:{SOCK}", meta=meta, fresh=True)
    assert res_conflict.status == addr_mod.ResolveStatus.CONFLICT
    assert res_conflict.session is None


# ------------------------------------------------------------------ 3. Step 6 & Step 7: unreadable registry, Conductor canonicalization

def test_step6_unreadable_program_registry_returns_unknown_never_passthrough():
    store, seats, meta, feeds, _ = make_env()
    feeds["claude"].put(claude_card(COND1, program=PROG, role="worker", created=100.0))
    feeds["records"].roots[PROG] = {
        "name": "Prog",
        "note": "",
        "id": "u-prog",
        "registry": [reg_row(1, COND1)],
    }
    meta.step(T0)

    # Make Workflowy fail on fresh read -> Step 6 MUST return UNKNOWN, NEVER fall through to LIVE COND1!
    def boom(*a, **k):
        raise RuntimeError("workflowy unreachable")

    feeds["records"].root = boom
    res = seats.resolve(f"session:{COND1}", meta=meta, fresh=True)
    assert res.status == addr_mod.ResolveStatus.UNKNOWN
    assert res.session is None


def test_step6_conductor_canonicalizes_to_program_and_retired_redirects_and_sealed_refuses():
    store, seats, meta, feeds, _ = make_env()
    feeds["records"].roots[PROG] = {
        "name": "Prog",
        "note": "",
        "id": "u-prog",
        "registry": [
            reg_row(1, COND1, state="stopped"),
            reg_row(2, COND2, state="running"),
        ],
    }
    feeds["claude"].put(claude_card(COND1, program=PROG, role="conductor", kind="conductor", created=100.0))
    feeds["claude"].put(claude_card(COND2, program=PROG, role="conductor", kind="conductor", created=200.0))
    meta.step(T0)

    # Current Conductor raw sid -> canonicalizes to program:[ap:PROG01], NEVER session:<id>!
    cur = seats.resolve(COND2, meta=meta, fresh=True)
    assert cur.status == addr_mod.ResolveStatus.LIVE
    assert cur.kind == "program"
    assert cur.session == COND2
    assert cur.canonical == f"program:{PROG}"
    assert cur.redirect is None

    # Retired Conductor raw sid -> redirects visibly to COND2!
    old = seats.resolve(f"session:{COND1}", meta=meta, fresh=True)
    assert old.status == addr_mod.ResolveStatus.LIVE
    assert old.kind == "program"
    assert old.session == COND2
    assert old.canonical == f"program:{PROG}"
    assert old.redirect and COND2 in old.redirect

    # Forgotten/pruned session with fallback_program -> falls back to current Conductor COND2!
    pruned = seats.resolve("session:cc-dead0000-0000-4000-8000-000000000099", meta=meta, fresh=True,
                           fallback_program=PROG)
    assert pruned.status == addr_mod.ResolveStatus.LIVE
    assert pruned.session == COND2
    assert pruned.canonical == f"program:{PROG}"
    assert pruned.redirect

    # Sealed program -> SEALED, session=None.
    feeds["records"].seals[PROG] = {"outcome": "completed", "seal": "[ap:SEAL01]", "sealed_at": T0 * 1000}
    sealed = seats.resolve(f"program:{PROG}", meta=meta, fresh=True)
    assert sealed.status == addr_mod.ResolveStatus.SEALED
    assert sealed.session is None


def test_step7_bare_ap_distinguishes_program_and_socket():
    store, seats, meta, feeds, _ = make_env()
    feeds["records"].roots[PROG] = {
        "name": "Prog",
        "note": "",
        "id": "u-prog",
        "registry": [reg_row(1, COND1)],
    }
    feeds["records"].roots[SOCK] = {"name": "Worker socket", "note": "session_role: IMPLEMENTER", "id": "u-sock"}
    feeds["claude"].put(claude_card(COND1, program=PROG, role="conductor", kind="conductor", created=50.0))
    feeds["claude"].put(claude_card(WORK_A, program=PROG, socket=SOCK, created=100.0))
    meta.step(T0)

    r_prog = seats.resolve(PROG, meta=meta, fresh=True)
    assert (r_prog.status, r_prog.kind, r_prog.session, r_prog.canonical) == (
        addr_mod.ResolveStatus.LIVE, "program", COND1, f"program:{PROG}"
    )

    r_sock = seats.resolve(SOCK, meta=meta, fresh=True)
    assert (r_sock.status, r_sock.kind, r_sock.session, r_sock.canonical) == (
        addr_mod.ResolveStatus.LIVE, "socket", WORK_A, f"socket:{SOCK}"
    )


# ------------------------------------------------------------------ 4. Meta index_only=True zero-I/O & cold default

def test_meta_index_only_does_zero_feed_io_and_default_cold_adopts_unindexed():
    store, seats, meta, feeds, _ = make_env()
    feeds["records"].roots[PROG] = {
        "name": "Prog",
        "note": "",
        "id": "u-prog",
        "registry": [reg_row(1, COND1)],
    }
    feeds["claude"].put(claude_card(COND1, program=PROG, role="conductor", kind="conductor", created=50.0))
    feeds["claude"].put(claude_card(WORK_A, program=PROG, socket=SOCK, created=100.0))
    meta.step(T0)
    # W4-A: the tenure authority answers an index-only read; the spy feeds below can supply no registry rows.
    seed_registry_tenures(store, PROG, [reg_row(1, COND1)])

    # Every external feed fails; the local seal ledger remains allowed by the index-only contract.
    class SpyFeed:
        def __init__(self, name):
            self.name = name

        def __getattr__(self, attr):
            if self.name == "records" and attr == "seal":
                return lambda handle: None
            raise AssertionError(f"index_only=True touched feed {self.name}.{attr}")

    spy_meta = Meta(
        store,
        seats,
        feeds={k: SpyFeed(k) for k in ("claude", "opencode", "antigravity", "journal", "records", "history")},
        clock=lambda: T0,
    )

    # Mutual exclusion check.
    with pytest.raises(ValueError):
        spy_meta.program(PROG, fresh=True, index_only=True)
    with pytest.raises(ValueError):
        spy_meta.socket(SOCK, fresh=True, index_only=True)
    with pytest.raises(ValueError):
        spy_meta.session(COND1, fresh=True, index_only=True)

    # Indexed hits succeed with zero feed I/O.
    assert seats.resolve(f"program:{PROG}", meta=spy_meta, index_only=True).session == COND1
    assert seats.resolve(f"socket:{SOCK}", meta=spy_meta, index_only=True).session == WORK_A
    assert seats.resolve(f"session:{COND1}", meta=spy_meta, index_only=True).session == COND1

    # Unindexed misses return UNKNOWN with zero feed I/O.
    assert seats.resolve("program:[ap:UNSEEN]", meta=spy_meta, index_only=True).status == addr_mod.ResolveStatus.UNKNOWN
    assert seats.resolve("socket:[ap:UNSEEN]", meta=spy_meta, index_only=True).status == addr_mod.ResolveStatus.UNKNOWN
    assert seats.resolve("session:cc-0e0e0e0e-0000-4000-8000-000000000001", meta=spy_meta,
                         index_only=True).status == addr_mod.ResolveStatus.UNKNOWN

    # Default fresh=False, index_only=False still cold-reads an unindexed live native session (for actions._sessions_on).
    NEW_SOCK = "[ap:NEWSK1]"
    NEW_SID = "cc-0f0f0f0f-0000-4000-8000-000000000099"
    feeds["claude"].put(claude_card(NEW_SID, program=PROG, socket=NEW_SOCK, created=300.0))
    cold_sv = meta.socket(NEW_SOCK)
    assert [s.id for s in cold_sv.sessions] == [NEW_SID]


def test_w1_resolved_holder_fields_are_additive_defaults():
    resolved = addr_mod.Resolved("literal", "session")
    assert resolved.holder_state is resolved.holder_phase is resolved.holder_state_at is None
    assert resolved.holder_state_source is resolved.end_reason is None
    assert resolved.status == addr_mod.ResolveStatus.UNRESOLVED


def wo1_sealed_env(monkeypatch, *, state, outcome):
    """An indexed last Conductor and the production local seal adapter; every external read is a failing spy."""
    import oc_seal_ledger
    from engine.meta.feeds import WorkflowyRecords
    from fixtures.w1_fixtures import make_card1, make_meta_store
    c = make_card1(COND1, program=PROG, role="conductor", lifetime_class="conductor",
                   owner_gone=state == "closed")
    store = make_meta_store(sessions=[c], programs=[
        {"handle": PROG, "name": "Sealed program", "kind": "full", "records": {"seal": "[ap:SEAL01]"}}],
        tenures=[{"program": PROG, "number": 1, "session": COND1}], now=T0, heartbeat_at=T0)
    assert index.session(store, COND1)["state"] == state
    seals = {"PROG01": {"outcome": outcome, "seal": "[ap:SEAL01]", "sealed_at": T0 * 1000}}
    monkeypatch.setattr(oc_seal_ledger, "latest", lambda: seals)
    monkeypatch.setattr(oc_seal_ledger, "get", lambda core, *, store=None: seals.get(core))

    external = []

    class NoExternalIO:
        def __init__(self, name):
            self.name = name

        def __getattr__(self, method):
            external.append(f"{self.name}.{method}")
            raise AssertionError(f"unexpected external read: {self.name}.{method}")

    records = NoExternalIO("records")
    records.seal = WorkflowyRecords().seal
    feeds = {name: NoExternalIO(name) for name in (
        "claude", "opencode", "antigravity", "journal", "history")}
    seats = Seats(store)
    meta = Meta(store, seats, feeds={**feeds, "records": records}, clock=lambda: T0)
    return store, seats, meta, seals, external


@pytest.mark.parametrize("state", ["open", "closed"])
@pytest.mark.parametrize("outcome", ["completed", "stopped"])
def test_wo1_index_only_resolver_keeps_sealed_and_observes_local_reopen(monkeypatch, state, outcome):
    store, seats, meta, seals, external = wo1_sealed_env(monkeypatch, state=state, outcome=outcome)
    sealed = seats.resolve(f"program:{PROG}", meta=meta, index_only=True)
    assert sealed.status == addr_mod.ResolveStatus.SEALED and sealed.session is None
    seals["PROG01"]["state"] = "reopened"
    reopened = seats.resolve(f"program:{PROG}", meta=meta, index_only=True)
    assert reopened.status == addr_mod.ResolveStatus.LIVE and reopened.session == COND1
    assert reopened.holder_state == state
    assert index.session(store, COND1)["state"] == state
    assert external == []


@pytest.mark.parametrize("phase,forgotten,want", [("starting", False, "starting"),
                                                ("running", False, "open"), ("done", False, "closed"),
                                                ("attention", False, "closed"), ("done", True, "ended")])
def test_w1_program_and_session_resolution_carry_newest_holder_evidence(phase, forgotten, want):
    from fixtures.w1_fixtures import make_card1, make_meta_store
    sid = WORK_B
    c = make_card1(sid, phase=phase, owner_gone=phase in ("done", "attention"), forgotten=forgotten,
                   lifetime_class="conductor", role="conductor", program=PROG)
    old = make_card1(COND1, phase="running", lifetime_class="conductor", program=PROG)
    store = make_meta_store(sessions=[old, c], programs=[{"handle": PROG, "name": "Demo", "kind": "full"}],
                           tenures=[{"program": PROG, "number": 1, "session": COND1},
                                    {"program": PROG, "number": 3, "session": sid}])
    seats, meta = Seats(store), Meta(store, feeds={})
    for target in (f"program:{PROG}", sid, f"session:{COND1}"):
        res = seats.resolve(target, meta=meta, index_only=True)
        assert res.holder_state == want
        assert res.holder_phase == ("gone" if forgotten else phase)
        assert res.holder_state_at is not None and res.holder_state_source["card_version"] == 1
        assert res.session == (None if forgotten else sid)
        assert res.status == (addr_mod.ResolveStatus.NOT_LIVE if forgotten else addr_mod.ResolveStatus.LIVE)
        assert res.end_reason == ("forgotten" if forgotten else None)


@pytest.mark.parametrize("fault", ["silent", "missing_card", "unknown_card"])
def test_w1_unknown_resolver_has_no_holder_lifecycle(fault):
    from fixtures.w1_fixtures import make_card1, make_meta_store
    session = {"id": WORK_B, "program": PROG} if fault == "missing_card" else make_card1(
        WORK_B, phase="unknown" if fault == "unknown_card" else "running", program=PROG)
    store = make_meta_store(sessions=[session], programs=[{"handle": PROG, "name": "Demo"}],
                           tenures=[{"program": PROG, "number": 3, "session": WORK_B}],
                           silent_feeds=["antigravity"] if fault == "silent" else [])
    result = Seats(store).resolve(f"program:{PROG}", meta=Meta(store, feeds={}), index_only=True)
    assert result.status == addr_mod.ResolveStatus.UNKNOWN and result.session is None
    assert result.holder_state is None and result.holder_phase is None


def test_w1_closed_socket_and_standalone_resolution_use_lifecycle_not_legacy_reading():
    from fixtures.w1_fixtures import make_card1, make_meta_store
    store = make_meta_store(sessions=[make_card1(WORK_B, owner_gone=True, socket=SOCK),
                                      make_card1(COND1, owner_gone=True)])
    meta, seats = Meta(store, feeds={}), Seats(store)
    for target in (f"socket:{SOCK}", f"session:{WORK_B}", f"session:{COND1}"):
        res = seats.resolve(target, meta=meta, index_only=True)
        assert res.status == addr_mod.ResolveStatus.LIVE and res.holder_state == "closed"
        assert res.holder_phase == "done"


def test_w1_quiet_v5_backfill_resolves_closed_conductor_without_backend_io():
    from fixtures.w1_fixtures import make_card1
    store, seats, meta, feeds, _ = make_env()
    store.schema(index.SCHEMA_NAME, index.SCHEMA[:5])
    card1 = make_card1(COND1, owner_gone=True, lifetime_class="conductor", program=PROG)
    with store.write("meta") as tx:
        tx.execute("INSERT INTO meta_sessions(id,backend,program,phase_at,updated_at,facts) VALUES (?,?,?,?,?,?)",
                   (COND1, "claude", PROG, T0 - 10, T0 - 5, index.dump({"card1": card1})))
        index.put_program(tx, {"handle": PROG, "name": "Quiet program", "kind": "full"})
    seed_registry_tenures(store, PROG, [reg_row(3, COND1)])   # the authority's schema is admitted here, not assumed
    assert meta.step(T0)["errors"] == []
    assert index.session(store, COND1)["state_source"]["stale"] is True
    class NoFeed:
        def __getattr__(self, name):
            raise AssertionError(f"index-only read touched {name}")
    meta._feeds = {k: NoFeed() for k in feeds}
    meta._feeds["records"].seal = feeds["records"].seal  # The local ledger is part of an index-only read.
    result = seats.resolve(f"program:{PROG}", meta=meta, index_only=True)
    assert result.status == addr_mod.ResolveStatus.LIVE and result.session == COND1
    assert result.holder_state == "closed" and result.holder_state_at == T0 - 10


def test_w1_fresh_program_resolution_carries_current_lifecycle():
    store, seats, meta, feeds, host = make_env()
    feeds["records"].roots[PROG] = {"name": "Demo", "note": "",
                                   "registry": [reg_row(3, WORK_B, backend="antigravity")]}
    host.put(WORK_B, program=PROG, role="conductor", phase="running", owner="owned", occupied=True,
             labels={"kind": "conductor", "program": PROG})
    result = seats.resolve(f"program:{PROG}", meta=meta, fresh=True)
    assert result.status == addr_mod.ResolveStatus.LIVE and result.session == WORK_B
    assert result.holder_state == "open" and result.holder_phase == "running"
    assert result.holder_state_source["card_version"] is not None
    assert index.session(store, WORK_B) is None


def test_w1_history_pruned_unindexed_conductor_is_ended_and_trimmed():
    store, seats, meta, feeds, _ = make_env()
    feeds["records"].roots[PROG] = {"name": "Demo", "note": "", "registry": [reg_row(3, COND2)]}
    feeds["history"].rows[PROG] = [{"id": COND2, "backend": "claude", "kind": "conductor",
                                   "created": T0 - 50, "pruned_at": T0 * 1000}]
    result = seats.resolve(f"program:{PROG}", meta=meta)
    assert result.status == addr_mod.ResolveStatus.NOT_LIVE and result.session is None
    assert result.holder_state == "ended" and result.end_reason == "trimmed"
    assert result.holder_phase == "gone" and result.holder_state_source is not None
    assert index.session(store, COND2) is None


def k1_neon_env(monkeypatch, *, kind, owner_gone):
    """The real Neon writer behind the existing stored-feed adapter, with older live holders as controls."""
    from claude_headless.card_writer import neon_card
    from session_card import decider
    from test_agy_feed import execution, delivery
    store, seats, meta, feeds, host = make_env()

    def stored_row(raw):
        return {**raw, "card1": neon_card(raw, source={}, delivery=delivery()),
                "card_version": raw["version"], "card_pending": False}

    monkeypatch.setattr(host, "_row", stored_row)
    feeds["records"].roots[PROG] = {
        "name": "K1 program", "note": "", "id": "k1-program",
        "registry": [reg_row(1, COND1), reg_row(3, WORK_B, backend="antigravity")]}
    seed_registry_tenures(store, PROG, [reg_row(1, COND1), reg_row(3, WORK_B, backend="antigravity")])
    feeds["records"].roots[SOCK] = {"name": "K1 socket", "note": "session_role: IMPLEMENTER", "id": "k1-socket"}
    feeds["claude"].put(claude_card(COND1, program=PROG, role="conductor", kind="conductor", created=50.0))
    feeds["claude"].put(claude_card(WORK_A, program=PROG, socket=SOCK, created=100.0))
    latch = {"decider": decider(kind, "operator request", attested=True),
             "generation": 1, "mode": "forced", "at": T0 - 1}
    witness = {"pid": 424242, "start_ticks": 12345, "boot_id": "fixture boot"}
    record = execution(
        execution_id=WORK_B, program=PROG, socket=SOCK, role="conductor", created=200.0,
        labels={"program": PROG, "socket": SOCK, "kind": "conductor", "lifetime_class": "conductor"},
        phase="done", owner="gone" if owner_gone else "owned", occupied=False,
        own_turn="idle", unconsumed_inputs=[], account={"identity": "fixture identity", "label": "neon:fixture"},
        operator_force_closed=latch, close={"state": "none", "decider": decider("manager" if kind == "dan" else "dan")},
        process_witness=witness, run_dir="/fixture/generation-1",
        owner_evidence={"process_witness": witness, "generation": 1, "run_dir": "/fixture/generation-1",
                        "process_checked": True, "process_absent": True, "lock_held": False})
    host.put(WORK_B, **{k: v for k, v in record.items() if k != "execution_id"})
    return store, seats, meta, feeds, host, latch


@pytest.mark.parametrize("kind", ["dan", "manager"])
@pytest.mark.parametrize("owner_gone", [False, True])
def test_k1_force_closed_resolver_and_explicit_reopen_never_revive_predecessors(monkeypatch, kind, owner_gone):
    from claude_headless.card_writer import neon_card
    from session_card import may_send
    store, seats, meta, feeds, host, latch = k1_neon_env(monkeypatch, kind=kind, owner_gone=owner_gone)
    assert meta.step(T0)["errors"] == []
    assert meta.holder_live(WORK_B) is False
    for mode in ({"index_only": True}, {"fresh": True}):
        for target in (f"program:{PROG}", f"session:{COND1}", f"socket:{SOCK}", WORK_B):
            result = seats.resolve(target, meta=meta, **mode)
            assert result.status == addr_mod.ResolveStatus.NOT_LIVE
            assert result.session is None and result.holder_state == "ended"
            assert result.end_reason == "force_closed"
    # The same transition the explicit host reopen performs: archive then pop the latch and reset close.
    raw = host.cards[WORK_B]
    history = [{"generation": 1, "operator_force_closed": raw.pop("operator_force_closed")}]
    host.put(WORK_B, close=None, generation_history=history)
    reopened = neon_card(host.cards[WORK_B], source={})
    assert "operator_force_closed" not in reopened and history[-1]["operator_force_closed"] == latch
    assert may_send(reopened) == {"ok": True, "code": None, "resume": owner_gone}
    assert meta.step(T0 + 1)["errors"] == []
    assert meta.holder_live(WORK_B) is True
    for mode in ({"index_only": True}, {"fresh": True}):
        for target in (f"program:{PROG}", f"socket:{SOCK}"):
            result = seats.resolve(target, meta=meta, **mode)
            assert result.status == addr_mod.ResolveStatus.LIVE and result.session == WORK_B
            assert result.holder_state == ("closed" if owner_gone else "open")
            assert result.end_reason is None
    view = meta.session(WORK_B, index_only=True)
    assert view.ended_at is view.end_reason is None
    assert view.decider == ({"kind": "unknown", "ref": None, "attested": False} if owner_gone else None)


# ------------------------------------------------------------------ 5. Switchboard._resolve, _wake, _deferred_wakes + real os._exit(99)

def test_switchboard_resolve_unreadable_never_passes_through_and_wake_defers():
    store, seats, meta, feeds, _ = make_env()
    sb = Switchboard(store, seats, meta, world={"note": lambda h: "", "restarts": lambda: []})

    # Unindexed session under index_only=True -> ResolveStatus.UNKNOWN, NEVER raw sid!
    res = sb._resolve(f"session:{WORK_A}")
    assert res != WORK_A   # pre-fix Switchboard._resolve passed raw WORK_A straight through!
    assert res.status == addr_mod.ResolveStatus.UNKNOWN
    assert res.session is None

    # _wake on UNKNOWN writes state='deferred' with immutable evidence["wake"], ZERO engine_once, ZERO digest taken.
    digest.add(store, PROG, "queued digest line", now=T0)
    got = sb._wake(f"conductor:{PROG}", "Wake text for deferred delivery.", event=101, program=PROG, rule="r1", now=T0)
    assert got["state"] == "deferred"
    assert got["evidence"]["wake"] == {"text": "Wake text for deferred delivery.", "prepared": None}
    with store.once(got["key"]) as act:
        assert act.intent is None and act.outcome is None
    assert len(digest.queued(store, PROG)) == 1   # digest untouched!
    assert not any(e["kind"] == "action.done" and e.get("state") == "failed" for e in store.events())

    # Now index the program & live Conductor, advance step with ZERO new events -> _deferred_wakes delivers once!
    feeds["records"].roots[PROG] = {
        "name": "Prog",
        "note": "",
        "id": "u-prog",
        "registry": [reg_row(1, COND1)],
    }
    feeds["claude"].put(claude_card(COND1, program=PROG, role="conductor", kind="conductor", created=50.0))
    meta.step(T0 + 5)

    rep = sb.step(T0 + 5)
    row = actions._view(store.read("SELECT * FROM sb_actions WHERE key=?", (got["key"],))[0])
    assert row["state"] == "done"
    assert len(seats.door._adapters["claude"].sent) == 1
    assert "Wake text for deferred delivery." in seats.door._adapters["claude"].sent[0][1]
    assert "queued digest line" in seats.door._adapters["claude"].sent[0][1]
    assert len(digest.queued(store, PROG)) == 0   # digest taken on delivery!
    assert any("deferred wake" in line for line in rep["did"])


def test_overlapping_drain_live_wake_claim_yields_across_io():
    store, seats, meta, feeds, _ = make_env()
    feeds["records"].roots[PROG] = {
        "name": "Prog",
        "note": "",
        "id": "u-prog",
        "registry": [reg_row(1, COND1)],
    }
    feeds["claude"].put(claude_card(COND1, program=PROG, role="conductor", kind="conductor", created=50.0))
    meta.step(T0)

    # Row already transitioned to state='intended' with a LIVE PID+start-ticks wake_claim (another drain mid-I/O).
    live_claim = return_actions._witness(os.getpid())
    assert live_claim is not None
    row = actions.intend(
        store,
        "wake",
        event=202,
        rule="r-overlap",
        program=PROG,
        target=f"conductor:{PROG}",
        state="intended",
        evidence={"wake": {"text": "In flight on another drain.", "prepared": None}, "wake_claim": live_claim},
        now=T0,
    )
    assert row is not None
    sb = Switchboard(store, seats, meta, world={"note": lambda h: "", "restarts": lambda: []})
    sb._deferred_wakes(T0 + 5)
    # Concurrent drain yielded: zero Door sends, row remains intended with original claim.
    assert seats.door._adapters["claude"].sent == []
    after = actions._view(store.read("SELECT * FROM sb_actions WHERE id=?", (row["id"],))[0])
    assert after["state"] == "intended"
    assert after["evidence"]["wake_claim"] == live_claim


def test_quiet_system_deferred_wake_real_os_exit_pre_door_and_post_door_controls(tmp_path):
    """Real subprocess os._exit(99) crash controls on a real file-backed SQLite Store:
    (A) Pre-Door crash after deferred->intended CAS (zero engine_once): next quiet pass recovers & delivers once.
    (B) Post-Door crash after engine_once intent committed (outcome=None): next quiet pass skips (query-only!).
    """
    db_path = tmp_path / "engine.db"
    helper = tmp_path / "crash_helper.py"
    helper.write_text(
        f"""
import os, sys
sys.path.insert(0, {str(SCRIPTS)!r})
from engine.door import Door, Native
from engine.meta import Meta, index
from engine.meta.feeds import HostAntigravity, MemoryAntigravity, MemoryClaude, MemoryHistory, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.seats import Seats
from engine.seats import tenures as seated
from engine.store import Store
from engine.switchboard import Switchboard
from fixtures.w1_fixtures import put_tenures

mode = sys.argv[1]
db_path = sys.argv[2]
PROG = {PROG!r}
COND1 = {COND1!r}
T0 = {T0!r}

class CrashBeforeDoor(Door):
    def send(self, session, message, *, key, label, when="now"):
        os._exit(99)

class CrashAfterEngineOnceAdapter:
    backend = "claude"
    def mint(self):
        return "mid-crash-after-once"
    def send(self, session, message, *, message_id, stamp, when):
        # Door.send has ALREADY committed engine_once.intend before calling adapter.send!
        os._exit(99)
    def look(self, session, message_id):
        return None

class OkAdapter:
    backend = "claude"
    def __init__(self):
        self.sent = []
    def mint(self):
        return "mid-ok-1"
    def send(self, session, message, *, message_id, stamp, when):
        self.sent.append((session, message, message_id))
        return Native("delivered", "ok", message)
    def look(self, session, message_id):
        return None

def make_meta(store, seats, *, live_conductor):
    claude = MemoryClaude()
    opencode = MemoryOpenCode()
    agy = HostAntigravity(MemoryAntigravity(feed=True))
    records = MemoryRecords()
    if live_conductor:
        records.roots[PROG] = {{"name": "Prog", "note": "", "id": "u-prog",
                               "registry": [{{"number": 1, "execution": {{"backend": "claude", "id": COND1}}, "state": "running"}}]}}
        claude.put({{"id": COND1, "role": "conductor", "program": PROG, "socket": None, "agent": "conductor",
                     "model": "claude-opus", "effort": "high", "created": 50.0, "recency": 50.0, "archived": False,
                     "busy": False, "owner": "host", "state": "ready", "native_session_state": "idle",
                     "labels": {{"title": "C1", "kind": "conductor"}}}})
    feeds = {{"claude": claude, "opencode": opencode, "antigravity": agy,
              "journal": MemoryJournal(), "records": records, "history": MemoryHistory()}}
    meta = Meta(store, seats, feeds=feeds, clock=lambda: T0)
    if live_conductor:
        seated.ensure(store)
        with store.write("seats") as tx:
            put_tenures(tx, PROG, [{{"number": 1, "session": COND1}}])
        meta.step(T0 + 5)
    return meta

with Store.open(db_path) as store:
    if mode == "phase1_defer":
        seats = Seats(store, door=Door(store, {{"claude": OkAdapter()}}))
        meta = make_meta(store, seats, live_conductor=False)
        sb = Switchboard(store, seats, meta, world={{"note": lambda h: "", "restarts": lambda: []}})
        sb.step(T0 - 10)
        got = sb._wake(f"conductor:{{PROG}}", "Pre-door crash wake", event=501, program=PROG, rule="r-pre", now=T0)
        assert got["state"] == "deferred"
        sb.step(T0)
    elif mode == "phase2_crash_pre_door":
        seats = Seats(store, door=CrashBeforeDoor(store, {{"claude": OkAdapter()}}))
        meta = make_meta(store, seats, live_conductor=True)
        sb = Switchboard(store, seats, meta, world={{"note": lambda h: "", "restarts": lambda: []}})
        sb.step(T0 + 5)
        sys.exit(1)  # should have exited 99 inside CrashBeforeDoor.send
    elif mode == "phase2_crash_post_door":
        seats = Seats(store, door=Door(store, {{"claude": CrashAfterEngineOnceAdapter()}}))
        meta = make_meta(store, seats, live_conductor=True)
        sb = Switchboard(store, seats, meta, world={{"note": lambda h: "", "restarts": lambda: []}})
        got = sb._wake(f"conductor:{{PROG}}", "Post-door crash wake", event=502, program=PROG, rule="r-post", now=T0 + 10)
        sys.exit(1)  # should have exited 99 inside CrashAfterEngineOnceAdapter.send
""",
        encoding="utf-8",
    )

    # Phase 1: subprocess defers wake under silent/unindexed Meta and advances cursor.
    r1 = subprocess.run([sys.executable, str(helper), "phase1_defer", str(db_path)], capture_output=True, text=True)
    assert r1.returncode == 0, r1.stderr

    # Phase 2A: subprocess restores coverage, CAS-claims deferred->intended (writing wake_claim + preserving evidence["wake"]),
    # then abruptly exits via os._exit(99) BEFORE Door.send writes engine_once.
    r2a = subprocess.run([sys.executable, str(helper), "phase2_crash_pre_door", str(db_path)], capture_output=True, text=True)
    assert r2a.returncode == 99, (r2a.returncode, r2a.stderr)

    with Store.open(db_path) as store:
        pre_row = actions._view(store.read("SELECT * FROM sb_actions WHERE rule='r-pre'")[0])
        assert pre_row["state"] == "intended"
        assert pre_row["evidence"]["wake"] == {"text": "Pre-door crash wake", "prepared": None}
        assert return_actions.claimant_alive(pre_row["evidence"]["wake_claim"]) is False
        with store.once(pre_row["key"]) as act:
            assert act.intent is None and act.outcome is None

        # Phase 3A: quiet pass (zero new events) proves dead claimant, CAS-claims, delivers ONCE, marks done!
        adapter = FakeAdapter("claude")
        seats = Seats(store, door=Door(store, {"claude": adapter}))
        feeds, _ = make_feeds()
        meta = Meta(store, seats, feeds=feeds, clock=lambda: T0 + 15)
        sb = Switchboard(store, seats, meta, world={"note": lambda h: "", "restarts": lambda: []})
        sb.step(T0 + 15)
        done_row = actions._view(store.read("SELECT * FROM sb_actions WHERE rule='r-pre'")[0])
        assert done_row["state"] == "done"
        assert len(adapter.sent) == 1
        assert "Pre-door crash wake" in adapter.sent[0][1]

    # Phase 2B: paired real-exit check AFTER Door.send commits engine_once (outcome=None, uncertain native send).
    r2b = subprocess.run([sys.executable, str(helper), "phase2_crash_post_door", str(db_path)], capture_output=True, text=True)
    assert r2b.returncode == 99, (r2b.returncode, r2b.stderr)

    with Store.open(db_path) as store:
        post_row = actions._view(store.read("SELECT * FROM sb_actions WHERE rule='r-post'")[0])
        assert post_row["state"] == "intended"
        with store.once(post_row["key"]) as act:
            assert act.intent is not None and act.outcome is None
        adapter2 = FakeAdapter("claude")
        seats2 = Seats(store, door=Door(store, {"claude": adapter2}))
        feeds2, _ = make_feeds()
        meta2 = Meta(store, seats2, feeds=feeds2, clock=lambda: T0 + 25)
        sb2 = Switchboard(store, seats2, meta2, world={"note": lambda h: "", "restarts": lambda: []})
        sb2.step(T0 + 25)
        # MUST be skipped unconditionally (query-only via Door.receipt/settle), ZERO replay!
        assert adapter2.sent == []
        still = actions._view(store.read("SELECT * FROM sb_actions WHERE rule='r-post'")[0])
        assert still["state"] == "intended"


def test_h19_mark_session_subjects_round_trip_through_the_one_address_codec():
    """WO-3/F2: every ``session:`` subject the admission path accepts has one wire spelling and one read range."""
    from engine.mark.addresses import round_reads_range, to_canonical, to_wire, validate_subject

    for sid in ("ses_abcd-efgh", "ses_" + "a" * 65):
        subject = validate_subject("session:" + sid)
        assert to_canonical(to_wire(subject)) == subject
        assert round_reads_range(sid) == (f"turn:{sid}@", f"turn:{sid}A")
    with pytest.raises(ValueError):
        round_reads_range("264034ef-5869-4883-96a3-67129eb9dfbe")
    with pytest.raises(ValueError):
        round_reads_range("cc-not-a-uuid")


def test_h19_fifth_codec_exports_a_json_grammar_descriptor():
    """WO-7/F7: H20 reads all five codec descriptors; the address descriptor is JSON and names all eight kinds."""
    from engine.seats import address as addr

    descriptor = addr.grammar_descriptor()
    assert json.loads(json.dumps(descriptor)) == descriptor
    assert descriptor["schema_version"] == 1
    assert descriptor["address_kinds"] == [kind.value for kind in addr.AddressKind]
    assert len(descriptor["address_kinds"]) == 8
    assert descriptor["resolve_reason_codes"] == list(addr.RESOLVE_REASON_CODES)
    assert descriptor["handle_grammar"] == addr.anchor_ids.grammar_descriptor()
    assert descriptor["session_grammar"] == addr.session_ids.grammar_descriptor()
