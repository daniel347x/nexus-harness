"""Immutable T2: locked W2-A P2 producer ordering, receipt gates and restore recovery.

Only P1 is a prerequisite. Mailbox rows are inert contract DDL from immutable
T1, not an import of the later Mail package or a replacement restore consumer.
All databases and backup roots belong to the runner's ext4 fixture directory.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import textwrap

import pytest

from backup import catalog, engine, vault
from backup.health import UnitState
from engine.store import Store
from test_backup_vault import _make_config
from test_w2a_store_restore import MAIL_FIXTURE_DDL


SCRIPTS = Path(__file__).resolve().parent
NOW = datetime(2026, 12, 9, 16, 17, 0, tzinfo=timezone.utc)


class InactiveSystemd:
    def unit_states(self, units):
        return {unit: UnitState(name=unit, active_state="inactive") for unit in units}


class SnapshotClock:
    def utc_now(self):
        return NOW

    def local_now(self):
        return NOW.astimezone()


def _receipt_id(payload):
    identity = "|".join(payload[field] for field in ("group", "snapshot", "restored_at", "engine_db"))
    return "valid:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]


def _snapshot(tmp_path, *, with_mail=False):
    config, home, local_root, _, decisions = _make_config(tmp_path, in_place_n=True)
    cat = catalog.load_catalog(config, decisions)
    path = cat.home / cat.groups["N"].sources[0]
    with Store.open(path) as store:
        store.schema("engine.p2_fixture", ["CREATE TABLE engine_p2_fixture(value TEXT)"])
        with store.write("engine") as tx:
            tx.execute("INSERT INTO engine_p2_fixture VALUES ('Snapshot truth')")
        if with_mail:
            # Trusted fixture construction installs data only. No P1 operation,
            # module registration, authorizer or restore method is substituted.
            with store._own():
                for sql in MAIL_FIXTURE_DDL[:3]:
                    store._run(sql)
                store._run(
                    'INSERT INTO msg_messages(key, kind, sender, authority, sender_actor, sender_class, author_kind, '
                    'recipient, "when", body, body_sha, state, created_at, due_at) '
                    "VALUES ('fixture:p2', 'notice', 'engine', 'system', 'engine', 'system', 'system_notice', "
                    "'manager', 'now', 'Keep this message through restore', ?, 'pending', 100.0, 100.0)",
                    (hashlib.sha256(b"Keep this message through restore").hexdigest(),),
                )
    vault.init_vaults(cat)
    ports = engine.BackupPorts(
        InactiveSystemd(), vault.DefaultLibrarySettingsPort(), vault.DefaultSudoReadPort(), SnapshotClock()
    )
    code, result = engine.run_tier(cat, "15m", ports)
    assert code == 0, result
    snapshot = next(name for name in result["snapshots"] if name.endswith("-engine"))
    with Store.open(path) as store:
        with store.write("engine") as tx:
            tx.execute("UPDATE engine_p2_fixture SET value='Newer live state'")
    return config, cat, snapshot, path


CRASH_AFTER_LINK = """
    from datetime import datetime, timezone
    import json
    import os
    from pathlib import Path
    import signal
    import stat
    import sys

    config, snapshot, target = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
    marker = target.parent / "restore-marker.json"
    real_link = os.link

    def link_then_kill(source, destination, *args, **kwargs):
        result = real_link(source, destination, *args, **kwargs)
        if Path(destination) == target:
            assert marker.is_file(), "The restore marker must exist before linking the database"
            payload = json.loads(marker.read_text())
            assert payload["phase"] == "linking" and payload["consumed_at"] is None
            assert stat.S_IMODE(marker.stat().st_mode) == 0o600
            print(json.dumps(payload), flush=True)
            os.kill(os.getpid(), signal.SIGKILL)
        return result

    os.link = link_then_kill
    from backup import catalog, vault
    from test_w2a_vault_restore import InactiveSystemd
    cat = catalog.load_catalog(config, config.parent / "decisions")
    vault.restore_in_place(
        cat, "N", snapshot, systemd_port=InactiveSystemd(),
        now=datetime(2026, 12, 9, 16, 17, 0, tzinfo=timezone.utc)
    )
    raise AssertionError("The required database link boundary was not reached")
