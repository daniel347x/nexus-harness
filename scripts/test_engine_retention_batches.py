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
from engine.seats import KEEP_DAYS, Seats, address, policy, queue, recover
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


def _seed_deliveries(store: Store, count: int, *, created_at: float, state: str = "delivered",
                     prefix: str = "d", step: float = 0.0) -> None:
    address.ensure(store)
    with store.write("seats") as tx:
        rows = [(f"{prefix}:{i:06d}", "role:inbox", "at once", "hi", created_at + i * step, state)
                for i in range(count)]
        tx.executemany(
            "INSERT INTO seats_deliveries(key, address, class, text, created_at, state) VALUES (?,?,?,?,?,?)",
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


def test_each_step_deletes_at_most_500_of_2000_examined():
    """Every retention table bounds one step to <= 500 deletions from <= 2,000 indexed entries,
    and a run of > 2,000 kept rows never starves eligible rows behind it."""
    from engine.store import RETENTION_DELETE_LIMIT, RETENTION_EXAMINE_LIMIT

    assert (RETENTION_DELETE_LIMIT, RETENTION_EXAMINE_LIMIT) == (500, 2000)

    s, _ = wired()
    k = keeper(s)
    old40 = T0 - 40 * DAY
    old10 = T0 - 10 * DAY

    # 1. meta_sessions: 1,800 kept (busy=1) followed by 600 eligible (busy=0)
    sessions = [(f"kept-{i:05d}", old40 + i, old40 + i, 1, None) for i in range(1800)]
    sessions += [(f"elig-{i:05d}", old40 + 1800 + i, old40 + 1800 + i, 0, None) for i in range(600)]
    _seed_sessions(s.store, sessions)

    step1 = meta_index.prune_step(s.store, T0)
    assert step1.examined == 2000 and step1.deleted == 200
    assert not step1.exhausted and step1.cursor is not None

    step2 = meta_index.prune_step(s.store, T0, after=step1.cursor)
    assert step2.examined == 400 and step2.deleted == 400
    assert step2.exhausted and step2.cursor is None
    assert s.store.read("SELECT COUNT(*) FROM meta_sessions")[0][0] == 1800

    # 2. No starvation behind > 2,000 kept rows: 2,500 kept + 100 eligible
    with s.store.write("meta") as tx:
        tx.execute("DELETE FROM meta_sessions")
    sessions2 = [(f"k2-{i:05d}", old40 + i, old40 + i, 1, None) for i in range(2500)]
    sessions2 += [(f"e2-{i:05d}", old40 + 2500 + i, old40 + 2500 + i, 0, None) for i in range(100)]
    _seed_sessions(s.store, sessions2)

    s1 = meta_index.prune_step(s.store, T0)
    assert s1.examined == 2000 and s1.deleted == 0 and not s1.exhausted and s1.cursor is not None
    s2 = meta_index.prune_step(s.store, T0, after=s1.cursor)
    assert s2.examined == 600 and s2.deleted == 100 and s2.exhausted and s2.cursor is None
    assert s.store.read("SELECT COUNT(*) FROM meta_sessions")[0][0] == 2500

    # 3. engine_once: 1,700 unsettled (outcome IS NULL, outcome_at set) + 700 settled
    _seed_once(s.store, 1700, outcome_at=old10, outcome=None, prefix="pend", step=1.0)
    _seed_once(s.store, 700, outcome_at=old10 + 1700, outcome="delivered", prefix="done", step=1.0)
    o1 = k._prune_once_step(T0, None)
    assert o1.examined == 2000 and o1.deleted == 300 and not o1.exhausted and o1.cursor is not None
    o2 = k._prune_once_step(T0, o1.cursor)
    assert o2.examined == 400 and o2.deleted == 400 and o2.exhausted and o2.cursor is None
    assert s.store.read("SELECT COUNT(*) FROM engine_once")[0][0] == 1700

    # 4. engine_events: 1,200 old rows -> capped at 500 deletions per step
    _seed_events(s.store, 1200, at=old40, step=1.0)
    e1 = k._prune_events_step(T0, None)
    assert e1.deleted == 500 and e1.examined == 500 and not e1.exhausted
    e2 = k._prune_events_step(T0, e1.cursor)
    assert e2.deleted == 500 and e2.examined == 500 and not e2.exhausted
    e3 = k._prune_events_step(T0, e2.cursor)
    assert e3.deleted == 200 and e3.examined == 200 and e3.exhausted
    assert s.store.read("SELECT COUNT(*) FROM engine_events")[0][0] == 0

    # 5. seats_deliveries: 1,600 'sending' + 600 'delivered' -> step 1 deletes 400 of 2,000, step 2 deletes 200
    _seed_deliveries(s.store, 1600, created_at=old10, state="sending", prefix="send", step=1.0)
    _seed_deliveries(s.store, 600, created_at=old10 + 1600, state="delivered", prefix="done", step=1.0)
    d1 = s.prune_deliveries_step(T0)
    assert d1.examined == 2000 and d1.deleted == 400 and not d1.exhausted
    d2 = s.prune_deliveries_step(T0, after=d1.cursor)
    assert d2.examined == 200 and d2.deleted == 200 and d2.exhausted
    assert s.store.read("SELECT COUNT(*) FROM seats_deliveries")[0][0] == 1600

    # 6. seats_recoveries: 650 old rows -> 500 then 150
    _seed_recoveries(s.store, 650, at=old10, step=1.0)
    r1 = s.prune_recoveries_step(T0)
    assert r1.deleted == 500 and r1.examined == 500 and not r1.exhausted
    r2 = s.prune_recoveries_step(T0, after=r1.cursor)
    assert r2.deleted == 150 and r2.examined == 150 and r2.exhausted
    assert s.store.read("SELECT COUNT(*) FROM seats_recoveries")[0][0] == 0

    # 7. Age indexes exist idempotently on the store
    idxs = _age_indexes(s.store)
    assert "engine_once_outcome_at" in idxs
    assert "engine_events_at" in idxs
    assert "meta_sessions_age" in idxs
    assert "seats_deliveries_created_at" in idxs
    assert "seats_recoveries_at" in idxs


def test_one_step_per_pass_resuming_from_its_key():
    """Keeper.run_pass runs at most one bounded retention step per pass and resumes from each rule's key."""
    s, _ = wired()
    k = keeper(s)
    old40 = T0 - 40 * DAY
    old10 = T0 - 10 * DAY

    _seed_events(s.store, 1250, at=old40, step=1.0)
    _seed_sessions(s.store, [(f"s-{i:04d}", old40 + i, old40 + i, 0, None) for i in range(700)])
    _seed_deliveries(s.store, 650, created_at=old10, state="delivered", step=1.0)

    def remaining():
        return (
            s.store.read("SELECT COUNT(*) FROM engine_events")[0][0],
            s.store.read("SELECT COUNT(*) FROM meta_sessions")[0][0],
            s.store.read("SELECT COUNT(*) FROM seats_deliveries")[0][0],
        )

    prev = remaining()
    per_pass_drops = []
    for i in range(40):
        k.run_pass(T0 + i * 5)
        cur = remaining()
        deltas = tuple(a - b for a, b in zip(prev, cur))
        # At most ONE table dropped rows on any pass, and by at most 500 rows!
        changed_tables = sum(1 for d in deltas if d > 0)
        assert changed_tables <= 1, f"pass {i} pruned multiple tables: {deltas}"
        assert sum(deltas) <= 500, f"pass {i} deleted > 500 rows: {deltas}"
        if sum(deltas) > 0:
            per_pass_drops.append(deltas)
        prev = cur

    # Exact batch sizes: events 500+500+250, sessions 500+200, deliveries 500+150
    assert remaining() == (0, 0, 0)
    assert sorted(sum(d) for d in per_pass_drops) == [150, 200, 250, 500, 500, 500, 500]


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


def test_kept_rows_unchanged():
    """The surviving rows across all 5 stepped retention tables match the original whole-range DELETE rules exactly."""
    old40 = T0 - 40 * DAY
    old30 = T0 - 30 * DAY
    old10 = T0 - 10 * DAY
    old7 = T0 - KEEP_DAYS * DAY
    fresh = T0 - DAY

    def populate(store: Store) -> None:
        meta_index.ensure(store)
        address.ensure(store)
        recover.ensure(store)
        # engine_once: settled old (del), settled == cutoff (keep), settled fresh (keep),
        # unsettled old with NULL outcome_at (keep), unsettled old with non-NULL outcome_at (keep)
        with store.write("engine") as tx:
            tx.executemany(
                "INSERT INTO engine_once(key, intent, intent_at, outcome, outcome_at, evidence) VALUES (?,?,?,?,?,?)",
                [
                    ("o:del1", "{}", old10 - 1, "delivered", old10, "{}"),
                    ("o:del2", "{}", old10 - 1, "refused", old7 - 0.5, "{}"),
                    ("o:eq", "{}", old10, "delivered", old7, "{}"),
                    ("o:fresh", "{}", fresh, "delivered", fresh, "{}"),
                    ("o:pend_null", "{}", old10, None, None, None),
                    ("o:pend_ts", "{}", old10, None, old10, None),
                ],
            )
            # engine_events: old (del), == cutoff (keep), fresh (keep)
            tx.executemany(
                "INSERT INTO engine_events(at, kind, module, body) VALUES (?,?,?,?)",
                [
                    (old40, "seat.started", "meta", '{"n":1}'),
                    (old30 - 0.1, "seat.ended", "meta", '{"n":2}'),
                    (old30, "seat.ended", "meta", '{"n":3}'),
                    (fresh, "seat.ended", "meta", '{"n":4}'),
                ],
            )
        # meta_programs + meta_sessions
        _seed_programs(store, [
            ("[ap:RUN001]", "running"),
            ("[ap:HLT001]", "halted"),
            ("[ap:DON001]", "done"),
            ("[ap:SEA001]", "sealed"),
            ("[ap:PAU001]", "paused"),
        ])
        _seed_sessions(store, [
            # Eligible (deleted)
            ("s:null_prog", old40, old40, 0, None),
            ("s:created_only", old40, None, 0, None),
            ("s:both_null", None, None, 0, None),            # COALESCE -> 0 < old30
            ("s:done_prog", old40, old40, 0, "[ap:DON001]"),
            ("s:sealed_prog", old40, old40, 0, "[ap:SEA001]"),
            ("s:paused_prog", old40, old40, 0, "[ap:PAU001]"),
            ("s:unindexed_prog", old40, old40, 0, "[ap:ABSENT]"),
            ("s:busy_null", old40, old40, None, None),       # NULL busy is not busy -> deleted
            # Kept
            ("s:busy", old40, old40, 1, None),
            ("s:running_prog", old40, old40, 0, "[ap:RUN001]"),
            ("s:halted_prog", old40, old40, 0, "[ap:HLT001]"),
            ("s:fresh_recency", old40, fresh, 0, None),      # old created, fresh recency -> kept!
            ("s:eq_cutoff", old30, old30, 0, None),          # == cutoff -> kept!
            ("s:fresh_created", fresh, None, 0, None),
        ])
        # seats_deliveries
        with store.write("seats") as tx:
            tx.executemany(
                "INSERT INTO seats_deliveries(key, address, class, text, created_at, state) VALUES (?,?,?,?,?,?)",
                [
                    ("d:del1", "role:inbox", "at once", "a", old10, "delivered"),
                    ("d:del2", "role:inbox", "at once", "b", old7 - 1, "failed"),
                    ("d:sending", "role:inbox", "at once", "c", old10, "sending"),
                    ("d:eq", "role:inbox", "at once", "d", old7, "delivered"),
                    ("d:fresh", "role:inbox", "at once", "e", fresh, "delivered"),
                ],
            )
            # seats_recoveries
            tx.executemany(
                "INSERT INTO seats_recoveries(role, at, tenure, outcome) VALUES (?,?,?,?)",
                [
                    ("inbox", old10, 1, "recovered"),
                    ("inbox", old7 - 1, 2, "failed"),
                    ("inbox", old7, 3, "recovered"),
                    ("inbox", fresh, 4, "recovered"),
                ],
            )

    # Store A: exact legacy whole-range SQL statements
    s_ref, _ = wired()
    populate(s_ref.store)
    with s_ref.store.write("engine") as tx:
        tx.execute("DELETE FROM engine_once WHERE outcome IS NOT NULL AND outcome_at < ?", (old7,))
        tx.execute("DELETE FROM engine_events WHERE at < ?", (T0 - JOURNAL_DAYS * DAY,))
    with s_ref.store.write("meta") as tx:
        tx.execute(
            "DELETE FROM meta_sessions WHERE COALESCE(recency, created, 0) < ? AND COALESCE(busy, 0)=0 AND "
            "(program IS NULL OR program NOT IN (SELECT handle FROM meta_programs WHERE status IN ('running','halted')))",
            (old30,),
        )
    with s_ref.store.write("seats") as tx:
        tx.execute("DELETE FROM seats_deliveries WHERE created_at < ? AND state <> 'sending'", (old7,))
        tx.execute("DELETE FROM seats_recoveries WHERE at < ?", (old7,))

    # Store B: stepped retention through Keeper passes at the same cutoff clock T0
    s_new, _ = wired()
    populate(s_new.store)
    k = keeper(s_new)
    for _ in range(30):
        k.run_pass(T0)

    def snapshot(store: Store) -> dict:
        return {
            "engine_once": sorted(r["key"] for r in store.read("SELECT key FROM engine_once")),
            "engine_events": sorted(r["body"] for r in store.read("SELECT body FROM engine_events")),
            "meta_sessions": sorted(r["id"] for r in store.read("SELECT id FROM meta_sessions")),
            "seats_deliveries": sorted(r["key"] for r in store.read("SELECT key FROM seats_deliveries")),
            "seats_recoveries": sorted(r["tenure"] for r in store.read("SELECT tenure FROM seats_recoveries")),
        }

    assert snapshot(s_new.store) == snapshot(s_ref.store)
    # Explicit sanity check on key surviving rows
    got = snapshot(s_new.store)
    assert got["engine_once"] == ["o:eq", "o:fresh", "o:pend_null", "o:pend_ts"]
    assert got["meta_sessions"] == ["s:busy", "s:eq_cutoff", "s:fresh_created",
                                    "s:fresh_recency", "s:halted_prog", "s:running_prog"]
    assert got["seats_deliveries"] == ["d:eq", "d:fresh", "d:sending"]
    assert got["seats_recoveries"] == [3, 4]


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
    orig_del = s.prune_deliveries_step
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
    monkeypatch.setattr(s, "prune_deliveries_step", lambda *a, **kw: current.append("seats:deliveries") or orig_del(*a, **kw))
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
                     "seats:deliveries", "seats:recoveries", "meta:sessions", "engine:once", "engine:events"):
        assert expected in ran, f"hourly piece {expected!r} never ran: {ran}"

    # After all quiet pieces finish their first hour, subsequent passes inside the hour run nothing
    assert per_pass[-1] == [] and per_pass[-2] == [] and per_pass[-3] == []


