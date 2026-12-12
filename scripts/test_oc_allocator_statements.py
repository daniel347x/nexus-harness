"""Allocator statements: the typed engine is the authority, the corrections are version-CAS writes, nothing else.

Every test runs offline against this test's own `engine.sqlite3` (conftest's `OC_ENGINE_DIR`); a program root's
own notes still come from a fake Workflowy, because its cast, demand and registry history live there.
"""
import asyncio
import copy
import inspect
import json
from pathlib import Path

import pytest

import oc_allocator_statements as statements
from oc_common import extract_yaml_block, quick_policy


class FakeWorkflowy:
    def __init__(self, notes, children=None):
        self.notes = dict(notes)
        _CURRENT["notes"] = self.notes
        self.child_rows = children or {}
        self.calls = []
        self.fail_on = None

    async def read_note(self, handle):
        if handle == self.fail_on:
            raise RuntimeError("Workflowy is unreachable")
        return f"Title {handle}", self.notes[handle]

    async def children(self, handle):
        return self.child_rows.get(handle, [])

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        assert family == "node"
        handle = params["node_handle"]
        if verb == "append_note":
            self.notes[handle] += params["separator"] + params["text"]
        elif "note" in params:
            self.notes[handle] = params["note"]
        else:
            assert verb == "edit"
            assert self.notes[handle].count(params["note_search"]) == 1
            self.notes[handle] = self.notes[handle].replace(params["note_search"], params["note_replace"], 1)
        return json.dumps({"success": True, "edits_applied": 1})


class Mirror(FakeWorkflowy):
    """A Workflowy client that only witnesses the one-way mirror pushes."""

    def __init__(self):
        super().__init__({})
        self.pages = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def edit_note(self, handle, *args, **kwargs):
        self.calls.append(("mirror", "edit_note", {"node_handle": handle}))
        self.pages.append((handle, kwargs.get("note", args[-1] if args else "")))
        return {"success": True}


_CURRENT = {}


@pytest.fixture(autouse=True)
def _room_policy(monkeypatch):
    """W1-F3: _program reads Room.policy; serve it from this fake Workflowy's notes."""
    import oc_common
    from engine.room import Room

    def policy(self, handle, **kw):
        note = _CURRENT.get("notes", {}).get(handle, "")
        block = oc_common.extract_yaml_block(note, "policy") or {}
        pol = block.get("policy") if isinstance(block.get("policy"), dict) else {}
        iface = oc_common.extract_yaml_block(note, "program_interface") or {}
        seed = ((iface.get("program_interface") or {}).get("seed") or {}) if isinstance(iface, dict) else {}
        pointer = seed.get("stage_configuration") if isinstance(seed, dict) else None
        stage_handle = pointer.get("handle") if isinstance(pointer, dict) else pointer
        notes = _CURRENT.get("notes", {})
        if not stage_handle and pol.get("profile") != "quick":
            stage_handle = "stage" if "stage" in notes else None   # the fixture's one declared StageConfiguration
        stage_note = notes.get(stage_handle, "") if stage_handle else ""
        stage_block = oc_common.extract_yaml_block(stage_note, "stage_configuration") or {}
        stage = stage_block.get("stage_configuration") if isinstance(stage_block.get("stage_configuration"), dict) else {}
        merged = {**stage, **pol}
        kind = "quick" if merged.get("profile") == "quick" else "full"
        return {"ok": True, "data": {"kind": kind, "policy": merged, "stage_config_handle": stage_handle}}

    class FakeRoom:
        class _Store:
            def close(self):
                pass
        store = _Store()

        def __init__(self):
            self._typed = None

        def policy(self, handle, **kw):
            return policy(self, handle, **kw)

        def program_sensitivity(self, *handles, **kwargs):
            """These statement fixtures describe known standard programs, not company-restricted programs."""
            return {"ok": True, "error": None, "data": {"company_facing": False}}

        def _reader(self):
            """The typed reads go to this test's own engine store; only `policy` is served from the notes."""
            if self._typed is None:
                from engine.room import Room as RealRoom
                from engine.store import Store
                self._typed = RealRoom.over(Store.reader())
            return self._typed

        def allocator_queue(self, **kwargs):
            return self._reader().allocator_queue(**kwargs)

        def allocator_holds(self, **kwargs):
            return self._reader().allocator_holds(**kwargs)

        def allocator_ladders(self, **kwargs):
            return self._reader().allocator_ladders(**kwargs)

        def allocator_loop_state(self):
            return self._reader().allocator_loop_state()
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: FakeRoom()))


def run(awaitable):
    return asyncio.run(awaitable)


