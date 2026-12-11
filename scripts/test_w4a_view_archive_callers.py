"""Immutable W4-A acceptance, P6 and P7: View, App, actor stamps and archiving callers."""
from __future__ import annotations

import ast
import importlib
import inspect
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from engine.meta import rules
from engine.room import Room
from engine.seats import tenures
from engine.store import Store, StoreError
from test_w4a_launch_bookkeeping_callers import install_workflowy, seed_history
from test_w4a_seats_tenures_schema import (
    ADMIN, AUTH, BRIEFS, C, NOW, O, P, REPO, REPORT, SCOPE,
    all_rows, no_legacy, raw_interface, required, root_note, run, world,
)


VIEW_FILES = ("scripts/oc_view.py", "scripts/oc_view_run.py", "scripts/oc_view_sources.py",
              "scripts/oc_view_story.py")
POINTER_FILES = (
    "scripts/oc_steer.py", "scripts/oc_ask.py", "scripts/oc_seat.py", "scripts/oc_session.py",
    "scripts/oc_archive_schedule.py", "scripts/oc_census.py", "scripts/oc_launch.py",
    "scripts/oc_quick.py", "scripts/oc_seal.py", "scripts/oc_view_run.py",
    "transcription-pane/claude_launch.py",
)


def pane_module(name, monkeypatch):
    monkeypatch.syspath_prepend(str(REPO / "transcription-pane"))
    module = importlib.import_module(name)
    assert Path(module.__file__).resolve() == (REPO / "transcription-pane" / f"{name}.py").resolve()
    return module


def manager_sources_are_retired(paths=POINTER_FILES):
    """Check actual config data flow without banning typed native manager_session labels."""
    found = []
    for relative in paths:
        tree = ast.parse((REPO / relative).read_text(encoding="utf-8"))
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else (
                node.func.attr if isinstance(node.func, ast.Attribute) else "")
            if name not in ("load_config", "save_config"):
                continue
            owner = node
            while owner in parents and not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                owner = parents[owner]
            if any(isinstance(n, ast.Constant) and n.value == "manager_session" for n in ast.walk(owner)):
                found.append(f"{relative}:{node.lineno} config-backed Manager actor")
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "get" and node.args
                    and isinstance(node.args[0], ast.Constant) and node.args[0].value == "manager_session"
                    and any(word in ast.unparse(node.func.value).lower() for word in ("config", "json.loads"))):
                found.append(f"{relative}:{node.lineno} direct JSON Manager actor")
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        names |= {alias.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for alias in n.names}
        holder = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "holder"
                     and n.args and isinstance(n.args[0], ast.Constant) and n.args[0].value == "primary"
                     for n in ast.walk(tree))
        if "primary_manager_session" not in names and not holder:
            found.append(f"{relative} does not consume Room's primary holder")
    assert not found, "W4-A Manager pointer callers remain:\n" + "\n".join(found)


def no_registry_imports(paths):
    for relative in paths:
        tree = ast.parse((REPO / relative).read_text(encoding="utf-8"))
        assert not any(
            isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "oc_registry"
            or isinstance(node, ast.Import) and any(
                alias.name.split(".")[0] == "oc_registry" for alias in node.names)
            for node in ast.walk(tree)), f"{relative} must not import the retired registry authority"


