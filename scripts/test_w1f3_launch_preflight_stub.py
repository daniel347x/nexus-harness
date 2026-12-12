"""Immutable W1-F3 rev 2 §9.1, P5: real launch and preflight control paths.

The established launch/quick/bookkeeping harnesses replace only external effects.
Room, its Store, the policy parser, holder guard and exact root cleanup stay real.
"""
import asyncio
import ast
from copy import deepcopy
import inspect
import json
import re
from types import SimpleNamespace

import pytest
import yaml

import oc_common
import oc_launch
import oc_preflight
import oc_quick
from engine.meta import Meta, index
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.room import Room
from engine.store import Store
from fixtures.w1_fixtures import T0, make_card1, make_meta_store, registry_rows
from test_oc_launch_claude import (
    FakeWorkflowy, args as launch_args, env as launch_env, fake_opencode_launch, root_note,
)
from test_oc_quick import full_launch as quick_launch


P, SC, STATE = "[ap:PROG01]", "[ap:STAGE1]", "[ap:STATE1]"
CC = "cc-00000000-0000-4000-8000-000000000001"
CURRENT = "cc-00000000-0000-4000-8000-000000000002"
_REAL_ROOM_OPEN = Room.open.__func__


def result(value):
    return asyncio.run(value) if inspect.isawaitable(value) else value


class PolicyWorkflowy(FakeWorkflowy):
    def __init__(self, note):
        super().__init__(note)
        self.notes[STATE] = {"name": "⚙️ ConductorState · fixture", "note":
                             "```yaml\nconductor_state:\n  program: \"[ap:PROG01]\"\n"
                             "  stage_configuration: \"[ap:STAGE1]\"\n```\n"}
        self.notes[SC] = {"name": "StageConfiguration", "note":
                         "```yaml\nstage_configuration:\n  program: \"[ap:PROG01]\"\n"
                         "  profile: full\n  tests: {protocol: live tests}\n```\n"}
    async def children(self, handle):
        return [{"uuid": STATE, "id": STATE, "name": STATE + " ⚙️ ConductorState · fixture",
                 "note": self.notes[STATE]["note"], "parent_id": "root-uuid"}] if handle == P else []
    async def read_note_text(self, handle):
        name, note = await self.read_note(handle)
        return name + "\n" + note
    async def call(self, family, verb, params):
        if verb == "resolve":
            handle = params["node_handle"]
            return json.dumps({"uuid": "root-uuid" if handle == P else handle, "ap_id": handle, "success": True})
        if verb in ("scry", "export"):
            return json.dumps({"nodes": [
                {"id": "root-uuid", "name": P + " Program", "note": self.note, "parent_id": None},
                *[{"id": handle, "ap_id": handle, "name": handle + " " + body["name"],
                   "note": body["note"], "parent_id": "root-uuid"} for handle, body in self.notes.items()]]})
        return await super().call(family, verb, params)


def install_room(monkeypatch, tmp_path, *, sessions=(), tenures=(), wf=None):
    path = tmp_path / "engine.sqlite3"
    seed = make_meta_store(sessions=sessions, programs=[{"handle": P, "kind": "full", "root_id": "root-uuid"}],
                           tenures=tenures)
    seed.backup(path)
    seed.close()
    opened = []
    real_open = _REAL_ROOM_OPEN
    records = MemoryRecords()
    if wf is not None:
        def root(handle, **kwargs):
            if handle == P:
                return {"id": "root-uuid", "name": P + " Program", "note": wf.note,
                        "registry": registry_rows(wf.note)}
            body = wf.notes.get(handle)
            return {"id": handle, **body} if body else None
        records.root = root
        records.socket = root
        records.children = lambda handle: (
            [{"id": STATE, "name": STATE + " ⚙️ ConductorState · fixture",
              "note": wf.notes[STATE]["note"], "parent_id": "root-uuid"}]
            if handle == P and STATE in wf.notes else [])
        records.registry = lambda handle, note=None: registry_rows(wf.note)
    class Cards(MemoryClaude):
        def _row(self, card):
            out = super()._row(card)
            out["card1"] = deepcopy(card["card1"])
            out["card"] = {**out["card"], "card1": deepcopy(card["card1"])}
            return out
    feed = Cards([{"id": card["id"], "program": P, "labels": card["labels"], "role": "conductor",
                   "card1": card, "created": T0 - 30, "recency": T0,
                   "owner": "gone" if card["process"]["state"] == "absent" else "host"}
                  for card in sessions])
    def open_room(cls, requested=None):
        room = real_open(cls, path)
        room.clock = lambda: T0
        room.meta = Meta(room.store, feeds={"claude": feed, "opencode": MemoryOpenCode(),
                                          "journal": MemoryJournal(), "records": records}, clock=lambda: T0)
        opened.append(room.store)
        return room
    monkeypatch.setattr(Room, "open", classmethod(open_room))
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    return path, opened, feed


