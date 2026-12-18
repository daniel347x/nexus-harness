"""Unit 8 O7 tests for N-10 backup-due deadline rings (15-s15:126, 298, 330-331; design/05.01:61-67).

Uses real Store.memory(), real engine.operations.schema.ensure, real engine.operations.store.renew_backup_deadline,
real engine.room.Room.backup_deadline, and real config/field_ownership.toml (with fake /proc cgroup & ns files in
tmp_path). Zero live store contact and zero fake modules in sys.modules.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from backup import catalog, engine, vault
from engine import identity
from engine.alloc import schema as alloc_schema
from engine.app import schema as app_schema
from engine.desk import schema as desk_schema
from engine.login import schema as login_schema
from engine.mark import schema as mark_schema
from engine.operations import ensure as operations_ensure
from engine.operations.store import issue_first_backup_deadline
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import StateRefused, schema as state_schema
from engine.store import Store
from engine.supervision import schema as supervision_schema


def _make_full_store() -> Store:
    store = Store.memory()
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    desk_schema.ensure(store)
    login_schema.ensure(store)
    app_schema.ensure(store)
    operations_ensure(store)
    return store


def _seed_primary(store: Store, sid: str = "mgr-primary-1") -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, close_requested_at, close_requested_by,
                engine_session_id, program_kind, transcript_path, run_dir, cwd, effort, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, 'opencode', NULL, NULL, NULL, 'manager',
                'openai/gpt-6-sol', 'openai/gpt-6-sol', NULL, NULL,
                NULL, NULL, NULL, NULL, NULL,
                NULL, NULL, 'role:primary', 1, 1, NULL,
                0, NULL, NULL,
                1000, 200000, 100.0,
                100.0, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL, NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (sid,),
        )


def _attest_unit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit_name: str) -> None:
    """Point identity cgroup/ns defaults at tmp_path fixtures while validating against real config/field_ownership.toml."""
    cg_file = tmp_path / f"cgroup-{unit_name}"
    cg_file.write_text(f"0::/system.slice/{unit_name}\n", encoding="utf-8")
    ns_link = tmp_path / f"ns-{unit_name}"
    if ns_link.exists() or ns_link.is_symlink():
        ns_link.unlink()
    os.symlink(identity.INIT_CGROUP_NS, ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg_file)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", REPO_ROOT / "config" / "field_ownership.toml")


class _FakeSystemd:
    def unit_states(self, units):
        return {}


class _FixedClock:
    def __init__(self, dt: datetime) -> None:
        self.dt = dt

    def utc_now(self) -> datetime:
        return self.dt

    def local_now(self) -> datetime:
        return self.dt.astimezone()


def _make_catalog(tmp_path: Path, *, with_library: bool = False) -> tuple[catalog.Catalog, Path, Path]:
    home = tmp_path / "home"
    local_root = tmp_path / "vault"
    state_dir = tmp_path / "state"
    dec_dir = tmp_path / "decisions"
    lib_root = tmp_path / "library" if with_library else None

    (home / ".config" / "opencode").mkdir(parents=True)
    (home / ".config" / "opencode" / "cfg.json").write_text('{"ok": true}\n', encoding="utf-8")
    (home / ".claude" / "projects").mkdir(parents=True)
    (home / ".claude" / "projects" / "conv.jsonl").write_text('{"m": 1}\n', encoding="utf-8")
    (home / ".local" / "state" / "opencode-companion" / "claude-headless").mkdir(parents=True)
    (home / ".local" / "state" / "opencode-companion" / "claude-headless" / "run.txt").write_text("ok\n", encoding="utf-8")
    db_path = home / ".local" / "state" / "opencode-companion" / "engine" / "engine.sqlite3"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    try:
        con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        con.execute("INSERT INTO t VALUES (1, 'v')")
        con.commit()
    finally:
        con.close()

    cfg = {
        "schema_version": 2,
        "user": "tester",
        "home": str(home),
        "local_root": str(local_root),
        "library_root": str(lib_root) if lib_root else None,
        "library_credentials": "none",
        "state_dir": str(state_dir),
        "decisions_dir": str(dec_dir),
        "universal_excludes": ["*.lock", "*.pid", "*.tmp", "*.part"],
        "watched_roots": [".config", ".local/state/opencode-companion", ".claude"],
        "known_unbacked": {".config": ["procps"]},
        "known_ephemeral": {".local/state/opencode-companion": ["backup"], ".claude": ["cache"]},
        "ladder": {"15m": 4, "hourly": 4, "6h": 4, "daily": 4, "weekly": 0, "monthly": 0},
        "retention_domains": {
            "ladder": {"keep": {"max_copies": 1000, "15m": 4, "hourly": 4, "6h": 4, "daily": 4, "weekly": 0, "monthly": 0}, "max_removals_per_run": 4},
            "engine": {"keep": {"max_copies": 1000, "15m": 4, "hourly": 4, "daily": 4, "weekly": 4}, "max_removals_per_run": 4},
            "library-daily": {"keep": {"daily": 4, "monthly": 0, "max_copies": 1000}, "max_removals_per_run": 4},
            "library-weekly": {"keep": {"weekly": 4, "max_copies": 1000}, "max_removals_per_run": 4},
        },
        "max_removals_per_run": 4,
        "shrink": {"limit": 0.3, "min_files": 5, "tree_min_bytes": 1024, "db_min_bytes": 1024},
        "backup_due_s": {
            "15m": 2700,
            "1h": 9000,
            "6h": 25200,
            "daily": 93600,
            "k-second": 93600,
            "library-daily": 93600,
            "library-memory": 93600,
            "library-repository": 93600,
            "library-weekly-host": 691200,
            "library-weekly-transcripts": 691200,
            "verify": 691200,
        },
        "stage_reserve_bytes": 0,
        "gzip_workers": 2,
        "groups": {
            "A": {
                "title": "config allowlist",
                "kind": "tree",
                "criticality": "critical",
                "retention_domain": "ladder",
                "shrink_policy": "strict",
                "sources": [".config/opencode"],
                "required": [".config/opencode"],
                "exclude": [],
                "tiers": ["15m", "daily"],
                "library": {"daily": True},
            },
            "N": {
                "title": "engine DB",
                "kind": "sqlite",
                "source": ".local/state/opencode-companion/engine/engine.sqlite3",
                "criticality": "critical",
                "retention_domain": "engine",
                "shrink_policy": "strict",
                "folder": "engine",
                "level": 1,
                "required": True,
                "tiers": ["15m", "daily"],
                "library": {"daily": True},
            },
            "C": {
                "title": "Claude transcripts and host run folders",
                "kind": "tree",
                "delta": True,
                "criticality": "critical",
                "retention_domain": "ladder",
                "shrink_policy": "strict",
                "sources": [".claude/projects", ".local/state/opencode-companion/claude-headless"],
                "required": [".claude/projects", ".local/state/opencode-companion/claude-headless"],
                "exclude": [],
                "tiers": ["15m", "daily"],
                "library": {"daily": "changed", "weekly": "transcripts"},
            },
        },
    }
    cfg_path = tmp_path / "backup.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat = catalog.load_catalog(cfg_path, dec_dir)
    vault.init_vaults(cat, now=datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc))
    return cat, home, local_root


def _stub_health(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bypass pre-O8 health.py stale_minutes lookup so run_tier's due-ring sequencing can run before O8 merges."""
    class _StubVerdict:
        state = "ok"

    monkeypatch.setattr(engine, "evaluate_health", lambda *a, **kw: _StubVerdict())
    monkeypatch.setattr(engine, "publish_health", lambda *a, **kw: None)


