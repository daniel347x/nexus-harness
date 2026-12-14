"""Program identity stays an AP handle through handoff preview and execution owners."""
import asyncio
import copy
import json
from types import SimpleNamespace
from types import MethodType

import pytest

import conductor_bookkeeping as B
from test_conductor_bookkeeping_forms import handoff_request
from test_handoff_kind_lookup import P, STATE, UUID, kind_runtime

PREDECESSOR = "cc-00000000-0000-4000-8000-000000000002"
SUCCESSOR = "cc-00000000-0000-4000-8000-000000000003"
REAL_PROGRAM = "[ap:IDPATH]"


def preview_runtime(monkeypatch, tmp_path, kind):
    runtime = kind_runtime(monkeypatch, kind)
    runtime.journal_directory = tmp_path / "journal"
    runtime.now = lambda: "2026-12-14T00:00:00Z"
    runtime.preview_programs = []
    row = {"number": 2, "session": PREDECESSOR, "opencode_session_id": PREDECESSOR, "state": "running"}
    monkeypatch.setattr(B, "_room_tenures", lambda program: [copy.deepcopy(row)])

    async def preview(program, successor=None):
        runtime.preview_programs.append(program)
        return {"raw_exit": 0, "output": "The existing launch owner accepted the preview.",
                "predecessor": {"number": 2, "session_id": PREDECESSOR}}

    runtime.plan_self_resume = preview
    return runtime


@pytest.mark.parametrize("kind", ["quick", "full"])
@pytest.mark.parametrize("caller", [P, UUID, UUID[:8]])
def test_handoff_preview_and_journal_use_the_caller_handle(monkeypatch, tmp_path, kind, caller):
    runtime = preview_runtime(monkeypatch, tmp_path, kind)
    request = handoff_request(session_number=2, next_reads=[])
    plan = asyncio.run(B.plan_handoff(caller, request, runtime=runtime))
    assert plan["context"]["root"]["ap_id"] == UUID
    assert plan["program"] == P
    assert runtime.preview_programs == [P]
    journal = B.OperationJournal(plan, directory=runtime.journal_directory)
    assert journal.program == P
    assert journal.identity[0] == UUID  # The Workflowy node UUID still owns the operation identity.
    assert journal.program_directory == runtime.journal_directory / "X"
    assert not runtime.journal_directory.exists()
    assert plan["startup_facts"]["program"] == P
    assert plan["registry_link"]["program"] == P
    assert plan["handoff"]["resume_sentence"].endswith(P + ".")


@pytest.mark.parametrize("kind", ["quick", "full"])
def test_existing_ap_keyed_input_keeps_its_journal_directory(monkeypatch, tmp_path, kind):
    runtime = preview_runtime(monkeypatch, tmp_path, kind)
    plan = asyncio.run(B.plan_handoff(P, handoff_request(session_number=2, next_reads=[]), runtime=runtime))
    old_plan = copy.deepcopy(plan)
    old_plan["context"].pop("program")
    old_plan["context"]["root"]["ap_id"] = P
    old = B.OperationJournal(old_plan, directory=runtime.journal_directory)
    old.initialize()
    saved_input = old.input_path.read_bytes()
    current = B.OperationJournal(plan, directory=runtime.journal_directory)
    assert current.program == P
    assert current.identity == old.identity
    assert current.directory == old.directory
    current.initialize()
    assert current.input_path.read_bytes() == saved_input
    assert current.plan["program"] == P


@pytest.mark.parametrize("kind", ["quick", "full"])
def test_returned_observation_passes_the_plan_program_not_the_root_uuid(monkeypatch, kind):
    root, child = B._scry_rows({
        "root": {"id": UUID, "name": f"{P} Program", "note": "", "children": [
            {"id": "socket-uuid", "ap_id": STATE, "name": f"{STATE} Result", "note": ""},
        ]},
    })
    seen = []

    def evidence(target, *, program):
        seen.append((target, program))
        return None

    monkeypatch.setattr(B, "seat_return_evidence", evidence)
    value = {"in_flight": [{"socket": STATE, "session_id": "cc-worker"}]} if kind == "full" else {
        "active_socket": STATE, "worker_sessions": ["cc-worker"],
    }
    plan = {"program": P, "context": {"program": P, "root": root,
                                    "tree": {"root": UUID, "nodes": [root, child]}},
            "state": {"kind": kind, "value": value}}
    runtime = SimpleNamespace()
    asyncio.run(B.BookkeepingRuntime.returned_observation(runtime, {"socket": STATE}, plan=plan))
    assert seen == [("cc-worker", P)]


