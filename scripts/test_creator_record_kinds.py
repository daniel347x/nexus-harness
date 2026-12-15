"""Creators send NEXUS no birth metadata, entirely offline: real creators, stubbed daemon clients.

NEXUS is standalone Workflowy tooling: companion creators keep their own kinds in Workflowy tags and the
companion's stores, and never pass ``record_kind`` or birth ``refs`` to a NEXUS create. These tests prove the
absence at each real creator and, by AST, across every production script's create calls.
"""
import ast
import asyncio
import copy
from contextlib import nullcontext
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_claude_observer_recovery import store as observer_store


HERE = Path(__file__).resolve().parent
BIRTH_ARGUMENTS = ("record_kind", "refs")


class Daemon:
    """Only the create and exact-edit acknowledgements these creators already use."""

    def __init__(self):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    def reply(self, family, verb, params):
        self.calls.append((family, verb, copy.deepcopy(params)))
        return json.dumps({"success": True, "ap_id": "[ap:BORN01]", "edits_applied": 1,
                           "detail": {"ap_id": "[ap:BORN01]", "uuid": "born-uuid",
                                      "root_node_ids": ["born-uuid"]}})

    async def call(self, family, verb, params, *, invocation_id=None):
        if invocation_id is not None:
            from workflowy_invocation import validate_invocation_id
            validate_invocation_id(invocation_id)
        return self.reply(family, verb, params)


@pytest.mark.parametrize("creator", [
    "steer", "ask", "seal", "relay evidence", "relay report", "relay socket", "relay dock",
    "role handover", "switchboard", "optimizer", "boom socket", "run-on alert", "wait marker",
])
def test_shared_creators_send_no_birth_arguments_and_keep_auto_id(monkeypatch, creator):
    import oc_common
    import oc_steer
    import oc_seal
    import oc_relay

    daemon = Daemon()
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: daemon)
    monkeypatch.setattr(oc_steer, "Workflowy", lambda: daemon)
    parent, name, note = "[ap:PARENT]", "The original name", "The original note.\n"
    if creator == "steer":
        asyncio.run(oc_steer.record_steer(parent, "", None, "ses_target", "", "", "",
                                         is_worker=True, name=name, body=note))
    elif creator == "ask":
        import oc_ask
        assert oc_ask.capture(parent, "ses_target", name, note) == "[ap:BORN01]"
    elif creator == "seal":
        assert asyncio.run(oc_seal.capture(daemon, parent, name, note)) == ("[ap:BORN01]", "")
    elif creator.startswith("relay "):
        runtime = oc_relay.Runtime()
        if creator == "relay dock":
            assert runtime.create_dock(parent, name, note) == "born-uuid"
        else:
            assert runtime.capture(parent, name, note) == "[ap:BORN01]"
    elif creator == "role handover":
        from engine.seats.handover import _create_page
        assert asyncio.run(_create_page(parent, name, note)) == "[ap:BORN01]"
    elif creator == "switchboard":
        from engine.switchboard.mirror import WorkflowyDoor
        door = WorkflowyDoor()
        monkeypatch.setattr(door, "_call", daemon.reply)
        assert door.create(parent, name, note) == "born-uuid"
    elif creator == "optimizer":
        import oc_optimizer
        assert asyncio.run(oc_optimizer._capture(parent, name, note)) == "[ap:BORN01]"
    elif creator == "boom socket":
        import oc_view_research
        assert asyncio.run(oc_view_research._capture_socket(daemon, parent, name, note)) == "[ap:BORN01]"
    elif creator == "wait marker":
        import oc_view_run

        async def result_parent(*args):
            return parent

        monkeypatch.setattr(oc_view_run, "result_parent", result_parent)
        assert asyncio.run(oc_view_run._capture(daemon, {"title": name, "target": parent,
                                                       "runId": "test-run", "program": parent,
                                                       "mode": "summary"})) == "[ap:BORN01]"
    else:
        import oc_runon_alert
        assert asyncio.run(oc_runon_alert.capture(parent, note, "TEST")) == "[ap:BORN01]"
    assert len(daemon.calls) == 1
    family, verb, params = daemon.calls[0]
    assert family == "anchor" and verb in ("point.capture", "dock.create")
    assert params["parent_handle"] == parent
    if creator != "wait marker":
        assert params.get("content", params.get("description")) == note
    assert not set(BIRTH_ARGUMENTS) & set(params)
    assert params["ap_id"] == "auto"


