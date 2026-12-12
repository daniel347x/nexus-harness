"""U1 P1: real forms and owner parsers, with read-only Workflowy boundaries."""
import asyncio
import copy
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml


def engine():
    return importlib.import_module("conductor_bookkeeping")


def fenced(value):
    return "```yaml\n" + yaml.safe_dump(value, sort_keys=False, allow_unicode=True) + "```\n"


def run_block(**changes):
    return {
        "schema_version": 1, "id": "return-17", "program": "[ap:PROG]", "scope": "[ap:PROG]",
        "producer": {"kind": "conductor", "session": "cc-conductor", "conductor_number": 3},
        "returned": [{"socket": "[ap:OLD]", "version": "rev 1", "disposition": "resolved"}],
        "state": {"set": {"next_step": "Collect the next leg."}, "memory": {
            "threads": {}, "rules": {}, "owed": {}}, "closes": [], "retires": []},
        "next": {"mode": "none"}, "start": None, "then": None, "on_return": None,
        "tidy": None, "card": {"progress": "~40% · The parser is being corrected."}, **changes,
    }


QUICK = """## Task
Correct the parser.
## Purpose
Reduce repeated bookkeeping without moving judgment.
## Materials
The assigned repository.
## Known
The previous leg returned.
## Readings
None.
## May change
The assigned file.
## Bring back
Write the Result in this socket.
"""


def dispatch(**changes):
    return {
        "role": "IMPLEMENTER", "agent": "sol61-xhigh", "role_manual": "[ap:MANUAL]",
        "recipe": "[ap:RECIPE]", "mode": "CREATE",
        "target": {"ap": "[ap:TARGET]", "version": "25c090b2"},
        "baseline_version": "25c090b2", "contract": ["[ap:SPEC]"], "inputs": [],
        "placement": "this socket", "writes": [{"where": "this socket", "how": "fill"}],
        "working_directory": "/assigned/repository", "authority": "routine", **changes,
    }


def page(run=None, *, header="", briefing=QUICK):
    run = run if run is not None else run_block()
    if not header and run["next"] == {"mode": "none"}:
        header = fenced({"conductor_return": {"schema_version": 1, "program": run["program"], "operation": run["id"]}})
    return header + (
        "## What came back\n[ap:OLD] rev 1 returned its parser work.\n"
        "## Decided\nContinue on the supplied contract.\n"
        "## For the next seat\n" + briefing +
        "\n## If it happens again\nNone.\n"
        "## For the human\nThe parser work is being checked.\n"
        "## Run\n" + fenced({"run": run})
    )


def handoff_request(**changes):
    return {
        "schema_version": 1, "id": "handoff-003", "session_number": 3, "occasion": "handoff",
        "reason": "Context target reached.", "stopped_at": "[ap:OLD] · The Result was recorded.",
        "next_step": "Collect the current worker.", "next_reads": ["[ap:SPEC]"], "waits": [],
        "unhandled_returns": [], "chat_only_notes": [],
        "tidy": {"inventory": {}, "keep": [], "retire": []},
        "report": {"summary": "The parser landed.", "observed_state": "in_progress",
                   "deliverables": [], "evidence": ["[ap:OLD]"], "direct_worker_steers": [],
                   "allocator_lines": [], "human": "Integration remains."},
        "tethers": [], "development_artifacts": [],
        "card": {"progress": "~40% · Integration remains."}, **changes,
    }


