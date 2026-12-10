"""W1-F3 Chain 1 r1 remediation seam tests: WO-1..WO-5 of [ap:18TCVY], each failing on base 6341a5fc.

The bookkeeping tests set ``runtime.room`` on the shared offline fixture, so `_context` / `_program_is_quick`
carry no production fallback and the harness stays offline. The engine tests use the real `Store`, `Meta` and
`Room`; only the Workflowy transport is faked where WO-2 requires it.
"""
from __future__ import annotations

import ast
import asyncio
import copy
import json
import warnings
from pathlib import Path
from types import SimpleNamespace

import pytest

import conductor_bookkeeping as B
import oc_common
import program_cards as pc
from engine.meta import Meta, index
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords, WorkflowyRecords
from engine.room import Room
from engine.store import Store
from fixtures.w1_fixtures import T0, make_card1
from test_oc_step import StepRuntime

SCRIPTS = Path(__file__).resolve().parent
P = "[ap:PROG01]"
CC = "cc-00000000-0000-4000-8000-000000000001"
SC = "[ap:STAGE1]"
STATE = "[ap:STATE1]"

FULL_ROOT = ("```yaml\nprogram_interface:\n  schema_version: 1\n  sessions: []\n```\n"
             "```yaml\npolicy:\n  profile: minimal\n```\n")
QUICK_ROOT = ("```yaml\nprogram_interface:\n  schema_version: 1\n  sessions: []\n```\n"
              "```yaml\npolicy:\n  profile: quick\n  job: \"[ap:JOB1]\"\n```\n"
              "```yaml\nquick_state:\n  state: running\n  question: null\n  updated: \"2026-10-28 19:31\"\n```\n")


def _card(sid, *, program=P, labels=None, title="", busy=False, created=T0, **extra):
    """One Claude Catalog row as the host's card writer presents it (test_engine_meta.card's shape)."""
    return {"id": sid, "title": title, "role": extra.pop("role", "seat"), "program": program, "socket": None,
            "parent": None, "model": "claude-opus-5-5", "created": created, "busy": busy, "state": "ready",
            "labels": {"title": title, **(labels or {})}, "archived": extra.pop("archived", False),
            "recency": created, **extra}


class _Room:
    """A minimal Room stand-in for the bookkeeping seam: it answers only what the reader asks."""

    def __init__(self, *, kind="full", policy=None, source="root_policy", stage_config=None,
                 program_ok=True, policy_ok=True, coverage=None, why=None, error=False):
        self.kind, self.policy_data, self.source, self.stage_config = kind, policy, source, stage_config
        self.program_ok, self.policy_ok, self.coverage, self.why, self.error = (
            program_ok, policy_ok, coverage, why, error)
        self.store = SimpleNamespace(close=lambda: None)

    def program(self, handle):
        if self.error:
            raise RuntimeError("the store is unreadable")
        if not self.program_ok:
            return {"ok": False, "data": {}}
        return {"ok": True, "data": {"kind": self.kind}}

    def policy(self, handle):
        if self.error:
            raise RuntimeError("the store is unreadable")
        data = {"kind": self.kind, "policy": self.policy_data, "policy_source": self.source,
                "stage_config_handle": self.stage_config, "policy_coverage": self.coverage,
                "policy_last_error": self.why}
        if not self.policy_ok:
            return {"ok": False, "data": data, "error": ("unknown_coverage", self.why or self.coverage)}
        return {"ok": True, "data": data}


# ----------------------------------------------------------------------------------- WO-1: first discovery

def _engine_feeds(root_note=FULL_ROOT, registry=None):
    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
             "records": MemoryRecords()}
    feeds["records"].roots[P] = {"name": f"{P} Program", "note": root_note, "id": "root-uuid",
                                 "registry": registry if registry is not None else
                                 [{"number": 1, "execution": {"backend": "claude", "id": CC}}],
                                 "children": []}
    return feeds


