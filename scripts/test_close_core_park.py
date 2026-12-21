"""Close stream 1 (Core foundation) for spec [ap:8A9S5O] rev 14: state v12, park/unpark, Room's three reads.

Private in-memory or tmp_path stores only; zero live-store touches. Covers: the state step-12 migration and
floor-12 refusal, `sessions.park` / `sessions.unpark` transitions and refusals, the bound idle-turn reader's
exact values, `sessions.row_is_closed`, Room's active / logical-open / parked reads and their callers,
`request_close`'s explicit `purge_sweep` admission, `stop`'s everyday park, recovery of idle held standing
seats, and the F1/F3 resume-from-parked cap gates excluding the parked target itself.
"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from engine import identity
import engine.store as engine_store
from engine.room import Room
import engine.state as engine_state
from engine.state import StateRefused, close_write_modules, messages, resume_write_modules, sessions, start_write_modules
from engine.state import schema as state_schema
from engine.store import Store
from test_engine_alloc_f3_fillers import _make_full_store, _opencode_core_row, _seed_primary
from test_engine_login_f1 import _base_core_row, _make_store, _ok_preflight, _write_cfg
from test_engine_state_writers import (
    _mark_passed,
    _open_store,
    _reg_mod,
    _seed_session,
    _setup_cgroup,
    _setup_fake_proc,
    _write_ownership_toml,
)

LOGICAL_OPEN = "close_requested_at IS NULL AND (parked_reason IS NULL OR parked_reason = 'idle')"
ACTIVE = "close_requested_at IS NULL AND parked_reason IS NULL"
SIX = (
    "idx_sessions_open_label",
    "idx_sessions_open_engine_role",
    "idx_sessions_open_parent_role",
    "sessions_open_login_idx",
    "sessions_open_pool_idx",
    "idx_sessions_daily_counted",
)


def _index_sql(store: Store) -> dict[str, str]:
    return {
        r["name"]: r["sql"]
        for r in store.read("SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'sessions' AND sql IS NOT NULL")
    }


def _park(tx: Any, sid: str, reason: str, generation: int | None = None) -> None:
    """Fixture-only stored state (the production writer is sessions.park, proved separately)."""
    tx.execute(
        "UPDATE sessions SET parked_reason = ?, parked_generation = ?, parked_at = 1.0 WHERE id = ?",
        (reason, generation, sid),
    )


class _Reader:
    """Test double for the bound idle reader that oc_park passes in (Room.idle_park_reader in production)."""

    def __init__(self, turn: str = "idle", warm: bool = False, stood_down: bool = False) -> None:
        self.turn_value, self.warm, self.down, self.calls = turn, warm, stood_down, []

    def turn(self, tx: Any, row: Any, proc_state: str) -> str:
        self.calls.append(("turn", row["id"], proc_state))
        return self.turn_value

    def warm_retained(self, tx: Any, session: str, now: float) -> bool:
        return self.warm

    def stood_down(self, tx: Any, row: Any) -> bool:
        return self.down


OC_PARK_ACTOR = (
    '[[non_session_actors]]\nid = "job:oc-park"\nkind = "job"\nunit = "oc-park.service"\n'
    'acts = ["own_failure", "idle_park"]\n\n'
)


def _x22_cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: list, *, x1: list | None = None, x1_raise: str | None = None,
             extra_actors: str = "") -> None:
    mod_name = "_test_close_core_fillers"
    _setup_cgroup(tmp_path, monkeypatch, "oc-park")

    def _x1(tx: Any, **kw: Any) -> None:
        row = tx.execute("SELECT parked_reason FROM sessions WHERE id = ?", (kw["session"],)).fetchone()
        if x1 is not None:
            x1.append({**kw, "parked_reason_during_gate": row["parked_reason"] if row else None})
        if x1_raise is not None and kw["phase"] == "gate":
            raise StateRefused(x1_raise, "test gate refusal")

    _reg_mod(
        monkeypatch,
        mod_name,
        {
            "make_f5": lambda ctx: {
                "X22": lambda tx, **kw: calls.append(kw),
                "X1": _x1,
                "X20": lambda tx, **kw: None,
            },
            "make_f2": lambda ctx: {"X6": lambda tx, **kw: calls.append({"x6": kw})},
        },
    )
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X1", "X20", "X22"]\n\n'
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\ninterfaces = ["X6"]\n'
        ),
        extra_actors_toml=OC_PARK_ACTOR + extra_actors,
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)


# ---------------------------------------------------------------- state v12


def test_state_v12_columns_checks_floors_and_exact_index_predicates():
    with Store.memory() as store:
        assert len(state_schema.STATE_SCHEMA[:12]) == 12
        assert store.schema("state", state_schema.STATE_SCHEMA[:12], min_writer_version=12, min_reader_version=12) == 12
        floors = store.read("SELECT min_writer_version w, min_reader_version r FROM engine_schema WHERE name = 'state'")[0]
        assert (floors["w"], floors["r"]) == (12, 12)
        cols = [r["name"] for r in store.read("PRAGMA table_info(sessions)")]
        assert cols[-4:] == ["parked_reason", "parked_generation", "parked_at", "idle_at"]
        sql = _index_sql(store)
        for name in SIX[:5]:
            assert LOGICAL_OPEN in sql[name], name
        assert sql["idx_sessions_open_label"].startswith("CREATE UNIQUE INDEX")
        assert f"(({ACTIVE}) OR (engine IN ('claude', 'antigravity')" in sql["idx_sessions_daily_counted"]
        assert sql["idx_sessions_open_started_at"].endswith("WHERE close_requested_at IS NULL")
        assert sql["idx_sessions_close_requested_at"].endswith("WHERE close_requested_at IS NOT NULL")
        with store.write("state") as tx:
            for sid, eng, gen in (("oc", "opencode", None), ("cc", "claude", 3), ("agy", "antigravity", 2)):
                tx.execute(
                    "INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done, generation) VALUES (?, ?, 'worker', 0, 0, 0, ?)",
                    (sid, eng, gen),
                )
            tx.execute("UPDATE sessions SET parked_reason = 'everyday' WHERE id = 'oc'")
            tx.execute("UPDATE sessions SET parked_reason = 'idle', parked_generation = 3 WHERE id = 'cc'")
        for bad in (
            "UPDATE sessions SET parked_reason = 'later' WHERE id = 'agy'",
            "UPDATE sessions SET parked_generation = 1 WHERE id = 'oc'",
            "UPDATE sessions SET parked_reason = 'idle', parked_generation = 1 WHERE id = 'agy'",
            "UPDATE sessions SET parked_reason = 'idle' WHERE id = 'agy'",
            "UPDATE sessions SET generation = 4 WHERE id = 'cc'",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("state") as tx:
                    tx.execute(bad)


def test_step_12_drops_and_recreates_the_six_indexes_on_an_existing_v11_store():
    with Store.memory() as store:
        store.schema("state", state_schema.STATE_SCHEMA[:11], min_writer_version=9, min_reader_version=9)
        before = _index_sql(store)
        assert all("parked_reason" not in before[n] for n in SIX)
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done, label, started_by_job, generation) "
                "VALUES ('old', 'claude', 'worker', 0, 0, 0, 'lab', 'job:oc-engine-daily', 1)"
            )
        assert store.schema("state", state_schema.STATE_SCHEMA[:12], min_writer_version=12, min_reader_version=12) == 12
        after = _index_sql(store)
        assert all("parked_reason" in after[n] for n in SIX)
        assert after["idx_sessions_open_started_at"] == before["idx_sessions_open_started_at"]
        assert after["idx_sessions_close_requested_at"] == before["idx_sessions_close_requested_at"]
        assert store.read("SELECT parked_reason, idle_at FROM sessions WHERE id = 'old'")[0]["parked_reason"] is None
        # The narrowed INDEXED BY query remains a query solution and counts only active open rows.
        assert [r["id"] for r in store.read(sessions._DAILY_COUNTED_SESSIONS_SQL)] == ["old"]
        with store.write("state") as tx:
            _park(tx, "old", "everyday", 1)
            tx.execute("UPDATE sessions SET drained_generation = 1 WHERE id = 'old'")
        assert store.read(sessions._DAILY_COUNTED_SESSIONS_SQL) == []


# ---------------------------------------------------------------- close semantics


def test_row_is_closed_is_flag_or_everyday_only():
    assert sessions.row_is_closed({"close_requested_at": 5.0, "parked_reason": None})
    assert sessions.row_is_closed({"close_requested_at": None, "parked_reason": "everyday"})
    assert not sessions.row_is_closed({"close_requested_at": None, "parked_reason": "idle"})
    assert not sessions.row_is_closed({"close_requested_at": None, "parked_reason": None})
    assert Room.session_is_closed({"close_requested_at": None, "parked_reason": "everyday"}) is True


# ---------------------------------------------------------------- park


def test_park_transitions_everyday_idempotence_upgrade_and_refusals(tmp_path, monkeypatch):
    calls: list = []
    _x22_cfg(tmp_path, monkeypatch, calls)
    _setup_fake_proc(tmp_path, monkeypatch, live_pids={4242: 77})
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager")
            _seed_session(tx, "ses_oc")
            _seed_session(tx, "cc-w", engine="claude", generation=2, pid=4242, pid_start=77, boot_id="boot-1")
        with store.write(engine_state.park_write_modules()) as tx:
            res = sessions.park(tx, session="ses_oc", reason="everyday", by="ses_mgr", env={}, now=10.0)
        assert res["changed"] is True and res["previous_reason"] is None and res["stop_owed"] is True
        row = store.read("SELECT parked_reason, parked_generation, parked_at, close_requested_at FROM sessions WHERE id = 'ses_oc'")[0]
        assert tuple(row) == ("everyday", None, 10.0, None)
        assert [c.get("session") for c in calls] == ["ses_oc"] and not any("x6" in c for c in calls)
        # Same reason: no park-column rewrite, no second X22.
        with store.write(engine_state.park_write_modules()) as tx:
            again = sessions.park(tx, session="ses_oc", reason="everyday", by="ses_mgr", env={}, now=20.0)
        assert again["changed"] is False
        assert store.read("SELECT parked_at FROM sessions WHERE id = 'ses_oc'")[0]["parked_at"] == 10.0
        assert len(calls) == 1
        # everyday -> idle refused.
        with pytest.raises(StateRefused) as exc:
            with store.write(engine_state.park_write_modules()) as tx:
                sessions.park(tx, session="ses_oc", reason="idle", attested_actor=True, env={}, idle_reader=_Reader(), now=30.0)
        assert exc.value.code == "park_reason_downgrade"
        # Claude idle with the exact proof, then the permitted idle -> everyday upgrade.
        reader = _Reader("idle")
        with store.write(engine_state.park_write_modules()) as tx:
            idle = sessions.park(tx, session="cc-w", reason="idle", attested_actor=True, env={}, idle_reader=reader, now=40.0)
        assert idle["changed"] is True and reader.calls == [("turn", "cc-w", "alive")]
        assert tuple(store.read("SELECT parked_reason, parked_generation, parked_at FROM sessions WHERE id = 'cc-w'")[0]) == ("idle", 2, 40.0)
        assert len(calls) == 1  # idle retires nothing
        with store.write(engine_state.park_write_modules()) as tx:
            up = sessions.park(tx, session="cc-w", reason="everyday", by="ses_mgr", env={}, now=50.0)
        assert up["changed"] is True and up["previous_reason"] == "idle" and up["stop_owed"] is True
        assert tuple(store.read("SELECT parked_reason, parked_generation, parked_at FROM sessions WHERE id = 'cc-w'")[0]) == ("everyday", 2, 50.0)
        assert calls[-1]["session"] == "cc-w" and len(calls) == 2
        # A drained parked generation owes no further stop retry.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET drained_generation = 2 WHERE id = 'cc-w'")
        with store.write(engine_state.park_write_modules()) as tx:
            assert sessions.park(tx, session="cc-w", reason="everyday", by="ses_mgr", env={}, now=60.0)["stop_owed"] is False
        # A set close flag refuses park and is never cleared.
        with store.write("state") as tx:
            _seed_session(tx, "ses_closed", close_requested_at=5.0)
        with pytest.raises(StateRefused) as closed:
            with store.write(engine_state.park_write_modules()) as tx:
                sessions.park(tx, session="ses_closed", reason="everyday", by="ses_mgr", env={}, now=70.0)
        assert closed.value.code == "close_requested"
        assert store.read("SELECT close_requested_at FROM sessions WHERE id = 'ses_closed'")[0]["close_requested_at"] == 5.0
    finally:
        store.close()


def test_park_everyday_admits_attested_job_only_for_own_started_by_job(tmp_path, monkeypatch):
    calls: list = []
    _x22_cfg(tmp_path, monkeypatch, calls)
    _setup_cgroup(tmp_path, monkeypatch, "oc-engine-daily")
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "agy-daily", engine="antigravity", generation=3, started_by_job="job:oc-engine-daily")
            _seed_session(tx, "agy-claims", engine="antigravity", generation=3, started_by_job="job:oc-mem-claims")
            _seed_session(tx, "agy-human", engine="antigravity", generation=3)
        for sid in ("agy-claims", "agy-human"):
            before = tuple(store.read("SELECT * FROM sessions WHERE id = ?", (sid,))[0])
            with pytest.raises(StateRefused) as exc:
                with store.write(engine_state.park_write_modules()) as tx:
                    sessions.park(tx, session=sid, reason="everyday", attested_actor=True, env={}, now=10.0)
            assert exc.value.code == "no_authority"
            assert tuple(store.read("SELECT * FROM sessions WHERE id = ?", (sid,))[0]) == before
            assert calls == []
        with store.write(engine_state.park_write_modules()) as tx:
            res = sessions.park(tx, session="agy-daily", reason="everyday", attested_actor=True, env={}, now=20.0)
        assert res["changed"] is True
        assert tuple(store.read(
            "SELECT parked_reason, parked_generation, parked_at, close_requested_at FROM sessions WHERE id = 'agy-daily'"
        )[0]) == ("everyday", 3, 20.0, None)
        assert calls == [{"session": "agy-daily", "parker": "job:oc-engine-daily", "now": 20.0}]
    finally:
        store.close()


def test_park_everyday_refuses_other_attested_actor_kinds(tmp_path, monkeypatch):
    calls: list = []
    _x22_cfg(tmp_path, monkeypatch, calls)
    monkeypatch.setattr(identity, "attested_unit", lambda **kw: ("other", "oc-engine-daily"))
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses-target")
        before = tuple(store.read("SELECT * FROM sessions WHERE id = 'ses-target'")[0])
        with pytest.raises(StateRefused) as exc:
            with store.write(engine_state.park_write_modules()) as tx:
                sessions.park(tx, session="ses-target", reason="everyday", attested_actor=True, env={})
        assert exc.value.code == "no_authority"
        assert tuple(store.read("SELECT * FROM sessions WHERE id = 'ses-target'")[0]) == before
        assert calls == []
    finally:
        store.close()


def test_park_idle_refuses_every_non_exact_proof_and_each_in_tx_recheck(tmp_path, monkeypatch):
    calls: list = []
    _x22_cfg(tmp_path, monkeypatch, calls)
    _setup_fake_proc(tmp_path, monkeypatch, live_pids={4242: 77, 5151: 88})
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-w", engine="claude", generation=2, pid=4242, pid_start=77, boot_id="boot-1")
            _seed_session(tx, "cc-dead", engine="claude", generation=2, pid=9999, pid_start=1, boot_id="boot-1")
            _seed_session(tx, "agy-w", engine="antigravity", generation=1, pid=5151, pid_start=88, boot_id="boot-1")
            _seed_session(tx, "ses_oc")

        def refused(sid: str, reader: Any) -> str:
            with pytest.raises(StateRefused) as exc:
                with store.write(engine_state.park_write_modules()) as tx:
                    sessions.park(tx, session=sid, reason="idle", attested_actor=True, env={}, idle_reader=reader, now=10.0)
            return exc.value.code

        for turn in ("not known", "running", "waiting (requires action)", "no prompt open"):
            assert refused("cc-w", _Reader(turn)) == "idle_turn_not_proved"
        for turn in ("not known", "prompt open", "idle"):
            assert refused("agy-w", _Reader(turn)) == "idle_turn_not_proved"
        assert refused("cc-dead", _Reader("idle")) == "idle_turn_not_proved"
        assert refused("ses_oc", _Reader("idle")) == "idle_turn_not_proved"
        assert refused("cc-w", _Reader("idle", warm=True)) == "warm_base_retained"
        assert refused("cc-w", _Reader("idle", stood_down=True)) == "stood_down"
        with pytest.raises(StateRefused) as no_reader:
            with store.write(engine_state.park_write_modules()) as tx:
                sessions.park(tx, session="cc-w", reason="idle", attested_actor=True, env={}, now=10.0)
        assert no_reader.value.code == "invalid_argument"
        with store.write("state") as tx:
            ring, _ = messages.insert_message(tx, key="k-ring", kind="ring", sender="cc-w", to="cc-w", body="r", delivery="steer", wake="at:9999999999")
        assert refused("cc-w", _Reader("idle")) == "waiting_ring"
        with store.write("state") as tx:
            tx.execute("DELETE FROM messages WHERE id = ?", (ring["id"],))
            m, _ = messages.insert_message(tx, key="k-owed", kind="steer", sender="x", to="cc-w", body="b", delivery="steer")
            _mark_passed(tx, m["id"], passed_to="cc-w", passed_seq=1, generation=2)
        assert refused("cc-w", _Reader("idle")) == "owes_work"
        assert store.read("SELECT COUNT(*) n FROM sessions WHERE parked_reason IS NOT NULL")[0]["n"] == 0
    finally:
        store.close()


def test_room_idle_park_reader_exact_claude_and_neon_values(tmp_path, monkeypatch):
    import engine.room as room_mod

    _setup_fake_proc(tmp_path, monkeypatch, live_pids={4242: 77, 5151: 88})
    sessions_dir = tmp_path / "claude-sessions"
    sessions_dir.mkdir()
    monkeypatch.setattr(room_mod, "CLAUDE_SESSIONS_DIR", sessions_dir)
    store = _open_store()
    from engine.warm import schema as warm_schema

    warm_schema.ensure(store)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-w", engine="claude", generation=2, pid=4242, pid_start=77, boot_id="boot-1")
            _seed_session(tx, "agy-w", engine="antigravity", generation=1, pid=5151, pid_start=88, boot_id="boot-1")
        reader = Room(store).idle_park_reader()
        with store.write("state") as tx:
            cc = tx.execute("SELECT * FROM sessions WHERE id = 'cc-w'").fetchone()
            agy = tx.execute("SELECT * FROM sessions WHERE id = 'agy-w'").fetchone()
            assert reader.turn(tx, cc, "alive") == "not known"  # no status file
            (sessions_dir / "4242.json").write_text(json.dumps({"pid": 4242, "procStart": "77", "status": "idle"}), encoding="utf-8")
            assert reader.turn(tx, cc, "alive") == room_mod._read_claude_turn(cc, "alive")
            assert reader.turn(tx, cc, "gone") == "not known"
            assert reader.turn(tx, agy, "alive") == "no prompt open"
            m, _ = messages.insert_message(tx, key="k-agy", kind="steer", sender="x", to="agy-w", body="b", delivery="steer")
            _mark_passed(tx, m["id"], passed_to="agy-w", passed_seq=1, generation=1)
            assert reader.turn(tx, agy, "alive") == "prompt open"
            assert reader.warm_retained(tx, "cc-w", 10.0) is False
            assert reader.stood_down(tx, cc) is False
    finally:
        store.close()


# ---------------------------------------------------------------- unpark


def test_opencode_unpark_gates_while_parked_then_clears_without_birth_rewrite(tmp_path, monkeypatch):
    calls: list = []
    x1: list = []
    _x22_cfg(tmp_path, monkeypatch, calls, x1=x1)
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_oc", role="manager_fork", program="[ap:P10001]")
            tx.execute("UPDATE sessions SET pool = 'kimi', pool_read = '{}', parent = 'ses_mgr' WHERE id = 'ses_oc'")
            _park(tx, "ses_oc", "everyday")
        with store.write(resume_write_modules()) as tx:
            res = sessions.unpark(tx, session="ses_oc", caller="ses_mgr", start_args={"k": 1}, now=10.0)
        assert res == {"session": "ses_oc", "changed": True, "previous_reason": "everyday"}
        gate = [c for c in x1 if c["phase"] == "gate"]
        assert len(gate) == 1 and not [c for c in x1 if c["phase"] == "record"]
        assert gate[0]["mode"] == "resume" and gate[0]["generation"] is None and gate[0]["start_key"] is None
        assert gate[0]["parked_reason_during_gate"] == "everyday"
        assert (gate[0]["role"], gate[0]["parent"], gate[0]["program"]) == ("manager_fork", "ses_mgr", "[ap:P10001]")
        row = store.read("SELECT parked_reason, parked_generation, parked_at, pool, pool_read, generation FROM sessions WHERE id = 'ses_oc'")[0]
        assert tuple(row) == (None, None, None, "kimi", "{}", None)
        # Unparked target: nothing to clear, no gate.
        with store.write(resume_write_modules()) as tx:
            assert sessions.unpark(tx, session="ses_oc", caller="ses_mgr", now=11.0)["changed"] is False
        assert len([c for c in x1 if c["phase"] == "gate"]) == 1
    finally:
        store.close()


def test_unpark_gate_refusal_rolls_back_and_a_set_flag_is_refused(tmp_path, monkeypatch):
    calls: list = []
    _x22_cfg(tmp_path, monkeypatch, calls, x1=[], x1_raise="pool_at_limit")
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_oc")
            _park(tx, "ses_oc", "everyday")
            _seed_session(tx, "ses_flag", close_requested_at=3.0)
            _park(tx, "ses_flag", "everyday")
        with pytest.raises(StateRefused) as exc:
            with store.write(resume_write_modules()) as tx:
                sessions.unpark(tx, session="ses_oc", caller="ses_mgr", now=10.0)
        assert exc.value.code == "pool_at_limit"
        assert store.read("SELECT parked_reason FROM sessions WHERE id = 'ses_oc'")[0]["parked_reason"] == "everyday"
        with pytest.raises(StateRefused) as flag:
            with store.write(resume_write_modules()) as tx:
                sessions.unpark(tx, session="ses_flag", caller="ses_mgr", now=10.0)
        assert flag.value.code == "close_requested"
        assert store.read("SELECT close_requested_at, parked_reason FROM sessions WHERE id = 'ses_flag'")[0]["close_requested_at"] == 3.0
    finally:
        store.close()


def _neon_parked(tx: Any, sid: str, reason: str, **kw: Any) -> None:
    _seed_session(tx, sid, engine="antigravity", generation=3, drained_generation=3, model="google/gemini-4-neon", **kw)
    _park(tx, sid, reason, 3)


def test_next_generation_unparks_in_the_same_tx_and_a_gate_refusal_rolls_back_both(tmp_path, monkeypatch):
    calls: list = []
    x1: list = []
    _x22_cfg(tmp_path, monkeypatch, calls, x1=x1)
    store = _open_store()
    try:
        with store.write("state") as tx:
            _neon_parked(tx, "agy-e", "everyday")
        with store.write(resume_write_modules()) as tx:
            res = sessions.next_generation(tx, session="agy-e", expected_generation=3, boot_id="boot-1", binding_sha256="b" * 64, now=10.0)
        assert res["generation"] == 4
        gate = [c for c in x1 if c["phase"] == "gate"]
        assert len(gate) == 1 and gate[0]["parked_reason_during_gate"] == "everyday" and gate[0]["generation"] == 4
        assert tuple(store.read("SELECT parked_reason, parked_generation, generation FROM sessions WHERE id = 'agy-e'")[0]) == (None, None, 4)
    finally:
        store.close()
    calls2: list = []
    _x22_cfg(tmp_path, monkeypatch, calls2, x1=[], x1_raise="claude_seat_cap_reached")
    store = _open_store()
    try:
        with store.write("state") as tx:
            _neon_parked(tx, "agy-i", "idle")
        with pytest.raises(StateRefused):
            with store.write(resume_write_modules()) as tx:
                sessions.next_generation(tx, session="agy-i", expected_generation=3, boot_id="boot-1", binding_sha256="b" * 64, now=10.0)
        assert tuple(store.read("SELECT parked_reason, generation FROM sessions WHERE id = 'agy-i'")[0]) == ("idle", 3)
    finally:
        store.close()


def test_recovery_admits_idle_parked_held_standing_seat_but_never_everyday(tmp_path, monkeypatch):
    calls: list = []
    _x22_cfg(tmp_path, monkeypatch, calls, x1=[])
    store = _open_store()
    try:
        with store.write("state") as tx:
            _neon_parked(tx, "agy-inbox", "idle", seat="role:inbox", seat_number=1, holds_seat=1)
            _neon_parked(tx, "agy-held", "everyday", seat="role:desk", seat_number=1, holds_seat=1)
            for sid, seat in (("agy-inbox", "role:inbox"), ("agy-held", "role:desk")):
                messages.insert_message(tx, key=f"k-{sid}", kind="steer", sender="x", to=seat, body="b", delivery="queue")
            _seed_session(tx, "agy-crash", engine="antigravity", generation=3, drained_generation=3, seat="role:allocator", seat_number=1, holds_seat=1)
            messages.insert_message(tx, key="k-crash", kind="steer", sender="x", to="role:allocator", body="b", delivery="queue")
        with store.write("state") as tx:
            assert sessions.recovery_work(tx, "agy-inbox", now=1e10)["status"] == "due"
            assert sessions.recovery_work(tx, "agy-crash", now=1e10)["status"] == "none"  # CH-R crash recovery unchanged
        kwargs = dict(expected_generation=3, boot_id="boot-1", binding_sha256="b" * 64, attested_peer="job:oc-session-recover", now=1e10)
        with store.write(resume_write_modules()) as tx:
            assert sessions.next_generation(tx, session="agy-inbox", **kwargs)["generation"] == 4
        assert store.read("SELECT parked_reason FROM sessions WHERE id = 'agy-inbox'")[0]["parked_reason"] is None
        for sid, code in (("agy-held", "parked_everyday"), ("agy-crash", "standing_seat_excluded")):
            with pytest.raises(StateRefused) as exc:
                with store.write(resume_write_modules()) as tx:
                    sessions.next_generation(tx, session=sid, **kwargs)
            assert exc.value.code == code
    finally:
        store.close()


# ---------------------------------------------------------------- request_close purge_sweep, stop


def test_request_close_admits_purge_sweep_only_for_a_stored_everyday_target(tmp_path, monkeypatch):
    calls: list = []
    _x22_cfg(
        tmp_path, monkeypatch, calls,
        extra_actors=(
            '[[non_session_actors]]\nid = "job:oc-history-sweep"\nkind = "job"\nunit = "oc-history-sweep.service"\n'
            'acts = ["own_failure", "purge_sweep"]\n'
        ),
    )
    _setup_cgroup(tmp_path, monkeypatch, "oc-history-sweep")
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_e")
            _park(tx, "ses_e", "everyday")
            _seed_session(tx, "ses_i", engine="antigravity", generation=1)
            _park(tx, "ses_i", "idle", 1)
            _seed_session(tx, "ses_live")
        for sid in ("ses_i", "ses_live"):
            with pytest.raises(StateRefused) as exc:
                with store.write(close_write_modules()) as tx:
                    sessions.request_close(tx, session=sid, attested_actor=True, purge_sweep=True, env={}, now=5.0)
            assert exc.value.code == "not_parked_everyday"
        with store.write(close_write_modules()) as tx:
            res = sessions.request_close(tx, session="ses_e", attested_actor=True, purge_sweep=True, env={}, now=6.0)
        assert res["changed"] is True
        row = store.read("SELECT close_requested_at, close_requested_by, parked_reason FROM sessions WHERE id = 'ses_e'")[0]
        assert tuple(row) == (6.0, "job:oc-history-sweep", "everyday")
        assert any("x6" in c for c in calls)  # the terminal close keeps the existing X6 pending sequence
        # Without the explicit purge_sweep admission the generic 'close' act is still required.
        with pytest.raises(StateRefused) as generic:
            with store.write(close_write_modules()) as tx:
                sessions.request_close(tx, session="ses_live", attested_actor=True, env={}, now=7.0)
        assert generic.value.code == "act_not_listed"
    finally:
        store.close()


def test_stop_done_with_close_on_done_parks_everyday_and_leaves_the_flag_unset(tmp_path, monkeypatch):
    calls: list = []
    _x22_cfg(tmp_path, monkeypatch, calls)
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_cod", close_on_done=1)
            m, _ = messages.insert_message(tx, key="k-cod", kind="steer", sender="ses_cod", to="ses_cod", body="1", delivery="steer")
            _mark_passed(tx, m["id"], passed_to="ses_cod", passed_seq=1)
        res = sessions.stop(store, caller="ses_cod", covers=m["id"], kind="done", env={}, now=200.0)
        assert res["closes"] == [("ses_cod", None)]
        row = store.read("SELECT close_requested_at, parked_reason, parked_at FROM sessions WHERE id = 'ses_cod'")[0]
        assert tuple(row) == (None, "everyday", 200.0)
        assert [c.get("session") for c in calls] == ["ses_cod"] and not any("x6" in c for c in calls)
    finally:
        store.close()


def test_check_caller_and_core_guards_treat_park_as_the_close_semantics_require(tmp_path, monkeypatch):
    calls: list = []
    _x22_cfg(tmp_path, monkeypatch, calls)
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_e")
            _park(tx, "ses_e", "everyday")
            _seed_session(tx, "ses_i", engine="antigravity", generation=1)
            _park(tx, "ses_i", "idle", 1)
        for sid in ("ses_e", "ses_i"):
            with pytest.raises(StateRefused) as exc:
                with store.write("state") as tx:
                    sessions.check_caller(tx, sid, {})
            assert exc.value.code == "caller_parked"
        with store.write("state") as tx:
            assert sessions._holder_cannot_act(tx.execute("SELECT * FROM sessions WHERE id = 'ses_e'").fetchone(), None)
            assert not sessions._holder_cannot_act(tx.execute("SELECT * FROM sessions WHERE id = 'ses_i'").fetchone(), None)
        with pytest.raises(StateRefused) as switch:
            with store.write("state") as tx:
                sessions.begin_opencode_model_switch(tx, session="ses_e", requested_model="openai/gpt-6-sol")
        assert switch.value.code == "close_requested"
    finally:
        store.close()


# ---------------------------------------------------------------- Room's three reads


def test_room_active_logical_open_parked_and_label_reads(tmp_path, monkeypatch):
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "a-active", role="manager_fork")
            _seed_session(tx, "b-idle", engine="antigravity", role="manager_fork", generation=1)
            _seed_session(tx, "c-every", role="manager_fork")
            _seed_session(tx, "d-flag", role="manager_fork", close_requested_at=1.0)
            tx.execute("UPDATE sessions SET parent = 'mgr' WHERE role = 'manager_fork'")
            tx.execute("UPDATE sessions SET label = 'keep' WHERE id = 'b-idle'")
            tx.execute("UPDATE sessions SET label = 'freed' WHERE id = 'c-every'")
            _park(tx, "b-idle", "idle", 1)
            _park(tx, "c-every", "everyday")
        room = Room(store)
        ids = lambda ans: [i["id"] for i in ans["items"]]  # noqa: E731
        assert ids(room.active_sessions(live=False)) == ["a-active"]
        assert ids(room.open_sessions(live=False)) == ["a-active", "b-idle"]
        assert ids(room.parked_sessions(live=False)) == ["b-idle", "c-every"]
        assert ids(room.parked_sessions(reason="everyday", live=False)) == ["c-every"]
        assert ids(room.parked_sessions(engine="antigravity", live=False)) == ["b-idle"]
        page = room.parked_sessions(limit=1, live=False)
        assert ids(page) == ["b-idle"] and ids(room.parked_sessions(limit=1, cursor=page["next_cursor"], live=False)) == ["c-every"]
        assert room.session("b-idle", live=False)["data"]["parked_reason"] == "idle"
        assert room.session_by_label("keep")["data"]["id"] == "b-idle"
        assert room.session_by_label("freed")["ok"] is False
        assert ids(room.open_forks_for_curation("other-primary")) == ["a-active", "b-idle"]
        assert ids(room.open_counted("opencode")) == ["a-active"]
        # Idle keeps its label reserved (unique logical-open index); an everyday-closed label may be reused.
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("state") as tx:
                _seed_session(tx, "e-dup")
                tx.execute("UPDATE sessions SET label = 'keep' WHERE id = 'e-dup'")
        with store.write("state") as tx:
            _seed_session(tx, "f-reuse")
            tx.execute("UPDATE sessions SET label = 'freed' WHERE id = 'f-reuse'")
        # Both open reads remain index solutions, never a sessions scan.
        plan = [r[3] for r in store.read(f"EXPLAIN QUERY PLAN SELECT id FROM sessions WHERE {LOGICAL_OPEN} AND parked_reason IS NULL AND parent = ? AND role = ?", ("mgr", "manager_fork"))]
        assert any("idx_sessions_open_parent_role" in p for p in plan), plan
    finally:
        store.close()


# ---------------------------------------------------------------- F1 / F3 resume-from-parked caps


def test_f1_claude_seat_cap_and_fork_limit_count_active_and_gate_resume_from_parked(tmp_path):
    cfg = _write_cfg(tmp_path, claude_max_seats=1, max_live_manager_forks=1)
    store = _make_store(tmp_path)
    try:
        with store.write(start_write_modules()) as tx:
            sessions.start(tx, core_row=_base_core_row("cc-mgr", role="manager"), preflight=_ok_preflight(cfg))
            sessions.start(tx, core_row=_base_core_row("cc-w1", role="worker"), preflight=_ok_preflight(cfg))
            _park(tx, "cc-w1", "everyday", 1)
        # The parked worker no longer holds a seat: a new counted start is admitted ...
        with store.write(start_write_modules()) as tx:
            sessions.start(tx, core_row=_base_core_row("cc-w2", role="worker"), preflight=_ok_preflight(cfg))
        # ... and resuming the parked one re-checks the cap (counts exclude the parked target itself).
        with pytest.raises(StateRefused) as cap:
            with store.write(resume_write_modules()) as tx:
                sessions.unpark(tx, session="cc-w1", generation=2, preflight=_ok_preflight(cfg), now=10.0)
        assert cap.value.code == "claude_seat_cap_reached" and cap.value.details["sessions"] == ["cc-w2"]
        with store.write("state") as tx:
            _park(tx, "cc-w2", "idle", 1)
        with store.write(resume_write_modules()) as tx:
            assert sessions.unpark(tx, session="cc-w1", generation=2, preflight=_ok_preflight(cfg), now=11.0)["changed"] is True
        # Manager fork limit: an active fork blocks resuming a parked sibling; the parked one itself is excluded.
        cfg_wide = _write_cfg(tmp_path, claude_max_seats=50, max_live_manager_forks=1)
        with store.write("state") as tx:
            _seed_session(tx, "oc-f1", role="manager_fork")
            _seed_session(tx, "oc-f2", role="manager_fork")
            tx.execute("UPDATE sessions SET parent = 'cc-mgr' WHERE id IN ('oc-f1', 'oc-f2')")
            _park(tx, "oc-f2", "everyday")
        with pytest.raises(StateRefused) as fork:
            with store.write(resume_write_modules()) as tx:
                sessions.unpark(tx, session="oc-f2", start_args={"config_path": str(cfg_wide)}, now=12.0)
        assert fork.value.code == "manager_fork_limit_reached" and fork.value.details["sessions"] == ["oc-f1"]
    finally:
        store.close()


def test_f3_pool_gate_counts_active_and_gates_opencode_resume_from_parked():
    store = _make_full_store()
    try:
        caller_check = _seed_primary(store)
        ids = []
        for n in range(4):
            sid = f"ses_k{n}"
            with store.write(start_write_modules()) as tx:
                sessions.start(tx, core_row=_opencode_core_row(sid), caller_check=caller_check, now=100.0 + n)
            ids.append(sid)
        with store.write("state") as tx:
            _park(tx, "ses_k0", "everyday")
        with store.write(start_write_modules()) as tx:
            sessions.start(tx, core_row=_opencode_core_row("ses_k4"), caller_check=caller_check, now=200.0)
        with pytest.raises(StateRefused) as full:
            with store.write(resume_write_modules()) as tx:
                sessions.unpark(tx, session="ses_k0", caller="ses_primary", now=201.0)
        assert full.value.code == "pool_at_limit" and "ses_k0" not in full.value.details["sessions"]
        with store.write("state") as tx:
            _park(tx, "ses_k4", "everyday")
        with store.write(resume_write_modules()) as tx:
            assert sessions.unpark(tx, session="ses_k0", caller="ses_primary", now=202.0)["changed"] is True
        assert store.read("SELECT pool FROM sessions WHERE id = 'ses_k0'")[0]["pool"] == "kimi"
    finally:
        store.close()


def test_real_f5_x22_retires_deadline_rings_once_without_any_history_purge():
    """X22 (filled only by F5) runs the X6 routing-close body on an everyday park; a repeat retires nothing more."""
    store = _make_full_store()
    try:
        caller_check = _seed_primary(store)
        with store.write("state") as tx:
            _seed_session(tx, "ses_w")
            dl, _ = messages.insert_message(tx, key="deadline:ses_w:1", kind="ring", sender="engine", to="ses_primary",
                                            body="deadline", delivery="steer", wake="at:9999999999")
            bg, _ = messages.insert_message(tx, key="base-gone:ses_w:1", kind="ring", sender="engine", to="ses_primary",
                                            body="base gone", delivery="steer", wake="gone:ses_w")
        with store.write(("state", "supervision")) as tx:
            tx.execute(
                "INSERT INTO session_supervision(session, deadline_n, deadline_id, base_gone_id) VALUES ('ses_w', 1, ?, ?)",
                (dl["id"], bg["id"]),
            )
        exts = identity.load_extension_fillers()
        assert [piece for piece, _hook in exts.hooks_for("X22")] == ["F5"]
        with store.write(engine_state.park_write_modules()) as tx:
            res = sessions.park(tx, session="ses_w", reason="everyday", by="ses_primary", env=caller_check["env"], now=50.0)
        assert res["changed"] is True
        returned = lambda: [tuple(r) for r in store.read("SELECT id, state, returned_why FROM messages ORDER BY id")]  # noqa: E731
        after_park = returned()
        assert after_park == [(dl["id"], "returned", "session_closed"), (bg["id"], "returned", "session_closed")]
        assert store.read("SELECT COUNT(*) n FROM purges")[0]["n"] == 0
        with store.write(engine_state.park_write_modules()) as tx:
            assert sessions.park(tx, session="ses_w", reason="everyday", by="ses_primary", env=caller_check["env"], now=60.0)["changed"] is False
            for _piece, hook in exts.hooks_for("X22"):
                hook(tx, session="ses_w", parker="ses_primary", now=70.0)
        assert returned() == after_park
        assert store.read("SELECT COUNT(*) n FROM purges")[0]["n"] == 0
    finally:
        store.close()