def test_page_and_command_grammar(monkeypatch):
    B = engine()
    source = page(run_block(then={"on": {"landing": "done"}, "extension": ["opaque", 3]},
                            on_return={"lane": "owned by U2"}))
    parsed = B.parse_return_page(source, "[ap:PAGE]")
    assert parsed["run"]["then"]["extension"] == ["opaque", 3]
    assert parsed["sections"]["For the human"] == "The parser work is being checked."
    refs = {"socket": "[ap:NEXT]", "program": "[ap:PROG]", "page": "[ap:PAGE]"}
    commands = [
        ("seat.dispatch", ["--agent", "sol61-xhigh", "--socket", "$socket", "--program", "$program", "--no-wait"]),
        ("seat.quick", ["--agent", "quick-sol61-xhigh", "--socket", "$socket", "--program", "$program", "--no-wait"]),
        ("seat.fork", ["--base", "cc-base", "--socket", "$socket", "--no-wait"]),
        ("seat.resume", ["cc-worker", "--socket", "$socket", "--no-wait"]),
        ("relay.start", ["--series", "[ap:SERIES]", "--program", "$program", "--agent", "cheap", "--round"]),
        ("relay.resume", ["--series", "[ap:SERIES]", "--ruling", "$page"]),
    ]
    for command, argv in commands:
        compiled = B.compile_start({"command": command, "argv": argv}, refs)
        assert compiled["command"] == command and "$socket" not in compiled["argv"]
        assert "namespace" not in compiled  # A plan is JSON-compatible, not another live owner.
        json.dumps(compiled)
    assert B.compile_start(None, refs) is None
    request = handoff_request()
    assert B.parse_handoff_file(yaml.safe_dump({"handoff_request": request}), "[ap:PROG]") == request
    for command in [
        {"command": "shell", "argv": ["echo", "hello"]},
        {"command": "seat.dispatch", "argv": ["--agent", "sol61-xhigh"]},
        {"command": "seat.quick", "argv": ["--fork-self", "--no-wait"]},
        {"command": "seat.fork", "argv": ["--self", "--return", "$page", "--no-wait"]},
        {"command": "seat.resume", "argv": ["cc-worker", "--socket", "$socket", "--no-wait", "--force"]},
        {"command": "seat.resume", "argv": ["cc-worker", "--socket", "$socket"]},
        {"command": "seat.resume", "argv": ["cc-worker", "--socket", "$bogus", "--no-wait"]},
        {"command": "relay.start", "argv": ["--series", "[ap:SERIES]", "--program", "$program",
                                         "--agent", "cheap", "--round", ";", "false"]},
    ]:
        with pytest.raises(B.BookkeepingError):
            B.compile_start(command, refs)
    for bad in [
        source.replace("schema_version: 1", "schema_version: 1\n  schema_version: 1"),
        source.replace("## Decided", "## What came back"),
        source.replace("## What came back", "## Returned"),
        page(run_block(extra="unknown")),
        page(run_block(next={"mode": "create", "parent": "not a handle", "title": "Next leg",
                             "form": "quick", "node_type": "ordinary", "tags": []})),
        page(run_block(state={"set": {"in_flight": []}})),
        page(run_block(next={"mode": "self", "form": "full"})),  # No dispatch header.
    ]:
        with pytest.raises(B.BookkeepingError):
            B.parse_return_page(bad, "[ap:PAGE]")
    for bad in [
        yaml.safe_dump({"handoff_request": {**request, "unknown": True}}),
        yaml.safe_dump({"handoff_request": {**request, "occasion": "work_complete"}}),
        yaml.safe_dump({"handoff_request": request}) + "handoff_request: {}\n",
    ]:
        with pytest.raises(B.BookkeepingError):
            B.parse_handoff_file(bad, "[ap:PROG]")


def test_handoff_successor_seat_mapping_parses_and_refuses():
    B = engine()
    both = handoff_request(successor={"model": "anthropic/claude-opus-4-5", "variant": "xhigh"})
    parsed = B.parse_handoff_file(yaml.safe_dump({"handoff_request": both}), "[ap:PROG]")
    assert parsed["successor"] == {"model": "anthropic/claude-opus-4-5", "variant": "xhigh"}
    for lone in ({"model": "anthropic/claude-opus-4-5"}, {"variant": "max"}):
        assert B.parse_handoff_file(
            yaml.safe_dump({"handoff_request": handoff_request(successor=dict(lone))}), "[ap:PROG]")["successor"] == lone
    halt = handoff_request(occasion="halt", card={"result": "The halt is recorded.", "owed": "Nothing."},
                           successor={"model": "anthropic/claude-opus-4-5"})
    with pytest.raises(B.BookkeepingError) as error:
        B.parse_handoff_file(yaml.safe_dump({"handoff_request": halt}), "[ap:PROG]")
    assert error.value.code == "malformed_input" and "successor" in str(error.value)
    for bad in [
        handoff_request(successor={"model": "m", "level": "xhigh"}),
        handoff_request(successor={"model": 5}),
        handoff_request(successor={"variant": ""}),
        handoff_request(successor="anthropic/claude-opus-4-5"),
        handoff_request(successor={}),
    ]:
        with pytest.raises(B.BookkeepingError) as error:
            B.parse_handoff_file(yaml.safe_dump({"handoff_request": bad}), "[ap:PROG]")
        assert error.value.code == "malformed_input"