def test_wo1_seeded_policy_row_does_not_block_first_discovery():
    store = Store.memory()
    index.ensure(store)
    feeds = _engine_feeds()
    meta = Meta(store, feeds=feeds, clock=lambda: T0)
    seeded = meta.seed_program_policy(P, kind="full", root_note=FULL_ROOT, now=T0)
    assert seeded["policy_coverage"] == "ok"
    early = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0).policy(P, index_only=True)
    assert early["ok"] is True and early["data"]["policy"]["profile"] == "minimal"
    row = index.program(store, P)
    assert row["read_at"] is None and row["root_id"] is None

    # An indexed session names the program: the backlog must still offer it, because discovery never completed.
    with store.write("meta") as tx:
        index.put_sessions(tx, [{"id": CC, "backend": "claude", "program": P, "tracked": 1,
                                 "created": T0 - 10, "recency": T0 - 10}])
    assert index.unindexed_programs(store) == [P]

    feeds["claude"].put(_card(CC, program=P, title=f"{P}-001 · Program",
                              labels={"kind": "conductor", "program": P, "lifetime_class": "conductor"}))
    report = meta.step(T0)
    assert report["errors"] == []
    row = index.program(store, P)
    assert row["root_id"] == "root-uuid" and row["name"] == "Program"
    assert row["read_at"] == T0
    assert [t["session"] for t in index.tenures(store, P)] == [CC]
    said = " ".join(report["did"])
    assert "conductor.seated" not in said and "pause.changed" not in said

    # A write-journal line under the now-known root id re-reads the program through the ordinary records path.
    later = meta._records([{"target": "root-uuid", "kind": "edit", "outcome": "accepted"}], T0 + 5, {})
    assert later.programs[P]["read_at"] == T0 + 5 and P in later.touched


# ----------------------------------------------------------------------------------- WO-2: loop-safe reads

class _FakeWorkflowy:
    """Only the transport WO-2 mocks: the root read, and the resolve every root read names."""

    def __init__(self, *, lightweight=False, notes=None):
        self.notes = notes or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read_note_text(self, handle):
        name, note = self.notes[handle]
        return f"{name}\n{note}"

    async def call(self, family, verb, params):
        assert (family, verb) == ("node", "resolve"), (family, verb)
        return json.dumps({"success": True, "uuid": "root-uuid"})


def _cold_quick_room(monkeypatch, note=QUICK_ROOT):
    """Room.open is redirected to a fresh cold Room per call, so a consumer's close never breaks the next read."""
    notes = {P: (f"{P} Quick", note)}
    monkeypatch.setattr(oc_common, "Workflowy", lambda *, lightweight=False: _FakeWorkflowy(notes=notes))
    made = []

    def open_room(cls=None, path=None):
        store = Store.memory()
        index.ensure(store)
        feeds = {"records": WorkflowyRecords(), "claude": MemoryClaude(),
                 "opencode": MemoryOpenCode(), "journal": MemoryJournal()}
        room = Room.over(store, meta=Meta(store, feeds=feeds, clock=lambda: T0), clock=lambda: T0)
        made.append(room)
        return room

    monkeypatch.setattr(Room, "open", classmethod(open_room))
    return open_room, made


def test_wo2_cold_policy_answers_inside_a_running_loop_without_a_nested_loop(monkeypatch):
    open_room, _made = _cold_quick_room(monkeypatch)
    assert open_room().policy(P, index_only=True)["ok"] is False    # nothing cached: the read below is cold
    sync = open_room().policy(P)
    assert sync["ok"] is True and sync["data"]["policy"]["profile"] == "quick"

    room = open_room()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")

        async def probe():
            return room.policy(P)                     # the same thread, a running loop beneath the call
        inside = asyncio.run(probe())
    assert inside["ok"] is True
    assert inside["data"]["policy"] == sync["data"]["policy"]
    assert not [w for w in caught if issubclass(w.category, RuntimeWarning)], "a coroutine was never awaited"


def test_wo2_the_bridge_carries_the_exact_exception_out_of_a_running_loop(monkeypatch):
    notes = {P: (f"{P} Quick", QUICK_ROOT)}
    monkeypatch.setattr(oc_common, "Workflowy", lambda *, lightweight=False: _FakeWorkflowy(notes=notes))
    records = WorkflowyRecords()

    async def boom(wf):
        raise ValueError("the records read failed")

    async def probe():
        with pytest.raises(ValueError, match="the records read failed"):
            records._run(boom)
    asyncio.run(probe())          # base raises RuntimeError (nested asyncio.run) before the work runs