def test_view_and_view_story_zero_sessions_archive_reads(tmp_path, monkeypatch):
    """P6.1: historical Briefs, reports and View's purpose probe all use complete Room history."""
    no_legacy(VIEW_FILES)
    no_registry_imports(("scripts/oc_view_story.py", "scripts/oc_view_sources.py"))
    import oc_common
    import oc_view
    import oc_view_run
    import oc_view_sources
    import oc_view_story
    from oc_archive_inventory import HandleIndex
    from test_oc_view_story import FakeWF, node
    assert not hasattr(oc_view, "cached_registry")
    with world(tmp_path, monkeypatch) as w:
        seed_history(w, total=24)
        tenures.set_report(w.store, SCOPE, "conductor", 24, "[ap:RP0024]", expected_version=1)
        tenures.end(w.store, w.roles, scope=SCOPE, role="conductor", expect=24)
        w.install_room(monkeypatch)
        install_workflowy(w, monkeypatch, oc_view)

        async def cached(client, handle):
            return await w.wf.read_note(handle)

        monkeypatch.setattr(oc_common, "cached_note", cached)
        records, notes = run(oc_view.read_program_records([P]))
        assert BRIEFS[0] in records[P] and BRIEFS[1] in records[P], (records, notes)
        assert "[ap:SKY001]" in records[P]
        rows = [
            node(1, P[4:-1], "Program · W4-A", w.wf.notes[P], parent=None),
            node(2, "SKY001", "SkyView", "Recover current ownership from one schema."),
            node(3, "BRIEF1", "First Brief", "The first assignment."),
            node(4, "BRIEF2", "Second Brief", "The current assignment."),
            node(5, "TE5SN4", "First report", "HISTORICAL REPORT BODY\n",
                 tags=["prog-report--expand"], modified=NOW - 10),
            node(6, "RP0024", "Latest report", "LATEST REPORT BODY\n",
                 tags=["prog-report--expand"], modified=NOW - 1),
            node(7, "OLDARC", "Frozen historical registry",
                 "conductor_sessions_archive:\n  schema_version: 1\n  sessions: []\n", tags=["frozen"]),
        ]
        wf = FakeWF(rows)
        gathered = run(oc_view_story.gather_program(
            P, wf=wf, sessions=[], current={"text": "", "messages": [], "errors": []}))
        assert [r["number"] for r in gathered["registry"]] == list(range(1, 25))
        assert gathered["watermark"]["conductor"] == 24
        assert gathered["watermark"]["report"] == "[ap:RP0024]"
        assert "HISTORICAL REPORT BODY" in gathered["text"] and "LATEST REPORT BODY" in gathered["text"]
        assert all(row["entry_action"] == "resume" and row["human_present"] is False
                   for row in gathered["registry"])
        assert "conductor_sessions_archive:" not in gathered["text"]
        assert not any(call[1] == "read" and call[2].get("node_handle") == "[ap:OLDARC]" for call in wf.calls)
        previous = {"purposeSources": [
            {"id": h, "handle": h, "class": "brief"} for h in BRIEFS
        ] + [{"id": "[ap:SKY001]", "handle": "[ap:SKY001]", "class": "skyview"}]}
        probe = run(oc_view_run._purpose_probe(
            w.wf, {"target": P, "row": {"card": {}}}, previous,
            {"purposeChanged": None, "purposeChangedSources": [], "purposeUncertainSources": []}))
        assert probe is False, "The empty root mirror must not erase the latest SQLite Briefs"
        stage = "[ap:STAGE1]"
        interface = raw_interface(w.wf.notes[P])
        interface["seed"]["stage_configuration"] = {"handle": stage}
        note = "```yaml\n" + yaml.safe_dump({"program_interface": interface}) + "```\n"
        w.wf.notes[stage] = "```yaml\nstage_configuration:\n  estates: []\n```\n"
        packet = {"program": rows[0]["id"], "items": [{"class": "program", "text": note}]}
        parsed, handle = run(oc_view_sources._stage_source(packet, w.wf, HandleIndex(rows), []))
        assert handle == stage
        assert w.room_reads and any(options.get("cursor") for _, options in w.room_reads), (
            "Complete historical callers must drain Room's continuation, not truncate at 20")


def test_view_writer_reads_room_tenures(tmp_path, monkeypatch):
    """P6.2: the real App writer resolver drains Room and has no raw-YAML fallback."""
    no_legacy(("transcription-pane/view_writer.py",))
    writer = pane_module("view_writer", monkeypatch)
    with world(tmp_path, monkeypatch) as w:
        seed_history(w, total=24)
        w.install_room(monkeypatch)
        created = {row["session"]: row["number"] for row in all_rows(w.room)}
        leaf = "[ap:LEAF01]"

        class Client:
            def call(self, family, verb, params):
                if verb == "ancestors":
                    return (
                        f"# Root\n`00000001-1111-4111-8111-111111111111`\n\n"
                        f"## {P} Program #prog-root\n`00000002-1111-4111-8111-111111111111`\n\n"
                        f"### {leaf} Report\n`00000003-1111-4111-8111-111111111111`")
                if verb == "point.read":
                    return f"created {NOW} · modified {NOW} · 00000003"
                raise AssertionError("The writer must not read the root registry as a fallback")

        class Sources:
            warnings = []

            def __init__(self):
                self.visited = []

            def seats(self, node):
                return []

            def candidate(self, backend, sid):
                self.visited.append(sid)
                return {"id": sid, "backend": backend, "created": created[sid], "title": sid}

            def writing(self, candidate, node):
                return []

            def turn(self, candidate, write):
                return {"readOnly": True, "session": {"descriptor": {"identity": candidate["id"]}},
                        "seq": 0}, "A private native conversation"

            def managers(self, name):
                return []

        sources = Sources()
        result = writer.resolve_writer(leaf, Client(), sources=sources)
        assert result["found"] and result["via"] == "program"
        assert result["chosen"]["id"] == O and result["turn"]["readOnly"] is True
        assert set(sources.visited) == set(created), "The writer must see historical tenures beyond the first page"
        assert w.room_reads

        def unreadable(cls, *args, **kwargs):
            raise StoreError("The fixture Room store is unavailable")

        monkeypatch.setattr(Store, "reader", classmethod(unreadable))
        result = writer.resolve_writer(leaf, Client(), sources=Sources())
        assert result["found"] is False, "Unavailable Room must not activate a root-YAML authority fallback"


