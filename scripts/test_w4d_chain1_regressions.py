"""Chain-1 W4-D regression proofs (WorkOrder [ap:F2LFWX], items WO-1..WO-12, at a1076876).

Every case runs the production path: the real file-backed SQLite store, the real
``Bookkeeping`` command API, the real saga coordinators and the real record checks. Only the
external Workflowy transport and the native start/wait owner are simulated, and the transport
counts which nodes were actually read so a crawl cannot hide.
"""
from __future__ import annotations

import asyncio
import copy
import json
import types

import pytest
import yaml

import conductor_bookkeeping as cb
from engine.prog.bookkeeping import Bookkeeping, BookkeepingConflict
from test_engine_bookkeeping import (
    HISTORY,
    OLD,
    P,
    PAGE,
    SPEC,
    STATE,
    UNIT,
    SimulatedCrash,
    _crash_after_phase2,
    _decode,
    _execute,
    _install_step,
    _journal_rows,
    _one,
    _request,
    _snapshot,
    _world,
)


# ---------------------------------------------------------------- WO-1 · tenure projection

def test_wo1_tenure_projection_carries_backend_briefs_and_session(tmp_path, monkeypatch):
    """A real seats_tenures row with a real backend and briefs_json reaches the registry readers."""
    env = _world(tmp_path, monkeypatch)
    from oc_binding import row_session_id
    seeds = [
        (11, "cc-8673cd5c", "claude", ["[ap:BRIEF11]"]),
        (12, "ses_41f0aa", "opencode", ["[ap:BRIEF12]"]),
        (13, "agy-b4e8c958-1111-4222-8333-444455556666", "antigravity", ["[ap:BRIEF13]"]),
    ]
    with env.store.write("seats") as tx:
        for number, session, backend, briefs in seeds:
            tx.execute(
                "INSERT INTO seats_tenures(scope, role, number, sub_ordinal, title, session, backend, state, "
                "started_at, ended_at, source, version, briefs_json) VALUES (?, 'conductor', ?, '', ?, ?, ?, "
                "'ended', 1800000000.0, 1800000100.0, 'handover', 1, ?)",
                (f"program:{P}", number, f"Conductor -{number:03d}", session, backend, json.dumps(briefs)))
    context = asyncio.run(cb._light_context(P, env.runtime))
    registry = {row["session"]: row for row in context["registry"]}
    for _number, session, backend, briefs in seeds:
        row = registry[session]
        assert row_session_id(row) == session
        assert row["execution"]["backend"] == backend
        assert row["briefs"] == briefs
    # The comparison the jump-prevention gate makes against a non-empty predecessor.
    assert row_session_id(next(row for row in context["registry"] if row["briefs"] == ["[ap:BRIEF11]"])) == "cc-8673cd5c"


# ---------------------------------------------------------------- WO-2 · receipt before check

def test_wo2_first_step_publishes_the_receipt_before_the_real_records_check(tmp_path, monkeypatch):
    """The real BookkeepingRuntime.check_records validates a receipt that already exists."""
    env = _world(tmp_path, monkeypatch)
    _install_step(env, start=True)
    seen = {}

    async def real_check(plan, *, journal):
        from oc_records_check import check_note
        # Exactly the real method's first act: a missing receipt raises KeyError('receipt') (F5).
        receipt = journal.data["produce"]["receipt"]
        seen["receipt"] = receipt
        errors = []
        for handle in (plan["program"], plan["state"]["handle"], receipt):
            _, note = await env.wf.read_note(handle)
            for block in check_note(note):
                errors.extend(block["errors"])
        return {"errors": errors}

    env.runtime.check_records = real_check
    result = _execute(env, "step")
    assert result["outcome"] == "completed", result
    assert seen["receipt"] == result["produce"]["receipt"]
    assert env.wf.rows[seen["receipt"]]["parent_id"] == HISTORY       # never the root or the state


# ---------------------------------------------------------------- WO-3 · history Dock AP

async def _dock_reply(wf, reply_for_create, resolve_reply=None, on_create=None):
    original = wf.call

    async def call(family, verb, params, **kwargs):
        if verb == "dock.create":
            if on_create is not None:
                on_create(params)
            return json.dumps(reply_for_create)
        if verb == "resolve" and resolve_reply is not None:
            return json.dumps(resolve_reply)
        return await original(family, verb, params, **kwargs)

    return call