def test_wo2_a_synchronous_helper_reads_cold_inside_a_running_loop(monkeypatch):
    """oc_seal_status.parse_root is called from async scan/seal_notes; the bridge covers it, not a to_thread."""
    from oc_seal_status import parse_root
    _cold_quick_room(monkeypatch)

    async def probe():
        return parse_root(QUICK_ROOT, program=P)
    parsed = asyncio.run(probe())
    assert parsed["kind"] == "quick" and parsed["policy"]["profile"] == "quick"
    assert parsed["quick_state"]["state"] == "running"


def test_wo2_every_async_consumer_offloads_its_room_read():
    """Source guard beside the behaviour: each named consumer must hand its Room block to asyncio.to_thread."""
    cases = [("oc_allocator_statements.py", "_program"), ("oc_optimizer.py", "_records"),
             ("oc_view_sources.py", "_stage_source"), ("oc_view_story.py", "gather_program"),
             ("oc_view.py", "load_program"), ("oc_engage.py", "read_program")]
    for name, function in cases:
        source = (SCRIPTS / name).read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = next(n for n in ast.walk(tree)
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == function)
        assert "asyncio.to_thread" in ast.get_source_segment(source, node), f"{name}:{function}"


def test_wo2_two_consumers_reach_a_cold_room_policy_from_inside_the_loop(monkeypatch):
    import oc_allocator_statements
    import oc_view_sources

    _open_room, made = _cold_quick_room(monkeypatch)

    class Wf:
        async def read_note(self, handle):
            return f"{P} Quick", QUICK_ROOT

        async def call(self, family, verb, params, **kwargs):
            raise AssertionError((family, verb))

    async def probe():
        result = await oc_allocator_statements._program(Wf(), P)
        parsed, handle = await oc_view_sources._stage_source(
            {"handle": P, "program": P, "items": [{"class": "program", "text": QUICK_ROOT}]},
            Wf(), None, None)
        return result, parsed, handle

    result, parsed, handle = asyncio.run(probe())
    assert result["policy"]["profile"] == "quick" and result["policy_present"] is True
    assert parsed["source"] == "policy" and parsed["error"] is None and handle is None
    assert len(made) >= 2          # both consumers reached a cold Room from inside the loop


# ----------------------------------------------------------------------------------- WO-3: fail closed

def test_wo3_context_uses_the_injected_room_policy(tmp_path):
    runtime = StepRuntime(tmp_path)
    runtime.room = _Room(kind="full", policy={"profile": "full", "cast": []})
    plan = asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
    assert plan["context"]["policy"]["profile"] == "full"          # the root note says minimal
    assert plan["context"]["policy_source"] == "root_policy"


def test_wo3_context_fails_closed_on_an_unknown_room_policy(tmp_path):
    runtime = StepRuntime(tmp_path)
    runtime.room = _Room(kind="full", policy_ok=False, coverage="stage_config_unparseable",
                         why="StageConfiguration [ap:STAGE1] does not parse")
    before = copy.deepcopy(runtime.notes)
    with pytest.raises(B.BookkeepingError) as error:
        asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
    assert error.value.code == "state_invalid"
    assert runtime.notes == before and not runtime.writes


def test_wo3_program_kind_fails_closed_and_never_reads_the_note(tmp_path):
    root = {"ap_id": P, "id": "root-uuid", "note": QUICK_ROOT}
    with pytest.raises(B.BookkeepingError) as error:
        B._program_is_quick(root, room=_Room(kind=None, program_ok=False))
    assert error.value.code == "state_invalid"
    assert B._program_is_quick(root, room=_Room(kind="full")) is False      # the note's quick_state is not authority
    assert B._program_is_quick(root, room=_Room(kind="quick")) is True


def test_wo3_named_card_state_ignores_the_quick_note_fallback(monkeypatch):
    class Unknown:
        store = SimpleNamespace(close=lambda: None)

        def program(self, handle):
            return {"ok": False, "data": {}}

    monkeypatch.setattr(Room, "open", classmethod(lambda cls, path=None: Unknown()))
    assert pc._state({"name": f"{P} Program", "note": QUICK_ROOT}) == ("full", None)
    kind, state = pc._state({"note": QUICK_ROOT})
    assert kind == "quick" and state["value"] == "running"                   # no handle: the note-only caller


# ----------------------------------------------------------------------------------- WO-4: validate the authority

