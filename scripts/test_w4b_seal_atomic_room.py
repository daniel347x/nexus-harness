"""Immutable W4-B acceptance, P1/P3: mailbox return, ledger parity, atomic seal and Room."""
from __future__ import annotations

from collections import Counter
from contextlib import asynccontextmanager, contextmanager
from copy import deepcopy
import asyncio
import ast
import io
import inspect
import json
from pathlib import Path
import re

import pytest

from engine.store import Store, StoreError
import test_w4b_prog_schema_migrate as support
from test_w4b_prog_schema_migrate import isolated


P, Q, CORE, T = support.P, support.Q, support.CORE, support.T


@contextmanager
def no_legacy_io(monkeypatch):
    """An operational legacy read is a test failure even when the caller swallows I/O errors."""
    real_open = Path.open
    attempted = []

    def checked(path, *args, **kwargs):
        if path.name in ("program-seals.jsonl", "seal-queue.json"):
            attempted.append(str(path))
            raise AssertionError(f"Retired program storage was opened: {path}")
        return real_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", checked)
        yield attempted
    assert attempted == []


def ledger_call(fn, *args, store=None, **kwargs):
    """The optional read-only Store seam may be on the API call; the old arguments stay unchanged."""
    if store is not None and "store" in inspect.signature(fn).parameters:
        kwargs["store"] = store
    return fn(*args, **kwargs)


def seed_program(store):
    from engine.meta import index
    index.ensure(store)
    with store.write("meta") as tx:
        index.put_program(tx, dict(handle=P, core=CORE, name="An acceptance program", kind="full",
                                   status="running", records={}, version=1, read_at=T, updated_at=T,
                                   coverage={"workflowy": {"state": "ok", "since": T}}))


def seed_attempt(tx, message, *, session, state, marked=None, next_look=T + 60):
    return tx.execute(
        "INSERT INTO msg_attempts(message,n,state,requested_by,worker_boot_id,worker_pid,worker_start_ticks,"
        "worker_unit,taken_at,session,adapter,native_message_id,body_sha,composed_body,write_started_at,"
        "next_look_at,version) VALUES (?,1,?,'opencode','w4b-test-boot',123,456,'w4b-test-worker',?,"
        "?,'opencode',?,'sha','An isolated prepared body',?,?,1)",
        (message["id"], state, T, session, f"msg_w4b_{message['id']}", marked, next_look)).lastrowid


def seed_seal_case(store, owner, mail, *, held=True):
    """Seed through real schemas and Docket.open; the older base is never padded with fake peers."""
    dk = support.require_module("engine.dk", "The locked W3-A Docket.close_for_seal seam is not joined")
    from engine.seats import Seats, load, tenures
    from engine.desk import schema as desk_schema
    assert "tx" in inspect.signature(tenures.end).parameters
    assert "ending" in inspect.signature(tenures.end).parameters
    assert "tx" in inspect.signature(dk.Docket.close_for_seal).parameters
    roles = load()
    tenures.ensure(store)
    dk.Docket.ensure(store)
    desk_schema.ensure(store)
    docket = dk.Docket(store, mail=mail, clock=lambda: T)
    decision = docket.open(asker=f"program:{P}", decider="dan", program=P,
                           key=f"w4b-seal:{P}", now=T - 10)
    decision_id = decision.get("id") or decision.get("decision_id")
    assert decision_id and decision_id.startswith("D-"), decision
    with store.write("seats") as tx:
        columns = {row["name"] for row in tx.execute("PRAGMA table_info(seats_tenures)").fetchall()}
        assert {"scope", "sub_ordinal", "state", "version"} <= columns, "W4-A's tenure schema must be joined"
        if held:
            tx.execute(
                "INSERT INTO seats_tenures(scope,role,number,sub_ordinal,title,session,backend,page,state,"
                "started_at,source,version,briefs_json) VALUES (?, 'conductor',1,'','Conductor -001',"
                "?,'opencode','[ap:TENURE]','open',?,'handover',1,'[]')",
                (f"program:{P}", support.SESSION, T - 20))
    with store.write("desk") as tx:
        tx.execute("INSERT INTO desk_runs(run_id,state,started_at_ms) VALUES ('w4b-run','running',?)",
                   (int(T * 1000),))
        tx.execute(
            "INSERT INTO desk_rulings(ruling_id,run_id,item_ref,program_ap,outcome,state,written_at_ms,"
            "written_day,decision_id,updated_seq,updated_at_ms) "
            "VALUES ('DR-20261210-001','w4b-run','item-1',?,'to-dan','active',?,'2026-12-10',?,1,?)",
            (P, int(T * 1000), decision_id, int(T * 1000)))
    owner.upsert_decision_wait(P, decision=decision_id, ref="[ap:DEC001]", since=T - 10, by="Manager")
    incoming = support.send(mail, "w4b-pending", sender=f"program:{Q}")
    wake = support.send(mail, "w4b-wake", sender="engine", kind="wake",
                        about="wait:sw-aabbccdd", policy_kinds=("wake",))
    in_flight = support.send(mail, "w4b-in-flight")
    with store.write("msg") as tx:
        tx.execute("UPDATE msg_messages SET state='uncertain',version=version+1 WHERE id=?",
                   (in_flight["id"],))
    return docket, roles, decision_id, incoming, wake, in_flight