def test_owner_parsers_remain_compatible(monkeypatch, capsys):
    """This preservation test also runs at the old pin, before the module exists."""
    import oc_relay
    import oc_seat

    monkeypatch.setattr(oc_seat, "claude_hints", __import__("contextlib").nullcontext)
    for words, owner, expected in [
        (["dispatch", "--agent", "sol61-xhigh", "--socket", "[ap:S]", "--program", "[ap:P]", "--no-wait"],
         "cmd_dispatch", {"timeout": 540, "lead": False, "pre_pass": False}),
        (["resume", "cc-worker", "--socket", "[ap:S]", "--no-wait"],
         "cmd_resume", {"timeout": 540, "force": False, "extend": False}),
        (["quick", "--agent", "quick-sol61-high", "--socket", "[ap:S]", "--no-wait"],
         "cmd_quick", {"timeout": None, "fork_self": False}),
        (["fork", "--base", "cc-base", "--socket", "[ap:S]", "--no-wait"],
         "cmd_fork", {"timeout": None, "fork_self": False}),
    ]:
        seen = []
        monkeypatch.setattr(oc_seat, owner, lambda args: seen.append(vars(args)) or 0)
        monkeypatch.setattr(oc_seat.sys, "argv", ["oc_seat.py", *words])
        assert oc_seat.main() == 0
        assert all(seen[0][key] == value for key, value in expected.items())
    for words, message in [
        (["quick", "--agent", "quick-sol61-high"], "--socket"),
        (["fork", "--base", "cc-base"], "--socket"),
        (["dispatch", "--socket", "[ap:S]", "--program", "[ap:P]"], "--agent"),
    ]:
        monkeypatch.setattr(oc_seat.sys, "argv", ["oc_seat.py", *words])
        with pytest.raises(SystemExit) as error:
            oc_seat.main()
        assert error.value.code == 2 and message in capsys.readouterr().err
    monkeypatch.setattr(oc_seat.sys, "argv", ["oc_seat.py", "--help"])
    with pytest.raises(SystemExit) as error:
        oc_seat.main()
    assert error.value.code == 0 and "dispatch" in capsys.readouterr().out
    relay = oc_relay.parser()
    assert relay.parse_args(["wait", "--series", "[ap:S]"]).max == 6900
    args = relay.parse_args(["resume", "--series", "[ap:S]", "--reopen", "P1", "--check", "[ap:C]"])
    assert args.orders == [("--reopen", "P1"), ("--check", "[ap:C]")]
    assert "prescreen" in relay.format_help()
    with pytest.raises(SystemExit) as error:
        relay.parse_args(["start"])
    assert error.value.code == 2


def test_extracted_parser_is_read_only(monkeypatch):
    B = engine()
    import oc_seat
    for name in ("start_dispatch", "start_quick", "cmd_fork", "send", "conductor_of"):
        monkeypatch.setattr(oc_seat, name, Mock(side_effect=AssertionError("An owner was executed.")))
    parsed = oc_seat.parser().parse_args(["dispatch", "--agent", "sol61-xhigh",
                                         "--socket", "[ap:S]", "--program", "[ap:P]", "--no-wait"])
    assert parsed.timeout == 540
    assert B.compile_start({"command": "seat.dispatch", "argv": ["--agent", "sol61-xhigh", "--socket",
                           "[ap:S]", "--program", "[ap:P]", "--no-wait"]}, {})["owner"] == "seat"


