"""K6 birth arguments, entirely offline: real creators, stubbed daemon clients."""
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


@pytest.mark.parametrize("creator,expected", [
    ("steer", "steer"), ("ask", "qa"), ("seal", "log"),
    ("relay evidence", "note"), ("relay report", "report"), ("relay socket", "socket"),
    ("relay dock", "note"), ("role handover", "socket"), ("switchboard", "log"),
    ("optimizer", "socket"), ("boom socket", "socket"), ("run-on alert", "note"), ("wait marker", "log"),
])
def test_shared_creators_send_kind_and_auto_id(monkeypatch, creator, expected):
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
        elif creator == "relay evidence":
            assert runtime.capture(parent, name, note) == "[ap:BORN01]"
        else:
            assert runtime.capture(parent, name, note, record_kind=expected) == "[ap:BORN01]"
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
    assert params["record_kind"] == expected
    assert params["ap_id"] == "auto"


@pytest.mark.parametrize("full", [False, True])
def test_quick_and_full_births_preserve_order_and_name_kinds(monkeypatch, full):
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
    assert [p["record_kind"] for _, _, p in daemon.calls] == (
        ["program", "program", "spec" if full else "socket"] + (["brief"] if full else []))
    assert events == []  # The canonical identity has not been written yet.
    assert daemon.calls[2][2]["content"] == "The original job.\n"
    assert all(p["ap_id"] == "auto" for _, v, p in daemon.calls if v != "dock.create")
    asyncio.run(oc_quick.write_root("[ap:BORN01]", "```yaml\nprogram_interface: {schema_version: 1}\n```",
                                   purpose=args.purpose, owed=args.owed, by=args.card_by, full=full))
    assert daemon.calls[-1][0:2] == ("node", "edit")
    assert events == [("card", len(daemon.calls),
                       {"purpose": args.purpose, "owed": args.owed, "by": args.card_by,
                        "kind": "full" if full else "quick"})]


@pytest.mark.parametrize("kind", ["log", "socket", "report", "human", "note"])
def test_bookkeeping_shared_capture_carries_the_callers_kind(tmp_path, kind):
    import conductor_bookkeeping as B
    from test_conductor_bookkeeping_effects import EffectRuntime, journal_for, prepare
    runtime = EffectRuntime()
    journal = journal_for(prepare(runtime), tmp_path)
    kwargs = {} if kind == "log" else {"record_kind": kind}
    target = asyncio.run(B.capture_artifact(journal, "test birth", runtime=runtime, parent="[ap:PROG]",
                                            title="The original name", content="The original note.\n", **kwargs))
    captures = [p for f, v, p, _ in runtime.calls if (f, v) == ("anchor", "point.capture")]
    assert len(captures) == 1
    assert captures[0]["record_kind"] == kind and captures[0]["ap_id"] == "auto"
    assert runtime.notes[target][1] == "The original note.\n"


def test_step_names_receipt_socket_log_and_human_at_the_daemon(tmp_path):
    from test_oc_step import StepRuntime, execute, full_job, install, run_block, start_for
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    result = execute(runtime)
    assert result["outcome"] == "completed"
    captures = [p for f, v, p, _ in runtime.calls if (f, v) == ("anchor", "point.capture")]
    assert [p["record_kind"] for p in captures] == ["log", "socket", "log", "human"]
    assert all(p["ap_id"] == "auto" for p in captures)


@pytest.mark.parametrize("kind", ["audit", "spec", "consolidation"])
def test_next_create_forwards_the_authors_kind_without_guessing(tmp_path, kind):
    from test_oc_step import StepRuntime, execute, full_job, install, run_block, start_for
    runtime = StepRuntime(tmp_path)
    job = {**full_job(), "record_kind": kind}
    install(runtime, run_block(next=job, start=start_for()))
    result = execute(runtime)
    assert result["outcome"] == "completed"
    captures = [p for f, v, p, _ in runtime.calls if (f, v) == ("anchor", "point.capture")]
    assigned = [p for p in captures if p["name"] == job["title"]]
    assert len(assigned) == 1
    assert assigned[0]["record_kind"] == kind and assigned[0]["ap_id"] == "auto"


def test_handoff_names_report_human_log_and_working_note_at_the_daemon(tmp_path, monkeypatch):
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
    kinds = {p["name"]: p["record_kind"] for p in captures}
    assert any(name.startswith("Working note") and kind == "note" for name, kind in kinds.items())
    assert any(name.startswith("Conductor Report") and kind == "report" for name, kind in kinds.items())
    assert any(name.startswith("🗣️ For the human") and kind == "human" for name, kind in kinds.items())
    assert any(name.startswith("Conductor log") and kind == "log" for name, kind in kinds.items())
    assert kinds["🧹 Development artifacts"] == "note"
    assert all(p["ap_id"] == "auto" for p in captures)


