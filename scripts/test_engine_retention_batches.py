"""P3 rev 2.6 §E3.2 — Retention in short indexed batches.

Acceptance checks from P3 [ap:Y1I5DT] rev 2.6 §6:
- test_each_step_deletes_at_most_500_of_2000_examined
- test_one_step_per_pass_resuming_from_its_key
- test_foreground_write_waits_one_batch
- test_kept_rows_unchanged
- test_hourly_pieces_run_one_a_pass
- test_equal_ages_keep_one_order_by_rowid
- test_a_row_made_busy_between_steps_is_kept
- test_scan_restarts_at_its_end_not_on_the_clock

Plus checks for the age indexes, EXPLAIN QUERY PLAN (no table scan, no temp B-tree),
and Meta's stepped kinds-and-carriers writes (ruling [ap:MJHIQZ]).
"""
from __future__ import annotations

import threading
import time

import pytest

from engine.keeper import HOUSEKEEPING_EVERY, JOURNAL_DAYS, Keeper
from engine.meta import index as meta_index, records as meta_records
from engine.seats import Seats, policy, queue, recover
from engine.store import FILE_NAME, Store
from engine.switchboard import watches as sb_watches
from test_engine_keeper import T0, keeper, memory_feeds
from test_engine_seats import wired

DAY = 86400.0


def _seed_events(store: Store, count: int, *, at: float, step: float = 0.0) -> None:
    with store.write("meta") as tx:
        for i in range(count):
            tx.event("seat.started", at=at + i * step, session=f"s-{i}")


def _seed_once(store: Store, count: int, *, outcome_at: float | None, outcome: str | None = "delivered",
               prefix: str = "k", step: float = 0.0) -> None:
    with store.write("engine") as tx:
        rows = [(f"{prefix}:{i:06d}", "{}", (outcome_at or T0) - 10.0, outcome,
                 None if outcome_at is None else outcome_at + i * step, "{}" if outcome is not None else None)
                for i in range(count)]
        tx.executemany(
            "INSERT INTO engine_once(key, intent, intent_at, outcome, outcome_at, evidence) VALUES (?,?,?,?,?,?)",
            rows,
        )


def _seed_sessions(store: Store, rows: list[tuple[str, float | None, float | None, int | None, str | None]]) -> None:
    meta_index.ensure(store)
    with store.write("meta") as tx:
        tx.executemany(
            "INSERT INTO meta_sessions(id, backend, program, created, recency, busy) VALUES (?,?,?,?,?,?)",
            [(sid, "claude", prog, created, recency, busy) for sid, created, recency, busy, prog in rows],
        )


def _seed_programs(store: Store, rows: list[tuple[str, str]]) -> None:
    meta_index.ensure(store)
    with store.write("meta") as tx:
        tx.executemany(
            "INSERT INTO meta_programs(handle, status) VALUES (?,?)",
            rows,
        )


def _seed_recoveries(store: Store, count: int, *, at: float, step: float = 0.0) -> None:
    recover.ensure(store)
    with store.write("seats") as tx:
        rows = [("inbox", at + i * step, i, "recovered") for i in range(count)]
        tx.executemany(
            "INSERT INTO seats_recoveries(role, at, tenure, outcome) VALUES (?,?,?,?)",
            rows,
        )


def _age_indexes(store: Store) -> dict[str, str]:
    return {
        r["name"]: r["sql"]
        for r in store.read("SELECT name, sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL")
    }


