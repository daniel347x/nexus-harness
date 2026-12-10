"""Immutable W4-A acceptance, P4 and P5: the registry's writers and CLI readers."""
from __future__ import annotations

import ast
import copy
import importlib
import inspect
import io
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest
import yaml

from engine.meta import index, rules
from engine.room import Room
from engine.seats import tenures
from test_w4a_seats_tenures_schema import (
    ADMIN, AUTH, BRIEFS, C, N, NOW, O, P, REPO, REPORT, SCOPE,
    all_rows, legacy_row, no_legacy, raw_interface, required, root_note, run, world,
)


BASE = "baea8f412081b6ee4204ac4413a411446bce4b73"


def install_workflowy(w, monkeypatch, *modules):
    """Patch concrete external-client factories, never the production operation under test."""
    import oc_common
    for module in (oc_common, *modules):
        for name in ("Workflowy", "WorkflowyHTTP"):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, lambda *a, **k: w.wf)


def seed_history(w, *, total=6):
    for number in range(1, total + 1):
        sid = C if number == 1 else O if number == total else f"ses_w4a_history_{number:04d}"
        w.session(sid)
        w.bind(sid, expect=number - 1, report_ap=REPORT if number == 1 else None)
    # SQLite is deliberately complete while the raw root contains no registry data.
    w.wf.notes[P] = root_note()
    return total


def test_oc_common_extract_yaml_block_pure_raw_and_quick_templates_clean(tmp_path, monkeypatch):
    """P4.1 / P4.6: the raw parser has no archive mode, and both root templates are clean."""
    import oc_common
    import oc_optimizer
    import oc_quick
    import oc_registry
    assert set(inspect.signature(oc_common.extract_yaml_block).parameters) == {"note", "key"}, (
        "W4-A missing: extract_yaml_block still exposes the history compatibility mode")
    assert not hasattr(oc_common, "_registry_compat_failures")
    assert not hasattr(oc_common, "registry_rows") and not hasattr(oc_common, "registry_from_note")
    with world(tmp_path, monkeypatch) as w:
        install_workflowy(w, monkeypatch)
        original = root_note([legacy_row(4, O)], archive="[ap:UNREAD]")
        expected = raw_interface(original)
        assert oc_common.extract_yaml_block(original, "program_interface") == {"program_interface": expected}
        assert w.wf.reads == []
        for full in (False, True):
            text = oc_quick.root_note_text(
                root=P, job="[ap:JOB001]", parent="[ap:PARENT]", route="fresh",
                map_handles=["[ap:MAP001]"], worker="quick-sol61-max", fork_from=None, before=None,
                authority=AUTH, state="running", worker_sid=None, record=None, now="2026-12-10T12:00:00Z",
                day="2026-12-10", full=full, skyview="[ap:SKY001]", brief=BRIEFS[0] if full else None)
            interface = raw_interface(text)
            assert "sessions_archive" not in interface and "sessions_archive_version" not in interface
            assert interface["seed"]["kind"] == ("job" if full else "quick")
            assert interface["sessions"][0]["number"] == 1
        stage = "[ap:STAGE1]"
        value = raw_interface(root_note())
        value["seed"]["stage_configuration"] = {"handle": stage, "revision": 1}
        w.wf.notes[P] = "```yaml\n" + yaml.safe_dump({"program_interface": value}) + "```\n"
        w.wf.notes[stage] = "```yaml\nstage_configuration:\n  tests:\n    lane: targeted\n```\n"

        async def children(client, handle):
            return "A private cached child inventory", []

        monkeypatch.setattr(oc_common, "cached_children", children)
        answer = oc_optimizer.program_records(P)
        assert answer["stage"] == stage and answer["tests"] == {"lane": "targeted"}
        tree = ast.parse((REPO / "scripts" / "oc_optimizer.py").read_text(encoding="utf-8"))
        assert not any(
            isinstance(node, ast.Call)
            and ((isinstance(node.func, ast.Name) and node.func.id == "extract_yaml_block")
                 or (isinstance(node.func, ast.Attribute) and node.func.attr == "extract_yaml_block"))
            and any(keyword.arg == "history" for keyword in node.keywords)
            for node in ast.walk(tree))