def test_view_story_registry_fixture_skip_only_preserved():
    """P6.3 preservation: the old archive marker remains a pure skip classifier."""
    import oc_view_story
    classify = oc_view_story._registry_fixture
    assert classify({"note": "conductor_sessions_archive:\n  schema_version: 1\n"}) is True
    assert classify({"note": "\n  conductor_sessions_archive:\n  sessions: []"}) is True
    assert classify({"note": "A normal report mentioning conductor_sessions_archive: in prose."}) is False
    assert classify({"note": None}) is False
    tree = ast.parse(inspect.getsource(classify))
    assert not any(isinstance(n, (ast.Await, ast.Import, ast.ImportFrom)) for n in ast.walk(tree))
    # The pre-cutover body uses an imported constant; W4-A removes that import,
    # not the classifier's behavior. No migration assertion belongs in this
    # preservation check, so it passes on the pinned base as required.


def test_claude_launch_reads_primary_holder(tmp_path, monkeypatch):
    """P6.4: the next Manager ordinal ignores stale JSON and preserves typed native stamps."""
    manager_sources_are_retired(("transcription-pane/claude_launch.py",))
    launch = pane_module("claude_launch", monkeypatch)
    with world(tmp_path, monkeypatch) as w:
        w.session(ADMIN, program=None, kind="manager", title="Manager-Session-381")
        tenures.bind(w.store, w.roles, scope="", role="primary", to=ADMIN,
                     number=381, title="Manager-Session-381", expect=0, dock_ap="[ap:MGR381]")
        w.install_room(monkeypatch)
        path = tmp_path / "stale-manager-config.json"
        path.write_text(json.dumps({"manager_session": "999"}), encoding="utf-8")
        before = path.read_bytes()
        assert launch.next_session_number(config_path=path) == 382
        assert launch.next_session_name(config_path=path) == "Manager-Session-382"
        assert launch.next_session_number(config_path=path, stamped=["390", "not a stamp"]) == 391
        assert launch.next_session_name(names=["Manager-Session-999"], labels=["Manager-Session-999"],
                                        config_path=path) == "Manager-Session-382"
        assert path.read_bytes() == before


def test_steer_history_and_trim_zero_registry_reads(tmp_path, monkeypatch):
    """P7.1: explicit Conductor stamps and both historical seal readers use their new owners."""
    no_legacy(("scripts/oc_steer.py", "scripts/oc_history.py", "scripts/history_trim.py"))
    no_registry_imports(("scripts/oc_history.py", "scripts/history_trim.py"))
    import history_trim
    import oc_history
    import oc_seal_ledger
    import oc_steer
    with world(tmp_path, monkeypatch) as w:
        seed_history(w)
        w.install_room(monkeypatch)
        install_workflowy(w, monkeypatch, oc_steer)
        # W2-B deliberately deletes resolve_conductor. On an early W4-A private
        # candidate its remaining explicit-target leg is exercised directly; on
        # the later base the surviving typed Conductor fact is Room's answer.
        # Do not require the retired queue resolver to be recreated for this test.
        legacy_resolver = getattr(oc_steer, "resolve_conductor", None)
        if legacy_resolver is not None:
            explicit = run(legacy_resolver(P, O, [{"id": O, "title": "An explicit Conductor"}]))
            assert explicit[0]["_program_conductor"] is True
        assert w.room.session(O, index_only=True)["data"]["is_conductor"] is True
        value = raw_interface(w.wf.notes[P])
        value.update(seal="[ap:SEAL01]", state="sealed")
        w.wf.notes[P] = "```yaml\n" + yaml.safe_dump({"program_interface": value}) + "```\n"
        w.wf.notes["[ap:SEAL01]"] = "```yaml\nprogram_seal:\n  state: sealed\n```\n"
        appended = []
        monkeypatch.setattr(oc_seal_ledger, "latest", lambda: {})
        monkeypatch.setattr(oc_seal_ledger, "append", lambda *args, **kw: appended.append(args))
        con = oc_history.open_archive(tmp_path / "history-acceptance.db")
        try:
            report = oc_history.backfill_seals(
                con, programs={P[4:-1]: NOW * 1000}, workflowy_factory=lambda: w.wf)
            assert report["failures"] == [] and report["sealed"] == 1, report
            assert appended and appended[0][0] == P[4:-1] and appended[0][2] == "[ap:SEAL01]"
        finally:
            con.close()
        facts = history_trim._trim_program_notes(
            [P[4:-1]], {P[4:-1]: {"seal": None}}, lambda: w.wf)
        assert facts[P[4:-1]]["sealed"] is True and facts[P[4:-1]]["root_error"] is None
        # The second trim path reads only the root's state/seal pointers.
        w.wf.notes["[ap:SEAL01]"] = "```yaml\nprogram_seal:\n  state: reopened\n```\n"
        w.wf.notes[P] += "\n```yaml\nquick_state:\n  state: done\n```\n"
        trim = history_trim._program_trim_state({P[4:-1]: [(O, None)]}, lambda: w.wf)
        assert trim[P[4:-1]]["error"] is None, trim