def test_wo3_history_dock_persists_the_ap_from_a_uuid_only_acknowledgement(tmp_path, monkeypatch):
    """A NEXUS reply carrying only a UUID is resolved to its [ap:CORE] before pin and persist."""
    env = _world(tmp_path, monkeypatch)
    _install_step(env)
    uuid = "0f0e0d0c-1111-4222-8333-444455556666"
    with env.store.write("prog") as tx:
        tx.execute("UPDATE prog_conductor_state SET history_dock_ap=NULL WHERE program=?", (P,))
    env.wf.rows[HISTORY]["name"] = "[ap:UNRELATED] no history dock here"
    env.wf.rows[HISTORY]["title"] = "no history dock here"

    def register(params):
        env.wf.put("[ap:HIST1]", "📁 Conductor history · [ap:PROG] #wfy-ns--local", P)

    monkeypatch.setattr(env.wf, "call", asyncio.run(_dock_reply(
        env.wf,
        {"success": True, "uuid": uuid, "detail": {"uuid": uuid, "root_node_ids": [uuid]}},
        {"success": True, "uuid": uuid, "ap_id": "[ap:HIST1]",
         "detail": {"uuid": uuid, "ap_id": "[ap:HIST1]"}},
        on_create=register)))
    result = _execute(env, "step")
    assert result["outcome"] == "completed", json.dumps(
        {key: result.get(key) for key in ("outcome", "pending", "steps", "next")}, default=str)[:2000]
    assert _one(env.store, "prog_conductor_state")["history_dock_ap"] == "[ap:HIST1]"
    assert any(write[1] == "pin" and write[2]["handles"] == ["[ap:HIST1]"] for write in env.wf.writes)


def test_wo3_history_dock_refusal_fails_closed_before_any_row(tmp_path, monkeypatch):
    """A refused dock.create never pins and never records a Docker handle."""
    env = _world(tmp_path, monkeypatch)
    _install_step(env)
    with env.store.write("prog") as tx:
        tx.execute("UPDATE prog_conductor_state SET history_dock_ap=NULL WHERE program=?", (P,))
    env.wf.rows[HISTORY]["name"] = "[ap:UNRELATED] no history dock here"
    env.wf.rows[HISTORY]["title"] = "no history dock here"
    monkeypatch.setattr(env.wf, "call", asyncio.run(_dock_reply(
        env.wf, {"success": False, "error": {"code": "frozen_target"}})))
    result = _execute(env, "step")
    assert result["outcome"] != "completed"
    assert _one(env.store, "prog_conductor_state")["history_dock_ap"] is None
    assert not any(write[1] == "pin" for write in env.wf.writes)


# ---------------------------------------------------------------- WO-4 · policy through Room

def _seed_indexed_policy(store, policy):
    from engine.meta import index
    with store.write("meta") as tx:
        index.upsert_program_policy(
            tx, handle=P, core="PROG", kind="full", stage_config_handle="[ap:POLICY]",
            policy_source="stage_config", policy_json=policy, policy_coverage="ok",
            policy_revision=None, superseded_root_policy=0, policy_as_of=1_800_000_000.0,
            policy_last_error=None, now=1_800_000_000.0)


def test_wo4_default_runtime_reads_policy_through_room(tmp_path, monkeypatch):
    """return_lanes._policy_map on the real class takes the O(1) Room.policy authority."""
    env = _world(tmp_path, monkeypatch)
    policy = {"profile": "minimal", "conductor_fork": "on"}
    _seed_indexed_policy(env.store, policy)
    import oc_seal
    from engine.switchboard import return_lanes
    monkeypatch.setattr(oc_seal, "SealClient", lambda: env.wf)
    monkeypatch.setattr(return_lanes, "POLICY_READER", None)
    got, why = return_lanes._policy_map(P)
    assert got == policy and why == ""