def test_equal_ages_keep_one_order_by_rowid():
    """Rows sharing the exact same age value are traversed in strict ascending rowid order across steps,
    never skipping or repeating a row, including on meta_sessions' expression index."""
    s, _ = wired()
    k = keeper(s)
    same_age = T0 - 40 * DAY

    # 1. meta_sessions with 1,200 rows all having the exact same COALESCE(recency, created, 0)
    _seed_sessions(s.store, [(f"eq-{i:04d}", same_age, same_age, 0, None) for i in range(1200)])
    expected_rowids = [r["rowid"] for r in s.store.read("SELECT rowid FROM meta_sessions ORDER BY rowid")]
    assert len(expected_rowids) == 1200

    step1 = meta_index.prune_step(s.store, T0)
    assert step1.deleted == 500 and not step1.exhausted
    assert step1.cursor == (same_age, expected_rowids[499])
    left1 = [r["rowid"] for r in s.store.read("SELECT rowid FROM meta_sessions ORDER BY rowid")]
    assert left1 == expected_rowids[500:]

    step2 = meta_index.prune_step(s.store, T0, after=step1.cursor)
    assert step2.deleted == 500 and not step2.exhausted
    assert step2.cursor == (same_age, expected_rowids[999])
    left2 = [r["rowid"] for r in s.store.read("SELECT rowid FROM meta_sessions ORDER BY rowid")]
    assert left2 == expected_rowids[1000:]

    step3 = meta_index.prune_step(s.store, T0, after=step2.cursor)
    assert step3.deleted == 200 and step3.exhausted and step3.cursor is None
    assert s.store.read("SELECT COUNT(*) FROM meta_sessions")[0][0] == 0

    # 2. engine_events with 750 equal-age rows
    same_ev = T0 - 40 * DAY
    _seed_events(s.store, 750, at=same_ev, step=0.0)
    ev_ids = [r["id"] for r in s.store.read("SELECT id FROM engine_events ORDER BY id")]
    e1 = k._prune_events_step(T0, None)
    assert e1.deleted == 500 and e1.cursor == (same_ev, ev_ids[499])
    assert [r["id"] for r in s.store.read("SELECT id FROM engine_events ORDER BY id")] == ev_ids[500:]
    e2 = k._prune_events_step(T0, e1.cursor)
    assert e2.deleted == 250 and e2.exhausted and e2.cursor is None
    assert s.store.read("SELECT COUNT(*) FROM engine_events")[0][0] == 0

    # 3. seats_deliveries with 650 equal-age rows
    same_del = T0 - 10 * DAY
    _seed_deliveries(s.store, 650, created_at=same_del, state="delivered", step=0.0)
    del_ids = [r["id"] for r in s.store.read("SELECT id FROM seats_deliveries ORDER BY id")]
    d1 = s.prune_deliveries_step(T0)
    assert d1.deleted == 500 and d1.cursor == (same_del, del_ids[499])
    assert [r["id"] for r in s.store.read("SELECT id FROM seats_deliveries ORDER BY id")] == del_ids[500:]
    d2 = s.prune_deliveries_step(T0, after=d1.cursor)
    assert d2.deleted == 150 and d2.exhausted and d2.cursor is None


