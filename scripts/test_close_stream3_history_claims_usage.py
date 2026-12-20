"""Close stream 3 for spec [ap:8A9S5O] rev 14: History sweep/purge doors, Neon capture, claims, usage, seal.

Private in-memory or tmp_path stores only; zero live-store, host or engine touches. Covers:
- the systemd sweep's everyday parked-candidate selection BEFORE the empty-`purges` return, closing each
  unflagged everyday row through `oc_seat.close_session(..., attested_actor=True, purge_sweep=True)` and
  never an idle, active or already flag-closed row (the idle-purge product question stays escalated);
- `oc_seat.close_session` carrying `purge_sweep` into Core `request_close` (the in-transaction stored
  `everyday` admission, X6 pending preserved);
- explicit `oc.sh history purge` (`purge_one(require_caller=True)`) closing an unflagged everyday target
  through `close_session(..., env=<same env>, attested_actor=False)` before the purge, while active and idle
  rows stay refused by the existing trim facts;
- the Neon capture inventory as the set union of logical-open, parked and `purges_active` rows;
- Manager Memory claims treating everyday like the flag through `Room.session_is_closed` (idle stays open),
  and the one-hour timeout calling `close_session(..., attested_actor=True)` directly with its dict result;
- `usage_db_sources`' `parked_settled_generation` mark beside the permanent `settled_at`, the ingest and
  settle skips at that generation, and the usage store v8 migration;
- `oc_seal.finish` accepting `already_absent` / `orphans_ended` on an already-parked drained row while
  `process_not_known` stays a failed receipt, and the seal dry run listing the program's everyday rows.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from engine.room import Room
from engine.state import close_write_modules
from engine.store import Store
import history_trim
import oc_backend
import oc_history
import oc_seal
import oc_seat
from test_close_core_park import _park, _x22_cfg
from test_engine_state_writers import _open_store, _seed_session

HISTORY_SWEEP_ACTOR = (
    '[[non_session_actors]]\nid = "job:oc-history-sweep"\nkind = "job"\nunit = "oc-history-sweep.service"\n'
    'acts = ["own_failure", "notice", "purge_sweep"]\n'
)


def _seed_mixed(store: Store) -> None:
    """Fixture rows: stored park facts (the production park writer is Core's, proved in stream 1)."""
    with store.write("state") as tx:
        _seed_session(tx, "ses_ev_a")
        _park(tx, "ses_ev_a", "everyday")
        _seed_session(tx, "ses_ev_b", engine="antigravity", generation=2)
        _park(tx, "ses_ev_b", "everyday", 2)
        _seed_session(tx, "ses_ev_flag", close_requested_at=3.0)
        _park(tx, "ses_ev_flag", "everyday")
        _seed_session(tx, "ses_idle", engine="antigravity", generation=1)
        _park(tx, "ses_idle", "idle", 1)
        _seed_session(tx, "ses_live")


# ---------------------------------------------------------------- the sweep's parked-candidate selection


def test_sweep_closes_unflagged_everyday_rows_before_the_empty_purges_return(monkeypatch):
    store = _open_store()
    try:
        _seed_mixed(store)
        calls: list[tuple[str, dict]] = []
        monkeypatch.setattr(oc_seat, "close_session", lambda sid, **kw: calls.append((sid, kw)) or {"changed": True})
        res = history_trim.sweep_purges(
            store=store, room=Room.over(store), caller="job:oc-history-sweep",
            settings=object(), sources=object(), exports=object(), env={"K": "V"}, _lock_held=True,
        )
        assert [sid for sid, _ in calls] == ["ses_ev_a", "ses_ev_b"]
        for _sid, kw in calls:
            assert kw["attested_actor"] is True and kw["purge_sweep"] is True and kw["env"] == {"K": "V"}
            assert kw["store"] is store
        assert res["parked_closed"] == ["ses_ev_a", "ses_ev_b"]
        assert res["failures"] == [] and res["planned"] == []  # the purges table was empty: early return after
    finally:
        store.close()


def test_sweep_parked_close_failures_are_reported_and_a_session_caller_sweep_closes_nothing(monkeypatch):
    store = _open_store()
    try:
        _seed_mixed(store)

        def refuse(sid, **kw):
            if sid == "ses_ev_a":
                raise oc_backend.SeatError("❌ not_parked_everyday: raced", oc_backend.EXIT_ERROR, code="not_parked_everyday")
            raise RuntimeError("antigravity engine stop failed for ses_ev_b (status='process_not_known')")

        monkeypatch.setattr(oc_seat, "close_session", refuse)
        res = history_trim.sweep_purges(
            store=store, room=Room.over(store), caller="job:oc-history-sweep",
            settings=object(), sources=object(), exports=object(), env={}, _lock_held=True,
        )
        assert res["parked_closed"] == []
        assert [(f["target"], f["step"]) for f in res["failures"]] == [("ses_ev_a", "parked_close"), ("ses_ev_b", "parked_close")]
        assert "not_parked_everyday" in res["failures"][0]["reason"]
        assert "process_not_known" in res["failures"][1]["reason"]

        seen: list[str] = []
        monkeypatch.setattr(oc_seat, "close_session", lambda sid, **kw: seen.append(sid))
        manual = history_trim.sweep_purges(
            store=store, room=Room.over(store), caller="ses_manager",
            settings=object(), sources=object(), exports=object(), env={}, _lock_held=True,
        )
        assert seen == [] and manual["parked_closed"] == []
    finally:
        store.close()


def test_close_session_carries_purge_sweep_into_the_stored_everyday_admission(tmp_path, monkeypatch):
    calls: list = []
    _x22_cfg(tmp_path, monkeypatch, calls, extra_actors=HISTORY_SWEEP_ACTOR)
    from test_engine_state_writers import _setup_cgroup

    _setup_cgroup(tmp_path, monkeypatch, "oc-history-sweep")
    stops: list[tuple] = []
    monkeypatch.setattr(oc_seat, "_stop_session_engine", lambda engine, sid, gen, host=None: stops.append((engine, sid, gen)))
    store = _open_store()
    try:
        _seed_mixed(store)
        room = Room.over(store)
        res = oc_seat.close_session("ses_ev_a", store=store, room=room, env={}, attested_actor=True, purge_sweep=True)
        assert res["changed"] is True
        row = store.read("SELECT close_requested_by, parked_reason FROM sessions WHERE id = 'ses_ev_a'")[0]
        assert tuple(row) == ("job:oc-history-sweep", "everyday")
        assert any("x6" in c for c in calls) and stops == [("opencode", "ses_ev_a", None)]
        for sid in ("ses_idle", "ses_live"):
            with pytest.raises(oc_backend.SeatError) as exc:
                oc_seat.close_session(sid, store=store, room=room, env={}, attested_actor=True, purge_sweep=True)
            assert exc.value.code == "not_parked_everyday"
        assert store.read("SELECT close_requested_at FROM sessions WHERE id = 'ses_idle'")[0][0] is None
    finally:
        store.close()


# ---------------------------------------------------------------- explicit oc.sh history purge (I-3 caller)


def test_explicit_purge_closes_an_everyday_target_as_the_session_caller_then_purges(monkeypatch):
    store = _open_store()
    try:
        _seed_mixed(store)
        monkeypatch.setattr(history_trim, "_attested_session_caller", lambda st, caller=None, env=None: "ses_manager")
        closes: list[tuple[str, dict]] = []

        def close(sid, **kw):
            closes.append((sid, kw))
            with store.write(("purge", "state")) as tx:  # what real close_session's X6 leaves behind: the flag and a pending row
                tx.execute("UPDATE sessions SET close_requested_at = 9.0 WHERE id = ?", (sid,))
                tx.execute(
                    "INSERT INTO purges (target, engine, state, plan_count) VALUES (?, 'opencode', 'pending', 0)", (sid,)
                )
            return {"changed": True}

        executed: list[tuple] = []
        monkeypatch.setattr(oc_seat, "close_session", close)
        monkeypatch.setattr(
            history_trim, "_execute_rowed_purge",
            lambda target, **kw: executed.append((target, kw["expected_states"], kw["caller"])) or {"target": target, "outcome": "purged"},
        )
        env = {"OC_SESSION_ID": "ses_manager"}
        out = history_trim.purge_one(
            "ses_ev_a", store=store, room=Room.over(store), con=object(), settings=object(),
            sources=object(), exports=object(), env=env, require_caller=True, _lock_held=True,
        )
        assert out["ok"] is True and out["outcome"] == "purged"
        assert closes == [("ses_ev_a", {"store": store, "room": closes[0][1]["room"], "env": env, "attested_actor": False})]
        assert executed and executed[0][0] == "ses_ev_a" and "pending" in executed[0][1] and executed[0][2] == "ses_manager"

        closes.clear()
        executed.clear()
        for sid in ("ses_live", "ses_idle"):
            held = history_trim.purge_one(
                sid, store=store, room=Room.over(store), con=object(), settings=object(),
                sources=object(), exports=object(), env=env, require_caller=True, _lock_held=True,
            )
            assert held == {"ok": False, "target": sid, "outcome": "held", "reason": "purge_row_not_found"}
        assert closes == [] and executed == []
    finally:
        store.close()


def test_explicit_purge_reports_a_refused_close_without_purging(monkeypatch):
    store = _open_store()
    try:
        _seed_mixed(store)
        monkeypatch.setattr(history_trim, "_attested_session_caller", lambda st, caller=None, env=None: "ses_manager")

        def refuse(sid, **kw):
            raise oc_backend.SeatError("❌ caller_parked: parked caller", oc_backend.EXIT_ERROR, code="caller_parked")

        monkeypatch.setattr(oc_seat, "close_session", refuse)
        monkeypatch.setattr(history_trim, "_execute_rowed_purge", lambda *a, **k: pytest.fail("no purge after a refused close"))
        out = history_trim.purge_one(
            "ses_ev_b", store=store, room=Room.over(store), con=object(), settings=object(),
            sources=object(), exports=object(), env={}, require_caller=True, _lock_held=True,
        )
        assert out == {"ok": False, "target": "ses_ev_b", "outcome": "held", "reason": "close_refused:caller_parked"}
    finally:
        store.close()


# ---------------------------------------------------------------- Neon capture inventory


def test_neon_capture_inventory_is_the_union_of_open_parked_and_active_purges():
    store = _open_store()
    try:
        _seed_mixed(store)
        with store.write("state") as tx:
            _seed_session(tx, "ses_agy_live", engine="antigravity", generation=1)
        ids = [sid for sid, _row in oc_history._neon_inventory_from_room(Room.over(store))]
        # Everyday-parked Neon rows are no longer logically open; the parked read keeps them captured.
        assert ids == ["ses_agy_live", "ses_ev_b", "ses_idle"]
    finally:
        store.close()


# ---------------------------------------------------------------- Manager Memory claims


def test_claims_store_prune_treats_everyday_opencode_like_the_flag_and_idle_as_open(tmp_path):
    from memory.claims_store import ClaimsStore
    from test_oc_mem_claims_act5 import DAY_MS, _FakeRoom

    now_ms = 1_800_000_000_000
    with ClaimsStore(tmp_path / "claims.sqlite3") as cs:
        cs.create_run("CW-20261214-123000", state="running", started_at_ms=now_ms - DAY_MS, session_id="ses_succ")
        cs.finish_run("CW-20261214-123000", now_ms - DAY_MS + 5000)
        cs.create_run("CW-20261001-123000", state="timed_out", started_at_ms=now_ms - 60 * DAY_MS, session_id="ses_oc_every")
        cs.create_run("CW-20261002-123000", state="timed_out", started_at_ms=now_ms - 60 * DAY_MS, session_id="ses_oc_idle")
        room = _FakeRoom({
            "ses_oc_every": {"id": "ses_oc_every", "engine": "opencode", "process": "not known",
                             "close_requested_at": None, "parked_reason": "everyday"},
            "ses_oc_idle": {"id": "ses_oc_idle", "engine": "opencode", "process": "not known",
                            "close_requested_at": None, "parked_reason": "idle"},
        })
        res = cs.prune_runs(keep_days=30, now_ms=now_ms, room=room)
        assert res["run_ids"] == ["CW-20261001-123000"]
        assert res["retained_awaiting_drain"] == ["CW-20261002-123000"]


def test_close_claims_session_calls_close_session_directly_and_adapts_its_dict(monkeypatch):
    from memory import claims

    seen: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        oc_seat, "close_session",
        lambda sid, **kw: seen.append((sid, kw)) or {"session": sid, "engine": "opencode", "generation": None,
                                                    "changed": True, "close_requested_at": 7.0},
    )
    monkeypatch.setattr(oc_seat, "cmd_close", lambda *a, **k: pytest.fail("cmd_close is not the claims close path"))
    res = claims._close_claims_session("ses_w", store_handle="ST", room="RM", host="H", env={"E": "1"})
    assert seen == [("ses_w", {"store": "ST", "room": "RM", "host": "H", "env": {"E": "1"}, "attested_actor": True})]
    assert res == {"ok": True, "session": "ses_w", "changed": True, "close_requested_at": 7.0}

    def refused(sid, **kw):
        raise oc_backend.SeatError("❌ no_authority: x", oc_backend.EXIT_ERROR, code="no_authority")

    monkeypatch.setattr(oc_seat, "close_session", refused)
    assert claims._close_claims_session("ses_w")["code"] == "no_authority"

    def stop_failed(sid, **kw):
        raise RuntimeError("OpenCode engine stop failed for ses_w (HTTP 500): boom")

    monkeypatch.setattr(oc_seat, "close_session", stop_failed)
    failed = claims._close_claims_session("ses_w")
    assert failed["ok"] is False and failed["code"] == "engine_stop_failed" and "HTTP 500" in failed["message"]