def test_oc_backend_claude_settings_preserved(tmp_path, monkeypatch):
    """Preservation / F12: routing and quota settings are not part of pointer retirement."""
    import oc_backend
    config = tmp_path / "routing-settings.json"
    payload = {"manager_session": "999", "claude_backend": "claude-code",
               "claude_quota_seven_day": 0.88, "claude_max_seats": 7}
    config.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(oc_backend, "CONFIG_PATH", config)
    settings = oc_backend.load_settings(environ={})
    assert settings["claude_backend"] == "claude"
    assert settings["claude_quota_seven_day"] == 0.88 and settings["claude_max_seats"] == 7
    override = oc_backend.load_settings(
        environ={oc_backend.BACKEND_ENV: "opencode", oc_backend.THRESHOLD_ENV["claude_max_seats"]: "11"})
    assert override["claude_backend"] == "opencode" and override["claude_max_seats"] == 11
    assert json.loads(config.read_text(encoding="utf-8")) == payload
    for relative in ("scripts/oc_backend.py", "scripts/published_source.py", "config/backup.json"):
        baseline = subprocess.check_output(["git", "show", f"{BASE}:{relative}"], cwd=REPO, timeout=20)
        assert (REPO / relative).read_bytes() == baseline, f"W4-A must leave {relative} byte-identical"


def test_existing_caller_modules_and_offline_ports_import_cleanly(tmp_path, monkeypatch):
    """Preservation: deferred imports and the real bookkeeping journal are valid at the base."""
    for name in (
            "oc_common", "oc_registry", "oc_quick", "oc_launch", "oc_preflight", "oc_optimizer",
            "conductor_bookkeeping", "oc_engage", "oc_seal", "oc_seal_status", "oc_running",
            "oc_sessions", "oc_allocator_statements", "oc_view", "oc_view_run", "oc_view_sources",
            "oc_view_story", "oc_steer", "oc_ask", "oc_seat", "oc_session", "oc_history",
            "history_trim", "oc_freeze_sweep", "oc_archive_cut", "oc_archive_schedule", "oc_census"):
        module = importlib.import_module(name)
        assert Path(module.__file__).resolve() == (REPO / "scripts" / f"{name}.py").resolve()
    monkeypatch.syspath_prepend(str(REPO / "transcription-pane"))
    for name in ("view_writer", "claude_launch", "pane_room"):
        module = importlib.import_module(name)
        assert Path(module.__file__).resolve() == (REPO / "transcription-pane" / f"{name}.py").resolve()
    import conductor_bookkeeping as bookkeeping
    with world(tmp_path, monkeypatch) as w:
        root = {"id": "program-root", "ap_id": P, "name": w.wf.names[P], "note": w.wf.notes[P]}
        plan = {"program": P, "kind": "handoff", "existing_report": None,
                "input": {"id": "w4a-constructor-proof", "session_number": 1},
                "context": {"root": root, "tree": {"root": root["id"], "nodes": [root]}}}
        journal = bookkeeping.OperationJournal(plan, directory=tmp_path / "journals")
        journal.initialize()
        assert journal.program == P and journal.data["effects"] == {}
        assert journal.journal_path.is_file()
        header = run(w.wf.call("node", "read", {"node_handle": P, "size_only": True}))
        assert f"{len(w.wf.notes[P].encode('utf-8'))} bytes" in header