def test_wo4_policy_double_keeps_the_legacy_seam(tmp_path, monkeypatch):
    """A runtime monkeypatched onto the module name never gains engine authority."""
    env = _world(tmp_path, monkeypatch)
    from test_conductor_bookkeeping_forms import ReadRuntime
    double = ReadRuntime()
    import oc_seal
    from engine.switchboard import return_lanes
    monkeypatch.setattr(oc_seal, "SealClient", lambda: env.wf)
    monkeypatch.setattr(cb, "BookkeepingRuntime", lambda wf: double)
    monkeypatch.setattr(return_lanes, "POLICY_READER", None)
    got, why = return_lanes._policy_map(P)
    assert got == {"profile": "minimal"} and why == ""
    assert getattr(double, "engine_authority", False) is False


# ---------------------------------------------------------------- WO-5 · items in SQLite

def test_wo5_start_readback_and_settlement_reach_the_items(tmp_path, monkeypatch):
    """A step settles the resolved worker and the ledger carries the real started session."""
    env = _world(tmp_path, monkeypatch)
    _install_step(env, start=True)
    result = _execute(env, "step")
    assert result["outcome"] == "completed", result
    baton = env.bk.get_baton(env.store, P, include_settled=True)
    rows = {row["item_key"]: row for row in baton["items"]["in_flight"]}
    assert rows[OLD]["status"] == "settled"
    opened = [row for key, row in rows.items() if key != OLD and row["status"] == "open"]
    assert len(opened) == 1
    assert opened[0]["session_id"] == "cc-worker-1"
    assert json.loads(opened[0]["payload_json"])["status"] == "running"


def test_wo5_handoff_persists_next_reads_waits_arrivals_and_real_chat_notes(tmp_path, monkeypatch):
    """The baton row carries the authored strip and the captured Working-note APs, never placeholders."""
    env = _world(tmp_path, monkeypatch)
    request = _request(env, "H", number=3)
    request["waits"] = [{"kind": "seat", "target": "cc-worker-1", "expected": "A returned Result."}]
    request["unhandled_returns"] = [{"return_id": "seat:cc-worker:one", "socket": OLD}]
    request["chat_only_notes"] = [{"text": "Keep these exact words.", "speaker": "Dan",
                                   "time": "2026-12-11T10:00:00Z"}]
    result = _execute(env, "handoff", request)
    assert result["outcome"] == "completed", result
    baton = env.bk.get_baton(env.store, P)
    assert baton["next_reads"] == [SPEC]
    assert [row["item_key"] for row in baton["items"]["wait"]] == ["seat:cc-worker-1"]
    assert [row["item_key"] for row in baton["items"]["unreviewed_arrival"]] == ["seat:cc-worker:one"]
    notes = baton["handoff_chat_notes"]
    assert len(notes) == 1 and notes[0]["handle"].startswith("[ap:")
    assert notes[0]["handle"] != "$chat_note_1" and notes[0]["handle"] in env.wf.rows


# ---------------------------------------------------------------- WO-6 · expected_version

def test_wo6_uncommitted_operation_fails_closed_after_a_concurrent_commit(tmp_path, monkeypatch):
    """A stopped operation A never passes a version that B moved, and B's state stays untouched."""
    env = _world(tmp_path, monkeypatch)
    _install_step(env, "A")
    request_a = _request(env, "A", number=3)
    original = env.b.Bookkeeping.handoff
    armed = [True]

    def commit_then_fail(self, *args, **kwargs):
        if armed[0]:
            armed[0] = False
            raise RuntimeError("A stopped before its Phase 2 commit.")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(env.b.Bookkeeping, "handoff", commit_then_fail)
    first = _execute(env, "handoff", request_a)
    assert first["outcome"] != "completed"
    monkeypatch.setattr(env.b.Bookkeeping, "handoff", original)
    # B commits a step on the same program.
    _install_step(env, "B", next_step="B owns the next step.")
    other = _execute(env, "step")
    assert other["outcome"] == "completed"
    before_state = _one(env.store, "prog_conductor_state")
    before_items = env.store.read("SELECT * FROM prog_conductor_items ORDER BY item_kind, item_key")
    retry = _execute(env, "handoff", copy.deepcopy(request_a))
    assert retry["outcome"] == "failed"
    assert "state version conflict" in json.dumps(retry)
    assert _one(env.store, "prog_conductor_state") == before_state
    assert env.store.read("SELECT * FROM prog_conductor_items ORDER BY item_kind, item_key") == before_items