@pytest.mark.parametrize("full", [False, True])
def test_quick_and_full_births_preserve_order_and_send_no_kind(monkeypatch, full):
    import oc_quick
    daemon = Daemon()
    monkeypatch.setattr(oc_quick, "Workflowy", lambda: daemon)
    events = []

    async def card(wf, root, **kwargs):
        events.append(("card", len(daemon.calls), kwargs))

    monkeypatch.setattr(oc_quick, "write_birth", card)
    args = SimpleNamespace(full=full, title="The job", parent="[ap:PARENT]", purpose="The purpose.",
                           owed=[], card_by="test", brief_text="The original shape." if full else None)
    asyncio.run(oc_quick.create_home(args, "The original job.\n"))
    assert [v for _, v, _ in daemon.calls] == (
        ["dock.create", "point.assign_id", "point.capture"] + (["point.capture"] if full else []))
    assert all(not set(BIRTH_ARGUMENTS) & set(p) for _, _, p in daemon.calls)
    assert events == []  # The canonical identity has not been written yet.
    assert daemon.calls[2][2]["content"] == "The original job.\n"
    assert all(p["ap_id"] == "auto" for _, v, p in daemon.calls if v != "dock.create")
    asyncio.run(oc_quick.write_root("[ap:BORN01]", "```yaml\nprogram_interface: {schema_version: 1}\n```",
                                   purpose=args.purpose, owed=args.owed, by=args.card_by, full=full))
    assert daemon.calls[-1][0:2] == ("node", "edit")
    assert events == [("card", len(daemon.calls),
                       {"purpose": args.purpose, "owed": args.owed, "by": args.card_by,
                        "kind": "full" if full else "quick"})]


def test_bookkeeping_shared_capture_sends_no_birth_arguments(tmp_path):
    import conductor_bookkeeping as B
    from test_conductor_bookkeeping_effects import EffectRuntime, journal_for, prepare
    runtime = EffectRuntime()
    journal = journal_for(prepare(runtime), tmp_path)
    target = asyncio.run(B.capture_artifact(journal, "test birth", runtime=runtime, parent="[ap:PROG]",
                                            title="The original name", content="The original note.\n"))
    captures = [p for f, v, p, _ in runtime.calls if (f, v) == ("anchor", "point.capture")]
    assert len(captures) == 1
    assert not set(BIRTH_ARGUMENTS) & set(captures[0]) and captures[0]["ap_id"] == "auto"
    assert runtime.notes[target][1] == "The original note.\n"


def test_step_names_receipt_socket_log_and_human_without_birth_arguments(tmp_path):
    from test_oc_step import StepRuntime, execute, full_job, install, run_block, start_for
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    result = execute(runtime)
    assert result["outcome"] == "completed"
    captures = [p for f, v, p, _ in runtime.calls if (f, v) == ("anchor", "point.capture")]
    assert len(captures) == 4
    assert all(not set(BIRTH_ARGUMENTS) & set(p) for p in captures)
    assert all(p["ap_id"] == "auto" for p in captures)


@pytest.mark.parametrize("kind", ["audit", "spec", "consolidation"])
def test_next_create_keeps_the_authors_kind_internal_and_sends_none(tmp_path, kind):
    from test_oc_step import StepRuntime, execute, full_job, install, run_block, start_for
    runtime = StepRuntime(tmp_path)
    job = {**full_job(), "record_kind": kind}
    install(runtime, run_block(next=job, start=start_for()))
    result = execute(runtime)
    assert result["outcome"] == "completed"
    captures = [p for f, v, p, _ in runtime.calls if (f, v) == ("anchor", "point.capture")]
    assigned = [p for p in captures if p["name"] == job["title"]]
    assert len(assigned) == 1
    assert "record_kind" not in assigned[0] and assigned[0]["ap_id"] == "auto"