class _FixtureRoom:
    """The offline Room seam for the bookkeeping harnesses: a named program's kind and policy come from the
    fixtures' own notes through the production resolver, exactly what the reader now takes from Room. Only test
    runtimes carry one; ``BookkeepingRuntime`` opens the real Room and fails closed."""

    def __init__(self, runtime):
        self.runtime = runtime

    def _root(self, handle):
        notes = self.runtime.notes
        if handle in notes:
            return notes[handle][1]
        for _name, note in notes.values():          # a renamed fixture root (ProgramRuntime) still answers
            if "program_interface" in note or "quick_state:" in note:
                return note
        raise KeyError(handle)

    def _note(self, handle):
        notes = self.runtime.notes
        if handle in notes:
            return notes[handle][1]
        for name, note in notes.values():
            if name.startswith(str(handle)):
                return note
        raise KeyError(handle)

    def _resolved(self, handle):
        from engine.meta import policy as authority
        from oc_common import extract_yaml_block
        root_note = self._root(handle)
        interface = (extract_yaml_block(root_note, "program_interface") or {}).get("program_interface") or {}
        state_handle = interface.get("state") if isinstance(interface, dict) else None
        conductor_state = None
        if state_handle:
            try:
                block = extract_yaml_block(self._note(str(state_handle)), "conductor_state") or {}
            except KeyError:
                block = {}
            conductor_state = block.get("conductor_state") if isinstance(block.get("conductor_state"), dict) else None
        stage_config = conductor_state.get("stage_configuration") if isinstance(conductor_state, dict) else None
        stage_config_note = None
        if stage_config:
            try:
                stage_config_note = self._note(str(stage_config))
            except KeyError:
                stage_config_note = None
        return authority.resolve_policy_docs(
            program_handle=handle, root_note=root_note, conductor_state_doc=conductor_state,
            stage_config_handle=str(stage_config) if stage_config else None,
            stage_config_note=stage_config_note)

    def program(self, handle):
        resolved = self._resolved(handle)
        return {"ok": resolved.get("policy_coverage") == "ok",
                "data": {"kind": resolved.get("kind"),
                         "policy": resolved.get("policy"),
                         "policy_source": resolved.get("policy_source"),
                         "stage_config_handle": resolved.get("stage_config_handle"),
                         "policy_coverage": resolved.get("policy_coverage"),
                         "policy_last_error": resolved.get("policy_last_error")}}

    def policy(self, handle):
        return self.program(handle)


class ReadRuntime:
    """The real state/registry parsers consume these deterministic live read boundaries."""
    def __init__(self, *, quick=False, cast=None):
        policy = {"profile": "quick" if quick else "minimal"}
        if cast is not None:
            policy["cast"] = copy.deepcopy(cast)
        root = {"program_interface": {"sessions": [{"n": 3, "opencode_session_id": "cc-conductor"}]},
                "policy": policy}
        if quick:
            root["quick_state"] = {"state": "running", "worker_sessions": ["cc-worker"],
                                   "active_socket": "[ap:OLD]", "record": "Keep the old record."}
        else:
            root["program_interface"]["state"] = "[ap:STATE]"
        self.notes = {"[ap:PROG]": ("[ap:PROG] Program", fenced(root)),
                      "[ap:STATE]": ("[ap:STATE] ⚙️ ConductorState · v3", fenced({
                          "conductor_state": {"version": 3, "program": "[ap:PROG]",
                          "stage": "implementation", "active_scopes": ["[ap:PROG]"],
                          "in_flight": [{"socket": "[ap:OLD]", "session_id": "cc-worker", "status": "running"}],
                          "next_step": "Collect the worker.", "cost_so_far": "Keep exact old cost.",
                          "active_scopes_017": ["[ap:PROG]"], "legacy_story": "An unclassified sole-home fact."}})),
                      "[ap:PAGE]": ("[ap:PAGE] Conductor return · return-17", page()),
                      "[ap:SPEC]": ("[ap:SPEC] UnitSpec · LOCKED · rev 3", "The assigned specification."),
                      "[ap:OLD]": ("[ap:OLD] ⚖️ RESULT · Leg 1", "The old report.")}
        self.writes = []
        self.wf = self
        self.room = _FixtureRoom(self)

    async def read_note(self, handle):
        return self.notes[handle]

    async def inventory(self, program):
        return {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]"], "nodes": [
            {"id": handle, "parent": None if handle == "[ap:PROG]" else "[ap:PROG]",
             "ap_id": handle, "name": name, "note": note, "completed": False}
            for handle, (name, note) in self.notes.items()]}

    async def call(self, family, verb, params, **kwargs):
        if (family, verb) == ("node", "resolve"):
            handle = params["node_handle"]
            if handle not in self.notes:
                return json.dumps({"success": False, "error": {"code": "unresolved"}})
            return json.dumps({"success": True, "uuid": handle, "ap_id": handle})
        self.writes.append((family, verb, params))
        raise AssertionError("The planner attempted an effect.")

    def now(self):
        return "2026-12-01T06:00:00Z"


