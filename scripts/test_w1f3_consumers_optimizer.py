"""Immutable W1-F3 rev 2 §9.1, P6/P6b: real consumers of one Room.

Workflowy transports and native diagnostic records are fixtures. Room opens real
read-only SQLite connections. No consumer result, timeout helper or lifecycle
predicate is replaced. Archive/export quick-policy callers remain Q2's deferred
scope; explicit diagnostic host context remains supported (Q4).
"""
import asyncio
from copy import deepcopy
import inspect
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest
import yaml

from engine.meta import Meta, index, rules
from engine.room import Room
from engine.store import Store
from fixtures.w1_fixtures import T0, make_card1, make_meta_store


P, SC = "[ap:PROG01]", "[ap:STAGE1]"
CC = "cc-00000000-0000-4000-8000-000000000001"
AGY = "agy-00000000-0000-4000-8000-000000000002"
SCRIPTS = Path(__file__).resolve().parent
ROOT_NOTE = (
    "```yaml\nprogram_interface:\n  schema_version: 1\n  seed:\n"
    "    stage_configuration: {handle: \"[ap:PROG01]\", revision: 1}\n  sessions: []\n```\n"
    "```yaml\npolicy:\n  program: \"[ap:PROG01]\"\n  profile: minimal\n"
    "  seed_stub: true\n  accepted: null\n  job: \"[ap:JOB001]\"\n"
    "  tests: stale tests\n  maps: [\"[ap:OLDMAP]\"]\n  demand: {shape: one}\n```\n")
POLICY = {"profile": "full", "tests": {"protocol": "live tests"}, "maps": ["[ap:MAP001]"],
          "references": ["[ap:REF001]"], "other_sources": ["[ap:REF002]"],
          "cast": [{"role": "implementer", "agent": "quick-sol61-low"}], "demand": {"shape": "full"}}


class Notes:
    """Only external document I/O; a title search is an observable failure."""
    def __init__(self):
        self.notes = {P: ROOT_NOTE, SC: "```yaml\nstage_configuration:\n" +
                      "\n".join("  " + line for line in yaml.safe_dump(POLICY).splitlines()) + "\n```\n"}
        self.reads = []
    async def __aenter__(self):
        return self
    async def __aexit__(self, *args):
        return False
    async def read_note(self, handle):
        self.reads.append(handle)
        return handle + " Program", self.notes[handle]
    async def read_note_text(self, handle):
        name, note = await self.read_note(handle)
        return name + "\n" + note
    async def children(self, handle):
        return []
    async def call(self, family, verb, params):
        if "search" in verb:
            pytest.fail("A policy consumer performed a Workflowy title search")
        if verb == "read":
            return await self.read_note_text(params["node_handle"])
        if verb in ("scry", "export"):
            return json.dumps({"nodes": []})
        raise AssertionError(f"Unexpected external read: {family}.{verb}")


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "engine.sqlite3"
    cards = []
    for sid, source in ((CC, "claude_host"), (AGY, "neon_host")):
        card = make_card1(sid, phase="running", lifetime_class="manager", role="Manager",
                          labels={"kind": "manager", "manager_session": "[ap:MGR001]"})
        card["context"] = {"state": "measured", "generation": 1, "occupancy_tokens": 12345,
                           "window_tokens": 200000, "measured_at": T0, "model": "fixture model",
                           "message_id": "message-1", "source": source, "reason": None}
        card["labels"]["prompt_drift"] = "override skipped, worker-only marker"
        cards.append(card)
    seed = make_meta_store(
        sessions=[*cards, make_card1("ses_running", phase="running", program=P)],
        programs=[{"handle": P, "kind": "full", "name": "Fixture program", "status": "running"}])
    # The old schema cannot hold the new cache. The consumer still executes on
    # that old pin and exposes its stale root/seed behavior rather than a mock.
    if hasattr(index, "upsert_program_policy"):
        with seed.write("meta") as tx:
            index.upsert_program_policy(
                tx, handle=P, core="PROG01", kind="full", stage_config_handle=SC, policy_source="stage_config",
                policy_json=POLICY, policy_coverage="ok", policy_revision="fixture revision",
                superseded_root_policy=1, policy_as_of=T0, policy_last_error=None, now=T0)
    seed.backup(path)
    seed.close()
    writer = Store.open(path)
    opened = []
    real_open = Room.open.__func__
    def open_room(cls, requested=None):
        room = real_open(cls, path)
        room.meta = Meta(room.store, feeds={}, clock=lambda: T0)
        room.clock = lambda: T0
        opened.append(room.store)
        return room
    monkeypatch.setattr(Room, "open", classmethod(open_room))
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    import oc_common
    notes = Notes()
    monkeypatch.setattr(oc_common, "Workflowy", lambda *a, **kw: notes)
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda *a, **kw: notes)
    async def children(wf, handle):
        return {}, []
    monkeypatch.setattr(oc_common, "cached_children", children)
    try:
        yield SimpleNamespace(writer=writer, path=path, cards=cards, notes=notes)
    finally:
        for store in opened:
            store.close()
        writer.close()


