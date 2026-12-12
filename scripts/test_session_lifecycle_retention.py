"""U7: shared physical storage is not a shared retention policy.

Contract: [ap:E7O4O0] rev 1.1, sections 8.1 U7, 4.3 and 5. A Claude forget or the junk job
never touches Neon; Neon's own forget (P4 rev 2.7 section 6.1 N1.2) flips U7's Neon half on
purpose: a forgotten Neon execution keeps only its tombstone. The real Store and forget worker
use only this test's temp tree.
"""
import asyncio
from collections import deque
import json
from types import SimpleNamespace

import pytest

from claude_headless import card_writer
from claude_headless.antigravity import Runtime
from claude_headless.host import Host
from claude_headless.store import FORGET_TABLES, Store, private_dir


def test_u7_claude_tombstone_and_journals_neon_entire_store_retained(tmp_path):
    async def scenario():
        store = Store(tmp_path / "state")
        try:
            # Do not initialize a host, listener, collector or runtime. These
            # are only the fields consumed by the real forget admission/worker.
            host = Host.__new__(Host)
            host.store, host.root = store, store.root
            host.supervisor = SimpleNamespace(clock=lambda: 1_796_571_000)
            host.changed = asyncio.Event()
            host.projector = None
            host.forget_task, host.forget_job, host.forget_current = None, None, None
            host.forget_queue, host.forget_admitting = deque(), 0

            claude_uuid = "11111111-1111-4111-8111-111111111111"
            neon_uuid = "22222222-2222-4222-8222-222222222222"
            claude_id, neon_id = "cc-" + claude_uuid, "agy-" + neon_uuid
            run = private_dir(store.root / claude_uuid / "g000001")
            (run / "prompt.md").write_text("The retained original is outside this test.")
            store.put("sessions", claude_uuid, {
                "native_uuid": claude_uuid, "execution_id": claude_id, "generation": 1,
                "state": "exited", "owner": "gone", "run_dir": str(run)})

            expected_forget = {
                "events", "receipts", "controls", "escalations", "workflowy_invocations", "recoveries",
                "results", "rows", "row_parts", "row_keys", "row_diagnostics", "row_incidents",
                "stream_ends", "task_inputs", "working_store"}
            assert set(FORGET_TABLES) == expected_forget
            # Every deletion table has a real row, so an omitted table cannot
            # pass vacuously. The shapes are local storage fixtures, not frames.
            with store.batch():
                for table in sorted(expected_forget):
                    columns = [row["name"] for row in store.db.execute(f"PRAGMA table_info({table})")]
                    values = {"sid": claude_uuid, "body": "{}", "detail": "{}", "generation": 1,
                              "status": "open", "detail_json": "{}", "outcomes_json": "{}", "created_at": 1,
                              "queued": 0, "accepted_seq": 1,
                              "n": 1, "seq": 1, "part": 1, "ordinal": 1, "time": 1,
                              "changed": 1, "body_changed": 1, "background": 0, "end": 1,
                              "offset": 0, "length": 0}
                    store.db.execute(
                        f"INSERT INTO {table} ({','.join(columns)}) "
                        f"VALUES ({','.join('?' for _ in columns)})",
                        [values.get(column, "fixture") for column in columns])
                # These global journals intentionally survive even if sid is
                # the forgotten conversation, as well as for service-wide rows.
                for table in ("quota_checks", "observations", "observer_recoveries"):
                    for sid in ("", claude_uuid):
                        store.put(table, sid, {"status": "completed", "fixture": table}, "fixture")

            neon = {"execution_id": neon_id, "host_uuid": neon_uuid, "generation": 2,
                    "state": "exited", "owner": "gone", "own_turn": "idle"}
            for kind in ("execution", "receipt", "control", "hook", "call", "result", "batch", "source"):
                body = (neon if kind == "execution" else
                        {"generation": 2, "native_session_id": "fixture native"} if kind == "source"
                        else {"kind": kind})
                store.agy_put(kind, neon_uuid, body, "" if kind == "execution"
                              else "2" if kind == "source" else "fixture")
            store.agy_event(neon_uuid, 2, "process_exit", {"exit_code": 0}, at=1)
            store.agy_index_entries(neon_uuid, [{
                "generation": 2, "native_session_id": "fixture native", "offset": 0, "end": 1,
                "status": "DONE", "normalized": {"step_index": 0, "cursor": "2:0:1:fixture",
                    "type": "USER_INPUT", "source": "USER_EXPLICIT"}}])
            neon_folder = private_dir(store.root / "antigravity" / neon_uuid)
            (neon_folder / "capture.jsonl").write_text('{"fixture": true}\n')

            agy_tables = {row[0] for row in store.db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'agy_*'")}
            # Part 1 R2 adds the stored card and its persistent marks, R3 the kept order ([ap:NQ6Z23] §5.4): derived,
            # still retained.
            assert agy_tables == {"agy_sessions", "agy_sends", "agy_sources", "agy_delivery", "agy_live",
                                  "agy_events", "agy_versions", "agy_meta", "agy_cards", "agy_backfill",
                                  "agy_event_order"}

            def snapshot(tables):
                return {table: [tuple(row) for row in store.db.execute(
                    f"SELECT * FROM {table} ORDER BY rowid")] for table in tables}

            before_neon = snapshot(agy_tables)
            # agy_cards is derived and published by the Runtime, which this store-only fixture does not run.
            assert all(rows for table, rows in before_neon.items() if table not in ('agy_cards', 'agy_live'))
            journals = {"quota_checks", "observations", "observer_recoveries"}
            before_journals = snapshot(journals)
            admitted = await host.forget({"execution_ids": [claude_id]})
            assert admitted["accepted"] == [claude_id] and admitted["skipped"] == []
            await host.forget_task
            assert host.forget_status == "complete" and host.forget_failed == []
            tombstone = store.get("sessions", claude_uuid)
            assert tombstone["archived"]["key"] == "claude:" + claude_id
            assert tombstone["owner"] == "gone" and "forget_pending" not in tombstone
            assert tombstone["working_store"]["reason"] == "conversation_forgotten"
            assert all(value is False for value in tombstone["working_store"]["complete"].values())
            for table in expected_forget:
                assert store.db.execute(
                    f"SELECT count(*) FROM {table} WHERE sid=?", (claude_uuid,)).fetchone()[0] == 0, table
            assert not (store.root / claude_uuid).exists()
            assert snapshot(journals) == before_journals
            assert snapshot(agy_tables) == before_neon

            # Removing the prefix merely names an unknown Claude UUID; it is not a Neon delete.
            bare = await host.forget({"execution_ids": [neon_uuid]})
            assert bare["accepted"] == []
            assert bare["skipped"] == [{"id": "cc-" + neon_uuid, "reason": "unknown"}]
            runtime = Runtime.__new__(Runtime)
            with pytest.raises(ValueError, match="unknown Antigravity operation"):
                await runtime.dispatch("forget", execution_id=neon_id)
            # Only the forget's own two tables are deletable by owner; derived and global Neon tables never are.
            for table in agy_tables - {"agy_sends", "agy_sources", "agy_delivery", "agy_live",
                                       "agy_events", "agy_event_order"}:
                with pytest.raises(ValueError, match="unsupported forget table"):
                    store.forget_batch(table, neon_uuid)
            await host.forget({"empty_sid": True})
            await host.forget_task
            assert snapshot(agy_tables) == before_neon
            assert snapshot(journals) == before_journals
            assert store.agy_get("execution", neon_uuid) == neon
            assert json.loads((neon_folder / "capture.jsonl").read_text()) == {"fixture": True}

            # U7's Neon half, flipped on purpose (P4 rev 2.7 §6.1 N1.2): an agy- id is the host's Neon forget. While
            # its card does not read closed with proof it is refused; once it does, the execution keeps only its
            # tombstone (the execution row, its versions row, its tombstone card and its backfill mark).
            host.launch_lock = asyncio.Lock()
            host.antigravity = SimpleNamespace(sessions={}, cards_woken=set(), card_retry={})
            refused = await host.forget({"execution_ids": [neon_id]})
            assert refused["skipped"] == [{"id": neon_id, "reason": "not-ended"}]
            run_dir = str(neon_folder / "generation-2")
            witness = {"pid": 1, "start_ticks": "1", "boot_id": "fixture"}
            closed = {**neon, "run_dir": run_dir, "process_witness": witness,
                      "owner_evidence": {"process_witness": witness, "generation": 2, "run_dir": run_dir,
                                         "process_checked": True, "process_absent": True, "lock_held": False}}
            store.agy_put("execution", neon_uuid, closed)
            with store.batch():
                store._agy_publish(neon_uuid, {"id": neon_id, "execution_id": neon_id, "generation": 2,
                                               "card1": card_writer.neon_card(closed, source={})})
            admitted = await host.forget({"execution_ids": [neon_id]})
            assert admitted["accepted"] == [neon_id]
            await host.forget_task
            assert host.forget_status == "complete" and host.forget_failed == []
            assert [store.db.execute(f'SELECT COUNT(*) FROM {table} WHERE host_uuid=?',
                                     (neon_uuid,)).fetchone()[0]
                    for table in ('agy_sends', 'agy_sources', 'agy_delivery', 'agy_live',
                                  'agy_events', 'agy_event_order')] == [0, 0, 0, 0, 0, 0]
            assert store.agy_get('execution', neon_uuid) is not None
            assert store.db.execute("SELECT COUNT(*) FROM agy_events WHERE host_uuid=?", (neon_uuid,)).fetchone()[0] == 0
            assert store.db.execute("SELECT COUNT(*) FROM agy_event_order WHERE host_uuid=?",
                                    (neon_uuid,)).fetchone()[0] == 0
            assert store.db.execute("SELECT forgotten FROM agy_backfill WHERE host_uuid=?", (neon_uuid,)).fetchone()[0] == 1
            assert store.db.execute("SELECT COUNT(*) FROM agy_versions WHERE host_uuid=?", (neon_uuid,)).fetchone()[0] == 1
            assert store.db.execute("SELECT COUNT(*) FROM agy_cards WHERE host_uuid=?", (neon_uuid,)).fetchone()[0] == 1
            tombstone = store.agy_get("execution", neon_uuid)
            assert "pending" not in tombstone["forgotten"] and tombstone["forgotten"]["native"]["conversation"] is None
            assert not neon_folder.exists()
            assert snapshot(journals) == before_journals
        finally:
            store.db.close()

    asyncio.run(scenario())
