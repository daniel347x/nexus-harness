"""Focused joined-owner regressions; only isolated control stores and native stand-ins."""
import json
import os
import sqlite3
import uuid

import pytest

from claude_headless.card_writer import claude_card
from claude_headless.host import Host
from claude_headless.settlement import _settlement_holds
from claude_headless.store import Store
from session_card import phase
from test_claude_catalog_v1 import auth, builder


def test_two_undecodable_sessions_keep_their_bytes_and_distinct_escalations(tmp_path):
    root = tmp_path / "state"
    Store(root).db.close()
    originals = {str(uuid.uuid4()): b"\xff\xfe", str(uuid.uuid4()): "[1, 2]"}
    with sqlite3.connect(root / "host.sqlite3") as db:
        db.executemany("INSERT INTO sessions(sid,record) VALUES (?,?)", originals.items())

    previous = None
    for attempt in range(2):
        host = Host(root, tmp_path / f"host-{attempt}.sock", launch_builder=builder, auth_check=auth)
        try:
            assert dict(host.store.db.execute("SELECT sid,record FROM sessions")) == originals
            alerts = list(host.store.db.execute(
                "SELECT id,sid,kind,status,detail_json FROM escalations ORDER BY sid"))
            assert len(alerts) == 2
            assert {row["id"] for row in alerts} == {
                f"undecodable-session-record:{sid}" for sid in originals}
            assert {row["sid"] for row in alerts} == set(originals)
            assert all(row["kind"] == "reconstruction_failed" and row["status"] == "open" for row in alerts)
            assert all(json.loads(row["detail_json"])["execution_id"] == "cc-" + row["sid"] for row in alerts)
            current = [(row["id"], row["sid"]) for row in alerts]
            assert previous is None or current == previous
            previous = current
        finally:
            host.store.db.close()
            os.close(host.host_lock)


@pytest.mark.parametrize("status", ("scheduled", "claimed", "accepted", "blocked"))
def test_pending_recovery_failure_does_not_mask_attention_or_disable_active_recovery(status):
    """The journal's existing blocked path stamps recovery_attempt_failed on the session owner."""
    sid = str(uuid.uuid4())
    record = {
        "native_uuid": sid, "execution_id": "cc-" + sid, "generation": 1, "role": "worker",
        "owner": "gone", "state": "exited", "pending_recovery": "recovery",
        "pending_message_uuids": ["input"], "last_input_uuid": "input", "primary_turn_open": False,
        "recovery_attempt_failed": status == "blocked",
    }
    projected = claude_card(record, live=(False, None, False, None))
    assert projected["work"]["recovery"] is (status != "blocked")
    assert phase(projected) == ("attention" if status == "blocked" else "recovering")
    # This is a projection repair, not a new native close or collection policy.
    assert "pending_recovery" in {code for code, _text, _advisory in _settlement_holds(record)}
    assert "recovery_status" not in record