def test_success_writes_each_vouched_key_superseding(tmp_path, monkeypatch):
    """N-10: each vouched key's renewal writes backup-due:<key>:<n+1> superseding prior ring and updates backup_deadlines."""
    store = _make_full_store()
    room = Room.over(store)
    cat, _home, _local_root = _make_catalog(tmp_path)
    try:
        _seed_primary(store)
        t0 = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        first = issue_first_backup_deadline(store, key="15m", due_s=2700, caller="mgr-primary-1", env={}, now=t0.timestamp())
        assert first["n"] == 1

        _attest_unit(tmp_path, monkeypatch, "wsl-backup-15m.service")
        t1 = t0 + timedelta(minutes=15)
        res1 = engine.due_ring(
            cat,
            ["15m"],
            writer_unit="job:wsl-backup-15m",
            invocation_id="inv-15m-001",
            receipt_ref="snapshot:20261215T1015Z-15m",
            finished_at=t1,
            store=store,
            env={},
        )
        assert len(res1) == 1
        assert res1[0]["key"] == "15m"
        assert res1[0]["n"] == 2
        assert res1[0]["supersedes"] == first["message_id"]
        assert res1[0]["message"]["key"] == "backup-due:15m:2"
        assert res1[0]["message"]["sender"] == "job:wsl-backup-15m"
        assert res1[0]["message"]["to"] == "role:primary"
        assert res1[0]["message"]["kind"] == "ring"
        assert res1[0]["message"]["delivery"] == "steer"

        t2 = t1 + timedelta(minutes=15)
        res2 = engine.due_ring(
            cat,
            ["15m"],
            writer_unit="job:wsl-backup-15m",
            invocation_id="inv-15m-002",
            receipt_ref="snapshot:20261215T1030Z-15m",
            finished_at=t2,
            store=store,
            env={},
        )
        assert res2[0]["n"] == 3
        assert res2[0]["supersedes"] == res1[0]["message_id"]
        head = room.backup_deadline("15m")["data"]
        assert head["n"] == 3 and head["message_id"] == res2[0]["message_id"]
        assert head["message"]["key"] == "backup-due:15m:3"
    finally:
        store.close()


