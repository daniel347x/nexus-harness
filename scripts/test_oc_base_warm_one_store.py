"""Unit 3 F7 LOCK [ap:1GR8BN] & X-12 registry tests: engine/warm/schema.py, oc_base_warm.py, and systemd templates."""
from __future__ import annotations

import hashlib
import inspect
import json
import math
from pathlib import Path
import sqlite3
import sys
from typing import Any

import pytest

_SCRIPTS_DIR = Path(__file__).resolve().parent
_SCRIPTS = str(_SCRIPTS_DIR)
_REPO_ROOT = _SCRIPTS_DIR.parent
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from engine import identity  # noqa: E402
from engine.purge.schema import ensure as ensure_purge  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused  # noqa: E402
from engine.state.schema import ensure as ensure_state  # noqa: E402
from engine.store import SCHEMA_CODE_VERSIONS, Store, WriteRefused  # noqa: E402
from engine.warm import SCHEMA_NAME, WARM_SCHEMA, ensure as ensure_warm  # noqa: E402
import native_surface  # noqa: E402
import oc_base_warm  # noqa: E402
import oc_tripwire  # noqa: E402


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _insert_program(store: Store, pid: str, *, lifecycle: str | None = "open", kind: str = "full") -> None:
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs (id, kind, lifecycle) VALUES (?, ?, ?)",
            (pid, kind, lifecycle),
        )


def _insert_session(store: Store, sid: str, **cols: Any) -> None:
    row: dict[str, Any] = {
        "id": sid,
        "engine": "claude",
        "role": "worker",
        "generation": 1,
        "binding_sha256": _sha256(f"bind-{sid}"),
        "holds_seat": 0,
        "covered_seq": 0,
        "close_on_done": 0,
        # [ap:40QKKD] rev 5 §2.1: live_state='running' replaces retired close_requested_at IS NULL.
        "live_state": "running",
        **cols,
    }
    names = list(row.keys())
    with store.write("state") as tx:
        tx.execute(
            f"INSERT INTO sessions ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
            tuple(row[k] for k in names),
        )


def _caller_env(sid: str, *, engine: str = "claude", generation: int = 1, binding: str | None = None) -> dict[str, str]:
    tok = f"bind-{sid}" if binding is None else binding
    if engine == "claude":
        return {
            "CC_CONTEXT_EXECUTION_ID": sid,
            "CC_CONTEXT_GENERATION": str(generation),
            "CC_CONTEXT_BINDING": tok,
        }
    if engine == "antigravity":
        return {
            "AGY_CONTEXT_EXECUTION_ID": sid,
            "AGY_CONTEXT_GENERATION": str(generation),
            "AGY_CONTEXT_BINDING": tok,
        }
    return {"OPENCODE_SESSION_ID": sid}


def _attest_unit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unit: str = "oc-base-warm") -> None:
    cg = tmp_path / f"{unit}.cgroup"
    cg.write_text(f"0::/system.slice/{unit}.service\n", encoding="utf-8")
    ns = tmp_path / f"{unit}.ns"
    if ns.is_symlink() or ns.exists():
        ns.unlink()
    ns.symlink_to(identity.INIT_CGROUP_NS)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns)


class _ExplodingHost:
    @property
    def socket_path(self) -> str:
        raise AssertionError("oc_base_warm must never read host.socket_path")

    def call(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"oc_base_warm must never call host ({args!r}, {kwargs!r})")


def test_warm_schema_creates_warm_bases_and_enforces_module_ownership(tmp_path: Path):
    assert SCHEMA_NAME == "warm"
    assert SCHEMA_CODE_VERSIONS["warm"][1] == "kept"
    assert len(WARM_SCHEMA) == 2

    baton_tables = (
        "prog_bookkeeping_meta",
        "prog_bookkeeping_reclaim",
        "prog_bookkeeping_rows",
        "prog_conductor_items",
        "prog_conductor_state",
        "prog_ledger_items",
        "prog_operation_journals",
    )
    for step in WARM_SCHEMA:
        for stmt in step:
            lower = stmt.lower()
            assert "default " not in lower
            assert "foreign key" not in lower
            assert "trigger" not in lower
            for baton in baton_tables:
                assert baton not in lower

    db_path = tmp_path / "warm-schema.sqlite3"
    store = Store.open(db_path, create=True)
    try:
        ensure_state(store)
        assert ensure_warm(store) == 2
        assert ensure_warm(store) == 2  # idempotent

        cols = list(store.read("PRAGMA table_info(warm_bases)"))
        assert [c["name"] for c in cols] == [
            "session", "max_age", "until", "set_by", "released_at", "released_by",
        ]
        assert all(c["dflt_value"] is None for c in cols)

        idx_rows = list(
            store.read(
                "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'warm_bases' "
                "AND name = 'idx_warm_bases_active_until'"
            )
        )
        assert len(idx_rows) == 1
        assert "WHERE released_at IS NULL" in idx_rows[0]["sql"]

        # Store.write("warm") admits warm_bases and refuses state tables.
        with store.write("warm") as tx:
            tx.execute(
                "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                "VALUES ('cc-1', 28800.0, 30000.0, 'cc-caller', NULL, NULL)"
            )
        with pytest.raises(WriteRefused):
            with store.write("warm") as tx:
                tx.execute(
                    "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done) "
                    "VALUES ('cc-bad', 'claude', 'worker', 0, 0, 0)"
                )
        with pytest.raises(WriteRefused):
            with store.write("warm") as tx:
                tx.execute(
                    "INSERT INTO messages (key, kind, sender, \"to\", delivery, created_at, state, claims, wake) "
                    "VALUES ('k', 'notice', 'engine', 'role:primary', 'steer', 1.0, 'waiting', 0, 'now')"
                )

        # CHECK constraints reject invalid combinations.
        bad_rows = [
            ("   ", 100.0, 200.0, "cc-c", None, None),          # blank session
            ("cc-2", 0.0, 200.0, "cc-c", None, None),           # max_age <= 0
            ("cc-3", -5.0, 200.0, "cc-c", None, None),          # negative max_age
            ("cc-4", 100.0, 200.0, None, None, None),           # until without set_by
            ("cc-5", 100.0, None, "cc-c", None, None),          # set_by without until
            ("cc-6", None, 200.0, "cc-c", None, None),          # until without max_age
            ("cc-7", None, None, None, 100.0, None),            # released_at without released_by
            ("cc-8", None, None, None, None, "cc-c"),           # released_by without released_at
            ("cc-9", None, None, None, None, None),             # neither until nor released_at
        ]
        for vals in bad_rows:
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("warm") as tx:
                    tx.execute(
                        "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        vals,
                    )
    finally:
        store.close()

    # Current Store.reader is a no-op on ensure_warm.
    reader = Store.reader(db_path)
    try:
        assert ensure_warm(reader) == 2
    finally:
        reader.close()