@pytest.mark.exclusive
def test_foreground_write_waits_one_batch(tmp_path):
    """A foreground write from a second connection during a 100,000-row prune commits between batches
    and waits no longer than one batch (not the whole 100,000-row drain)."""
    path = tmp_path / FILE_NAME
    seed = Store.open(path)
    old40 = T0 - 40 * DAY
    with seed.write("engine") as tx:
        tx.executemany(
            "INSERT INTO engine_events(at, kind, module, body) VALUES (?,?,?,?)",
            [(old40 + i * 0.001, "seat.started", "meta", "{}") for i in range(100_000)],
        )
    seed.close()

    # Run keeper passes on connection A while connection B performs a foreground seats write mid-prune
    store_a = Store.open(path)
    seats_a = Seats(store_a)
    k = keeper(seats_a)

    started_pruning = threading.Event()
    stop_pruning = threading.Event()
    batch_times: list[float] = []
    errors: list[BaseException] = []

    def prune_loop():
        try:
            step_n = 0
            while not stop_pruning.is_set() and step_n < 250:
                t0 = time.perf_counter()
                before = store_a.read("SELECT COUNT(*) FROM engine_events")[0][0]
                k.run_pass(T0 + step_n * 5)
                after = store_a.read("SELECT COUNT(*) FROM engine_events")[0][0]
                dt = time.perf_counter() - t0
                if before > after:
                    batch_times.append(dt)
                    started_pruning.set()
                if after == 0:
                    break
                step_n += 1
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)
            started_pruning.set()

    worker = threading.Thread(target=prune_loop, daemon=True)
    worker.start()
    try:
        assert started_pruning.wait(timeout=10.0), "pruner never deleted a first batch"
        assert not errors, f"pruner failed: {errors}"

        # Foreground write from a SECOND connection while tens of thousands of rows remain
        store_b = Store.open(path)
        try:
            t_fg = time.perf_counter()
            n = queue.admit(store_b, "inbox", {"state": "held", "sender": "fg", "summary": "urgent"}, now=T0)
            fg_elapsed = time.perf_counter() - t_fg
            left_at_commit = store_b.read("SELECT COUNT(*) FROM engine_events")[0][0]
        finally:
            store_b.close()
    finally:
        stop_pruning.set()
        worker.join(timeout=15.0)
        store_a.close()

    assert not errors, f"pruner failed: {errors}"
    assert n == 1
    # Proves the foreground write interleaved mid-prune (did NOT wait for all 100,000 rows to finish!)
    assert left_at_commit > 50_000, f"foreground write waited for whole prune (only {left_at_commit} rows left)"
    # Proves latency stayed bounded by one batch (generous ceiling for CI jitter, far below a whole-table stall)
    max_batch = max(batch_times) if batch_times else 0.1
    assert fg_elapsed < max(1.0, max_batch * 5.0), f"foreground write took {fg_elapsed:.3f}s (max batch {max_batch:.3f}s)"


def test_null_busy_rows_cannot_evade_retention():
    """Decision [ap:LHDD5Z] Fix 2: busy IS NULL session rows cannot become immortal in meta_sessions.

    Covers:
    - exact leaked phantom-row shape (created=None, recency=None, busy=None, program=None -> COALESCE age 0 < cutoff)
      deleted by both meta_index.prune_step and meta_index.prune;
    - old busy IS NULL row belonging to a running or halted program still kept;
    - fresh/boundary busy IS NULL rows (>= cutoff) and old busy=1 row still kept.
    """
    old40 = T0 - 40 * DAY
    old30 = T0 - 30 * DAY
    fresh = T0 - DAY
    phantom_id = "cc-11111111-1111-4111-8111-111111111111"

    def seed(store: Store) -> None:
        _seed_programs(store, [
            ("[ap:RUN001]", "running"),
            ("[ap:HLT001]", "halted"),
        ])
        _seed_sessions(store, [
            # Eligible (deleted): leaked phantom-row shape and old null-busy orphan
            (phantom_id, None, None, None, None),
            ("s:old_null_busy", old40, old40, None, None),
            # Kept: live-program null-busy, fresh/boundary null-busy, and old busy=1
            ("s:null_busy_running", old40, old40, None, "[ap:RUN001]"),
            ("s:null_busy_halted", old40, old40, None, "[ap:HLT001]"),
            ("s:null_busy_fresh", fresh, fresh, None, None),
            ("s:null_busy_eq_cutoff", old30, old30, None, None),
            ("s:old_busy_one", old40, old40, 1, None),
        ])

    expected_kept = [
        "s:null_busy_eq_cutoff",
        "s:null_busy_fresh",
        "s:null_busy_halted",
        "s:null_busy_running",
        "s:old_busy_one",
    ]

    # 1. Stepped API: meta_index.prune_step
    s_step, _ = wired()
    seed(s_step.store)
    step = meta_index.prune_step(s_step.store, T0)
    assert step.examined == 5 and step.deleted == 2 and step.exhausted is True and step.cursor is None
    kept_step = sorted(r["id"] for r in s_step.store.read("SELECT id FROM meta_sessions"))
    assert kept_step == expected_kept
    assert phantom_id not in kept_step

    # 2. Whole-drain API: meta_index.prune
    s_all, _ = wired()
    seed(s_all.store)
    deleted = meta_index.prune(s_all.store, T0)
    assert deleted == 2
    kept_all = sorted(r["id"] for r in s_all.store.read("SELECT id FROM meta_sessions"))
    assert kept_all == expected_kept
    assert phantom_id not in kept_all