@pytest.fixture(autouse=True)
def _tenure_history(monkeypatch):
    """W4-A: program tenures come from seats_tenures via Room; these cases supply the history they need here."""
    supplied: dict[str, list[dict]] = {}
    monkeypatch.setattr(statements, "_room_tenures", lambda program: list(supplied.get(program, [])))
    return supplied


def finish(value):
    return asyncio.run(value) if inspect.isawaitable(value) else value


def rows(table, where="", args=()):
    from engine.store import Store
    store = Store.open()
    try:
        return [dict(row) for row in store.read(f"SELECT * FROM {table} {where}", args)]
    finally:
        store.close()


def seed_queue(*programs, **extra):
    """One committed typed queue row per program."""
    from engine.alloc import Allocator
    from engine.store import Store
    store = Store.open()
    try:
        writer = Allocator(store)
        for program in programs:
            writer.create_queue_entry(row={"queue_key": program, "program": program, "words": program,
                                           "class": "important", "care": "flexible", "source": "dan",
                                           **extra.get(program, {})}, updated_by="fixture")
    finally:
        store.close()


def seed_ladder(name, tiers, *, roles=(), scope_kind="global", scope_key="*"):
    """One committed typed ladder with its ordered rungs."""
    from engine.alloc import Allocator
    from engine.store import Store
    ladder_id = f"{scope_kind}:{scope_key}:{name}"
    rungs = [{"ladder_id": ladder_id, "tier": tier, "ordinal": ordinal, "agent": seat}
             for tier, seats in tiers.items() for ordinal, seat in enumerate(seats)]
    store = Store.open()
    try:
        Allocator(store).create_ladder(row={"ladder_id": ladder_id, "scope_kind": scope_kind,
                                           "scope_key": scope_key, "ladder_name": name,
                                           "roles_json": list(roles), "enabled": 1, "no_chinese": 0,
                                           "source": "dan", "updated_by": "fixture"}, rungs=rungs)
    finally:
        store.close()
    return ladder_id


def fixture_read():
    wf = FakeWorkflowy({
        "ladders": "Keep this opening.\n```yaml\nseat_ladders: {work: {preferred: [sol]}}\nroles: {implementer: work}\n```\nTail.",
        "queue": '```yaml\nallocator_queue:\n  - {program: "[ap:PROG01]", words: full program}\n'
                 '  - {program: "[ap:QUICK1]", words: quick program}\n```\n',
        "[ap:PROG01]": "```yaml\npolicy: {class: important, care: flexible}\n```\n",
        "[ap:QUICK1]": "```yaml\npolicy: {profile: quick, worker: sol, row: Q1, maps: [map], "
                    "conductor_model: anthropic/claude-test#max}\nquick_state: {state: running}\n```\n",
        "stage": "```yaml\nstage_configuration:\n  cast:\n    - {role: implementer, agent: sol}\n```\n",
    }, {"[ap:PROG01]": [{"uuid": "stage", "name": "⚙️ StageConfiguration · rev 2"}]})
    _CURRENT["notes"] = wf.notes
    return wf


def test_read_composes_the_typed_queue_and_only_writes_an_explicit_out(tmp_path):
    seed_queue("[ap:PROG01]", "[ap:QUICK1]")
    wf = fixture_read()
    out = tmp_path / "out.json"
    result = run(statements.read(wf, {"ladders": "ladders", "queue": "queue"}, now=1234, out=out))
    assert result["schema"] == "allocator-statements/1" and result["read_at"] == 1234
    assert [entry["program"] for entry in result["queue"]["entries"]] == ["[ap:PROG01]", "[ap:QUICK1]"]
    assert result["ladders"]["block"]["seat_ladders"] == {}     # this fixture's engine holds no global ladder
    assert result["programs"]["[ap:PROG01]"]["cast"] == [{"role": "implementer", "agent": "sol"}]
    assert result["programs"]["[ap:QUICK1]"]["cast"][0] == {"role": "quick worker", "agent": "sol"}
    assert result["programs"]["[ap:QUICK1]"]["conductor_model"] == "anthropic/claude-test#max"
    assert json.loads(out.read_text()) == result
    assert not (tmp_path / "statements.json").exists()          # the side file is gone for good
    assert not wf.calls


def test_read_raises_before_writing_anything_when_a_program_note_fails(tmp_path):
    seed_queue("[ap:PROG01]", "[ap:QUICK1]")
    wf = fixture_read()
    wf.fail_on = "[ap:QUICK1]"
    out = tmp_path / "out.json"
    with pytest.raises(RuntimeError, match="unreachable"):
        run(statements.read(wf, {}, now=4567, out=out))
    assert not out.exists() and not (tmp_path / "statements.json").exists()