@pytest.mark.parametrize("include_dan", [False, True])
def test_mail_return_for_seal_returns_pending_withdraws_wakes_skips_self(isolated, include_dan):
    from engine.msg import Mail
    assert callable(getattr(Mail, "return_for_seal", None)), "W4-B P1 is missing Mail.return_for_seal"
    with Store.open(isolated.path) as store:
        mail = support.enable_mail(store)
        pending = [
            support.send(mail, "peer one", sender=f"program:{Q}"),
            support.send(mail, "peer two", sender=f"program:{Q}"),
            support.send(mail, "manager ask", kind="ask"),
            support.send(mail, "self steer", sender=f"program:{P}"),
            support.send(mail, "engine notice", sender="engine", kind="notice"),
            support.send(mail, "redirectable socket", recipient="socket:[ap:SOCK01]", no_redirect=False),
        ]
        if include_dan:
            pending.append(support.send(mail, "Dan message", sender="dan", authority="dan", sender_actor="dan",
                                        sender_class="human", author_kind="dan"))
        wake = support.send(mail, "scheduled wake", sender="engine", kind="wake",
                            about="wait:sw-aabbccdd", policy_kinds=("wake",))
        pinned = support.send(mail, "pinned socket", recipient="socket:[ap:SOCK02]", no_redirect=True)
        flight = [support.send(mail, "delivering"), support.send(mail, "uncertain")]
        with store.write("msg") as tx:
            for row, state in zip(flight, ("delivering", "uncertain")):
                tx.execute("UPDATE msg_messages SET state=?,version=version+1 WHERE id=?", (state, row["id"]))
            abandoned_id = seed_attempt(tx, pending[0], session="ses_w4b_unmarked", state="sending")
            flight_attempt_ids = [
                seed_attempt(tx, row, session=f"ses_w4b_flight_{index}",
                             state="sending" if index == 0 else "uncertain", marked=T)
                for index, row in enumerate(flight)]
        flight_before = {row["id"]: dict(store.read("SELECT * FROM msg_messages WHERE id=?", (row["id"],))[0])
                         for row in flight}
        attempts_before = {aid: dict(store.read("SELECT * FROM msg_attempts WHERE id=?", (aid,))[0])
                           for aid in flight_attempt_ids}
        notices_before = store.read("SELECT COUNT(*) FROM msg_messages")[0][0]
        result = mail.return_for_seal(P, by="oc_seal", now=T)
        assert set(result) == {"returned_ids", "withdrawn_wake_ids", "notice_ids", "in_flight_ids"}
        assert result["returned_ids"] == [row["id"] for row in pending]
        assert result["withdrawn_wake_ids"] == [wake["id"]]
        assert result["in_flight_ids"] == [row["id"] for row in flight]
        for row in pending:
            actual = dict(store.read("SELECT * FROM msg_messages WHERE id=?", (row["id"],))[0])
            assert actual["state"] == "returned" and actual["why"] == "program_sealed"
            assert actual["waiting_for"] is None and actual["settled_at"] == T
            assert actual["version"] == row["version"] + 1
        assert store.read("SELECT state FROM msg_messages WHERE id=?", (wake["id"],))[0][0] == "withdrawn"
        assert store.read("SELECT state FROM msg_messages WHERE id=?", (pinned["id"],))[0][0] == "pending"
        assert all(dict(store.read("SELECT * FROM msg_messages WHERE id=?", (mid,))[0]) == row
                   for mid, row in flight_before.items())
        assert all(dict(store.read("SELECT * FROM msg_attempts WHERE id=?", (aid,))[0]) == row
                   for aid, row in attempts_before.items())
        abandoned = store.read("SELECT * FROM msg_attempts WHERE id=?", (abandoned_id,))[0]
        assert abandoned["state"] == "abandoned" and abandoned["next_look_at"] is None
        notices = [dict(row) for row in store.read(
            "SELECT * FROM msg_messages WHERE key LIKE 'seal-return:%' ORDER BY id")]
        assert len(notices) == (3 if include_dan else 2)
        assert Counter(row["recipient"] for row in notices) == Counter(
            [f"program:{Q}", "manager"] + (["manager"] if include_dan else []))
        assert all(row["kind"] == "notice" and row["when"] == "now" and row["sender"] == "engine"
                   and row["program"] is None and row["about"] == f"seal:{P}" for row in notices)
        assert all(row["recipient"] not in ("engine", f"program:{P}") for row in notices)
        assert set(result["notice_ids"]) == {row["id"] for row in notices}
        peer_notice = next(row for row in notices if row["recipient"] == f"program:{Q}")
        assert all(f"M-{row['id']}" in peer_notice["body"] for row in pending[:2])
        assert not store.read(
            "SELECT id FROM msg_messages WHERE state='pending' AND "
            "(recipient=? OR (program=? AND recipient LIKE 'socket:%' AND no_redirect=0))",
            (f"program:{P}", P))
        assert store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == notices_before + len(notices)
        again = mail.return_for_seal(P, by="oc_seal", now=T + 1)
        assert not again["returned_ids"] and not again["notice_ids"]
        # An enclosing transaction owns rollback of the mailbox work as well.
        fresh = support.send(mail, "rollback return")
        store.schema("seats.w4b_return_probe", ["CREATE TABLE seats_w4b_return_probe(message INTEGER)"])
        mirrored = []

        def mirror(tx, row, attempt):
            assert store.db.in_transaction and "seats" in tx.modules
            tx.execute("INSERT INTO seats_w4b_return_probe VALUES (?)", (row["id"],))
            mirrored.append(row["id"])

        mail.return_mirror = mirror
        before = support.snapshot(store)
        with pytest.raises(RuntimeError, match="Rollback the joined return"):
            with store.write(("msg", "seats")) as tx:
                mail.return_for_seal(P, by="oc_seal", now=T + 2, tx=tx)
                raise RuntimeError("Rollback the joined return")
        assert mirrored == [fresh["id"]] and support.snapshot(store) == before