def test_no_private_registry_or_flock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    forbidden_attrs = (
        "state_root", "_locked", "_read", "_write", "retain_wait",
        "release_wait", "_call_time", "NOT_APPLICABLE",
    )
    for name in forbidden_attrs:
        assert not hasattr(oc_base_warm, name), f"unexpected legacy attribute: {name}"

    source = inspect.getsource(oc_base_warm)
    for token in (
        "fcntl", "OC_BASE_WARM_DIR", "config.json", "state_root",
        "_locked", "retain_wait", "release_wait", "_call_time", "cache_at",
    ):
        assert token not in source, f"forbidden token in oc_base_warm.py: {token}"

    db_dir = tmp_path / "store"
    db_dir.mkdir()
    store = Store.open(db_dir / "engine.sqlite3", create=True)
    _attest_unit(monkeypatch, tmp_path)
    try:
        ensure_state(store)
        # [ap:40QKKD] rev 5 §2.2: Room.session/Room.seat_holders read purges.
        ensure_purge(store)
        ensure_warm(store)
        _insert_session(store, "cc-caller")
        _insert_session(store, "cc-base")
        env = _caller_env("cc-caller")

        oc_base_warm.arm("cc-base", store=store, env=env, now=1000.0)
        oc_base_warm.tick_one("cc-base", store=store, env={}, now=1000.0, out=lambda _s: None)
        oc_base_warm.status(store=store, now=1001.0)
        oc_base_warm.release("cc-base", store=store, env=env, now=1002.0)

        # Only engine.sqlite3* files and Store's CH-F3-1 state.wake doorbell exist under db_dir; zero JSON or flock files.
        extras = [
            p.name
            for p in db_dir.iterdir()
            if not p.name.startswith("engine.sqlite3") and p.name != "state.wake"
        ]
        assert extras == []
    finally:
        store.close()


def test_no_host_poll_or_receipt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    source = inspect.getsource(oc_base_warm)
    for forbidden in (
        "oc_backend", "oc_claude", "oc_seal_ledger", "ProgramCards",
        "capture_fork_account", "quota_guard", "only_if_idle", "host.call", "oc_common",
    ):
        assert forbidden not in source, f"forbidden legacy reference in oc_base_warm.py: {forbidden}"

    store = Store.memory()
    _attest_unit(monkeypatch, tmp_path)
    try:
        ensure_state(store)
        # [ap:40QKKD] rev 5 §2.2: Room.session reads purges.
        ensure_purge(store)
        ensure_warm(store)
        _insert_session(store, "cc-caller")
        _insert_session(store, "cc-src")
        _insert_session(store, "cc-child")
        env = _caller_env("cc-caller")
        host = _ExplodingHost()

        res = oc_base_warm.register_start(
            host,
            "cc-child",
            fork_from="cc-src",
            labels={"fork_source": "conductor"},
            program="[ap:IGNORED]",
            owner="ignored",
            out=lambda _s: None,
            store=store,
            env=env,
            now=2000.0,
        )
        assert res is not None and res["session"] == "cc-src"
        tick_res = oc_base_warm.tick_one("cc-src", store=store, env={}, now=2000.0, out=lambda _s: None)
        assert tick_res["sent"] is True
        assert oc_base_warm.status(store=store, now=2010.0)[0]["session"] == "cc-src"
    finally:
        store.close()


