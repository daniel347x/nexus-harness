"""Immutable W4-C rev 2 acceptance tests: typed authority, CAS commands and read-only Room.

The small fixtures are shared by the other five immutable files. New production
imports deliberately happen in test bodies, so the unbuilt base collects normally.
No fixture substitutes for Boom, Room, Store or their transaction boundaries.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import importlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from engine.store import FILE_NAME, Store, WriteRefused

P = "[ap:AAA111]"
U = "12345678-1234-4234-8234-123456789abc"
U2 = "87654321-1234-4234-8234-123456789abc"
MODEL = "openai/gpt-6.1-sol"
EFFORT = "high"
DAY = 86400
REPO = Path(__file__).resolve().parents[1]
ENVELOPE = {"ok", "as_of", "coverage", "stale", "data", "items", "has_more", "next_cursor", "error"}


class Clock:
    def __init__(self, now=1800000000.0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """Real ext4 store and content roots, with every external state path private."""
    import oc_view_cache as cache_module
    from engine.meta import Meta
    from engine.seats import Seats

    clock = Clock()
    engine = tmp_path / "engine"
    root = tmp_path / "view-summaries" / "v2"
    scratch = tmp_path / "boom-research"
    root.mkdir(parents=True)
    scratch.mkdir()
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    config = tmp_path / "history.json"
    config.write_text(json.dumps({
        "library_dir": str(tmp_path / "library"), "lock_dir": str(tmp_path / "locks"),
        "archive_path": str(tmp_path / "history.sqlite3"), "export_dir": str(tmp_path / "exports"),
    }), encoding="utf-8")
    monkeypatch.setenv("OC_SESSION_HISTORY_CONFIG", str(config))
    monkeypatch.setattr(cache_module, "ROOT", root)
    monkeypatch.setattr(cache_module, "SCRATCH", scratch)
    monkeypatch.syspath_prepend(str(REPO / "transcription-pane"))
    store = Store.open(engine / FILE_NAME)
    seats = Seats(store)
    meta = Meta(store, seats, feeds={}, clock=clock)
    result = SimpleNamespace(store=store, root=root, scratch=scratch, clock=clock,
                             engine=engine, meta=meta, seats=seats, cache_module=cache_module,
                             cache=cache_module.Cache(U, root=root, scratch=scratch))
    yield result
    store.close()


def boot(lab, *, migrated=True, spawner=None):
    """Admit the contract's package, never a replacement schema in the test."""
    module = importlib.import_module("engine.prog.boom")
    package = importlib.import_module("engine.prog")
    versions = package.ensure(lab.store)
    assert versions["prog.boom"] == 2
    boom = module.Boom(lab.store, clock=lab.clock, root=lab.root, scratch=lab.scratch,
                       spawner=spawner or (lambda *args, **kwargs: SimpleNamespace(pid=os.getpid())))
    if migrated:
        boom.mark_migrated(at=lab.clock())
        # W4-B has its own independent gate. Fresh test stores opt in explicitly.
        package.ProgRecords(lab.store, clock=lab.clock).mark_migrated(at=lab.clock())
    lab.module, lab.boom = module, boom
    return boom


def row(lab, table, where="1", args=()):
    rows = lab.store.read(f"SELECT * FROM {table} WHERE {where}", args)
    assert len(rows) == 1, (table, where, [dict(item) for item in rows])
    return dict(rows[0])


def update(lab, table, where, args=(), **values):
    assert table.startswith("prog_boom_")
    with lab.store.write("prog") as tx:
        tx.execute(f"UPDATE {table} SET " + ", ".join(f"{name}=?" for name in values) + f" WHERE {where}",
                   (*values.values(), *args))


def key(lab, hint=None, *, tools=False, program_uuid=U):
    return lab.cache_module.account_key(program_uuid, hint, tools=tools)


def claim(lab, identifier, *, at=None, program_uuid=U, program=P, account_key=None,
          is_standing=True, **changes):
    lab.boom.register_program(program_uuid, program)
    fields = dict(program_uuid=program_uuid, program=program,
                  account_key=account_key or key(lab, program_uuid=program_uuid),
                  is_standing=is_standing, mode="summary", kind="full",
                  config_model=MODEL, config_effort=EFFORT, config_policy=lab.cache_module.POLICY,
                  run_id=identifier, now=lab.clock() if at is None else at)
    fields.update(changes)
    return lab.boom.claim_run(**fields)


def run_id(value):
    run = value.get("run", value)
    return run.get("run_id", run.get("runId"))