# ---------------------------------------------------------------- WO-7 · unabridged value

def test_wo7_planner_value_is_unabridged_from_the_baton(tmp_path, monkeypatch):
    """A big baton's full memory, next_step and next_reads survive an unrelated step."""
    env = _world(tmp_path, monkeypatch)
    long_step = "Preserve every word of the durable next step. 漢字 café " * 260
    reads = [f"[ap:READ{i:02d}]" for i in range(20)]
    extra = {"stage_configuration": "[ap:POLICY]", "profile": "minimal", "ledger": "[ap:LEDGER]",
             "keep_writable": [UNIT], "memory": {"threads": {"t1": {"scope": UNIT, "fact": "the exact thread",
                                                                     "next": "keep it", "source": OLD, "leaves": "none"}},
                                                "rules": {}, "owed": {}},
             "narrative": "A non-essential long record that only the planner must keep. " * 200}
    with env.store.write("prog") as tx:
        tx.execute("UPDATE prog_conductor_state SET next_step=?, next_reads_json=?, state_extra_json=? "
                   "WHERE program=?", (long_step, json.dumps(reads), json.dumps(extra), P))
    context = asyncio.run(cb._light_context(P, env.runtime))
    assert context["state"]["value"]["next_step"] == long_step
    assert context["state"]["value"]["next_reads"] == reads
    assert context["state"]["value"]["memory"] == extra["memory"]
    assert context["state"]["value"]["narrative"] == extra["narrative"]
    assert len(context["state"]["note"].encode("utf-8")) <= 8192
    assert _decode(context["state"]["note"])["version"] == 1
    _install_step(env, "step", next_step="The authored short step.")
    result = _execute(env, "step")
    assert result["outcome"] == "completed", result
    row = _one(env.store, "prog_conductor_state")
    assert len(json.loads(row["next_reads_json"])) == 20
    assert json.loads(row["state_extra_json"])["memory"]["threads"]["t1"]["fact"] == "the exact thread"
    assert json.loads(row["state_extra_json"])["narrative"] == extra["narrative"]


# ---------------------------------------------------------------- WO-8 · scope_inventory

class TreeWF:
    """A counting Workflowy transport over one explicit tree."""

    def __init__(self, rows):
        self.rows = {row["ap_id"]: row for row in rows if row.get("ap_id")}
        self.by_id = {row["id"]: row for row in rows}
        self.calls, self.reads = [], []

    def resolve(self, handle):
        row = self.rows.get(handle) or self.by_id.get(handle)
        if row is None:
            raise KeyError(handle)
        return row

    def children(self, row):
        return [child for child in self.rows.values() if child.get("parent_id") == row["id"]]

    async def read_note(self, handle):
        self.reads.append(handle)
        row = self.resolve(handle)
        return row["name"], row.get("note") or ""

    async def call(self, family, verb, params, **kwargs):
        self.calls.append((verb, copy.deepcopy(params)))
        if verb == "scry":
            root = self.resolve(params["root_handle"])
            depth = params.get("depth")

            def visit(row, level):
                data = {key: copy.deepcopy(value) for key, value in row.items() if key != "children"}
                kids = self.children(row)
                data["children"] = [visit(child, level + 1) for child in kids] if depth is None or level < depth else []
                return data

            return json.dumps({"success": True, "root": visit(root, 0)})
        if verb == "ancestors":
            chain, current = [], self.resolve(params["node_handle"])
            while current is not None:
                chain.append(current)
                current = self.by_id.get(current.get("parent_id"))
            return json.dumps({"success": True,
                               "rows": [{key: copy.deepcopy(value) for key, value in row.items()}
                                        for row in reversed(chain)]})
        if verb == "resolve":
            row = self.resolve(params["node_handle"])
            return json.dumps({"success": True, "uuid": row["id"], "ap_id": row["ap_id"],
                               "detail": {"uuid": row["id"], "ap_id": row["ap_id"]}})
        raise AssertionError(f"unexpected boundary {family}.{verb}")