@pytest.mark.parametrize("case", ["parity and batch queries", "unmigrated readers"])
def test_oc_seal_ledger_sqlite_parity_and_batch_perf(isolated, monkeypatch, case):
    module = support.prog()
    import oc_seal_ledger as ledger
    if case == "unmigrated readers":
        with support.records(isolated, migrated=False) as (store, owner, mail):
            support.legacy_inputs(isolated)
            before = support.snapshot(store)
            with no_legacy_io(monkeypatch):
                for read in (ledger.read, ledger.latest, lambda: ledger.get(CORE)):
                    with pytest.raises(module.ProgNotMigrated):
                        read()
            assert support.snapshot(store) == before
            owner.mark_migrated(at=T)
            with monkeypatch.context() as patch:
                patch.setenv("OC_ENGINE_DIR", str(isolated.root / "missing-engine"))
                with no_legacy_io(patch):
                    for read in (ledger.read, ledger.latest, lambda: ledger.get(CORE)):
                        with pytest.raises((module.ProgNotMigrated, StoreError, OSError)):
                            read()
        return
    with support.records(isolated) as (store, owner, mail):
        with no_legacy_io(monkeypatch):
            monkeypatch.setattr(ledger.time, "time", lambda: T)
            ledger.append(CORE, int(T * 1000), "[ap:SEAL01]", "oc_seal", via="app:phone")
            assert ledger.outcome(ledger.get(CORE)) == "completed"
            monkeypatch.setattr(ledger.time, "time", lambda: T + 10)
            ledger.append(CORE, int(T * 1000), "[ap:SEAL01]", "oc_seal", state="reopened")
            assert CORE not in ledger.read()
            reopen = ledger.latest()[CORE]
            assert reopen["sealed_at"] == int(T * 1000) and ledger.outcome(reopen) is None
            monkeypatch.setattr(ledger.time, "time", lambda: T + 5)
            # Later write wins even when the clock is earlier.
            ledger.append(CORE, int((T + 5) * 1000), "[ap:SEAL02]", "oc_seal", outcome="stopped")
            assert ledger.outcome(ledger.get(CORE)) == "stopped"
            row = module.ProgRecords.get(store, P, "seal", "current")
            assert [item["at"] for item in row.body["history"]] == [
                int(T * 1000), int((T + 10) * 1000), int((T + 5) * 1000)]
            assert [item["state"] for item in row.body["history"]] == ["sealed", "reopened", "sealed"]
            for number in range(200):
                core = f"B{number:05d}"
                owner.record_seal_entry(f"[ap:{core}]", sealed_at_ms=int(T * 1000),
                                        seal_ap=None, by="backfill", at_ms=int(T * 1000))
            queries = []
            real_read = Store.read

            def read(instance, sql, *args, **kwargs):
                if "prog_records" in sql.lower() and sql.lstrip().lower().startswith("select"):
                    queries.append(sql)
                return real_read(instance, sql, *args, **kwargs)

            monkeypatch.setattr(Store, "read", read)
            for call in (ledger.latest, ledger.read):
                queries.clear()
                assert len(call()) == 201
                assert len(queries) == 1, queries
            queries.clear()
            assert ledger.get(CORE)["seal"] == "[ap:SEAL02]"
            assert len(queries) == 1 and "program" in queries[0].lower() and "id" in queries[0].lower()
            with Store.reader(isolated.path) as reader:
                plan = reader.read("EXPLAIN QUERY PLAN SELECT * FROM prog_records "
                                   "WHERE program=? AND kind='seal' AND id='current'", (P,))
                assert any("SEARCH" in row[3].upper() and "INDEX" in row[3].upper() for row in plan)
                from engine.meta.feeds import WorkflowyRecords
                feed = WorkflowyRecords()
                queries.clear()
                assert len(ledger_call(feed.seals, store=reader)) == 201
                assert len(queries) == 1, queries
        assert not isolated.seals.exists()