def test_groups_3_to_7_consumers_use_room_policy_and_programs(database, monkeypatch):
    """§6.1.4: a self-pointing historical seed cannot override the live cache."""
    import oc_allocator_compile
    import oc_allocator_statements
    import oc_engage
    import oc_optimizer
    import oc_running
    import oc_seat
    import oc_view
    import oc_view_sources
    import oc_view_story
    from oc_archive_inventory import HandleIndex

    notes = database.notes
    rows = [
        {"id": "root", "name": P + " Program", "ap_id": P, "note": ROOT_NOTE, "parent_id": None},
        {"id": "stage", "name": SC + " StageConfiguration", "ap_id": SC,
         "note": notes.notes[SC], "parent_id": "root"},
    ]
    packet = {"program": "root", "handle": P, "items": [
        {"class": "program", "id": "root", "text": ROOT_NOTE, "full": True}]}
    parsed, handle = asyncio.run(oc_view_sources._stage_source(packet, notes, HandleIndex(rows), []))
    assert handle == SC, "Other-sources selection still treats the seed root as active policy"
    assert "[ap:REF001]" in json.dumps(parsed)
    room = Room.open()
    try:
        policy_data = room.policy(P)["data"]
        program = room.program(P, index_only=True)["data"]
    finally:
        room.store.close()
    # Rev 2 explicitly permits pure selection adapters instead of I/O in
    # select_sources. Use whichever of the two named input seams it exposes.
    signature = inspect.signature(oc_view_story.select_sources)
    kwargs = {}
    if "program_kind" in signature.parameters:
        kwargs["program_kind"] = program["kind"]
    if "policy_data" in signature.parameters:
        kwargs["policy_data"] = policy_data
    selected = oc_view_story.select_sources(rows, {}, **kwargs)
    assert any(item["class"] == "stage" and item["id"] == "stage" for item in selected["inventory"])
    assert not selected.get("quick"), "A born-full job seed is not a quick program"
    signature = inspect.signature(oc_view.program_records)
    kwargs = {}
    if "program" in signature.parameters:
        kwargs["program"] = P
    if "policy_data" in signature.parameters:
        kwargs["policy_data"] = policy_data
    text = oc_view.program_records(ROOT_NOTE, **kwargs)
    assert "StageConfiguration " + SC in text
    statements = asyncio.run(oc_allocator_statements._program(notes, P, running={"sessions": []}))
    assert statements["policy"] == POLICY
    assert any(row.get("agent") == "quick-sol61-low" for row in statements["cast"])
    assert "[ap:PROG01]" in notes.reads  # The real non-policy registry read is still permitted.
    demand, error = oc_allocator_compile.resolve_demand(
        {"program": P}, {"policy": POLICY, "demand": {"section": {"shape": "one"}}}, "fixture program")
    assert error is None and demand["shape"] == "full", "There must not be a second demand precedence"
    records = asyncio.run(oc_optimizer._records(P))
    assert records["stage"] == SC and records["tests"] == POLICY["tests"]
    assert records["maps"] == POLICY["maps"]
    import oc_seal_status
    async def external_root(wf, handle):
        return {"id": "root", "name": P + " Program #prog-root", "note": ROOT_NOTE,
                "archived": False, "error": None}
    async def external_card(wf, root, core):
        return {"parts": None, "source": "none", "error": None}
    async def not_sealed(*args, **kwargs):
        return "not_sealed", "fixture program has no seal"
    monkeypatch.setattr(oc_seal_status, "read_root", external_root)
    monkeypatch.setattr(oc_seal_status, "sealed_now", not_sealed)
    monkeypatch.setattr(oc_engage, "read_card", external_card)
    look = asyncio.run(oc_engage.read_program(notes, P))
    assert look["error"] is None and look["kind"] == "full"
    assert look["job"] is None, "Engage still borrowed the job field from superseded root policy"
    assert not hasattr(oc_seat, "program_quick_maps") and not hasattr(oc_seat, "root_policy_maps")
    assert not hasattr(oc_running, "read_running_roots")

    # Ordinary engagement context uses the same card/1 payload, not a live RPC.
    import oc_backend
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **kw: pytest.fail("Engage made a host context call"))
    for card in database.cards:
        reading, why = oc_engage.Rooms().reading({"id": card["id"]})
        assert reading is not None, why
        assert reading["used"] == 12345
    # These are exact negative postconditions, not new archive/export requirements.
    for module in ("oc_peek.py", "oc_meta.py"):
        assert "quick_policy(" not in (SCRIPTS / module).read_text(encoding="utf-8")