@pytest.mark.parametrize("forklift", [False, True])
def test_fork_receipt_and_human_child_name_their_kinds(monkeypatch, tmp_path, forklift):
    import oc_seat
    from test_oc_seat_manager_fork import report_args
    daemon = Daemon()
    monkeypatch.setattr(oc_seat, "WorkflowyHTTP", lambda: daemon)

    async def dock(*args, **kwargs):
        return "[ap:PARENT]"

    monkeypatch.setattr(oc_seat, "receipt_dock", dock)
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda fork: ([], None))
    assert oc_seat.fork_receipt(title="The job", sid="ses_fork", forklift=forklift, session="999") == "[ap:BORN01]"
    assert daemon.calls[0][2]["record_kind"] == "socket" and daemon.calls[0][2]["ap_id"] == "auto"
    assert oc_seat.cmd_report(report_args(tmp_path, "Answer only.")) == 0
    captures = [p for f, v, p in daemon.calls if (f, v) == ("anchor", "point.capture")]
    assert [p["record_kind"] for p in captures] == ["socket", "human"]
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
    assert captures[0]["record_kind"] == "note" and captures[0]["ap_id"] == "auto"


def test_observer_program_pages_are_logs_but_the_master_index_stays_unchanged(observer_store):
    from test_claude_observer_recovery import SESSION_DOCK, WorkflowyFixture, observation, service
    daemon = WorkflowyFixture(observer_store)
    recovery = service(observer_store, daemon)
    original = recovery.stage("switch-1", [observation()], master_parent=SESSION_DOCK)
    asyncio.run(recovery.publish("switch-1"))
    captures = [p for f, v, p in daemon.calls if (f, v) == ("anchor", "point.capture")]
    assert len(captures) == 2
    program = next(p for p in captures if p["parent_handle"] == "[ap:PROG1]")
    master = next(p for p in captures if p["parent_handle"] == SESSION_DOCK)
    assert program["record_kind"] == "log" and "record_kind" not in master
    assert program["ap_id"] == original["pages"]["[ap:PROG1]"]["ap_id"]
    assert master["ap_id"] == original["pages"]["master"]["ap_id"]


def test_inbox_digest_creator_passes_log_and_auto_id(monkeypatch):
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
    assert params["record_kind"] == "log" and params["ap_id"] == "auto"
    assert "The original digest." in params["content"]


def test_find_socket_creator_passes_socket_and_auto_id(monkeypatch, tmp_path):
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
    assert params["record_kind"] == "socket" and params["ap_id"] == "auto"


def test_boom_nudge_socket_creator_passes_socket_and_auto_id(monkeypatch, tmp_path):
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
    assert [p["record_kind"] for _, _, p in daemon.calls] == ["socket", "socket"]
    assert all(p["ap_id"] == "auto" for _, _, p in daemon.calls)
    assert daemon.calls[1][2]["name"] == "🔬 Boom research · finish the deliverable"


def test_switchboard_return_note_creator_passes_note_and_auto_id(monkeypatch):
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
    assert captures[0]["record_kind"] == "note" and captures[0]["ap_id"] == "auto"


CREATE_CALLS = frozenset({
    ("anchor", "point.capture"),
    ("anchor", "dock.create"),
    ("node", "etch"),
    ("anchor", "point.assign_id"),
    ("anchor", "point.extract"),
    ("anchor", "point.promote"),
})