"""


@pytest.mark.exclusive
def test_vault_write_before_link_sigkill_and_clean_receipt_gates(tmp_path):
    """Section 9.1's exact P2 crash boundary, with a real SIGKILL after the real hard link."""
    config, _, snapshot, target = _snapshot(tmp_path, with_mail=True)
    env = dict(os.environ, PYTHONPATH=str(SCRIPTS), PYTHONDONTWRITEBYTECODE="1", OC_ENGINE_SENDS="off")
    killed = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(CRASH_AFTER_LINK), str(config), snapshot, str(target)],
        cwd=SCRIPTS.parent, env=env, capture_output=True, text=True, timeout=120,
    )
    assert killed.returncode == -signal.SIGKILL, (killed.returncode, killed.stdout, killed.stderr)
    linking = json.loads(killed.stdout)
    marker = target.parent / "restore-marker.json"
    assert json.loads(marker.read_text()) == linking
    assert linking["phase"] == "linking" and linking["consumed_at"] is None
    with Store.open(target) as recovered:
        assert recovered.read("SELECT value FROM engine_p2_fixture")[0][0] == "Snapshot truth"
        message = recovered.read("SELECT * FROM msg_messages WHERE key='fixture:p2'")[0]
        assert (message["state"], message["why"], message["version"]) == ("held", "restore", 2)
        receipt = recovered.read("SELECT * FROM engine_restore_receipts WHERE receipt_id=?", (_receipt_id(linking),))
        assert len(receipt) == 1 and receipt[0]["held_messages"] == 1
        with recovered.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET state='pending', why=NULL WHERE key='fixture:p2'")
    assert json.loads(marker.read_text())["consumed_at"]
    with Store.open(target) as again:
        assert again.read("SELECT state FROM msg_messages WHERE key='fixture:p2'")[0][0] == "pending"
        assert again.read("SELECT COUNT(*) FROM engine_restore_receipts")[0][0] == 1


def test_vault_marker_file_and_directory_are_durable_before_aside_and_link(tmp_path, monkeypatch):
    _, cat, snapshot, target = _snapshot(tmp_path)
    marker = target.parent / "restore-marker.json"
    real_sync, real_replace, real_rename, real_link = os.fsync, os.replace, os.rename, os.link
    events, linking_payloads = [], []

    def sync(fd):
        result = real_sync(fd)
        info = os.fstat(fd)
        events.append(("sync", info.st_dev, info.st_ino, stat.S_ISDIR(info.st_mode)))
        return result

    def replace(source, destination, *args, **kwargs):
        if Path(destination) == marker:
            info = os.stat(source)
            assert ("sync", info.st_dev, info.st_ino, False) in events
            assert stat.S_IMODE(info.st_mode) == 0o600
            payload = json.loads(Path(source).read_text())
            events.append(("marker", payload["phase"]))
        return real_replace(source, destination, *args, **kwargs)

    def assert_linking_is_durable():
        assert marker.is_file(), "The marker must precede moving the old database or linking its replacement"
        payload = json.loads(marker.read_text())
        assert payload["phase"] == "linking" and payload["consumed_at"] is None
        assert payload["moved_aside"] == {}
        directory = os.stat(marker.parent)
        marker_event = events.index(("marker", "linking"))
        assert ("sync", directory.st_dev, directory.st_ino, True) in events[marker_event + 1:]
        linking_payloads.append(payload)

    def rename(source, destination, *args, **kwargs):
        if str(source) in {str(target) + suffix for suffix in ("", "-wal", "-shm", "-journal")}:
            assert_linking_is_durable()
            events.append(("aside", str(source)))
        return real_rename(source, destination, *args, **kwargs)

    def link(source, destination, *args, **kwargs):
        if Path(destination) == target:
            assert_linking_is_durable()
            events.append(("link", str(destination)))
        return real_link(source, destination, *args, **kwargs)

    with monkeypatch.context() as patcher:
        for name, replacement in (("fsync", sync), ("replace", replace), ("rename", rename), ("link", link)):
            patcher.setattr(os, name, replacement)
        result = vault.restore_in_place(cat, "N", snapshot, systemd_port=InactiveSystemd(), now=NOW)
    final = json.loads(marker.read_text())
    assert linking_payloads
    assert final["phase"] == "linked" and final["consumed_at"] is None
    assert final["schema_version"] == 1 and final["group"] == "N"
    assert final["snapshot"] == snapshot and final["engine_db"] == str(target)
    assert all(_receipt_id(payload) == _receipt_id(final) for payload in linking_payloads)
    assert final["moved_aside"]["db"] and Path(final["moved_aside"]["db"]).is_file()
    assert result["quick_check_in_place"] == "ok" and result["restore_marker"] == str(marker)
    assert events.index(("marker", "linking")) < next(i for i, event in enumerate(events) if event[0] == "aside")
    assert next(i for i, event in enumerate(events) if event[0] == "link") < events.index(("marker", "linked"))
    directory = os.stat(marker.parent)
    assert ("sync", directory.st_dev, directory.st_ino, True) in events[events.index(("marker", "linked")) + 1:]


