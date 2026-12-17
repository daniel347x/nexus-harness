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


def test_published_group_n_configuration_enables_the_p1_restore_reader():
    config = json.loads((SCRIPTS.parent / "config" / "backup.json").read_text())
    assert config["groups"]["N"]["restore"]["in_place_enabled"] is True