def test_daily_success_also_renews_15m(tmp_path, monkeypatch):
    """N-10: a clean daily run renews 'daily' first and then '15m' under job:wsl-backup-daily."""
    store = _make_full_store()
    room = Room.over(store)
    cat, _home, _local_root = _make_catalog(tmp_path)
    _stub_health(monkeypatch)
    try:
        _seed_primary(store)
        t0 = datetime(2026, 12, 15, 5, 15, tzinfo=timezone.utc)
        first_d = issue_first_backup_deadline(store, key="daily", due_s=93600, caller="mgr-primary-1", env={}, now=t0.timestamp())
        first_15 = issue_first_backup_deadline(store, key="15m", due_s=2700, caller="mgr-primary-1", env={}, now=t0.timestamp())

        _attest_unit(tmp_path, monkeypatch, "wsl-backup-daily.service")
        ports = engine.BackupPorts(
            _FakeSystemd(),
            vault.DefaultLibrarySettingsPort(),
            vault.DefaultSudoReadPort(),
            _FixedClock(t0 + timedelta(minutes=2)),
            store=store,
            env={"INVOCATION_ID": "inv-daily-42"},
        )
        code, entry = engine.run_tier(cat, "daily", ports)
        assert code == 0 and entry["outcome"] == "ok", entry
        assert [r["key"] for r in entry["due_rings"]] == ["daily", "15m"]

        hd_daily = room.backup_deadline("daily")["data"]
        hd_15m = room.backup_deadline("15m")["data"]
        assert hd_daily["n"] == 2 and hd_daily["message"]["supersedes"] == first_d["message_id"]
        assert hd_daily["message"]["sender"] == "job:wsl-backup-daily"
        assert hd_15m["n"] == 2 and hd_15m["message"]["supersedes"] == first_15["message_id"]
        assert hd_15m["message"]["sender"] == "job:wsl-backup-daily"
        assert "inv-daily-42" in hd_daily["message"]["body"]
        assert "inv-daily-42" in hd_15m["message"]["body"]
    finally:
        store.close()