def test_the_ladder_block_is_the_typed_global_generation():
    seed_ladder("implementers", {"preferred": ["sol", "glm"], "acceptable": ["grok"]}, roles=["implementer"])
    seed_ladder("judges", {"preferred": ["opus"]}, roles=["adjudicator"])
    seed_ladder("program-only", {"preferred": ["opus"]}, scope_kind="program", scope_key="[ap:PROG01]")
    result = run(statements.read(fixture_read(), {}, now=1234))
    block = result["ladders"]["block"]
    assert block["seat_ladders"] == {"implementers": {"preferred": ["sol", "glm"], "acceptable": ["grok"],
                                                      "last_resort": []},
                                     "judges": {"preferred": ["opus"], "acceptable": [], "last_resort": []}}
    assert block["roles"] == {"implementer": "implementers", "adjudicator": "judges"}
    assert block["rules"] == {"cash_routes": []}


def test_declared_stage_configuration_is_read_without_title_discovery():
    seed_queue("[ap:PROG01]")
    wf = fixture_read()
    wf.notes["[ap:PROG01]"] += "```yaml\nprogram_interface:\n  seed:\n    stage_configuration: {handle: stage}\n```\n"

    async def no_discovery(handle):
        pytest.fail("A declared StageConfiguration handle must be read directly.")
    wf.children = no_discovery
    result = run(statements.read(wf, {}, now=1234))
    assert result["programs"]["[ap:PROG01]"]["cast"] == [{"role": "implementer", "agent": "sol"}]


CONDUCTOR_CASES = json.loads(
    (Path(__file__).parent / "fixtures/allocator/compile/conductor-envelope.json").read_text(encoding="utf-8")
)["cases"]


@pytest.mark.parametrize("case", CONDUCTOR_CASES, ids=lambda case: case["name"])
def test_running_conductor_envelope_reaches_compiler_and_cockpit(case, agents):
    import oc_allocator_compile as compile
    import oc_allocator_cockpit as cockpit

    # A wrapper with a different model and level must not supply a missing cast.
    (agents / "conductor.md").write_text("---\nmodel: anthropic/claude-test#high\n---\n")
    root = "[ap:PROG01]"
    running = {"sessions": [{"program": root, "role": "conductor", "agent": "conductor", **case["session"]}]}
    original = copy.deepcopy(running)
    wf = FakeWorkflowy({root: ""})
    data = run(statements._program(wf, root, running))
    assert data["conductor_model"] == case["expected_model"]
    assert data["cast"] == [{"role": "Conductor", "model": case["expected_model"]}]
    assert data["running_sessions"] == original["sessions"]
    assert running == original and not wf.calls

    compiled = compile.compile_programs({
        "ladders": {"block": {
            "seat_ladders": {"conductor": {"preferred": ["conductor"]}},
            "roles": {"Conductor": "conductor"},
        }},
        "queue": {"entries": [{"program": root}]}, "programs": {root: data},
    }, {}, str(agents))["programs"][0]
    cast = compiled["cast"]
    assert len(cast) == 1 and cast[0].get("seat") == case["expected_seat"]
    selected = {"seats": {"conductor": {"agent": "conductor", "seat": "claude-opus-5-5@xhigh"}}}
    display = cockpit._seats(selected, compiled)
    if case["expected_seat"] is None:
        assert "seat" not in cast[0] and not cast[0].get("routes")
        assert display.startswith("no proven seat changes (cast comparison unavailable;")
        assert "some cast identities are unreadable" in display and "--all" in display
    elif case["expected_seat"] == "claude-opus-5-5@xhigh":
        assert cast[0]["routes"] == [{"agent": None, "pool": "claude"}]
        assert display == "as written"
    else:
        assert display == "conductor: claude-opus-5-5@xhigh"


@pytest.mark.parametrize("source", ["policy", "seats tenures"])
def test_declared_conductor_model_still_precedes_running_fallback(source, _tenure_history):
    note = "```yaml\npolicy: {conductor_model: anthropic/declared-model#max}\n```\n"
    if source == "seats tenures":
        _tenure_history["p"] = [{"session": "ses_p", "model": "anthropic/interface-model", "variant": "high"}]
    running = {"sessions": [{"program": "p", "role": "conductor", "model": {
        "providerID": "anthropic", "id": "claude-opus-5-5", "variant": "xhigh",
    }}]}
    result = run(statements._program(FakeWorkflowy({"p": note}), "p", running))
    expected = "anthropic/interface-model#high" if source == "seats tenures" else "anthropic/declared-model#max"
    assert result["conductor_model"] == expected
    assert result["cast"] == [{"role": "Conductor", "model": expected}]