def test_a_row_made_busy_between_steps_is_kept():
    """Eligibility conditions (busy, live program, settled, state <> 'sending') are evaluated
    inside the deleting transaction, so a row that becomes ineligible between steps is kept."""
    s, _ = wired()
    k = keeper(s)
    old40 = T0 - 40 * DAY
    old10 = T0 - 10 * DAY

    # 1. meta_sessions: 700 old busy=0 rows; between step 1 and step 2, flip one busy=1,
    # put another's program into 'running', and refresh a third's recency.
    _seed_programs(s.store, [("[ap:FLIP01]", "done")])
    _seed_sessions(s.store, [
        (f"s-{i:04d}", old40 + i, old40 + i, 0, "[ap:FLIP01]" if i == 560 else None)
        for i in range(700)
    ])
    step1 = meta_index.prune_step(s.store, T0)
    assert step1.deleted == 500 and not step1.exhausted

    # Concurrent state changes before step 2
    with s.store.write("meta") as tx:
        tx.execute("UPDATE meta_sessions SET busy=1 WHERE id='s-0550'")
        tx.execute("UPDATE meta_programs SET status='running' WHERE handle='[ap:FLIP01]'")
        tx.execute("UPDATE meta_sessions SET recency=? WHERE id='s-0570'", (T0 - DAY,))

    step2 = meta_index.prune_step(s.store, T0, after=step1.cursor)
    assert step2.deleted == 197 and step2.exhausted
    surviving = sorted(r["id"] for r in s.store.read("SELECT id FROM meta_sessions"))
    assert surviving == ["s-0550", "s-0560", "s-0570"]

    # 2. seats_deliveries: row flips to 'sending' between step 1 and step 2 -> kept
    _seed_deliveries(s.store, 600, created_at=old10, state="delivered", step=1.0)
    d1 = s.prune_deliveries_step(T0)
    assert d1.deleted == 500 and not d1.exhausted
    with s.store.write("seats") as tx:
        tx.execute("UPDATE seats_deliveries SET state='sending' WHERE key='d:000550'")
    d2 = s.prune_deliveries_step(T0, after=d1.cursor)
    assert d2.deleted == 99 and d2.exhausted
    assert [r["key"] for r in s.store.read("SELECT key FROM seats_deliveries")] == ["d:000550"]

    # 3. engine_once: row becomes unsettled (outcome=NULL) between step 1 and step 2 -> kept
    _seed_once(s.store, 600, outcome_at=old10, outcome="delivered", step=1.0)
    o1 = k._prune_once_step(T0, None)
    assert o1.deleted == 500 and not o1.exhausted
    with s.store.write("engine") as tx:
        tx.execute("UPDATE engine_once SET outcome=NULL WHERE key='k:000550'")
    o2 = k._prune_once_step(T0, o1.cursor)
    assert o2.deleted == 99 and o2.exhausted
    assert [r["key"] for r in s.store.read("SELECT key FROM engine_once")] == ["k:000550"]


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