def test_manager_pointer_absorbed_preserving_oc_backend(tmp_path, monkeypatch):
    """P4.2 / F12: primary authority comes only from Room, not the retained settings file."""
    import oc_common
    primary_manager_session = required(oc_common, "primary_manager_session")
    with world(tmp_path, monkeypatch) as w:
        w.session(ADMIN, program=None, kind="manager", title="Manager-Session-381-a")
        tenures.bind(w.store, w.roles, scope="", role="primary", to=ADMIN,
                     number=381, sub_ordinal="a", title="Manager-Session-381-a",
                     dock_ap="[ap:MGR381]", expect=0, source="backfill")
        config = tmp_path / "retained-settings.json"
        payload = {"manager_session": "999", "claude_backend": "claude-code", "claude_max_seats": 7}
        config.write_text(json.dumps(payload), encoding="utf-8")
        monkeypatch.setattr(oc_common, "CONFIG_PATH", config)
        w.install_room(monkeypatch)
        install_workflowy(w, monkeypatch)
        assert primary_manager_session(room=w.room) == "381-a"
        assert primary_manager_session() == "381-a"
        before = config.read_bytes()
        run(oc_common.verify_manager_session("001", oc_common.CONFIG_SOURCE, wf=w.wf))
        assert config.read_bytes() == before, "Stamp verification must not write the retired actor pointer"
        tenures.end(w.store, w.roles, scope="", role="primary", expect=381)
        assert primary_manager_session(room=w.room) is None
        assert config.read_bytes() == before
        real_read = w.store.read

        def unreadable(sql, *args, **kwargs):
            if "seats_tenures" in sql:
                raise OSError("The primary tenure cannot be read")
            return real_read(sql, *args, **kwargs)

        monkeypatch.setattr(w.store, "read", unreadable)
        assert primary_manager_session(room=w.room) is None


def test_oc_registry_register_activate_and_two_row_mirror(tmp_path, monkeypatch):
    """P4.3: the real manual registry command writes SQLite before its bounded human mirror."""
    import oc_registry
    render = required(oc_registry, "render_root_mirror")
    required(oc_registry, "sync_root_mirror")
    for name in ("read_registry", "live_registry", "registry_from_note", "close_part", "move_closed_rows",
                 "archive_parts", "history_rows", "merged_registry", "merge_rows",
                 "registry_in_inventory", "archive_record", "archive_rows"):
        assert not hasattr(oc_registry, name), f"The retired oc_registry.{name} remains reachable"
    with world(tmp_path, monkeypatch) as w:
        w.install_room(monkeypatch)
        install_workflowy(w, monkeypatch, oc_registry)
        frozen = "[ap:OLDARC]"
        w.wf.notes[frozen] = "Frozen pre-cutover history."
        w.wf.frozen.add(frozen)
        for number in range(1, 7):
            sid = f"ses_w4a_register_{number:04d}"
            w.session(sid)

            def sql_first():
                current = tenures.holder(w.store, w.roles, "conductor", scope=SCOPE)
                assert current and current.session == sid and current.number == number
                assert not w.store.db.in_transaction, "Workflowy runs after the SQLite commit"

            w.wf.before_write = sql_first
            result = run(oc_registry.register(w.wf, P, session_id=sid, authority=AUTH, briefs=BRIEFS,
                                               action="resume", human_present=False,
                                               model="openai/gpt-6.1-sol", variant="high"))
            assert result["number"] == number
            rows = raw_interface(w.wf.notes[P])["sessions"]
            assert [r["number"] for r in rows] == ([1] if number == 1 else [number - 1, number])
            assert len(rows) <= 2
            before = w.rows()
            run(oc_registry.activate(w.wf, P, number))
            assert w.rows() == before, "Acknowledging an already open tenure is not another bind"
        assert len(all_rows(w.room, P)) == 6 and frozen not in w.wf.reads
        assert w.wf.notes[frozen] == "Frozen pre-cutover history."
        typed = all_rows(w.room, P)
        assert len(render(typed)) == 2
        assert [r["number"] for r in render(typed)] == [5, 6]