def test_ring_passes_with_recorded_facts_only(tmp_path, monkeypatch):
    """N-10: ring body carries only recorded facts (writer unit, invocation, receipt, T0, due time) and exact wake=at:<ts+due>."""
    store = _make_full_store()
    cat, _home, _local_root = _make_catalog(tmp_path)
    try:
        _attest_unit(tmp_path, monkeypatch, "wsl-backup-6h.service")
        t1 = datetime(2026, 12, 15, 12, 20, tzinfo=timezone.utc)
        renewed = engine.due_ring(
            cat,
            ["6h"],
            writer_unit="job:wsl-backup-6h",
            invocation_id="inv-6h-99",
            receipt_ref="snapshot:20261215T1220Z-6h",
            finished_at=t1,
            store=store,
            env={},
        )
        msg = renewed[0]["message"]
        expected_due_ts = t1.timestamp() + 25200
        assert msg["wake"] == f"at:{expected_due_ts}"
        body = msg["body"]
        assert "job:wsl-backup-6h" in body
        assert "inv-6h-99" in body
        assert "snapshot:20261215T1220Z-6h" in body
        assert "2026-12-15T12:20:00Z" in body
        assert "2026-12-15T19:20:00Z" in body
        assert "oc.sh backup status" in body
        # Unattested invocation fails loudly (never silent skip).
        monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", tmp_path / "missing-cgroup")
        with pytest.raises(StateRefused) as exc:
            engine.due_ring(
                cat,
                ["6h"],
                writer_unit="job:wsl-backup-6h",
                invocation_id="inv-unattested",
                receipt_ref="snapshot:x",
                finished_at=t1,
                store=store,
                env={},
            )
        assert exc.value.code == "not_attested"
    finally:
        store.close()


def test_rings_written_after_receipt_in_listed_order(tmp_path, monkeypatch):
    """N-10 crash contract: durable owner receipts exist on disk BEFORE renew_backup_deadline runs; own tier first; failure on key #2 leaves key #1 renewed, key #2's earlier ring standing, and exits non-zero."""
    store = _make_full_store()
    room = Room.over(store)
    cat, _home, local_root = _make_catalog(tmp_path)
    _stub_health(monkeypatch)
    try:
        _seed_primary(store)
        t0 = datetime(2026, 12, 15, 5, 15, tzinfo=timezone.utc)
        first_daily = issue_first_backup_deadline(store, key="daily", due_s=93600, caller="mgr-primary-1", env={}, now=t0.timestamp())
        first_15m = issue_first_backup_deadline(store, key="15m", due_s=2700, caller="mgr-primary-1", env={}, now=t0.timestamp())

        _attest_unit(tmp_path, monkeypatch, "wsl-backup-daily.service")

        import engine.operations.store as ops_store

        real_renew = ops_store.renew_backup_deadline
        observed_order: list[str] = []
        receipts_durable_at_call: list[bool] = []

        def spy_renew(store_obj, *, key, due_s, body, act, env=None, now=None):
            observed_order.append(key)
            # Verify snapshot receipt & runs.jsonl are ALREADY on disk before ANY ring write!
            runs_log = local_root / "receipts" / "runs.jsonl"
            snaps = vault.list_snapshots(local_root)
            has_snap_receipt = any((s["path"] / "receipt.json").is_file() for s in snaps)
            receipts_durable_at_call.append(runs_log.is_file() and has_snap_receipt)
            if key == "15m":
                raise RuntimeError("simulated Mail.send failure on key #2")
            return real_renew(store_obj, key=key, due_s=due_s, body=body, act=act, env=env, now=now)

        monkeypatch.setattr(ops_store, "renew_backup_deadline", spy_renew)

        ports = engine.BackupPorts(
            _FakeSystemd(),
            vault.DefaultLibrarySettingsPort(),
            vault.DefaultSudoReadPort(),
            _FixedClock(t0 + timedelta(minutes=1)),
            store=store,
            env={"INVOCATION_ID": "inv-daily-crash"},
        )
        code, entry = engine.run_tier(cat, "daily", ports)

        # Must exit non-zero loudly on key #2 failure!
        assert code == vault.EXIT_FAILED
        assert entry["outcome"] == "failed"
        assert "simulated Mail.send failure" in (entry.get("error") or "")
        # Own tier ('daily') was attempted first, strictly after receipts were durable on disk.
        assert observed_order == ["daily", "15m"]
        assert receipts_durable_at_call == [True, True]
        # Key #1 ('daily') IS renewed; key #2 ('15m')'s earlier ring stays standing!
        assert room.backup_deadline("daily")["data"]["n"] == 2
        assert room.backup_deadline("daily")["data"]["message"]["supersedes"] == first_daily["message_id"]
        assert room.backup_deadline("15m")["data"]["n"] == 1
        assert room.backup_deadline("15m")["data"]["message_id"] == first_15m["message_id"]
    finally:
        store.close()


