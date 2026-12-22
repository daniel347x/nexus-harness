"""Real-boundary proofs for C0 residual core closures (checkpoints C1–C4).

Covers:
- C1 (U8-P9): ``Store.open(..., create=False)``, ``Store.reader``, ``maintenance_lock_path``,
  ``store_missing`` / ``store_maintenance`` refusals, lock release ordering on ``close()`` and error paths,
  ``PRAGMA auto_vacuum=INCREMENTAL`` on brand-new stores, ``Store.incremental_vacuum()``, ``cutover.apply_7a``,
  and F1 live-store refusal precedence.
- C2 (Step 6): ``STATE_SCHEMA`` v6 partial indexes ``idx_messages_to_wake_id`` and ``idx_sessions_parent_id``,
  ``Room.messages(to=..., wake=...)``, ``Room.sessions_by_parent(...)``, and zero-scan / zero-temp-B-tree plans.
- C3 (Retention): ``oc_engine_retention.py`` 3-step single-module orchestration, fail-closed config independence,
  kernel actor attestation, missing-store CLI exit 4, and ``oc-engine-retention.{service,timer}`` templates.
- C4 (Acts & Registry): ``sessions.start`` ``attested_peer`` & ``require_seat`` atomic Tx-1 hold through
  ``oc_seat.dispatch_two_tx`` and ``oc_step.run_step``, plus ``config/field_ownership.toml`` rows.

All tests run exclusively on ``tmp_path`` and ``Store.memory()`` with zero live-store contact.
"""
from __future__ import annotations

import errno
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import tomllib

import pytest

import oc_client
import oc_engine_retention
import oc_seat
import oc_step
from engine import identity
from engine.alloc import schema as alloc_schema
from engine.login import schema as login_schema
from engine.proxy import schema as proxy_schema
from engine.proxy.store import ProxyStore
from engine.purge import schema as purge_schema
from engine.refusals import schema as refusals_schema
from engine.refusals.store import record_refusal
from engine.room import Room
from engine.state import StateRefused, cutover, programs, schema as state_schema, sessions as state_sessions
from engine.store import (
    SCHEMA_CODE_VERSIONS,
    StaleBuildError,
    Store,
    StoreError,
    WriteRefused,
    maintenance_lock_path,
)
from engine.supervision import schema as supervision_schema

REPO_ROOT = Path(__file__).resolve().parents[1]
PROD_OWNERSHIP = REPO_ROOT / "config" / "field_ownership.toml"


def _make_attested_cgroup(tmp_path: Path, unit: str, monkeypatch: pytest.MonkeyPatch) -> None:
    ns_link = tmp_path / f"ns_{unit}"
    if not ns_link.exists() and not ns_link.is_symlink():
        os.symlink(identity.INIT_CGROUP_NS, ns_link)
    cg_file = tmp_path / f"cg_{unit}"
    cg_file.write_text(f"0::/system.slice/{unit}\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg_file)


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    parent: str | None = None,
    program: str | None = None,
    socket: str | None = None,
    label: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    covered_seq: int = 0,
    started_at: float = 100.0,
    # [ap:40QKKD] rev 5 §2.1: live_state, stop_act_generation, and last_activity_at replace retired close_requested_*.
    live_state: str = "running",
    generation: int | None = None,
    stop_act_generation: int | None = None,
    last_activity_at: float | None = None,
) -> None:
    if generation is None and engine in ("claude", "antigravity"):
        generation = 1
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                generation, seat, seat_number, holds_seat, covered_seq, started_at,
                live_state, stop_act_generation, last_activity_at, program_kind,
                close_on_done, label
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
            (
                sid,
                engine,
                program,
                socket,
                parent,
                role,
                generation,
                seat,
                seat_number,
                holds_seat,
                covered_seq,
                started_at,
                live_state,
                stop_act_generation,
                started_at if last_activity_at is None else last_activity_at,
                "program" if program is not None else "freestanding",
                label,
            ),
        )


def _insert_message(
    store: Store,
    *,
    key: str,
    to: str,
    wake: str = "now",
    state: str = "waiting",
    kind: str = "steer",
    body: str | None = "hello",
    sender: str | None = "ses_sender",
    passed_to: str | None = None,
    passed_seq: int | None = None,
    created_at: float = 1000.0,
    returned_why: str | None = None,
) -> int:
    with store.write("state") as tx:
        cur = tx.execute(
            """INSERT INTO messages (
                key, kind, sender, "to", body, wake, delivery, created_at,
                state, passed_to, passed_seq, returned_why, claims
            ) VALUES (?, ?, ?, ?, ?, ?, 'steer', ?, ?, ?, ?, ?, 0)""",
            (key, kind, sender, to, body, wake, created_at, state, passed_to, passed_seq, returned_why),
        )
        return int(cur.lastrowid)


# ---------------------------------------------------------------------------
# C1 · U8-P9 Store opener & maintenance lock
# ---------------------------------------------------------------------------