def execution_world(monkeypatch, tmp_path, kind):
    """Use the bounded Workflowy double with real stores, valid session IDs and native owner fakes."""
    import conductor_fence
    import oc_receipt
    import test_engine_bookkeeping as W
    from engine.alloc import Allocator
    from engine.meta import Meta
    from engine.prog import ProgRecords
    from engine.prog.bookkeeping import Bookkeeping, render_conductor_state
    from engine.room import Room
    from engine.seats import Seats, tenures as seat_tenures
    from engine.store import FILE_NAME, Store
    from fixtures.w1_fixtures import make_card1, make_meta_store
    from test_conductor_bookkeeping_forms import fenced

    program = REAL_PROGRAM
    monkeypatch.setattr(W, "P", program)
    engine_dir = tmp_path / "engine"
    engine_dir.mkdir()
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine_dir))
    initial = make_meta_store(
        sessions=[make_card1(PREDECESSOR, phase="done", program=program, role="conductor", lifetime_class="conductor")],
        programs=[{"handle": program, "name": "Handoff identity acceptance", "kind": kind}], now=W.NOW,
    )
    ProgRecords.ensure(initial)
    ProgRecords(initial).mark_migrated(at=W.NOW)
    Bookkeeping.ensure(initial)
    W._mark(initial)
    if kind == "full":
        W._seed_state(initial, program=program, state_extra_json=json.dumps({"stage_configuration": "[ap:POLICY]"}))
    Allocator(initial).set_policy(program, source="seed", updated_by="fixture")
    seat_tenures.bind(initial, Seats(initial).roles, scope=f"program:{program}", role="conductor",
                     to=PREDECESSOR, number=3, source="launch", now=W.NOW + 3)
    path = engine_dir / FILE_NAME
    initial.backup(path)
    initial.close()
    store = Store.open(path)
    wf = W.CountingWorkflowy()
    room = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: W.NOW), clock=lambda: W.NOW)
    runtime = B.BookkeepingRuntime(wf, journal_directory=tmp_path / "bookkeeping")
    runtime.store, runtime.room = store, room
    runtime.bookkeeping = Bookkeeping(store, clock=lambda: W.NOW, base_dir=tmp_path / "bookkeeping")
    runtime.now = W._iso
    if kind == "full":
        baton = Bookkeeping.get_baton(store, program)
        note, digest = render_conductor_state(baton, [])
        wf.rows[W.STATE]["note"] = note
        with store.write("prog") as tx:
            tx.execute("UPDATE prog_conductor_state SET last_rendered_sha256=? WHERE program=?", (digest, program))
    env = SimpleNamespace(cb=B, store=store, wf=wf, room=room, runtime=runtime, program=program)
    env.program_calls = []
    original_key, original_scry, original_call = env.wf.key, env.wf._scry, env.wf.call

    def key(handle):
        return original_key(program if handle in (UUID, UUID[:8]) else handle)

    def scry(handle, depth=None):
        reply = original_scry(handle, depth)

        def rewrite(row):
            if row["id"] == program:
                row.update(id=UUID, uuid=UUID, ap_id=UUID)
            for field in ("parent", "parent_id"):
                if row.get(field) == program:
                    row[field] = UUID
            for child in row.get("children", []):
                rewrite(child)

        rewrite(reply["root"])
        return reply

    async def call(family, verb, params, **kwargs):
        if verb == "resolve" and params.get("node_handle") in (program, UUID, UUID[:8]):
            return {"success": True, "uuid": UUID, "ap_id": program}
        return await original_call(family, verb, params, **kwargs)

    monkeypatch.setattr(env.wf, "key", key)
    monkeypatch.setattr(env.wf, "_scry", scry)
    monkeypatch.setattr(env.wf, "call", call)

    def owner_program(owner, value):
        env.program_calls.append((owner, value))
        assert value == program, f"{owner} must receive the caller's AP handle."

    monkeypatch.setattr(conductor_fence, "require_conductor_hold", lambda program: owner_program("hold", program))
    original_tenures = B._room_tenures

    def tenures(program):
        owner_program("tenures", program)
        return original_tenures(program)

    monkeypatch.setattr(B, "_room_tenures", tenures)
    async def card(program, value, *, journal):
        owner_program("card", program)
        return {"written": True}

    async def preview(program, successor=None):
        owner_program("preview", program)
        return {"raw_exit": 0, "output": "The launch owner's read-only preview.",
                "predecessor": {"number": 3, "session_id": PREDECESSOR}}

    async def no_extra_native_gate(*args, **kwargs):
        raise AssertionError("A conclusive owner receipt already proves ignition and binding.")

    async def subprocess(*words, stdout, stderr):
        assert words[2] == "launch"
        owner_program("successor launch", words[3])
        assert "--self-resume" in words and "--handoff-facts-file" in words
        seat_tenures.bind(store, Seats(store).roles, scope=f"program:{program}", role="conductor",
                         to=SUCCESSOR, number=4, source="launch", now=W.NOW + 4)
        line = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", session=SUCCESSOR, agent="conductor", root=program, row=4,
            allocation="created", ignited=True, bound=True))
        stdout.write((line + "\n").encode())

        async def wait():
            return 0

        return SimpleNamespace(pid=12345, wait=wait)

    monkeypatch.setattr(env.runtime, "write_card", card)
    monkeypatch.setattr(env.runtime, "plan_self_resume", preview)
    monkeypatch.setattr(env.runtime, "_handoff_native_evidence", no_extra_native_gate)
    monkeypatch.setattr(env.runtime, "launch_handoff", MethodType(B.BookkeepingRuntime.launch_handoff, env.runtime))
    monkeypatch.setattr(B.asyncio, "create_subprocess_exec", subprocess)

    if kind == "quick":
        env.wf.rows[program]["note"] = fenced({
            "program_interface": {
                "schema_version": 1,
                "sessions": [{"number": 3, "opencode_session_id": PREDECESSOR, "state": "running", "report": None}],
            },
            "policy": {"profile": "quick"},
            "quick_state": {"version": 1, "state": "running", "next_step": "Collect the current worker."},
        })
    return env, W, owner_program