@pytest.mark.parametrize("case", ["commit", "rollback", "unheld"])
def test_room_seal_atomic_four_module_commit_and_rollback(isolated, monkeypatch, case):
    module = support.prog()
    source = Path(module.__file__).with_name("store.py").read_text(encoding="utf-8")
    foreign_sql = [node.args[0].value for node in ast.walk(ast.parse(source))
                   if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                   and node.func.attr in ("execute", "executemany") and node.args
                   and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
                   and re.search(r"\b(?:UPDATE|INSERT\s+(?:OR\s+\w+\s+)?INTO|DELETE\s+FROM)\s+"
                                 r'["`\[]?(?:seats|msg|dk)_', node.args[0].value, re.I)]
    assert foreign_sql == [], "prog/store.py delegates foreign mutations to their existing owner APIs"
    with support.records(isolated) as (store, owner, mail):
        docket, roles, decision_id, incoming, wake, flight = seed_seal_case(
            store, owner, mail, held=case != "unheld")
        hook_calls = []

        def hook(tx, program, at):
            assert program == P and at == T and store.db.in_transaction
            assert set(tx.modules) == {"prog", "seats", "msg", "dk"}
            assert tx.execute("SELECT ending FROM prog_records WHERE program=? AND kind='wait'",
                              (P,)).fetchone()[0] == "sealed"
            tx.execute("INSERT INTO prog_meta VALUES ('w4d_seal_hook','retired',?)", (at,))
            hook_calls.append((program, at))

        writer = module.ProgRecords(store, mail=mail, docket=docket, roles=roles,
                                    clock=lambda: T, on_seal_hooks=(hook,))
        real_close = type(docket).close_for_seal
        close_calls = []

        def close(instance, program, *, by, now=None, tx=None):
            assert tx is not None and store.db.in_transaction
            assert set(tx.modules) == {"prog", "seats", "msg", "dk"}
            close_calls.append(program)
            result = real_close(instance, program, by=by, now=now, tx=tx)
            if case == "rollback":
                assert decision_id in result
                raise RuntimeError("Injected failure in the final Docket step")
            return result

        monkeypatch.setattr(type(docket), "close_for_seal", close)
        before = support.snapshot(store)
        statements = []
        store.db.set_trace_callback(statements.append)
        if case == "rollback":
            with pytest.raises(RuntimeError, match="Injected failure"):
                writer.seal(P, seal_ap="[ap:SEAL01]", now=T)
            store.db.set_trace_callback(None)
            assert hook_calls == [(P, T)] and close_calls == [P]
            assert support.snapshot(store) == before
            assert not module.ProgRecords.seal_get(store, P)
            assert not store.read("SELECT key FROM prog_meta WHERE key='w4d_seal_hook'")
            assert sum(sql.upper().startswith("BEGIN IMMEDIATE") for sql in statements) == 1
            assert any(sql.upper() == "ROLLBACK" for sql in statements)
            return
        result = writer.seal(P, seal_ap="[ap:SEAL01]", outcome="completed", by="oc_seal",
                             via="app:desktop", now=T)
        store.db.set_trace_callback(None)
        assert hook_calls == [(P, T)] and close_calls == [P]
        assert sum(sql.upper().startswith("BEGIN IMMEDIATE") for sql in statements) == 1, statements
        assert sum(sql.upper() == "COMMIT" for sql in statements) == 1
        assert result.program == P and result.outcome == "completed" and result.sealed_at_ms == int(T * 1000)
        assert result.tenures_ended == (() if case == "unheld" else (1,))
        assert incoming["id"] in result.messages_returned and wake["id"] in result.wakes_withdrawn
        assert flight["id"] in result.in_flight_messages and decision_id in result.decisions_closed
        assert result.waits_closed == (decision_id,) and result.desk_notice_id is not None
        assert not store.read("SELECT * FROM seats_tenures WHERE scope=? AND state='open'", (f"program:{P}",))
        if case != "unheld":
            tenure = store.read("SELECT * FROM seats_tenures WHERE scope=?", (f"program:{P}",))[0]
            assert tenure["ending"] == "sealed" and tenure["version"] == 2 and tenure["ended_at"] == T
        decision = docket.get(decision_id)
        assert decision.get("closing") == "program_sealed", decision
        assert store.read("SELECT state FROM msg_messages WHERE id=?", (incoming["id"],))[0][0] == "returned"
        assert store.read("SELECT state FROM msg_messages WHERE id=?", (wake["id"],))[0][0] == "withdrawn"
        assert store.read("SELECT state FROM msg_messages WHERE id=?", (flight["id"],))[0][0] == "uncertain"
        notice = dict(store.read("SELECT * FROM msg_messages WHERE id=?", (result.desk_notice_id,))[0])
        assert notice["recipient"] == "manager" and notice["program"] is None and notice["kind"] == "notice"
        assert decision_id in notice["body"] and "DR-20261210-001" in notice["body"]
        assert notice["key"] == f"seal-desk:{P}:{int(T * 1000)}"
        before_reopen = {table: rows for table, rows in support.snapshot(store).items()
                         if table.startswith(("seats_", "msg_", "dk_"))}
        original_sealed_at = module.ProgRecords.seal_get(store, P)["sealed_at"]
        writer.reopen(P, now=T + 1, by="oc_seal")
        reopened = module.ProgRecords.get(store, P, "seal", "current")
        assert reopened.ending == "reopened" and reopened.body["sealed_at"] == original_sealed_at
        assert [row["state"] for row in reopened.body["history"]] == ["sealed", "reopened"]
        assert {table: rows for table, rows in support.snapshot(store).items()
                if table.startswith(("seats_", "msg_", "dk_"))} == before_reopen