def test_store_open_refuses_missing_store(tmp_path: Path) -> None:
    # 1. Missing parent dir: refuses store_missing, creates neither dir nor lockfile.
    missing_parent = tmp_path / "absent_dir" / "engine.sqlite3"
    with pytest.raises(StoreError, match="store_missing"):
        Store.open(missing_parent)
    assert not missing_parent.parent.exists()
    assert not maintenance_lock_path(missing_parent).exists()

    with pytest.raises(StoreError, match="store_missing"):
        Store.reader(missing_parent)
    assert not missing_parent.parent.exists()

    # 2. Existing parent dir with missing DB: refuses store_missing, creates no lockfile or DB.
    existing_dir = tmp_path / "empty_dir"
    existing_dir.mkdir()
    missing_db = existing_dir / "engine.sqlite3"
    with pytest.raises(StoreError, match="store_missing"):
        Store.open(missing_db)
    with pytest.raises(StoreError, match="store_missing"):
        Store.reader(missing_db)
    assert list(existing_dir.iterdir()) == []


def test_store_open_create_true_and_cutover_7a(tmp_path: Path) -> None:
    db_path = tmp_path / "fresh" / "engine.sqlite3"
    expected_lock = Path(f"{db_path.resolve()}.maintenance.lock")
    assert maintenance_lock_path(db_path) == expected_lock
    assert expected_lock.name == "engine.sqlite3.maintenance.lock"

    with Store.open(db_path, create=True) as store:
        assert db_path.exists()
        assert expected_lock.exists()
        # Brand-new store sets PRAGMA auto_vacuum = INCREMENTAL (2).
        assert store.read("PRAGMA auto_vacuum")[0][0] == 2
        store.incremental_vacuum()
        with pytest.raises(StoreError, match="write transaction"):
            with store.write("state"):
                store.incremental_vacuum()
        with pytest.raises(StoreError, match="read_snapshot"):
            with store.read_snapshot():
                store.incremental_vacuum()

    # Subsequent default Store.open(create=False) reopens cleanly.
    with Store.open(db_path) as reopened:
        assert reopened.read("SELECT 1")[0][0] == 1

    # Store.reader refuses incremental_vacuum.
    with Store.reader(db_path) as reader:
        with pytest.raises(WriteRefused):
            reader.incremental_vacuum()

    # Non-bool create is refused.
    with pytest.raises(ValueError, match="create must be a bool"):
        Store.open(db_path, create="yes")  # type: ignore[arg-type]

    # cutover.apply_7a creates a fresh store via create=True; apply_7c refuses missing store.
    fresh_7a = tmp_path / "cutover_fresh" / "engine.sqlite3"
    res = cutover.apply_7a(fresh_7a)
    assert res["versions"]["state"] == 19  # Lifecycle history plus close, stop receipts, and OpenCode stop-act backfill.
    assert fresh_7a.exists()

    missing_7c = tmp_path / "missing_7c" / "engine.sqlite3"
    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-test-c0\n", encoding="utf-8")
    host_db = tmp_path / "host.sqlite3"
    with pytest.raises(StoreError, match="store_missing"):
        cutover.apply_7c(db_path=missing_7c, host_db_path=host_db, boot_id_path=boot_file)