def _node(identifier, ap_id, parent, name, *, completed=False, tags=()):
    return {"id": identifier, "ap_id": ap_id, "parent_id": parent, "name": name, "title": name,
            "note": "", "completed": completed, "tags": list(tags)}


def test_wo8_scope_inventory_clips_the_spine_and_never_reads_an_excluded_dock(tmp_path, monkeypatch):
    """No scry is targeted above the program, and no history or frozen sibling is read or added."""
    env = _world(tmp_path, monkeypatch)
    rows = [
        _node("uuid-ws", "[ap:WS]", None, "Workspace"),
        _node("uuid-mgr", "[ap:MGMT]", "uuid-ws", "🛰️ MANAGER SESSIONS"),
        _node("uuid-sess", "[ap:SESSION400]", "uuid-mgr", "Manager-Session-400"),
        _node("uuid-prog", P, "uuid-sess", "PROGRAM"),
        _node("uuid-unit", UNIT, "uuid-prog", "📁 Unit · Active work"),
        _node("uuid-child", "[ap:CHILD]", "uuid-unit", "⚖️ RESULT · the active leg"),
        _node("uuid-hist", HISTORY, "uuid-prog", "📁 Conductor history · [ap:PROG] #pinned", tags=["#pinned"]),
        _node("uuid-frozen", "[ap:FROZEN]", "uuid-prog", "📁 Unit · Finished #frozen", tags=["#frozen"]),
        _node("uuid-above", "[ap:ABOVESPEC]", "uuid-sess", "UnitSpec · above the program"),
    ]
    rows += [_node(f"uuid-hist-{index}", f"[ap:H{index:04d}]", HISTORY, f"Conductor run · {index}")
             for index in range(200)]
    wf = TreeWF(rows)
    runtime = cb.BookkeepingRuntime(wf, store=env.store, bookkeeping=env.bk)
    tree = asyncio.run(runtime.scope_inventory(P, scope_handles=(UNIT,)))
    ids = {row["id"] for row in tree["nodes"]}
    ap_ids = {row["ap_id"] for row in tree["nodes"]}
    above = {"uuid-ws", "uuid-mgr", "uuid-sess"}
    assert ids & above == set() and ap_ids & {"[ap:WS]", "[ap:MGMT]", "[ap:SESSION400]"} == set()
    assert "[ap:ABOVESPEC]" not in ap_ids
    assert UNIT in ap_ids and "[ap:CHILD]" in ap_ids
    assert HISTORY not in ap_ids and "[ap:FROZEN]" not in ap_ids
    assert not any(row.get("parent_id") == "uuid-hist" for row in tree["nodes"])
    scried = [params.get("root_handle") for verb, params in wf.calls if verb == "scry"]
    assert not set(scried) & above
    assert HISTORY not in scried and "uuid-hist" not in scried
    assert not set(wf.reads) & above


# ---------------------------------------------------------------- WO-9 · abandoned + terminal

def test_wo9_abandoned_journal_is_never_executed_and_terminal_is_sqlite_first(tmp_path, monkeypatch):
    """A replayed abandoned operation fails closed with zero effects; Phase 4 writes SQLite first."""
    env = _world(tmp_path, monkeypatch)
    _install_step(env, "A")
    _crash_after_phase2(monkeypatch, env, "step")
    with pytest.raises(SimulatedCrash):
        _execute(env, "step")
    row = _journal_rows(env)["A"]
    env.bk.abandon_journal(row["journal_key"], reason="The operation was abandoned by the Conductor.",
                           actor="dan")
    env.wf.reset_counts()
    env.wf.writes.clear()
    before = _snapshot(env.store)
    assert env.bk.get_journal(env.store, row["journal_key"])["outcome"] == "abandoned"
    with pytest.raises(cb.BookkeepingError) as refused:
        _execute(env, "step")
    assert refused.value.code == "journal_abandoned"
    assert env.wf.writes == []
    assert _snapshot(env.store) == before
    assert _journal_rows(env)["A"]["outcome"] == "abandoned"
    with pytest.raises(BookkeepingConflict):
        env.bk.record_journal(
            journal_key=row["journal_key"], program=P, operation_id="A", kind="step",
            instruction_ref=PAGE, input_sha256="a" * 64, input_bytes=1, outcome="in_progress",
            journal_path=row["journal_path"], summary={"outcome": "in progress"})

    # Phase 4: the SQLite terminal row exists before the input is cut.
    env2 = _world(tmp_path / "terminal", monkeypatch)
    _install_step(env2, "T")
    seen = {}
    original = cb._finish_operation

    def finish_after_sql(journal, *, runtime):
        stored = _one(env2.store, "prog_operation_journals")
        seen["outcome"] = stored["outcome"]
        seen["finished_at"] = stored["finished_at"]
        return original(journal, runtime=runtime)

    monkeypatch.setattr(cb, "_finish_operation", finish_after_sql)
    result = _execute(env2, "step")
    assert result["outcome"] == "completed"
    assert seen["outcome"] == "completed" and seen["finished_at"] is not None