def test_stub_cleanup_preserves_interface_seed_pause_and_root_note_fixtures(
        quick_launch, tmp_path, monkeypatch):
    """§6.1.2–3: birth is indexed immediately; adoption removes only the obsolete fence."""
    path, opened, _ = install_room(monkeypatch, tmp_path)
    policy_room_open = Room.open.__func__
    writer = Store.open(path)
    try:
        assert quick_launch.run() == 0
        born = quick_launch.notes[0]
        policy = oc_common.extract_yaml_block(born, "policy")["policy"]
        assert policy.get("seed_stub") is True and policy.get("accepted") is None
        room = Room.open()
        try:
            cached = room.policy("[ap:ROOT01]", index_only=True)
            assert cached["ok"] and cached["data"]["policy_source"] == "seed_stub"
        finally:
            room.store.close()
        import oc_policy as authority
        prefix = root_note().replace("  sessions:", "  state: \"[ap:STATE1]\"\n  sessions:", 1)
        stub = "```yaml\npolicy:\n  profile: minimal\n  seed_stub: true\n  accepted: null\n```\n"
        pause = "```yaml\nprogram_pause:\n  why: preserve this pause exactly\n```\n"
        before = prefix + "\n" + stub + "\n" + pause + "\nKeep this prose exactly.\n"
        wf = PolicyWorkflowy(before)
        # The shared effect performs exact single-block edits and is idempotent.
        result(authority.cleanup_superseded_root_stub(wf, P, SC))
        assert oc_common.extract_yaml_block(wf.note, "policy") is None
        assert prefix in wf.note and pause in wf.note and "Keep this prose exactly.\n" in wf.note
        assert len(wf.edits) == 1 and "note_search" in wf.edits[0]
        result(authority.cleanup_superseded_root_stub(wf, P, SC))
        assert len(wf.edits) == 1
        fixture = PolicyWorkflowy(before)
        result(authority.cleanup_superseded_root_stub(fixture, P, P))
        assert fixture.note == before and fixture.edits == []

        # Real adoption is hold-fenced, validates the live StageConfiguration and
        # commits its cache before removing the superseded root stub.
        card = make_card1(CC, lifetime_class="conductor", program=P)
        with writer.write("meta") as tx:
            index.put_sessions(tx, [{"id": CC, "backend": "claude", "program": P, "tracked": 1,
                                     "facts": {"card1": card}}])
        from engine.seats import tenures as seated
        from fixtures.w1_fixtures import put_tenures
        seated.ensure(writer)
        with writer.write("seats") as tx:
            put_tenures(tx, P, [{"number": 1, "session": CC}])
        wf.note = before
        result(authority.adopt_stage_configuration(writer, wf, P, SC, caller=CC))
        assert oc_common.extract_yaml_block(wf.note, "policy") is None
        assert writer.read("SELECT stage_config_handle FROM meta_programs WHERE handle=?", (P,))[0][0] == SC

        # Drive oc_launch itself, not a replacement cleanup wrapper. The native
        # create/send effects use the established offline OpenCode harness.
        env = launch_env.__wrapped__(tmp_path, monkeypatch)
        launch_root = root_note("").replace("  sessions:", "  state: \"[ap:STATE1]\"\n  sessions:", 1)
        automatic = PolicyWorkflowy(launch_root + stub + pause)
        monkeypatch.setattr(oc_launch, "Workflowy", lambda *a, **kw: automatic)
        monkeypatch.setattr(oc_common, "Workflowy", lambda *a, **kw: automatic)
        monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda *a, **kw: automatic)
        auto_path = tmp_path / "automatic"
        auto_path.mkdir()
        _, auto_opened, _ = install_room(monkeypatch, auto_path, wf=automatic)
        fake_opencode_launch(env, monkeypatch)
        try:
            assert result(oc_launch._run_launch(
                launch_args(seeded=True, resume=False, model="openai/gpt-6.1-sol", variant="high"), {})) == 0
            assert oc_common.extract_yaml_block(automatic.note, "policy") is None
            assert pause in automatic.note
        finally:
            for store in auto_opened:
                store.close()
        # Restore the fixture's original indexed authority for bookkeeping.
        monkeypatch.setattr(Room, "open", classmethod(policy_room_open))
        monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))

        # Bookkeeping's real read funnel must choose Room policy over a leftover
        # root stub. Existing step/handoff harnesses exercise the real effect owners.
        from test_oc_step import StepRuntime
        from test_oc_handoff import HandoffRuntime, request_for
        import conductor_bookkeeping as bookkeeping
        for label, runtime in (("step", StepRuntime(tmp_path / "step")),
                               ("handoff", HandoffRuntime(tmp_path / "handoff"))):
            prog, state = "[ap:PROG]", "[ap:STATE]"
            title, state_note = runtime.notes[state]
            parsed = yaml.safe_load(re.search(r"```yaml\n(.*?)```", state_note, re.S)[1])
            parsed["conductor_state"]["stage_configuration"] = SC
            runtime.notes[state] = title, "```yaml\n" + yaml.safe_dump(parsed, sort_keys=False) + "```\n"
            runtime.notes[SC] = SC + " StageConfiguration", wf.notes[SC]["note"]
            name, note = runtime.notes[prog]
            # The old full root's sole policy fence is exactly the superseded stub.
            body = yaml.safe_load(re.search(r"```yaml\n(.*?)```", note, re.S)[1])
            body.pop("policy", None)
            runtime.notes[prog] = name, "```yaml\n" + yaml.safe_dump(body, sort_keys=False) + "```\n" + stub
            with writer.write("meta") as tx:
                index.upsert_program_policy(
                    tx, handle=prog, core="PROG", kind="full", stage_config_handle=SC,
                    policy_source="stage_config", policy_json={"profile": "full"},
                    policy_coverage="ok", policy_revision="fixture", superseded_root_policy=1,
                    policy_as_of=T0, policy_last_error=None, now=T0)
            # No caller binding is claimed; the actual fence remains in place.
            if label == "step":
                result(bookkeeping.execute_step("[ap:PAGE]", runtime=runtime))
            else:
                result(bookkeeping.execute_handoff(prog, request_for(runtime), runtime=runtime))
            assert oc_common.extract_yaml_block(runtime.notes[prog][1], "policy") is None, label
    finally:
        for store in opened:
            store.close()
        writer.close()