def seal_script_adapters(env, store, owner, mail, monkeypatch):
    """Real oc_seal finalization and reopen, replacing only external Workflowy/child effects."""
    import oc_seal
    import oc_allocator_queue
    import oc_dev_artifacts
    from oc_pins import SessionPins
    docket, roles, decision_id, incoming, wake, flight = seed_seal_case(store, owner, mail)
    pins = SessionPins(env.settings.mark_path("stars"), env.settings.mark_lock("stars"))
    pins.set("program:" + CORE)
    effects, seals, reopens = [], [], []
    module = support.prog()
    real_seal, real_reopen = module.ProgRecords.seal, module.ProgRecords.reopen

    def seal(instance, program, **kwargs):
        seals.append(program)
        return real_seal(instance, program, **kwargs)

    def reopen(instance, program, **kwargs):
        reopens.append(program)
        return real_reopen(instance, program, **kwargs)

    async def event(program, args=None, **kwargs):
        effects.append(("allocator", program, kwargs))

    async def board(wf, handle, core):
        effects.append(("board", core))
        return "The isolated Board row was removed"

    async def cleanup(wf, core, handle, reply, **kwargs):
        effects.append(("cleanup", core, kwargs["dry_run"]))

    monkeypatch.setattr(module.ProgRecords, "seal", seal)
    monkeypatch.setattr(module.ProgRecords, "reopen", reopen)
    monkeypatch.setattr(oc_allocator_queue, "event", event)
    monkeypatch.setattr(oc_seal, "strip_board_row", board)
    monkeypatch.setattr(oc_seal, "start_archive_child", lambda core: effects.append(("archive", core)))
    monkeypatch.setattr(oc_dev_artifacts, "cleanup_program", cleanup)
    args = oc_seal.parser().parse_args([CORE, "--via", "app:phone", "--json", "--clear-star",
                                       "--board", "[ap:BOARD1]"])
    args.core = CORE
    parsed = {"kind": "full", "rows": []}
    reply = oc_seal.Reply("seal", CORE, "app:phone", True, out=io.StringIO())
    reply.data.update(placement="root", outcome="completed", seal="[ap:SEAL01]")
    assert asyncio.run(oc_seal.after_writes(
        object(), args, reply, CORE, "[ap:SEAL01]", "completed", parsed, "sealed",
        recheck=False, registry=False)) == 0
    assert seals == [P] and owner.seal_get(store, P)["state"] == "sealed"
    assert owner.get(store, P, "wait", decision_id).ending == "sealed"
    assert store.read("SELECT state FROM msg_messages WHERE id=?", (incoming["id"],))[0][0] == "returned"
    assert not store.read("SELECT * FROM seats_tenures WHERE scope=? AND state='open'", (f"program:{P}",))
    assert ("board", CORE) in effects and ("archive", CORE) in effects and ("cleanup", CORE, False) in effects
    assert any(effect[0] == "allocator" for effect in effects)
    assert pins.get("program:" + CORE) is None
    assert "index" in reply.data["writes"] and "star" in reply.data["writes"]
    before = support.snapshot(store)
    original_sealed_at = owner.seal_get(store, P)["sealed_at"]
    notes = {
        "[ap:SEAL01]": "```yaml\nprogram_seal:\n  state: sealed\n  outcome: completed\n  transitions: []\n```",
        P: '```yaml\nprogram_interface:\n  schema_version: 1\n  seal: "[ap:SEAL01]"\n```',
    }

    @asynccontextmanager
    async def connected():
        yield object()

    async def read_node(wf, handle):
        return dict(error=None, archived=False, note=notes[handle], name="An isolated record",
                    id=handle, parent_id=None, detail=None)

    async def edit_note(wf, handle, old, new):
        assert old in notes[handle]
        notes[handle] = notes[handle].replace(old, new, 1)
        return None

    monkeypatch.setattr(oc_seal, "connected", connected)
    monkeypatch.setattr(oc_seal, "read_node", read_node)
    monkeypatch.setattr(oc_seal, "edit_note", edit_note)
    reply = oc_seal.Reply("reopen", CORE, "app:phone", True, out=io.StringIO())
    assert asyncio.run(oc_seal.run_reopen(args, reply)) == 0
    assert reopens == [P] and owner.seal_get(store, P)["state"] == "reopened"
    assert owner.seal_get(store, P)["sealed_at"] == original_sealed_at
    assert "state: reopened" in notes["[ap:SEAL01]"]
    assert {key: value for key, value in support.snapshot(store).items() if key.startswith(("seats_", "msg_", "dk_"))} == {
        key: value for key, value in before.items() if key.startswith(("seats_", "msg_", "dk_"))}