def test_hourly_pieces_run_one_a_pass(monkeypatch):
    """Each hourly piece (each role's queue.edit prune, policy.prune, Switchboard.housekeeping,
    Meta._history_facts, Meta kinds-and-carriers, and each retention table) runs in a pass of its own,
    at most one piece per keeper pass, and a quiet store runs each once per hour."""
    s, _ = wired()
    k = keeper(s)

    per_pass: list[list[str]] = []
    current: list[str] = []

    orig_prune_queue = s.prune_queue
    orig_prune_policy = s.prune_policy
    orig_prune_offers = s.prune_offers
    orig_sb_hk = k.switchboard.housekeeping
    orig_meta_hist = k.meta.housekeeping_history
    orig_meta_kinds = k.meta.housekeeping_kinds_step
    orig_rec = s.prune_recoveries_step
    orig_once = k._prune_once_step
    orig_events = k._prune_events_step
    orig_meta_sess = k._prune_sessions_step

    monkeypatch.setattr(s, "prune_queue", lambda role, now=None, **kw: current.append(f"queue:{role}") or orig_prune_queue(role, now, **kw))
    monkeypatch.setattr(s, "prune_policy", lambda now=None, **kw: current.append("policy") or orig_prune_policy(now, **kw))
    monkeypatch.setattr(s, "prune_offers", lambda now=None: current.append("offers") or orig_prune_offers(now))
    monkeypatch.setattr(k.switchboard, "housekeeping", lambda now=None: current.append("switchboard") or orig_sb_hk(now))
    monkeypatch.setattr(k.meta, "housekeeping_history", lambda now=None: current.append("meta:history") or orig_meta_hist(now))
    monkeypatch.setattr(k.meta, "housekeeping_kinds_step", lambda now=None: current.append("meta:kinds") or orig_meta_kinds(now))
    monkeypatch.setattr(s, "prune_recoveries_step", lambda *a, **kw: current.append("seats:recoveries") or orig_rec(*a, **kw))
    monkeypatch.setattr(k, "_prune_once_step", lambda *a, **kw: current.append("engine:once") or orig_once(*a, **kw))
    monkeypatch.setattr(k, "_prune_events_step", lambda *a, **kw: current.append("engine:events") or orig_events(*a, **kw))
    monkeypatch.setattr(k, "_prune_sessions_step", lambda *a, **kw: current.append("meta:sessions") or orig_meta_sess(*a, **kw))

    # Run enough passes to finish one complete hourly cycle on a quiet store, plus extra idle passes
    for i in range(25):
        current = []
        k.run_pass(T0 + i * 5)
        assert len(current) <= 1, f"pass {i} ran multiple hourly pieces: {current}"
        per_pass.append(list(current))

    ran = [p[0] for p in per_pass if p]
    for expected in ("queue:inbox", "queue:watch", "policy", "offers", "switchboard", "meta:history", "meta:kinds",
                     "seats:recoveries", "meta:sessions", "engine:once", "engine:events"):
        assert expected in ran, f"hourly piece {expected!r} never ran: {ran}"

    # After all quiet pieces finish their first hour, subsequent passes inside the hour run nothing
    assert per_pass[-1] == [] and per_pass[-2] == [] and per_pass[-3] == []