def test_handoff_artifacts_reach_the_daemon_without_kinds(tmp_path, monkeypatch):
    from test_oc_handoff import HandoffRuntime, execute, request_for
    from engine.prog.bookkeeping import Bookkeeping
    from engine.store import Store
    with Store.open() as store:
        Bookkeeping.ensure(store)
        Bookkeeping(store).mark_migrated()
    runtime = HandoffRuntime(tmp_path)
    existing = set(runtime.notes)
    read_note = runtime.read_note

    async def artifact_readback(handle):
        name, note = await read_note(handle)
        # Capture verification removes the reader's presentation newline. The existing state export,
        # unlike a new capture, must retain the same raw bytes supplied by this fixture's inventory.
        return name, "\n" + note if handle not in existing else note

    monkeypatch.setattr(runtime, "read_note", artifact_readback)
    call = runtime.call

    async def fixture_call(family, verb, params, **kwargs):
        if (family, verb) == ("node", "scry"):
            from test_oc_step import earlier_reply
            assert params["root_handle"] == "[ap:PROG]"
            return earlier_reply((await runtime.inventory("[ap:PROG]"))["nodes"])
        return await call(family, verb, params, **kwargs)

    monkeypatch.setattr(runtime, "call", fixture_call)
    del runtime.notes["[ap:ARTIFACTS]"]
    del runtime.parents["[ap:ARTIFACTS]"]
    request = request_for(runtime)
    request["chat_only_notes"] = [{"class": "fact", "speaker": "Conductor", "time": "2026-12-01T06:00:00Z",
                                   "text": "The original supporting fact.", "at": "[ap:PROG]"}]
    request["development_artifacts"] = [{"root": "/tmp/opencode/record-kind-fixture",
                                         "needs": "The next worker.", "release": "At integration."}]
    result = execute(runtime, request)
    assert result["outcome"] == "completed", result.get("pending") or result
    captures = [p for f, v, p, _ in runtime.calls if (f, v) == ("anchor", "point.capture")]
    names = {p["name"] for p in captures}
    assert any(name.startswith("Working note") for name in names)
    assert any(name.startswith("Conductor Report") for name in names)
    assert any(name.startswith("🗣️ For the human") for name in names)
    assert any(name.startswith("Conductor log") for name in names)
    assert "🧹 Development artifacts" in names
    assert all(not set(BIRTH_ARGUMENTS) & set(p) for p in captures)
    assert all(p["ap_id"] == "auto" for p in captures)


@pytest.mark.parametrize("forklift", [False, True])
def test_fork_receipt_and_human_child_send_no_birth_arguments(monkeypatch, tmp_path, forklift):
    import oc_seat
    from test_oc_seat_manager_fork import report_args
    daemon = Daemon()
    monkeypatch.setattr(oc_seat, "WorkflowyHTTP", lambda: daemon)

    async def dock(*args, **kwargs):
        return "[ap:PARENT]"

    monkeypatch.setattr(oc_seat, "receipt_dock", dock)
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda fork: ([], None))
    assert oc_seat.fork_receipt(title="The job", sid="ses_fork", forklift=forklift, session="999") == "[ap:BORN01]"
    assert "record_kind" not in daemon.calls[0][2] and daemon.calls[0][2]["ap_id"] == "auto"
    assert oc_seat.cmd_report(report_args(tmp_path, "Answer only.")) == 0
    captures = [p for f, v, p in daemon.calls if (f, v) == ("anchor", "point.capture")]
    assert len(captures) == 2
    assert all(not set(BIRTH_ARGUMENTS) & set(p) for p in captures)
    assert all(p["ap_id"] == "auto" for p in captures)


def test_ledger_bundle_is_supporting_note_with_auto_id():
    import oc_session

    class Reads(Daemon):
        def __init__(self):
            super().__init__()
            self.notes = {}

        async def program(self, handle):
            return [{"uuid": "ledger", "name": "[ap:LEDGER] Ledger", "program": "[ap:PROG] Program",
                     "root": "root"}]

        async def note(self, handle):
            return "[ap:LEDGER] Ledger", (
                "| id | type | class | destination | status |\n|---|---|---|---|---|\n"
                "| BR-01 | HARDENING | The retained finding. | here | open |\n")

        async def actor(self, args):
            return "Test writer"

    reads = Reads()
    args = SimpleNamespace(action="bundle", program=["[ap:PROG]"], groups=[], ids=["BR-01"],
                           closed=False, parent="[ap:PARENT]", name=None, _ledger_reads=reads)
    assert asyncio.run(oc_session.ledgers_write(args)) == 0
    captures = [p for f, v, p in reads.calls if (f, v) == ("anchor", "point.capture")]
    assert len(captures) == 1
    assert "record_kind" not in captures[0] and captures[0]["ap_id"] == "auto"