def test_store_open_refuses_during_exclusive_maintenance_lock(tmp_path: Path) -> None:
    db_path = tmp_path / "maint" / "engine.sqlite3"
    with Store.open(db_path, create=True):
        pass
    lock_path = maintenance_lock_path(db_path)

    ex_fd = os.open(lock_path, os.O_RDWR | os.O_CLOEXEC)
    try:
        fcntl.flock(ex_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(StoreError, match="store_maintenance"):
            Store.open(db_path)
        with pytest.raises(StoreError, match="store_maintenance"):
            Store.reader(db_path)

        # Even if DB is temporarily moved aside during restore while LOCK_EX holds, refuse store_maintenance!
        aside = db_path.with_name("engine.sqlite3.before-restore")
        db_path.rename(aside)
        try:
            with pytest.raises(StoreError, match="store_maintenance"):
                Store.open(db_path)
            with pytest.raises(StoreError, match="store_maintenance"):
                Store.reader(db_path)
        finally:
            aside.rename(db_path)
    finally:
        os.close(ex_fd)

    # Releasing LOCK_EX allows both open and reader immediately.
    with Store.open(db_path) as s:
        assert s.read("SELECT 1")[0][0] == 1
    with Store.reader(db_path) as r:
        assert r.read("SELECT 1")[0][0] == 1


def test_reader_takes_maintenance_lock_and_releases_on_close(tmp_path: Path) -> None:
    db_path = tmp_path / "reader_lock" / "engine.sqlite3"
    with Store.open(db_path, create=True) as writer:
        state_schema.ensure(writer)
    lock_path = maintenance_lock_path(db_path)

    def _can_lock_exclusive() -> bool:
        fd = os.open(lock_path, os.O_RDWR | os.O_CLOEXEC)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except OSError as err:
                if isinstance(err, BlockingIOError) or err.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    return False
                raise
        finally:
            os.close(fd)

    assert _can_lock_exclusive() is True

    # Store.reader holds LOCK_SH until close().
    reader = Store.reader(db_path)
    try:
        assert _can_lock_exclusive() is False
    finally:
        reader.close()
    assert _can_lock_exclusive() is True

    # Store.open holds LOCK_SH until close().
    writer = Store.open(db_path)
    try:
        assert _can_lock_exclusive() is False
    finally:
        writer.close()
    assert _can_lock_exclusive() is True

    # Failed Store.reader (StaleBuildError with raise_on_stale=True) releases the lock cleanly.
    raw = sqlite3.connect(db_path)
    try:
        raw.execute("UPDATE engine_schema SET min_reader_version = 999 WHERE name = 'state'")
        raw.commit()
    finally:
        raw.close()
    with pytest.raises(StaleBuildError):
        Store.reader(db_path, raise_on_stale=True)
    assert _can_lock_exclusive() is True


def test_f1_live_store_refusals_precede_maintenance_lock(tmp_path: Path) -> None:
    with pytest.raises(StoreError, match="never under /mnt/"):
        Store.open("/mnt/c/tmp/c0-should-never-touch/engine.sqlite3", create=True)
    live = Path.home() / ".local" / "state" / "opencode-companion" / "engine" / "engine.sqlite3"
    with pytest.raises(StoreError, match="live_store_refused_in_test"):
        Store.open(live, create=False)


# ---------------------------------------------------------------------------
# C2 · Step 6 indexes + Room.messages(to, wake) + Room.sessions_by_parent
# ---------------------------------------------------------------------------


def test_step6_indexes_and_room_messages_to_wake() -> None:
    store = Store.memory()
    try:
        ver = state_schema.ensure(store)
        assert ver == 19  # Lifecycle history plus close, stop receipts, and OpenCode stop-act backfill.
        assert SCHEMA_CODE_VERSIONS["state"] == (19, "kept")

        msg_indexes = {row["name"] for row in store.read("PRAGMA index_list(messages)")}
        sess_indexes = {row["name"] for row in store.read("PRAGMA index_list(sessions)")}
        assert "idx_messages_to_wake_id" in msg_indexes
        assert "idx_sessions_parent_id" in sess_indexes

        w1_a = _insert_message(store, key="k1", to="role:inbox", wake="at:1797370200", state="waiting", created_at=100.0)
        w1_b = _insert_message(store, key="k2", to="role:inbox", wake="at:1797370200", state="passed", created_at=110.0)
        w1_c = _insert_message(store, key="k3", to="role:inbox", wake="at:1797370200", state="returned", returned_why="dropped", created_at=120.0)
        _insert_message(store, key="k4", to="role:inbox", wake="at:1797370500", state="waiting", created_at=130.0)
        _insert_message(store, key="k5", to="role:desk", wake="at:1797370200", state="waiting", created_at=140.0)

        room = Room.over(store)
        # Newest-first returns all states in that exact window.
        res = room.messages(to="role:inbox", wake="at:1797370200", newest=True, limit=2)
        assert res["ok"] is True
        assert [m["id"] for m in res["items"]] == [w1_c, w1_b]
        assert res["has_more"] is True
        page2 = room.messages(
            to="role:inbox", wake="at:1797370200", newest=True, limit=2, cursor=res["next_cursor"]
        )
        assert page2["ok"] is True
        assert [m["id"] for m in page2["items"]] == [w1_a]
        assert page2["has_more"] is False

        # Optional state filter.
        only_waiting = room.messages(to="role:inbox", wake="at:1797370200", state="waiting", newest=False, limit=10)
        assert [m["id"] for m in only_waiting["items"]] == [w1_a]

        # Refusals: wake without to, missing limit, limit > 500.
        assert room.messages(wake="at:1797370200", limit=10)["code"] == "invalid_argument"
        assert room.messages(to="role:inbox", wake="at:1797370200")["code"] == "invalid_argument"
        assert room.messages(to="role:inbox", wake="at:1797370200", limit=501)["code"] == "invalid_argument"

        # EXPLAIN QUERY PLAN: USING INDEX idx_messages_to_wake_id, zero SCAN, zero TEMP B-TREE.
        for sql, args in (
            (
                'SELECT * FROM messages INDEXED BY idx_messages_to_wake_id '
                'WHERE "to" = ? AND wake = ? AND wake IS NOT NULL ORDER BY id DESC LIMIT ?',
                ("role:inbox", "at:1797370200", 11),
            ),
            (
                'SELECT * FROM messages INDEXED BY idx_messages_to_wake_id '
                'WHERE "to" = ? AND wake = ? AND wake IS NOT NULL AND state = ? ORDER BY id ASC LIMIT ?',
                ("role:inbox", "at:1797370200", "waiting", 11),
            ),
        ):
            plans = [r[3] for r in store.read("EXPLAIN QUERY PLAN " + sql, args)]
            assert any("USING INDEX idx_messages_to_wake_id" in p for p in plans), plans
            assert all("SCAN" not in p and "TEMP B-TREE" not in p for p in plans), plans
    finally:
        store.close()


def test_room_sessions_by_parent_open_and_closed_indexed() -> None:
    store = Store.memory()
    try:
        state_schema.ensure(store)
        purge_schema.ensure(store)  # [ap:40QKKD] rev 5 §2.2: Room.sessions_by_parent projects purge_state from purges
        _seed_session(store, "mgr-1", engine="claude", role="manager", seat="role:primary", holds_seat=1)
        _seed_session(
            store, "c-01", engine="claude", role="manager_fork", parent="mgr-1",
            socket="[ap:SCK001]", label="417-a", started_at=101.0,
        )
        _seed_session(
            store, "c-02", engine="claude", role="manager_fork", parent="mgr-1",
            socket="[ap:SCK002]", label="417-b", started_at=102.0,
            # [ap:40QKKD] rev 5 §2.1: stopped-by-act replaces retired close_requested_at/by
            live_state="stopped", generation=1, stop_act_generation=1, last_activity_at=150.0,
        )
        _seed_session(
            store, "c-03", engine="opencode", role="worker", parent="mgr-1",
            socket="[ap:SCK003]", started_at=103.0,
        )
        _seed_session(store, "other-child", engine="claude", role="manager_fork", parent="mgr-2", started_at=104.0)
        _seed_session(store, "no-parent", engine="claude", role="manager_fork", parent=None, started_at=105.0)

        room = Room.over(store)
        # All children (running AND stopped), paged by id ASC.
        p1 = room.sessions_by_parent("mgr-1", limit=2, live=False)
        assert p1["ok"] is True
        assert [s["id"] for s in p1["items"]] == ["c-01", "c-02"]
        assert p1["items"][0]["label"] == "417-a"
        assert p1["items"][0]["socket"] == "[ap:SCK001]"
        assert p1["items"][0]["live_state"] == "running"  # [ap:40QKKD] rev 5 §2.2
        assert p1["items"][1]["live_state"] == "stopped"  # [ap:40QKKD] rev 5 §2.2
        assert p1["items"][1]["ended_by_act"] is True  # [ap:40QKKD] rev 5 §2.2
        assert p1["items"][1]["last_activity_at"] == 150.0  # [ap:40QKKD] rev 5 §2.2
        assert p1["items"][1]["parent"] == "mgr-1"
        assert "process" in p1["items"][0]
        assert p1["has_more"] is True

        p2 = room.sessions_by_parent("mgr-1", limit=2, cursor=p1["next_cursor"], live=False)
        assert p2["ok"] is True
        assert [s["id"] for s in p2["items"]] == ["c-03"]
        assert p2["has_more"] is False

        # Role filter returns both open and closed manager_forks, excluding worker.
        forks = room.sessions_by_parent("mgr-1", role="manager_fork", limit=10, live=False)
        assert forks["ok"] is True
        assert [s["id"] for s in forks["items"]] == ["c-01", "c-02"]

        # Refusals: blank parent, blank role, limit > 500.
        assert room.sessions_by_parent("   ", live=False)["code"] == "invalid_argument"
        assert room.sessions_by_parent("mgr-1", role="", live=False)["code"] == "invalid_argument"
        assert room.sessions_by_parent("mgr-1", limit=501, live=False)["code"] == "invalid_argument"

        # EXPLAIN QUERY PLAN: USING INDEX idx_sessions_parent_id, zero SCAN, zero TEMP B-TREE.
        for sql, args in (
            (
                "SELECT * FROM sessions INDEXED BY idx_sessions_parent_id "
                "WHERE parent = ? AND parent IS NOT NULL ORDER BY id ASC LIMIT ?",
                ("mgr-1", 11),
            ),
            (
                "SELECT * FROM sessions INDEXED BY idx_sessions_parent_id "
                "WHERE parent = ? AND parent IS NOT NULL AND role = ? ORDER BY id ASC LIMIT ?",
                ("mgr-1", "manager_fork", 11),
            ),
        ):
            plans = [r[3] for r in store.read("EXPLAIN QUERY PLAN " + sql, args)]
            assert any("USING INDEX idx_sessions_parent_id" in p for p in plans), plans
            assert all("SCAN" not in p and "TEMP B-TREE" not in p for p in plans), plans
    finally:
        store.close()


# ---------------------------------------------------------------------------
# C3 · job:oc-engine-retention runner & unit pair
# ---------------------------------------------------------------------------


def _seed_retention_store(tmp_path: Path) -> tuple[Path, Store]:
    db_path = tmp_path / "ret" / "engine.sqlite3"
    store = Store.open(db_path, create=True)
    state_schema.ensure(store)
    proxy_schema.ensure(store)
    refusals_schema.ensure(store)
    return db_path, store


def test_oc_engine_retention_end_to_end_three_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _make_attested_cgroup(tmp_path, "oc-engine-retention.service", monkeypatch)
    cfg = tmp_path / ".oc_config.json"
    cfg.write_text(
        json.dumps({"message_body_retention_days": 7, "proxy_exchange_retention_days": 14}),
        encoding="utf-8",
    )
    now = 1_800_000_000.0
    old_ts = now - 10 * 86400.0
    very_old_ts = now - 40 * 86400.0
    young_ts = now - 2 * 86400.0

    _db_path, store = _seed_retention_store(tmp_path)
    try:
        _seed_session(store, "ses_cov", covered_seq=5)
        _seed_session(store, "ses_uncov", covered_seq=0)

        # Messages: 1 old covered passed (DROP), 1 old returned (DROP),
        # 1 old uncovered passed (KEEP), 1 old waiting (KEEP), 1 young covered passed (KEEP).
        m_drop_passed = _insert_message(
            store, key="m:drop-p", to="ses_cov", state="passed", passed_to="ses_cov", passed_seq=3,
            body="old covered body", created_at=old_ts,
        )
        m_drop_ret = _insert_message(
            store, key="m:drop-r", to="ses_cov", state="returned", returned_why="dropped",
            body="old returned body", created_at=old_ts,
        )
        m_keep_uncov = _insert_message(
            store, key="m:keep-u", to="role:inbox", state="passed", passed_to="ses_uncov", passed_seq=1,
            body="uncovered must stay", created_at=old_ts,
        )
        m_keep_wait = _insert_message(
            store, key="m:keep-w", to="ses_cov", state="waiting",
            body="waiting must stay", created_at=old_ts,
        )
        m_keep_young = _insert_message(
            store, key="m:keep-y", to="ses_cov", state="passed", passed_to="ses_cov", passed_seq=4,
            body="young must stay", created_at=young_ts,
        )

        # Proxy exchanges: 1 aged (>14d, DELETE), 1 young (KEEP).
        ProxyStore.record_forwarded(store, exchange_id="px:old:1", route="openai", forwarded_at=very_old_ts)
        ProxyStore.complete_exchange(store, exchange_id="px:old:1", http_status=200, stream_outcome="normal_end", ended_at=very_old_ts + 1)
        ProxyStore.record_forwarded(store, exchange_id="px:young:1", route="openai", forwarded_at=young_ts)

        # Refusals: 1 aged (>30d, DELETE), 1 young (KEEP).
        r_old = record_refusal(store, act="start", code="x11_refused", at=very_old_ts)
        r_young = record_refusal(store, act="start", code="x11_refused", at=young_ts)
        assert r_old is not None and r_young is not None

        rc = oc_engine_retention.main(
            ["--config", str(cfg), "--json"],
            store=store,
            env={},
            now=now,
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is True
        assert payload["steps"]["message_bodies"]["dropped"] == 2
        assert payload["steps"]["message_bodies"]["vacuumed"] is True
        assert payload["steps"]["proxy_exchanges"]["deleted"] == 1
        assert payload["steps"]["refusals_events"]["deleted"] == 1

        by_id = {r["id"]: r for r in store.read("SELECT id, body, body_dropped_at FROM messages")}
        assert by_id[m_drop_passed]["body"] is None and by_id[m_drop_passed]["body_dropped_at"] == now
        assert by_id[m_drop_ret]["body"] is None and by_id[m_drop_ret]["body_dropped_at"] == now
        assert by_id[m_keep_uncov]["body"] == "uncovered must stay"
        assert by_id[m_keep_wait]["body"] == "waiting must stay"
        assert by_id[m_keep_young]["body"] == "young must stay"

        assert [r["exchange_id"] for r in store.read("SELECT exchange_id FROM proxy_exchanges")] == ["px:young:1"]
        assert [r["id"] for r in store.read("SELECT id FROM refusals_events")] == [r_young["id"]]
        # AUTOINCREMENT monotonicity preserved.
        r_next = record_refusal(store, act="start", code="after_prune", at=now)
        assert r_next is not None and r_next["id"] > r_young["id"]
    finally:
        store.close()


def test_oc_engine_retention_fail_closed_independent_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _make_attested_cgroup(tmp_path, "oc-engine-retention.service", monkeypatch)
    now = 1_800_000_000.0
    very_old = now - 40 * 86400.0

    # 1. Missing message_body_retention_days: message_bodies refuses (0 dropped), proxy & refusals still run, exit 4.
    cfg1 = tmp_path / "cfg1.json"
    cfg1.write_text(json.dumps({"proxy_exchange_retention_days": 14}), encoding="utf-8")
    _, store1 = _seed_retention_store(tmp_path / "s1")
    try:
        m1 = _insert_message(store1, key="m:1", to="s", state="returned", returned_why="dropped", body="keep", created_at=very_old)
        ProxyStore.record_forwarded(store1, exchange_id="px:1", route="openai", forwarded_at=very_old)
        record_refusal(store1, act="start", code="old", at=very_old)

        rc = oc_engine_retention.main(["--config", str(cfg1), "--json"], store=store1, env={}, now=now)
        assert rc == 4
        captured = capsys.readouterr()
        out = json.loads(captured.out)
        assert out["ok"] is False
        assert out["steps"]["message_bodies"]["ok"] is False
        assert out["steps"]["message_bodies"]["code"] == "config_key_missing"
        assert out["steps"]["proxy_exchanges"]["ok"] is True and out["steps"]["proxy_exchanges"]["deleted"] == 1
        assert out["steps"]["refusals_events"]["ok"] is True and out["steps"]["refusals_events"]["deleted"] == 1
        assert "REFUSED: message_bodies: config_key_missing:" in captured.err
        assert store1.read("SELECT body FROM messages WHERE id = ?", (m1,))[0]["body"] == "keep"
    finally:
        store1.close()

    # 2. Missing proxy_exchange_retention_days: proxy refuses (0 deleted), message_bodies & refusals still run, exit 4.
    cfg2 = tmp_path / "cfg2.json"
    cfg2.write_text(json.dumps({"message_body_retention_days": 7}), encoding="utf-8")
    _, store2 = _seed_retention_store(tmp_path / "s2")
    try:
        m2 = _insert_message(store2, key="m:2", to="s", state="returned", returned_why="dropped", body="dropme", created_at=very_old)
        ProxyStore.record_forwarded(store2, exchange_id="px:2", route="openai", forwarded_at=very_old)
        record_refusal(store2, act="start", code="old", at=very_old)

        rc = oc_engine_retention.main(["--config", str(cfg2), "--json"], store=store2, env={}, now=now)
        assert rc == 4
        captured = capsys.readouterr()
        out = json.loads(captured.out)
        assert out["steps"]["message_bodies"]["ok"] is True and out["steps"]["message_bodies"]["dropped"] == 1
        assert out["steps"]["proxy_exchanges"]["ok"] is False
        assert out["steps"]["refusals_events"]["ok"] is True and out["steps"]["refusals_events"]["deleted"] == 1
        assert store2.read("SELECT body FROM messages WHERE id = ?", (m2,))[0]["body"] is None
        assert len(store2.read("SELECT exchange_id FROM proxy_exchanges")) == 1
    finally:
        store2.close()


def test_oc_engine_retention_refuses_unattested_and_missing_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = tmp_path / "cfg.json"
    cfg.write_text(
        json.dumps({"message_body_retention_days": 7, "proxy_exchange_retention_days": 14}),
        encoding="utf-8",
    )
    # Wrong unit cgroup -> all 3 steps refuse, zero drops, exit 4.
    _make_attested_cgroup(tmp_path, "oc-engine-daily.service", monkeypatch)
    _, store = _seed_retention_store(tmp_path)
    try:
        now = 1_800_000_000.0
        m1 = _insert_message(store, key="m:unatt", to="s", state="returned", returned_why="dropped", body="safe", created_at=now - 40 * 86400)
        rc = oc_engine_retention.main(["--config", str(cfg), "--json"], store=store, env={}, now=now)
        assert rc == 4
        out = json.loads(capsys.readouterr().out)
        assert all(not step["ok"] for step in out["steps"].values())
        assert store.read("SELECT body FROM messages WHERE id = ?", (m1,))[0]["body"] == "safe"
    finally:
        store.close()

    # Missing DB file -> CLI exits 4 with store_missing and creates nothing.
    missing_db = tmp_path / "nope" / "engine.sqlite3"
    rc = oc_engine_retention.main(["--store", str(missing_db), "--config", str(cfg)], env={})
    assert rc == 4
    assert "store_missing" in capsys.readouterr().err
    assert not missing_db.exists()


def test_oc_engine_retention_systemd_units() -> None:
    svc = (REPO_ROOT / "scripts" / "systemd" / "oc-engine-retention.service").read_text(encoding="utf-8")
    tmr = (REPO_ROOT / "scripts" / "systemd" / "oc-engine-retention.timer").read_text(encoding="utf-8")
    assert "ConditionPathExists=!/var/lib/oc-tripwire/halt.lock" in svc
    assert 'ExecStart=/bin/bash "@OC_SH@" engine_retention' in svc
    assert 'ExecStopPost=/bin/bash "@OC_SH@" engine stopped' in svc
    assert "# 2026-12-15: no measured runs yet; 3600 s floor; Dan [ap:ERSQ0A]\nTimeoutStartSec=3600" in svc
    assert "# 2026-12-15: no measured runs yet; 3600 s floor; Dan [ap:ERSQ0A]\nTimeoutStopSec=3600" in svc
    assert "OnCalendar=daily" in tmr
    assert "Persistent=false" in tmr


# ---------------------------------------------------------------------------
# C4 · sessions.start attested_peer & require_seat + config/field_ownership.toml
# ---------------------------------------------------------------------------


def test_sessions_start_attested_peer_and_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Build a private ownership TOML with zero extension fillers so core start runs standalone cleanly,
    # including job:oc-standing-recover (standing_recover), job:oc-optimizer (scheduled_start),
    # job:oc-payload-proxy (no start act), and app:oc-manager-app (app, not job).
    custom_toml = tmp_path / "ownership.toml"
    custom_toml.write_text(
        """
extension_fillers = []
message_key_families = []

[[non_session_actors]]
id = "job:oc-standing-recover"
kind = "job"
unit = "oc-standing-recover.service"
acts = ["own_failure", "notice", "standing_recover"]

[[non_session_actors]]
id = "job:oc-optimizer"
kind = "job"
unit = "oc-optimizer.service"
acts = ["own_failure", "notice", "scheduled_start", "close"]

[[non_session_actors]]
id = "job:oc-payload-proxy"
kind = "job"
unit = "oc-payload-proxy.service"
acts = []

[[non_session_actors]]
id = "app:oc-manager-app"
kind = "app"
unit = "oc-manager-app.service"
acts = ["own_failure", "mail", "resume"]
""".lstrip(),
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", custom_toml)

    store = Store.memory()
    try:
        state_schema.ensure(store)

        # 1. standing_recover peer succeeds and records started_by_job.
        with store.write("state") as tx:
            res1 = state_sessions.start(
                tx,
                core_row={
                    "id": "ses_peer_1",
                    "engine": "opencode",
                    "role": "inbox",
                    "program": None,
                    "program_kind": "freestanding",
                    "parent": None,
                    "close_on_done": 0,
                },
                attested_peer="job:oc-standing-recover",
                now=500.0,
            )
            assert res1["refused"] is False
        assert store.read("SELECT started_by_job FROM sessions WHERE id = 'ses_peer_1'")[0]["started_by_job"] == "job:oc-standing-recover"

        # 2. scheduled_start peer succeeds and records started_by_job.
        with store.write("state") as tx:
            res2 = state_sessions.start(
                tx,
                core_row={
                    "id": "ses_peer_2",
                    "engine": "opencode",
                    "role": "worker",
                    "program": None,
                    "program_kind": "freestanding",
                    "parent": None,
                    "close_on_done": 1,
                },
                attested_peer="job:oc-optimizer",
                now=501.0,
            )
            assert res2["refused"] is False
        assert store.read("SELECT started_by_job FROM sessions WHERE id = 'ses_peer_2'")[0]["started_by_job"] == "job:oc-optimizer"

        # 3. Non-null parent refused.
        with pytest.raises(StateRefused) as err_parent:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row={
                        "id": "ses_peer_bad_parent",
                        "engine": "opencode",
                        "role": "worker",
                        "program": None,
                        "program_kind": "freestanding",
                        "parent": "ses_peer_1",
                        "close_on_done": 1,
                    },
                    attested_peer="job:oc-optimizer",
                )
        assert err_parent.value.code == "invalid_argument"

        # 4. Unlisted start act refused (act_not_listed).
        with pytest.raises(StateRefused) as err_act:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row={
                        "id": "ses_peer_no_act",
                        "engine": "opencode",
                        "role": "worker",
                        "program": None,
                        "program_kind": "freestanding",
                        "parent": None,
                        "close_on_done": 1,
                    },
                    attested_peer="job:oc-payload-proxy",
                )
        assert err_act.value.code == "act_not_listed"

        # 5. Non-job prefix or unlisted job refused.
        with pytest.raises(StateRefused) as err_prefix:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row={
                        "id": "ses_peer_app",
                        "engine": "opencode",
                        "role": "worker",
                        "program": None,
                        "program_kind": "freestanding",
                        "parent": None,
                        "close_on_done": 1,
                    },
                    attested_peer="app:oc-manager-app",
                )
        assert err_prefix.value.code == "invalid_argument"

        with pytest.raises(StateRefused) as err_unlisted:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row={
                        "id": "ses_peer_unknown",
                        "engine": "opencode",
                        "role": "worker",
                        "program": None,
                        "program_kind": "freestanding",
                        "parent": None,
                        "close_on_done": 1,
                    },
                    attested_peer="job:oc-no-such-job",
                )
        assert err_unlisted.value.code == "no_authority"

        # 6. Mutual exclusion with attested_job_start and caller_check.
        with pytest.raises(StateRefused) as err_mux1:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row={
                        "id": "ses_mux1",
                        "engine": "opencode",
                        "role": "worker",
                        "program": None,
                        "program_kind": "freestanding",
                        "parent": None,
                        "close_on_done": 1,
                    },
                    attested_job_start=True,
                    attested_peer="job:oc-optimizer",
                )
        assert err_mux1.value.code == "invalid_argument"

        with pytest.raises(StateRefused) as err_mux2:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row={
                        "id": "ses_mux2",
                        "engine": "opencode",
                        "role": "worker",
                        "program": None,
                        "program_kind": "freestanding",
                        "parent": None,
                        "close_on_done": 1,
                    },
                    caller_check={"caller": "ses_peer_1", "env": {"OPENCODE_SESSION_ID": "ses_peer_1"}},
                    attested_peer="job:oc-optimizer",
                )
        assert err_mux2.value.code == "invalid_argument"
    finally:
        store.close()