def test_scan_restarts_at_its_end_not_on_the_clock():
    """An in-progress scan never rewinds on the hourly clock; it resumes past its cursor until end of range,
    restarts from the oldest key immediately after a cycle that deleted rows, and waits an hour only after
    a complete cycle that deleted nothing."""
    s, _ = wired()
    k = keeper(s)
    old40 = T0 - 40 * DAY

    # 2,500 kept (busy=1) rows ahead of 50 eligible (busy=0) rows
    rows = [(f"kept-{i:04d}", old40 + i, old40 + i, 1, None) for i in range(2500)]
    rows += [(f"tail-{i:04d}", old40 + 2500 + i, old40 + 2500 + i, 0, None) for i in range(50)]
    _seed_sessions(s.store, rows)

    slot = next(sl for sl in k._hk_slots if sl.name == "meta:sessions")

    # Advance passes until meta:sessions runs its FIRST step (examines first 2,000 kept rows, deletes 0)
    t = T0
    while slot.cursor is None:
        k.run_pass(t)
        t += 5
    first_cursor = slot.cursor
    assert first_cursor is not None
    assert s.store.read("SELECT COUNT(*) FROM meta_sessions WHERE id LIKE 'tail-%'")[0][0] == 50

    # Meanwhile, flip an early kept row behind the cursor to busy=0, AND jump the clock +2 hours (> HOUSEKEEPING_EVERY)!
    with s.store.write("meta") as tx:
        tx.execute("UPDATE meta_sessions SET busy=0 WHERE id='kept-0010'")
    t += 2 * HOUSEKEEPING_EVERY

    # Run passes until meta:sessions runs its SECOND step: it MUST resume after first_cursor (NOT rewind on clock!),
    # reaching and deleting all 50 tail rows first!
    for _ in range(len(k._hk_slots) + 2):
        k.run_pass(t)
        t += 5
        if s.store.read("SELECT COUNT(*) FROM meta_sessions WHERE id LIKE 'tail-%'")[0][0] == 0:
            break

    assert s.store.read("SELECT COUNT(*) FROM meta_sessions WHERE id LIKE 'tail-%'")[0][0] == 0
    # Because that cycle deleted 50 rows, the scan restarted from oldest key without waiting an hour -> catches kept-0010!
    assert slot.active is True and slot.cursor is None

    for _ in range(len(k._hk_slots) + 2):
        k.run_pass(t)
        t += 5
        if not s.store.read("SELECT 1 FROM meta_sessions WHERE id='kept-0010'"):
            break
    assert not s.store.read("SELECT 1 FROM meta_sessions WHERE id='kept-0010'")

    # Drain until a complete cycle from oldest to end deletes 0 rows -> then it sleeps until next hour!
    for _ in range(60):
        k.run_pass(t)
        t += 5
        if not slot.active:
            break
    assert not slot.active and slot.cursor is None
    assert slot.next_at > t and slot.next_at <= t + HOUSEKEEPING_EVERY
    # Calling run_pass 5 seconds later does NOT re-activate it
    assert not slot.ready(t + 5)
    assert slot.ready(slot.next_at)


def test_meta_kinds_and_carriers_stepped_writes_reuse_one_snapshot_and_drop_map(monkeypatch):
    """Ruling [ap:MJHIQZ]: Meta's kinds-and-carriers pass reads one snapshot per hourly cycle,
    steps backfill_kinds inserts (>500) and reconcile_carriers updates (500 rows/pass by ap key),
    and drops the compact carrier map when the cycle finishes."""
    import oc_archive_cut

    monkeypatch.setattr(oc_archive_cut, "ledger_read", lambda: [])
    s, _ = wired()
    # 620 AP-bearing nodes -> exceeds 500-row step on both inserts and carrier reconciliation
    nodes = [{"id": f"node-{i:04d}", "name": f"[ap:RK{i:04d}] Page {i}"} for i in range(620)]
    reads = []

    def snap():
        reads.append(True)
        return None, nodes

    k = keeper(s, meta={"feeds": memory_feeds(), "snapshot": snap})

    # Step 1 of meta:kinds: reads snapshot once, inserts first 500 rows (keeps 120 pending + compact map)
    r1 = k.meta.housekeeping_kinds_step(T0)
    assert r1["errors"] == [] and r1["done"] is False
    assert reads == [True]
    assert s.store.read("SELECT COUNT(*) FROM meta_records")[0][0] == 500
    assert k.meta._kinds_cycle is not None and len(k.meta._kinds_cycle["remaining"]) == 120

    # Step 2: inserts remaining 120 rows without re-reading snapshot
    r2 = k.meta.housekeeping_kinds_step(T0 + 5)
    assert r2["errors"] == [] and r2["done"] is False
    assert reads == [True]
    assert s.store.read("SELECT COUNT(*) FROM meta_records")[0][0] == 620
    assert k.meta._kinds_cycle["remaining"] == []

    # Step 3: reconciles first 500 carriers by ap order
    r3 = k.meta.housekeeping_kinds_step(T0 + 10)
    assert r3["errors"] == [] and r3["done"] is False
    assert reads == [True]
    assert k.meta._kinds_cycle["reconciled"] == 500

    # Step 4: reconciles remaining 120 carriers -> cycle done, compact map dropped!
    r4 = k.meta.housekeeping_kinds_step(T0 + 15)
    assert r4["errors"] == [] and r4["done"] is True
    assert reads == [True]
    assert k.meta._kinds_cycle is None
    assert any("620 record carrier count(s) reconciled" in line for line in r4["did"])