@pytest.mark.parametrize("quick", [False, True])
def test_read_only_planners_keep_full_and_quick_state(quick, tmp_path):
    B = engine()
    runtime = ReadRuntime(quick=quick)
    before = copy.deepcopy(runtime.notes)
    step = asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime, max_s=4321))
    state = step["state"]
    assert state["kind"] == ("quick" if quick else "full")
    assert "Keep" in state["note"] and step["input"]["run"]["start"] is None
    assert step["waits"] == [] and step["max_s"] == 4321
    assert step["state_plan"]["after"]["next_step"] == "Collect the next leg."
    request = B.parse_handoff_file(yaml.safe_dump({"handoff_request": handoff_request()}), "[ap:PROG]")
    result = asyncio.run(B.plan_handoff("[ap:PROG]", request, runtime=runtime))
    assert result["state_plan"]["after"]["handoff"]["successor"] is None
    assert result["sizes"]["state"]["after_basis"] == "projected"
    assert runtime.notes == before and not runtime.writes
    assert not list(tmp_path.iterdir())


def test_preflight_reports_state_pointer_and_registry_history_errors():
    B = engine()
    runtime = ReadRuntime()
    name, note = runtime.notes["[ap:PROG]"]
    runtime.notes["[ap:PROG]"] = name, note.replace("[ap:STATE]", "[ap:MISSING]")
    with pytest.raises(B.BookkeepingError, match="state pointer"):
        asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
    assert not runtime.writes
    runtime = ReadRuntime()
    # The tenure registry is now the Room-backed authority; a hand-over naming a
    # session no bound tenure row carries is the registry-history preflight error.
    with pytest.raises(B.BookkeepingError, match="registry"):
        asyncio.run(B.plan_handoff("[ap:PROG]", handoff_request(session_number=4), runtime=runtime))
    assert not runtime.writes


def test_bad_carry_and_blinded_self_mode_fail_before_effects():
    B = engine()
    for run, message in [
        (run_block(next={"mode": "self", "form": "quick", "carry": {"rules": ["absent"]}}), "carry"),
        (run_block(next={"mode": "self", "form": "full"}), "6.1"),
    ]:
        runtime = ReadRuntime()
        header = fenced({"dispatch": dispatch(context="clean-room", blindness="Target history is forbidden.")}) if message == "6.1" else ""
        runtime.notes["[ap:PAGE]"] = ("[ap:PAGE] Next instruction", page(run, header=header))
        with pytest.raises(B.BookkeepingError, match=message):
            asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
        assert not runtime.writes


def test_full_and_quick_jobs_reuse_parsers_and_preserve_background_bounds():
    B = engine()
    for form, owner, bound in (("quick", "seat.quick", 3000), ("full", "seat.dispatch", 3000)):
        runtime = ReadRuntime(quick=form == "quick")
        runtime.notes["[ap:MANUAL]"] = ("[ap:MANUAL] Implementer manual", "The role's instructions.")
        runtime.notes["[ap:RECIPE]"] = ("[ap:RECIPE] Block · RESULT", "Host: Implementation. An ordinary AP.")
        ticket = dispatch(inputs=[{"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"}])
        header = fenced({"dispatch": ticket}) + B.REMINDER + "\n"
        run = run_block(next={"mode": "self", "form": form}, start={
            "command": owner, "argv": ["--agent", "quick-sol61-xhigh" if form == "quick" else "sol61-xhigh",
                                     "--socket", "$socket", "--program", "$program", "--no-wait"]})
        runtime.notes["[ap:PAGE]"] = ("[ap:PAGE] Next instruction", page(run, header=header if form == "full" else ""))
        plan = asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
        assert plan["jobs"][0]["compiled_start"]["command"] == owner
        assert plan["waits"][0]["max_s"] == bound and not runtime.writes
        plan = asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime, max_s=8123))
        assert plan["waits"][0]["max_s"] == 8123