def test_lost_ring_not_resent_next_success_renews(tmp_path, monkeypatch):
    """N-10: a failed ring write is never re-sent or journalled; the next successful run simply advances to n+1 superseding the standing ring."""
    store = _make_full_store()
    room = Room.over(store)
    cat, _home, local_root = _make_catalog(tmp_path)
    _stub_health(monkeypatch)
    try:
        _seed_primary(store)
        t0 = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        first = issue_first_backup_deadline(store, key="15m", due_s=2700, caller="mgr-primary-1", env={}, now=t0.timestamp())
        _attest_unit(tmp_path, monkeypatch, "wsl-backup-15m.service")

        import engine.operations.store as ops_store

        real_renew = ops_store.renew_backup_deadline
        attempts = {"count": 0}

        def fail_once(store_obj, *, key, due_s, body, act, env=None, now=None):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("transient store write error")
            return real_renew(store_obj, key=key, due_s=due_s, body=body, act=act, env=env, now=now)

        monkeypatch.setattr(ops_store, "renew_backup_deadline", fail_once)

        # Run 1: snapshot receipt published, ring write fails -> exits non-zero, zero retry, prior ring n=1 stands.
        p1 = engine.BackupPorts(
            _FakeSystemd(),
            vault.DefaultLibrarySettingsPort(),
            vault.DefaultSudoReadPort(),
            _FixedClock(t0 + timedelta(minutes=15)),
            store=store,
            env={"INVOCATION_ID": "inv-15m-lost"},
        )
        code1, entry1 = engine.run_tier(cat, "15m", p1)
        assert code1 == vault.EXIT_FAILED
        assert attempts["count"] == 1  # NO retry loop!
        assert room.backup_deadline("15m")["data"]["n"] == 1
        assert room.backup_deadline("15m")["data"]["message_id"] == first["message_id"]
        # Snapshot receipt itself survived durably on disk.
        assert len(vault.list_snapshots(local_root)) >= 1

        # Run 2 (next success): advances directly to n=2 superseding the standing n=1 ring.
        p2 = engine.BackupPorts(
            _FakeSystemd(),
            vault.DefaultLibrarySettingsPort(),
            vault.DefaultSudoReadPort(),
            _FixedClock(t0 + timedelta(minutes=30)),
            store=store,
            env={"INVOCATION_ID": "inv-15m-next"},
        )
        code2, entry2 = engine.run_tier(cat, "15m", p2)
        assert code2 == 0 and entry2["outcome"] == "ok", entry2
        assert attempts["count"] == 2
        head = room.backup_deadline("15m")["data"]
        assert head["n"] == 2
        assert head["message"]["supersedes"] == first["message_id"]
        assert "inv-15m-next" in head["message"]["body"]
    finally:
        store.close()


