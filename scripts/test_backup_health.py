"""Behavior tests for scripts/backup/health.py (MasterSpec [ap:K22O85] §5.3, §5.4, C6/C9/C10/C18)."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from backup import catalog, decisions, engine, health, vault
from backup.decisions import DecisionRequest
from backup.health import (
    ItemNotice,
    UnitState,
    ack_alarms,
    evaluate_health,
    latch_domain_alarms,
    load_alarms,
    publish_health,
    read_health_observer,
    reconcile_alarms,
    render_text,
    render_unaccounted,
)


class _FakeSystemd:
    def __init__(self, units: dict[str, UnitState] | None = None) -> None:
        self._units = units or {}

    def unit_states(self, units):
        return dict(self._units)


class _FixedClock:
    def __init__(self, dt: datetime) -> None:
        self.dt = dt

    def utc_now(self) -> datetime:
        return self.dt

    def local_now(self) -> datetime:
        return self.dt.astimezone()


def _make_multi_tier_env(tmp_path: Path):
    home = tmp_path / "home"
    local_root = tmp_path / "vault"
    state_dir = tmp_path / "state"
    dec_dir = tmp_path / "decisions"
    daemon = tmp_path / "daemon"
    (home / ".config" / "opencode").mkdir(parents=True)
    (home / ".config" / "opencode" / "cfg.json").write_text('{"a": 1}\n', encoding="utf-8")
    coh = daemon / "cartographer_jobs" / ".coherence" / ("a" * 32)
    coh.mkdir(parents=True)
    nodes_file = daemon / "nodes.json"
    # A real NEXUS v1 envelope: snapshot_schema_version 1 with the list under nodes_export.nodes.
    nodes_file.write_text(
        json.dumps(
            {
                "snapshot_schema_version": 1,
                "snapshot_timestamp": "2026-12-09T10:00:00Z",
                "epoch_number": 12,
                "epoch_id": "e" * 32,
                "publication_kind": "full_refresh",
                "nodes_export": {"nodes": [{"id": i} for i in range(1200)]},
            }
        ),
        encoding="utf-8",
    )
    (coh / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "updated_at": "2026-12-09T10:00:00Z",
                "base_snapshot_path": str(nodes_file),
            }
        ),
        encoding="utf-8",
    )
    cfg = {
        "schema_version": 2,
        "user": "tester",
        "home": str(home),
        "local_root": str(local_root),
        "state_dir": str(state_dir),
        "decisions_dir": str(dec_dir),
        "universal_excludes": ["*.lock", "*.pid", "*.tmp", "*.part"],
        "watched_roots": [".config"],
        "known_unbacked": {},
        "known_ephemeral": {},
        "retention_domains": {
            "ladder": {"keep": {"15m": 4, "hourly": 4, "6h": 4, "daily": 4, "weekly": 2, "monthly": 2}, "max_removals_per_run": 4},
            "nodes": {"keep": {"1h": 4, "daily": 4}, "max_removals_per_run": 4},
            "host": {"keep": {"6h": 4, "daily": 4}, "max_removals_per_run": 4},
        },
        "ladder": {"15m": 4, "hourly": 4, "6h": 4, "daily": 4, "weekly": 2, "monthly": 2},
        "max_removals_per_run": 4,
        "shrink": {"limit": 0.3, "min_files": 5, "tree_min_bytes": 1024, "db_min_bytes": 1024},
        "backup_due_s": {"15m": 2700, "1h": 9000, "daily": 93600, "verify": 691200},
        "stage_reserve_bytes": 1024 * 1024,
        "gzip_workers": 2,
        "groups": {
            "A": {
                "title": "allowlist A",
                "kind": "tree",
                "criticality": "critical",
                "retention_domain": "ladder",
                "shrink_policy": "strict",
                "sources": [".config/opencode"],
                "required": [".config/opencode"],
                "exclude": [],
                "tiers": ["15m", "daily"],
            },
            "G": {
                "title": "Workflowy nodes",
                "kind": "nodes",
                "root": str(daemon),
                "criticality": "critical",
                "retention_domain": "nodes",
                "shrink_policy": "floor_only",
                "shrink_floor": {"min_nodes": 1000},
                "folder": "nodes",
                "tiers": ["1h"],
            },
        },
    }
    for domain in cfg["retention_domains"].values():
        domain["keep"]["max_copies"] = 1000
    cfg_path = tmp_path / "backup.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat = catalog.load_catalog(cfg_path, dec_dir)
    vault.init_vaults(cat)
    return cat, home, local_root, state_dir, dec_dir


def _no_due_ports(sd, dt: datetime) -> engine.BackupPorts:
    return engine.BackupPorts(
        sd,
        vault.DefaultLibrarySettingsPort(),
        vault.DefaultSudoReadPort(),
        _FixedClock(dt),
        due_ring_port=lambda *_a, **_kw: [],
    )


def test_unrelated_tier_publish_never_masks_stale_15m_or_advances_last_success(tmp_path):
    cat, home, local_root, _state, dec_dir = _make_multi_tier_env(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    sd = _FakeSystemd()

    # Daily (also refreshes 15m groups) + 1h at T0 -> ok.
    assert engine.run_tier(cat, "daily", _no_due_ports(sd, t0))[0] == 0
    assert engine.run_tier(cat, "1h", _no_due_ports(sd, t0 + timedelta(minutes=5)))[0] == 0

    h0 = json.loads((local_root / "receipts" / "health.json").read_text(encoding="utf-8"))
    assert h0["state"] == "ok"
    assert h0["schema"] == "backup-health/2"
    assert "stale" not in h0["tiers"]["15m"]
    assert not (local_root / "receipts" / "last-success.json").exists()

    # Now 65 minutes pass WITHOUT any 15m run, and an hourly 1h run publishes at T0+65m!
    t_late = t0 + timedelta(minutes=65)
    code, _ = engine.run_tier(cat, "1h", _no_due_ports(sd, t_late))
    assert code == 0

    # 1h publish MUST preserve 15m's recorded last_good_at without advancing it, emit zero clock 'stale' flags,
    # keep state=='ok' (never red by elapsed age), AND MUST NOT write the retired last-success.json shim!
    h_late = json.loads((local_root / "receipts" / "health.json").read_text(encoding="utf-8"))
    assert h_late["tiers"]["15m"]["last_good_at"] == h0["tiers"]["15m"]["last_good_at"]
    assert "stale" not in h_late["tiers"]["15m"]
    assert "stale" not in h_late["tiers"]["1h"]
    assert h_late["state"] == "ok"
    assert h_late["schema"] == "backup-health/2"
    assert not (local_root / "receipts" / "last-success.json").exists()


def test_evaluate_health_is_strictly_read_only_and_observer_reads_missing_as_red(tmp_path):
    cat, _home, local_root, _state, dec_dir = _make_multi_tier_env(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)

    # Missing health.json reads as red on observer read (NEVER ok).
    obs_missing = read_health_observer(local_root)
    assert obs_missing["state"] == "red"

    # Corrupt health.json reads as red.
    (local_root / "receipts" / "health.json").write_text("{corrupt", encoding="utf-8")
    assert read_health_observer(local_root)["state"] == "red"
    (local_root / "receipts" / "health.json").unlink()

    # Legacy ALARM.json placed on disk -> evaluate_health MUST NOT modify or rename ALARM.json or create health.json!
    legacy = local_root / "receipts" / "ALARM.json"
    legacy.write_text(json.dumps({"since": "2026-12-09T09:00:00Z", "alarms": [{"group": "A", "kind": "shrink", "detail": "A shrank"}]}), encoding="utf-8")
    verdict = evaluate_health(cat, local_root, _FakeSystemd(), t0, decisions_dir=dec_dir)
    assert verdict.state == "red"
    assert "ladder" in verdict.alarms
    assert legacy.exists()
    assert not (local_root / "receipts" / "health.json").exists()
    assert not (local_root / "receipts" / "alarms.json").exists()


def test_alarms_v2_migration_per_domain_ack_and_no_alarm_json_writer(tmp_path):
    cat, _home, local_root, _state, dec_dir = _make_multi_tier_env(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    sd = _FakeSystemd()
    assert engine.run_tier(cat, "daily", _no_due_ports(sd, t0))[0] == 0
    assert engine.run_tier(cat, "1h", _no_due_ports(sd, t0 + timedelta(minutes=2)))[0] == 0

    # Drop legacy ALARM.json for ladder + latch a v2 alarm on nodes -> one-time migration renames ALARM.json and writes alarms.json!
    legacy = local_root / "receipts" / "ALARM.json"
    legacy.write_text(json.dumps({"since": "2026-12-09T09:30:00Z", "alarms": [{"group": "A", "kind": "shrink", "detail": "old A shrink"}]}), encoding="utf-8")
    migrated = reconcile_alarms(local_root, cat, t0 + timedelta(minutes=3))
    assert "ladder" in migrated
    assert not legacy.exists()
    assert list((local_root / "receipts").glob("alarm-*-migrated.json"))
    assert (local_root / "receipts" / "alarms.json").is_file()

    # Latch second domain alarm -> never creates ALARM.json.
    latch_domain_alarms(
        local_root,
        cat,
        [{"domain": "nodes", "group": "G", "kind": "emptied", "detail": "G below floor"}],
        "20261209T1005Z-1h-nodes",
        t0 + timedelta(minutes=5),
    )
    assert not legacy.exists()
    assert set(load_alarms(local_root, cat)) == {"ladder", "nodes"}

    # Ack only 'nodes' -> 'ladder' stays latched, 'nodes' archived.
    acked1 = ack_alarms(cat, local_root, domain="nodes", systemd_port=sd, now=t0 + timedelta(minutes=6))
    assert acked1 == ["nodes"]
    assert set(load_alarms(local_root, cat)) == {"ladder"}
    assert list((local_root / "receipts").glob("alarm-*-nodes-acknowledged.json"))

    # Bare ack (domain=None) clears remaining domains and republishes health.json -> ok!
    acked2 = ack_alarms(cat, local_root, systemd_port=sd, now=t0 + timedelta(minutes=7))
    assert acked2 == ["ladder"]
    assert load_alarms(local_root, cat) == {}
    h_after = json.loads((local_root / "receipts" / "health.json").read_text(encoding="utf-8"))
    assert h_after["state"] == "ok" and h_after["alarm"] is False


def test_degraded_revelation_from_run_1_ignore_exit_and_unit_failure(tmp_path):
    cat, home, local_root, _state, dec_dir = _make_multi_tier_env(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    sd_ok = _FakeSystemd()
    assert engine.run_tier(cat, "daily", _no_due_ports(sd_ok, t0))[0] == 0
    assert engine.run_tier(cat, "1h", _no_due_ports(sd_ok, t0 + timedelta(minutes=1)))[0] == 0

    bad_path = str(home / ".config" / "opencode" / "flaky.sqlite3")
    notice = ItemNotice(
        code="incidental_sqlite_unrecoverable",
        group="A",
        path=bad_path,
        detail="corrupt page",
        first_seen="2026-12-09T10:02:00Z",
        consecutive=1,
        pinned_snapshot="20261209T1000Z-daily",
    ).to_dict()

    v_deg = evaluate_health(cat, local_root, sd_ok, t0 + timedelta(minutes=2), decisions_dir=dec_dir, extra_notices=[notice])
    assert v_deg.state == "degraded"
    text = render_text(v_deg)
    assert "DEGRADED" in text
    assert "incidental_sqlite_unrecoverable" in text
    assert "consecutive=1" in text
    assert "pinned=20261209T1000Z-daily" in text

    # publish_health on degraded writes health.json and never the retired last-success.json shim.
    publish_health(v_deg, local_root)
    assert not (local_root / "receipts" / "last-success.json").exists()
    assert json.loads((local_root / "receipts" / "health.json").read_text(encoding="utf-8"))["state"] == "degraded"

    # Active ignore decision returns state cleanly to ok and clears pin (C1).
    Path(bad_path).write_text("dummy", encoding="utf-8")
    decisions.create_decision(
        DecisionRequest("ignore", [bad_path], "dan", "[ap:TEST]", "ignore noisy scratch"), cat, dec_dir
    )
    v_ign = evaluate_health(cat, local_root, sd_ok, t0 + timedelta(minutes=3), decisions_dir=dec_dir, extra_notices=[notice])
    assert v_ign.state == "ok"
    assert v_ign.notices[0]["code"] == "ignored_degraded"
    assert v_ign.notices[0]["pinned_snapshot"] is None

    # Failed systemd unit without newer ok|degraded run of SAME tier turns state red.
    sd_fail = _FakeSystemd(
        {
            "wsl-backup-15m.service": UnitState(
                name="wsl-backup-15m.service",
                result="timeout",
                started_at="2026-12-09T10:05:00Z",
                exited_at="2026-12-09T10:06:00Z",
            )
        }
    )
    v_red = evaluate_health(cat, local_root, sd_fail, t0 + timedelta(minutes=7), decisions_dir=dec_dir)
    assert v_red.state == "red"
    assert any("wsl-backup-15m.service" in p for p in v_red.problems)

    # render_unaccounted sanity check.
    assert "no unaccounted entries" in render_unaccounted([])


def test_health_subprocesses_carry_no_unapproved_timeout(monkeypatch):
    """WO-4: DefaultSystemdPort.unit_states and _tool_commit invoke subprocess.run without timeout=."""
    import subprocess
    from backup import health

    seen: list[dict] = []

    class _Done:
        returncode = 0
        stdout = b""
        stderr = b""

    def fake_run(argv, **kwargs):
        seen.append({"argv": list(argv), "kwargs": dict(kwargs)})
        done = _Done()
        if kwargs.get("text"):
            done.stdout = "abc1234\n"  # type: ignore[assignment]
            done.stderr = ""  # type: ignore[assignment]
        return done

    monkeypatch.setattr(subprocess, "run", fake_run)
    port = health.DefaultSystemdPort()
    port.unit_states(["wsl-backup-15m.service"])
    commit = health._tool_commit()
    assert commit == "abc1234"
    assert len(seen) == 2
    for call in seen:
        assert "timeout" not in call["kwargs"]


# ---------------------------------------------------------------- Backup alarm lifecycle & published-source identity ([ap:F7GXN8] rev 2)


def _load_backup_status_module():
    pane_dir = str(SCRIPTS_DIR.parent / "transcription-pane")
    if pane_dir not in sys.path:
        sys.path.insert(0, pane_dir)
    import backup_status

    return backup_status


def _make_lifecycle_env(
    tmp_path: Path,
    *,
    v_tiers: Sequence[str] = (),
    v_required: bool = False,
    a_required: Sequence[str] = (".config/opencode",),
    with_n: bool = False,
    with_g: bool = False,
):
    import sqlite3

    home = tmp_path / "home"
    local_root = tmp_path / "vault"
    state_dir = tmp_path / "state"
    dec_dir = tmp_path / "decisions"
    (home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
    (home / ".config" / "opencode" / "cfg.json").write_text('{"a": 1}\n', encoding="utf-8")

    groups: dict[str, dict] = {
        "A": {
            "title": "allowlist A",
            "kind": "tree",
            "criticality": "critical",
            "retention_domain": "ladder",
            "shrink_policy": "strict",
            "sources": [".config/opencode", ".config/removed"],
            "required": list(a_required),
            "exclude": [],
            "tiers": ["15m", "daily"],
        },
        "V": {
            "title": "Manager App v2 conversation database (retired at C7)",
            "kind": "sqlite",
            "source": ".local/state/opencode-companion/manager-v2/v2.sqlite3",
            "criticality": "standard",
            "retention_domain": "ladder",
            "shrink_policy": "strict",
            "required": v_required,
            "tiers": list(v_tiers),
        },
    }
    retention_domains: dict[str, dict] = {
        "ladder": {"keep": {"15m": 4, "hourly": 4, "6h": 4, "daily": 4, "weekly": 0, "monthly": 0}, "max_removals_per_run": 4},
    }
    backup_due_s: dict[str, int] = {"15m": 2700, "daily": 93600, "verify": 691200}

    if with_n:
        n_db = home / ".local" / "state" / "opencode-companion" / "engine" / "engine.sqlite3"
        n_db.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(n_db))
        try:
            con.execute("CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY, v TEXT)")
            con.execute("INSERT OR REPLACE INTO t VALUES (1, 'eng')")
            con.commit()
        finally:
            con.close()
        groups["N"] = {
            "title": "engine DB",
            "kind": "sqlite",
            "source": ".local/state/opencode-companion/engine/engine.sqlite3",
            "criticality": "critical",
            "retention_domain": "engine",
            "shrink_policy": "strict",
            "folder": "engine",
            "required": True,
            "tiers": ["15m", "daily"],
        }
        retention_domains["engine"] = {"keep": {"15m": 4, "hourly": 4, "daily": 4, "weekly": 4}, "max_removals_per_run": 4}

    if with_g:
        daemon = tmp_path / "daemon"
        coh = daemon / "cartographer_jobs" / ".coherence" / ("a" * 32)
        coh.mkdir(parents=True, exist_ok=True)
        nodes_file = daemon / "nodes.json"
        nodes_file.write_text(
            json.dumps(
                {
                    "snapshot_schema_version": 1,
                    "snapshot_timestamp": "2026-12-17T10:00:00Z",
                    "epoch_number": 1,
                    "epoch_id": "e" * 32,
                    "publication_kind": "full_refresh",
                    "nodes_export": {"nodes": [{"id": i} for i in range(1200)]},
                }
            ),
            encoding="utf-8",
        )
        (coh / "manifest.json").write_text(
            json.dumps({"schema_version": 1, "updated_at": "2026-12-17T10:00:00Z", "base_snapshot_path": str(nodes_file)}),
            encoding="utf-8",
        )
        groups["G"] = {
            "title": "Workflowy nodes",
            "kind": "nodes",
            "root": str(daemon),
            "criticality": "critical",
            "retention_domain": "nodes",
            "shrink_policy": "floor_only",
            "shrink_floor": {"min_nodes": 1000},
            "folder": "nodes",
            "tiers": ["1h"],
        }
        retention_domains["nodes"] = {"keep": {"max_copies": 1000, "1h": 4, "daily": 4}, "max_removals_per_run": 4}
        backup_due_s["1h"] = 9000

    cfg = {
        "schema_version": 2,
        "user": "tester",
        "home": str(home),
        "local_root": str(local_root),
        "state_dir": str(state_dir),
        "decisions_dir": str(dec_dir),
        "universal_excludes": ["*.lock", "*.pid", "*.tmp", "*.part"],
        "watched_roots": [".config"],
        "known_unbacked": {},
        "known_ephemeral": {},
        "retention_domains": retention_domains,
        "ladder": {"15m": 4, "hourly": 4, "6h": 4, "daily": 4, "weekly": 0, "monthly": 0},
        "max_removals_per_run": 4,
        "shrink": {"limit": 0.3, "min_files": 5, "tree_min_bytes": 1024, "db_min_bytes": 1024},
        "backup_due_s": backup_due_s,
        "stage_reserve_bytes": 1024 * 1024,
        "gzip_workers": 2,
        "groups": groups,
    }
    for domain in cfg["retention_domains"].values():
        domain["keep"]["max_copies"] = 1000
    cfg_path = tmp_path / "backup.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat = catalog.load_catalog(cfg_path, dec_dir)
    vault.init_vaults(cat)
    return cat, cfg_path, cfg, home, local_root, state_dir, dec_dir


def test_tool_commit_reads_materialized_published_snapshot_without_git(tmp_path, monkeypatch):
    """[ap:F7GXN8] Cause 1 (new behavior): _tool_commit reads real SourceStore.materialize identity without .git."""
    import subprocess
    import published_source

    src_repo = tmp_path / "src_repo"
    (src_repo / "scripts").mkdir(parents=True)
    (src_repo / "scripts" / "oc_backup.py").write_text("# stub\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(src_repo), "init", "-q", "-b", "main"], check=True)
    subprocess.run(["git", "-C", str(src_repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(src_repo), "config", "user.name", "Tester"], check=True)
    subprocess.run(["git", "-C", str(src_repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(src_repo), "commit", "-qm", "initial"], check=True)
    commit = subprocess.check_output(["git", "-C", str(src_repo), "rev-parse", "HEAD"], text=True).strip()

    store = published_source.SourceStore(
        repositories={"opencode-companion": src_repo},
        root=tmp_path / "runtime",
    )
    published = store.materialize("opencode-companion", commit)
    assert not (published.root / ".git").exists()
    assert (published.root / ".published-source.json").is_file()

    cat, cfg_path, cfg, _home, local_root, _state, dec_dir = _make_lifecycle_env(tmp_path / "env")
    lib_root = tmp_path / "env" / "library"
    cfg["library_root"] = str(lib_root)
    cfg["library_credentials"] = "none"
    cfg["library_retention"] = {"daily": 2, "weekly": 2}
    cfg["groups"]["A"]["library"] = {"daily": True}
    cfg["retention_domains"]["library-daily"] = {"keep": {"daily": 2, "monthly": 0, "max_copies": 1000}, "max_removals_per_run": 4}
    cfg["retention_domains"]["library-weekly"] = {"keep": {"weekly": 2, "max_copies": 1000}, "max_removals_per_run": 4}
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat = catalog.load_catalog(cfg_path, dec_dir)
    vault.init_vaults(cat)

    t0 = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)
    sd = _FakeSystemd()

    monkeypatch.setattr(health, "HERE", published.root / "scripts")
    assert health._tool_commit() == commit

    code, run_entry = engine.run_tier(cat, "15m", _no_due_ports(sd, t0))
    assert code == 0, run_entry
    snap_receipt = json.loads((local_root / "snapshots" / run_entry["snapshots"][0] / "receipt.json").read_text(encoding="utf-8"))
    assert snap_receipt["commit"] == commit

    lib_code, lib_entry = engine.run_library(cat, _no_due_ports(sd, t0 + timedelta(minutes=2)), weekly=False)
    assert lib_code == 0 and lib_entry is not None, lib_entry
    assert lib_entry["moved"], lib_entry
    daily_set = lib_entry["moved"][0]
    lib_receipt = json.loads((lib_root / "daily" / daily_set / "receipt.json").read_text(encoding="utf-8"))
    assert lib_receipt["commit"] == commit

    verdict = evaluate_health(cat, local_root, sd, t0 + timedelta(minutes=3), decisions_dir=dec_dir)
    assert verdict.tool_commit == commit
    assert verdict.state == "ok"
    assert verdict.problems == []


def test_tool_commit_fails_closed_on_corrupt_published_manifest_inside_git_repo(tmp_path, monkeypatch):
    """[ap:F7GXN8] Cause 1 fail-closed (new behavior): corrupt .published-source.json never falls back to git."""
    import subprocess

    git_checkout = tmp_path / "git_checkout"
    (git_checkout / "scripts").mkdir(parents=True)
    (git_checkout / "scripts" / "oc_backup.py").write_text("# stub\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(git_checkout), "init", "-q", "-b", "main"], check=True)
    subprocess.run(["git", "-C", str(git_checkout), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(git_checkout), "config", "user.name", "Tester"], check=True)
    subprocess.run(["git", "-C", str(git_checkout), "add", "."], check=True)
    subprocess.run(["git", "-C", str(git_checkout), "commit", "-qm", "initial"], check=True)

    cat, _cfg_path, _cfg, _home, local_root, _state, dec_dir = _make_lifecycle_env(tmp_path / "env")
    t0 = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)
    sd = _FakeSystemd()
    assert engine.run_tier(cat, "15m", _no_due_ports(sd, t0))[0] == 0

    monkeypatch.setattr(health, "HERE", git_checkout / "scripts")
    manifest = git_checkout / ".published-source.json"

    for payload in ("{corrupt", json.dumps({"schema": 99})):
        manifest.write_text(payload, encoding="utf-8")
        commit_val = health._tool_commit()
        assert commit_val.startswith("not known"), commit_val
        verdict = evaluate_health(cat, local_root, sd, t0 + timedelta(minutes=1), decisions_dir=dec_dir)
        assert verdict.state == "red"
        assert any("tool_commit:" in p for p in verdict.problems), verdict.problems


def test_retired_sqlite_v_read_only_status_and_app_projection_clear(tmp_path):
    """[ap:F7GXN8] Cause 2a (new behavior): retired V alarm/notice clears in read-only evaluate_health and real BackupStatus._problems."""
    backup_status = _load_backup_status_module()
    cat, _cfg_path, _cfg, home, local_root, _state, dec_dir = _make_lifecycle_env(
        tmp_path, v_tiers=(), v_required=False
    )
    t0 = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)
    sd = _FakeSystemd()
    assert engine.run_tier(cat, "15m", _no_due_ports(sd, t0))[0] == 0

    raw_alarm_entry = {
        "domain": "ladder",
        "group": "V",
        "raised_at": "2026-12-17T15:46:19Z",
        "snapshot": "20261217T1545Z-15m",
        "kind": "missing_required",
        "detail": "required source .local/state/opencode-companion/manager-v2/v2.sqlite3 is missing",
        "files_before": None,
        "files_after": None,
        "bytes_before": None,
        "bytes_after": None,
        "credits_applied": [],
    }
    alarms_path = local_root / "receipts" / "alarms.json"
    alarms_payload = json.dumps({"schema": "backup-alarms/2", "schema_version": 2, "domains": {"ladder": raw_alarm_entry}})
    alarms_path.write_text(alarms_payload, encoding="utf-8")

    health_path = local_root / "receipts" / "health.json"
    prev_h = json.loads(health_path.read_text(encoding="utf-8"))
    prev_h["notices"] = [
        ItemNotice(
            code="degraded_capture",
            group="V",
            path=str(home),
            detail="missing source",
            first_seen="2026-12-17T13:38:35Z",
            consecutive=5,
            pinned_snapshot="20261217T1015Z-15m",
        ).to_dict()
    ]
    prev_h["unaccounted"] = [
        {
            "item_id": "ua-deadbeef0001",
            "canonical_path": str(home),
            "watched_root": str(home),
            "source_kind": "degraded_capture",
            "pending_decision_id": None,
            "hints": {"group": "V", "degraded_code": "degraded_capture"},
        }
    ]
    health_path.write_text(json.dumps(prev_h), encoding="utf-8")

    before_bytes = alarms_path.read_bytes()
    verdict = evaluate_health(cat, local_root, sd, t0 + timedelta(minutes=2), decisions_dir=dec_dir)

    assert alarms_path.read_bytes() == before_bytes
    assert health._strict_critical_alarm_exists({"ladder": raw_alarm_entry}, cat) is False
    assert verdict.state == "ok", verdict.problems
    assert verdict.alarms == {}
    assert verdict.alarm is False
    assert verdict.domains["ladder"]["alarm"] is None
    assert verdict.problems == []
    assert verdict.warnings == []
    assert not any(n.get("group") == "V" for n in verdict.notices)
    assert not any(u.get("source_kind") == "degraded_capture" and (u.get("hints") or {}).get("group") == "V" for u in verdict.unaccounted)

    rows, _texts = backup_status._problems(verdict.to_dict())
    assert rows == []


def test_ended_tree_and_sqlite_required_obligations_supersede_cleanly(tmp_path):
    """[ap:F7GXN8] Cause 2d (new behavior): ended tree source requirement and sqlite required=False supersede cleanly."""
    cat1, cfg_path, cfg, _home, local_root, _state, dec_dir = _make_lifecycle_env(
        tmp_path,
        v_tiers=("15m",),
        v_required=True,
        a_required=(".config/opencode", ".config/removed"),
    )
    t0 = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)
    sd = _FakeSystemd()

    # 1. Active tree A latches missing_required with structured source; verify source is preserved on disk.
    latch_domain_alarms(
        local_root,
        cat1,
        [
            {
                "domain": "ladder",
                "group": "A",
                "kind": "missing_required",
                "source": ".config/removed",
                "detail": "required source .config/removed is missing",
            }
        ],
        "20261218T0600Z-15m",
        t0,
    )
    stored = json.loads((local_root / "receipts" / "alarms.json").read_text(encoding="utf-8"))
    assert stored["domains"]["ladder"].get("source") == ".config/removed"
    assert "ladder" in load_alarms(local_root, cat1)

    # Remove only .config/removed from A.required while keeping .config/opencode required -> superseded!
    cfg["groups"]["A"]["required"] = [".config/opencode"]
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat2 = catalog.load_catalog(cfg_path, dec_dir)
    assert load_alarms(local_root, cat2) == {}
    sup: list[str] = []
    remaining = health.reconcile_alarms(local_root, cat2, t0 + timedelta(minutes=1), superseded_out=sup)
    assert remaining == {}
    assert sup == ["ladder"]
    assert list((local_root / "receipts").glob("alarm-*-ladder-superseded.json"))

    # 2. Active sqlite V with required=True latches missing_required (even without source), then switches required=False.
    (local_root / "receipts" / "alarms.json").write_text(
        json.dumps(
            {
                "schema": "backup-alarms/2",
                "schema_version": 2,
                "domains": {
                    "ladder": {
                        "domain": "ladder",
                        "group": "V",
                        "raised_at": "2026-12-18T06:02:00Z",
                        "snapshot": "20261218T0600Z-15m",
                        "kind": "missing_required",
                        "detail": "required source v2.sqlite3 is missing",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    assert "ladder" in load_alarms(local_root, cat2)
    cfg["groups"]["V"]["required"] = False
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat3 = catalog.load_catalog(cfg_path, dec_dir)
    assert cat3.groups["V"].tiers == ("15m",) and cat3.groups["V"].required == ()
    assert load_alarms(local_root, cat3) == {}
    remaining3 = health.reconcile_alarms(local_root, cat3, t0 + timedelta(minutes=3))
    assert remaining3 == {}
    assert len(list((local_root / "receipts").glob("alarm-*-ladder-superseded*.json"))) >= 2
    assert evaluate_health(cat3, local_root, sd, t0 + timedelta(minutes=4), decisions_dir=dec_dir).alarms == {}


def test_ack_alarms_republishes_health_when_reconcile_cleared_all_or_target_domain(tmp_path):
    """[ap:F7GXN8] Cause 2d (new behavior): ack_alarms republishes health.json on early return when reconcile superseded alarms."""
    cat, _cfg_path, _cfg, _home, local_root, _state, dec_dir = _make_lifecycle_env(
        tmp_path, v_tiers=(), v_required=False, with_g=True
    )
    t0 = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)
    sd = _FakeSystemd()
    assert engine.run_tier(cat, "15m", _no_due_ports(sd, t0))[0] == 0
    assert engine.run_tier(cat, "1h", _no_due_ports(sd, t0 + timedelta(minutes=1)))[0] == 0

    v_entry = {
        "domain": "ladder",
        "group": "V",
        "raised_at": "2026-12-17T15:46:19Z",
        "snapshot": "20261217T1545Z-15m",
        "kind": "missing_required",
        "detail": "v2.sqlite3 missing",
    }
    # Case A: reconcile clears the sole alarm (domains becomes empty) -> returns [], republishes ok health.json.
    (local_root / "receipts" / "alarms.json").write_text(
        json.dumps({"schema": "backup-alarms/2", "schema_version": 2, "domains": {"ladder": v_entry}}),
        encoding="utf-8",
    )
    health_path = local_root / "receipts" / "health.json"
    stale_red = json.loads(health_path.read_text(encoding="utf-8"))
    stale_red["state"] = "red"
    stale_red["alarm"] = True
    stale_red["alarms"] = {"ladder": v_entry}
    health_path.write_text(json.dumps(stale_red), encoding="utf-8")

    acked_a = ack_alarms(cat, local_root, domain="ladder", systemd_port=sd, now=t0 + timedelta(minutes=2))
    assert acked_a == []
    assert not list((local_root / "receipts").glob("alarm-*-ladder-acknowledged*.json"))
    assert list((local_root / "receipts").glob("alarm-*-ladder-superseded*.json"))
    h_a = json.loads(health_path.read_text(encoding="utf-8"))
    assert h_a["state"] == "ok" and h_a["alarm"] is False and h_a["alarms"] == {}

    # Case B: reconcile clears ladder while active nodes domain remains -> domain='ladder' returns [], republishes health.json without ladder.
    g_entry = {
        "domain": "nodes",
        "group": "G",
        "raised_at": "2026-12-18T06:01:00Z",
        "snapshot": "20261218T0601Z-1h-nodes",
        "kind": "shrink",
        "detail": "G shrank",
    }
    (local_root / "receipts" / "alarms.json").write_text(
        json.dumps({"schema": "backup-alarms/2", "schema_version": 2, "domains": {"ladder": v_entry, "nodes": g_entry}}),
        encoding="utf-8",
    )
    stale_both = json.loads(health_path.read_text(encoding="utf-8"))
    stale_both["state"] = "red"
    stale_both["alarms"] = {"ladder": v_entry, "nodes": g_entry}
    health_path.write_text(json.dumps(stale_both), encoding="utf-8")

    acked_b = ack_alarms(cat, local_root, domain="ladder", systemd_port=sd, now=t0 + timedelta(minutes=3))
    assert acked_b == []
    assert set(load_alarms(local_root, cat)) == {"nodes"}
    h_b = json.loads(health_path.read_text(encoding="utf-8"))
    assert set(h_b["alarms"]) == {"nodes"}
    assert "ladder" not in h_b["alarms"]


def test_retired_standard_group_zero_copies_emits_no_warning(tmp_path):
    """[ap:F7GXN8] Cause 2d (new behavior): retired standard group V with zero snapshots emits no no-copy warning."""
    cat, _cfg_path, _cfg, _home, local_root, _state, dec_dir = _make_lifecycle_env(
        tmp_path, v_tiers=(), v_required=False
    )
    t0 = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)
    sd = _FakeSystemd()
    assert engine.run_tier(cat, "15m", _no_due_ports(sd, t0))[0] == 0
    verdict = evaluate_health(cat, local_root, sd, t0 + timedelta(minutes=1), decisions_dir=dec_dir)
    assert "V" not in verdict.groups
    assert not any("group V" in w for w in verdict.warnings), verdict.warnings
    assert verdict.state == "ok"


def test_reconcile_alarms_c12_write_order_retry_and_nondict_fail_closed(tmp_path, monkeypatch):
    """[ap:F7GXN8] C12 ordering/retry evidence & non-dict fail-closed: archive -> alarms.json -> ALARM.json rename."""
    cat, _cfg_path, _cfg, _home, local_root, _state, _dec = _make_lifecycle_env(
        tmp_path, v_tiers=(), v_required=False, with_g=True
    )
    receipts = local_root / "receipts"
    legacy = receipts / "ALARM.json"
    legacy.write_text(
        json.dumps(
            {
                "since": "2026-12-17T15:00:00Z",
                "alarms": [
                    {"group": "V", "kind": "missing", "detail": "retired V missing"},
                    {"group": "G", "kind": "shrink", "source": "nodes.json", "detail": "G below floor"},
                ],
            }
        ),
        encoding="utf-8",
    )

    real_write = health.write_json_atomic
    fail_once = {"armed": True}

    def failing_write(path, data, **kwargs):
        if Path(path).name == "alarms.json" and fail_once["armed"]:
            fail_once["armed"] = False
            raise OSError("injected failure before alarms.json replace")
        return real_write(path, data, **kwargs)

    monkeypatch.setattr(health, "write_json_atomic", failing_write)
    t0 = datetime(2026, 12, 18, 6, 5, tzinfo=timezone.utc)
    with pytest.raises(OSError, match="injected failure"):
        health.reconcile_alarms(local_root, cat, t0)

    # Archive was written durably BEFORE alarms.json failed, and legacy ALARM.json was NOT renamed yet.
    first_archives = sorted(receipts.glob("alarm-*-ladder-superseded*.json"))
    assert len(first_archives) == 1
    assert legacy.exists()
    assert not (receipts / "alarms.json").exists()

    # Retry succeeds idempotently (collision-safe archive, writes alarms.json keeping active G + source, renames ALARM.json last).
    remaining = health.reconcile_alarms(local_root, cat, t0)
    assert set(remaining) == {"nodes"}
    assert remaining["nodes"].get("source") == "nodes.json"
    assert not legacy.exists()
    assert list(receipts.glob("alarm-*-migrated*.json"))
    assert len(list(receipts.glob("alarm-*-ladder-superseded*.json"))) == 2
    persisted = json.loads((receipts / "alarms.json").read_text(encoding="utf-8"))
    assert set(persisted["domains"]) == {"nodes"}

    # Non-dict alarms.json or ALARM.json fail closed with GuardError.
    (receipts / "alarms.json").write_text("[]", encoding="utf-8")
    with pytest.raises(decisions.GuardError):
        health.reconcile_alarms(local_root, cat, t0)
    (receipts / "alarms.json").unlink()
    legacy.write_text("[]", encoding="utf-8")
    with pytest.raises(decisions.GuardError):
        health.reconcile_alarms(local_root, cat, t0)


def test_active_tree_sqlite_unknown_and_legacy_alarms_stay_latched_until_ack(tmp_path):
    """[ap:F7GXN8] Preservation (green on both baseline and fix): active A/N, unknown Z, and source-less active legacy alarms stay latched."""
    cat, _cfg_path, _cfg, _home, local_root, _state, dec_dir = _make_lifecycle_env(
        tmp_path, v_tiers=(), v_required=False, with_n=True
    )
    t0 = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)
    sd = _FakeSystemd()
    assert engine.run_tier(cat, "15m", _no_due_ports(sd, t0))[0] == 0

    alarms_path = local_root / "receipts" / "alarms.json"
    # 1. Active tree A (missing_required without source AND shrink), active sqlite N (missing_required without source), unknown group Z.
    cases = [
        ("ladder", {"domain": "ladder", "group": "A", "kind": "missing_required", "raised_at": "2026-12-18T06:01:00Z", "detail": "A req missing"}),
        ("ladder", {"domain": "ladder", "group": "A", "kind": "shrink", "raised_at": "2026-12-18T06:01:00Z", "detail": "A shrank"}),
        ("engine", {"domain": "engine", "group": "N", "kind": "missing_required", "raised_at": "2026-12-18T06:01:00Z", "detail": "N req missing"}),
        ("unknown-dom", {"domain": "unknown-dom", "group": "Z", "kind": "missing_required", "raised_at": "2026-12-18T06:01:00Z", "detail": "Z missing"}),
    ]
    for idx, (dom, entry) in enumerate(cases):
        alarms_path.write_text(
            json.dumps({"schema": "backup-alarms/2", "schema_version": 2, "domains": {dom: entry}}),
            encoding="utf-8",
        )
        assert dom in load_alarms(local_root, cat)
        assert health._strict_critical_alarm_exists({dom: entry}, cat) is True
        v = evaluate_health(cat, local_root, sd, t0 + timedelta(minutes=2 + idx), decisions_dir=dec_dir)
        assert v.state == "red" and dom in v.alarms
        _rc, p_res = engine.prune_now(cat, _no_due_ports(sd, t0 + timedelta(minutes=2 + idx)), apply=True)
        assert dom in load_alarms(local_root, cat)
        assert not list((local_root / "receipts").glob(f"alarm-*-{dom}-superseded*.json"))
        acked = ack_alarms(cat, local_root, domain=dom, systemd_port=sd, now=t0 + timedelta(minutes=10 + idx))
        assert acked == [dom]
        assert load_alarms(local_root, cat) == {}


# ---------------------------------------------------------------- WorkOrder [ap:SVL7L0] / F1 · Malformed v2 alarm structure


@pytest.mark.parametrize(
    ("case_name", "payload"),
    [
        ("domains_list", {"schema": "backup-alarms/2", "schema_version": 2, "domains": []}),
        ("domains_null", {"schema": "backup-alarms/2", "schema_version": 2, "domains": None}),
        ("domains_missing", {"schema": "backup-alarms/2", "schema_version": 2}),
        ("engine_null", {"schema": "backup-alarms/2", "schema_version": 2, "domains": {"engine": None}}),
        ("engine_nonobject", {"schema": "backup-alarms/2", "schema_version": 2, "domains": {"engine": "corrupt"}}),
    ],
)
def test_malformed_v2_alarm_structure_is_red_in_health_and_app(tmp_path, case_name, payload):
    """[ap:SVL7L0] F1 regression: malformed v2 domains container or non-object entry projects red in evaluate_health and App."""
    backup_status = _load_backup_status_module()
    cat, _cfg_path, _cfg, _home, local_root, _state, dec_dir = _make_lifecycle_env(
        tmp_path, v_tiers=(), v_required=False, with_n=True
    )
    t0 = datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc)
    sd = _FakeSystemd()
    assert engine.run_tier(cat, "15m", _no_due_ports(sd, t0))[0] == 0

    alarms_path = local_root / "receipts" / "alarms.json"
    alarms_path.write_text(json.dumps(payload), encoding="utf-8")
    before_bytes = alarms_path.read_bytes()

    verdict = evaluate_health(cat, local_root, sd, t0 + timedelta(minutes=2), decisions_dir=dec_dir)
    assert alarms_path.read_bytes() == before_bytes, case_name
    assert verdict.state == "red", f"{case_name}: malformed alarms.json must project red, got {verdict.state}"
    assert verdict.alarms == {}
    assert any("alarms unreadable: not known" in p for p in verdict.problems), verdict.problems

    rows, texts = backup_status._problems(verdict.to_dict())
    assert rows, f"{case_name}: real App projection must surface a visible red row"
    assert rows[0]["startedAt"] is None
    assert "alarms unreadable: not known" in rows[0]["text"]
    assert any("alarms unreadable: not known" in t for t in texts)


@pytest.mark.parametrize(
    ("case_name", "payload"),
    [
        ("domains_list", {"schema": "backup-alarms/2", "schema_version": 2, "domains": []}),
        ("domains_null", {"schema": "backup-alarms/2", "schema_version": 2, "domains": None}),
        ("domains_missing", {"schema": "backup-alarms/2", "schema_version": 2}),
        ("engine_null", {"schema": "backup-alarms/2", "schema_version": 2, "domains": {"engine": None}}),
        ("engine_nonobject", {"schema": "backup-alarms/2", "schema_version": 2, "domains": {"engine": "corrupt"}}),
    ],
)
def test_malformed_v2_alarm_structure_raises_guard_error_in_load_and_reconcile(tmp_path, case_name, payload):
    """[ap:SVL7L0] F1 regression: both read-only load_alarms and locked reconcile_alarms reject malformed v2 structure."""
    cat, _cfg_path, _cfg, _home, local_root, _state, _dec_dir = _make_lifecycle_env(
        tmp_path, v_tiers=(), v_required=False, with_n=True
    )
    t0 = datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc)
    alarms_path = local_root / "receipts" / "alarms.json"
    alarms_path.write_text(json.dumps(payload), encoding="utf-8")
    before_bytes = alarms_path.read_bytes()

    with pytest.raises(decisions.GuardError):
        load_alarms(local_root, cat)

    with vault.run_lock(cat, True, "f1-reconcile"):
        with pytest.raises(decisions.GuardError):
            reconcile_alarms(local_root, cat, t0 + timedelta(minutes=1))

    assert alarms_path.read_bytes() == before_bytes, case_name
    assert not list((local_root / "receipts").glob("alarm-*-superseded*.json")), case_name


def test_retired_v_sibling_beside_malformed_engine_refuses_before_normalization_and_thinning(tmp_path):
    """[ap:SVL7L0] F1 regression: valid retired V beside malformed engine entry refuses before archive, write, legacy rename, or thinning."""
    cat, cfg_path, cfg, _home, local_root, _state, dec_dir = _make_lifecycle_env(
        tmp_path, v_tiers=(), v_required=False, with_n=True
    )
    t0 = datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc)
    sd = _FakeSystemd()
    for step in range(4):
        assert engine.run_tier(cat, "15m", _no_due_ports(sd, t0 + timedelta(minutes=15 * step)))[0] == 0

    # Tighten ladder 15m keep count so excess snapshots exist and would be thinned if an empty pause set were inferred.
    cfg["retention_domains"]["ladder"]["keep"]["15m"] = 2
    cfg["ladder"]["15m"] = 2
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat_tight = catalog.load_catalog(cfg_path, dec_dir)
    snaps_before = [s["name"] for s in vault.list_snapshots(local_root)]
    assert len([s for s in snaps_before if not s.endswith("-engine")]) == 4

    receipts = local_root / "receipts"
    alarms_path = receipts / "alarms.json"
    alarms_path.write_text(
        json.dumps(
            {
                "schema": "backup-alarms/2",
                "schema_version": 2,
                "domains": {
                    "ladder": {"domain": "ladder", "group": "V", "kind": "missing_required"},
                    "engine": None,
                },
            }
        ),
        encoding="utf-8",
    )
    before_bytes = alarms_path.read_bytes()

    sup: list[str] = []
    with vault.run_lock(cat_tight, True, "f1-mixed"):
        with pytest.raises(decisions.GuardError):
            reconcile_alarms(local_root, cat_tight, t0 + timedelta(hours=1, minutes=1), superseded_out=sup)
    assert sup == []
    assert alarms_path.read_bytes() == before_bytes
    assert not list(receipts.glob("alarm-*-superseded*.json"))

    with pytest.raises(decisions.GuardError):
        load_alarms(local_root, cat_tight)

    verdict = evaluate_health(cat_tight, local_root, sd, t0 + timedelta(hours=1), decisions_dir=dec_dir)
    assert verdict.state == "red"
    assert any("alarms unreadable: not known" in p for p in verdict.problems), verdict.problems
    assert alarms_path.read_bytes() == before_bytes

    # Retention callers (dry-run and locked apply) must abort on GuardError rather than thin with an inferred empty pause set.
    with pytest.raises(decisions.GuardError):
        engine.prune_now(cat_tight, _no_due_ports(sd, t0 + timedelta(hours=1, minutes=2)), apply=False)
    with pytest.raises(decisions.GuardError):
        engine.prune_now(cat_tight, _no_due_ports(sd, t0 + timedelta(hours=1, minutes=3)), apply=True)
    assert alarms_path.read_bytes() == before_bytes
    assert [s["name"] for s in vault.list_snapshots(local_root)] == snaps_before
    assert not list(receipts.glob("alarm-*-superseded*.json"))

    # Even with a valid legacy ALARM.json beside malformed alarms.json, validation precedes any archive, replacement, or legacy rename.
    legacy_path = receipts / "ALARM.json"
    legacy_path.write_text(
        json.dumps({"since": "2026-12-17T15:00:00Z", "alarms": [{"group": "V", "kind": "missing", "detail": "retired V"}]}),
        encoding="utf-8",
    )
    legacy_before = legacy_path.read_bytes()
    with vault.run_lock(cat_tight, True, "f1-mixed-legacy"):
        with pytest.raises(decisions.GuardError):
            reconcile_alarms(local_root, cat_tight, t0 + timedelta(hours=1, minutes=4))
    assert alarms_path.read_bytes() == before_bytes
    assert legacy_path.exists() and legacy_path.read_bytes() == legacy_before
    assert not list(receipts.glob("alarm-*-superseded*.json"))
    assert not list(receipts.glob("alarm-*-migrated*.json"))


def test_valid_empty_alarm_store_missing_file_and_legacy_rename_interruption_retry(tmp_path, monkeypatch):
    """[ap:SVL7L0] Controls: missing file, legal empty domains:{} store, and C12 legacy-rename interruption/retry stay intact."""
    cat, _cfg_path, _cfg, _home, local_root, _state, dec_dir = _make_lifecycle_env(
        tmp_path, v_tiers=(), v_required=False, with_g=True
    )
    t0 = datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc)
    sd = _FakeSystemd()
    assert engine.run_tier(cat, "15m", _no_due_ports(sd, t0))[0] == 0
    assert engine.run_tier(cat, "1h", _no_due_ports(sd, t0 + timedelta(minutes=1)))[0] == 0

    receipts = local_root / "receipts"
    alarms_path = receipts / "alarms.json"
    legacy_path = receipts / "ALARM.json"

    # Control 1: missing alarms.json and ALARM.json remain healthy empty.
    assert not alarms_path.exists() and not legacy_path.exists()
    assert load_alarms(local_root, cat) == {}
    with vault.run_lock(cat, True, "f1-control-missing"):
        assert reconcile_alarms(local_root, cat, t0 + timedelta(minutes=2)) == {}
    assert not alarms_path.exists()
    assert evaluate_health(cat, local_root, sd, t0 + timedelta(minutes=2), decisions_dir=dec_dir).state == "ok"

    # Control 2: legal empty v2 store (domains: {}) remains healthy empty without error or mutation.
    alarms_path.write_text(
        json.dumps({"schema": "backup-alarms/2", "schema_version": 2, "domains": {}}),
        encoding="utf-8",
    )
    empty_bytes = alarms_path.read_bytes()
    assert load_alarms(local_root, cat) == {}
    with vault.run_lock(cat, True, "f1-control-empty"):
        assert reconcile_alarms(local_root, cat, t0 + timedelta(minutes=3)) == {}
    assert alarms_path.read_bytes() == empty_bytes
    assert evaluate_health(cat, local_root, sd, t0 + timedelta(minutes=3), decisions_dir=dec_dir).state == "ok"

    # Control 3: injected failure after v2 publication before legacy rename (ordering/retry evidence, not a real OS crash).
    alarms_path.unlink()
    legacy_path.write_text(
        json.dumps(
            {
                "since": "2026-12-17T15:00:00Z",
                "alarms": [
                    {"group": "V", "kind": "missing", "detail": "retired V missing"},
                    {"group": "G", "kind": "shrink", "detail": "active G shrank"},
                ],
            }
        ),
        encoding="utf-8",
    )
    original_replace = health.os.replace

    def fail_legacy_rename(src, dst):
        if Path(src) == legacy_path:
            raise OSError("injected interruption before legacy rename")
        return original_replace(src, dst)

    monkeypatch.setattr(health.os, "replace", fail_legacy_rename)
    now_retry = t0 + timedelta(minutes=4)
    with vault.run_lock(cat, True, "f1-control-rename-1"):
        with pytest.raises(OSError, match="injected interruption"):
            reconcile_alarms(local_root, cat, now_retry)

    assert legacy_path.exists()
    assert list(receipts.glob("alarm-*-ladder-superseded*.json"))
    assert set(json.loads(alarms_path.read_text(encoding="utf-8"))["domains"]) == {"nodes"}
    assert set(load_alarms(local_root, cat)) == {"nodes"}

    monkeypatch.setattr(health.os, "replace", original_replace)
    with vault.run_lock(cat, True, "f1-control-rename-2"):
        assert set(reconcile_alarms(local_root, cat, now_retry)) == {"nodes"}
    assert not legacy_path.exists()
    assert list(receipts.glob("alarm-*-migrated*.json"))
    assert set(load_alarms(local_root, cat)) == {"nodes"}


