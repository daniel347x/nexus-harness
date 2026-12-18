"""CLI shim, PREFILTER parity, dynamic systemd unit discovery, and v2 end-to-end tests for scripts/oc_backup.py."""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import backup
import oc_backup as ob
from backup import catalog, decisions, engine, health, vault
from backup.engine import discover_units, render_units
from claude_headless.delete_guard import PREFILTER


def _make_cli_env(tmp_path: Path) -> tuple[Path, Path, Path, Path, Path]:
    home = tmp_path / "home"
    local_root = tmp_path / "vault"
    state_dir = tmp_path / "state"
    dec_dir = tmp_path / "decisions"
    (home / ".config" / "opencode").mkdir(parents=True)
    (home / ".config" / "opencode" / "app.json").write_text('{"ok": true}\n', encoding="utf-8")
    (home / ".local" / "state" / "opencode-companion" / "engine").mkdir(parents=True)
    con = sqlite3.connect(str(home / ".local" / "state" / "opencode-companion" / "engine" / "engine.sqlite3"))
    con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    con.execute("INSERT INTO t VALUES (1, 'ok')")
    con.commit()
    con.close()
    cfg = {
        "schema_version": 2,
        "user": "tester",
        "home": str(home),
        "local_root": str(local_root),
        "state_dir": str(state_dir),
        "decisions_dir": str(dec_dir),
        "universal_excludes": ["*.lock", "*.pid", "*.tmp", "*.part"],
        "watched_roots": [".config"],
        "known_unbacked": {".config": ["procps"]},
        "known_ephemeral": {},
        "retention_domains": {
            "ladder": {"keep": {"max_copies": 1000, "15m": 4, "hourly": 4, "6h": 4, "daily": 4, "weekly": 2, "monthly": 2}, "max_removals_per_run": 4},
            "engine": {"keep": {"max_copies": 1000, "15m": 4, "hourly": 4, "daily": 4, "weekly": 2}, "max_removals_per_run": 4},
        },
        "ladder": {"15m": 4, "hourly": 4, "6h": 4, "daily": 4, "weekly": 2, "monthly": 2},
        "max_removals_per_run": 4,
        "shrink": {"limit": 0.3, "min_files": 5, "tree_min_bytes": 1024, "db_min_bytes": 1024},
        "backup_due_s": {"15m": 2700, "daily": 93600, "verify": 691200},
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
            "N": {
                "title": "Engine DB",
                "kind": "sqlite",
                "source": ".local/state/opencode-companion/engine/engine.sqlite3",
                "criticality": "critical",
                "retention_domain": "engine",
                "shrink_policy": "strict",
                "folder": "engine",
                "level": 1,
                "required": True,
                "tiers": ["15m", "daily"],
                "restore": {"in_place_enabled": False, "units": ["oc-engine.service"]},
            },
        },
    }
    cfg_path = tmp_path / "backup.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    return cfg_path, home, local_root, state_dir, dec_dir


def test_oc_backup_shim_line_limit_and_package_exports():
    shim_path = SCRIPTS_DIR / "oc_backup.py"
    lines = shim_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 250, f"scripts/oc_backup.py has {len(lines)} lines (hard gate <= 250)"
    # Verify package re-exports all 5 deep modules.
    assert set(backup.__all__) == {"catalog", "decisions", "vault", "health", "engine"}
    # Deletion test: global thinning kill-switch string and ALARM.json writer must NOT exist in backup package!
    for mod_file in (
        SCRIPTS_DIR / "oc_backup.py",
        SCRIPTS_DIR / "backup" / "engine.py",
        SCRIPTS_DIR / "backup" / "health.py",
        SCRIPTS_DIR / "backup" / "vault.py",
    ):
        src = mod_file.read_text(encoding="utf-8")
        assert "this run was not clean" not in src