def test_retained_and_due_from_the_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = Store.memory()
    _attest_unit(monkeypatch, tmp_path)
    try:
        ensure_state(store)
        # [ap:40QKKD] rev 5 §2.2: Room.session reads purges.
        ensure_purge(store)
        ensure_warm(store)
        _insert_program(store, "[ap:PRG001]", lifecycle="open")
        _insert_program(store, "[ap:PRG002]", lifecycle="sealed")
        _insert_program(store, "[ap:PRG003]", lifecycle=None)

        _insert_session(store, "cc-caller")
        # Null context_at never skips (rev 38d LOCK [ap:1GR8BN] §5.8.2).
        _insert_session(store, "cc-base", program="[ap:PRG001]", context_at=None)
        _insert_session(store, "cc-sealed", program="[ap:PRG002]")
        _insert_session(store, "cc-norec", program="[ap:PRG003]")
        _insert_session(store, "cc-missing-prog", program="[ap:PRG999]")
        # [ap:40QKKD] rev 5 §2.1: live_state='stopped' replaces retired close_requested_at.
        _insert_session(store, "cc-closed", program="[ap:PRG001]", live_state="stopped")
        _insert_session(
            store,
            "cc-cond",
            role="conductor",
            program="[ap:PRG001]",
            seat="program:[ap:PRG001]",
            seat_number=1,
            holds_seat=1,
        )

        env = _caller_env("cc-caller")
        t0 = 10_000.0

        # Arm cc-base, cc-sealed, cc-norec, cc-missing-prog.
        oc_base_warm.arm("cc-base", store=store, env=env, now=t0)
        oc_base_warm.arm("cc-sealed", store=store, env=env, now=t0)
        oc_base_warm.arm("cc-norec", store=store, env=env, now=t0)
        oc_base_warm.arm("cc-missing-prog", store=store, env=env, now=t0)

        # (a) First tick_one queues ONE notice via Mail.send with exact fields & zero supersedes.
        r1 = oc_base_warm.tick_one("cc-base", store=store, env={}, now=t0, out=lambda _s: None)
        assert r1["retained"] is True
        assert r1["due"] is True
        assert r1["sent"] is True
        assert r1["created"] is True
        assert r1["message_key"] == "warm:cc-base:0"
        m1_id = r1["message_id"]
        assert isinstance(m1_id, int) and m1_id > 0

        room = Room.over(store)
        msg1 = room.message(m1_id)["data"]
        assert msg1["sender"] == "job:oc-base-warm"
        assert msg1["kind"] == "notice"
        assert msg1["delivery"] == "queue"
        assert msg1["wake"] == "now"
        assert msg1["to"] == "cc-base"
        assert msg1["body"] == oc_base_warm.PROMPT
        assert msg1["supersedes"] is None
        assert msg1["state"] == "waiting"

        # (b) While waiting or passing, NO second send even well past 50m.
        r_wait = oc_base_warm.tick_one("cc-base", store=store, env={}, now=t0 + 4000.0, out=lambda _s: None)
        assert r_wait["sent"] is False
        assert r_wait["due"] is False
        assert "waiting or passing" in r_wait["due_reason"]

        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passing', passed_to = 'cc-base' WHERE id = ?", (m1_id,))
        r_pass = oc_base_warm.tick_one("cc-base", store=store, env={}, now=t0 + 4000.0, out=lambda _s: None)
        assert r_pass["sent"] is False
        assert "waiting or passing" in r_pass["due_reason"]

        # (c) A 'not known' warm message respects the 50m cooldown by created_at (Desk D-349 fact (b)).
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'not known' WHERE id = ?", (m1_id,))
        r_early = oc_base_warm.tick_one("cc-base", store=store, env={}, now=t0 + 600.0, out=lambda _s: None)
        assert r_early["sent"] is False
        assert "within 50m" in r_early["due_reason"]

        r_next = oc_base_warm.tick_one("cc-base", store=store, env={}, now=t0 + 3000.0, out=lambda _s: None)
        assert r_next["sent"] is True
        assert r_next["created"] is True
        assert r_next["message_key"] == f"warm:cc-base:{m1_id}"
        m2_id = r_next["message_id"]
        assert m2_id != m1_id

        # (d) Waiting ring on held program: seat retains Conductor past expired/absent horizon.
        r_cond_no_ring = oc_base_warm.tick_one("cc-cond", store=store, env={}, now=t0, out=lambda _s: None)
        assert r_cond_no_ring["retained"] is False
        assert r_cond_no_ring["sent"] is False

        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO messages (
                       key, kind, sender, "to", body, wake, delivery, created_at, state, claims
                   ) VALUES (
                       'ring:cond:1', 'ring', 'cc-caller', 'program:[ap:PRG001]', 'wait',
                       'at:99999', 'steer', ?, 'waiting', 0
                   )""",
                (t0,),
            )
        r_cond_ring = oc_base_warm.tick_one("cc-cond", store=store, env={}, now=t0, out=lambda _s: None)
        assert r_cond_ring["retained"] is True
        assert r_cond_ring["waits"] == 1
        assert r_cond_ring["sent"] is True
        assert r_cond_ring["message_key"] == "warm:cc-cond:0"

        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passed' WHERE key = 'ring:cond:1'")
        r_cond_done = oc_base_warm.tick_one("cc-cond", store=store, env={}, now=t0 + 4000.0, out=lambda _s: None)
        assert r_cond_done["retained"] is False
        assert r_cond_done["waits"] == 0
        assert r_cond_done["sent"] is False

        # (e) program_stop: sealed stops; lifecycle=None or missing program keeps and says so.
        r_sealed = oc_base_warm.tick_one("cc-sealed", store=store, env={}, now=t0, out=lambda _s: None)
        assert r_sealed["retained"] is False
        assert r_sealed["sent"] is False
        assert r_sealed["reason"] == "program is sealed"

        notes_norec: list[str] = []
        r_norec = oc_base_warm.tick_one("cc-norec", store=store, env={}, now=t0, out=notes_norec.append)
        assert r_norec["retained"] is True
        assert r_norec["sent"] is True
        assert r_norec["program_note"] == "program lifecycle not recorded; kept"
        assert any("program lifecycle not recorded; kept" in line for line in notes_norec)

        notes_missing: list[str] = []
        r_missing = oc_base_warm.tick_one("cc-missing-prog", store=store, env={}, now=t0, out=notes_missing.append)
        assert r_missing["retained"] is True
        assert r_missing["sent"] is True
        assert r_missing["program_note"] == "program not recorded; kept"
        assert any("program not recorded; kept" in line for line in notes_missing)

        # (f) Stopped session is never retained ([ap:40QKKD] rev 5 §2.1/§2.2).
        with store.write("warm") as tx:
            tx.execute(
                "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                "VALUES ('cc-closed', 28800.0, ?, 'cc-caller', NULL, NULL)",
                (t0 + 28800.0,),
            )
        r_closed = oc_base_warm.tick_one("cc-closed", store=store, env={}, now=t0, out=lambda _s: None)
        assert r_closed["retained"] is False
        # [ap:40QKKD] rev 5 §2.1/§2.2: 'stopped' replaces retired 'close requested'.
        assert r_closed["reason"] == "stopped"
        assert r_closed["sent"] is False

        # (h) default status reads bounded active population with no unretained count; --all adds unretained/released.
        rows_default = oc_base_warm.status(store=store, now=t0 + 3600.0)
        assert [r["session"] for r in rows_default] == ["cc-base", "cc-missing-prog", "cc-norec"]
        text_default = oc_base_warm.format_status(rows_default, show_all=False, now=t0 + 3600.0)
        assert text_default.splitlines()[0] == "Base warm: 3 retained"
        assert "unretained" not in text_default
        assert "--all" not in text_default
        assert "cc-base" in text_default
        assert "0 waits" in text_default
        assert "cache 10m ago" in text_default
        assert "cc-sealed" not in text_default
        assert "cc-closed" not in text_default

        rows_all = oc_base_warm.status(store=store, now=t0 + 3600.0, show_all=True)
        text_all = oc_base_warm.format_status(rows_all, show_all=True, now=t0 + 3600.0)
        assert text_all.splitlines()[0] == "Base warm: 3 retained · 2 unretained"
        assert "cc-sealed" in text_all
        assert "program is sealed" in text_all
        assert "cc-closed" in text_all
        # [ap:40QKKD] rev 5 §2.1/§2.2: 'stopped' replaces retired 'close requested'.
        assert "stopped" in text_all

        calls: list[tuple[list[str], dict[str, Any]]] = []
        def fake_run(cmd, **kwargs):
            calls.append((list(cmd), dict(kwargs)))
        assert oc_base_warm.main(["disable"], run=fake_run) == 0
        assert calls == [(["systemctl", "disable", "--now", "oc-base-warm.timer"], {"check": True})]
        assert len(room.warm_bases()["items"]) == 5  # rows untouched by timer disable
    finally:
        store.close()


def test_context_at_recency_skip_null_recent_boundary_and_max_clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """F7 rev 38d §5.8.2: context_at < 50m skips; null never skips; == 50m is due; schedules from max(last_warm_at, context_at)."""
    store = Store.memory()
    _attest_unit(monkeypatch, tmp_path)
    try:
        ensure_state(store)
        # [ap:40QKKD] rev 5 §2.2: Room.session reads purges.
        ensure_purge(store)
        ensure_warm(store)
        _insert_session(store, "cc-caller")
        _insert_session(store, "cc-null", context_at=None)
        _insert_session(store, "cc-recent", context_at=9700.0)
        _insert_session(store, "cc-edge", context_at=7000.0)
        env = _caller_env("cc-caller")
        t0 = 10_000.0

        oc_base_warm.arm("cc-null", store=store, env=env, now=t0)
        oc_base_warm.arm("cc-recent", store=store, env=env, now=t0)
        oc_base_warm.arm("cc-edge", store=store, env=env, now=t0)

        # (1) NULL context_at never skips.
        r_null = oc_base_warm.tick_one("cc-null", store=store, env={}, now=t0, out=lambda _s: None)
        assert r_null["context_at"] is None
        assert r_null["due"] is True
        assert r_null["sent"] is True

        # (2) Recent context_at (now - context_at == 300 < 3000) skips; 2999 still skips.
        r_recent = oc_base_warm.tick_one("cc-recent", store=store, env={}, now=t0, out=lambda _s: None)
        assert r_recent["context_at"] == 9700.0
        assert r_recent["retained"] is True
        assert r_recent["due"] is False
        assert r_recent["due_reason"] == "completed model call within 50m"
        assert r_recent["sent"] is False

        r_2999 = oc_base_warm.tick_one("cc-recent", store=store, env={}, now=9700.0 + 2999.0, out=lambda _s: None)
        assert r_2999["due"] is False
        assert r_2999["due_reason"] == "completed model call within 50m"
        assert r_2999["sent"] is False

        # (3) Exact 50m boundary (now - context_at == 3000) is due.
        r_3000 = oc_base_warm.tick_one("cc-recent", store=store, env={}, now=9700.0 + 3000.0, out=lambda _s: None)
        assert r_3000["due"] is True
        assert r_3000["sent"] is True
        m_recent_id = r_3000["message_id"]

        r_edge = oc_base_warm.tick_one("cc-edge", store=store, env={}, now=t0, out=lambda _s: None)
        assert r_edge["context_at"] == 7000.0
        assert r_edge["due"] is True
        assert r_edge["sent"] is True

        # (4) Next warm prompt becomes due 50m after max(last_warm_at, context_at).
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passed' WHERE id = ?", (m_recent_id,))
            tx.execute("UPDATE sessions SET context_at = ? WHERE id = 'cc-recent'", (9700.0 + 4000.0,))
        # At last_warm_at + 3000 (= 15700), context_at (= 13700) is only 2000s old -> skip.
        r_after_call = oc_base_warm.tick_one("cc-recent", store=store, env={}, now=9700.0 + 6000.0, out=lambda _s: None)
        assert r_after_call["due"] is False
        assert r_after_call["due_reason"] == "completed model call within 50m"
        assert r_after_call["sent"] is False
        # At context_at + 3000 (= 16700) -> due again.
        r_after_50m = oc_base_warm.tick_one("cc-recent", store=store, env={}, now=9700.0 + 7000.0, out=lambda _s: None)
        assert r_after_50m["due"] is True
        assert r_after_50m["sent"] is True
    finally:
        store.close()


def test_tick_upgrades_v1_to_v2_and_bounds_candidates_and_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
):
    """tick() runs ensure_warm (upgrading v1->v2) and evaluates only active horizons union Claude program: seat holders."""
    store = Store.memory()
    _attest_unit(monkeypatch, tmp_path)
    try:
        ensure_state(store)
        # [ap:40QKKD] rev 5 §2.2: Room.session/Room.seat_holders read purges.
        ensure_purge(store)
        # Seed a v1-only warm schema (no idx_warm_bases_active_until yet).
        assert store.schema("warm", WARM_SCHEMA[:1]) == 1

        _insert_program(store, "[ap:PRG100]", lifecycle="open")
        _insert_program(store, "[ap:PRG200]", lifecycle="open")
        _insert_program(store, "[ap:PRG300]", lifecycle="open")
        _insert_session(store, "cc-active", program="[ap:PRG100]")
        _insert_session(store, "cc-expired", program="[ap:PRG100]")
        _insert_session(store, "cc-released", program="[ap:PRG100]")
        _insert_session(store, "cc-rel-only", program="[ap:PRG100]")
        _insert_session(store, "cc-unseated-open", program="[ap:PRG100]")
        _insert_session(
            store, "cc-cond-ring", role="conductor", program="[ap:PRG100]",
            seat="program:[ap:PRG100]", seat_number=1, holds_seat=1,
        )
        _insert_session(
            store, "cc-cond-released", role="conductor", program="[ap:PRG200]",
            seat="program:[ap:PRG200]", seat_number=1, holds_seat=1,
        )
        _insert_session(
            store, "ses-oc-cond", engine="opencode", role="conductor", program="[ap:PRG300]",
            seat="program:[ap:PRG300]", seat_number=1, holds_seat=1, generation=None, binding_sha256=None,
        )

        t0 = 20_000.0
        with store.write("warm") as tx:
            tx.execute(
                "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                "VALUES ('cc-active', 28800.0, ?, 'cc-caller', NULL, NULL)",
                (t0 + 5000.0,),
            )
            tx.execute(
                "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                "VALUES ('cc-expired', 28800.0, ?, 'cc-caller', NULL, NULL)",
                (t0 - 10.0,),
            )
            tx.execute(
                "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                "VALUES ('cc-released', 28800.0, ?, 'cc-caller', ?, 'cc-caller')",
                (t0 + 5000.0, t0 - 5.0),
            )
            tx.execute(
                "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                "VALUES ('cc-rel-only', NULL, NULL, NULL, ?, 'cc-caller')",
                (t0 - 5.0,),
            )
            tx.execute(
                "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                "VALUES ('cc-cond-released', NULL, NULL, NULL, ?, 'cc-caller')",
                (t0 - 5.0,),
            )
        with store.write("state") as tx:
            for key, to_seat in (
                ("ring:p100:1", "program:[ap:PRG100]"),
                ("ring:p200:1", "program:[ap:PRG200]"),
            ):
                tx.execute(
                    """INSERT INTO messages (
                           key, kind, sender, "to", body, wake, delivery, created_at, state, claims
                       ) VALUES (?, 'ring', 'cc-caller', ?, 'wait', 'at:99999', 'steer', ?, 'waiting', 0)""",
                    (key, to_seat, t0),
                )

        # Before first tick on v1 DB, default status refuses unknown_coverage (zero fallback scan).
        with pytest.raises(StateRefused) as before_err:
            oc_base_warm.status(store=store, now=t0)
        assert before_err.value.code == "unknown_coverage"

        # First tick runs ensure_warm (upgrading v1 -> v2), then uses bounded idx_warm_bases_active_until.
        traced: list[str] = []
        store.db.set_trace_callback(traced.append)
        try:
            results = oc_base_warm.tick(store=store, env={}, now=t0, out=lambda _s: None)
        finally:
            store.db.set_trace_callback(None)

        assert ensure_warm(store) == 2
        assert [r["session"] for r in results] == ["cc-active", "cc-cond-released", "cc-cond-ring"]
        by_sid = {r["session"]: r for r in results}
        assert by_sid["cc-active"]["sent"] is True
        assert by_sid["cc-cond-ring"]["sent"] is True
        assert by_sid["cc-cond-released"]["retained"] is False
        assert by_sid["cc-cond-released"]["reason"] == "released"
        assert by_sid["cc-cond-released"]["sent"] is False
        # Expired, released, release-only, unseated open, and OpenCode sessions are never evaluated.
        assert any("idx_warm_bases_active_until" in sql for sql in traced)
        assert not any("ORDER BY session ASC" in sql for sql in traced)

        # Default CLI status evaluates bounded population and prints no unretained count; --all shows all stored rows.
        assert oc_base_warm.main(["status"], store=store, now=t0 + 60.0) == 0
        out_default = capsys.readouterr().out
        assert out_default.splitlines()[0] == "Base warm: 2 retained"
        assert "unretained" not in out_default
        assert "cc-active" in out_default and "cc-cond-ring" in out_default
        assert "cc-expired" not in out_default and "cc-released" not in out_default and "cc-rel-only" not in out_default

        assert oc_base_warm.main(["status", "--all"], store=store, now=t0 + 60.0) == 0
        out_all = capsys.readouterr().out
        assert out_all.splitlines()[0] == "Base warm: 2 retained · 4 unretained"
        assert "Unretained / released (4):" in out_all
        for sid in ("cc-expired", "cc-released", "cc-rel-only", "cc-cond-released"):
            assert sid in out_all

        assert oc_base_warm.main(["status", "--json"], store=store, now=t0 + 60.0) == 0
        json_default = json.loads(capsys.readouterr().out)
        assert [r["session"] for r in json_default] == ["cc-active", "cc-cond-ring"]

        assert oc_base_warm.main(["status", "--all", "--json"], store=store, now=t0 + 60.0) == 0
        json_all = json.loads(capsys.readouterr().out)
        assert len(json_all) == 6
    finally:
        store.close()


def test_release_is_durable_until_arm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = Store.memory()
    _attest_unit(monkeypatch, tmp_path)
    try:
        ensure_state(store)
        # [ap:40QKKD] rev 5 §2.2: Room.session reads purges.
        ensure_purge(store)
        ensure_warm(store)
        _insert_session(store, "cc-caller")
        _insert_session(store, "cc-base")
        _insert_session(store, "cc-fork-1")
        _insert_session(store, "cc-fork-2")
        env = _caller_env("cc-caller")

        # Release BEFORE arm writes a durable release row; register_start does NOT undo it.
        rel1 = oc_base_warm.release("cc-base", store=store, env=env, now=1000.0)
        assert rel1["released_at"] == 1000.0
        assert rel1["released_by"] == "cc-caller"
        assert rel1["until"] is None

        lines: list[str] = []
        after_start = oc_base_warm.register_start(
            None, "cc-fork-1", fork_from="cc-base", labels={"fork_source": "conductor"},
            out=lines.append, store=store, env=env, now=1100.0,
        )
        assert after_start is not None
        assert after_start["released_at"] == 1000.0
        assert after_start["until"] is None
        assert lines == []
        assert oc_base_warm.tick_one("cc-base", store=store, env={}, now=1100.0)["sent"] is False

        # Explicit arm clears released_at & released_by and re-enters warming.
        armed = oc_base_warm.arm("cc-base", max_age=3600.0, store=store, env=env, now=1200.0)
        assert armed["released_at"] is None
        assert armed["released_by"] is None
        assert armed["max_age"] == 3600.0
        assert armed["until"] == 4800.0
        assert armed["set_by"] == "cc-caller"
        assert oc_base_warm.tick_one("cc-base", store=store, env={}, now=1200.0)["sent"] is True

        # Release AFTER arm preserves prior horizon metadata while marking durable release.
        rel2 = oc_base_warm.release("cc-base", store=store, env=env, now=1500.0)
        assert rel2["released_at"] == 1500.0
        assert rel2["released_by"] == "cc-caller"
        assert rel2["until"] == 4800.0

        # A later fork start still cannot undo the release.
        after_start2 = oc_base_warm.register_start(
            None, "cc-fork-2", fork_from="cc-base", labels={"fork_source": "conductor"},
            out=lines.append, store=store, env=env, now=1600.0,
        )
        assert after_start2 is not None
        assert after_start2["released_at"] == 1500.0
        assert after_start2["until"] == 4800.0
        assert oc_base_warm.tick_one("cc-base", store=store, env={}, now=5000.0)["sent"] is False
    finally:
        store.close()


def test_off_releases_only_named_session_without_systemctl(capsys):
    with Store.memory() as store:
        ensure_state(store)
        # [ap:40QKKD] rev 5 §2.2: Room.session reads purges.
        ensure_purge(store)
        ensure_warm(store)
        _insert_session(store, "cc-caller")
        _insert_session(store, "cc-base")
        _insert_session(store, "cc-other")
        env = _caller_env("cc-caller")
        oc_base_warm.arm("cc-base", store=store, env=env, now=100.0)
        oc_base_warm.arm("cc-other", store=store, env=env, now=100.0)
        calls = []
        assert oc_base_warm.main(
            ["off", "cc-base"], store=store, env=env, now=200.0,
            run=lambda *args, **kwargs: calls.append((args, kwargs)),
        ) == 0
        assert calls == []
        result = json.loads(capsys.readouterr().out)
        assert result["released_at"] == 200.0 and result["released_by"] == "cc-caller"
        rows = {r["session"]: r for r in Room(store).warm_bases()["items"]}
        assert rows["cc-base"]["released_at"] == 200.0
        assert rows["cc-other"]["released_at"] is None


def test_fork_start_writes_source_row_unless_released():
    store = Store.memory()
    try:
        ensure_state(store)
        # [ap:40QKKD] rev 5 §2.2: Room.session reads purges.
        ensure_purge(store)
        ensure_warm(store)
        _insert_session(store, "cc-caller")
        _insert_session(store, "cc-pre")
        _insert_session(store, "cc-src")
        _insert_session(store, "cc-mgr")
        _insert_session(store, "cc-child")
        _insert_session(store, "cc-mgr-pre")
        env = _caller_env("cc-caller")
        room = Room.over(store)

        # Plain worker start writes nothing.
        assert oc_base_warm.register_start(None, "cc-child", store=store, env=env, now=100.0) is None
        assert room.warm_bases()["items"] == []

        # Pre-pass writes the new session's row with default 8h max_age.
        pre_out: list[str] = []
        pre_row = oc_base_warm.register_start(
            None, "cc-pre", labels={"pre_pass": True}, out=pre_out.append, store=store, env=env, now=200.0,
        )
        assert pre_row is not None
        assert pre_row["session"] == "cc-pre"
        assert pre_row["max_age"] == 28800.0
        assert pre_row["until"] == 200.0 + 28800.0
        assert pre_row["set_by"] == "cc-caller"
        assert any("cc-pre" in line for line in pre_out)

        # Non-Manager fork writes the source session's row and preserves custom max_age on renew.
        oc_base_warm.arm("cc-src", max_age=7200.0, store=store, env=env, now=300.0)
        fork_row = oc_base_warm.register_start(
            None, "cc-child", fork_from="cc-src", labels={"fork_source": "conductor"},
            out=lambda _s: None, store=store, env=env, now=500.0,
        )
        assert fork_row is not None
        assert fork_row["session"] == "cc-src"
        assert fork_row["max_age"] == 7200.0
        assert fork_row["until"] == 500.0 + 7200.0

        # Manager fork writes nothing.
        mgr_res = oc_base_warm.register_start(
            None, "cc-child", fork_from="cc-mgr", labels={"fork_source": "manager"},
            out=lambda _s: None, store=store, env=env, now=600.0,
        )
        assert mgr_res is None
        assert room.warm_bases(session="cc-mgr")["items"] == []

        # Manager pre-pass fork retains the new pre-pass session, not the Manager source.
        mgr_pre = oc_base_warm.register_start(
            None, "cc-mgr-pre", fork_from="cc-mgr", labels={"fork_source": "manager", "pre_pass": True},
            out=lambda _s: None, store=store, env=env, now=700.0,
        )
        assert mgr_pre is not None and mgr_pre["session"] == "cc-mgr-pre"
        assert room.warm_bases(session="cc-mgr")["items"] == []

        # Caller with no_identity writes nothing and reports why via out.
        no_id_out: list[str] = []
        no_id_res = oc_base_warm.register_start(
            None, "cc-child", fork_from="cc-src", labels={"fork_source": "conductor"},
            out=no_id_out.append, store=store, env={}, now=800.0,
        )
        assert no_id_res is None
        assert any("no_identity" in line for line in no_id_out)
        assert room.warm_bases(session="cc-src")["items"][0]["until"] == 500.0 + 7200.0

        # Caller with several_identities or invalid binding refuses visibly (never swallowed).
        with pytest.raises(StateRefused) as sev:
            oc_base_warm.register_start(
                None, "cc-child", fork_from="cc-src", labels={"fork_source": "conductor"},
                store=store,
                env={"CC_CONTEXT_EXECUTION_ID": "cc-caller", "OPENCODE_SESSION_ID": "ses-1"},
                now=900.0,
            )
        assert sev.value.code == "several_identities"

        with pytest.raises(StateRefused) as bad_bind:
            oc_base_warm.register_start(
                None, "cc-child", fork_from="cc-src", labels={"fork_source": "conductor"},
                store=store,
                env=_caller_env("cc-caller", binding="wrong-binding"),
                now=900.0,
            )
        assert bad_bind.value.code == "binding_mismatch"
    finally:
        store.close()


def test_unit_has_no_start_timeout_exec_stop_post_and_x12_registry(tmp_path: Path):
    assert oc_base_warm.SYSTEMD_UNIT_DIR == Path("/etc/systemd/system")

    calls: list[tuple[list[str], dict[str, Any]]] = []
    def fake_run(cmd, **kwargs):
        calls.append((list(cmd), dict(kwargs)))

    # (1) Real config/field_ownership.toml declares manager="system" for oc-base-warm.service/.timer.
    sys_dir = tmp_path / "systemd" / "system"
    oc_base_warm.install(
        enabled=True,
        run=fake_run,
        unit_dir=sys_dir,
        user="dan-test",
        home="/home/dan-test",
    )

    service_text = (sys_dir / "oc-base-warm.service").read_text(encoding="utf-8")
    timer_text = (sys_dir / "oc-base-warm.timer").read_text(encoding="utf-8")

    assert "Type=oneshot\n" in service_text
    assert "User=dan-test\n" in service_text
    assert "Environment=HOME=/home/dan-test\n" in service_text
    expected_posix = native_surface.path_config()["base_posix_path"]
    expected_path = ":".join(["/home/dan-test/.local/bin", "/home/dan-test/.opencode/bin", *expected_posix])
    assert f"Environment=PATH={expected_path}\n" in service_text
    assert "ExecStart=/bin/bash " in service_text and " base_warm tick\n" in service_text
    assert "ExecStopPost=/bin/bash " in service_text and " engine stopped\n" in service_text
    for forbidden_key in ("TimeoutStartSec", "TimeoutStopSec", "RuntimeMaxSec"):
        assert forbidden_key not in service_text
    assert "--root" not in service_text
    assert not (sys_dir / "config.json").exists()

    assert "OnBootSec=60\n" in timer_text
    assert "OnUnitActiveSec=60\n" in timer_text
    assert "AccuracySec=5\n" in timer_text
    assert "Persistent=false\n" in timer_text
    assert "WantedBy=timers.target\n" in timer_text

    assert calls == [
        (["systemctl", "daemon-reload"], {"check": True}),
        (["systemctl", "enable", "--now", "oc-base-warm.timer"], {"check": True}),
    ]
    for cmd, kwargs in calls:
        assert "--user" not in cmd
        assert "timeout" not in kwargs

    calls.clear()
    oc_base_warm.install(enabled=False, run=fake_run, unit_dir=sys_dir)
    assert calls == [(["systemctl", "disable", "--now", "oc-base-warm.timer"], {"check": True})]

    # (2) Registry manager="user" drives systemctl --user and WantedBy=default.target without User=.
    user_reg = tmp_path / "user-registry.toml"
    user_reg.write_text(
        '[[units]]\n'
        'unit = "oc-base-warm.service"\n'
        'owner_unit = "unit3"\n'
        'manager = "user"\n'
        'class = "timer_job"\n'
        'timer = "oc-base-warm.timer"\n'
        'halt_class = "pause"\n',
        encoding="utf-8",
    )
    user_dir = tmp_path / "systemd" / "user"
    calls.clear()
    oc_base_warm.install(enabled=True, run=fake_run, unit_dir=user_dir, registry_path=user_reg)
    user_service = (user_dir / "oc-base-warm.service").read_text(encoding="utf-8")
    user_timer = (user_dir / "oc-base-warm.timer").read_text(encoding="utf-8")
    assert "User=" not in user_service
    assert "ExecStart=/bin/bash " in user_service and " base_warm tick\n" in user_service
    assert "ExecStopPost=/bin/bash " in user_service and " engine stopped\n" in user_service
    assert "WantedBy=default.target\n" in user_timer
    assert calls == [
        (["systemctl", "--user", "daemon-reload"], {"check": True}),
        (["systemctl", "--user", "enable", "--now", "oc-base-warm.timer"], {"check": True}),
    ]
    calls.clear()
    oc_base_warm.install(enabled=False, run=fake_run, unit_dir=user_dir, registry_path=user_reg)
    assert calls == [(["systemctl", "--user", "disable", "--now", "oc-base-warm.timer"], {"check": True})]

    # (3) Undeclared timer in registry refuses BEFORE writing files or calling systemctl.
    empty_reg = tmp_path / "other-registry.toml"
    empty_reg.write_text(
        '[[units]]\n'
        'unit = "oc-other.service"\n'
        'owner_unit = "unit3"\n'
        'manager = "system"\n'
        'class = "timer_job"\n'
        'timer = "oc-other.timer"\n'
        'halt_class = "pause"\n',
        encoding="utf-8",
    )
    calls.clear()
    missing_dir = tmp_path / "missing-units"
    with pytest.raises(ValueError, match="timer_not_in_registry"):
        oc_base_warm.install(enabled=True, run=fake_run, unit_dir=missing_dir, registry_path=empty_reg)
    assert calls == []
    assert not missing_dir.exists()
    with pytest.raises(ValueError, match="timer_not_in_registry"):
        oc_base_warm.install(enabled=False, run=fake_run, registry_path=empty_reg)
    assert calls == []

    # (4) Timer path implying manager='user' while registry declares manager='system' refuses BEFORE systemctl.
    calls.clear()
    with pytest.raises(ValueError, match="timer_path_manager_mismatch"):
        oc_base_warm.install(
            enabled=True,
            run=fake_run,
            unit_dir=tmp_path / "bad" / "systemd" / "user",
            user="dan-test",
            home="/home/dan-test",
        )
    assert calls == []

    # (5) Static systemd templates match config/field_ownership.toml with ExecStopPost= and zero timeout keys.
    tpl_service = (_REPO_ROOT / "scripts" / "systemd" / "oc-base-warm.service").read_text(encoding="utf-8")
    tpl_timer_path = _REPO_ROOT / "scripts" / "systemd" / "oc-base-warm.timer"
    tpl_timer = tpl_timer_path.read_text(encoding="utf-8")
    for required in (
        "Type=oneshot\n",
        "User=@USER@\n",
        "Group=@USER@\n",
        "Environment=HOME=@HOME@\n",
        "Environment=PATH=@PATH@\n",
        "Environment=PYTHONDONTWRITEBYTECODE=1\n",
        'ExecStart=/bin/bash "@OC_SH@" base_warm tick\n',
        'ExecStopPost=/bin/bash "@OC_SH@" engine stopped\n',
    ):
        assert required in tpl_service
    for forbidden_key in ("TimeoutStartSec", "TimeoutStopSec", "RuntimeMaxSec"):
        assert forbidden_key not in tpl_service
    for required in (
        "OnBootSec=60\n",
        "OnUnitActiveSec=60\n",
        "AccuracySec=5\n",
        "Persistent=false\n",
        "WantedBy=timers.target\n",
    ):
        assert required in tpl_timer
    reg_row = oc_tripwire.check_timer_registry_for_enable(
        "oc-base-warm.timer",
        manager="system",
        timer_path=tpl_timer_path,
    )
    assert reg_row["unit"] == "oc-base-warm.service"
    assert reg_row["manager"] == "system"
    assert reg_row["halt_class"] == "pause"


def test_arm_and_release_refuse_invalid_args_and_unknown_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
):
    store = Store.memory()
    try:
        ensure_state(store)
        # [ap:40QKKD] rev 5 §2.2: Room.session reads purges.
        ensure_purge(store)
        ensure_warm(store)
        _insert_session(store, "cc-caller")
        _insert_session(store, "cc-open")
        # [ap:40QKKD] rev 5 §2.1: live_state='stopped' replaces retired close_requested_at.
        _insert_session(store, "cc-closed", live_state="stopped")
        _insert_session(store, "ses-oc", engine="opencode", generation=None, binding_sha256=None)
        _insert_session(store, "agy-1", engine="antigravity")
        env = _caller_env("cc-caller")

        # Invalid session ids and max_age values refuse visibly.
        for bad_sid in ("", "   ", "cc open"):
            with pytest.raises(ValueError):
                oc_base_warm.arm(bad_sid, store=store, env=env, now=200.0)
            with pytest.raises(ValueError):
                oc_base_warm.release(bad_sid, store=store, env=env, now=200.0)

        for bad_age in (0, -10.0, math.nan, math.inf, True):
            with pytest.raises(ValueError):
                oc_base_warm.arm("cc-open", max_age=bad_age, store=store, env=env, now=200.0)

        # Non-Claude and close-requested refusals on arm.
        for non_claude in ("ses-oc", "agy-1"):
            with pytest.raises(StateRefused) as err:
                oc_base_warm.arm(non_claude, store=store, env=env, now=200.0)
            assert err.value.code == "wrong_engine"
            with pytest.raises(StateRefused) as rel_err:
                oc_base_warm.release(non_claude, store=store, env=env, now=200.0)
            assert rel_err.value.code == "wrong_engine"

        with pytest.raises(StateRefused) as closed_err:
            oc_base_warm.arm("cc-closed", store=store, env=env, now=200.0)
        # [ap:40QKKD] rev 5 §2.1/§2.2: 'session_stopped' replaces retired 'close_requested'.
        assert closed_err.value.code == "session_stopped"

        # Releasing an already close-requested Claude session IS permitted.
        rel_closed = oc_base_warm.release("cc-closed", store=store, env=env, now=200.0)
        assert rel_closed["released_at"] == 200.0

        with pytest.raises(StateRefused) as nf:
            oc_base_warm.arm("cc-missing", store=store, env=env, now=200.0)
        assert nf.value.code == "not_found"

        # Missing / duplicate / stale / mismatched I-3 caller refusals.
        with pytest.raises(StateRefused) as no_id:
            oc_base_warm.arm("cc-open", store=store, env={}, now=200.0)
        assert no_id.value.code == "no_identity"

        with pytest.raises(StateRefused) as multi_id:
            oc_base_warm.release(
                "cc-open",
                store=store,
                env={"CC_CONTEXT_EXECUTION_ID": "cc-caller", "AGY_CONTEXT_EXECUTION_ID": "agy-1"},
                now=200.0,
            )
        assert multi_id.value.code == "several_identities"

        with pytest.raises(StateRefused) as stale:
            oc_base_warm.arm("cc-open", store=store, env=_caller_env("cc-caller", generation=99), now=200.0)
        assert stale.value.code == "stale_generation"

        # tick_one refuses unattested caller (user unit / session env present).
        oc_base_warm.arm("cc-open", store=store, env=env, now=200.0)
        _attest_unit(monkeypatch, tmp_path, unit="oc-upgrade-watch")
        with pytest.raises(StateRefused) as wrong_act:
            oc_base_warm.tick_one("cc-open", store=store, env={}, now=200.0)
        assert wrong_act.value.code == "act_not_listed"

        _attest_unit(monkeypatch, tmp_path, unit="oc-base-warm")
        with pytest.raises(StateRefused) as mixed_env:
            oc_base_warm.tick_one("cc-open", store=store, env=env, now=200.0)
        assert mixed_env.value.code == "not_attested"

        # Removed CLI flags are rejected by parser (never silently ignored).
        for bad_argv in (
            ["--root", str(tmp_path), "status"],
            ["arm", "cc-open", "--program", "[ap:P1]"],
            ["arm", "cc-open", "--owner", "cc-caller"],
        ):
            with pytest.raises(SystemExit) as sysexit:
                oc_base_warm.main(bad_argv, store=store, env=env, now=200.0)
            assert sysexit.value.code == 2

        # CLI returns non-zero on invalid max_age and prints error.
        rc = oc_base_warm.main(["arm", "cc-open", "--max-age", "0"], store=store, env=env, now=200.0)
        assert rc == 2
        assert "invalid_argument" in capsys.readouterr().err
    finally:
        store.close()
