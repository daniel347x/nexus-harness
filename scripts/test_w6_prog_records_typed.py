"""Immutable L7WER9 rev 6 section 9, P3. External documents are private files.

FileWorkflowy implements the existing Workflowy/records boundary, not any policy,
pause or migration decision. It reloads on every read so another OS process can
make a real external edit without changing a SQLite version.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from copy import deepcopy
import fcntl
import inspect
import json
from pathlib import Path
import sqlite3
import uuid

import pytest

from engine.meta.feeds import MemoryRecords
import test_w6_engine_once_islands as H
from test_w6_engine_once_islands import db
from test_oc_seal import FakeDaemon, root_note

KINDS = ("wait", "milestone", "stop", "resume", "seal", "seal_request", "pause", "program_config",
         "archive_cut", "dev_artifact", "dev_artifact_cleanup", "curation_checkpoint", "tether",
         "carry_container", "launch_clearance")
STATE, STAGE, STAGE_A = "[ap:STATE1]", "[ap:STAGE1]", "[ap:STAGE2]"


def node_uuid(handle):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "w6-acceptance:" + handle))


def run(value):
    return asyncio.run(value) if inspect.isawaitable(value) else value


class FileWorkflowy(FakeDaemon):
    def __init__(self, path):
        super().__init__()
        self.path = Path(path)
        self.on_edit = None
        self.on_read = None
        if not self.path.exists():
            self.flush()
        self.reload()

    def reload(self):
        self.nodes = json.loads(self.path.read_text(encoding="utf-8"))

    def flush(self):
        part = self.path.with_suffix(".part")
        part.write_text(json.dumps(self.nodes, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        part.replace(self.path)

    def add(self, handle, name, note="", parent=None, archived=False):
        self.reload()
        answer = super().add(handle, name, note, parent, archived)
        self.flush()
        return answer

    def change(self, handle, note):
        self.reload()
        self.nodes[handle]["note"] = note
        self.flush()

    def note(self, handle):
        self.reload()
        return self.nodes[handle]["note"]

    async def read_note_text(self, handle):
        self.reload()
        handle = next((h for h in self.nodes if node_uuid(h) == handle), handle)
        if self.on_read:
            self.on_read(handle)
        return await super().read_note_text(handle)

    async def children(self, handle):
        self.reload()
        return await super().children(handle)

    async def call(self, family, verb, params):
        self.reload()
        params = dict(params)
        for key in ("node_handle", "root_handle"):
            if key in params:
                params[key] = next((h for h in self.nodes if node_uuid(h) == params[key]), params[key])
        if verb == "read":
            return await self.read_note_text(params["node_handle"])
        if verb == "resolve":
            handle = params["node_handle"]
            return json.dumps({"success": True, "uuid": node_uuid(handle), "ap_id": handle})
        if verb in ("edit", "append_note") and self.on_edit:
            self.on_edit(params)
        answer = await super().call(family, verb, params)
        if verb == "scry" and not params.get("output_file"):
            document = json.loads(answer)
            if document.get("root"):
                document["root"]["id"] = node_uuid(document["root"]["id"])
                for child in document.get("children", []):
                    child["id"] = node_uuid(child["id"])
                answer = json.dumps(document)
        if verb in ("edit", "append_note", "point.capture"):
            self.flush()
        return answer


class FileRecords(MemoryRecords):
    def __init__(self, wf):
        super().__init__()
        self.wf = wf
        self.refresh()

    def refresh(self):
        self.wf.reload()
        self.roots = {h: {"id": node_uuid(h), "name": h + " " + n["name"], "note": n["note"],
                          "parent_id": node_uuid(n["parent"]) if n["parent"] else None,
                          "children": [], "registry": []}
                      for h, n in self.wf.nodes.items()}

    def root(self, handle, **kwargs):
        self.refresh()
        handle = next((h for h in self.roots if node_uuid(h) == handle), handle)
        self.reads += 1
        if self.wf.on_read:
            self.wf.on_read(handle)
        return deepcopy(self.roots.get(handle))

    def socket(self, handle):
        return self.root(handle)

    def children(self, handle):
        self.refresh()
        parent = node_uuid(handle) if handle in self.roots else handle
        return [deepcopy(r) for r in self.roots.values() if r["parent_id"] == parent]

    async def read_note(self, handle):
        return await self.wf.read_note(handle)


def documents(tmp_path, *, full=False):
    wf = FileWorkflowy(tmp_path / "workflowy.json")
    if full:
        note = ('Program prose.\n```yaml\nprogram_interface:\n  schema_version: 1\n'
                '  state: "[ap:STATE1]"\n  seed:\n    stage_configuration: '
                '{handle: "[ap:STAGE1]", revision: 1}\n  sessions: []\n```\n')
        wf.add(H.P, "Program #prog-root", note)
        wf.add(STATE, "ConductorState", '```yaml\nconductor_state:\n  program: "[ap:PROG01]"\n'
               '  stage_configuration: "[ap:STAGE1]"\n```\n', H.P)
        for handle, text in ((STAGE, "Original policy"), (STAGE_A, "Accepted late policy")):
            wf.add(handle, "StageConfiguration", '```yaml\nstage_configuration:\n'
                   f'  program: "{H.P}"\n  profile: full\n  tests: "{text}"\n```\n', H.P)
    else:
        wf.add(H.P, "Quick program #prog-root", root_note(quick="running"))
    wf.add(H.SIGNAL, "Sample Swarm #prog-root", root_note(quick="running"))
    return wf


def install_external(monkeypatch, store, wf):
    import oc_common
    import oc_meta
    import oc_pause
    import oc_seal
    records = FileRecords(wf)
    meta = H.meta_for(store, records)
    monkeypatch.setenv("OC_ENGINE_DIR", str(store.path.parent))
    monkeypatch.setattr(oc_common, "Workflowy", lambda *a, **kw: wf)
    monkeypatch.setattr(oc_seal, "client", lambda: wf)
    monkeypatch.setattr(oc_seal, "quiescence", lambda *a, **kw: (True, ["Fixture hosts are quiet."], []))
    monkeypatch.setattr(oc_meta, "open_meta", lambda **kw: meta)
    monkeypatch.setattr(oc_pause, "clock", lambda: H.T + 10)
    return meta, records


def pause_cli(*argv):
    import oc_pause
    return run(oc_pause.run(oc_pause.parser().parse_args([H.P, *argv])))


def sync_cli(*argv):
    import oc_records_check
    return run(oc_records_check.main(["--sync-mirrors", H.P, "--json", *argv]))


def test_prog_records_15_closed_kinds_and_exclusions(tmp_path):
    schema = H.load("engine.prog.schema")
    assert tuple(schema.RECORD_KINDS) == KINDS
    with H.Store.open(tmp_path / "legacy.sqlite3") as db:
        db.schema(schema.SCHEMA_NAME, schema.PROG_SCHEMA[:1])
        with db.write("prog") as tx:
            tx.execute("INSERT INTO prog_records(program,kind,id,opened_at,body,updated_at,version) "
                       "VALUES (?,?,?,?,?,?,?)", (H.P, "resume", "old", H.T - 1, "{}", H.T, 1))
        H.prog_for(db, migrated=False)
        assert H.one(db, "SELECT * FROM prog_records WHERE id='old'")["body"] == "{}"
        indexes = {r["name"] for r in db.read("PRAGMA index_list(prog_records)")}
        assert {"prog_records_kind_ending", "prog_records_open_waits", "prog_records_queue_due",
                "prog_records_updated", "prog_records_active_pauses"} <= indexes
        for kind in KINDS:
            with db.write("prog") as tx:
                tx.execute("INSERT INTO prog_records(program,kind,id,opened_at,updated_at) VALUES (?,?,?,?,?)",
                           (H.P, kind, "sql-" + kind, H.T, H.T))
        for kind in ("boom_run", "conductor_state", "record_home", "invented"):
            with pytest.raises(sqlite3.IntegrityError):
                with db.write("prog") as tx:
                    tx.execute("INSERT INTO prog_records(program,kind,id,opened_at,updated_at) VALUES (?,?,?,?,?)",
                               (H.P, kind, "bad", H.T, H.T))


def test_program_config_strips_line_caps_and_cas(db):
    prog = H.prog_for(db)
    module = H.load("engine.prog.store")
    config = H.data(prog.set_program_config(H.P, kind="quick", stage_config_handle=None,
                    policy_source="quick_policy", policy={"profile": "quick", "hold_lines": 9, "max_lines": 11,
                                                         "tests": "Retain this actual policy."}))
    assert config["id"] == "current" and config["kind"] == "program_config"
    body = config["body"]
    assert body["policy"]["tests"] == "Retain this actual policy."
    assert not {"hold_lines", "max_lines"} & set(body["policy"])
    assert len(body["policy_revision"]) == 16
    before = H.logical_dump(db)
    with pytest.raises(module.ProgConflict):
        prog.set_program_config(H.P, kind="quick", stage_config_handle=None, policy_source="quick_policy",
                                policy={"profile": "quick"}, expected_version=config["version"] + 1)
    assert H.logical_dump(db) == before
    updated = H.data(prog.set_program_config(H.P, kind="quick", stage_config_handle=None,
                      policy_source="quick_policy", policy={"profile": "quick", "tests": "New policy"},
                      expected_version=config["version"]))
    assert updated["version"] == config["version"] + 1
    assert H.data(prog.program_config(db, H.P))["body"] == updated["body"]


def test_pause_rules_pause_now_parity_and_guarded_mirror_sync(db, tmp_path, monkeypatch):
    from engine.meta import rules
    prog = H.prog_for(db, verified=True)
    wf = documents(tmp_path)
    H.seed_program(db)
    install_external(monkeypatch, db, wf)
    pause = H.data(prog.set_pause(H.P, by="Dan", via="app:phone", paused_at=H.T,
                                  until=H.T + 60, why="A timed pause."))
    assert pause["opened_at"] == H.T and pause["due_at"] == H.T + 60
    assert pause["ended_at"] is None and pause["ending"] is None
    assert "in_force" not in pause["body"]
    for exits, why in (({}, None), ({"sealed_at": H.T + 1}, "seal"),
                       ({"resumed_at": H.T + 2}, "resume"), ({"worked_at": H.T + 3}, "work"),
                       ({"now": H.T + 60}, "until")):
        evaluated = rules.pause_now(pause["body"], **({"now": H.T + 10, **exits}))
        assert evaluated["in_force"] is (why is None)
        if why:
            assert evaluated["ended"]["by"] == why
    before_fact = H.data(prog.pause(db, H.P))
    rules.pause_now(pause["body"], now=H.T + 100)
    assert H.data(prog.pause(db, H.P)) == before_fact, "Timed expiry never mutates immutable pause facts"
    before = H.logical_dump(db)
    conflict = H.load("engine.prog.store").ProgConflict
    with pytest.raises(conflict):
        prog.clear_pause(H.P, by="Dan", via="cli", unpaused_at=H.T + 10,
                         expected_version=pause["version"] + 1)
    assert H.logical_dump(db) == before
    # The first sync creates the absent one-way mirror and records its digest.
    assert sync_cli() == 0
    original = wf.note(H.P)
    wf.change(H.P, original.replace("A timed pause.", "A real external instruction."))
    before = H.logical_dump(db)
    witness = wf.path.read_bytes()
    assert sync_cli() == 6
    assert wf.path.read_bytes() == witness and H.logical_dump(db) == before
    assert sync_cli("--force-overwrite-mirror") == 0
    assert "A timed pause." in wf.note(H.P)
    cleared = H.data(prog.clear_pause(H.P, by="Dan", via="cli", unpaused_at=H.T + 30,
                                      expected_version=pause["version"]))
    assert cleared["ended_at"] == H.T + 30 and cleared["ending"] == "unpaused"


def test_oc_policy_and_oc_pause_lock_sqlite_first_one_way_mirror(db, tmp_path, monkeypatch):
    import oc_history_settings
    import oc_policy
    from engine.room import Room
    prog = H.prog_for(db, verified=True)
    H.seed_program(db)
    wf = documents(tmp_path)
    install_external(monkeypatch, db, wf)
    seen = []

    def at_edit(params):
        # Read through an independent SQLite connection: a pending transaction on
        # the writer cannot make an uncommitted row visible here.
        with H.Store.reader(db.path) as reader:
            current = prog.pause(reader, H.P)
            assert current is not None
        lock = Path(oc_history_settings.load().lock_dir) / "program-seal-locks/PROG01.lock"
        with lock.open("a+") as fd:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seen.append(params)

    wf.on_edit = at_edit
    # A failed external edit must not roll the committed pause back.
    wf.fail["edit"] = [("error", "Injected Workflowy outage")]
    wf.fail["append_note"] = [("error", "Injected Workflowy outage")]
    pause_cli("--by", "Dan", "--json")
    assert prog.pause(db, H.P) is not None and seen
    assert "program_pause:" not in wf.note(H.P)
    # Policy adoption also holds the same OS lock and commits before mirroring.
    wf = documents(tmp_path, full=True)
    install_external(monkeypatch, db, wf)
    monkeypatch.setattr(Room, "holds", lambda self, *a, **kw: {"data": {"ok": True}})
    policy_seen = []

    def policy_edit(params):
        with H.Store.reader(db.path) as reader:
            record = H.data(prog.program_config(reader, H.P))
            assert record["body"]["stage_config_handle"] == STAGE_A
        lock = Path(oc_history_settings.load().lock_dir) / "program-seal-locks/PROG01.lock"
        with lock.open("a+") as fd:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        policy_seen.append(params)

    wf.on_edit = policy_edit
    run(oc_policy.adopt_stage_configuration(db, wf, H.P, STAGE_A, caller=H.E))
    assert policy_seen
    assert STAGE_A in wf.note(STATE)


def test_seven_extended_kinds_validators_and_crud(db):
    prog = H.prog_for(db)
    invalid = H.need(H.load("engine.prog.store"), "ProgInvalidRecord")
    bodies = {
        "archive_cut": {"cut_dock_ap": "[ap:CUT001]", "cut_at": H.T, "cut_number": 1, "count": 0, "status": "staged"},
        "dev_artifact": {"path": "/tmp/opencode/fixture", "owner_unit": "W6", "purpose": "Test evidence",
                         "release_when": "at seal", "recorded_at": H.T},
        "dev_artifact_cleanup": {"path": "/tmp/opencode/fixture", "disposition": "removed",
                                 "handed_to_ap": None, "cleaned_at": H.T},
        "curation_checkpoint": {"tags": ["opc-engine"], "diagram_paths": [], "commit_sha": "a" * 40,
                                 "level": 1, "recorded_at": H.T},
        "tether": {"target_handle": H.SOCKET, "kind": "socket", "state": "active", "recorded_at": H.T},
        "carry_container": {"container_ap": "[ap:CARRY1]", "from_session_id": H.E, "to_session_id": H.E,
                             "state": "staged", "recorded_at": H.T},
        "launch_clearance": {"scope_handle": H.SOCKET, "cleared_by": H.E, "clearance_ap": None,
                              "state": "cleared", "recorded_at": H.T},
    }
    for kind, body in bodies.items():
        saved = H.data(prog.put_typed_record(H.P, kind, "fixture", body, opened_at=H.T))
        assert saved["kind"] == kind and saved["body"] == body
        listed = prog.list_typed_records(db, kind, program=H.P, open_only=True)
        assert [H.data(r)["id"] for r in listed] == ["fixture"]
        before = H.logical_dump(db)
        with pytest.raises(invalid):
            prog.put_typed_record(H.P, kind, "missing-fields", {})
        assert H.logical_dump(db) == before