def test_decision_cli_verbs_match_zero_delete_guard_prefilter_tokens():
    commands = [
        "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh backup unaccounted",
        "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh backup unaccounted --json --all",
        (
            "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh backup decide "
            "--action delete --by-role dan --by-ref '[ap:3JKKW6]' --reason-file - --apply "
            "/home/daniel347x/.config/google-chrome-for-testing-headless/scoped_dirzYRfAB"
        ),
        (
            "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh backup decide "
            "--action ignore --by-role manager --by-ref '[ap:TEST]' --reason 'ephemeral' "
            "/home/daniel347x/.config/foo"
        ),
        (
            "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh backup decide "
            "--action allowlist --group A --by-role desk --by-ref DR-20261209-001 --reason 'keep' "
            "/home/daniel347x/.config/bar"
        ),
        "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh backup decide --cancel bd-20261209T101500Z-7a3f91c2",
        "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh backup apply-decisions",
        "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh backup apply-decisions bd-20261209T101500Z-7a3f91c2 --takeover-shell",
    ]
    for cmd in commands:
        assert PREFILTER.search(cmd) is None, f"PREFILTER falsely matched decision CLI command: {cmd}"


def test_dynamic_systemd_unit_discovery_covers_all_6_pairs_including_library_timer(tmp_path):
    # 1. Temp systemd dir containing all 6 pairs (including U2's wsl-backup-library.timer).
    fake_systemd = tmp_path / "systemd"
    fake_systemd.mkdir()
    expected_pairs = (
        "wsl-backup-15m",
        "wsl-backup-1h",
        "wsl-backup-6h",
        "wsl-backup-daily",
        "wsl-backup-library",
        "wsl-backup-weekly",
    )
    for stem in expected_pairs:
        (fake_systemd / f"{stem}.service").write_text(
            f"[Service]\nUser=@USER@\nEnvironment=HOME=@HOME@\nExecStart=@OC_SH@ backup run\n", encoding="utf-8"
        )
        (fake_systemd / f"{stem}.timer").write_text("[Timer]\nOnCalendar=daily\n", encoding="utf-8")
    # Unrelated unit must NOT be discovered.
    (fake_systemd / "oc-census.service").write_text("[Service]\n", encoding="utf-8")

    all_u, timers = discover_units(fake_systemd)
    assert len(all_u) == 12
    assert len(timers) == 6
    assert "wsl-backup-library.timer" in all_u
    assert "wsl-backup-library.timer" in timers
    assert "oc-census.service" not in all_u

    rendered = render_units({"user": "alice", "home": "/home/alice"}, unit_source_dir=fake_systemd)
    assert set(rendered) == set(all_u)
    assert all("@" not in text for text in rendered.values())
    assert "User=alice" in rendered["wsl-backup-library.service"]

    # 2. Live repo scripts/systemd/ also discovers dynamically without static exclusion.
    repo_units, repo_timers = discover_units(SCRIPTS_DIR / "systemd")
    assert "wsl-backup-15m.service" in repo_units
    assert "wsl-backup-library.service" in repo_units
    assert all(u.startswith("wsl-backup-") for u in repo_units)
    assert set(repo_timers).issubset(set(repo_units))