def test_passed_ring_states_no_renewal_never_no_backup(tmp_path, monkeypatch):
    """N-10 wording contract: ring body states strictly 'no renewal ... recorded since ...' and never claims 'no good backup' or 'no backup exists'."""
    store = _make_full_store()
    cat, _home, _local_root = _make_catalog(tmp_path)
    try:
        _attest_unit(tmp_path, monkeypatch, "wsl-backup-weekly.service")
        t1 = datetime(2026, 12, 15, 9, 30, tzinfo=timezone.utc)
        res = engine.due_ring(
            cat,
            ["verify"],
            writer_unit="job:wsl-backup-weekly",
            invocation_id="inv-wk-1",
            receipt_ref="verify:20261215T0930Z-verify",
            finished_at=t1,
            store=store,
            env={},
        )
        body = res[0]["message"]["body"]
        assert body.startswith("no renewal of the verify backup deadline recorded since 2026-12-15T09:30:00Z")
        assert "it fell due at 2026-12-23T09:30:00Z" in body
        assert "the vault's own receipts, shown by oc.sh backup status, record what succeeded." in body
        low = body.lower()
        assert "no backup" not in low
        assert "no good backup" not in low
        assert "no successful backup" not in low
    finally:
        store.close()


# ------------------------------------------------------------------ Unit 8 O8: oc.sh backup due --first


def _seed_worker(store: Store, sid: str = "worker-non-primary-1") -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, close_requested_at, close_requested_by,
                engine_session_id, program_kind, transcript_path, run_dir, cwd, effort, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, 'opencode', NULL, NULL, NULL, 'worker',
                'openai/gpt-6-sol', 'openai/gpt-6-sol', NULL, NULL,
                NULL, NULL, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL, 0, NULL,
                0, NULL, NULL,
                1000, 200000, 100.0,
                100.0, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL, NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (sid,),
        )


def _make_first_catalog(tmp_path: Path, *, due_override: dict[str, int] | None = None) -> tuple[catalog.Catalog, Path]:
    home = tmp_path / "home"
    local_root = tmp_path / "vault"
    state_dir = tmp_path / "state"
    dec_dir = tmp_path / "decisions"
    (home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
    (home / ".config" / "opencode" / "cfg.json").write_text('{"ok": true}\n', encoding="utf-8")

    cfg = {
        "schema_version": 2,
        "user": "tester",
        "home": str(home),
        "local_root": str(local_root),
        "library_root": None,
        "state_dir": str(state_dir),
        "decisions_dir": str(dec_dir),
        "universal_excludes": ["*.lock", "*.pid", "*.tmp", "*.part"],
        "watched_roots": [".config"],
        "known_unbacked": {},
        "known_ephemeral": {},
        "ladder": {"15m": 4, "hourly": 4, "6h": 4, "daily": 4, "weekly": 0, "monthly": 0},
        "retention_domains": {
            "ladder": {"keep": {"max_copies": 1000, "15m": 4, "hourly": 4, "6h": 4, "daily": 4, "weekly": 0, "monthly": 0}, "max_removals_per_run": 4},
        },
        "shrink": {"limit": 0.3, "min_files": 5, "tree_min_bytes": 100, "db_min_bytes": 100},
        "backup_due_s": due_override if due_override is not None else {"15m": 2700, "daily": 93600, "verify": 691200},
        "stage_reserve_bytes": 0,
        "gzip_workers": 1,
        "groups": {
            "A": {
                "title": "config allowlist",
                "kind": "tree",
                "criticality": "critical",
                "retention_domain": "ladder",
                "shrink_policy": "strict",
                "sources": [".config/opencode"],
                "required": [".config/opencode"],
                "exclude": [],
                "tiers": ["15m", "daily"],
            },
        },
    }
    cfg_path = tmp_path / "backup.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat = catalog.load_catalog(cfg_path, dec_dir)
    vault.init_vaults(cat, now=datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc))
    return cat, cfg_path