# ---------------------------------------------------------------- WO-10 · mirror edits

def test_wo10_a_refused_mirror_edit_never_stamps_and_a_moved_version_rerenders(tmp_path, monkeypatch):
    """A refusal envelope surfaces as a non-completed outcome; a stale version re-renders the newer state."""
    env = _world(tmp_path, monkeypatch)
    _install_step(env, "R")
    before = _one(env.store, "prog_conductor_state")["last_rendered_sha256"]
    original = env.wf.call

    async def refused(family, verb, params, **kwargs):
        if verb == "edit" and params.get("node_handle") == STATE:
            return json.dumps({"success": False, "error": {"code": "frozen_target"}})
        return await original(family, verb, params, **kwargs)

    monkeypatch.setattr(env.wf, "call", refused)
    result = _execute(env, "step")
    assert result["outcome"] == "unknown"
    assert _one(env.store, "prog_conductor_state")["last_rendered_sha256"] == before
    assert result["pending"]["mirror"]["outcome"] == "unknown"
    assert "mirror edit was refused" in result["pending"]["mirror"]["message"]

    env2 = _world(tmp_path / "stale", monkeypatch)
    _install_step(env2, "S")
    stale = [True]
    real = env2.bk.set_rendered_sha256

    def first_refuses(program, digest, **kwargs):
        if stale[0]:
            stale[0] = False
            return {"updated": False, "current_version": int(kwargs.get("min_version") or 1) - 1}
        return real(program, digest, **kwargs)

    monkeypatch.setattr(env2.bk, "set_rendered_sha256", first_refuses)
    edits = []
    original2 = env2.wf.call

    async def counting(family, verb, params, **kwargs):
        if verb == "edit" and params.get("node_handle") == STATE:
            edits.append(params["note"])
        return await original2(family, verb, params, **kwargs)

    monkeypatch.setattr(env2.wf, "call", counting)
    result2 = _execute(env2, "step")
    assert result2["outcome"] == "completed", result2
    assert len(edits) >= 1 and stale[0] is False
    stored = _one(env2.store, "prog_conductor_state")
    assert stored["last_rendered_sha256"] is not None


# ---------------------------------------------------------------- WO-11 · observation unknown

def test_wo11_observation_unknown_maps_to_the_unknown_outcome(tmp_path, monkeypatch):
    """A native wait's raw exit 5 records SQLite 'unknown' while the summary keeps its label."""
    env = _world(tmp_path, monkeypatch)
    _install_step(env, "U", start=True)
    env.runtime.wait_code = 5
    result = _execute(env, "step")
    row = _journal_rows(env)["U"]
    assert row["outcome"] == "unknown"
    assert json.loads(row["summary_json"])["outcome"] == "observation unknown"
    import oc_step
    assert oc_step.exit_code({"kind": "step", "outcome": "observation unknown"}) == 5
    assert Bookkeeping.get_journal(env.store, row["journal_key"])["outcome"] == "unknown"


# ---------------------------------------------------------------- WO-12 · daily pack sync