def test_cli_end_to_end_init_run_status_unaccounted_decide_apply_restore_verify(tmp_path, monkeypatch, capsys):
    cfg_path, home, local_root, _state, dec_dir = _make_cli_env(tmp_path)

    # Stub SystemdPort and inject a private in-memory Store so CLI status/run never touch live stores or host systemd.
    from engine.operations import ensure as operations_ensure
    from engine.state import schema as state_schema
    from engine.store import Store

    mem_store = Store.memory()
    state_schema.ensure(mem_store)
    operations_ensure(mem_store)

    class _FakeSD:
        last_error = None

        def unit_states(self, units):
            return {}

    real_default = engine.default_ports
    monkeypatch.setattr(
        engine,
        "default_ports",
        lambda: engine.BackupPorts(
            _FakeSD(),
            real_default().library_settings,
            real_default().sudo_read,
            real_default().clock,
            store=mem_store,
            due_ring_port=lambda *_a, **_kw: [],
        ),
    )

    try:
        assert ob.main(["--config", str(cfg_path), "init"]) == 0
        capsys.readouterr()

        # Before first run, clock-free health stays ok (never red by age) and MUST NOT create health.json!
        assert ob.main(["--config", str(cfg_path), "status", "--json"]) == 0
        status_before = json.loads(capsys.readouterr().out)
        assert status_before["state"] == "ok"
        assert status_before["due"]["15m"]["state"] == "not_recorded"
        assert not (local_root / "receipts" / "health.json").exists()

        # Daily run succeeds (exit 0) and publishes health.json.
        assert ob.main(["--config", str(cfg_path), "run", "--tier", "daily", "--json"]) == 0
        run_out = json.loads(capsys.readouterr().out.split("\n", 1)[1])
        assert run_out["outcome"] == "ok"
        n_snap = next(s for s in run_out["snapshots"] if s.endswith("-engine"))

        # Status exits 0 on ok and never rewrites health.json mtime.
        h_path = local_root / "receipts" / "health.json"
        mtime_before = h_path.stat().st_mtime_ns
        assert ob.main(["--config", str(cfg_path), "status", "--json"]) == 0
        st_ok = json.loads(capsys.readouterr().out)
        assert st_ok["state"] == "ok"
        assert h_path.stat().st_mtime_ns == mtime_before

        # Status ALSO exits 0 on degraded!
        bad_db = home / ".config" / "opencode" / "corrupt.sqlite3"
        bad_db.write_bytes(b"SQLite format 3\x00" + b"\xff" * 2048)
        assert ob.main(["--config", str(cfg_path), "run", "--tier", "15m"]) == 0
        capsys.readouterr()
        assert ob.main(["--config", str(cfg_path), "status", "--json"]) == 0
        st_deg = json.loads(capsys.readouterr().out)
        assert st_deg["state"] == "degraded"
        bad_db.unlink()

        # list & prune --dry-run work cleanly.
        assert ob.main(["--config", str(cfg_path), "list", "--json"]) == 0
        listed = json.loads(capsys.readouterr().out)
        assert len(listed) >= 2
        assert ob.main(["--config", str(cfg_path), "prune", "--dry-run", "--json"]) == 0
        assert "keep" in json.loads(capsys.readouterr().out)

        # unaccounted -> decide --action delete --apply -> deleted + mirrored receipt + verify passes!
        rogue = home / ".config" / "leftover-profile"
        rogue.mkdir()
        (rogue / "junk.dat").write_text("leftover", encoding="utf-8")
        assert ob.main(["--config", str(cfg_path), "unaccounted", "--json"]) == 0
        ua = json.loads(capsys.readouterr().out)
        assert any(item["canonical_path"] == str(rogue.resolve()) for item in ua)

        assert (
            ob.main(
                [
                    "--config",
                    str(cfg_path),
                    "decide",
                    "--action",
                    "delete",
                    "--by-role",
                    "dan",
                    "--by-ref",
                    "[ap:3JKKW6]",
                    "--reason",
                    "remove leftover profile",
                    "--apply",
                    "--json",
                    str(rogue),
                ]
            )
            == 0
        )
        dec_out = json.loads(capsys.readouterr().out)
        assert dec_out["receipts"][0]["targets"][0]["post_state"] == "deleted"
        assert not rogue.exists()

        # restore N --in-place refused (in_place_enabled=false), while restore N --to succeeds!
        assert ob.main(["--config", str(cfg_path), "restore", "N", "--from", n_snap, "--in-place"]) == 1
        assert "in_place_disabled" in capsys.readouterr().err
        side = tmp_path / "n-side"
        assert ob.main(["--config", str(cfg_path), "restore", "N", "--from", n_snap, "--to", str(side)]) == 0
        assert json.loads(capsys.readouterr().out)["quick_check"] == "ok"

        # verify passes!
        assert ob.main(["--config", str(cfg_path), "verify", "--json"]) == 0
        v_out = json.loads(capsys.readouterr().out.split("\n", 1)[1])
        assert v_out["outcome"] == "ok"
    finally:
        mem_store.close()