def test_observer_program_pages_and_master_index_send_no_kind(observer_store):
    from test_claude_observer_recovery import SESSION_DOCK, WorkflowyFixture, observation, service
    daemon = WorkflowyFixture(observer_store)
    recovery = service(observer_store, daemon)
    original = recovery.stage("switch-1", [observation()], master_parent=SESSION_DOCK)
    asyncio.run(recovery.publish("switch-1"))
    captures = [p for f, v, p in daemon.calls if (f, v) == ("anchor", "point.capture")]
    assert len(captures) == 2
    program = next(p for p in captures if p["parent_handle"] == "[ap:PROG1]")
    master = next(p for p in captures if p["parent_handle"] == SESSION_DOCK)
    assert "record_kind" not in program and "record_kind" not in master
    assert program["ap_id"] == original["pages"]["[ap:PROG1]"]["ap_id"]
    assert master["ap_id"] == original["pages"]["master"]["ap_id"]


def test_inbox_digest_creator_sends_no_birth_arguments(monkeypatch):
    import oc_common
    import oc_inbox_agent
    daemon, state = Daemon(), {"findings": {}}
    monkeypatch.setattr(oc_common, "Workflowy", lambda: daemon)
    monkeypatch.setattr(oc_inbox_agent, "load", lambda *args: state)
    monkeypatch.setattr(oc_inbox_agent, "transaction", lambda *args: nullcontext(state))
    monkeypatch.setattr(oc_inbox_agent, "seats", lambda: SimpleNamespace(
        holder=lambda role: SimpleNamespace(page="[ap:PARENT]")))
    monkeypatch.setattr(oc_inbox_agent, "read_log", lambda *args, **kwargs: [])
    monkeypatch.setattr(oc_inbox_agent, "open_items", lambda *args: [])
    monkeypatch.setattr(oc_inbox_agent, "render_digest", lambda *args, **kwargs: "The original digest.")
    assert oc_inbox_agent.publish("2026-12-05") == "born-uuid"
    assert len(daemon.calls) == 1
    params = daemon.calls[0][2]
    assert not set(BIRTH_ARGUMENTS) & set(params) and params["ap_id"] == "auto"
    assert "The original digest." in params["content"]


def test_find_socket_creator_sends_no_birth_arguments(monkeypatch, tmp_path):
    import oc_seal
    import oc_view_find
    import oc_view_run
    daemon = Daemon()
    monkeypatch.setattr(oc_seal, "SealClient", lambda: daemon)

    async def build_index(*args, **kwargs):
        return [], [], []

    async def result_parent(*args):
        return "[ap:PARENT]"

    def save_run(run, **changes):
        run.update(changes)
        return run

    monkeypatch.setattr(oc_view_find, "build_index", build_index)
    monkeypatch.setattr(oc_view_find, "index_text", lambda *args, **kwargs: ("The index.", 0))
    monkeypatch.setattr(oc_view_find, "save_run", save_run)
    monkeypatch.setattr(oc_view_run, "result_parent", result_parent)
    monkeypatch.setattr(oc_view_find, "launch_finder", lambda *args, **kwargs: ("ses_finder", {}))
    run = {"scratch": str(tmp_path), "question": "Where is the work?", "runId": "test-run", "agent": "test-agent",
           "seatChoices": {"finder": ["quick-ds41go-flash"]}}
    result = asyncio.run(oc_view_find.start_find(run))
    assert result["state"] == "searching", result
    assert len(daemon.calls) == 1
    params = daemon.calls[0][2]
    assert not set(BIRTH_ARGUMENTS) & set(params) and params["ap_id"] == "auto"