@pytest.mark.parametrize("case", ["migration pending", "read-only queries", "CLI commands", "seal script adapters"])
def test_room_prog_queries_and_cli_seal_reopen_preview(isolated, monkeypatch, case):
    module = support.prog()
    from engine.room import Room
    import oc_room
    with support.records(isolated, migrated=case != "migration pending", peers=True) as (store, owner, mail):
        seed_program(store)
        if case == "seal script adapters":
            seal_script_adapters(isolated, store, owner, mail, monkeypatch)
            return
        if case != "migration pending":
            owner.record_resume(P, at=T - 1, how="accepted")
            owner.set_scheduled_wait(P, until=T + 100, reason="Wait for a scheduled observation",
                                     by="Manager", wait_id="sw-aabbccdd", now=T)
            support.seed_queue(owner, support.queue_entry())
        if case == "read-only queries":
            for number in range(25):
                owner.record_milestone(P, name=f"Evidence {number}", on="Unit 1", at=T,
                                        record="[ap:PROOF1]", by="Manager", revision=number)
                owner.record_seal_entry(f"[ap:C{number:05d}]", sealed_at_ms=int(T * 1000),
                                        seal_ap=None, by="backfill")
            support.seed_queue(owner, *(support.queue_entry(core=f"C{number:05d}", number=number + 2)
                                        for number in range(25)))
        with Store.reader(isolated.path) as reader:
            room = Room.over(reader, clock=lambda: T)
            before = support.snapshot(store)
            total = reader.db.total_changes
            reads = (lambda: room.prog_records(P), lambda: room.seal(P), room.seals,
                     lambda: room.seal_preview(P), room.seal_queue)
            for read in reads:
                answer = read()
                assert set(answer) == {"ok", "as_of", "coverage", "stale", "data", "items",
                                       "has_more", "next_cursor", "error"}, answer
                if case == "migration pending":
                    assert answer["ok"] is False and answer["error"]["code"] == "prog_migration_pending"
                    assert answer["coverage"]["prog"] == "migration_pending"
                    assert oc_room.exit_code(answer) == 75
                else:
                    assert answer["ok"], answer
            assert reader.db.total_changes == total and support.snapshot(store) == before
            assert getattr(reader, "read_only", False)
            if case == "read-only queries":
                for read, expected_count in ((lambda **page: room.prog_records(P, **page), 28),
                                             (room.seals, 25), (room.seal_queue, 26)):
                    first = read()
                    first_rows = first["items"] if first["items"] is not None else first["data"]["entries"]
                    assert len(first_rows) == 20 and first["has_more"] and first["next_cursor"]
                    rest = read(cursor=first["next_cursor"])
                    rest_rows = rest["items"] if rest["items"] is not None else rest["data"]["entries"]
                    assert not rest["has_more"] and len(first_rows) + len(rest_rows) == expected_count
                preview = room.seal_preview(P)["data"]
                assert preview["program"] == P and preview["open_waits"]
                for key in ("open_tenures", "pending_messages", "pending_wakes", "in_flight_messages",
                            "open_decisions", "open_desk_cards", "open_waits"):
                    assert key in preview
                program = room.program(P, index_only=True)
                assert program["ok"], program
                assert program["data"]["scheduled_wait"], program
        if case == "migration pending":
            launcher = support.candidate_launcher(isolated.root / "pending-cli")
            for args in (("seal", P, "--preview"), ("seal", P), ("reopen", P),
                         ("prog", "records", P), ("prog", "seals"), ("prog", "seal-queue")):
                code, answer = support.cli(launcher, "room", *args, "--json")
                assert code == 75 and answer["error"]["code"] == "prog_migration_pending"
            assert support.snapshot(store) == before
        if case != "CLI commands":
            return
        launcher = support.candidate_launcher(isolated.root / "commands-cli")
        before = support.snapshot(store)
        code, preview = support.cli(launcher, "room", "seal", P, "--preview", "--json")
        assert code == 0 and preview["ok"]
        assert support.snapshot(store) == before
        code, sealed = support.cli(launcher, "room", "seal", P, "--outcome", "stopped",
                                    "--seal-ap", "[ap:SEAL01]", "--by", "oc_seal", "--via", "app:phone", "--json")
        assert code == 0 and sealed["ok"]
        assert module.ProgRecords.seal_get(store, P)["outcome"] == "stopped"
        original = module.ProgRecords.seal_get(store, P)["sealed_at"]
        code, reopened = support.cli(launcher, "room", "reopen", P, "--json")
        assert code == 0 and reopened["ok"]
        assert module.ProgRecords.seal_get(store, P)["state"] == "reopened"
        assert module.ProgRecords.seal_get(store, P)["sealed_at"] == original
        for args in (("prog", "records", P, "--limit", "2"), ("prog", "seals", "--include-reopened"),
                     ("prog", "seal-queue", "--active"), ("prog", "migrate", "--dry-run"),
                     ("prog", "migrate", "--apply")):
            code, answer = support.cli(launcher, "room", *args, "--json")
            assert code == 0 and answer["ok"], (args, answer)
        for code, expected in (("not_found", 4), ("conflict", 5), ("invalid_argument", 2),
                               ("prog_migration_pending", 75)):
            assert oc_room.exit_code({"ok": False, "error": {"code": code}}) == expected