def test_wo12_pack_finished_syncs_the_journal_rows(tmp_path, monkeypatch):
    """A pack under a supplied (or env) base clears journal_dir and abandons sealed unfinished rows."""
    from test_conductor_bookkeeping_pack_states import NOW, seal, seed, stamp  # noqa: F401 - real fixtures

    home, library = tmp_path / "home", tmp_path / "library"
    home.mkdir()
    root = home / ".local/state/opencode-companion/conductor-bookkeeping"
    root.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.setenv("OC_BOOKKEEPING_DIR", str(root))
    from engine.store import Store
    import engine.prog as prog
    with Store.open() as engine:
        prog.ensure(engine)
        prog.ProgRecords(engine).mark_migrated()
        Bookkeeping.ensure(engine)
        with engine.write("prog") as tx:
            tx.execute("INSERT OR REPLACE INTO prog_bookkeeping_meta(key, value) VALUES('migrated_at', ?)",
                       (str(NOW.timestamp()),))
    seal(age=15)
    done = seed(root, "finished", age=15)
    unfinished = seed(root, "unfinished", outcome="unknown", age=15)
    from engine.prog.bookkeeping import Bookkeeping as SqlBookkeeping
    store = Store.open()
    try:
        bk = SqlBookkeeping(store, clock=lambda: NOW.timestamp())
        for operation, outcome in ((done, "completed"), (unfinished, "in_progress")):
            bk.record_journal(
                journal_key=f"PROG01:{operation.name}", program="[ap:PROG01]", operation_id=operation.name,
                kind="step", instruction_ref="[ap:PAGE01]", input_sha256="a" * 64, input_bytes=1,
                outcome=outcome, journal_dir=str(operation), journal_path=str(operation / "journal.json"),
                summary={"outcome": outcome}, started_at=NOW.timestamp())
    finally:
        store.close()
    result = cb.pack_finished(directory=root, library_directory=library, now=NOW)
    assert result["ok"] and result["packed"] == 2, result
    store = Store.open()
    try:
        done_row = SqlBookkeeping.get_journal(store, f"PROG01:{done.name}")
        open_row = SqlBookkeeping.get_journal(store, f"PROG01:{unfinished.name}")
    finally:
        store.close()
    assert done_row["journal_dir"] is None
    assert open_row["journal_dir"] is None
    assert open_row["outcome"] == "abandoned" and open_row["finished_at"] is not None


# ---------------------------------------------------------------- W4-D Chain 1 r1 · WO-1 canonical keys

def test_wo1_migrated_waits_and_arrivals_roundtrip_and_settle_zero_duplicates(tmp_path, monkeypatch):
    """One canonical key for waits and arrivals, shared by the migration and the live commits.

    (a) ``migrate_bookkeeping`` keys the open seat wait ``seat:cc-worker-1`` and the unkeyed return ``arrival-0``.
    (b) A live baton carrying a legacy-spelled key is rewritten to the canonical one by ``execute_step`` — never
    duplicated — and a hand-off that states no waits or returns settles every one of them.
    """
    from test_engine_bookkeeping import _item, _migration_env, _migrate

    # (a) the migration itself: the production preflight + ``_state_items`` over one real ConductorState.
    migration = _migration_env(tmp_path / "migration")
    document = {
        "schema_version": 1, "version": 3, "next_step": "Collect the worker.",
        "in_flight": [], "active_scopes": [],
        "waits": [{"kind": "seat", "target": "cc-worker-1", "socket": OLD, "status": "open"}],
        "handoff": {"unhandled_returns": [{"summary": "unkeyed return"}]},
    }
    migration.wf.put(P, P + " Bookkeeping acceptance", None, "")
    migration.wf.put(STATE, "⚙️ ConductorState · the baton", P,
                     "```yaml\n" + yaml.safe_dump({"conductor_state": document}, sort_keys=False) + "```\n")
    _migrate(migration)
    migrated = [dict(row) for row in migration.store.read(
        "SELECT item_kind, item_key, status FROM prog_conductor_items ORDER BY item_kind, item_key")]
    assert [row["item_key"] for row in migrated if row["item_kind"] == "wait"] == ["seat:cc-worker-1"], migrated
    assert [row["item_key"] for row in migrated if row["item_kind"] == "unreviewed_arrival"] == ["arrival-0"], migrated
    assert all(row["status"] == "open" for row in migrated
               if row["item_kind"] in ("wait", "unreviewed_arrival")), migrated

    # (b) settlement: a legacy spelling the desired set no longer derives still settles.
    env = _world(tmp_path / "settle", monkeypatch)
    _item(env.store, "cc-worker-1", kind="wait",
          payload={"kind": "seat", "target": "cc-worker-1", "status": "open"})
    _item(env.store, "legacy-arrival", kind="unreviewed_arrival", payload={"return_id": "legacy-arrival"})

    def open_rows():
        return [dict(row) for row in env.store.read(
            "SELECT item_kind, item_key FROM prog_conductor_items "
            "WHERE item_kind IN ('wait', 'unreviewed_arrival') AND status = 'open' ORDER BY item_kind, item_key")]

    _install_step(env, "A")
    stepped = _execute(env, "step")
    assert stepped["outcome"] == "completed", stepped
    after_step = open_rows()
    assert [row["item_key"] for row in after_step if row["item_kind"] == "wait"] == ["seat:cc-worker-1"], after_step
    assert len(after_step) == 2, after_step      # one wait and one arrival: never a duplicate of either

    handed = _execute(env, "handoff", _request(env, "B"))
    assert handed["outcome"] == "completed", handed
    assert open_rows() == [], open_rows()