def test_full_create_checks_recipe_shape_and_required_input_core():
    B = engine()
    runtime = ReadRuntime()
    runtime.notes["[ap:MANUAL]"] = ("[ap:MANUAL] Implementer manual", "The role's instructions.")
    runtime.notes["[ap:RECIPE]"] = ("[ap:RECIPE] Block · RESULT", "An ordinary socket.")
    job = {"mode": "create", "form": "full", "parent": "[ap:PROG]", "title": "Next Result",
           "node_type": "ordinary", "tags": ["prog-result"], "dispatch": dispatch(
               inputs=[{"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"}])}
    runtime.notes["[ap:PAGE]"] = ("[ap:PAGE] ⚖️ DECISION · continue", page(run_block(next=job)))
    assert asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))["jobs"][0]["derived"]["inputs"]
    job["node_type"] = "dock"
    runtime.notes["[ap:PAGE]"] = ("[ap:PAGE] ⚖️ DECISION · continue", page(run_block(next=job)))
    with pytest.raises(B.BookkeepingError, match="node_type"):
        asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
    job["node_type"] = "ordinary"
    job["dispatch"]["inputs"] = []
    runtime.notes["[ap:PAGE]"] = ("[ap:PAGE] ⚖️ DECISION · continue", page(run_block(next=job)))
    with pytest.raises(B.BookkeepingError, match="check 4"):
        asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
    assert not runtime.writes


CAST_ROWS = [
    {"role": "IMPLEMENTER", "agent": "sol61-xhigh", "model": "openai/gpt-6.1-sol", "variant": "xhigh"},
    {"role": "CONSOLIDATOR", "agent": "opus55-xhigh", "model": "anthropic/claude-opus-5.5", "variant": "xhigh"},
]
CAST_ROWS_MAPPING = {"IMPLEMENTER": CAST_ROWS[0], "CONSOLIDATOR": CAST_ROWS[1]}
CAST_STRINGS = {"IMPLEMENTER": "sol61-xhigh", "CONSOLIDATOR": "opus55-xhigh"}


def _full_create_runtime(cast=None, agent="sol61-xhigh"):
    runtime = ReadRuntime(cast=cast)
    runtime.notes["[ap:MANUAL]"] = ("[ap:MANUAL] Implementer manual", "The role's instructions.")
    runtime.notes["[ap:RECIPE]"] = ("[ap:RECIPE] Block · RESULT", "An ordinary socket.")
    job = {"mode": "create", "form": "full", "parent": "[ap:PROG]", "title": "Next Result",
           "node_type": "ordinary", "tags": ["prog-result"], "dispatch": dispatch(
               agent=agent, inputs=[{"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"}])}
    runtime.notes["[ap:PAGE]"] = ("[ap:PAGE] ⚖️ DECISION · continue", page(run_block(next=job)))
    return runtime


def test_dispatch_cast_check_reads_the_accepted_list_and_mapping_forms():
    """DISPATCH SCHEMA check 1 reads the canonical list of role rows and the accepted mapping
    forms at run time; an unregistered agent keeps the exact existing refusal in every shape."""
    B = engine()
    for cast in (CAST_ROWS, CAST_ROWS_MAPPING, CAST_STRINGS):
        runtime = _full_create_runtime(cast=cast)
        before = copy.deepcopy(runtime.notes)
        plan = asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
        assert plan["context"]["policy"]["cast"] == cast
        assert runtime.notes == before and not runtime.writes
    for cast in (CAST_ROWS, CAST_ROWS_MAPPING, CAST_STRINGS):
        runtime = _full_create_runtime(cast=cast, agent="quick-ds41ollama-flash")
        with pytest.raises(B.BookkeepingError) as error:
            asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
        assert error.value.code == "dispatch_invalid" and error.value.step == "check"
        assert str(error.value) == "DISPATCH SCHEMA check 1: The named agent is not in this program's cast."
        assert not runtime.writes
    # A non-empty unreadable shape (a bare string list is not a roster) fails closed
    # with the same existing refusal instead of accidentally authorizing an agent.
    runtime = _full_create_runtime(cast=["sol61-xhigh", "opus55-xhigh"])
    with pytest.raises(B.BookkeepingError, match="not in this program's cast"):
        asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
    assert not runtime.writes