def test_launch_binds_tenure_and_triggers_handover_close(tmp_path, monkeypatch, capsys):
    """P4.4: a real self-resume inherits metadata, binds, emits its notice and tears down afterward."""
    no_legacy(("scripts/oc_launch.py",))
    import oc_allocator_queue
    import oc_launch
    import oc_seal_ledger
    from engine.door import Door
    with world(tmp_path, monkeypatch) as w:
        w.session(O)
        w.bind(O, expect=0)
        w.wf.notes[P] = root_note()
        w.install_room(monkeypatch)
        install_workflowy(w, monkeypatch, oc_launch)
        monkeypatch.setenv("OPENCODE_SESSION_ID", O)
        monkeypatch.setenv("OC_PROGRAM", P)
        created, teardown = [], []
        sessions = [{"id": O, "title": f"{P}-001 · predecessor", "agent": "conductor",
                     "model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "high"},
                     "metadata": {"kind": "conductor", "program": P, "conductor_n": 1}}]
        successor = "ses_w4a_launched_successor"

        def create(**kwargs):
            row = {**kwargs, "id": successor}
            created.append(row)
            sessions.append(row)
            w.session(successor)
            return 200, row

        def request(method, path, *args, **kwargs):
            assert method == "GET"
            return 200, next(s for s in sessions if path.endswith("/" + s["id"]))

        def retire(door, sid, **kwargs):
            assert not door.store.db.in_transaction
            current = tenures.holder(w.store, w.roles, "conductor", scope=SCOPE)
            assert current.session == successor
            teardown.append(sid)
            return {"ok": True, "session_id": sid, "deleted_shells": [], "excluded_shells": [],
                    "remaining_shells": [], "interrupted": False, "error": None}

        async def queue_event(*args, **kwargs):
            return None

        monkeypatch.setattr(oc_launch, "oc_sessions", lambda: sessions)
        monkeypatch.setattr(oc_launch, "oc_status", lambda: (True, {O: "busy", successor: "idle"}))
        monkeypatch.setattr(oc_launch, "oc_create_session", create)
        monkeypatch.setattr(oc_launch, "oc_request", request)
        monkeypatch.setattr(oc_launch, "oc_prompt", lambda *a, **k: (200, {"id": "msg_w4a_ignition"}))
        monkeypatch.setattr(oc_launch, "confirm_prompt", lambda *a: ("delivered", "The exact ignition was admitted"))
        monkeypatch.setattr(oc_launch, "claude_records", lambda *a, **k: (None, {}, None))
        monkeypatch.setattr(oc_launch, "CONDUCTOR_CWD", str(tmp_path))
        monkeypatch.setattr(oc_seal_ledger, "read", lambda *a, **k: {})
        monkeypatch.setattr(oc_allocator_queue, "event", queue_event)
        monkeypatch.setattr(Door, "retire_session", retire)
        ask = w.mail.send(key="w4a-launch-open-ask", kind="ask", sender="manager", recipient=SCOPE,
                          body="An unresolved launch handover question.", authority="manager",
                          sender_actor="manager", sender_class="standing_role", author_kind="agent_steer",
                          when="now", program=P)
        args = SimpleNamespace(program=P, seeded=False, resume=False, self_resume=True, brief=[],
                               authority=None, model=None, variant=None, target=0.7, quick=False,
                               human_present=False, name=None, force=False, dry_run=False)
        receipt = {}
        code = run(oc_launch._run_launch(args, receipt))
        output = capsys.readouterr().out
        assert code == 0, (receipt, output)
        assert len(created) == 1 and created[0]["model"] == {
            "providerID": "openai", "id": "gpt-6.1-sol", "variant": "high"}
        current = tenures.holder(w.store, w.roles, "conductor", scope=SCOPE)
        assert (current.session, current.number, current.authority, list(current.briefs),
                current.model, current.variant) == (
            successor, 2, AUTH, BRIEFS, "openai/gpt-6.1-sol", "high")
        old = tenures.get(w.store, SCOPE, "conductor", 1)
        assert old.state == "ended" and old.ending == "handed_over" and teardown and set(teardown) == {O}
        notice = w.store.read("SELECT * FROM msg_messages WHERE key=?", (f"handover:{SCOPE}:2",))
        assert len(notice) == 1 and str(ask["id"]) in notice[0]["body"]
        assert w.room.closes(session=O)["items"][0]["mode"] == "handover"
        assert len(raw_interface(w.wf.notes[P])["sessions"]) <= 2
        assert w.room_reads, "The predecessor's metadata must come through Room.tenures"