def test_retention_queries_use_age_indexes_without_scan_or_temp_btree():
    """EXPLAIN QUERY PLAN confirms all 5 retention tables seek their age index for both start and resume."""
    s, _ = wired()
    meta_index.ensure(s.store)
    address.ensure(s.store)
    recover.ensure(s.store)

    specs = [
        ("engine_once", "outcome_at", "outcome", True),
        ("engine_events", "at", "", False),
        ("meta_sessions", "COALESCE(recency, created, 0)", "busy, program", False),
        ("seats_deliveries", "created_at", "state", False),
        ("seats_recoveries", "at", "", False),
    ]
    for table, expr, cols, nullable in specs:
        sel = f"rowid AS _rowid, {expr} AS _age" + (f", {cols}" if cols else "")
        w0 = f"{expr} IS NOT NULL AND {expr} < ?" if nullable else f"{expr} < ?"
        queries = [
            (f"SELECT {sel} FROM {table} WHERE {w0} ORDER BY {expr}, rowid LIMIT 2000", (T0,)),
            (f"SELECT {sel} FROM {table} WHERE {expr} = ? AND rowid > ? ORDER BY rowid LIMIT 2000", (T0 - 10, 42)),
            (f"SELECT {sel} FROM {table} WHERE {expr} > ? AND {expr} < ? ORDER BY {expr}, rowid LIMIT 2000", (T0 - 10, T0)),
        ]
        for sql, args in queries:
            plans = [r[3] for r in s.store.read("EXPLAIN QUERY PLAN " + sql, args)]
            assert all("SCAN " not in p and "TEMP B-TREE" not in p for p in plans), f"{table}: {sql} -> {plans}"