def test_sessions_start_require_seat_atomic_tx1_and_oc_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store.memory()
    try:
        state_schema.ensure(store)
        purge_schema.ensure(store)
        supervision_schema.ensure(store)
        login_schema.ensure(store)
        alloc_schema.ensure(store)
        refusals_schema.ensure(store)
        _seed_session(
            store, "ses_cond", engine="opencode", role="conductor", program="[ap:PRG1]",
            seat="program:[ap:PRG1]", seat_number=1, holds_seat=1,
        )
        _seed_session(store, "ses_other", engine="opencode", role="worker", program="[ap:PRG1]", holds_seat=0)
        with store.write("state") as tx:
            programs.birth(
                tx,
                id="[ap:PRG1]",
                kind="full",
                title="Require seat test",
                started_by="ses_cond",
                excluded_families=[],
                env={"OPENCODE_SESSION_ID": "ses_cond"},
                now=100.0,
            )

        # 1. require_seat without caller_check -> invalid_argument.
        with pytest.raises(StateRefused) as err_no_caller:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row={
                        "id": "ses_w_bad",
                        "engine": "opencode",
                        "role": "worker",
                        "program": "[ap:PRG1]",
                        "program_kind": "program",
                        "parent": None,
                        "close_on_done": 1,
                    },
                    require_seat="program:[ap:PRG1]",
                )
        assert err_no_caller.value.code == "invalid_argument"

        # 2. Non-holder caller refuses not_holder atomically inside Tx 1 with zero rows written.
        before_n = store.read("SELECT COUNT(*) AS n FROM sessions")[0]["n"]
        with pytest.raises(StateRefused) as err_not_holder:
            with store.write("state") as tx:
                state_sessions.start(
                    tx,
                    core_row={
                        "id": "ses_w_denied",
                        "engine": "opencode",
                        "role": "worker",
                        "program": "[ap:PRG1]",
                        "program_kind": "program",
                        "parent": "ses_other",
                        "close_on_done": 1,
                    },
                    caller_check={"caller": "ses_other", "env": {"OPENCODE_SESSION_ID": "ses_other"}},
                    require_seat="program:[ap:PRG1]",
                )
        assert err_not_holder.value.code == "not_holder"
        assert store.read("SELECT COUNT(*) AS n FROM sessions")[0]["n"] == before_n

        # 3. oc_seat.dispatch_two_tx & oc_step.run_step refuse not_holder inside Tx 1 when seat is lost mid-dispatch.
        catalog = {
            "models": {"openai/gpt-6-sol": {"family": "openai"}},
            "rules": {},
            "providers": {"openai": {"family": "openai"}},
            "families": {"openai": {"pool": "openai"}},
        }
        room = Room.over(store)
        created_n = 0

        def create_and_lose_seat(**_kwargs):
            nonlocal created_n
            created_n += 1
            with store.write("state") as tx:
                tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'ses_cond'")
            return {"id": f"ses_raced_{created_n}"}

        monkeypatch.setattr(oc_client, "oc_create_session", create_and_lose_seat)
        monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *args, **kwargs: (204, None))
        res = oc_step.run_step(
            "[ap:PRG1]",
            return_ap="[ap:RET1]",
            jobs=[{"key": "j1", "agent": "sol61", "model": "openai/gpt-6-sol", "socket": "[ap:SCK1]"}],
            store=store,
            room=room,
            catalog=catalog,
            env={"OPENCODE_SESSION_ID": "ses_cond"},
            now=200.0,
        )
        assert res["jobs"][0]["status"] == "refused"
        assert res["jobs"][0]["code"] == "not_holder"
        assert store.read("SELECT COUNT(*) AS n FROM sessions")[0]["n"] == before_n
        assert room.message_by_key("step:[ap:RET1]:j1")["ok"] is False
    finally:
        store.close()