def test_preflight_reads_room_tenures(tmp_path, monkeypatch, capsys):
    """P4.5: the actual preflight resolves SQLite Briefs and authority despite an empty root mirror."""
    no_legacy(("scripts/oc_preflight.py",))
    import oc_preflight
    with world(tmp_path, monkeypatch) as w:
        seed_history(w)
        w.install_room(monkeypatch)
        install_workflowy(w, monkeypatch, oc_preflight)
        resolved = []
        original_call = w.wf.call

        async def call(family, verb, params):
            if (family, verb) == ("system", "broker.status"):
                return json.dumps({"success": True, "endpoints": []})
            return await original_call(family, verb, params)

        async def resolve(client, handle):
            resolved.append(handle)
            return True, "A readable fixture handle"

        async def prior(*args, **kwargs):
            return None

        w.wf.call = call
        w.wf.notes.update({handle: "A fixture authority or Brief." for handle in [AUTH, *BRIEFS]})
        monkeypatch.setattr(oc_preflight, "oc_request", lambda method, path, **k: (
            (200, {"version": "test", "pid": 1}) if path == "/api/info" else
            (200, [{"name": "workflowy", "status": {"status": "connected"}}])))
        monkeypatch.setattr(oc_preflight, "oc_sessions", lambda: [])
        monkeypatch.setattr(oc_preflight, "oc_status", lambda: (True, {}))
        monkeypatch.setattr(oc_preflight, "resolve_handle", resolve)
        monkeypatch.setattr(oc_preflight, "prior_session", prior)
        args = SimpleNamespace(
            program=P, model="openai/gpt-6.1-sol", variant="high", tabs=[],
            no_workflowy=False, no_estates=True, estates=[], no_worker_clauses=True, worker_clauses=[],
            no_conductor_clauses=True, conductor_clauses=[], no_attachments=True, attachments=[],
            brief=[], authority=None)
        code = run(oc_preflight.run(args))
        output = capsys.readouterr().out
        assert set([AUTH, *BRIEFS]) <= set(resolved), output
        assert w.room_reads and code == 0, output


def test_bookkeeping_handoff_uses_cas_set_report_and_zero_archive_reads(tmp_path, monkeypatch):
    """P5.1: both report linking and close use the real CAS owner, including an injected race."""
    no_legacy(("scripts/conductor_bookkeeping.py",))
    import conductor_bookkeeping as bookkeeping
    with world(tmp_path, monkeypatch) as w:
        w.session(C)
        w.bind(C, expect=0)
        w.install_room(monkeypatch)
        install_workflowy(w, monkeypatch)
        runtime = bookkeeping.BookkeepingRuntime(w.wf, journal_directory=tmp_path / "journals")
        real_set_report = tenures.set_report
        seen, race = [], {"enabled": False}

        def set_report(*args, **kwargs):
            assert kwargs.get("expected_version") is not None, "Bookkeeping must pass its observed row version"
            seen.append(kwargs.copy())
            if race["enabled"]:
                race["enabled"] = False
                tenures.end(w.store, w.roles, scope=SCOPE, role="conductor", expect=2)
            return real_set_report(*args, **kwargs)

        monkeypatch.setattr(tenures, "set_report", set_report)

        def journal(number):
            root = {"id": "program-root", "ap_id": P, "name": w.wf.names[P], "note": w.wf.notes[P]}
            plan = {"program": P, "kind": "handoff", "existing_report": None,
                    "input": {"id": f"w4a-handoff-{number}", "session_number": number},
                    "context": {"root": root, "tree": {"root": root["id"], "nodes": [root]},
                                "registry": all_rows(w.room)}}
            value = bookkeeping.OperationJournal(plan, directory=tmp_path / "journals")
            value.initialize()
            return value

        first = journal(1)
        run(bookkeeping._link_handoff_report(first, runtime=runtime, report=REPORT))
        linked = tenures.get(w.store, SCOPE, "conductor", 1)
        assert (linked.report_ap, linked.version) == (REPORT, 2) and seen
        run(runtime.close_handoff_row(P, 1, REPORT, journal=first))
        ended = tenures.get(w.store, SCOPE, "conductor", 1)
        assert ended.state == "ended" and ended.report_ap == REPORT
        assert len(raw_interface(w.wf.notes[P])["sessions"]) <= 2
        w.session(O)
        w.bind(O, expect=0)
        race["enabled"] = True
        with pytest.raises(tenures.TenureConflict):
            run(bookkeeping._link_handoff_report(journal(2), runtime=runtime, report="[ap:RACE02]"))
        raced = tenures.get(w.store, SCOPE, "conductor", 2)
        assert raced.state == "ended" and raced.version == 2 and raced.report_ap is None


