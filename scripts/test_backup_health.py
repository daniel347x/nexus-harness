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
    migrate_legacy_alarm,
    publish_health,
    read_health_observer,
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
    migrated = migrate_legacy_alarm(local_root, cat, t0 + timedelta(minutes=3))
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