# Creators that write outside programs (Manager Session Docks, carry-forward
# archives, snapshot/export views), per RECON [ap:Z7QV0K].
OUTSIDE_PROGRAM_CREATORS = frozenset({
    "oc_session.py",
    "oc_carry_forward.py",
    "oc_sessions.py",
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


def _dict_expr_has_record_kind(expr: ast.expr) -> bool:
    for nested in ast.walk(expr):
        if isinstance(nested, ast.Dict):
            if any(isinstance(k, ast.Constant) and k.value == "record_kind" for k in nested.keys):
                return True
        elif isinstance(nested, ast.Call) and isinstance(nested.func, ast.Name) and nested.func.id == "dict":
            if any(kw.arg == "record_kind" for kw in nested.keywords):
                return True
    return False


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


def _name_payload_has_kind(name: str, scopes: list[ast.AST]) -> tuple[bool, bool]:
    for scope in reversed(scopes):
        dicts: list[ast.expr] = []
        mutated_kind = False
        for node in _iter_scope_body(scope):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == name and _is_dict_expr(node.value):
                        dicts.append(node.value)
                    elif (isinstance(target, ast.Subscript)
                          and isinstance(target.value, ast.Name) and target.value.id == name
                          and isinstance(target.slice, ast.Constant) and target.slice.value == "record_kind"):
                        mutated_kind = True
            elif isinstance(node, ast.AnnAssign):
                if (isinstance(node.target, ast.Name) and node.target.id == name
                        and node.value is not None and _is_dict_expr(node.value)):
                    dicts.append(node.value)
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                  and isinstance(node.func.value, ast.Name) and node.func.value.id == name):
                if (node.func.attr == "setdefault" and node.args
                        and isinstance(node.args[0], ast.Constant) and node.args[0].value == "record_kind"):
                    mutated_kind = True
                elif node.func.attr == "update":
                    if any(kw.arg == "record_kind" for kw in node.keywords):
                        mutated_kind = True
                    elif node.args and _dict_expr_has_record_kind(node.args[0]):
                        mutated_kind = True
        if dicts or mutated_kind:
            return True, mutated_kind or any(_dict_expr_has_record_kind(d) for d in dicts)
    return False, False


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
                    has_payload, has_kind = False, False
                elif _is_dict_expr(payload):
                    has_payload, has_kind = True, _dict_expr_has_record_kind(payload)
                elif isinstance(payload, ast.Name):
                    has_payload, has_kind = _name_payload_has_kind(payload.id, scopes)
                else:
                    has_payload, has_kind = False, False
                found.append({
                    "lineno": node.lineno,
                    "family": family,
                    "verb": verb,
                    "has_payload": has_payload,
                    "has_record_kind": has_kind,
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


def test_outside_program_creator_allowlist_is_exact():
    discovered = _discover_script_creates()
    missing = sorted(OUTSIDE_PROGRAM_CREATORS - set(discovered))
    assert not missing, f"Allowlisted outside-program creators no longer have discovered creates: {missing}"


def test_every_discovered_script_create_names_a_kind():
    discovered = _discover_script_creates()
    in_program = {rel: calls for rel, calls in discovered.items() if rel not in OUTSIDE_PROGRAM_CREATORS}
    assert in_program, "AST scan discovered no in-program Workflowy creators under scripts/."
    untyped = [
        (rel, call["lineno"], f"{call['family']}.{call['verb']}",
         "No create payload found." if not call["has_payload"] else "The creator omitted its record kind.")
        for rel, calls in sorted(in_program.items())
        for call in calls
        if not (call["has_payload"] and call["has_record_kind"])
    ]
    assert not untyped, f"Untyped Workflowy creates discovered under scripts/: {untyped}"


def test_ast_create_scanner_catches_all_six_untyped_verbs_and_isolates_scopes():
    samples = [
        ("anchor", "point.capture", 'wf.call("anchor", "point.capture", {"parent_handle": p})'),
        ("anchor", "dock.create", 'jcall(wf, "anchor", "dock.create", {"topic": "T"})'),
        ("node", "etch", 'wf.call("node", "etch", {"parent_handle": p, "nodes": []})'),
        ("anchor", "point.assign_id", 'wf.call("anchor", "point.assign_id", {"node_handle": p, "ap_id": "auto"})'),
        ("anchor", "point.extract", 'wf.call("anchor", "point.extract", {"source_handle": p})'),
        ("anchor", "point.promote", 'wf.call("anchor", "point.promote", {"items": []})'),
        ("anchor", "point.capture", 'keyed(family="anchor", verb="point.capture", params={"parent_handle": p})'),
    ]
    for family, verb, snippet in samples:
        hits = _scan_tree_creates(ast.parse(snippet))
        assert len(hits) == 1, snippet
        assert (hits[0]["family"], hits[0]["verb"], hits[0]["has_record_kind"]) == (family, verb, False), snippet

    # A record_kind in one function's `params` must never mask an untyped `params` in another function.
    scoped = (
        "def ok(wf, p):\n"
        '    params = {"parent_handle": p, "record_kind": "note"}\n'
        '    wf.call("anchor", "point.capture", params)\n'
        "def bad(wf, p):\n"
        '    params = {"parent_handle": p}\n'
        '    wf.call("anchor", "point.capture", params)\n'
    )
    hits = _scan_tree_creates(ast.parse(scoped))
    assert [h["has_record_kind"] for h in hits] == [True, False]