def test_boom_nudge_sockets_send_no_birth_arguments(monkeypatch, tmp_path):
    import oc_view_research as research
    from seat_turn import TurnEnd
    daemon = Daemon()
    deliverable = tmp_path / "deliverable.txt"
    turns = [(0, TurnEnd("done")), (0, TurnEnd("done"))]
    last = {}

    def wait_any(sid, seconds):
        last[sid] = turns.pop(0)
        return last[sid][0]

    def resume(args):
        deliverable.write_text("The deliverable, after the nudge.\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(research, "turn_end", lambda sid: last[sid][1])
    monkeypatch.setattr(research.seat, "wait_any", wait_any)
    monkeypatch.setattr(research.seat, "cmd_resume", resume)
    monkeypatch.setattr(research.seat, "backend_supports_resume", lambda sid: True)

    async def prepare(row, parent):
        row["deliverable"] = str(deliverable)
        row["socket"] = await research._capture_socket(daemon, parent or "[ap:PARENT]", "🔬 Boom research · X", "Prompt")

    async def check(row):
        if not Path(row["deliverable"]).is_file():
            raise research.ResearchError("Missing deliverable.")
        return Path(row["deliverable"]).read_text(encoding="utf-8")

    run = {"runId": "nudge-test", "seatChoices": {"gatherer": ["quick-ds41go-flash"]}, "seats": {}}
    row, value = asyncio.run(research.seat_lifecycle(
        run, "gatherer", prepare=prepare, start=lambda r, alloc: "ses_1", check=check, wf=daemon,
        log=str(tmp_path / "nudge.log"), seconds=5, rearm=False))
    assert row["nudged"] is True and value.startswith("The deliverable")
    assert len(daemon.calls) == 2
    assert all(not set(BIRTH_ARGUMENTS) & set(p) for _, _, p in daemon.calls)
    assert all(p["ap_id"] == "auto" for _, _, p in daemon.calls)
    assert daemon.calls[1][2]["name"] == "🔬 Boom research · finish the deliverable"


def test_switchboard_return_note_creator_sends_no_birth_arguments(monkeypatch):
    from engine.switchboard import digest, return_lanes

    daemon = Daemon()

    async def read_note(handle):
        return "[ap:BORN01] Note", "\n" + daemon.calls[0][2]["content"]

    async def record_home(program):
        return "[ap:WORK]", "Working notes"

    async def find_note(wf, note, parents):
        return None

    async def freeze_note(wf, ap, note, **kwargs):
        return None

    daemon.read_note = read_note
    monkeypatch.setattr(return_lanes, "_record_home", record_home)
    monkeypatch.setattr(return_lanes, "_find_note", find_note)
    monkeypatch.setattr(return_lanes, "_freeze_note", freeze_note)
    monkeypatch.setattr(digest, "add", lambda store, program, text, **kwargs: 1)
    note = {"program": "[ap:PROG01]", "core": "PROG01", "id": "n-1",
            "session": "cc-1", "label": "Sender", "text": "The quiet note."}
    got = asyncio.run(return_lanes._publish_note(None, daemon, note,
                                                 key="u2:note:PROG01:n-1", by="cc-1", now=1_700_000_000.0))
    assert got["note"] == "[ap:BORN01]"
    captures = [p for f, v, p in daemon.calls if (f, v) == ("anchor", "point.capture")]
    assert len(captures) == 1
    assert "record_kind" not in captures[0] and captures[0]["ap_id"] == "auto"


CREATE_CALLS = frozenset({
    ("anchor", "point.capture"),
    ("anchor", "dock.create"),
    ("node", "etch"),
    ("anchor", "point.assign_id"),
    ("anchor", "point.extract"),
    ("anchor", "point.promote"),
})


def _is_script_source(path: Path, root: Path = HERE) -> bool:
    rel = path.relative_to(root)
    return (
        not path.name.startswith("test_")
        and path.name != "conftest.py"
        and "tests" not in rel.parts
        and "__pycache__" not in rel.parts
    )


def _kw_value(call: ast.Call, *names: str) -> ast.expr | None:
    for kw in call.keywords:
        if kw.arg in names:
            return kw.value
    return None


def _match_create_call(call: ast.Call) -> tuple[str, str, ast.expr | None] | None:
    for idx in range(len(call.args) - 1):
        fam, verb = call.args[idx], call.args[idx + 1]
        if (isinstance(fam, ast.Constant) and isinstance(verb, ast.Constant)
                and (fam.value, verb.value) in CREATE_CALLS):
            payload = call.args[idx + 2] if len(call.args) > idx + 2 else _kw_value(call, "params", "payload")
            return fam.value, verb.value, payload
    fam_kw = _kw_value(call, "family")
    verb_kw = _kw_value(call, "verb")
    if isinstance(verb_kw, ast.Constant) and isinstance(verb_kw.value, str):
        fam_expr = fam_kw
        if fam_expr is None:
            for arg in call.args:
                if isinstance(arg, ast.Constant) and (arg.value, verb_kw.value) in CREATE_CALLS:
                    fam_expr = arg
                    break
        if isinstance(fam_expr, ast.Constant) and (fam_expr.value, verb_kw.value) in CREATE_CALLS:
            payload = _kw_value(call, "params", "payload")
            return fam_expr.value, verb_kw.value, payload
    if isinstance(call.func, ast.Attribute) and call.func.attr in ("anchor", "node"):
        verb_expr = call.args[0] if call.args else verb_kw
        if isinstance(verb_expr, ast.Constant) and (call.func.attr, verb_expr.value) in CREATE_CALLS:
            payload = call.args[1] if len(call.args) > 1 else _kw_value(call, "params", "payload")
            return call.func.attr, verb_expr.value, payload
    return None


def _dict_expr_birth_arguments(expr: ast.expr) -> list[str]:
    """Every birth-argument key a create payload dict expression spells, keys or dict(...) keywords alike."""
    found = []
    for nested in ast.walk(expr):
        if isinstance(nested, ast.Dict):
            found.extend(key.value for key in nested.keys
                         if isinstance(key, ast.Constant) and key.value in BIRTH_ARGUMENTS)
        elif isinstance(nested, ast.Call) and isinstance(nested.func, ast.Name) and nested.func.id == "dict":
            found.extend(kw.arg for kw in nested.keywords if kw.arg in BIRTH_ARGUMENTS)
    return found


def _is_dict_expr(expr: ast.expr) -> bool:
    return isinstance(expr, ast.Dict) or (
        isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "dict"
    )


def _iter_scope_body(scope: ast.AST):
    """Yield every AST node in `scope` without descending into nested function or class defs."""
    stack = list(getattr(scope, "body", ()))
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(node))