@pytest.mark.parametrize("dirty", ["result", "held"], ids=["requested receipt", "held copy receipt"])
def test_vault_preserves_both_real_clean_receipt_gates(tmp_path, dirty):
    _, cat, snapshot, target = _snapshot(tmp_path)
    receipt_path = cat.local_root / "snapshots" / snapshot / "receipt.json"
    receipt = json.loads(receipt_path.read_text())
    if dirty == "result":
        receipt["groups"]["N"]["status"] = "failed"
    else:
        holder = "20261209T1618Z-15m-engine"
        receipt["groups"]["N"]["held_in"] = holder
        holder_path = cat.local_root / "snapshots" / holder
        holder_path.mkdir()
        bad = json.loads(json.dumps(receipt))
        bad["groups"]["N"]["status"] = "failed"
        (holder_path / "receipt.json").write_text(json.dumps(bad))
    receipt_path.write_text(json.dumps(receipt))
    before = hashlib.sha256(target.read_bytes()).hexdigest()
    with pytest.raises(vault.SnapshotError, match="no good copy"):
        vault.restore_in_place(cat, "N", snapshot, systemd_port=InactiveSystemd(), now=NOW)
    assert hashlib.sha256(target.read_bytes()).hexdigest() == before
    assert not (target.parent / "restore-marker.json").exists()
    assert not list(target.parent.glob("*.before-restore-*"))


def test_published_group_n_configuration_enables_the_p1_restore_reader():
    config = json.loads((SCRIPTS.parent / "config" / "backup.json").read_text())
    assert config["groups"]["N"]["restore"]["in_place_enabled"] is True


def test_linked_marker_is_published_after_the_post_link_quick_check(tmp_path, monkeypatch):
    """Observe real query completion without replacing its result or opening a test-side SQL connection."""
    _, cat, snapshot, target = _snapshot(tmp_path)
    real_closing, real_write = vault.contextlib.closing, vault.write_json_atomic
    completed, phases = [], []

    class ObservedCursor:
        def __init__(self, cursor):
            self.cursor = cursor

        def fetchone(self):
            row = self.cursor.fetchone()
            completed.append(row[0])
            return row

        def __getattr__(self, name):
            return getattr(self.cursor, name)

    class ObservedConnection:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, *args):
            cursor = self.connection.execute(sql, *args)
            if sql.strip().lower() == "pragma quick_check":
                files = self.connection.execute("PRAGMA database_list").fetchall()
                if any(str(row[2]) == str(target) for row in files):
                    return ObservedCursor(cursor)
            return cursor

        def __getattr__(self, name):
            return getattr(self.connection, name)

    def closing(resource):
        return real_closing(ObservedConnection(resource) if hasattr(resource, "execute") else resource)

    def write(path, payload, **kwargs):
        if Path(path) == target.parent / "restore-marker.json":
            phases.append(payload.get("phase"))
            if payload.get("phase") == "linked":
                assert completed == ["ok"], "The linked marker must follow the completed post-link quick check"
        return real_write(path, payload, **kwargs)

    with monkeypatch.context() as patcher:
        patcher.setattr(vault.contextlib, "closing", closing)
        patcher.setattr(vault, "write_json_atomic", write)
        vault.restore_in_place(cat, "N", snapshot, systemd_port=InactiveSystemd(), now=NOW)
    assert completed == ["ok"]
    assert phases == ["linking", "linked"]