# ---------------------------------------------------------------- usage settlement


class _UsageRoom:
    def __init__(self, sessions: dict[str, dict], purged: set[str] | None = None):
        self.sessions, self.purged = sessions, set(purged or ())

    def session(self, sid: str, *, live: bool = True):
        row = self.sessions.get(sid)
        if row is None:
            return {"ok": False, "error": {"code": "not_found", "message": sid}}
        return {"ok": True, "data": row}

    def purge(self, sid: str):
        if sid in self.purged:
            return {"ok": True, "data": {"state": "purged"}}
        return {"ok": False, "error": {"code": "not_found", "message": sid}}


def _usage_row(sid: str, engine: str, *, generation: int, parked: str | None, process: str, flag: float | None = None) -> dict:
    return {"id": sid, "engine": engine, "generation": generation, "parked_reason": parked,
            "parked_generation": generation if parked else None, "process": process, "close_requested_at": flag}


def test_parked_gone_generation_is_marked_without_finalizing_and_skipped_until_the_next(tmp_path):
    import usage_db_sources as sources_mod
    import usage_db_store as store_mod

    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        with db:
            db.executemany(
                "INSERT INTO ingest_sessions (session_id, engine, discovered_at) VALUES (?,?,?)",
                [("c-park", "claude", 1.0), ("n-idle", "antigravity", 1.0), ("c-alive", "claude", 1.0)],
            )
            store_mod.upsert_call(db, {"id": "claude:c-park:f:m1", "session_id": "c-park", "timestamp": 1.0,
                                       "provider": "anthropic", "model": "claude-opus-4-7", "source": "claude",
                                       "is_final": 0, "order_closed": 0})
        room = _UsageRoom({
            "c-park": _usage_row("c-park", "claude", generation=3, parked="everyday", process="gone"),
            "n-idle": _usage_row("n-idle", "antigravity", generation=1, parked="idle", process="gone"),
            "c-alive": _usage_row("c-alive", "claude", generation=1, parked="idle", process="alive"),
        })
        reads: list[str] = []
        res = sources_mod.settle_sessions(db, room, now=50.0, final_read=lambda sid, eng, data: reads.append(sid))
        assert reads == ["c-park", "n-idle"] and res["settled"] == 0
        assert res["by_reason"] == {} and res["parked_marked"] == 2
        marks = {r[0]: (r[1], r[2]) for r in db.execute(
            "SELECT session_id, parked_settled_generation, settled_at FROM ingest_sessions")}
        assert marks == {"c-park": (3, None), "n-idle": (1, None), "c-alive": (None, None)}
        call = dict(db.execute("SELECT is_final, final_reason FROM calls WHERE id='claude:c-park:f:m1'").fetchone())
        assert call == {"is_final": 0, "final_reason": None}  # never _finalize_open_rows for the parked mark

        # Same generation: skipped by settle (no second final read) and by ingest.
        reads.clear()
        sources_mod.settle_sessions(db, room, now=60.0, final_read=lambda sid, eng, data: reads.append(sid))
        assert reads == []
        mark_row = db.execute("SELECT parked_settled_generation FROM ingest_sessions WHERE session_id='c-park'").fetchone()
        assert sources_mod.parked_generation_settled(mark_row, room.sessions["c-park"]) is True
        # Generation g+1 is not that mark: read again.
        resumed = {**room.sessions["c-park"], "generation": 4, "parked_reason": None, "parked_generation": None,
                   "process": "alive"}
        assert sources_mod.parked_generation_settled(mark_row, resumed) is False

        # The permanent mark still needs the flag and gone, and only it finalizes open rows.
        room.sessions["c-park"] = {**room.sessions["c-park"], "close_requested_at": 70.0}
        out = sources_mod.settle_sessions(db, room, now=80.0, final_read=lambda sid, eng, data: reads.append(sid))
        assert out["by_reason"] == {"close_and_gone": 1}
        row = db.execute("SELECT settled_at, settlement_reason FROM ingest_sessions WHERE session_id='c-park'").fetchone()
        assert tuple(row) == (80.0, "close_and_gone")
        call = dict(db.execute("SELECT is_final, final_reason FROM calls WHERE id='claude:c-park:f:m1'").fetchone())
        assert call == {"is_final": 1, "final_reason": "ended_incomplete"}
    finally:
        db.close()