def test_launch_and_preflight_use_active_conductor_blocker_incl_task312(
        launch_env, tmp_path, monkeypatch, capsys):
    """§6.2.2: only the open holder blocks, never a retired background task."""
    env = launch_env
    rows = (
        "    - number: 1\n      execution: {backend: claude, id: \"" + CC + "\"}\n"
        "      state: stopped\n      entry_action: resume\n      briefs: []\n"
        "    - number: 2\n      execution: {backend: claude, id: \"" + CURRENT + "\"}\n"
        "      state: running\n      entry_action: resume\n      briefs: []\n")
    env.wf.note = root_note(rows)
    old = make_card1(CC, phase="waiting", program=P, lifetime_class="conductor")
    current = make_card1(CURRENT, program=P, lifetime_class="conductor")
    path, opened, feed = install_room(
        monkeypatch, tmp_path, sessions=[old, current], wf=env.wf,
        tenures=[{"program": P, "number": 1, "session": CC},
                 {"program": P, "number": 2, "session": CURRENT}])
    for sid, number in ((CC, 1), (CURRENT, 2)):
        env.host.records[sid] = {"execution_id": sid, "native_uuid": sid[3:], "generation": 1,
            "role": "conductor", "program": P, "owner": "host", "state": "ready",
            "initialized": True, "primary_turn_open": False, "pending_message_uuids": [],
            "labels": {"kind": "conductor", "program": P, "conductor_n": str(number)}}
    env.host.records[CC]["background_tasks"] = {"task-312": {"status": "running"}}
    fake_opencode_launch(env, monkeypatch)
    # A spy records calls but executes the real Room predicate.
    original = getattr(Room, "active_conductor_blocker", None)
    assert callable(original), "Launch and preflight require the canonical Room blocker"
    seen = []
    def blocker(self, *args, **kwargs):
        seen.append((args, kwargs))
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Room, "active_conductor_blocker", blocker)
    try:
        receipt = {}
        assert result(oc_launch._run_launch(
            launch_args(model="openai/gpt-6.1-sol", variant="high", dry_run=True), receipt)) == 0
        assert seen and seen[-1][1].get("fresh") is True
        assert not env.wf.writes
        import oc_managers
        monkeypatch.setattr(oc_managers, "caller_identity", lambda: {"kind": "manager", "conversation": "ses_caller"})
        report = oc_preflight.Report()
        result(oc_preflight.prior_session(
            report, P, registry_rows(env.wf.note), model="openai/gpt-6.1-sol",
            oc_up=True, by_id={}, sessions=[], status_ok=True, status={}))
        assert not report.fail and len(seen) >= 2
        assert not any(hasattr(oc_launch, name) for name in
                       ("agy_busy_rows", "claude_busy_rows", "stopped_background_warning"))
        # run() owns the complete policy-dependent preflight, beyond the holder
        # formatter above; its read must explicitly request fresh Room policy.
        run_tree = ast.parse(inspect.getsource(oc_preflight.run))
        assert any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                   and node.func.attr == "policy"
                   and any(kw.arg == "fresh" and isinstance(kw.value, ast.Constant)
                           and kw.value.value is True for kw in node.keywords)
                   for node in ast.walk(run_tree))
        for card, owner in (
            (make_card1(CURRENT, phase="running", program=P, lifetime_class="conductor"), "host"),
            (make_card1(CURRENT, owner_gone=True, occupied=True, program=P, lifetime_class="conductor"), "gone"),
        ):
            feed.put({"id": CURRENT, "program": P, "labels": {"kind": "conductor", "program": P},
                      "created": T0 - 10, "recency": T0, "owner": owner, "card1": card})
            before_writes = list(env.wf.writes)
            with pytest.raises(SystemExit, match="no second active conductor"):
                result(oc_launch._run_launch(
                    launch_args(model="openai/gpt-6.1-sol", variant="high", dry_run=True), {}))
            assert env.wf.writes == before_writes
            blocked_report = oc_preflight.Report()
            result(oc_preflight.prior_session(
                blocked_report, P, registry_rows(env.wf.note), model="openai/gpt-6.1-sol",
                oc_up=True, by_id={}, sessions=[], status_ok=True, status={}))
            assert blocked_report.fail
        # A real current-holder turn blocks without any launch mutation.
        writer = Store.open(path)
        try:
            active = make_card1(CURRENT, phase="running", program=P, lifetime_class="conductor")
            with writer.write("meta") as tx:
                row = index.session(writer, CURRENT)
                row["facts"]["card1"] = active
                index.put_sessions(tx, [row])
                index.set_silent(tx, "claude", "fixture host is unreadable", now=T0)
            # The index-only guard is fail-closed on unreadable coverage, independent
            # of the separate fresh transport fixture used by launch above.
            room = Room.open()
            try:
                unknown = original(room, P, fresh=False, index_only=True)
                assert unknown["data"]["blocked"] is None
            finally:
                room.store.close()
        finally:
            writer.close()
        assert "task-312" not in capsys.readouterr().err
    finally:
        for store in opened:
            store.close()