def blob(path, text):
    """The caller's required write and fsync before entering publish_account."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    with path.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return str(path), hashlib.sha256(data).hexdigest()


def publish(lab, identifier, text="The retained standing account.", **changes):
    run = row(lab, "prog_boom_runs", "run_id=?", (identifier,))
    path, sha = blob(lab.root / run["program_uuid"] / "blobs" / f"{identifier}.md", text)
    lab.boom.record_stage(identifier, state="generated", writer_state="completed",
                          writer_kind="sealed_opencode", generation_path=path, generation_sha256=sha)
    return lab.boom.publish_account(identifier, body_path=path, body_sha256=sha,
                                    published_model=MODEL, published_effort=EFFORT,
                                    published_policy=lab.cache_module.POLICY, now=lab.clock(), **changes)


@contextmanager
def room(lab):
    from engine.room import Room
    with Store.reader(lab.store.path) as reader:
        yield Room.over(reader, clock=lab.clock)


def mappings(value):
    """Visit an unspecified nested payload without imposing new public wrapper keys."""
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from mappings(child)
    elif isinstance(value, (tuple, list)):
        for child in value:
            yield from mappings(child)


def values(value):
    if isinstance(value, dict):
        for child in value.values():
            yield from values(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from values(child)
    else:
        yield value


def questions(value):
    return [item for item in mappings(value) if "runId" in item and "question" in item]


def envelope(answer, *, ok=True, error=None):
    assert set(answer) == ENVELOPE
    assert answer["ok"] is ok
    if error:
        assert answer["error"]["code"] == error
    else:
        assert answer["error"] is None
    return answer


def live_witness():
    from proc_witness import proc_witness
    witness = proc_witness(os.getpid())
    assert witness and witness["boot_id"]
    return witness["pid"], str(witness["start_ticks"]), witness["boot_id"]


def cli(main, argv):
    """Both established CLI conventions are allowed: return code or SystemExit."""
    try:
        result = main(argv)
    except SystemExit as error:
        return error.code
    return 0 if result is None else result


def test_prog_boom_schema_constraints_and_module_authorizer(lab):
    boom = boot(lab, migrated=False)
    from engine.prog import ProgError, ProgNotMigrated
    from engine.store import MODULES
    import test_engine_guards as guards

    assert "prog" in MODULES and guards.OWNERS["prog"] == "prog"
    assert issubclass(lab.module.BoomError, ProgError)
    assert issubclass(lab.module.BoomNotMigrated, ProgNotMigrated)
    assert issubclass(lab.module.BoomNotMigrated, lab.module.BoomError)
    assert lab.module.SCHEMA_NAME == "prog.boom" and lab.module.MIGRATED_KEY == "migrated_v2_at"
    tables = {item["name"] for item in lab.store.read(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'prog_boom_%'")}
    assert tables == {f"prog_boom_{name}" for name in (
        "programs", "aliases", "accounts", "runs", "operations", "waiters", "reclaim", "meta")}
    indexes = {item["name"]: item["sql"] for item in lab.store.read(
        "SELECT name,sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL")}
    for name in ("prog_boom_accounts_standing", "prog_boom_runs_one_active"):
        assert "UNIQUE" in indexes[name].upper() and "WHERE" in indexes[name].upper()
    assert not any("json_extract" in (item["sql"] or "").lower()
                   for item in lab.store.read("SELECT sql FROM sqlite_master"))
    constants = {
        "OWNER_START_GRACE_S": 30.0, "MAX_PUBLISH_RETRIES": 2, "STEP_SCAN_LIMIT": 8,
        "PRUNE_BATCH_LIMIT": 50, "RUN_RETENTION_SECONDS": 30 * DAY,
        "IDLE_SWEEP_SECONDS": 7 * DAY, "TOUCH_DEBOUNCE_SECONDS": 3600.0,
        "FAILED_COOLDOWN_SECONDS": 3600.0,
    }
    for name, expected in constants.items():
        assert getattr(lab.module, name) == expected
    assert not boom.is_migrated()
    before = lab.store.db.total_changes
    commands = [
        lambda: boom.require_migrated(),
        lambda: boom.register_program(U, P),
        lambda: boom.claim_run(program_uuid=U, program=P, account_key=key(lab), is_standing=True,
                               mode="summary", kind="full", config_model=MODEL,
                               config_effort=EFFORT, config_policy=lab.cache_module.POLICY),
        lambda: boom.attach_owner("absent", *live_witness()),
        lambda: boom.record_stage("absent", state="gathering"),
        lambda: boom.finish_no_generation("absent"),
        lambda: boom.publish_account("absent", body_path="absent", body_sha256="absent"),
        lambda: boom.record_failure("absent", failed_stage="writer", error_code="fixture", error_detail="A failure."),
        lambda: boom.touch(U, key(lab)),
        lambda: boom.register_waiter("absent", *live_witness()),
        lambda: boom.unregister_waiter("absent", *live_witness()),
        lambda: boom.reclaim_step(),
    ]
    for command in commands:
        with pytest.raises(lab.module.BoomNotMigrated):
            command()
    with room(lab) as reader:
        for command in (lambda: reader.resolve_boom_program(P), lambda: reader.boom(P),
                        lambda: reader.boom_run("absent"), lambda: reader.boom_runs(P)):
            envelope(command(), ok=False, error="boom_migration_pending")
    assert lab.store.db.total_changes == before
    boom.mark_migrated(at=100.0)
    assert boom.require_migrated() == 100.0
    claim(lab, "1" * 32)
    for field, bad in (("state", "invented"), ("failed_stage", "invented"),
                       ("publication_state", "invented"), ("detail_json", "not JSON")):
        with pytest.raises(sqlite3.IntegrityError):
            update(lab, "prog_boom_runs", "run_id=?", ("1" * 32,), **{field: bad})
    with pytest.raises(sqlite3.IntegrityError):
        update(lab, "prog_boom_programs", "program_uuid=?", (U,), program_uuid=U.upper())
    with pytest.raises(sqlite3.IntegrityError):
        with lab.store.write("prog") as tx:
            tx.execute("INSERT INTO prog_boom_accounts(program_uuid,program,account_key,is_standing) VALUES(?,?,?,1)",
                       (U, P, "another standing key"))
    with pytest.raises(sqlite3.IntegrityError):
        with lab.store.write("prog") as tx:
            tx.execute("INSERT INTO prog_boom_runs(run_id,program_uuid,program,account_key,is_standing,"
                       "request_sha256,mode,kind,state,config_model,config_effort,config_policy,started_at,updated_at) "
                       "SELECT ?,program_uuid,program,account_key,is_standing,request_sha256,mode,kind,state,"
                       "config_model,config_effort,config_policy,started_at,updated_at FROM prog_boom_runs",
                       ("2" * 32,))
    with pytest.raises(WriteRefused):
        with lab.store.write("meta") as tx:
            tx.execute("UPDATE prog_boom_programs SET updated_at=0")
    boom.register_waiter("1" * 32, *live_witness())
    with lab.store.write("prog") as tx:
        tx.execute("UPDATE prog_boom_accounts SET last_attempt_run_id=NULL")
        tx.execute("DELETE FROM prog_boom_runs WHERE run_id=?", ("1" * 32,))
    assert not lab.store.read("SELECT * FROM prog_boom_waiters")
    assert lab.store.read("PRAGMA foreign_keys")[0][0] == 1


def test_register_program_alias_conflict_and_rename_cascade(lab):
    boom = boot(lab)
    boom.register_program(U, P, aliases=["alpha"])
    claim(lab, "1" * 32, operation_id="op-1")
    account_before = row(lab, "prog_boom_accounts")
    trace = []
    lab.store.db.set_trace_callback(trace.append)
    boom.register_program(U, "[ap:BBB222]", aliases=["beta"])
    lab.store.db.set_trace_callback(None)
    assert sum(sql.upper().startswith("BEGIN IMMEDIATE") for sql in trace) == 1
    assert sum(sql.upper() == "COMMIT" for sql in trace) == 1
    for table in ("programs", "accounts", "runs", "operations"):
        assert row(lab, f"prog_boom_{table}")["program"] == "[ap:BBB222]"
    assert row(lab, "prog_boom_accounts")["account_key"] == account_before["account_key"]
    assert len(lab.store.read("SELECT * FROM prog_boom_accounts WHERE is_standing=1")) == 1
    aliases = {item["alias_norm"] for item in lab.store.read("SELECT * FROM prog_boom_aliases")}
    assert {"[ap:aaa111]", "[ap:bbb222]", "alpha", "beta", U, U[:8]} <= aliases
    with pytest.raises(lab.module.AliasConflictError):
        boom.register_program(U2, "[ap:CCC333]", aliases=["alpha"])
    assert not lab.store.read("SELECT * FROM prog_boom_programs WHERE program_uuid=?", (U2,))


def test_claim_run_operation_conflict_and_active_join(lab):
    boom = boot(lab)
    first = claim(lab, "1" * 32, operation_id="op-1", no_chinese=True)
    assert first["action"] == "claimed" and first["spawn_needed"] is True
    joined = claim(lab, "2" * 32, operation_id="op-1", no_chinese=True)
    assert joined["action"] == "joined" and joined["spawn_needed"] is False
    assert run_id(joined) == "1" * 32
    for changes in ({"hint": "Different words."}, {"no_chinese": False}):
        with pytest.raises(lab.module.OperationConflictError):
            claim(lab, "3" * 32, operation_id="op-1", **{"no_chinese": True, **changes})
    request = {"program_uuid": U, "account_key": key(lab), "mode": "summary", "hint": None,
               "config_model": MODEL, "config_effort": EFFORT, "config_policy": lab.cache_module.POLICY,
               "no_chinese": True, "answer_agent": None, "research_agent": None}
    digest = hashlib.sha256(json.dumps(request, sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False).encode("utf-8")).hexdigest()
    assert row(lab, "prog_boom_runs")["request_sha256"] == digest
    gate = threading.Barrier(2)

    def concurrent_call(operation):
        with Store.open(lab.store.path) as store:
            other = lab.module.Boom(store, clock=lab.clock, root=lab.root, scratch=lab.scratch)
            gate.wait()
            return other.claim_run(program_uuid=U, program=P, account_key=key(lab), is_standing=True,
                                   mode="summary", kind="full", config_model=MODEL, config_effort=EFFORT,
                                   config_policy=lab.cache_module.POLICY, operation_id=operation)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(concurrent_call, ("op-cli-a", "op-cli-b")))
    assert all(result["action"] == "joined" and run_id(result) == "1" * 32 for result in results)
    boom.record_stage("1" * 32, state="gathering")
    claim(lab, "4" * 32, refresh=True)
    assert row(lab, "prog_boom_runs")["full_owed"] == 1
    boom.record_failure("1" * 32, failed_stage="writer", error_code="opencode_http_502",
                        error_detail="The upstream refused.", now=lab.clock())
    assert claim(lab, "5" * 32)["action"] == "cooldown"
    fresh = claim(lab, "6" * 32, refresh=True)
    assert fresh["action"] == "claimed"
    boom.record_stage("6" * 32, state="generated", writer_state="completed",
                      generation_path=str(lab.scratch / "draft.md"), generation_sha256="abc")
    recovered = claim(lab, "7" * 32, refresh=True, config_model="another/model")
    assert recovered["action"] == "recover_publish" and recovered["spawn_needed"] is True
    assert run_id(recovered) == "6" * 32


def test_publish_monotonicity_and_stale_run_fencing(lab):
    boom = boot(lab)
    claim(lab, "a" * 32, at=100, config_model="fixture/model-a")
    claim(lab, "c" * 32, at=150, config_model="fixture/model-c")
    claim(lab, "b" * 32, at=200, config_model="fixture/model-b")
    assert publish(lab, "b" * 32)["published"] is True
    current = row(lab, "prog_boom_accounts")
    published_run = row(lab, "prog_boom_runs", "run_id=?", ("b" * 32,))
    for response in (
        boom.record_failure("b" * 32, failed_stage="publication", error_code="cleanup_failed",
                            error_detail="A marker failed."),
        boom.record_stage("b" * 32, state="summarizing", writer_state="failed"),
    ):
        assert response["applied"] is False and response["reason"] == "already_terminal"
    assert row(lab, "prog_boom_runs", "run_id=?", ("b" * 32,)) == published_run
    superseded = publish(lab, "a" * 32, "A late answer.")
    assert superseded["published"] is False and superseded["publication_state"] == "superseded"
    assert row(lab, "prog_boom_runs", "run_id=?", ("a" * 32,))["state"] == "ready"
    assert row(lab, "prog_boom_accounts") == current
    boom.record_failure("c" * 32, failed_stage="writer", error_code="opencode_http_502",
                        error_detail="An older attempt failed.")
    assert row(lab, "prog_boom_accounts") == current
    # Equal started_at is ordered by run_id, not arrival time.
    claim(lab, "d" * 32, at=200)
    publish(lab, "d" * 32, "The tie winner.")
    claim(lab, "0" * 32, at=200)
    assert publish(lab, "0" * 32)["publication_state"] == "superseded"
    claim(lab, "e" * 32, at=300, kind="probe")
    old_version = row(lab, "prog_boom_runs", "run_id=?", ("e" * 32,))["version"]
    boom.record_stage("e" * 32, state="probing", expect_version=old_version)
    with pytest.raises(lab.module.BoomConflictError):
        boom.record_stage("e" * 32, state="gathering", expect_version=old_version)
    boom.finish_no_generation("e" * 32, reason="The sources are unchanged.")
    run = row(lab, "prog_boom_runs", "run_id=?", ("e" * 32,))
    assert (run["state"], run["no_generation"], run["publication_state"]) == ("ready", 1, "not_needed")


def test_boom_step_dead_owner_and_null_witness_grace(lab):
    boom = boot(lab, migrated=False)
    before = lab.store.db.total_changes
    assert boom.step() == {"did": [], "errors": []}
    boom.prune_runs_step(lab.clock())
    boom.sweep_idle_blobs()
    assert lab.store.db.total_changes == before
    boom.mark_migrated()
    assert lab.module.OWNER_START_GRACE_S == 30.0 and lab.module.STEP_SCAN_LIMIT == 8
    dead = "1" * 32
    claim(lab, dead, at=100)
    pid, start, boot_id = live_witness()
    boom.attach_owner(dead, pid, start, "a different boot", now=101)
    boom.record_stage(dead, state="gathering")
    boom.step(110)
    run = row(lab, "prog_boom_runs", "run_id=?", (dead,))
    assert (run["state"], run["failed_stage"], run["error_code"], run["writer_state"]) == (
        "failed", "owner", "owner_died", "none")
    assert row(lab, "prog_boom_accounts")["retry_eligible_at"] is None
    abandoned = "2" * 32
    claim(lab, abandoned, at=200, refresh=True)
    boom.step(210)
    assert row(lab, "prog_boom_runs", "run_id=?", (abandoned,))["state"] == "launching"
    boom.step(231)
    run = row(lab, "prog_boom_runs", "run_id=?", (abandoned,))
    assert run["error_code"] == "owner_launch_abandoned" and run["state"] == "failed"
    assert boom.attach_owner(abandoned, pid, start, boot_id)["applied"] is False
    attached = "3" * 32
    claim(lab, attached, at=300, refresh=True)
    assert boom.attach_owner(attached, pid, start, boot_id, now=329)["applied"] is True
    boom.step(331)
    assert row(lab, "prog_boom_runs", "run_id=?", (attached,))["state"] == "launching"
    assert row(lab, "prog_boom_accounts")["retry_eligible_at"] is None
    raced = "4" * 32
    claim(lab, raced, at=400, config_model="fixture/raced-owner")
    gate = threading.Barrier(2)

    def race(attach):
        with Store.open(lab.store.path) as store:
            actor = lab.module.Boom(store, clock=lab.clock, root=lab.root, scratch=lab.scratch,
                                    spawner=lambda *args, **kwargs: SimpleNamespace(pid=123))
            gate.wait()
            return actor.attach_owner(raced, pid, start, boot_id, now=429) if attach else actor.step(431)

    with ThreadPoolExecutor(max_workers=2) as pool:
        attachment = pool.submit(race, True)
        abandonment = pool.submit(race, False)
        outcome = attachment.result()
        abandonment.result()
    final = row(lab, "prog_boom_runs", "run_id=?", (raced,))
    if outcome["applied"]:
        assert final["state"] == "launching" and final["owner_pid"] == pid
    else:
        assert final["state"] == "failed" and final["error_code"] == "owner_launch_abandoned"
    for identifier in (attached, raced):
        if row(lab, "prog_boom_runs", "run_id=?", (identifier,))["state"] == "launching":
            boom.finish_no_generation(identifier)
    for n in range(9):
        claim(lab, f"{100 + n:032x}", at=1000, config_model=f"fixture/scan-{n}")
    boom.step(1031)
    scanned = lab.store.read("SELECT state FROM prog_boom_runs WHERE started_at=1000")
    assert sum(item["state"] == "failed" for item in scanned) == 8
    assert sum(item["state"] == "launching" for item in scanned) == 1


def test_boom_step_spawns_publish_only_and_caps_retries(lab):
    calls = []
    boom = boot(lab, spawner=lambda *args, **kwargs: (calls.append((args, kwargs)) or SimpleNamespace(pid=123)))
    assert lab.module.MAX_PUBLISH_RETRIES == 2
    for n in range(3):
        identifier = f"{n + 1:032x}"
        claim(lab, identifier, at=100, config_model=f"fixture/model-{n}")
        boom.attach_owner(identifier, os.getpid(), "0", "a different boot")
        boom.record_stage(identifier, state="generated", writer_state="completed", generation_sha256="abc",
                          generation_path=str(lab.scratch / identifier / "draft.md"))
    boom.step(200)
    assert len(calls) == 1
    args, kwargs = calls[0]
    command = list(args[0])
    assert "view_run" in command and "--publish-only" in command and "--run" in command
    selected = command[command.index("--run") + 1]
    assert row(lab, "prog_boom_runs", "run_id=?", (selected,))["publish_retries"] == 1
    assert kwargs["start_new_session"] is True
    import subprocess
    for name in ("stdin", "stdout", "stderr"):
        assert kwargs[name] == subprocess.DEVNULL
    update(lab, "prog_boom_runs", "1", publish_retries=2)
    calls.clear()
    boom.step(201)
    assert calls == []
    for run in lab.store.read("SELECT * FROM prog_boom_runs"):
        assert (run["state"], run["failed_stage"], run["error_code"]) == (
            "failed", "publication", "publish_recovery_failed")


@pytest.mark.exclusive
def test_boom_retention_slots_and_slow_fs_keeper_budget(lab, monkeypatch):
    boom = boot(lab)
    from engine.keeper import Keeper
    old = lab.clock() - 31 * DAY
    claim(lab, "1" * 32, at=old)
    publish(lab, "1" * 32)
    for identifier in ("2" * 32, "3" * 32):
        claim(lab, identifier, at=old, refresh=True)
        boom.finish_no_generation(identifier, now=old + 1)
        update(lab, "prog_boom_runs", "run_id=?", (identifier,),
               detail_json=json.dumps({"scratch_dir": str(lab.scratch / identifier)}))
    # Both FK heads protect their rows; the live waiter independently protects another.
    update(lab, "prog_boom_accounts", "1", last_attempt_run_id="1" * 32)
    boom.register_waiter("2" * 32, *live_witness())
    boom.prune_runs_step(lab.clock())
    kept = {item["run_id"] for item in lab.store.read("SELECT run_id FROM prog_boom_runs")}
    assert kept == {"1" * 32, "2" * 32}
    assert lab.store.read("SELECT * FROM prog_boom_reclaim WHERE kind='scratch'")
    boom.unregister_waiter("2" * 32, *live_witness())
    boom.prune_runs_step(lab.clock())
    assert not lab.store.read("SELECT * FROM prog_boom_runs WHERE run_id=?", ("2" * 32,))
    question_key = key(lab, "An old question.", tools=True)
    claim(lab, "4" * 32, at=old, account_key=question_key, is_standing=False, mode="tools",
          hint="An old question.", record_id="4" * 32)
    boom.finish_no_generation("4" * 32, now=old + 1)
    update(lab, "prog_boom_accounts", "1", last_used_at=lab.clock() - 8 * DAY)
    update(lab, "prog_boom_programs", "1", gathering_at=old, last_used_at=old)
    directory = lab.root / U
    for name in ("gathering.md", "gathering.json", "threads.json"):
        blob(directory / name, "{}" if name.endswith(".json") else "An old gathering.")
    boom.register_waiter("4" * 32, *live_witness())
    boom.sweep_idle_blobs()
    assert not lab.store.read("SELECT * FROM prog_boom_reclaim WHERE kind='account_idle' AND account_key=?",
                              (question_key,))
    boom.unregister_waiter("4" * 32, *live_witness())
    boom.sweep_idle_blobs()
    queued = [dict(item) for item in lab.store.read("SELECT * FROM prog_boom_reclaim")]
    assert any(item["kind"] == "account_idle" and item["account_key"] == question_key for item in queued)
    assert not any(item["kind"] == "account_idle" and item["account_key"] == key(lab) for item in queued)
    assert any(Path(item["path"]).name == "threads.json" and item["kind"] == "gathering" for item in queued)
    keeper = Keeper(lab.store, clock=lab.clock, boot_at=None)
    assert isinstance(keeper.boom, lab.module.Boom)
    keeper.boom = lab.module.Boom(lab.store, clock=lab.clock, root=lab.root, scratch=lab.scratch,
                                  spawner=lambda *args, **kwargs: SimpleNamespace(pid=123))
    names = {slot.name for slot in keeper._hk_slots}
    assert {"prog:boom_runs", "prog:boom_blobs"} <= names
    # Isolate unrelated feeds, not the real pass, its Boom step or its housekeeping.
    for target, name in ((keeper, "_table"), (keeper, "_settle"), (keeper, "_close_pass"),
                         (keeper.meta, "step"), (keeper.meta, "admit_holds"),
                         (keeper.switchboard, "step"), (keeper.seats, "step")):
        monkeypatch.setattr(target, name, lambda *args, **kwargs: {"did": [], "errors": []})
    monkeypatch.setattr(keeper, "_is_ready", lambda now: False)
    monkeypatch.setattr(keeper, "_detached_recovery", lambda: False)
    keeper._hk_slots = [slot for slot in keeper._hk_slots if slot.name.startswith("prog:boom")]
    hits = []
    real_sleep = time.sleep

    def slow(name):
        def work(*args, **kwargs):
            hits.append(name)
            real_sleep(2.0)
            raise AssertionError(f"The keeper performed disk work: {name}")
        return work

    passes = []
    real_step = lab.module.Boom.step

    def checked_step(self, *args, **kwargs):
        passes.append(True)
        return real_step(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(lab.module.Boom, "step", checked_step)
        patch.setattr(os, "fsync", slow("fsync"))
        patch.setattr(shutil, "rmtree", slow("rmtree"))
        patch.setattr(Path, "unlink", slow("unlink"))
        patch.setattr(Path, "read_bytes", slow("hash input"))
        patch.setattr(hashlib, "sha256", slow("sha256"))
        for n in range(2):
            started = time.perf_counter()
            report = keeper.run_pass(lab.clock() + n)
            assert time.perf_counter() - started < 0.050
            assert not report["errors"], report
    assert hits == [] and len(passes) == 2
    # More eligible rows than a pass may delete: the cap is exercised, not only
    # checked as a constant on a three-row fixture.
    for n in range(51):
        identifier = f"{1000 + n:032x}"
        claim(lab, identifier, at=old, account_key=f"retention-batch-{n}", is_standing=False)
        boom.finish_no_generation(identifier, now=old + 1)
    with lab.store.write("prog") as tx:
        tx.execute("UPDATE prog_boom_accounts SET last_attempt_run_id=NULL "
                   "WHERE account_key LIKE 'retention-batch-%'")
    batch = boom.prune_runs_step(lab.clock())
    assert 0 < batch.deleted <= 50
    remaining = lab.store.read("SELECT run_id FROM prog_boom_runs WHERE account_key LIKE 'retention-batch-%'")
    assert 1 <= len(remaining) < 51


def test_resolve_boom_program_and_handle_rename_cascade(lab, monkeypatch):
    boom = boot(lab)
    boom.register_program(U, P, aliases=["migrated alias"])
    claim(lab, "1" * 32)
    boom.register_program(U, "[ap:BBB222]")
    from engine.meta import index
    index.ensure(lab.store)
    with lab.store.write("meta") as tx:
        tx.execute("INSERT INTO meta_programs(handle,core,root_id,name,kind) VALUES(?,?,?,?,?)",
                   ("[ap:META11]", "META11", U2, "A program known to Meta.", "full"))
    import oc_view_run
    monkeypatch.setattr(oc_view_run, "_resolve", lambda *args: pytest.fail("Resolution reached Workflowy."))
    with room(lab) as reader:
        for handle in (P, "[ap:BBB222]", U, U[:8], "migrated alias"):
            data = envelope(reader.resolve_boom_program(handle))["data"]
            assert data["program_uuid"] == U and data["program"] == "[ap:BBB222]"
        data = envelope(reader.resolve_boom_program("[ap:META11]"))["data"]
        assert data["program_uuid"] == U2 and data["source"] == "meta_programs"
    # A four-byte shared prefix must not silently select the first program.
    with lab.store.write("meta") as tx:
        for n in (1, 2):
            tx.execute("INSERT INTO meta_programs(handle,core,root_id,name,kind) VALUES(?,?,?,?,?)",
                       (f"[ap:AMB00{n}]", f"AMB00{n}", f"aaaaaaaa-000{n}-4000-8000-000000000000",
                        "An ambiguous local prefix.", "full"))
    with room(lab) as reader:
        envelope(reader.resolve_boom_program("aaaaaaaa"), ok=False, error="invalid_argument")
    with lab.store.write("prog") as tx:
        tx.execute("DELETE FROM prog_boom_meta WHERE key='migrated_v2_at'")
    with room(lab) as reader:
        envelope(reader.resolve_boom_program(P), ok=False, error="boom_migration_pending")


def test_room_boom_queries_readonly_and_retry_eligibility(lab):
    boom = boot(lab)
    claim(lab, "1" * 32, at=100)
    text = "A verified Markdown body, including Unicode: café."
    publish(lab, "1" * 32, text)
    claim(lab, "2" * 32, at=200, refresh=True)
    boom.record_failure("2" * 32, failed_stage="writer", error_code="opencode_http_502",
                        error_detail="The writer failed.", now=lab.clock())
    provenance = {"keep_under": ["[ap:KEEP11]"], "joined": [{"session": "ses_joiner", "runtime": "opencode"}],
                  "human_joined": True}
    claim(lab, "3" * 32, at=300, refresh=True, detail=provenance)
    boom.attach_owner("3" * 32, *live_witness())
    boom.register_waiter("3" * 32, *live_witness())
    for n in range(24):
        identifier = f"{n + 100:032x}"
        claim(lab, identifier, at=400 + n, account_key=f"question-{n}", is_standing=False)
        boom.finish_no_generation(identifier)
    with room(lab) as reader:
        assert reader.store.read_only is True
        trace = []
        reader.store.db.set_trace_callback(trace.append)
        version = reader.store.read("PRAGMA data_version")[0][0]
        before = lab.store.db.total_changes
        answer = envelope(reader.boom(P, include_runs=True, body=True))
        assert text in list(values(answer["data"]))
        eligibility = next(item["retry_eligibility"] for item in mappings(answer["data"])
                           if "retry_eligibility" in item)
        # A new explicit attempt does not erase the failed-attempt cooldown before success.
        assert eligibility == {"automatic_eligible": False, "retry_eligible_at": lab.clock() + 3600,
                               "failed_cooldown_active": True, "explicit_refresh_allowed": True}
        detail = envelope(reader.boom_run("3" * 32))["data"]
        assert detail["owner_alive"] is True and detail["live_waiter_count"] == 1
        assert detail["keepUnder"] == provenance["keep_under"]
        assert detail["joined"] == provenance["joined"] and detail["humanJoined"] is True
        page = envelope(reader.boom_runs(P, limit=20))
        assert len(page["items"]) == 20 and page["has_more"] and page["next_cursor"]
        tail = envelope(reader.boom_runs(P, limit=20, cursor=page["next_cursor"]))
        ids = [item.get("run_id", item.get("runId")) for item in page["items"] + tail["items"]]
        assert len(ids) == len(set(ids)) == 27 and not tail["has_more"]
        assert reader.store.read("PRAGMA data_version")[0][0] == version
        assert reader.store.db.total_changes == 0 and lab.store.db.total_changes == before
        assert not any(sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER"))
                       for sql in trace)
        lab.clock.now += 3601
        after = envelope(reader.boom(P))["data"]
        eligibility = next(item["retry_eligibility"] for item in mappings(after) if "retry_eligibility" in item)
        assert eligibility["automatic_eligible"] is True and eligibility["failed_cooldown_active"] is False
    body = Path(row(lab, "prog_boom_accounts", "is_standing=1")["body_path"])
    body.write_text("Corrupted bytes.", encoding="utf-8")
    with room(lab) as reader:
        damaged = reader.boom(P, body=True)
        assert text not in list(values(damaged)) and "Corrupted bytes." not in list(values(damaged))
        assert not damaged["ok"] or any(item.get("error") for item in mappings(damaged["data"])), damaged


def test_oc_room_boom_cli_envelopes_and_exit_codes(lab, capsys):
    boot(lab, migrated=False)
    import oc_room
    assert cli(oc_room.main, ["boom", P, "--json"]) == 75
    envelope(json.loads(capsys.readouterr().out), ok=False, error="boom_migration_pending")
    lab.boom.mark_migrated()
    claim(lab, "1" * 32, operation_id="operation-room-1")
    publish(lab, "1" * 32)
    for argv in (["boom", P, "--json"], ["boom", P, "--runs", "--body", "--json"],
                 ["boom-run", "1" * 32, "--json"], ["boom-run", "operation-room-1", "--json"]):
        assert cli(oc_room.main, argv) == 0
        envelope(json.loads(capsys.readouterr().out))
    assert cli(oc_room.main, ["boom-run", "a missing run", "--json"]) == 4
    envelope(json.loads(capsys.readouterr().out), ok=False, error="not_found")
    assert oc_room.exit_code({"ok": False, "error": {"code": "conflict"}}) == 5