@pytest.mark.parametrize("kind", ["quick", "full"])
def test_real_handoff_orchestration_keeps_the_ap_handle_through_binding(monkeypatch, tmp_path, kind):
    env, W, owner_program = execution_world(monkeypatch, tmp_path, kind)
    program = env.program
    original_close = env.runtime.close_handoff_row

    async def close(program, number, report, *, journal):
        owner_program("registry close", program)
        return await original_close(program, number, report, journal=journal)

    monkeypatch.setattr(env.runtime, "close_handoff_row", close)
    try:
        request = W._request(env, operation="handoff-identity")
        plan = asyncio.run(B.plan_handoff(program, request, runtime=env.runtime))
        assert plan["context"]["root"]["ap_id"] == UUID
        assert plan["program"] == program
        result = asyncio.run(B.execute_handoff(program, request, runtime=env.runtime))
        assert result["outcome"] == "completed", result.get("pending")
        assert result["program"] == program
        assert result["identity"][0] == UUID
        assert result["successor"]["status"] == "bound"
        assert result["successor"]["target"] == SUCCESSOR
        assert result["successor"]["native_evidence"]["owner_receipt"] is True
        assert ("successor launch", program) in env.program_calls
        assert ("card", program) in env.program_calls
        assert ("hold", program) in env.program_calls
        rows = [dict(row) for row in env.store.read(
            "SELECT scope, number, state, report_ap FROM seats_tenures WHERE scope=? ORDER BY number",
            (f"program:{program}",))]
        assert [row["number"] for row in rows] == [3, 4]
        assert rows[0]["state"] == "ended" and rows[1]["state"] == "open"
        assert rows[0]["report_ap"] == result["produce"]["report"]
        if kind == "quick":
            assert ("registry close", program) in env.program_calls
        path = tmp_path / "bookkeeping" / "IDPATH" / B._digest(result["identity"]) / "journal.json"
        assert json.loads(path.read_text())["program"] == program
    finally:
        env.store.close()