def test_ingest_claude_and_neon_skip_a_settled_parked_generation(tmp_path):
    import usage_db_claude as claude_mod
    import usage_db_neon as neon_mod
    import usage_db_store as store_mod

    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        with db:
            db.executemany(
                "INSERT INTO ingest_sessions (session_id, engine, discovered_at, parked_settled_generation) VALUES (?,?,?,?)",
                [("c-park", "claude", 1.0, 3), ("n-park", "antigravity", 1.0, 2)],
            )
        room = _UsageRoom({
            "c-park": {**_usage_row("c-park", "claude", generation=3, parked="everyday", process="gone"),
                       "transcript_path": str(tmp_path / "missing.jsonl")},
            "n-park": {**_usage_row("n-park", "antigravity", generation=2, parked="idle", process="gone"),
                       "transcript_path": str(tmp_path / "missing.agy")},
        })
        c = claude_mod.ingest_claude(db, room)
        n = neon_mod.ingest_neon(db, room, allowed_models=frozenset())
        assert c["parked_skipped"] == ["c-park"] and c["unavailable"] == [] and c["errors"] == []
        assert n["parked_skipped"] == ["n-park"] and n["unavailable"] == [] and n["errors"] == []
        # The next generation is read (here: its transcript is absent, so it is reported unavailable, not skipped).
        room.sessions["c-park"] = {**room.sessions["c-park"], "generation": 4, "parked_reason": None,
                                   "parked_generation": None, "process": "alive"}
        again = claude_mod.ingest_claude(db, room)
        assert again["parked_skipped"] == [] and again["unavailable"] == ["c-park"]
    finally:
        db.close()


