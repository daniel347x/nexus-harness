"""Seal-stop regressions: the real host stop and census drive idle-park receipts and exit codes."""
from __future__ import annotations

import argparse
import asyncio
import io
import json
from pathlib import Path

from claude_headless.host import Host
from engine.state import process as process_state
import oc_backend
import oc_park
from test_claude_host_census_close import _unreadable_environ_entry
from test_close_core_park import _park
from test_close_host_doors import _cfg, _store
from test_engine_state_writers import _seed_session


def _idle_park_census_case(tmp_path, monkeypatch, *, start_ticks: int, expected_exit: int) -> None:
    _cfg(tmp_path, monkeypatch)
    proc_root = tmp_path / "proc"
    _unreadable_environ_entry(proc_root, monkeypatch, start_ticks=start_ticks)
    current_boot = process_state._read_boot_id(process_state.BOOT_ID_PATH)
    assert current_boot is not None
    store = _store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx, "cc-idle-floor", engine="claude", generation=2,
                pid=99999999, pid_start=141817, boot_id=current_boot,
            )
            _park(tx, "cc-idle-floor", "idle", 2)

        # Only the IPC transport is replaced. Host.stop_session reads the stored witness and calls
        # the real stop_generation and by_binding over the private proc root; no success is fabricated.
        host = object.__new__(Host)
        host.engine_store = store
        host.sessions = {}
        host.proc = proc_root
        host.boot_id_path = process_state.BOOT_ID_PATH
        host.cgroup_root = tmp_path / "unused-cgroup"
        receipts: list[dict] = []

        class Connection:
            def call(self, method, **kwargs):
                assert method == "close_session"
                receipt = asyncio.run(host.stop_session(**kwargs))
                receipts.append(receipt)
                return receipt

        conn = Connection()
        ledger = oc_park.run_pass(store, env={}, host=conn, now=10000.0, idle_s=3600)
        assert ledger["parked"] == []
        assert ledger["retried"] == [{"session": "cc-idle-floor", "ok": expected_exit == 0}]
        assert [row["session"] for row in ledger["stop_failed"]] == (
            [] if expected_exit == 0 else ["cc-idle-floor"]
        )
        assert ledger["not_known"] == []  # This is not the Room-process-unknown skip.

        monkeypatch.setattr(oc_backend, "connect", lambda **kwargs: conn)
        out = io.StringIO()
        assert oc_park.cmd_run(argparse.Namespace(json=True), store=store, out=out) == expected_exit
        assert json.loads(out.getvalue())["stop_failed"] == ledger["stop_failed"]
        assert len(receipts) == 2
        for receipt in receipts:
            assert receipt["status"] == ("already_absent" if expected_exit == 0 else "not_known")
            if expected_exit:
                assert receipt["code"] == "proc_entries_unreadable"
        row = store.read("SELECT pid_start, parked_reason, close_requested_at FROM sessions WHERE id = 'cc-idle-floor'")[0]
        assert tuple(row) == (141817, "idle", None)
    finally:
        store.close()


def test_idle_park_older_unreadable_is_not_stop_failed(tmp_path, monkeypatch) -> None:
    _idle_park_census_case(tmp_path, monkeypatch, start_ticks=563, expected_exit=0)


def test_idle_park_genuine_not_known_still_exits_1(tmp_path, monkeypatch) -> None:
    _idle_park_census_case(tmp_path, monkeypatch, start_ticks=141817, expected_exit=1)
