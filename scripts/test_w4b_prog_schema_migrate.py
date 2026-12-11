"""Immutable W4-B acceptance, P1: schema, domain records, cutover and extension seams.

Contract: [ap:JWQ2W5] rev 2, sections 1 through 7. The other four acceptance
files reuse the inert fixtures here, not a substitute implementation of prog.
Missing candidate packages are assertion failures inside tests, never collection
errors, skips or fake production modules. All stores use the runner's ext4 tmp_path.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import FrozenInstanceError, asdict, is_dataclass
import hashlib
import importlib
import importlib.util
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from engine.store import FILE_NAME, Store, StoreError, Tx, WriteRefused


SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
PANE = REPO / "transcription-pane"
P = "[ap:ABC123]"
Q = "[ap:OTHER1]"
CORE = "ABC123"
T = 1796904000.0
LOCAL_KEYS = ("stop", "waits", "milestones", "resumed_at", "resumed_how")
KINDS = ("wait", "milestone", "stop", "resume", "seal", "seal_request")
SESSION = "ses_w4bacceptance000001"


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """Every implicit production opener is redirected before any domain import."""
    assert not tmp_path.resolve().as_posix().startswith("/mnt/"), "Use the WSL ext4 test runner"
    engine_dir = tmp_path / "engine"
    library = tmp_path / "library"
    library.mkdir()
    config = tmp_path / "session-history.json"
    config.write_text(json.dumps({
        "library_dir": str(library),
        "lock_dir": str(tmp_path / "locks"),
        "archive_path": str(tmp_path / "history" / "archive.sqlite3"),
        "export_dir": str(tmp_path / "exports"),
        "measure_dir": str(tmp_path / "measure"),
    }), encoding="utf-8")
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine_dir))
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("OC_SESSION_HISTORY_CONFIG", str(config))
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(tmp_path / "no-host.sock"))
    for key in ("CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID",
                "OC_CALLING_SESSION", "OC_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)
    import oc_history_settings
    settings = oc_history_settings.load()
    return SimpleNamespace(root=tmp_path, path=engine_dir / FILE_NAME, settings=settings,
                           cards=Path(settings.mark_path("cards")),
                           seals=Path(settings.mark_path("seals")),
                           queue=Path(settings.app_marks_dir) / "seal-queue.json",
                           locks=Path(settings.lock_dir))


def require_module(name, reason):
    """A deliberate red assertion at the missing locked interface, not an import error."""
    assert importlib.util.find_spec(name) is not None, reason
    return importlib.import_module(name)


def prog():
    return require_module("engine.prog", "W4-B P1 is missing: engine.prog is not implemented")


def plain(value):
    if hasattr(value, "to_dict"):
        return value.to_dict()
    return asdict(value) if is_dataclass(value) else value


def snapshot(store):
    """Logical bytes, including the journal, for zero-side-effect and rollback proofs."""
    tables = [row[0] for row in store.read(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {name: sorted((tuple(row) for row in store.read(f'SELECT * FROM "{name}"')), key=repr)
            for name in tables}


def files_under(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*") if path.is_file() and path.suffix not in (".db",)}


def enable_mail(store):
    from engine.msg import Mail
    Mail.ensure(store)
    with store.write("msg") as tx:
        tx.execute("INSERT OR REPLACE INTO msg_counters(key,value,text_value,updated_at) "
                   "VALUES ('cutover_state',1,'live',?)", (T,))
    return Mail(store, clock=lambda: T, spawn=lambda *args, **kwargs: None)


@contextmanager
def records(env, *, migrated=True, peers=False, clock=None):
    module = prog()
    with Store.open(env.path) as store:
        module.ensure(store)
        mail = enable_mail(store)
        roles = docket = None
        if peers:
            from engine.seats import load, tenures
            from engine.desk import schema as desk_schema
            roles = load()
            tenures.ensure(store)
            desk_schema.ensure(store)
            dk = require_module("engine.dk", "The locked W3-A Docket seam is not joined to this base")
            dk.Docket.ensure(store)
            docket = dk.Docket(store, mail=mail, clock=clock or (lambda: T))
        owner = module.ProgRecords(store, mail=mail, docket=docket, roles=roles,
                                   clock=clock or (lambda: T))
        if migrated:
            owner.mark_migrated(at=T - 100)
        yield store, owner, mail


def send(mail, key, *, sender="manager", kind="steer", recipient=None, program=P, **extra):
    values = dict(key=key, kind=kind, sender=sender, recipient=recipient or f"program:{P}",
                  program=program, when="now", body=f"Acceptance message {key}",
                  authority="system" if sender == "engine" else "manager",
                  sender_actor="engine" if sender == "engine" else "manager",
                  sender_class="system" if sender == "engine" else "standing_role",
                  author_kind="system_notice" if sender == "engine" else "agent_steer")
    values.update(extra)
    return mail.send(**values)


def queue_entry(core=CORE, *, number=1, state="queued", action="seal", at=T):
    return dict(id=f"{number:012x}", core=core, action=action, via="app:phone", outcome="auto",
                clear_star=False, batch=None, state=state, queued_at=at, not_before=0.0,
                attempts=0, started_at=at if state == "running" else None,
                ended_at=at + 1 if state not in ("queued", "running") else None,
                reply=None, message="An acceptance queue entry")


def seed_queue(owner, *entries, paused=None, deadlines=0, docks=0):
    def change(data):
        data.update(paused=deepcopy(paused), deadlines=deadlines, docks=docks)
        data["entries"].extend(deepcopy(entries))
        return [entry["id"] for entry in entries]
    return owner.queue_mutate(change)


def migration_call(fn, store, settings, *, plan=None):
    """Only the three locked migrator entry points; their argument spelling is not locked.

    Bind real Store/Settings objects by their declared names. An optional plan
    object is passed only to a production function that declares it. No migration
    result or production module is fabricated.
    """
    available = {
        "store": store, "settings": settings, "cfg": settings, "config": settings,
        "plan": plan, "now": T, "at": T, "clock": lambda: T,
        "cards_dir": Path(settings.mark_path("cards")),
        "cards_folder": Path(settings.mark_path("cards")),
        "seals_path": Path(settings.mark_path("seals")),
        "queue_path": Path(settings.app_marks_dir) / "seal-queue.json",
    }
    args, kwargs = [], {}
    for name, parameter in inspect.signature(fn).parameters.items():
        if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            continue
        if name not in available:
            assert parameter.default is not inspect.Parameter.empty, (
                f"The locked migrator {fn.__name__} has an undocumented required argument: {name}")
            continue
        if name == "plan" and plan is None and parameter.default is not inspect.Parameter.empty:
            continue
        if parameter.kind == parameter.POSITIONAL_ONLY:
            args.append(available[name])
        else:
            kwargs[name] = available[name]
    return fn(*args, **kwargs)


def candidate_launcher(root):
    """Run unchanged oc.sh against these candidate bytes, never its published-main trampoline.

    The scratch launcher has the same snapshot marker used by production
    materialization. All project code remains symlinked to the checkout under
    test; no tracked file or published runtime is modified.
    """
    target = root / "candidate"
    scripts = target / "scripts"
    scripts.mkdir(parents=True)
    (target / ".published-source.json").write_text('{"acceptance_fixture": true}\n', encoding="utf-8")
    for path in SCRIPTS.iterdir():
        if path.name in ("__pycache__", ".pytest_cache"):
            continue
        if path.name == "oc.sh":
            shutil.copy2(path, scripts / path.name)
        else:
            (scripts / path.name).symlink_to(path, target_is_directory=path.is_dir())
    return scripts / "oc.sh"


def cli(launcher, *args):
    result = subprocess.run(["bash", str(launcher), *args], cwd=REPO, env=os.environ.copy(),
                            text=True, capture_output=True, timeout=45)
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert lines, (result.returncode, result.stdout, result.stderr)
    try:
        answer = json.loads(lines[-1])
    except ValueError:
        pytest.fail(f"The CLI did not return a JSON envelope: {result.stdout}\n{result.stderr}")
    return result.returncode, answer


class Workflowy:
    """Only the external note transport is inert; ProgramCards itself is always real."""
    def __init__(self):
        self.root_id = "01234567-89ab-cdef-0123-456789abcdef"
        self.card_id = "11111111-89ab-cdef-0123-456789abcdef"
        self.root = dict(id=self.root_id, name=f"{P} Acceptance program #prog-root",
                         note="```yaml\nprogram_interface:\n  schema_version: 1\n```")
        self.children, self.calls = [], []
        self.now = T

    async def read_note(self, handle):
        self.calls.append(("read", handle))
        row = next(row for row in self.children if row["id"] == handle)
        return row["name"], row["note"]

    async def call(self, family, verb, params):
        self.calls.append((family, verb, deepcopy(params)))
        if (family, verb) == ("node", "scry"):
            return json.dumps(dict(success=True, root=self.root, children=self.children,
                                   export_root_children_status="complete"))
        if (family, verb) == ("anchor", "point.capture"):
            assert params["ap_id"] == "auto" and params["record_kind"] == "card"
            self.children.append(dict(id=self.card_id, name="[ap:CARD01] " + params["name"] + " #prog-card",
                                      note=params["content"], modifiedAt=self.now, parent_id=self.root_id))
            return json.dumps(dict(success=True, detail=dict(root_node_ids=[self.card_id])))
        row = next(row for row in self.children if row["id"] == params["node_handle"])
        if (family, verb) == ("node", "edit"):
            row.update(note=params["note"], modifiedAt=self.now)
        elif (family, verb) == ("node", "move"):
            self.children.remove(row)
            self.children.insert(0, row)
        elif (family, verb) == ("node", "export"):
            return json.dumps(dict(nodes=[row]))
        else:
            raise AssertionError((family, verb, params))
        return json.dumps(dict(success=True, changed=True))


def make_cards(env, *, clock=None):
    from program_cards import ProgramCards
    return ProgramCards(env.cards, env.locks / "program-cards", clock=clock or (lambda: T),
                        warn=lambda message: None)


def write_card(cards, wf=None):
    wf = wf or Workflowy()
    result = asyncio.run(cards.write(wf, P, by="Manager", purpose="Keep the current program facts recoverable.",
                                    result="Waiting on a decision.", state="halted"))
    assert result["core"] == CORE
    return wf


def readers(module, store):
    cls = module.ProgRecords
    return {
        "get": lambda: cls.get(store, P, "wait", "D-1"),
        "list_records": lambda: cls.list_records(store, P),
        "card_locals": lambda: cls.card_locals(store, P),
        "card_locals_many": lambda: cls.card_locals_many(store),
        "open_scheduled_wait": lambda: cls.open_scheduled_wait(store, P),
        "seal_get": lambda: cls.seal_get(store, P),
        "seals_latest": lambda: cls.seals_latest(store),
        "seals_active": lambda: cls.seals_active(store),
        "preview_seal": lambda: cls.preview_seal(store, P),
        "seal_queue_status": lambda: cls.seal_queue_status(store),
        "change_witness": lambda: cls.change_witness(store),
    }


def writers(owner):
    return {
        "record_resume": lambda: owner.record_resume(P, at=T, how="accepted"),
        "record_stop": lambda: owner.record_stop(P, at=T, identity=["D-1"], since=T - 1, by="Manager"),
        "upsert_decision_wait": lambda: owner.upsert_decision_wait(
            P, decision="D-1", ref="[ap:DEC001]", since=T, by="Manager"),
        "set_scheduled_wait": lambda: owner.set_scheduled_wait(
            P, until=T + 100, reason="Wait for the next observation", by="Manager", now=T),
        "clear_scheduled_wait": lambda: owner.clear_scheduled_wait(P, by="Manager", now=T),
        "record_milestone": lambda: owner.record_milestone(
            P, name="Accepted", on="Unit 1", at=T, record="[ap:PROOF1]", by="Manager"),
        "record_seal_entry": lambda: owner.record_seal_entry(
            P, sealed_at_ms=int(T * 1000), seal_ap="[ap:SEAL01]", by="oc_seal"),
        "seal": lambda: owner.seal(P, now=T),
        "reopen": lambda: owner.reopen(P, now=T),
        "queue_mutate": lambda: seed_queue(owner, queue_entry()),
    }


@pytest.mark.parametrize("case", ["registration", "constraints", "authorizer"])
def test_prog_schema_constraints_and_module_authorizer(isolated, case):
    module = prog()
    import engine.store as shared
    import test_engine_guards as guards
    assert "prog" in shared.MODULES and guards.OWNERS.get("prog") == "prog"
    expected_events = ("prog.record_changed", "prog.wait_changed", "prog.sealed",
                       "prog.reopened", "prog.seal_request_changed")
    assert shared.PROG_KINDS == expected_events
    assert set(expected_events) <= set(shared.EVENT_KINDS)
    assert all(shared.WRITERS[kind] == ("prog",) for kind in expected_events)
    assert {("prog", "msg"), ("prog", "seats"), ("prog", "dk")} <= guards.OUTBOX_WRITES
    with Store.open(isolated.path) as store:
        ensured = module.ensure(store)
        assert isinstance(ensured, dict) and ensured.get("prog.records") == 1
        assert all(isinstance(version, int) for version in ensured.values())
        assert module.ensure(store)["prog.records"] == 1
        assert module.ProgRecords.ensure(store) == 1
        assert store.read("SELECT version FROM engine_schema WHERE name='prog.records'")[0][0] == 1
        names = {row[0] for row in store.read("SELECT name FROM sqlite_master")}
        assert {"prog_meta", "prog_records", "prog_records_kind_ending", "prog_records_open_waits",
                "prog_records_queue_due", "prog_records_updated"} <= names
        columns = {row["name"]: dict(row) for row in store.read("PRAGMA table_info(prog_records)")}
        assert set(columns) == {"program", "kind", "id", "subkind", "opened_at", "ended_at",
                                "ending", "due_at", "body", "updated_at", "version"}
        assert [columns[key]["pk"] for key in ("program", "kind", "id")] == [1, 2, 3]
        if case == "constraints":
            insert = ("INSERT INTO prog_records(program,kind,id,opened_at,body,updated_at,version) "
                      "VALUES (?,?,?,1,?,1,?)")
            for bad in (
                ("TE5SN4", "wait", "x", "{}", 1),
                ("[ap:BAD ID]", "wait", "x", "{}", 1),
                ("[ap:]", "wait", "x", "{}", 1),
                (P, "pause", "x", "{}", 1),
                (P, "boom_run", "x", "{}", 1),
                (P, "conductor_state", "x", "{}", 1),
                (P, "record_home", "x", "{}", 1),
                (P, "wait", " ", "{}", 1),
                (P, "wait", "x", "{", 1),
                (P, "wait", "x", "{}", 0),
            ):
                with pytest.raises(sqlite3.IntegrityError):
                    with store.write("prog") as tx:
                        tx.execute(insert, bad)
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("prog") as tx:
                    tx.execute("INSERT INTO prog_meta VALUES (' ', 'x', 1)")
            assert store.read("SELECT COUNT(*) FROM prog_records")[0][0] == 0
        if case == "authorizer":
            for prefix in ("seats", "msg", "dk"):
                store.schema(f"{prefix}.w4b_probe", [f"CREATE TABLE {prefix}_w4b_probe(value TEXT)"])
                before = snapshot(store)
                with pytest.raises(WriteRefused):
                    with store.write("prog") as tx:
                        tx.execute(f"INSERT INTO {prefix}_w4b_probe VALUES ('not yours')")
                assert snapshot(store) == before
                with store.write(("prog", prefix)) as tx:
                    tx.execute(f"INSERT INTO {prefix}_w4b_probe VALUES ('declared outbox')")
            with pytest.raises(WriteRefused):
                store.event("msg", "prog.record_changed", program=P)
        with Store.reader(isolated.path) as reader:
            before = snapshot(reader)
            assert module.ensure(reader)["prog.records"] == 1
            assert snapshot(reader) == before


@pytest.mark.parametrize("case", ["cutover readers", "cutover writers", "domain records", "extension hooks"])
def test_prog_records_crud_cas_and_six_lean_kinds(isolated, monkeypatch, case):
    module = prog()
    import engine.store as shared
    assert module.ProgNotMigrated is shared.ProgNotMigrated
    assert module.ProgError is shared.ProgError
    assert issubclass(module.ProgError, StoreError)
    for name in ("ProgNotFound", "ProgConflict", "ProgNotMigrated", "ProgInvalidRecord"):
        assert issubclass(getattr(module, name), module.ProgError)
    assert issubclass(module.ProgNotFound, LookupError)
    assert issubclass(module.ProgInvalidRecord, ValueError)
    assert module.RECORD_KINDS == KINDS
    assert module.SCHEMA_NAME == "prog.records"
    assert module.WAIT_SUBKINDS == ("decision", "scheduled_event")
    assert module.SEAL_STATES == ("sealed", "reopened")
    assert module.SEAL_OUTCOMES == ("completed", "stopped")
    assert module.SEAL_REQUEST_STATES == ("queued", "running", "done", "refused", "cancelled", "uncertain")
    assert module.SEAL_REQUEST_ACTIONS == ("seal", "reopen", "release", "release_revoke", "pause", "unpause")
    if case.startswith("cutover"):
        with records(isolated, migrated=False) as (store, owner, mail):
            assert not module.ProgRecords.is_migrated(store)
            before = snapshot(store)
            calls = readers(module, store) if case == "cutover readers" else writers(owner)
            callbacks = []
            calls["require_migrated"] = lambda: module.ProgRecords.require_migrated(store)
            if case == "cutover writers":
                calls["queue_mutate"] = lambda: owner.queue_mutate(lambda data: callbacks.append(data))
            for name, call in calls.items():
                with pytest.raises(module.ProgNotMigrated):
                    call()
                assert snapshot(store) == before, f"{name} must fail before side effects"
            assert callbacks == []
            with Store.reader(isolated.path) as reader:
                for name, call in readers(module, reader).items():
                    with pytest.raises(module.ProgNotMigrated):
                        call()
            # A missing schema is the same gate, not an OperationalError or an empty answer.
            with Store.open(isolated.root / "no-prog" / FILE_NAME) as empty:
                assert not module.ProgRecords.is_migrated(empty)
                for name, call in readers(module, empty).items():
                    with pytest.raises(module.ProgNotMigrated):
                        call()
            owner.mark_migrated(at=T)
            assert module.ProgRecords.require_migrated(store) == T
            assert module.ProgRecords.is_migrated(store)
        return
    if case == "domain records":
        with records(isolated) as (store, owner, mail):
            a = owner.record_resume(P, at=T, how="delivery")
            b = owner.record_resume(P, at=T, how="accepted")
            assert (a.kind, a.id, b.version) == ("resume", "current", a.version + 1)
            assert b.body == {"resumed_at": T, "resumed_how": "accepted"}
            owner.record_resume(P, at=T - 1, how="delivery")
            owner.record_resume(P, at=T, how="delivery")
            assert module.ProgRecords.get(store, P, "resume", "current").body == b.body
            wait = owner.upsert_decision_wait(P, decision="D-1", ref="[ap:DEC001]", since=T, by="Manager")
            assert (wait.kind, wait.subkind, wait.id, wait.open) == ("wait", "decision", "D-1", True)
            before = snapshot(store)
            same = owner.upsert_decision_wait(P, decision="D-1", ref="[ap:DEC001]", since=T, by="Manager")
            assert same.version == wait.version and snapshot(store) == before
            stop = owner.record_stop(P, at=T + 1, identity=["D-1"], since=T, by="watch")
            assert stop.kind == "stop" and stop.body["stops"] == 1 and stop.body["anchor"] == int(T + 1)
            anchored = module.ProgRecords.get(store, P, "wait", "D-1")
            assert anchored.body["anchor"] == int(T + 1)
            assert anchored.version > wait.version
            again = owner.record_stop(P, at=T + 2, identity=["D-1"], since=T, by="watch")
            assert again.version == stop.version + 1 and again.body["stops"] == 2
            ended = owner.upsert_decision_wait(P, decision="D-1", ref="[ap:DEC001]", since=T,
                                               by="Manager", ended={"at": T + 3, "why": "applied"})
            assert not ended.open and ended.ending == "applied" and ended.version > anchored.version
            before = snapshot(store)
            with pytest.raises((module.ProgConflict, module.ProgInvalidRecord)):
                owner.upsert_decision_wait(P, decision="D-1", ref="[ap:DEC001]", since=T, by="Manager")
            assert snapshot(store) == before
            milestone = owner.record_milestone(P, name="Accepted", on="Unit 1", at=T,
                                                record="[ap:PROOF1]", by="Manager", revision=2)
            assert milestone.kind == "milestone"
            evidence = ["Accepted", "Unit 1", "[ap:PROOF1]", T, 2]
            hashes = {hashlib.sha256(json.dumps(evidence, **options).encode()).hexdigest()[:16]
                      for options in ({}, {"separators": (",", ":")})}
            assert milestone.id in hashes
            before = snapshot(store)
            assert owner.record_milestone(P, name="Accepted", on="Unit 1", at=T,
                                          record="[ap:PROOF1]", by="Manager", revision=2).id == milestone.id
            assert snapshot(store) == before
            seal = owner.record_seal_entry(P, sealed_at_ms=int(T * 1000), seal_ap="[ap:SEAL01]",
                                           by="oc_seal", outcome="completed", at_ms=int(T * 1000))
            reopened = owner.reopen(P, now=T + 10)
            current = module.ProgRecords.get(store, P, "seal", "current")
            assert current.version > seal.version and current.ending == "reopened"
            assert current.opened_at == T and current.body["sealed_at"] == int(T * 1000)
            assert [item["state"] for item in current.body["history"]] == ["sealed", "reopened"]
            assert current.body["history"][0] == seal.body["history"][0]
            before = snapshot(store)
            with pytest.raises(module.ProgNotFound):
                owner.reopen("[ap:MISSING]", strict=True, now=T + 10)
            assert snapshot(store) == before
            seed_queue(owner, queue_entry())
            queue = module.ProgRecords.get(store, P, "seal_request", "000000000001")
            assert queue.ending == "queued" and queue.subkind == "seal"
            owner.queue_mutate(lambda data: data["entries"][0].update(state="running", started_at=T))
            changed = module.ProgRecords.get(store, P, "seal_request", queue.id)
            assert changed.version == queue.version + 1 and changed.ending == "running"
            owner.queue_mutate(lambda data: data["entries"].clear())
            assert module.ProgRecords.get(store, P, "seal_request", queue.id) is None
            seed_queue(owner, queue_entry(number=2))
            all_rows, more = module.ProgRecords.list_records(store, P, limit=100)
            assert not more and {row.kind for row in all_rows} == set(KINDS)
            page, more = module.ProgRecords.list_records(store, P, limit=2)
            assert len(page) == 2 and more
            cursor = (page[-1].program, page[-1].kind, page[-1].id)
            rest, more = module.ProgRecords.list_records(store, P, after=cursor, limit=100)
            assert not more and {(r.kind, r.id) for r in page + rest} == {(r.kind, r.id) for r in all_rows}
            locals_now = module.ProgRecords.card_locals(store, P)
            assert locals_now["resumed_how"] == "accepted"
            assert locals_now["stop"] == again.body
            assert locals_now["waits"][0] == ended.body
            assert locals_now["milestones"][0] == milestone.body
            batch_locals = module.ProgRecords.card_locals_many(store, [P])
            assert batch_locals.get(P, batch_locals.get(CORE)) == locals_now
            assert module.ProgRecords.open_scheduled_wait(store, P) is None
            assert is_dataclass(wait) and wait.to_dict()["program"] == P
            with pytest.raises(FrozenInstanceError):
                wait.version = 99
            # Stale CAS is injected at the actual SQL boundary, without inventing an expect_version API.
            owner.upsert_decision_wait(P, decision="D-2", ref="[ap:DEC002]", since=T, by="Manager")
            cas_calls = [
                ("resume", "current", lambda: owner.record_resume(P, at=T + 20, how="accepted")),
                ("stop", "current", lambda: owner.record_stop(
                    P, at=T + 20, identity=["D-2"], since=T, by="watch")),
                ("wait", "D-2", lambda: owner.upsert_decision_wait(
                    P, decision="D-2", ref="[ap:DEC003]", since=T, by="Manager")),
                ("seal", "current", lambda: owner.record_seal_entry(
                    P, sealed_at_ms=int((T + 20) * 1000), seal_ap="[ap:SEAL02]", by="oc_seal")),
                ("seal_request", "000000000002", lambda: owner.queue_mutate(
                    lambda data: data["entries"][0].update(message="A changed queue entry"))),
            ]
            for kind, record_id, call in cas_calls:
                original = Tx.execute
                observed = []

                def stale(tx, sql, parameters=()):
                    normalized = " ".join(sql.lower().split())
                    mutates = re.search(r'\b(?:update|delete\s+from)\s+["`\[]?prog_records\b', normalized)
                    selects_kind = (kind in parameters or
                                    re.search(rf"\bkind\s*=\s*['\"]{kind}['\"]", normalized))
                    if mutates and selects_kind and not observed:
                        assert "version" in normalized.split("where", 1)[-1], (
                            f"{kind} mutations must compare the observed version")
                        observed.append(sql)
                        original(tx, "UPDATE prog_records SET version=version+1 "
                                     "WHERE program=? AND kind=? AND id=?", (P, kind, record_id))
                    return original(tx, sql, parameters)

                before = snapshot(store)
                with monkeypatch.context() as patch:
                    patch.setattr(Tx, "execute", stale)
                    with pytest.raises(module.ProgConflict):
                        call()
                assert observed and snapshot(store) == before, kind
            # Milestones are content-addressed and immutable: a restatement is a
            # no-write read of the same version, not an invented stale-update API.
            assert module.ProgRecords.get(store, P, "milestone", milestone.id).version == milestone.version
        return
    # The real upstream peers are deliberately required, not mocked on the older T base.
    with records(isolated, peers=True) as (store, owner, mail):
        stages = []

        def constructor_hook(tx, program, at):
            assert program == P and at == T and store.db.in_transaction
            assert set(tx.modules) == {"prog", "seats", "msg", "dk"}
            assert tx.execute("SELECT ending FROM prog_records WHERE program=? AND kind='wait'",
                              (P,)).fetchone()[0] == "sealed"
            tx.execute("INSERT INTO prog_meta VALUES ('w4d_hook','retired',?)", (at,))
            stages.append("constructor")

        def call_hook(tx, program, at):
            assert stages == ["constructor"] and store.db.in_transaction
            assert tx.execute("SELECT value FROM prog_meta WHERE key='w4d_hook'").fetchone()[0] == "retired"
            stages.append("call")

        owner.upsert_decision_wait(P, decision="D-1", ref="[ap:DEC001]", since=T - 1, by="Manager")
        from engine.dk import Docket
        from engine.seats import load
        hooked = module.ProgRecords(store, mail=mail, docket=Docket(store, mail=mail, clock=lambda: T), roles=load(),
                                    clock=lambda: T, on_seal_hooks=(constructor_hook,))
        result = hooked.seal(P, now=T, on_seal=(call_hook,))
        assert stages == ["constructor", "call"] and result.program == P
        assert is_dataclass(result) and result.to_dict()["program"] == P
        with pytest.raises(FrozenInstanceError):
            result.version = 99
        preview = module.ProgRecords.preview_seal(store, P)
        assert is_dataclass(preview) and preview.already_sealed and preview.to_dict()["program"] == P
        with pytest.raises(FrozenInstanceError):
            preview.program = Q
        assert module.ensure(store)["prog.records"] == 1
        # Additive sub-schema names share the existing prog authorizer; no placeholder kind is needed.
        # Do not occupy the real W4-C/W4-D schema names: this immutable test survives their later join.
        store.schema("prog.w4b_extension_probe_c", ["CREATE TABLE prog_w4c_probe(value TEXT)"])
        store.schema("prog.w4b_extension_probe_d", ["CREATE TABLE prog_w4d_probe(value TEXT)"])
        with store.write("prog") as tx:
            tx.execute("INSERT INTO prog_w4c_probe VALUES ('one package')")
            tx.execute("INSERT INTO prog_w4d_probe VALUES ('one authorizer')")
        assert module.RECORD_KINDS == KINDS


def legacy_inputs(env):
    env.cards.mkdir(parents=True)
    card = dict(schemaVersion=1, core=CORE, root=P, card="[ap:CARD01]", title="A retained Workflowy cache",
                purpose={"text": "Keep the existing purpose.", "at": T, "by": "Manager", "rev": 1},
                result={"text": "Waiting on a decision.", "state": "halted", "at": T, "by": "Conductor"},
                source="sync", workflowy_modified=T,
                stop={"since": T - 10, "stops": 2, "last_at": T, "anchor": int(T),
                      "identity": ["D-1"], "ended": None},
                waits=[
                    {"id": "D-1", "decision": "D-1", "wait_kind": "decision", "source": "typed",
                     "ref": "[ap:DEC001]", "words": None, "since": T - 10, "anchor": int(T),
                     "ended": None, "from": None},
                    {"id": "sw-aabbccdd", "wait_kind": "scheduled_event", "source": "typed",
                     "ref": "[ap:EVENT1]", "reason": "The scheduled observation is due",
                     "since": T, "due_at": T + 100, "wake_key": f"prog-wait:{P}:sw-aabbccdd",
                     "anchor": int(T), "ended": None},
                ],
                milestones=[{"name": "Accepted", "on": "Unit 1", "at": T - 2, "record": "[ap:PROOF1]",
                             "by": "Manager", "source": "typed", "revision": 1}],
                resumed_at=T - 20, resumed_how="accepted")
    (env.cards / f"{CORE}.json").write_text(json.dumps(card), encoding="utf-8")
    history = [
        dict(core=CORE, sealed_at=int((T - 30) * 1000), seal="[ap:SEAL01]", by="oc_seal",
             at=int((T - 30) * 1000), outcome="completed"),
        dict(core=CORE, sealed_at=int((T - 30) * 1000), seal="[ap:SEAL01]", by="oc_seal",
             at=int((T - 20) * 1000), state="reopened", outcome="completed"),
        dict(core=CORE, sealed_at=int(T * 1000), seal="[ap:SEAL02]", by="oc_seal",
             at=int(T * 1000), outcome="stopped"),
    ]
    env.seals.write_text("".join(json.dumps(item) + "\n" for item in history), encoding="utf-8")
    queue = dict(schemaVersion=1, entries=[queue_entry(), queue_entry(number=2, state="done")],
                 paused={"class": "account", "at": T, "message": "The account is paused"},
                 deadlines=1, docks=2)
    env.queue.write_text(json.dumps(queue), encoding="utf-8")
    return card, history, queue


@pytest.mark.parametrize("case", ["import and rerun", "corrupt card", "corrupt ledger", "corrupt queue",
                                 "rollback before commit"])
def test_prog_migrate_imports_cards_seals_queue_idempotently(isolated, monkeypatch, case):
    module = prog()
    migrator = require_module("engine.prog.migrate", "W4-B P1 is missing the atomic cutover importer")
    card, history, queue = legacy_inputs(isolated)
    if case.startswith("corrupt"):
        damaged = {"corrupt card": isolated.cards / f"{CORE}.json",
                   "corrupt ledger": isolated.seals, "corrupt queue": isolated.queue}[case]
        # A good record precedes the bad JSONL line: partial imports are forbidden.
        damaged.write_text((damaged.read_text() + "\n{") if case == "corrupt ledger" else "{",
                           encoding="utf-8")
    source_bytes = {path: path.read_bytes() for path in (isolated.cards / f"{CORE}.json",
                                                       isolated.seals, isolated.queue)}
    with Store.open(isolated.path) as store:
        module.ensure(store)
        before = snapshot(store)
        if case.startswith("corrupt"):
            with pytest.raises((module.ProgError, ValueError, OSError)):
                migration_call(migrator.apply_migration, store, isolated.settings)
            assert snapshot(store) == before
            assert all(path.read_bytes() == content for path, content in source_bytes.items())
            assert not list(isolated.root.rglob("*.pre-w4b-migrated"))
            return
        plan = migration_call(migrator.plan_migration, store, isolated.settings)
        assert snapshot(store) == before and not module.ProgRecords.is_migrated(store)
        assert all(path.read_bytes() == content for path, content in source_bytes.items())
        statements = []
        store.db.set_trace_callback(statements.append)
        if case == "rollback before commit":
            original = Tx.execute
            reached = []

            def fail_gate(tx, sql, parameters=()):
                if "records_migrated_at" in sql or "records_migrated_at" in tuple(parameters):
                    reached.append(sql)
                    raise OSError("Injected failure before the cutover gate commit")
                return original(tx, sql, parameters)

            with monkeypatch.context() as patch:
                patch.setattr(Tx, "execute", fail_gate)
                with pytest.raises(OSError, match="Injected failure"):
                    migration_call(migrator.apply_migration, store, isolated.settings, plan=plan)
            assert reached and snapshot(store) == before
            assert all(path.read_bytes() == content for path, content in source_bytes.items())
            assert not list(isolated.root.rglob("*.pre-w4b-migrated"))
            return
        # Archive/strip actions must observe an already committed gate from a separate reader.
        actions = []
        replace, rename = os.replace, os.rename

        def after_commit(source, target, *args, **kwargs):
            path = Path(source)
            destination = Path(target)
            if (path in source_bytes or destination in source_bytes
                    or str(destination).endswith(".pre-w4b-migrated")):
                with Store.reader(isolated.path) as reader:
                    assert module.ProgRecords.is_migrated(reader), "Legacy retirement preceded the SQLite commit"
                actions.append((path, destination))

        def checked_replace(source, target, *args, **kwargs):
            after_commit(source, target, *args, **kwargs)
            return replace(source, target, *args, **kwargs)

        def checked_rename(source, target, *args, **kwargs):
            after_commit(source, target, *args, **kwargs)
            return rename(source, target, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", checked_replace)
            patch.setattr(os, "rename", checked_rename)
            migration_call(migrator.apply_migration, store, isolated.settings, plan=plan)
        store.db.set_trace_callback(None)
        begins = [sql for sql in statements if sql.upper().startswith("BEGIN IMMEDIATE")]
        assert len(begins) == 1, statements
        assert sum(sql.upper() == "COMMIT" for sql in statements) == 1
        assert actions and module.ProgRecords.is_migrated(store)
        assert module.ProgRecords.card_locals(store, P) == {key: card[key] for key in LOCAL_KEYS}
        seal = module.ProgRecords.get(store, P, "seal", "current")
        assert seal.body["sealed_at"] == history[-1]["sealed_at"]
        assert seal.body["history"][0]["sealed_at"] == history[0]["sealed_at"]
        assert [item["at"] for item in seal.body["history"]] == [item["at"] for item in history]
        assert [item["state"] for item in seal.body["history"]] == ["sealed", "reopened", "sealed"]
        stored_queue = module.ProgRecords.seal_queue_status(store)
        assert stored_queue["entries"] == queue["entries"]
        assert all(stored_queue[key] == queue[key] for key in ("paused", "deadlines", "docks"))
        raw_cache = json.loads((isolated.cards / f"{CORE}.json").read_text())
        assert not set(LOCAL_KEYS) & set(raw_cache)
        assert all(raw_cache[key] == value for key, value in card.items() if key not in LOCAL_KEYS)
        assert not isolated.seals.exists() and not isolated.queue.exists()
        for path in (isolated.cards / f"{CORE}.json", isolated.seals, isolated.queue):
            archive = Path(str(path) + ".pre-w4b-migrated")
            assert archive.read_bytes() == source_bytes[path]
        parity = plain(migration_call(migrator.verify_parity, store, isolated.settings, plan=plan))
        if isinstance(parity, dict):
            assert parity.get("ok", parity.get("matches", True)) is True, parity
            assert not parity.get("errors") and not parity.get("mismatches"), parity
        else:
            assert parity is True, parity
        stable = snapshot(store)
        migration_call(migrator.apply_migration, store, isolated.settings)
        assert snapshot(store) == stable, "A second cutover must not append history or duplicate records"
