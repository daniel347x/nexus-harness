"""A real warm-attached non-child, real SQLite writer contention, Send and keeper teardown."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import uuid

import pytest

from claude_headless import reader, syncer
from test_claude_adoption import Scratch, caught_up, serving, users
from test_claude_headless_host import until
from test_engine_closes import (
    T0, for_session, host_card, joined, joined_pass, mature, replace_card, settle_transport)


@pytest.mark.parametrize("mode", ["automatic", "handover"])
def test_warm_attached_sqlite_busy_releases_send_and_keeper_close(tmp_path, monkeypatch, mode):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch(labels={"kind": "desk"})
        first = scratch.send(row, "finished before the warm restart")
        scratch.wait(lambda: scratch.client.call(
            "receipt", execution_id=row["execution_id"], message_uuid=first).get("completed"))
        scratch.stop_host()

        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[row["native_uuid"]]
                await caught_up(host, session)
                assert session.adopted and session.process.popen is None
                assert (session.process.pid, session.generation) == (row["pid"], row["generation"])
                await until(lambda: not session.record.get("pending_control_requests") and not session.writer_busy)
                stored = deepcopy(host.store.get("sessions", session.sid))
                before = host.store.path(session.sid, session.generation, "stdin").read_bytes()
                refused_mid = str(uuid.uuid4())

                # This is the production failure, not an OperationalError named by its words:
                # another SQLite connection owns the writer and even the incident cannot commit.
                host.store.db.execute("PRAGMA busy_timeout=0")
                locker = sqlite3.connect(host.store.db.execute("PRAGMA database_list").fetchone()[2])
                try:
                    locker.execute("BEGIN IMMEDIATE")
                    with pytest.raises(sqlite3.OperationalError) as failed:
                        with host.store.batch():
                            session.update(fixture_lock_probe=True)  # A changed row, not group sync's no-op filter.
                    assert failed.value.sqlite_errorcode & 0xff == sqlite3.SQLITE_BUSY
                    session.failed_storage(failed.value)
                    assert session.record["state"] == "infrastructure_error"
                    assert session.infrastructure_error == "StorageBusy" and session.process.paused
                    assert session.record["incident_unpersisted"]
                    assert host.store.get("sessions", session.sid) == stored
                    assert session.process.returncode is None and not session.process.exit_code_unknown

                    packet = {"method": "health", "params": {"native_sessions": True}}
                    assert not reader.reader_bound(packet)  # Never a Reader or a stored-card answer.
                    health = await host.dispatch(packet)
                    assert health["native_sessions_readback"] == 1
                    actual = health["native_sessions"][row["execution_id"]]
                    assert actual["record_state"] == "infrastructure_error"
                    assert actual["infrastructure_error_detail"] == {
                        "type": "OperationalError", "errno": None,
                        "sqlite_errorcode": failed.value.sqlite_errorcode,
                        "sqlite_errorname": failed.value.sqlite_errorname}
                    assert actual["process"] == {"pid": row["pid"], "returncode": None,
                        "exit_code_unknown": False, "channel_readers_paused": True}
                    assert actual["exit_task"] == {"started": True, "done": False, "cancelled": False}

                    with pytest.raises(RuntimeError, match="not initialized"):
                        await session.send(refused_mid, "withheld", "withheld")
                    refused = await host.close_session(execution_id=row["execution_id"], generation=1,
                        close_id=f"close:{row['execution_id']}:1", mode=mode,
                        decider={"kind": "keeper", "ref": "automatic:job", "attested": True})
                    assert refused["status"] == "preempted" and refused["code"] == "close_preempted:not_ready"
                    assert host.store.get("receipts", session.sid, refused_mid) is None
                    assert host.store.path(session.sid, 1, "stdin").read_bytes() == before
                    host.channel_storage_tick()
                    assert session.infrastructure_error == "StorageBusy" and session.process.paused
                finally:
                    locker.rollback()
                    locker.close()

                host.channel_storage_tick()
                await until(lambda: not session.infrastructure_error and not session.process.paused)
                await caught_up(host, session)
                await until(lambda: not session.record.get("pending_control_requests") and not session.writer_busy)
                assert session.record["retention_gap"]["infrastructure_error_detail"] == actual["infrastructure_error_detail"]
                assert session.record["infrastructure_error_detail"] is None
                mid = str(uuid.uuid4())
                accepted = await host.dispatch({"method": "send", "params": {
                    "execution_id": row["execution_id"], "generation": 1, "mid": mid,
                    "submitted": "after the warm restart", "original": "after the warm restart"}})
                assert accepted["status"] == "accepted"
                await until(lambda: host.store.get("receipts", session.sid, mid).get("completed"))
                await until(lambda: not session.pending and not session.record.get("primary_turn_open")
                            and not session.writer_busy and session.process.stdout.at_size()
                            and not any(not task.done() for task in session.control_tasks))
                assert [frame["uuid"] for frame in users(row)] == [first, mid]
                assert session.process.pid == row["pid"] and session.generation == 1

                # The keeper's real Close -> Door socket -> Host.close_session -> channel writer,
                # then its real Room release evidence, on the very same adopted generation.
                mature(session)
                session.settled_since = session.record["settled_since"]  # The fixture's elapsed grace, in both fields.
                async with joined(host, monkeypatch, [host_card(host, session)]) as (store, meta, close, door, room):
                    admitted = close.admit(row["execution_id"], generation=1, mode=mode,
                        decider={"kind": "keeper", "ref": "automatic:job", "attested": True},
                        dispatch=False, now=T0)
                    assert admitted["state"] == "admitted"
                    report = await joined_pass(host, close)
                    assert report["dispatched"] == 1
                    await settle_transport(host, close)
                    assert for_session(store, row["execution_id"])[0]["state"] != "cancelled", (
                        for_session(store, row["execution_id"]), session.record.get("close"))
                    await until(lambda: session.record.get("release", {}).get("released_at") is not None)
                    replace_card(store, host_card(host, session))
                    await joined_pass(host, close, now=T0 + 5)
                    [released] = for_session(store, row["execution_id"])
                    assert released["state"] == "released"
                    assert released["absence_proved"] and released["released_at"] is not None
                    assert released["release_outstanding"] == [] and released["last_error"] is None
                ends = [json.loads(raw) for raw in Path(row["run_dir"], "seen.jsonl").read_bytes().splitlines()
                        if b'"end_session"' in raw]
                assert len(ends) == 1 and session.process.exit_code_unknown
        asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["automatic", "handover"])
def test_group_sync_warm_attached_busy_releases_send_and_keeper_close(tmp_path, monkeypatch, mode):
    previous = syncer.start_override("group")
    try:
        test_warm_attached_sqlite_busy_releases_send_and_keeper_close(tmp_path, monkeypatch, mode)
    finally:
        syncer.start_override(previous)