@pytest.mark.parametrize("case", ["pending", "active SQLite", "unreadable"])
def test_carry_forward_seal_all_busy_and_pack_seals_read_sqlite(isolated, monkeypatch, case):
    module = support.prog()
    import oc_carry_forward as carry
    import conductor_bookkeeping as bookkeeping
    import oc_seal_ledger as ledger
    from engine.room import Room
    with support.records(isolated, migrated=case != "pending", peers=True) as (store, owner, mail):
        support.legacy_inputs(isolated)
        if case == "pending":
            before = support.snapshot(store)
            with no_legacy_io(monkeypatch):
                with pytest.raises(carry.Stop):
                    carry.seal_all_busy()
                with pytest.raises(module.ProgNotMigrated):
                    bookkeeping._pack_seals(isolated.settings)
            assert support.snapshot(store) == before
            return
        if case == "unreadable":
            def unavailable(cls, *args, **kwargs):
                raise OSError("The isolated engine store is unreadable")
            with monkeypatch.context() as patch:
                patch.setattr(Store, "reader", classmethod(unavailable))
                with no_legacy_io(patch), pytest.raises(carry.Stop):
                    carry.seal_all_busy()
            return
        # Populated obsolete files are not authoritative, even when SQLite is empty.
        seen = []
        real_queue = Room.seal_queue

        def queue(instance, *args, **kwargs):
            seen.append(kwargs.get("active_only"))
            return real_queue(instance, *args, **kwargs)

        monkeypatch.setattr(Room, "seal_queue", queue)
        with no_legacy_io(monkeypatch):
            assert carry.seal_all_busy() == []
            support.seed_queue(owner, support.queue_entry(), support.queue_entry(number=2, state="running"),
                               support.queue_entry(number=3, state="done"))
            assert {row["id"] for row in carry.seal_all_busy()} == {"000000000001", "000000000002"}
            assert seen and all(value is True for value in seen)
            owner.record_seal_entry(P, sealed_at_ms=int(T * 1000), seal_ap=None, by="oc_seal")
            packed, error = bookkeeping._pack_seals(isolated.settings)
            assert error is None and packed == ledger.read() and CORE in packed
        isolated.seals.unlink()
        assert bookkeeping._pack_seals(isolated.settings)[0] == ledger.read()
        with monkeypatch.context() as patch:
            def broken():
                raise OSError("An injected post-cutover ledger read failure")
            patch.setattr(ledger, "read", broken)
            assert bookkeeping._pack_seals(isolated.settings) == (
                None, "An injected post-cutover ledger read failure")