# ---------------------------------------------------------------- W4-D Chain 1 r1 · WO-2 current tenure

def test_wo2_program_pointers_selects_current_and_multi_backend_base(tmp_path, monkeypatch):
    """The pointer adapter answers this program's current tenure, by any backend's base id, never the last row."""
    env = _world(tmp_path, monkeypatch)
    import conductor_loads

    seeds = [
        (1, "ses_old1", "opencode", "ended", ["[ap:BRIEF1]"]),
        (2, "ses_old2", "opencode", "ended", ["[ap:BRIEF2]"]),
        (3, "cc-cond3", "claude", "open", ["[ap:BRIEF3]"]),
        (4, "agy-cond3", "antigravity", "ended", ["[ap:BRIEF4]"]),
    ]
    with env.store.write("seats") as tx:
        tx.execute("DELETE FROM seats_tenures WHERE scope = ?", (f"program:{P}",))
        for number, session, backend, state, briefs in seeds:
            tx.execute(
                "INSERT INTO seats_tenures(scope, role, number, sub_ordinal, title, session, backend, state, "
                "started_at, ended_at, source, version, briefs_json) VALUES (?, 'conductor', ?, '', ?, ?, ?, ?, "
                "1800000000.0, 1800000100.0, 'handover', 1, ?)",
                (f"program:{P}", number, f"Conductor -{number:03d}", session, backend, state, json.dumps(briefs)))

    def briefs(base):
        pointers = asyncio.run(conductor_loads.program_pointers(P, env.wf, base=base))
        return pointers["registry_row"]["briefs"]

    # The live reader answers the rows number-DESC, so the old ``rows[-1]`` would answer -001's Briefs here.
    assert briefs(None) == ["[ap:BRIEF3]"]
    assert briefs("cc-cond3") == ["[ap:BRIEF3]"]
    assert briefs("agy-cond3") == ["[ap:BRIEF4]"]     # the Antigravity base resolves through its own session id
    assert briefs("ses_old2") == ["[ap:BRIEF2]"]


# ---------------------------------------------------------------- W4-D Chain 1 r1 · WO-6 Boom ordering

def test_wo6_room_boom_unmigrated_returns_boom_migration_pending(tmp_path, monkeypatch):
    """An unmigrated Boom store answers ``boom_migration_pending``, never the broader ``prog_migration_pending``."""
    import engine.prog as prog
    from engine.room import Room
    from engine.store import Store

    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    store = Store.open()
    try:
        prog.ensure(store)                 # the prog schema, with prog_boom_meta['migrated_v2_at'] left unset
        prog.ProgRecords(store).mark_migrated()
        room = Room.over(store)
        for answer in (room.boom("[ap:PRF001]"), room.resolve_boom_program("[ap:PRF001]")):
            assert answer["ok"] is False, answer
            assert (answer.get("error") or {}).get("code") == "boom_migration_pending", answer
    finally:
        store.close()