def test_cli_manager_session_callers_use_primary_holder(tmp_path, monkeypatch, capsys):
    """P7.2: all actor-pointer call sites are retired, with real narrow CLI entry points."""
    manager_sources_are_retired()
    import oc_ask
    import oc_census
    import oc_common
    import oc_seat
    import oc_steer
    with world(tmp_path, monkeypatch) as w:
        w.session(ADMIN, program=None, kind="manager", title="Manager-Session-381")
        tenures.bind(w.store, w.roles, scope="", role="primary", to=ADMIN,
                     number=381, title="Manager-Session-381", expect=0)
        w.install_room(monkeypatch)
        path = tmp_path / "retained-config.json"
        path.write_text(json.dumps({"manager_session": "999", "claude_max_seats": 7}), encoding="utf-8")
        monkeypatch.setattr(oc_common, "CONFIG_PATH", path)
        before = path.read_bytes()
        assert oc_seat.manager_session() == "381"
        assert oc_census._workflowy_primary() == "381"
        assert "Manager-Session-381" in oc_ask.compose("An acceptance question.", who=None)
        assert "Manager-Session-999" not in oc_ask.compose("An acceptance question.", who=None)
        stamp, source = oc_steer.manager_session_and_source(SimpleNamespace(session=None, remember=False))
        assert stamp == "381"
        explicit, source = oc_steer.manager_session_and_source(SimpleNamespace(session="012-b", remember=False))
        assert explicit == "012-b", "Explicit actor stamps remain supported"
        try:
            oc_steer.manager_session_and_source(SimpleNamespace(session="012", remember=True))
        except SystemExit as error:
            assert any(word in str(error).lower() for word in ("absorbed", "primary", "room", "remember"))
        assert path.read_bytes() == before, "--remember must not restore the retired config writer"


def test_freeze_sweep_and_archive_cut_read_room_tenures_without_read_registry(tmp_path, monkeypatch):
    """P7.3: promoted callers pass complete Room history to the unchanged native freeze reader."""
    no_legacy(("scripts/oc_freeze_sweep.py", "scripts/oc_archive_cut.py"))
    no_registry_imports(("scripts/oc_freeze_sweep.py", "scripts/oc_archive_cut.py"))
    import oc_archive_cut
    import oc_freeze
    import oc_freeze_sweep
    from test_oc_view_story import node, scry
    with world(tmp_path, monkeypatch) as w:
        seed_history(w, total=24)
        w.install_room(monkeypatch)
        root = node(1, P[4:-1], "Program #prog-root", w.wf.notes[P], parent=None)
        rows = [root]
        observed = []
        settings = oc_freeze.window_settings()

        async def program_facts(*args, **kwargs):
            return {"readable": True, "problems": [], "work": None, "roots": [], "pins": [],
                    "settings": settings}

        def live(program, registry):
            observed.append((program, list(registry)))
            return []

        async def sockets(*args, **kwargs):
            return {}

        async def source(client, program, **kwargs):
            return scry(rows), None, None

        original_call = w.wf.call

        async def call(family, verb, params):
            if verb == "ancestors":
                return json.dumps({"rows": [
                    {"id": "parent-id", "name": "Parent"},
                    {"id": root["id"], "parent_id": "parent-id", "name": root["name"]}]})
            return await original_call(family, verb, params)

        w.wf.call = call
        monkeypatch.setattr(oc_freeze, "program_facts", program_facts)
        monkeypatch.setattr(oc_freeze, "live_sessions", live)
        monkeypatch.setattr(oc_freeze, "live_sockets", sockets)
        monkeypatch.setattr(oc_archive_cut, "scry_source", source)
        swept = run(oc_freeze_sweep.sweep(w.wf, P, inventory=(root, rows), apply=False, now=NOW))
        assert swept["apply"] is False and not swept["applied"]
        cut_root, parent, cut_rows, interface = run(oc_archive_cut.read_program(w.wf, P))
        facts = run(oc_archive_cut.read_facts(w.wf, P, cut_root, cut_rows, interface))
        assert facts["unavailable"] is None
        assert len(observed) == 2 and all(program == P for program, _ in observed)
        for program, registry in observed:
            assert {r["number"] for r in registry} == set(range(1, 25))
            assert {rules.row_session_id(r) or r.get("session") for r in registry} >= {C, O}
        assert w.room_reads and not w.wf.writes
