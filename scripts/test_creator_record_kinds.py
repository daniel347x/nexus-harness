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

    async def call(self, family, verb, params):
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
    monkeypatch.setattr(oc_quick, "star_new_program", lambda *args: None)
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
    assert events[0][0:2] == ("card", 2)
    assert daemon.calls[2][2]["content"] == "The original job.\n"
    assert all(p["ap_id"] == "auto" for _, v, p in daemon.calls if v != "dock.create")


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
    runtime = HandoffRuntime(tmp_path)
    read_note = runtime.read_note

    async def framed_read(handle):
        name, note = await read_note(handle)
        return name, "\n" + note

    monkeypatch.setattr(runtime, "read_note", framed_read)
    del runtime.notes["[ap:ARTIFACTS]"]
    del runtime.parents["[ap:ARTIFACTS]"]
    request = request_for(runtime)
    request["chat_only_notes"] = [{"class": "fact", "speaker": "Conductor", "time": "2026-12-01T06:00:00Z",
                                   "text": "The original supporting fact.", "at": "[ap:PROG]"}]
    request["development_artifacts"] = [{"root": "/tmp/opencode/record-kind-fixture",
                                         "needs": "The next worker.", "release": "At integration."}]
    result = execute(runtime, request)
    assert result["outcome"] == "completed", result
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
    assert oc_seat.fork_receipt(title="The job", sid="ses_fork", forklift=forklift, session="999") == "[ap:BORN01]"
    assert daemon.calls[0][2]["record_kind"] == "socket" and daemon.calls[0][2]["ap_id"] == "auto"
    report = "ROUTE: answer\n\nFor the human →\n\nPrograms:\n- none · No program was needed.\n"
    assert oc_seat.cmd_report(report_args(tmp_path, report)) == 0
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


# These are concrete program-record creators, not a generic call router. The
# census supplements the runtime checks and catches a newly added untyped door.
# oc_view_answer.py and oc_view_find.py delegate socket capture to
# oc_view_research._capture_socket, covered via oc_view_research.py here.
CREATE_FILES = [
    "oc_quick.py", "oc_steer.py", "oc_html.py", "oc_registry.py", "oc_relay.py", "oc_seal.py", "oc_seat.py",
    "oc_archive_cut.py", "oc_optimizer.py", "oc_view_research.py",
    "oc_view_run.py", "oc_runon_alert.py", "oc_inbox_agent.py",
    "program_cards.py", "engine/seats/handover.py", "engine/switchboard/mirror.py",
    "conductor_bookkeeping.py", "claude_headless/observer_recovery.py",
]


@pytest.mark.parametrize("filename", CREATE_FILES)
def test_every_concrete_create_payload_names_a_kind(filename):
    tree = ast.parse((HERE / filename).read_text())
    assignments = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assignments.setdefault(target.id, []).append(node.value)
    seen = 0
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or len(call.args) < 3:
            continue
        offset = 0 if isinstance(call.args[0], ast.Constant) else 1
        if len(call.args) < offset + 3 or not (
                isinstance(call.args[offset], ast.Constant) and isinstance(call.args[offset + 1], ast.Constant)):
            continue
        if (call.args[offset].value, call.args[offset + 1].value) not in {
                ("anchor", "point.capture"), ("anchor", "dock.create"), ("anchor", "point.assign_id"), ("node", "etch")}:
            continue
        payload = call.args[offset + 2]
        candidates = [payload] if isinstance(payload, ast.Dict) else assignments.get(getattr(payload, "id", None), [])
        assert candidates, (filename, call.lineno, "No create payload found.")
        assert any("record_kind" in [k.value for k in nested.keys if isinstance(k, ast.Constant)]
                   for p in candidates for nested in ast.walk(p) if isinstance(nested, ast.Dict)), (
            filename, call.lineno, "The creator omitted its record kind.")
        seen += 1
    # capture_artifact persists its params through keyed_effect, whose arguments
    # are keywords; check that dictionary too, without inventing another writer.
    if filename == "conductor_bookkeeping.py":
        assert any("record_kind" in [k.value for k in p.keys if isinstance(k, ast.Constant)]
                   for p in assignments["params"])
    else:
        assert seen, filename