def test_usage_store_v8_adds_parked_settled_generation_and_migrates_a_v7_ledger(tmp_path):
    import usage_db_store as store_mod

    assert store_mod.SCHEMA_VERSION == 8
    fresh = store_mod.connect(tmp_path / "fresh.sqlite")
    try:
        cols = {r[1] for r in fresh.execute("PRAGMA table_info(ingest_sessions)")}
        assert "parked_settled_generation" in cols
    finally:
        fresh.close()
    legacy_path = tmp_path / "legacy.sqlite"
    legacy = store_mod.connect(legacy_path)
    legacy.execute("ALTER TABLE ingest_sessions DROP COLUMN parked_settled_generation")
    legacy.execute("INSERT INTO ingest_sessions (session_id, engine, discovered_at) VALUES ('s1', 'claude', 1.0)")
    legacy.execute("PRAGMA user_version = 7")
    legacy.commit()
    legacy.close()
    with pytest.raises(store_mod.UsageSchemaMismatchError):
        store_mod.connect(legacy_path)
    assert store_mod.migrate_v8(legacy_path)["migrated"] is True
    assert store_mod.migrate_v8(legacy_path) == {"version": 8, "migrated": False}
    db = store_mod.connect(legacy_path)
    try:
        assert tuple(db.execute("SELECT session_id, parked_settled_generation FROM ingest_sessions").fetchone()) == ("s1", None)
    finally:
        db.close()


