"""Immutable W7-P3 tests: offline production CLI, real SIGKILL, and v2 contracts.

All databases, vaults, decisions and OS inputs belong to tmp_path. No production
unit is stopped. The isolated child blocks engine imports before importing any
backup module; only its fake systemd observation and clock are injected.
"""
from __future__ import annotations

import builtins
import copy
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tomllib
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
AT = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
GROUP_PATHS = {
    "B": ".local/share/opencode/opencode.db",
    "D": ".local/state/opencode-companion/history/archive.sqlite3",
    "E": ".local/state/opencode-companion/usage/usage.sqlite3",
    "F": ".local/state/opencode-companion/claude-headless/host.sqlite3",
    "N": ".local/state/opencode-companion/engine/engine.sqlite3",
    "P": ".local/state/opencode-companion/memory/claims.sqlite3",
}


def catalog_fixture(tmp_path, *, groups=("B", "D", "E", "F", "N"), repository=None):
    """A minimal real Asset Catalog v2, preserving the production consumer shape."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    domains = {"B": "ladder", "D": "ladder", "E": "usage", "F": "host", "N": "engine", "P": "claims", "C": "ladder"}
    assets = {}
    for group in groups:
        if group == "C":
            assets[group] = {"title": "Conversation files", "kind": "tree", "sources": [".claude/projects"],
                             "required": [".claude/projects"], "criticality": "critical",
                             "retention_domain": "ladder", "shrink_policy": "strict", "tiers": ["15m"],
                             "exclude": []}
            continue
        assets[group] = {
            "title": f"Fixture group {group}", "kind": "sqlite", "source": GROUP_PATHS[group],
            "required": True, "criticality": "critical", "retention_domain": domains[group],
            "shrink_policy": "strict", "tiers": ["15m"], "level": 1,
            "restore": {"in_place_enabled": True, "units": [], "stop": "the isolated fixture owner",
                        "start": "the isolated fixture owner"},
        }
        if group in {"E", "F", "N", "P"}:
            assets[group]["folder"] = domains[group]
        if group == "N":
            assets[group]["restore"]["restore_marker"] = ".local/state/opencode-companion/engine/restore-marker.json"
    raw = {
        "schema_version": 2, "user": "tester", "home": str(home),
        "local_root": str(tmp_path / "vault"), "state_dir": str(tmp_path / "state"),
        "decisions_dir": str(tmp_path / "decisions"), "library_root": None,
        "watched_roots": [], "known_unbacked": {}, "known_ephemeral": {},
        "retention_domains": {name: {"keep": {"15m": 4, "hourly": 4, "daily": 4},
                                     "max_removals_per_run": 4} for name in set(domains.values())},
        "ladder": {"15m": 4, "hourly": 4, "daily": 4}, "max_removals_per_run": 4,
        "shrink": {"limit": 0.3, "min_files": 5, "tree_min_bytes": 1024, "db_min_bytes": 1024},
        "stale_minutes": {"15m": 45, "verify": 11520}, "busy_fail_minutes": {"default": 40},
        "stage_reserve_bytes": 1024 * 1024, "gzip_workers": 1, "groups": assets,
    }
    if repository is not None:
        raw["library_repository"] = repository
    path = tmp_path / "backup.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    return path


class InactiveSystemd:
    def unit_states(self, units):
        from backup.health import UnitState
        return {name: UnitState(name=name, active_state="inactive") for name in units}


class FixedClock:
    def utc_now(self):
        return AT

    def local_now(self):
        return AT


def ports():
    from backup import engine, vault
    return engine.BackupPorts(InactiveSystemd(), vault.DefaultLibrarySettingsPort(),
                              vault.DefaultSudoReadPort(), FixedClock())


def seed_catalog(path):
    from backup import catalog, vault
    cat = catalog.load_catalog(path)
    vault.init_vaults(cat)
    for group, asset in cat.groups.items():
        if asset.kind != "sqlite":
            for source in asset.sources:
                folder = cat.home / source
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "transcript.jsonl").write_text('{"text": "A retained conversation"}\n')
            continue
        target = cat.home / asset.sources[0]
        target.parent.mkdir(parents=True, exist_ok=True)
        if group == "N":
            from engine.store import Store
            from engine.msg import Mail
            with Store.open(target) as store:
                Mail.ensure(store)
                with store.write("msg") as tx:
                    tx.execute('INSERT INTO msg_messages(key,kind,sender,authority,sender_actor,sender_class,'
                               'author_kind,recipient,"when",body,body_sha,state,created_at,due_at) '
                               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                               ("w7-restore-proof", "notice", "engine", "system", "engine", "system",
                                "system_notice", "manager", "now", "A pending message before restore",
                                hashlib.sha256(b"A pending message before restore").hexdigest(),
                                "pending", AT.timestamp(), AT.timestamp()))
        else:
            with closing(sqlite3.connect(target)) as db:
                db.execute("CREATE TABLE payload(body TEXT)")
                db.execute("INSERT INTO payload VALUES ('Snapshot truth')")
                db.commit()
    return cat


def capture(path):
    from backup import engine
    cat = seed_catalog(path)
    code, entry = engine.run_tier(cat, "15m", ports())
    assert code == 0, entry
    return cat, entry


OFFLINE_CHILD = r'''
import importlib.abc
import json
import os
from pathlib import Path
import signal
import sys
from datetime import datetime, timezone

sys.path.insert(0, sys.argv[1])
attempts = []
class NoEngine(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "engine" or fullname.startswith("engine."):
            attempts.append(fullname)
            raise ImportError("The control plane is deliberately offline")
sys.meta_path.insert(0, NoEngine())
try:
    import engine
except ImportError:
    pass
else:
    raise AssertionError("The isolated import blocker must reject the real engine package")
from backup import catalog, engine, health, vault
import oc_backup
cfg, operation = Path(sys.argv[2]), sys.argv[3]
cat = catalog.load_catalog(cfg)
at = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
class Inactive:
    def unit_states(self, units):
        return {name: health.UnitState(name=name, active_state="inactive") for name in units}
class Clock:
    def utc_now(self): return at
    def local_now(self): return at
ports = engine.BackupPorts(Inactive(), vault.DefaultLibrarySettingsPort(), vault.DefaultSudoReadPort(), Clock())
engine.default_ports = lambda: ports
if operation == "all":
    assert oc_backup.main(["--config", str(cfg), "run", "--tier", "15m", "--json"]) == 0
    assert oc_backup.main(["--config", str(cfg), "verify", "--json"]) == 0
    assert oc_backup.main(["--config", str(cfg), "status", "--json"]) == 0
    snaps = vault.list_snapshots(cat.local_root)
    phases = []
    original_sync = vault._fsync_dir
    marker = cat.home / ".local/state/opencode-companion/engine/restore-marker.json"
    def synced(folder):
        result = original_sync(folder)
        if Path(folder) == marker.parent and marker.exists():
            phases.append(json.loads(marker.read_text()))
        return result
    vault._fsync_dir = synced
    for group in ("B", "D", "E", "F", "N"):
        chosen = next(row["name"] for row in reversed(snaps)
                      if (row["receipt"].get("groups") or {}).get(group, {}).get("status") == "ok")
        assert oc_backup.main(["--config", str(cfg), "restore", group, "--from", chosen, "--in-place"]) == 0
    assert [row["phase"] for row in phases] == ["linking", "linked"]
    assert all(row.get("schema") == "engine-restore-marker/1" and row["schema_version"] == 1 for row in phases)
    for key in ("group", "snapshot", "restored_at", "engine_db"):
        assert phases[0][key] == phases[1][key]
    Path(sys.argv[4]).write_text(json.dumps({"phases": phases, "blocked_imports": attempts}))
elif operation == "kill at linking":
    marker = cat.home / ".local/state/opencode-companion/engine/restore-marker.json"
    original_sync = vault._fsync_dir
    def synced(folder):
        result = original_sync(folder)
        if Path(folder) == marker.parent and marker.exists() and json.loads(marker.read_text()).get("phase") == "linking":
            os.kill(os.getpid(), signal.SIGKILL)
        return result
    vault._fsync_dir = synced
    vault.restore_in_place(cat, "N", sys.argv[4], systemd_port=Inactive(), now=at)
    raise AssertionError("The production linking durability boundary was not reached")
assert not any(name == "engine" or name.startswith("engine.") for name in sys.modules)
assert not Path(os.environ["OC_ENGINE_DIR"]).exists()
'''


def isolated_child(config, operation, output):
    environment = dict(os.environ)
    environment["OC_ENGINE_DB"] = str(config.parent / "nonexistent-control-plane" / "engine.sqlite3")
    # OC_ENGINE_DB is named by §9; OC_ENGINE_DIR is the actual Store path seam at
    # cc9396dc. Set both, and isolate the home even if a future import regresses.
    environment["OC_ENGINE_DIR"] = str(config.parent / "nonexistent-control-plane")
    environment["HOME"] = str(config.parent / "home")
    environment["XDG_STATE_HOME"] = str(config.parent / "private-xdg-state")
    environment["OC_BACKUP_DECISIONS_DIR"] = str(config.parent / "decisions")
    environment.pop("PYTHONPATH", None)
    return subprocess.run([sys.executable, "-I", "-c", OFFLINE_CHILD, str(SCRIPTS), str(config), operation, str(output)],
                          capture_output=True, text=True, env=environment, cwd=config.parent)


@pytest.mark.exclusive
def test_offline_production_backup_cli_verify_status_and_all_in_place_groups(tmp_path):
    from engine.store import Store, _classify_restore_marker
    config = catalog_fixture(tmp_path)
    cat = seed_catalog(config)
    report = tmp_path / "offline-proof.json"
    done = isolated_child(config, "all", report)
    assert done.returncode == 0, done.stdout + "\n" + done.stderr
    proof = json.loads(report.read_text())
    marker = cat.home / ".local/state/opencode-companion/engine/restore-marker.json"
    classified = _classify_restore_marker(marker)
    assert classified["state"] == "restore_pending"
    payload = proof["phases"][0]
    key = "|".join(payload[name] for name in ("group", "snapshot", "restored_at", "engine_db"))
    receipt_id = "valid:" + hashlib.sha256(key.encode()).hexdigest()[:24]
    assert classified["receipt_id"] == receipt_id
    database = cat.home / GROUP_PATHS["N"]
    with Store.open(database) as store:
        assert store.read("PRAGMA quick_check")[0][0] == "ok"
        rows = store.read("SELECT receipt_id,status FROM engine_restore_receipts")
        assert [(row["receipt_id"], row["status"]) for row in rows] == [(receipt_id, "held")]
        [held] = store.read("SELECT state,why FROM msg_messages WHERE key='w7-restore-proof'")
        assert (held["state"], held["why"]) == ("held", "restore")
    assert json.loads(marker.read_text())["consumed_at"]
    with Store.open(database) as store:
        assert store.read("SELECT COUNT(*) FROM engine_restore_receipts")[0][0] == 1


@pytest.mark.exclusive
def test_real_sigkill_after_linking_marker_is_durable_and_boot_holds_pending_messages(tmp_path):
    from engine.store import Store, _classify_restore_marker
    config = catalog_fixture(tmp_path, groups=["N"])
    cat, entry = capture(config)
    snap = entry["snapshots"][0]
    done = isolated_child(config, "kill at linking", snap)
    assert done.returncode == -signal.SIGKILL, done.stdout + "\n" + done.stderr
    marker = cat.home / ".local/state/opencode-companion/engine/restore-marker.json"
    assert json.loads(marker.read_text())["phase"] == "linking"
    before = _classify_restore_marker(marker)
    assert before["state"] == "restore_pending", "a valid linking marker is held, not invented corrupt"
    with Store.open(cat.home / GROUP_PATHS["N"]) as store:
        assert store.read("PRAGMA quick_check")[0][0] == "ok"
        [row] = store.read("SELECT state,why FROM msg_messages WHERE key='w7-restore-proof'")
        assert (row["state"], row["why"]) == ("held", "restore")
        assert store.read("SELECT receipt_id FROM engine_restore_receipts")[0][0] == before["receipt_id"]


def test_malformed_restore_marker_is_quarantined_not_silently_ignored(tmp_path):
    from engine.store import Store
    config = catalog_fixture(tmp_path, groups=["N"])
    cat = seed_catalog(config)
    database = cat.home / GROUP_PATHS["N"]
    marker = database.parent / "restore-marker.json"
    marker.write_text("{not JSON")
    with Store.open(database) as store:
        [receipt] = store.read("SELECT status,quarantined_path FROM engine_restore_receipts")
        assert receipt["status"] == "corrupt_quarantined"
        assert Path(receipt["quarantined_path"]).read_text() == "{not JSON"
        [row] = store.read("SELECT state,why FROM msg_messages WHERE key='w7-restore-proof'")
        assert (row["state"], row["why"]) == ("held", "restore_marker_corrupt")
    assert not marker.exists()


@pytest.mark.parametrize("schema", [None, "backup-snapshot/1", "backup-snapshot/99"])
def test_snapshot_receipt_schema_historical_verify_side_and_in_place(tmp_path, schema):
    from backup import engine, vault
    config = catalog_fixture(tmp_path, groups=["B"])
    cat, entry = capture(config)
    name = entry["snapshots"][0]
    path = cat.local_root / "snapshots" / name / "receipt.json"
    value = json.loads(path.read_text())
    assert value["version"] == 2
    if schema is None:
        value.pop("schema", None)
    else:
        value["schema"] = schema
    path.write_text(json.dumps(value))
    if schema == "backup-snapshot/99":
        assert engine.run_verify(cat, ports(), snapshot=name)[0] != 0
        with pytest.raises((vault.SnapshotError, vault.GuardError)):
            vault.restore_side(cat, "B", name, tmp_path / "side")
        with pytest.raises((vault.SnapshotError, vault.GuardError)):
            vault.restore_in_place(cat, "B", name, systemd_port=InactiveSystemd(), now=AT)
    else:
        assert engine.run_verify(cat, ports(), snapshot=name)[0] == 0
        assert vault.restore_side(cat, "B", name, tmp_path / "side")["quick_check"] == "ok"
        assert vault.restore_in_place(cat, "B", name, systemd_port=InactiveSystemd(), now=AT)["quick_check_in_place"] == "ok"


def test_new_snapshot_health_alarm_and_record_run_schemas_retire_only_the_two_shims(tmp_path):
    from backup import health
    config = catalog_fixture(tmp_path, groups=["B"])
    cat, entry = capture(config)
    receipt = json.loads((cat.local_root / "snapshots" / entry["snapshots"][0] / "receipt.json").read_text())
    assert receipt.get("schema") == "backup-snapshot/1" and receipt["version"] == 2
    root = cat.local_root
    data = json.loads((root / "receipts/health.json").read_text())
    assert data.get("schema") == "backup-health/2" and data["schema_version"] == 2
    successful = {"outcome": "ok", "started_at": AT.isoformat(), "finished_at": AT.isoformat(), "tier": "15m"}
    for prefix in ("", "library-", "verify-", "verify-one-"):
        health.record_run(root, successful, prefix=prefix)
    assert not (root / "receipts/last-success.json").exists()
    assert not (root / "receipts/library-last-success.json").exists()
    assert (root / "receipts/verify-last-success.json").exists()
    assert (root / "receipts/verify-one-last-success.json").exists()
    health.latch_domain_alarms(root, cat, [{"domain": "ladder", "group": "B", "kind": "shrink",
                                         "detail": "A fixture shrink"}], entry["snapshots"][0], AT)
    alarm = json.loads((root / "receipts/alarms.json").read_text())
    assert alarm.get("schema") == "backup-alarms/2" and alarm["schema_version"] == 2
    health.ack_alarms(cat, root, all_domains=True, systemd_port=InactiveSystemd(), now=AT)
    assert json.loads((root / "receipts/alarms.json").read_text())["schema"] == "backup-alarms/2"


def test_health_ignores_preexisting_success_shims_and_remains_read_only(tmp_path):
    from backup import health
    config = catalog_fixture(tmp_path, groups=["B"])
    cat, _ = capture(config)
    receipts = cat.local_root / "receipts"
    for name in ("last-success.json", "library-last-success.json"):
        (receipts / name).unlink(missing_ok=True)
    before = health.evaluate_health(cat, cat.local_root, InactiveSystemd(), AT,
                                    decisions_dir=cat.decisions_dir).to_dict()
    for name in ("last-success.json", "library-last-success.json"):
        (receipts / name).write_text(json.dumps({"outcome": "ok", "finished_at": "2099-01-01T00:00:00Z",
                                               "started_at": "2099-01-01T00:00:00Z"}))
    immutable = {path: path.read_bytes() for path in receipts.iterdir() if path.is_file()}
    after = health.evaluate_health(cat, cat.local_root, InactiveSystemd(), AT,
                                   decisions_dir=cat.decisions_dir).to_dict()
    assert after["schema"] == "backup-health/2"
    for key in ("state", "last_success", "tiers", "problems"):
        assert after.get(key) == before.get(key)
    assert {path: path.read_bytes() for path in receipts.iterdir() if path.is_file()} == immutable
    assert health.read_health_observer(cat.local_root)["schema"] == "backup-health/2"


def test_group_c_shrink_guard_uses_only_disk_receipts_and_shrink_credit_offsets(tmp_path, monkeypatch):
    from backup import catalog, decisions, engine
    from engine.room import Room
    config = catalog_fixture(tmp_path, groups=["C"])
    cat = catalog.load_catalog(config)
    baseline = {"groups": {"C": {"status": "ok", "measure": {"files": 100, "bytes": 10000}}}}
    current = {"groups": {"C": {"status": "ok", "measure": {"files": 50, "bytes": 5000}}}}
    monkeypatch.setattr(Room, "sessions", lambda *a, **kw: pytest.fail("offline Group C consulted Room"))
    alarms, _, _ = engine.shrink_alarms(current, baseline, cat)
    assert alarms, "the real OS count/byte reduction must first trigger the guard"
    decisions.record_shrink_credit(decisions.ShrinkCredit(
        credit_id="w7-credit", decision_id="w7-decision", group="C", source=".claude/projects",
        canonical_path=str(cat.home / ".claude/projects/removed"), removed_files=50, removed_bytes=5000,
        recorded_at=datetime.now(timezone.utc).isoformat()), cat.decisions_dir)
    alarms, _, offsets = engine.shrink_alarms(current, baseline, cat, snap_id="fixture snapshot")
    assert alarms == [] and offsets["C"].removed_files == 50 and offsets["C"].removed_bytes == 5000
    assert json.loads((cat.decisions_dir / "shrink-credits.json").read_text())["schema"] == "backup-shrink-credits/1"


def test_detect_session_uses_lazy_room_me_and_is_offline_safe(monkeypatch):
    from backup import decisions
    from engine.room import Room
    calls = []
    room = SimpleNamespace(store=SimpleNamespace(close=lambda: calls.append("closed")),
                           me=lambda: calls.append("me") or {"ok": True, "data": {"session": "ses_room_truth"}})
    for variable in ("OC_SESSION_ID", "AGY_SESSION_ID", "CLAUDE_SESSION_ID", "OPENCODE_SESSION_ID"):
        monkeypatch.setenv(variable, "wrong environmental session")
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: room))
    assert decisions._detect_session() == "ses_room_truth"
    assert calls == ["me", "closed"]

    def offline(cls):
        raise OSError("The isolated store is unavailable")

    monkeypatch.setattr(Room, "open", classmethod(offline))
    assert decisions._detect_session() is None


@pytest.mark.parametrize("reference", [
    "[ap:W7DEC1]", "10000000-0000-4000-8000-000000000001",
    "DR-20261211-001", "CLM-20261211-001", "DK-20261211-001", "CW-20261211-001",
    "Manager-Session-412", "Manager-Session-412-a",
])
def test_authorized_by_accepts_only_registered_codec_forms_on_new_decisions(tmp_path, monkeypatch, reference):
    from backup import catalog, decisions
    config = catalog_fixture(tmp_path, groups=["B"])
    cat = catalog.load_catalog(config)
    path = cat.home / "leftover"
    path.mkdir()
    monkeypatch.setattr(decisions, "_detect_session", lambda: None)
    roles = tomllib.loads((ROOT / "config/actors.toml").read_text())["authorities"]["order"]
    assert {"dan", "manager", "desk"}.issubset(roles)
    record = decisions.create_decision(
        decisions.DecisionRequest("ignore", [str(path)], "manager", reference, "A recorded fixture decision"),
        cat, cat.decisions_dir)
    assert record.authorized_by.authority_ref == reference
    raw = json.loads((cat.decisions_dir / "active" / f"{record.decision_id}.json").read_text())
    assert raw.get("schema") == "backup-decision/1" and raw["schema_version"] == 1


def test_new_prose_authority_is_refused_but_historical_consumed_record_hash_is_unchanged(tmp_path, monkeypatch):
    from backup import catalog, decisions
    config = catalog_fixture(tmp_path, groups=["B"])
    cat = catalog.load_catalog(config)
    path = cat.home / "leftover"
    path.mkdir()
    monkeypatch.setattr(decisions, "_detect_session", lambda: None)
    with pytest.raises(decisions.GuardError):
        decisions.create_decision(decisions.DecisionRequest("ignore", [str(path)], "manager", "some prose",
                                                           "A fixture decision"), cat, cat.decisions_dir)
    record = decisions.create_decision(decisions.DecisionRequest(
        "ignore", [str(path)], "manager", "[ap:W7DEC1]", "A fixture decision"), cat, cat.decisions_dir)
    historical = record.to_dict()
    historical.pop("schema", None)
    historical["state"] = "consumed"
    parsed = decisions.DecisionRecord.from_dict(historical)
    digest = decisions._compute_decision_sha256(
        schema_version=parsed.schema_version, decision_id=parsed.decision_id, action=parsed.action,
        authorized_by=parsed.authorized_by, reason=parsed.reason, created_at=parsed.created_at,
        expires_at=parsed.expires_at, targets=parsed.targets, allowlist_target=parsed.allowlist_target)
    assert digest == record.decision_sha256 == historical["decision_sha256"]
    old_authority = {**historical["authorized_by"], "authority_ref": "A pre-W7 prose reference"}
    assert decisions.AuthorizedBy.from_dict(old_authority).authority_ref == "A pre-W7 prose reference"


def test_delete_receipts_and_consumed_decisions_keep_registered_schema(tmp_path, monkeypatch):
    from backup import decisions, vault
    config = catalog_fixture(tmp_path, groups=["B"])
    cat = seed_catalog(config)
    target = cat.home / "stale-profile"
    target.mkdir()
    (target / "leftover").write_text("An authorized leftover")
    monkeypatch.setattr(decisions, "_detect_session", lambda: None)
    record = decisions.create_decision(decisions.DecisionRequest(
        "delete", [str(target)], "dan", "[ap:W7DEC1]", "Remove this fixture profile"), cat, cat.decisions_dir)
    receipt = vault.execute_approved_delete(record, cat, cat.decisions_dir)
    mirror = cat.local_root / "receipts/deletes" / f"{receipt.receipt_id}.json"
    payload = json.loads(mirror.read_text())
    assert payload["schema"] == "backup-delete-receipt/1" and payload["schema_version"] == 1
    consumed = json.loads((cat.decisions_dir / "consumed" / f"{record.decision_id}.json").read_text())
    assert consumed["schema"] == "backup-decision/1" and consumed["decision_sha256"] == record.decision_sha256


def redirect_named_config(monkeypatch, basename, replacement):
    """Redirect only the declared config read; never alter tracked config bytes."""
    old_builtin, old_io = builtins.open, io.open

    def redirect(original):
        def opened(path, *args, **kwargs):
            if not isinstance(path, int) and Path(path).name == basename:
                path = replacement
            return original(path, *args, **kwargs)
        return opened

    monkeypatch.setattr(builtins, "open", redirect(old_builtin))
    monkeypatch.setattr(io, "open", redirect(old_io))


def test_shared_delete_guard_paths_drive_both_enforcers_without_second_lists(tmp_path, monkeypatch):
    from backup import decisions
    from claude_headless import delete_guard
    from test_w7_p1_adapters import GUARD_PATHS
    custom = {**copy.deepcopy(GUARD_PATHS), "protected_home_rel": ["", ".custom-protected"],
              "dangerous_abs": ["/custom-system"]}
    config = tmp_path / "guard-declarations.json"
    config.write_text(json.dumps(custom))
    for module in (decisions, delete_guard):
        for member in vars(module).values():
            if callable(getattr(member, "cache_clear", None)):
                member.cache_clear()
    redirect_named_config(monkeypatch, "delete-guard.json", config)
    home = str(tmp_path / "home")
    env = delete_guard.Env(home=home)
    for path, expected in [("/", True), (home, True), (home + "/.custom-protected", True),
                           ("/custom-system", True), (home + "/.config", False),
                           (home + "/.custom-protected/child", False), ("/mnt/z", True)]:
        assert decisions._danger_hit(path, home) is expected
        assert delete_guard.danger_hit(path, env) is expected


@pytest.mark.parametrize("fault", ["missing", "unreadable", "malformed", "missing lists"])
def test_backup_decision_guard_fails_closed_on_broken_shared_config(tmp_path, monkeypatch, fault):
    from backup import catalog, decisions
    from claude_headless import delete_guard
    config = catalog_fixture(tmp_path, groups=["B"])
    cat = catalog.load_catalog(config)
    target = cat.home / "leftover"
    target.mkdir()
    replacement = tmp_path / "bad-guard-declarations.json"
    if fault == "malformed":
        replacement.write_text("{not JSON")
    elif fault == "missing lists":
        replacement.write_text("{}")
    elif fault == "unreadable":
        replacement.mkdir()
    for module in (decisions, delete_guard):
        for member in vars(module).values():
            if callable(getattr(member, "cache_clear", None)):
                member.cache_clear()
    redirect_named_config(monkeypatch, "delete-guard.json", replacement)
    with pytest.raises(decisions.GuardError):
        decisions.create_decision(decisions.DecisionRequest(
            "ignore", [str(target)], "dan", "[ap:W7DEC1]", "A fixture decision"), cat, cat.decisions_dir)


@pytest.mark.parametrize("payload", ["{bad JSON", "[]", "{}", '{"repository": ""}', '{"repository": "relative/repo"}',
                                    '{"repository": 42}'])
def test_catalog_existing_bad_export_settings_never_select_default(tmp_path, monkeypatch, payload):
    from backup.catalog import GuardError, load_catalog
    settings = tmp_path / "export.json"
    settings.write_text(payload)
    config = catalog_fixture(tmp_path, groups=["B"], repository={
        "export_settings_path": str(settings), "default_source": str(tmp_path / "stale-repository")})
    monkeypatch.setenv("OC_EXPORT_SETTINGS", str(settings))
    with pytest.raises(GuardError):
        load_catalog(config)


def test_catalog_absent_settings_only_default_valid_override_and_explicit_source(tmp_path, monkeypatch):
    from backup.catalog import load_catalog
    settings = tmp_path / "export.json"
    default, relocated = tmp_path / "default-repository", tmp_path / "relocated-repository"
    config = catalog_fixture(tmp_path, groups=["B"], repository={
        "export_settings_path": str(settings), "default_source": str(default)})
    monkeypatch.setenv("OC_EXPORT_SETTINGS", str(settings))
    assert load_catalog(config).library_repository["source"] == str(default)
    settings.write_text(json.dumps({"repository": str(relocated)}))
    assert load_catalog(config).library_repository["source"] == str(relocated)
    raw = json.loads(config.read_text())
    raw["library_repository"]["source"] = "The explicit synthetic source is preserved verbatim"
    config.write_text(json.dumps(raw))
    assert load_catalog(config).library_repository["source"] == raw["library_repository"]["source"]


def test_existing_unreadable_export_settings_raise_instead_of_falling_back(tmp_path, monkeypatch):
    from backup.catalog import GuardError, load_catalog
    settings = tmp_path / "export.json"
    # A directory exists but is unreadable as a settings file on every test user.
    settings.mkdir()
    config = catalog_fixture(tmp_path, groups=["B"], repository={
        "export_settings_path": str(settings), "default_source": str(tmp_path / "old-repository")})
    monkeypatch.setenv("OC_EXPORT_SETTINGS", str(settings))
    with pytest.raises(GuardError):
        load_catalog(config)


def test_disagreeing_actors_config_refuses_a_new_decision(tmp_path, monkeypatch):
    from backup import catalog, decisions
    config = catalog_fixture(tmp_path, groups=["B"])
    cat = catalog.load_catalog(config)
    target = cat.home / "leftover"
    target.mkdir()
    actors = tmp_path / "actors-disagree.toml"
    actors.write_text('[authorities]\norder = ["dan", "manager"]\n')
    for member in vars(decisions).values():
        if callable(getattr(member, "cache_clear", None)):
            member.cache_clear()
    redirect_named_config(monkeypatch, "actors.toml", actors)
    monkeypatch.setattr(decisions, "_detect_session", lambda: None)
    with pytest.raises(decisions.GuardError):
        decisions.create_decision(decisions.DecisionRequest(
            "ignore", [str(target)], "dan", "[ap:W7DEC1]", "A fixture decision"), cat, cat.decisions_dir)


def test_production_backup_config_retires_local_manager_stamp_but_preserves_n_and_p():
    raw = json.loads((ROOT / "config/backup.json").read_text())
    assert all(not str(value).endswith("scripts/.oc_config.json") for value in raw["groups"]["I"]["repo_local"])
    assert raw["groups"]["N"]["restore"]["in_place_enabled"] is True
    assert raw.get("groups", {}).get("P", {}).get("source", "").endswith("memory/claims.sqlite3")
    library = raw["library_repository"]
    assert "source" not in library
    assert library["export_settings_path"] == "~/.config/opencode-companion/export.json"
    assert Path(library["default_source"]).is_absolute()