def test_sessions_report_of_n_and_allocator_statements_model_from_room(tmp_path, monkeypatch):
    """P5.2: old report pointers and execution metadata survive beyond a page of history."""
    no_legacy(("scripts/oc_sessions.py", "scripts/oc_allocator_statements.py"))
    import oc_allocator_statements
    import oc_common
    import oc_seal_ledger
    import oc_sessions
    with world(tmp_path, monkeypatch) as w:
        seed_history(w, total=24)
        w.install_room(monkeypatch)
        install_workflowy(w, monkeypatch, oc_sessions)
        monkeypatch.setattr(oc_seal_ledger, "read", lambda *a, **k: {})
        monkeypatch.setattr(oc_allocator_statements, "company_facing", lambda program: False)
        result = run(oc_sessions.programs_from_meta([], [P], meta=w.meta))
        program = next(item for item in result[0] if item.handle == P)
        assert program.report_of_n[1] == REPORT
        answer = run(oc_allocator_statements._program(w.wf, P, running={"sessions": []}))
        assert answer["conductor_model"] == "openai/gpt-6.1-sol#high"
        assert any(r["role"] == "Conductor" for r in answer["cast"])
        assert w.room_reads
        tree = ast.parse((REPO / "scripts" / "oc_allocator_statements.py").read_text(encoding="utf-8"))
        assert not any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                       and n.func.id == "extract_yaml_block" and any(k.arg == "history" for k in n.keywords)
                       for n in ast.walk(tree))


def test_engage_seal_seal_status_running_on_room_tenures(tmp_path, monkeypatch):
    """P5.3: all four production readers work without an archive; seal ends SQLite first."""
    no_legacy(("scripts/oc_engage.py", "scripts/oc_seal.py", "scripts/oc_seal_status.py",
               "scripts/oc_running.py"))
    import oc_engage
    import oc_running
    import oc_seal
    import oc_seal_status
    import oc_view
    with world(tmp_path, monkeypatch) as w:
        seed_history(w)
        w.install_room(monkeypatch)
        install_workflowy(w, monkeypatch, oc_view)

        async def read_root(client, handle):
            return {"id": "program-root", "name": f"{P} PROGRAM · Acceptance",
                    "note": w.wf.notes[P], "archived": False}

        async def card(*args, **kwargs):
            return {"parts": {}, "source": "A private card"}

        monkeypatch.setattr(oc_seal_status, "read_root", read_root)
        monkeypatch.setattr(oc_engage, "read_card", card)
        look = run(oc_engage.read_program(w.wf, P))
        assert look["error"] is None and len(look["rows"]) == 6 and not look.get("rows_error")
        parsed = oc_seal_status.parse_root(w.wf.notes[P])
        assert parsed["program"] is True and parsed["pointer"] is None
        facts, notes = run(oc_running.read_running_roots([P]))
        assert P in facts and facts[P]["validated"], (facts, notes)
        assert O in facts[P]["registry"]
        reply = oc_seal.Reply("seal", P[4:-1], "test", True, out=io.StringIO())
        reply.data.update(root_archived=False, seal="[ap:SEAL01]")
        run(oc_seal.archive_registry(w.wf, SimpleNamespace(dry_run=False), reply, P[4:-1]))
        assert tenures.holder(w.store, w.roles, "conductor", scope=SCOPE) is None
        last = tenures.get(w.store, SCOPE, "conductor", 6)
        assert last.state == "ended" and last.ending == "sealed"
        assert len(raw_interface(w.wf.notes[P])["sessions"]) <= 2
        assert w.room_reads