# ---------------------------------------------------------------- seal


def test_seal_finish_accepts_absent_and_orphans_on_parked_drained_rows_and_warns_not_known(monkeypatch):
    replies = {
        "ses_c": {"status": "already_absent"},
        "ses_n": {"status": "orphans_ended", "pids": [11]},
        "ses_x": {"status": "process_not_known", "code": "run_scope_unreadable", "pids": [], "detail": "not known"},
    }

    class _Host:
        def call(self, method, **kw):
            return replies[kw["session_id"]]

    monkeypatch.setattr(oc_backend, "connect", lambda **kw: _Host())
    monkeypatch.setattr(oc_seal.sessions, "wait_for_no_passing", lambda store, session: None)
    engines = {"ses_c": "claude", "ses_n": "antigravity", "ses_x": "claude"}

    class _Room:
        def session(self, sid, live=False):
            return {"ok": True, "data": {"engine": engines[sid]}}

        def program(self, prog, live=False):  # the seal account reads are not this test's subject
            return {"ok": False, "code": "not_found", "message": prog}

        def seat(self, name):
            return {"ok": False}

        def dev_artifacts(self, program):
            return {"ok": False, "code": "not_found", "message": program}

    answer = {"closed": [("ses_c", 2), ("ses_n", 4)], "returned": [], "tenures_ended": []}
    warnings = asyncio.run(oc_seal.finish(answer, program="[ap:PROG01]", caller="ses_none", wf=_NoWorkflowy(),
                                          store=object(), room=_Room()))
    assert all("engine stop" not in w for w in warnings)
    warnings = asyncio.run(oc_seal.finish({"closed": [("ses_x", 1)], "returned": [], "tenures_ended": []},
                                        program="[ap:PROG01]", caller="ses_none", wf=_NoWorkflowy(),
                                        store=object(), room=_Room()))
    stop_warnings = [warning for warning in warnings if "engine stop" in warning]
    assert len(stop_warnings) == 1
    assert all(part in stop_warnings[0] for part in (
        "ses_x", "process_not_known", "run_scope_unreadable", "pids=[]", "detail='not known'",
    ))


class _NoWorkflowy:
    async def call(self, *a, **k):  # the seal account capture is not this test's subject
        raise RuntimeError("no Workflowy in this test")


def test_seal_dry_run_lists_the_programs_everyday_parked_rows_beside_logical_open(monkeypatch):
    store = _open_store()
    try:
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs (id, lifecycle) VALUES ('[ap:PROG01]', 'open')")
            _seed_session(tx, "ses_p_live", program="[ap:PROG01]")
            _seed_session(tx, "ses_p_idle", engine="antigravity", generation=1, program="[ap:PROG01]")
            _park(tx, "ses_p_idle", "idle", 1)
            _seed_session(tx, "ses_p_every", program="[ap:PROG01]")
            _park(tx, "ses_p_every", "everyday")
            _seed_session(tx, "ses_other_every")
            _park(tx, "ses_other_every", "everyday")
        res = asyncio.run(oc_seal.seal(program="[ap:PROG01]", dry_run=True, store=store, room=Room.over(store)))
        assert sorted(r["id"] for r in res["open_sessions"]) == ["ses_p_idle", "ses_p_live"]
        assert [r["id"] for r in res["parked_everyday_sessions"]] == ["ses_p_every"]
    finally:
        store.close()