ROOT_STUB = ("```yaml\nprogram_interface:\n  schema_version: 1\n  sessions: []\n  state: \"[ap:STATE1]\"\n```\n\n"
             "```yaml\npolicy:\n  profile: minimal\n  seed_stub: true\n  accepted: null\n```\n\n"
             "```yaml\nprogram_pause:\n  why: keep this pause exactly\n```\n\nKeep this prose exactly.\n")
SC_VALID = ("```yaml\nstage_configuration:\n  program: \"[ap:PROG01]\"\n  profile: full\n"
            "  tests: {protocol: live tests}\n```\n")


class _PolicyWorkflowy:
    def __init__(self, root_note, *, stage_config=None):
        self.notes = {P: (f"{P} Program", root_note)}
        if stage_config is not None:
            self.notes[SC] = (f"{SC} StageConfiguration", stage_config)
        self.edits = []

    async def read_note(self, handle):
        if handle not in self.notes:
            raise KeyError(handle)
        return self.notes[handle]

    async def call(self, family, verb, params):
        assert (family, verb) == ("node", "edit")
        name, note = self.notes[params["node_handle"]]
        assert note.count(params["note_search"]) == 1
        self.notes[params["node_handle"]] = name, note.replace(params["note_search"], params["note_replace"], 1)
        self.edits.append(copy.deepcopy(params))
        return {"success": True}


def test_wo4_cleanup_requires_a_parsable_stage_configuration():
    import oc_policy

    valid = _PolicyWorkflowy(ROOT_STUB, stage_config=SC_VALID)
    result = asyncio.run(oc_policy.cleanup_superseded_root_stub(valid, P, SC))
    assert result["changed"] is True and len(valid.edits) == 1
    note = valid.notes[P][1]
    assert "policy:" not in note and "[ap:STATE1]" in note
    assert "keep this pause exactly" in note and "Keep this prose exactly." in note

    prose = _PolicyWorkflowy(ROOT_STUB, stage_config="not a stage configuration, just words\n")
    result = asyncio.run(oc_policy.cleanup_superseded_root_stub(prose, P, SC))
    assert result["changed"] is False and prose.edits == [] and prose.notes[P][1] == ROOT_STUB

    missing = _PolicyWorkflowy(ROOT_STUB)                     # the distinct [ap:SC] cannot be read at all
    result = asyncio.run(oc_policy.cleanup_superseded_root_stub(missing, P, SC))
    assert result["changed"] is False and missing.edits == [] and missing.notes[P][1] == ROOT_STUB


def test_wo4_bookkeeping_only_cleans_up_a_stage_config_authority():
    wf = _PolicyWorkflowy(ROOT_STUB, stage_config=SC_VALID)
    runtime = SimpleNamespace(wf=wf)
    plan = {"program": P, "state": {"kind": "full", "value": {"stage_configuration": SC}},
            "context": {"policy_source": "root_policy", "stage_config_handle": None}}
    asyncio.run(B._cleanup_superseded_root_stub(plan, runtime))
    assert wf.edits == [] and wf.notes[P][1] == ROOT_STUB

    plan["context"] = {"policy_source": "stage_config", "stage_config_handle": SC}
    asyncio.run(B._cleanup_superseded_root_stub(plan, runtime))
    assert len(wf.edits) == 1 and "policy:" not in wf.notes[P][1]


# ----------------------------------------------------------------------------------- WO-5: no borrowed window

def test_wo5_claude_context_never_borrows_another_models_window():
    from claude_headless import card_writer
    from oc_ask import context_reading

    call = {"generation": 1, "usage": {"input_tokens": 100, "cache_read_input_tokens": 50,
                                      "cache_creation_input_tokens": 25, "output_tokens": 9999},
            "model": "claude-haiku-5-5", "message_id": "message-1", "measured_at": T0}
    record = {"generation": 1, "actual_model": "claude-haiku-5-5", "last_completed_model_call": call,
              "context_windows": {"claude-opus-5-5": 1_000_000}}
    ctx = card_writer._claude_context(record)
    assert ctx["state"] == "measured" and ctx["occupancy_tokens"] == 175
    assert ctx["window_tokens"] is None
    assert context_reading(report=ctx) is None

    same = card_writer._claude_context({**record, "context_windows": {"claude-haiku-5-5": 200_000}})
    assert same["window_tokens"] == 200_000
    reading = context_reading(report=same)
    assert reading is not None and reading["window"] == 200_000