def test_field_ownership_c0_registrations_and_halt_class() -> None:
    raw = tomllib.loads(PROD_OWNERSHIP.read_text(encoding="utf-8"))
    actors = {a["id"]: a for a in raw["non_session_actors"]}
    units = {u["unit"]: u for u in raw["units"]}

    # Preserve every existing App act; [ap:BIVE2U] rev 8 adds explicit away_control.
    assert actors["app:oc-manager-app"] == {
        "id": "app:oc-manager-app",
        "kind": "app",
        "unit": "oc-manager-app.service",
        "acts": [
            "own_failure",
            "mail",
            "close",
            "seal",
            "reopen",
            "pause",
            "pairing",
            "new_manager",
            "interrupt",
            "account_default",
            "account_switch",
            "login_renewal",
            "chatgpt_switch",
            "effort",
            "resume",
            "note_writer",
            "open_neon_gate",
            "desk_escalate",  # [ap:40QKKD] rev 5 §3.1/§5.6: App Close Desk escalation act
            "away_control",
        ],
    }
    assert units["oc-manager-app.service"] == {
        "unit": "oc-manager-app.service",
        "owner_unit": "unit9",
        "manager": "system",
        "class": "continuous_service",
    }
    assert units["oc-engine-retention.service"] == {
        "unit": "oc-engine-retention.service",
        "owner_unit": "unit2",
        "manager": "system",
        "class": "timer_job",
        "timer": "oc-engine-retention.timer",
        "halt_class": "pause",
    }
    assert units["oc-upgrade-watch.service"]["halt_class"] == "run"
    # U6-P15 contingency (15-s15:161): usage-db-sample stays 'pause' while oc_usage_wake.py remains on base.
    expected_usage_halt = "pause" if (REPO_ROOT / "scripts" / "oc_usage_wake.py").exists() else "run"
    assert units["usage-db-sample.service"]["halt_class"] == expected_usage_halt