@pytest.mark.parametrize("case", ["history and hold release", "pending and unavailable", "marks skipped"])
def test_oc_posture_read_seals_and_oc_marks_noop(isolated, monkeypatch, case):
    module = support.prog()
    import oc_posture as posture
    with support.records(isolated, migrated=case != "pending and unavailable") as (store, owner, mail):
        if case == "pending and unavailable":
            support.legacy_inputs(isolated)
            before = support.snapshot(store)
            with no_legacy_io(monkeypatch), pytest.raises((module.ProgNotMigrated, StoreError, OSError)):
                posture.read_seals(T)
            assert support.snapshot(store) == before
            owner.mark_migrated(at=T)
            with monkeypatch.context() as patch:
                patch.setenv("OC_ENGINE_DIR", str(isolated.root / "missing-engine"))
                with pytest.raises((module.ProgNotMigrated, StoreError, OSError)):
                    posture.read_seals(T)
            with monkeypatch.context() as patch:
                def unreadable(cls, *args, **kwargs):
                    raise OSError("An injected unreadable engine store")
                patch.setattr(Store, "reader", classmethod(unreadable))
                with pytest.raises((module.ProgNotMigrated, StoreError, OSError)):
                    posture.read_seals(T)
            return
        if case == "marks skipped":
            import oc_marks
            legacy = isolated.root / "legacy-state"
            target = legacy / oc_marks._relative("seals")
            target.parent.mkdir(parents=True)
            target.write_text(json.dumps(dict(core=CORE, sealed_at=1000, seal=None,
                                              by="backfill", at=1000)) + "\n")
            original = target.read_bytes()
            rows = []
            real_print = oc_marks._print_row

            def printed(row):
                rows.append(deepcopy(row))
                real_print(row)

            monkeypatch.setattr(oc_marks, "_print_row", printed)
            before = support.snapshot(store)
            with no_legacy_io(monkeypatch):
                assert oc_marks.cutover(isolated.settings, from_state=legacy, clock=lambda: T) == 0
            seal_row = next(row for row in rows if row["store"] == "seals")
            assert seal_row["status"] == "skipped" and not seal_row["changed"] and not seal_row["base_changed"]
            assert not isolated.seals.exists() and target.read_bytes() == original
            assert support.snapshot(store) == before
            return
        owner.record_seal_entry(P, sealed_at_ms=int(T * 1000), seal_ap="[ap:SEAL01]",
                                by="oc_seal", at_ms=int(T * 1000))
        owner.reopen(P, now=T + 10)
        owner.record_seal_entry(P, sealed_at_ms=int((T + 20) * 1000), seal_ap="[ap:SEAL02]",
                                by="oc_seal", at_ms=int((T + 20) * 1000))
        with no_legacy_io(monkeypatch):
            for moment, expected in ((T - 1, set()), (T, {P}), (T + 9, {P}),
                                     (T + 10, set()), (T + 19, set()), (T + 20, {P})):
                assert posture.read_seals(moment) == expected
            held = dict(held=True, release=f"sealed {P}", hold=f"Waiting for {P}")
            assert posture.hold_release(held, {}, posture.read_seals(T + 20), T + 20)[0] is True
            assert posture.hold_release(held, {}, posture.read_seals(T + 10), T + 10)[0] is False
            import usage_db_store
            monkeypatch.setattr(posture, "subscription_readings", lambda *args, **kwargs: [])
            monkeypatch.setenv("OC_SUBSCRIPTIONS", str(isolated.root / "no-subscriptions.json"))
            queue = posture.parse_queue(
                '```yaml\nallocator_queue:\n  - program: "[ap:OTHER1]"\n'
                '    words: waiting program\n    class: ordinary\n'
                '    hold: "Waiting for [ap:ABC123]"\n    release: "sealed [ap:ABC123]"\n'
                'spikes: []\n```')
            with usage_db_store.connect(isolated.root / "usage.db") as usage:
                report = posture.build_posture(
                    usage, now=T + 20, replay=True, queue=queue, queue_source="acceptance fixture",
                    queue_error=None, view={}, view_error=None, cards={}, seals=posture.read_seals(T + 20))
            assert any(P in line and "now sealed" in line for line in report["drift"]), report["drift"]
            assert any(row["program"] == Q for row in report["released_holds"]), report["released_holds"]
        assert not isolated.seals.exists()