def _name_payload_birth_arguments(name: str, scopes: list[ast.AST]) -> tuple[bool, list[str]]:
    """Whether `name` is assigned a dict payload in scope, and every birth argument it gains or carries."""
    for scope in reversed(scopes):
        dicts: list[ast.expr] = []
        mutated: list[str] = []
        for node in _iter_scope_body(scope):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == name and _is_dict_expr(node.value):
                        dicts.append(node.value)
                    elif (isinstance(target, ast.Subscript)
                          and isinstance(target.value, ast.Name) and target.value.id == name
                          and isinstance(target.slice, ast.Constant) and target.slice.value in BIRTH_ARGUMENTS):
                        mutated.append(target.slice.value)
            elif isinstance(node, ast.AnnAssign):
                if (isinstance(node.target, ast.Name) and node.target.id == name
                        and node.value is not None and _is_dict_expr(node.value)):
                    dicts.append(node.value)
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                  and isinstance(node.func.value, ast.Name) and node.func.value.id == name):
                if (node.func.attr == "setdefault" and node.args
                        and isinstance(node.args[0], ast.Constant) and node.args[0].value in BIRTH_ARGUMENTS):
                    mutated.append(node.args[0].value)
                elif node.func.attr == "update":
                    mutated.extend(kw.arg for kw in node.keywords if kw.arg in BIRTH_ARGUMENTS)
                    if node.args and isinstance(node.args[0], ast.Dict):
                        mutated.extend(_dict_expr_birth_arguments(node.args[0]))
        if dicts or mutated:
            found = list(mutated)
            for value in dicts:
                found.extend(_dict_expr_birth_arguments(value))
            return True, found
    return False, []