def test_optimizer_running_programs_direct_sqlite_and_call_bounded_exit(database, monkeypatch):
    """§6.5.2: a SQLite read stays on its calling thread; a timed-out RPC exits."""
    import oc_optimizer

    started = []
    original_start = threading.Thread.start
    def track_start(thread):
        started.append(thread)
        return original_start(thread)
    monkeypatch.setattr(threading.Thread, "start", track_start)
    handles, error = oc_optimizer.running_programs()
    assert error is None and P in handles
    assert started == [], "Local Room.programs must not be handed to any thread"
    assert not hasattr(oc_optimizer, "_bounded")
    assert "ThreadPoolExecutor" not in Path(oc_optimizer.__file__).read_text(encoding="utf-8")
    monkeypatch.setattr(threading.Thread, "start", original_start)
    code = """
import sys, threading, time
sys.path.insert(0, sys.argv[1])
import oc_common, oc_optimizer
from engine.room import Room
for operation in ('helper', 'fleet'):
    def blocked():
        threading.Event().wait(30)
    try:
        if operation == 'helper':
            oc_common.call_bounded(blocked, .02)
        else:
            class QuietStore:
                def close(self):
                    pass
            class SlowRoom:
                store = QuietStore()
                def session(self, *args, **kwargs):
                    return blocked()
            Room.open = classmethod(lambda cls: SlowRoom())
            oc_optimizer.META_READ_S = .02
            oc_optimizer._fleet_busy('cc-00000000-0000-4000-8000-000000000001')
    except TimeoutError:
        continue
    raise AssertionError('The blocked call did not time out')
print('Both timeouts returned; exiting without waiting for their daemon threads')
"""
    at = time.monotonic()
    process = subprocess.Popen([sys.executable, "-c", code, str(SCRIPTS)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        stdout, stderr = process.communicate(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        stdout, stderr = process.communicate()
        pytest.fail("Timed-out optimizer work held Python atexit open: " + stderr)
    assert process.returncode == 0, stderr
    assert time.monotonic() - at < 2
    assert "Both timeouts returned" in stdout
    # Holder attribution is an additive projection, not an optimizer-side inference.
    from engine.alloc import Allocator
    Allocator(database.writer).set_policy(P, source="seed", updated_by="fixture")
    from engine.seats import tenures as seated
    from fixtures.w1_fixtures import put_tenures
    seated.ensure(database.writer)
    with database.writer.write("seats") as tx:
        put_tenures(tx, P, [{"number": 1, "session": AGY}])
    facts = oc_optimizer.program_facts(P)
    assert facts["conductor"] is not None and "unknown_reason" in facts["conductor"]


def test_cli_prompt_drift_and_context_room_parity_claude_neon_managers_engage(database, monkeypatch):
    """§6.6.5: symmetric neutral copy, no ordinary private context read."""
    import oc_agy
    import oc_backend
    import oc_claude
    import oc_client
    import oc_engage
    import oc_managers
    from seat_turn import TurnEnd

    records = {}
    for card in database.cards:
        sid = card["id"]
        records[sid] = {
            "execution_id": sid, "native_uuid": sid[3:] if sid.startswith("cc-") else sid[4:],
            "host_uuid": sid[4:], "generation": 1, "role": "Manager",
            "owner": "host" if sid.startswith("cc-") else "owned", "state": "ready",
            "labels": {"kind": "manager", "manager_session": "[ap:MGR001]"},
            "first_launched_at": T0, "last_activity_at": T0, "pending_message_uuids": [],
            "choices": {"verified": True}, "primary_turn_open": False,
        }
    calls = []
    class Host:
        def call(self, method, **kwargs):
            calls.append((method, kwargs))
            if method == "antigravity" and kwargs.get("operation") == "context":
                return {"ok": True, "occupancy": 888, "reported_window": 1048576}
            if method == "escalations":
                return []
            return {}
    host = Host()
    def context_rpc(*args, **kwargs):
        calls.append(("private Claude context", kwargs))
        return {"ok": False, "reason": "private context must not be used"}
    monkeypatch.setattr(oc_claude, "context_report", context_rpc)
    monkeypatch.setattr(oc_claude, "selected_account", lambda: None)
    monkeypatch.setattr(oc_claude, "_escalation_lines", lambda *a, **kw: [])
    for sid, module in ((CC, oc_claude), (AGY, oc_agy)):
        lines = []
        turn = TurnEnd("done", evidence={"record": records[sid], "receipt": None, "recovery": None})
        module.info(sid, turn=turn, host=host, out=lines.append)
        text = "\n".join(lines)
        assert "DOCTRINE DRIFT at launch (skipped prompt overrides or worker-only marker faults)" in text
        assert "override skipped" in text and "worker-only marker" in text
        assert "12,345" in text or "12345" in text
    assert not [method for method, params in calls if method == "private Claude context" or
                (method == "antigravity" and params.get("operation") == "context")]
    calls.clear()
    oc_agy.info(AGY, turn=TurnEnd("done", evidence={"record": records[AGY]}),
                host=host, diagnostics=True, out=lambda line: None)
    assert any(method == "antigravity" and params.get("operation") == "context" for method, params in calls)

    monkeypatch.setattr(oc_managers, "_pane_readers", lambda notes: ({}, lambda record: None, {}))
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **kw: host)
    monkeypatch.setattr(oc_agy, "select", lambda *a, **kw: [records[AGY]])
    monkeypatch.setattr(oc_client, "oc_list", lambda *a, **kw: [])
    conversations, _, notes = oc_managers.read_conversations(records=[records[CC]])
    for sid in (CC, AGY):
        assert conversations[sid]["prompt_drift"] == ["override skipped", "worker-only marker"], notes
        assert conversations[sid]["context"]["occupancy_tokens"] == 12345
    state = {"current": "001", "sessions": [
        {"kind": "primary", "id": "001", "dock": "[ap:MGR001]", "conversation": conversations[CC]},
        {"kind": "sub", "id": "001-a", "parent": "001", "page": "[ap:SUB001]",
         "state": "open", "topic": "fixture", "conversation": conversations[AGY]}],
        "programs_ask": {"kind": "inbox", "how": "fixture", "conversation": None},
        "watch": {"kind": "inbox", "id": None, "inbox": {}, "conversation": None},
        "caller": {}, "notes": []}
    text = oc_managers.render(state)
    assert "DOCTRINE DRIFT" in text and "worker-only marker" in text
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **kw: pytest.fail("Engage made a host context RPC"))
    for sid in (CC, AGY):
        reading, why = oc_engage.Rooms().reading({"id": sid})
        assert reading and reading["used"] == 12345, why