def test_first_rings_by_primary_only_for_keys_holding_none(tmp_path, monkeypatch, capsys):
    """N-10 / U8-P9: `oc.sh backup due --first` admits only role:primary, issues rings ONLY for keys holding none, and feeds health.due."""
    import oc_backup
    from backup import health

    store = _make_full_store()
    room = Room.over(store)
    cat, cfg_path = _make_first_catalog(tmp_path)
    try:
        _seed_primary(store, "mgr-primary-1")
        _seed_worker(store, "worker-non-primary-1")
        t0 = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)

        # 1. Non-primary caller is refused loudly (zero rings written).
        with pytest.raises(StateRefused) as exc_worker:
            health.due_first(cat, store=store, caller="worker-non-primary-1", env={}, now=t0.timestamp())
        assert exc_worker.value.code == "no_authority"
        assert room.backup_deadline("15m")["code"] == "not_found"

        # 2. Seed '15m' already at n=1 before running CLI `due --first`.
        existing_15m = issue_first_backup_deadline(
            store, key="15m", due_s=2700, caller="mgr-primary-1", env={}, now=t0.timestamp()
        )
        assert existing_15m["n"] == 1

        # 3. CLI `due --first --json` under non-primary env exits non-zero.
        monkeypatch.setattr(
            engine,
            "default_ports",
            lambda: engine.BackupPorts(
                _FakeSystemd(),
                vault.DefaultLibrarySettingsPort(),
                vault.DefaultSudoReadPort(),
                _FixedClock(t0 + timedelta(minutes=5)),
                store=store,
                env={"OPENCODE_SESSION_ID": "worker-non-primary-1"},
            ),
        )
        assert oc_backup.main(["--config", str(cfg_path), "due", "--first", "--json"]) == vault.EXIT_FAILED
        capsys.readouterr()

        # 4. CLI `due --first --json` under role:primary skips '15m' and issues ONLY 'daily' and 'verify'.
        monkeypatch.setattr(
            engine,
            "default_ports",
            lambda: engine.BackupPorts(
                _FakeSystemd(),
                vault.DefaultLibrarySettingsPort(),
                vault.DefaultSudoReadPort(),
                _FixedClock(t0 + timedelta(minutes=5)),
                store=store,
                env={"OPENCODE_SESSION_ID": "mgr-primary-1"},
            ),
        )
        rc = oc_backup.main(["--config", str(cfg_path), "due", "--first", "--json"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["already_present"] == ["15m"]
        assert [row["key"] for row in payload["issued"]] == ["daily", "verify"]
        # Pre-existing '15m' ring was NOT superseded or touched.
        assert room.backup_deadline("15m")["data"]["message_id"] == existing_15m["message_id"]
        assert room.backup_deadline("daily")["data"]["n"] == 1
        assert room.backup_deadline("verify")["data"]["n"] == 1

        # 5. Re-running `due --first` is idempotent: every key is already_present.
        rc2 = oc_backup.main(["--config", str(cfg_path), "due", "--first", "--json"])
        assert rc2 == 0
        payload2 = json.loads(capsys.readouterr().out)
        assert payload2["issued"] == []
        assert payload2["already_present"] == ["15m", "daily", "verify"]

        # 6. `health.evaluate_health` reads due rings via Room, formats passed_at ISO-8601 when passed, and turns red.
        v_waiting = health.evaluate_health(cat, cat.local_root, _FakeSystemd(), t0, decisions_dir=cat.decisions_dir, room=room)
        assert v_waiting.state == "ok"
        assert v_waiting.due["15m"]["state"] == "waiting"
        assert v_waiting.due["15m"]["passed_at"] is None

        passed_ts = datetime(2026, 12, 15, 10, 45, 0, tzinfo=timezone.utc).timestamp()
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_at = ? WHERE id = ?",
                (passed_ts, existing_15m["message_id"]),
            )
        v_passed = health.evaluate_health(cat, cat.local_root, _FakeSystemd(), t0, decisions_dir=cat.decisions_dir, room=room)
        assert v_passed.state == "red"
        assert v_passed.due["15m"]["state"] == "passed"
        assert v_passed.due["15m"]["passed_at"] == "2026-12-15T10:45:00Z"
        assert any("15m" in p and "2026-12-15T10:45:00Z" in p for p in v_passed.problems), v_passed.problems
    finally:
        store.close()


def test_first_refuses_due_key_mismatch(tmp_path, monkeypatch, capsys):
    """N-10 / U8-P9: `due --first` refuses by name any configured key missing from backup_due_s OR any due for an unconfigured key."""
    import oc_backup
    from backup import health
    from backup.decisions import GuardError

    store = _make_full_store()
    room = Room.over(store)
    try:
        _seed_primary(store, "mgr-primary-1")
        t0 = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)

        # Case 1: configured key 'verify' missing from backup_due_s -> refuses by name with zero rings written.
        cat_missing, cfg_missing = _make_first_catalog(tmp_path / "missing", due_override={"15m": 2700, "daily": 93600})
        with pytest.raises(GuardError, match="verify"):
            health.due_first(cat_missing, store=store, caller="mgr-primary-1", env={}, now=t0.timestamp())
        assert room.backup_deadline("15m")["code"] == "not_found"

        # Case 2: unconfigured key 'library-daily' present in backup_due_s (library_root is None) -> refuses by name.
        cat_extra, cfg_extra = _make_first_catalog(
            tmp_path / "extra",
            due_override={"15m": 2700, "daily": 93600, "verify": 691200, "library-daily": 93600},
        )
        with pytest.raises(GuardError, match="library-daily"):
            health.due_first(cat_extra, store=store, caller="mgr-primary-1", env={}, now=t0.timestamp())
        assert room.backup_deadline("15m")["code"] == "not_found"

        # CLI also exits non-zero naming the mismatched key on stderr.
        monkeypatch.setattr(
            engine,
            "default_ports",
            lambda: engine.BackupPorts(
                _FakeSystemd(),
                vault.DefaultLibrarySettingsPort(),
                vault.DefaultSudoReadPort(),
                _FixedClock(t0),
                store=store,
                env={"OPENCODE_SESSION_ID": "mgr-primary-1"},
            ),
        )
        assert oc_backup.main(["--config", str(cfg_missing), "due", "--first"]) == vault.EXIT_FAILED
        assert "verify" in capsys.readouterr().err
        assert oc_backup.main(["--config", str(cfg_extra), "due", "--first"]) == vault.EXIT_FAILED
        assert "library-daily" in capsys.readouterr().err
    finally:
        store.close()


def test_first_ring_names_its_caller_not_a_unit(tmp_path):
    """N-10 / U8-P9: first ring's sender and body name the role:primary caller and act time, never a systemd unit or backup run."""
    from backup import health

    store = _make_full_store()
    room = Room.over(store)
    cat, _cfg_path = _make_first_catalog(tmp_path)
    try:
        _seed_primary(store, "mgr-primary-42")
        t0 = datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc)
        res = health.due_first(cat, store=store, caller="mgr-primary-42", env={}, now=t0.timestamp())
        assert [row["key"] for row in res["issued"]] == ["15m", "daily", "verify"]

        for key in ("15m", "daily", "verify"):
            msg = room.backup_deadline(key)["data"]["message"]
            assert msg["sender"] == "mgr-primary-42"
            assert msg["to"] == "role:primary"
            assert msg["key"] == f"backup-due:{key}:1"
            body = msg["body"]
            assert "mgr-primary-42" in body
            assert "2026-12-15T11:00:00Z" in body
            assert "wsl-backup-" not in body
            assert "job:" not in body
            assert "snapshot:" not in body
    finally:
        store.close()