def _scan_tree_creates(tree: ast.AST) -> list[dict]:
    found: list[dict] = []

    def visit(node: ast.AST, scopes: list[ast.AST]):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            scopes = [*scopes, node]
        elif isinstance(node, ast.Call):
            matched = _match_create_call(node)
            if matched is not None:
                family, verb, payload = matched
                if payload is None:
                    has_payload, arguments = False, []
                elif _is_dict_expr(payload):
                    has_payload, arguments = True, _dict_expr_birth_arguments(payload)
                elif isinstance(payload, ast.Name):
                    has_payload, arguments = _name_payload_birth_arguments(payload.id, scopes)
                else:
                    has_payload, arguments = False, []
                found.append({
                    "lineno": node.lineno,
                    "family": family,
                    "verb": verb,
                    "has_payload": has_payload,
                    "birth_arguments": arguments,
                })
        for child in ast.iter_child_nodes(node):
            visit(child, scopes)

    visit(tree, [])
    return found


def _discover_script_creates(root: Path = HERE) -> dict[str, list[dict]]:
    discovered: dict[str, list[dict]] = {}
    for path in sorted(root.rglob("*.py")):
        if not _is_script_source(path, root):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        creates = _scan_tree_creates(tree)
        if creates:
            discovered[path.relative_to(root).as_posix()] = creates
    return discovered


def test_every_discovered_script_create_sends_no_birth_arguments():
    discovered = _discover_script_creates()
    assert discovered, "AST scan discovered no Workflowy creators under scripts/."
    assert {"oc_quick.py", "oc_relay.py", "conductor_bookkeeping.py"} <= set(discovered)
    offenders = [
        (rel, call["lineno"], f"{call['family']}.{call['verb']}", sorted(set(call["birth_arguments"])))
        for rel, calls in sorted(discovered.items())
        for call in calls
        if call["birth_arguments"]
    ]
    assert not offenders, f"Creates still passing NEXUS birth arguments under scripts/: {offenders}"


def test_ast_create_scanner_catches_every_birth_argument_and_isolates_scopes():
    samples = [
        ("anchor", "point.capture", 'wf.call("anchor", "point.capture", {"parent_handle": p})', []),
        ("anchor", "point.capture", 'wf.call("anchor", "point.capture", {"parent_handle": p, "record_kind": "note"})',
         ["record_kind"]),
        ("anchor", "dock.create", 'jcall(wf, "anchor", "dock.create", {"topic": "T", "refs": {"on": "x"}})',
         ["refs"]),
        ("node", "etch", 'wf.call("node", "etch", {"parent_handle": p, "nodes": []})', []),
        ("anchor", "point.assign_id", 'wf.call("anchor", "point.assign_id", {"node_handle": p, "ap_id": "auto"})', []),
        ("anchor", "point.extract", 'wf.call("anchor", "point.extract", {"source_handle": p})', []),
        ("anchor", "point.promote", 'wf.call("anchor", "point.promote", {"items": []})', []),
        ("anchor", "point.capture", 'keyed(family="anchor", verb="point.capture", params={"parent_handle": p})', []),
        ("anchor", "point.capture",
         'wf.call("anchor", "point.capture", dict(parent_handle=p, record_kind="note"))', ["record_kind"]),
    ]
    for family, verb, snippet, expected in samples:
        hits = _scan_tree_creates(ast.parse(snippet))
        assert len(hits) == 1, snippet
        assert (hits[0]["family"], hits[0]["verb"]) == (family, verb), snippet
        assert sorted(hits[0]["birth_arguments"]) == sorted(expected), snippet

    # A birth argument in one function's `params` must never mask an untyped `params` in another function,
    # and a later mutation of the payload dict is caught.
    scoped = (
        "def ok(wf, p):\n"
        '    params = {"parent_handle": p, "record_kind": "note"}\n'
        '    wf.call("anchor", "point.capture", params)\n'
        "def bad(wf, p):\n"
        '    params = {"parent_handle": p}\n'
        '    params.setdefault("refs", {"on": "[ap:X]"})\n'
        '    wf.call("anchor", "point.capture", params)\n'
    )
    hits = _scan_tree_creates(ast.parse(scoped))
    assert [sorted(h["birth_arguments"]) for h in hits] == [["record_kind"], ["refs"]]