SPEC_LIKE_NOTE = (
    "Intro prose before the examples.\n\n"
    "```python\n"
    "class Example:\n"
    "    pass\n"
    "```\n"
    "Commands:\n\n"
    "```text\n"
    "oc.sh step PAGE --dry-run\n"
    "```\n"
    "```text\n"
    "~/.local/state/PROGRAM_CORE/OPERATION_KEY/\n"
    "```\n"
    "`OPERATION_KEY` is a filesystem-safe digest of the identity above.\n\n"
    "### Receipt shape\n\n"
    "```yaml\n"
    "conductor_run:\n"
    "  schema_version: 1\n"
    "  operation: \"return-17\"\n"
    "```\n\n"
    "An apparent record inside a plain example:\n\n"
    "```text\n"
    "conductor_return: {schema_version: 1}\n"
    "```\n\n"
    "A genuine typed record after the examples:\n\n"
    "```yaml\n"
    "conductor_log:\n"
    "  schema_version: 1\n"
    "  program: \"[ap:PROG]\"\n"
    "  operation: \"log-1\"\n"
    "```\n"
)


def test_mixed_fences_leave_intervening_prose_unparsed():
    # The LOCKED-spec shape: the closing lines of python/text examples must not
    # open bare fences that swallow prose and the next YAML illustration.
    B = engine()
    assert B._record(SPEC_LIKE_NOTE, "conductor_run") == {"schema_version": 1, "operation": "return-17"}
    assert B._record(SPEC_LIKE_NOTE, "conductor_log") == {
        "schema_version": 1, "program": "[ap:PROG]", "operation": "log-1"}
    # A key-looking line inside a plain example is not a bare top-level record.
    assert B._record(SPEC_LIKE_NOTE, "conductor_return") is None


@pytest.mark.parametrize("opener", ["```yaml\n", "```yml\n", "```\n"])
def test_fenced_record_forms_remain_readable(opener):
    B = engine()
    note = opener + yaml.safe_dump(
        {"conductor_log": {"schema_version": 1, "program": "[ap:PROG]", "operation": "log-1"}},
        sort_keys=False) + "```\n"
    assert B._record(note, "conductor_log")["operation"] == "log-1"


def test_bare_top_level_record_remains_readable():
    B = engine()
    note = "conductor_return:\n  schema_version: 1\n  program: \"[ap:PROG]\"\n  operation: \"bare-1\"\n"
    assert B._record(note, "conductor_return")["operation"] == "bare-1"


def test_true_malformed_and_duplicate_typed_records_still_fail():
    B = engine()
    with pytest.raises(B.BookkeepingError, match="Malformed YAML"):
        B._record("```yaml\nconductor_run: [unclosed\n```\n", "conductor_run")
    duplicate = fenced({"conductor_run": {"schema_version": 1}}) + fenced({"conductor_run": {"schema_version": 2}})
    with pytest.raises(B.BookkeepingError, match="only one conductor_run"):
        B._record(duplicate, "conductor_run")


def test_run_section_keeps_rejecting_stray_examples_around_the_run_block():
    B = engine()
    run_part = "## Run\n" + fenced({"run": run_block()})
    source = page()
    assert source.endswith(run_part)
    stray = source[:-len(run_part)] + "## Run\n```text\nnotes\n```\n" + fenced({"run": run_block()})
    with pytest.raises(B.BookkeepingError, match="exactly one fenced YAML block"):
        B.parse_return_page(stray, "[ap:PAGE]")
    parsed = B.parse_return_page(source, "[ap:PAGE]")
    assert parsed["run"]["id"] == "return-17"


def test_exact_source_window_survives_mixed_fences():
    B = engine()
    note = "```text\nexample\n```\n" + fenced({"conductor_state": {"next_step": "Read the page."}})
    fields = B._source_fields(note, "conductor_state")
    window = fields["next_step"]
    # The window spans key start to value end inside the real block's coordinates.
    assert note[window["start"]:window["end"]] == "next_step: Read the page."


def test_plain_and_required_dispatch_reads_of_the_real_note_still_raise():
    """Control (passes at the base and after the rule): the default _record read — the one
    parse_return_page's header read and plan_step's adopted-socket read make — and the required=True
    read still meet the real malformed metadata block and raise exactly as today. The flag belongs
    only to the history classifier's own _Tree.dispatch read."""
    B = engine()
    note = importlib.import_module("test_conductor_bookkeeping_history").U16_FINAL_N162W2
    with pytest.raises(B.BookkeepingError) as error:
        B._record(note, "dispatch")
    assert error.value.code == "malformed_input"
    assert error.value.args[0].startswith("Malformed YAML: while parsing a flow mapping")
    with pytest.raises(B.BookkeepingError) as error:
        B._record(note, "dispatch", required=True)
    assert error.value.code == "malformed_input"
    assert error.value.args[0].startswith("Malformed YAML")