@pytest.mark.parametrize("kind", ["quick", "full"])
def test_registry_adapters_receive_the_journal_program(monkeypatch, tmp_path, kind):
    import oc_registry
    from engine.room import Room
    from engine.seats import mirror

    runtime = preview_runtime(monkeypatch, tmp_path, kind)
    plan = asyncio.run(B.plan_handoff(P, handoff_request(session_number=2, next_reads=[]), runtime=runtime))
    journal = B.OperationJournal(plan, directory=runtime.journal_directory)
    calls = []

    async def activate(wf, program, number):
        calls.append(("activate", program, number))
        return {"activated": number}

    class Commands:
        store = SimpleNamespace(close=lambda: None)

        def tenure(self, program, number, **kwargs):
            calls.append(("close tenure read", program, number))
            return {"ok": True, "data": {"tenure_state": "ended", "version": 1, "report_ap": None}}

    async def sync(wf, program, rows):
        calls.append(("close mirror", program, 2))

    monkeypatch.setattr(oc_registry, "activate", activate)
    monkeypatch.setattr(Room, "open_commands", classmethod(lambda cls: Commands()))
    monkeypatch.setattr(mirror, "_sync_root_mirror_async", sync)
    asyncio.run(B.BookkeepingRuntime.activate_handoff_row(runtime, journal.program, 2, journal=journal))
    asyncio.run(B.BookkeepingRuntime.close_handoff_row(runtime, journal.program, 2, None, journal=journal))
    assert calls == [("activate", P, 2), ("close tenure read", P, 2), ("close mirror", P, 2)]


@pytest.mark.parametrize("kind", ["quick", "full"])
@pytest.mark.parametrize("mode", ["create", "existing", "none"])
def test_step_carries_the_resolved_program_to_commands_and_owners(monkeypatch, kind, mode):
    from test_conductor_bookkeeping_forms import QUICK, ReadRuntime, fenced, page, run_block

    runtime = ReadRuntime(quick=kind == "quick")
    runtime.notes = {
        handle.replace("[ap:PROG]", P): (name.replace("[ap:PROG]", P), note.replace("[ap:PROG]", P))
        for handle, (name, note) in runtime.notes.items()
    }
    original_call = runtime.call

    async def call(family, verb, params, **kwargs):
        if verb == "resolve" and params.get("node_handle") in (UUID, UUID[:8], P):
            return {"success": True, "uuid": UUID, "ap_id": P}
        return await original_call(family, verb, params, **kwargs)

    async def inventory(program):
        return {"root": UUID, "nodes": [
            {"id": UUID if handle == P else handle, "ap_id": UUID if handle == P else handle,
             "parent": None if handle == P else UUID, "name": name, "note": note}
            for handle, (name, note) in runtime.notes.items()
        ]}

    owner_programs = []

    async def adopted(program):
        owner_programs.append(program)
        return False

    refs_seen = []
    compile_start = B.compile_start

    def compile_with_program(start, refs):
        refs_seen.append(refs["program"])
        return compile_start(start, refs)

    monkeypatch.setattr(runtime, "call", call)
    monkeypatch.setattr(runtime, "inventory", inventory)
    monkeypatch.setattr(runtime, "return_loop_enabled", adopted, raising=False)
    monkeypatch.setattr(B, "compile_start", compile_with_program)
    monkeypatch.setattr(B, "_start_history", lambda *args: {
        "history_status": "ok", "permitted": True, "inputs": [],
    })
    if mode == "none":
        job = {"mode": "none"}
        start = {"command": "relay.resume", "argv": ["--series", "[ap:SERIES]", "--ruling", "$page"]}
    else:
        job = {"mode": "existing", "form": "quick", "handle": "[ap:OLD]"} if mode == "existing" else {
            "mode": "create", "form": "quick", "parent": UUID, "title": "Next worker", "node_type": "ordinary", "tags": [],
        }
        runtime.notes["[ap:OLD]"] = "[ap:OLD] Worker prompt", QUICK
        start = {"command": "seat.quick", "argv": [
            "--agent", "quick-sol61-high", "--socket", "$socket", "--program", "$program", "--no-wait",
        ]}
    run = run_block(program=UUID[:8], scope=UUID, next=job, start=start)
    header = fenced({"conductor_return": {"schema_version": 1, "program": UUID[:8], "operation": run["id"]}})
    runtime.notes["[ap:PAGE]"] = f"[ap:PAGE] Conductor return · {run['id']}", page(run, header=header)
    plan = asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
    assert plan["program"] == P
    assert plan["input"]["run"]["program"] == UUID[:8]
    assert refs_seen == [P]
    assert owner_programs == [P]
    if mode != "none":
        argv = plan["jobs"][0]["compiled_start"]["argv"]
        assert argv[argv.index("--program") + 1] == P