def test_running_conductor_fallback_keeps_last_matching_session():
    def session(program, role, model_id, variant):
        return {"program": program, "role": role, "model": {
            "providerID": "anthropic", "id": model_id, "variant": variant,
        }}

    running = {"sessions": [
        session("p", "conductor", "older-model", "high"),
        session("p", "Conductor", "claude-opus-5-5", "xhigh"),
        session("other", "conductor", "other-program", "max"),
        session("p", "implementer", "worker-model", "max"),
    ]}
    result = run(statements._program(FakeWorkflowy({"p": ""}), "p", running))
    assert result["conductor_model"] == "anthropic/claude-opus-5-5#xhigh"
    assert result["running_sessions"] == [row for row in running["sessions"] if row["program"] == "p"]


@pytest.mark.parametrize("running", [None, {"sessions": [{"program": "other", "role": "conductor"}]}])
def test_no_observed_conductor_does_not_invent_a_cast_row(running):
    result = run(statements._program(FakeWorkflowy({"p": ""}), "p", running))
    assert result["conductor_model"] is None and result["cast"] == []


def test_pin_writes_the_typed_program_ladder_and_publishes_the_ladders_page():
    wf = Mirror()
    assert finish(statements.pin(wf, "[ap:PROG01]", "builders"))
    ladder = rows("alloc_ladders", "WHERE ladder_id=?", ("program:[ap:PROG01]:builders",))[0]
    assert (ladder["scope_kind"], ladder["scope_key"], ladder["pinned"]) == ("program", "[ap:PROG01]", 1)
    assert wf.pages and wf.pages[0][0] == "[ap:UM3CSW]"
    assert not finish(statements.pin(wf, "[ap:PROG01]", "builders"))     # already pinned
    assert finish(statements.pin(wf, "[ap:PROG01]", "builders", off=True))
    assert rows("alloc_ladders", "WHERE ladder_id=?", ("program:[ap:PROG01]:builders",))[0]["pinned"] == 0
    assert not finish(statements.pin(wf, "[ap:PROG01]", "builders", off=True))


def test_hold_and_set_change_only_their_typed_columns_and_publish_the_queue():
    seed_queue("[ap:PROG01]")
    wf = Mirror()
    assert finish(statements.hold(wf, "[ap:PROG01]", "3"))
    assert rows("alloc_queue")[0]["lines_fixed"] == 3
    assert finish(statements.hold(wf, "[ap:PROG01]", "off"))
    assert rows("alloc_queue")[0]["lines_fixed"] is None
    assert finish(statements.set(wf, "[ap:PROG01]", "class", "critical"))
    assert rows("alloc_queue")[0]["class"] == "critical"
    assert finish(statements.set(wf, "[ap:PROG01]", "class", "ordinary"))
    assert rows("alloc_queue")[0]["class"] == "important"      # ordinary reads as important
    assert finish(statements.set(wf, "[ap:PROG01]", "care", "8"))
    assert rows("alloc_queue")[0]["care"] == "careful"         # an importance number keeps its care word
    assert not finish(statements.set(wf, "[ap:PROG01]", "care", "careful"))
    assert wf.pages and all(handle == "[ap:153CP4]" for handle, _ in wf.pages)


def test_a_correction_names_a_missing_entry_instead_of_writing_one():
    wf = Mirror()
    with pytest.raises(ValueError, match="no allocator queue entry"):
        finish(statements.hold(wf, "[ap:PROG01]", 2))
    assert not wf.pages


def test_never_removes_only_the_named_seat_from_the_named_ladder(agents):
    seed_ladder("findings", {"preferred": ["sol", "glm", "quick-glm"], "company_facing": ["glm", "sol"]},
                roles=["finder"])
    seed_ladder("deciding", {"acceptable": ["glm", "sol"]}, roles=["adjudicator"])
    wf = Mirror()
    assert finish(statements.never(wf, "glm", "findings", agents_dir=agents))
    by_tier = {(row["tier"], row["agent"]) for row in rows("alloc_ladder_rungs")}
    assert ("preferred", "sol") in by_tier and ("preferred", "glm") not in by_tier
    assert ("company_facing", "sol") in by_tier and ("company_facing", "glm") not in by_tier
    assert ("acceptable", "glm") in by_tier                      # the ladder it did not name is untouched
    # A role names only the ladder the page maps it to.
    assert finish(statements.never(wf, "glm", "adjudicator", agents_dir=agents))
    assert not [row for row in rows("alloc_ladder_rungs")
                if row["ladder_id"] == "global:*:deciding" and row["agent"] == "glm"]
    assert not finish(statements.never(wf, "glm", "adjudicator", agents_dir=agents))
    assert wf.pages and wf.pages[0][0] == "[ap:UM3CSW]"


def test_publish_uses_one_edit_of_only_the_configured_cockpit(tmp_path):
    file = tmp_path / "cockpit.txt"
    file.write_text("The allocator's cockpit.\nAll figures are labelled.\n")
    wf = FakeWorkflowy({"cockpit": "Old cockpit.", "other": "Keep this note."})
    assert run(statements.publish(wf, file, {"cockpit_node": "cockpit"})) == "cockpit"
    assert wf.notes["cockpit"] == file.read_text()
    assert wf.notes["other"] == "Keep this note."
    assert len(wf.calls) == 1 and wf.calls[0][1] == "edit"
    with pytest.raises(ValueError, match="missing cockpit_node"):
        run(statements.publish(wf, file, {}))
    assert len(wf.calls) == 1


def test_publish_takes_the_cockpit_node_from_the_environment(tmp_path, monkeypatch):
    file = tmp_path / "cockpit.txt"
    file.write_text("Cockpit.\n")
    monkeypatch.setenv("OC_ALLOCATOR_COCKPIT_NODE", "cockpit")
    wf = FakeWorkflowy({"cockpit": "Old cockpit."})
    assert run(statements.publish(wf, file)) == "cockpit"
    assert wf.notes["cockpit"] == "Cockpit.\n"


@pytest.mark.parametrize("verb", ["read", "settings", "pin", "never", "hold", "set", "publish"])
def test_every_statements_verb_answers_help(verb):
    with pytest.raises(SystemExit) as result:
        statements.main([verb, "--help"])
    assert result.value.code == 0


def test_missing_publish_setting_is_named_without_opening_workflowy(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    monkeypatch.delenv("OC_ALLOCATOR_COCKPIT_NODE", raising=False)
    monkeypatch.setattr(statements, "Workflowy", lambda: pytest.fail("No client should open for a missing setting."))
    assert statements.main(["publish", "--file", str(tmp_path / "cockpit.txt")]) == 2
    assert "missing cockpit_node" in capsys.readouterr().err


def test_main_settings_reports_without_a_state_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    assert statements.main(["settings", "--ladders", "l", "--queue", "q"]) == 0
    assert "engine.sqlite3 is the ladder and queue authority" in capsys.readouterr().err
    assert not (tmp_path / "settings.json").exists()


def test_main_read_error_exits_two_without_a_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    seed_queue("[ap:PROG01]")
    wf = fixture_read()
    wf.fail_on = "[ap:PROG01]"

    class Context:
        async def __aenter__(self):
            return wf
        async def __aexit__(self, *args):
            return None
    monkeypatch.setattr(statements, "Workflowy", Context)
    monkeypatch.setattr(statements, "_launch", lambda *args: {"sessions": []})
    assert statements.main(["read"]) == 2
    assert "unreachable" in capsys.readouterr().err
    assert not (tmp_path / "statements.json").exists()


@pytest.fixture
def agents(tmp_path, monkeypatch):
    directory = tmp_path / "agents"
    directory.mkdir()
    for name, ref in {"sol": "openai/gpt-test#max", "glm": "zai-coding-plan/glm-test#max",
                      "quick-glm": "zai-coding-plan/glm-test#max"}.items():
        (directory / f"{name}.md").write_text(f"---\nmodel: {ref}\n---\n")
    return directory


def test_a_policy_demand_reaches_compile_and_program_interface_demand_is_ignored(agents):
    import oc_allocator_compile as compile
    seed_queue("[ap:QUICK1]", "[ap:PROG01]")
    wf = fixture_read()
    wf.notes["[ap:QUICK1]"] = wf.notes["[ap:QUICK1]"].replace(
        "profile: quick", "profile: quick, demand: {shape: quick}")
    result = run(statements.read(wf, {}, now=1234))
    compiled = {row["program"]: row for row in compile.compile_programs(result, {}, str(agents))["programs"]}
    assert result["programs"]["[ap:QUICK1]"]["policy"]["demand"] == {"shape": "quick"}
    assert compiled["[ap:QUICK1]"]["demand"]["source"] == "policy"
    assert compiled["[ap:QUICK1]"]["demand"]["lines_possible"] == 1
    wf.notes["[ap:PROG01]"] += "```yaml\nprogram_interface: {demand: {shape: quick}}\n```\n"
    again = run(statements.read(wf, {}, now=1234))
    assert "demand" not in again["programs"]["[ap:PROG01]"]
    assert not wf.calls
