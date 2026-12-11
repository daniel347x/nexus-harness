"""F2-B C22: the retired-Conductor fence's shared helper and its three runtime guards.

Everything here is offline: the engine is a real `Store` on an ext4 temp path or in memory, the
OpenCode plugin is exercised by Node against a bound snapshot of this worktree, and no host process,
live database, Workflowy daemon or network is touched. The CLI verbs the helper fences are proven by
the CLI side's own tests, not here.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess

import pytest

from conductor_fence import (MUTATING_VERBS, ConductorHoldUnknown, conductor_hold_refusal,
                             conductor_program, conductor_wait_superseded, mutating_call,
                             require_conductor_hold, room_hold_refusal, workflowy_refusal)
from engine.meta import _lifecycle, index, rules
from engine.store import FILE_NAME, Store
from fixtures.w1_fixtures import T0, make_card1, put_tenures
import oc_common

P = "[ap:PROG01]"
N = "agy-00000000-0000-4000-8000-000000000003"      # the program's current Conductor
C = "cc-00000000-0000-4000-8000-000000000001"       # the retired Conductor -002
W = "cc-00000000-0000-4000-8000-000000000002"       # an ordinary worker
SCRIPTS = Path(__file__).resolve().parent
WORKTREE = SCRIPTS.parent


def _cards():
    return [make_card1(N, phase="done", lifetime_class="conductor", program=P, role="conductor"),
            make_card1(C, phase="done", lifetime_class="conductor", program=P, role="conductor"),
            make_card1(W, phase="running", lifetime_class="job")]


def _plant(store, *, cards, programmes, tenures, silent=()):
    """The producer fixture's own write seams, on any store (memory or the ext4 file reader tests open)."""
    rows = []
    for card in cards:
        row = {"id": card["id"], "facts": {"card1": card}, **card.get("identity", {})}
        row.setdefault("backend", rules.backend_of(row["id"]))
        row.setdefault("created", T0)
        row.setdefault("recency", T0)
        row.setdefault("updated_at", T0)
        row.setdefault("facts", {})
        row.setdefault("busy", 0)
        row.setdefault("tracked", 1)
        row.setdefault("archived", 0)
        row.setdefault("place", "UNPLACED")
        rows.append(_lifecycle(row, now=T0))
    with store.write(("meta", "seats")) as tx:
        index.put_sessions(tx, rows)
        for backend in ("claude", "opencode", "antigravity", "workflowy"):
            if backend in silent:
                index.set_silent(tx, backend, "fixture source is silent", now=T0)
            else:
                index.set_cursor(tx, backend, "0", now=T0)
        index.set_cursor(tx, "opencode.history", "0", now=T0)
        for row in programmes:
            index.put_program(tx, {"updated_at": T0, "version": 0, **row})
        grouped = {}
        for row in tenures:
            grouped.setdefault(row["program"], []).append(row)
        for programme, held in grouped.items():
            tx.execute("DELETE FROM seats_tenures WHERE scope=?", (f"program:{programme}",))
            put_tenures(tx, programme, held)
    with store.write("engine") as tx:
        tx.execute("INSERT OR REPLACE INTO engine_heartbeat(id, pass, started_at, ended_at) VALUES (1, 1, ?, ?)",
                   (T0, T0))


def _engine_dir(folder: Path, *, silent=()) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    store = Store.open(folder / FILE_NAME)
    try:
        index.ensure(store)
        from engine.seats import tenures as standing
        standing.ensure(store)
        _plant(store, cards=_cards(), programmes=[{"handle": P, "name": "Demo", "kind": "full"}],
               tenures=[{"program": P, "number": 2, "session": C, "state": "closed", "since": T0},
                        {"program": P, "number": 3, "session": N, "state": "closed", "since": T0}],
               silent=silent)
    finally:
        store.close()
    return folder


@pytest.fixture
def engine_dir(tmp_path, monkeypatch):
    """An isolated real engine the fence's own `Room.open()` reads (never the live store)."""
    folder = _engine_dir(tmp_path / "engine")
    monkeypatch.setenv("OC_ENGINE_DIR", str(folder))
    return folder


# ------------------------------------------------------------------ the shared helper: verb set and birth

def test_mutating_call_reads_the_closed_verb_set_across_native_spellings():
    for family, verbs in MUTATING_VERBS.items():
        for verb in verbs:
            assert mutating_call(f"mcp__workflowy__{family}", {"verb": verb, "params": {}}) == (family, verb)
            assert mutating_call(f"mcp_workflowy_{family}", {"verb": verb}) == (family, verb)
            assert mutating_call(f"workflowy_{family}", {"verb": verb}) == (family, verb)
            lazy = {"ServerName": "workflowy", "ToolName": family,
                    "Arguments": json.dumps({"verb": verb, "params": {}})}
            assert mutating_call("call_mcp_tool", lazy) == (family, verb)
    for verb in ("read", "search", "ancestors", "resolve", "describe", "scry", "export"):
        assert mutating_call("mcp__workflowy__node", {"verb": verb}) is None
    for verb in ("dock.peek", "dock.render", "dock.list", "point.read", "point.resolve"):
        assert mutating_call("mcp__workflowy__anchor", {"verb": verb}) is None
    for verb in ("purge.preview", "describe"):
        assert mutating_call("mcp__workflowy__tag", {"verb": verb}) is None
    for other in ("mcp__workflowy__glimpse", "mcp__workflowy__beacon", "mcp__workflowy__slice_group",
                  "mcp__workflowy__system", "workflowy_glimpse", "shell", "read", ""):
        assert mutating_call(other, {"verb": "edit"}) is None
    assert mutating_call("call_mcp_tool", {"ServerName": "ssh-gpu1", "ToolName": "node",
                                           "Arguments": {"verb": "edit"}}) is None
    assert mutating_call("mcp__workflowy__node", "not json") is None
    assert mutating_call("mcp__workflowy__node", {"verb": "EDIT"}) is None


def test_the_three_runtimes_share_one_closed_verb_set():
    source = (WORKTREE / "plugins" / "retired-conductor-guard.ts").read_text(encoding="utf-8")
    table = source.split("export const MUTATING_VERBS", 1)[1].split("\n}", 1)[0]
    for family, verbs in MUTATING_VERBS.items():
        block = re.search(rf"{family}: new Set\(\[(.*?)\]\)", table, re.S)
        assert block, f"the plugin has no {family} set"
        assert set(re.findall(r'"([^"]+)"', block.group(1))) == set(verbs), family
    host = (WORKTREE / "scripts" / "claude_headless" / "host.py").read_text(encoding="utf-8")
    neon = (WORKTREE / "scripts" / "claude_headless" / "antigravity.py").read_text(encoding="utf-8")
    assert "from conductor_fence import workflowy_refusal" in host
    assert "from conductor_fence import workflowy_refusal" in neon


def test_conductor_program_reads_the_birth_and_never_a_title():
    assert conductor_program({"lifetime_class": "conductor", "program": P}) == P
    assert conductor_program({"kind": "conductor", "program": P}) == P
    assert conductor_program({"kind": "conductor_fork", "program": P}) == P
    assert conductor_program({"standing_role": "conductor", "program": P}) == P
    assert conductor_program({"lifetime_class": "job", "program": P}) is None
    assert conductor_program({"lifetime_class": "manager", "program": P}) is None
    assert conductor_program({"lifetime_class": "conductor"}) is None
    assert conductor_program({}, role="Manager") is None
    assert conductor_program(None) is None


# ------------------------------------------------------------------ the one Room.holds authority

def test_room_hold_refusal_allows_the_holder_and_refuses_the_retired(engine_dir):
    assert room_hold_refusal(P, N) is None
    assert room_hold_refusal(f"program:{P}", N) is None
    assert room_hold_refusal(P, C) == f"You are retired: Conductor -003 holds {P}; end your turn."


def test_room_hold_refusal_fails_closed_on_an_unreadable_store(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "missing"))
    refusal = room_hold_refusal(P, N)
    assert refusal.startswith(f"Cannot verify Conductor hold for {P}:")
    assert refusal.endswith("; refusing write.")


def test_room_hold_refusal_fails_closed_on_unknown_coverage(engine_dir):
    _engine_dir(engine_dir, silent=("antigravity",))
    refusal = room_hold_refusal(P, N)
    assert refusal.startswith(f"Cannot verify Conductor hold for {P}:")
    assert "refusing write" in refusal


def test_conductor_hold_refusal_no_ops_for_every_other_role(engine_dir):
    assert conductor_hold_refusal(P, session=W) is None        # a worker is never fenced
    assert conductor_hold_refusal(P, session=N) is None        # the holder may write
    assert conductor_hold_refusal(P, session=C) is not None    # the retired Conductor may not
    assert conductor_hold_refusal(P, session="cc-not-a-session") is None
    assert conductor_hold_refusal(session=C) is not None       # A new-root start still checks its own program.


def test_require_conductor_hold_prints_the_canonical_reason_and_exits_five(engine_dir, capsys):
    require_conductor_hold(P, session=N)                        # the holder passes untouched
    require_conductor_hold(P, session=W)                        # a worker passes untouched
    with pytest.raises(SystemExit) as stop:
        require_conductor_hold(P, session=C)
    assert stop.value.code == 5
    assert capsys.readouterr().err.strip() == f"You are retired: Conductor -003 holds {P}; end your turn."


def _caller_identity_shape(sid: str, *, backend: str, number: int) -> dict:
    """The exact dict `oc_managers.caller_identity()` hands `oc.sh steer` (its session key is `conversation`)."""
    from oc_managers import identity_of
    return identity_of({"conversation": sid, "backend": backend, "manager": False, "numbers": []},
                       {"execution_id": sid, "role": "conductor", "program": P,
                        "labels": {"registry_n": number}})


def test_caller_identity_conversation_is_the_conductor_session_key(engine_dir):
    """`oc.sh steer --manager` hands the fence caller_identity(): its `conversation` is the session id."""
    holder = _caller_identity_shape(N, backend="antigravity", number=3)
    assert holder["conversation"] == N
    assert not ({"session", "id", "execution_id"} & set(holder))
    assert conductor_hold_refusal(P, caller=holder) is None
    require_conductor_hold(P, caller=holder)                    # the active holder passes untouched
    retired = _caller_identity_shape(C, backend="claude", number=2)
    assert conductor_hold_refusal(P, caller=retired) == f"You are retired: Conductor -003 holds {P}; end your turn."
    with pytest.raises(SystemExit) as stop:
        require_conductor_hold(P, caller=retired)
    assert stop.value.code == 5


@pytest.mark.parametrize("identity", [
    {"kind": "conductor", "program": P},                            # no session key at all
    {"kind": "conductor", "program": P, "conversation": ""},        # an empty session identity
    {"kind": "conductor", "program": P, "conversation": None},      # an unread session identity
    {"kind": "conductor", "program": P, "conversation": 42},        # not a session id spelling
])
def test_a_conductor_identity_without_a_usable_session_still_fails_closed(
        identity, tmp_path, monkeypatch, capsys):
    """No usable session identity is never permission, and is refused before the store is even opened."""
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "missing"))
    with pytest.raises(SystemExit) as stop:
        require_conductor_hold("[ap:NEW001]", caller=identity)
    assert stop.value.code == 5
    assert "the known Conductor has no session identity" in capsys.readouterr().err
    assert not (tmp_path / "missing").exists()


def test_steer_manager_lets_its_caller_identity_conductor_through_and_fences_the_retired(
        engine_dir, monkeypatch):
    """The live `oc.sh steer --manager` path: caller_identity()'s `conversation` reaches Room.holds."""
    import asyncio
    import oc_steer
    sent = []
    monkeypatch.setattr(oc_steer, "read_text_source", lambda *a: "Report the fixture result.")
    async def manager_send(*a, **kw):
        sent.append("manager send")
        return 0
    monkeypatch.setattr(oc_steer, "run_manager", manager_send)
    args = oc_steer.build_parser().parse_args(["--manager", "primary", "--asks", "--file", "fixture"])
    monkeypatch.setattr(oc_steer, "identify",
                        lambda: _caller_identity_shape(N, backend="antigravity", number=3))
    assert asyncio.run(oc_steer.run(args)) == 0                 # the active holder reaches the send
    assert sent == ["manager send"]
    monkeypatch.setattr(oc_steer, "identify",
                        lambda: _caller_identity_shape(C, backend="claude", number=2))
    with pytest.raises(SystemExit) as stop:
        asyncio.run(oc_steer.run(args))
    assert stop.value.code == 5
    assert sent == ["manager send"]                             # the retired Conductor never reaches it


@pytest.mark.parametrize("caller", [
    {"session": C, "role": "conductor", "program": P},
    {"id": C, "lifetime_class": "conductor", "program": P},
    {"session": C, "role": "conductor_fork", "program": P},
    {"execution_id": C, "labels": {"kind": "conductor_fork", "program": P}},
])
def test_known_conductor_identity_never_passes_an_unopenable_store(caller, tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "missing"))
    with pytest.raises(SystemExit) as stop:
        require_conductor_hold("[ap:NEW001]", caller=caller)
    assert stop.value.code == 5
    assert not (tmp_path / "missing").exists()


@pytest.mark.parametrize("caller", [None, {"role": "manager", "program": P},
                                  {"role": "worker", "program": P}, {"role": "helper", "program": P}])
def test_unclassified_or_non_conductor_cli_keeps_pass_through_without_a_store(caller, tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "missing"))
    require_conductor_hold("[ap:NEW001]", caller=caller)
    assert not (tmp_path / "missing").exists()


def test_known_identity_in_an_unanswered_envelope_still_requires_a_true_hold(monkeypatch):
    from types import SimpleNamespace
    from engine.room import Room
    calls = []
    room = SimpleNamespace(
        me=lambda **kw: {"ok": False, "data": {"session": C, "role": "conductor", "program": P}},
        holds=lambda scope, **kw: calls.append((scope, kw)) or {"ok": True, "data": {"ok": None}},
        store=SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: room))
    with pytest.raises(SystemExit) as stop:
        require_conductor_hold("[ap:NEW001]")
    assert stop.value.code == 5
    assert calls == [(f"program:{P}", {"session": C, "role": "conductor", "index_only": True})]


@pytest.mark.parametrize("target,self_resume", [("[ap:NEW001]", False), (P, True)])
@pytest.mark.parametrize("sid,retired", [(N, False), (C, True)])
def test_launch_and_quick_check_the_callers_bound_program_before_new_root_or_successor(
        target, self_resume, sid, retired, engine_dir, monkeypatch):
    import argparse
    import asyncio
    import oc_launch
    import oc_quick
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", sid)

    class ReachedLaunch(BaseException):
        pass

    def reached():
        raise ReachedLaunch()

    monkeypatch.setattr(oc_launch, "oc_sessions", reached)
    args = argparse.Namespace(program=target, dry_run=False, seeded=not self_resume,
        resume=False, self_resume=self_resume, authority="[ap:AUTH01]", model="provider/model", brief=[])
    if retired:
        for action in (oc_quick.conductor_launch_fence, lambda: asyncio.run(oc_launch._run_launch(args, {}))):
            with pytest.raises(SystemExit) as stop:
                action()
            assert stop.value.code == 5
    else:
        oc_quick.conductor_launch_fence()
        with pytest.raises(ReachedLaunch):
            asyncio.run(oc_launch._run_launch(args, {}))
        require_conductor_hold(target, session=sid)


def _caller_identity(engine_dir, monkeypatch, key, sid, *, role="conductor"):
    for name in ("CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    if key is not None:
        monkeypatch.setenv(key, sid)
    lifetime = "conductor" if role == "conductor" else "manager" if role == "Manager" else "job"
    with Store.open(engine_dir / FILE_NAME) as store:
        _plant(store, cards=[*_cards(), make_card1(sid, phase="done", role=role,
                                                  lifetime_class=lifetime, program=P)],
               programmes=[{"handle": P, "name": "Demo", "kind": "full"}],
               tenures=[{"program": P, "number": 2, "session": sid, "state": "closed", "since": T0},
                        {"program": P, "number": 3, "session": N, "state": "closed", "since": T0}])


def _offline_question(monkeypatch):
    """Actual ask control flow with inert send, receipt, ledger and target adapters."""
    from types import SimpleNamespace
    import oc_ask
    import oc_claude
    import oc_managers
    from engine.seats import ResolveStatus, address
    mutations = []
    monkeypatch.setattr(oc_managers, "read_own", lambda *a, **kw: None)
    monkeypatch.setattr(oc_ask, "read_text_source", lambda *a: "Report the fixture result.")
    monkeypatch.setattr(oc_ask, "_resolve_target", lambda target: address.Resolved(
        target, "session", target=W, status=ResolveStatus.LIVE, session=W, canonical="session:" + W))
    host = SimpleNamespace(health={"implemented": []})
    monkeypatch.setattr(oc_claude, "connect", lambda **kw: host)
    monkeypatch.setattr(oc_ask.oc_backend, "resolve_claude_id", lambda sid, *a, **kw: sid)
    def send(*args, **kw):
        mutations.append("host send")
        return "fixture-message", "asked in its own turn", {"role": "worker", "labels": {}}, []
    monkeypatch.setattr(oc_ask, "send_claude", send)
    monkeypatch.setattr(oc_ask, "wait_claude", lambda *a, **kw: ("answered", "The fixture is complete."))
    monkeypatch.setattr(oc_claude, "context_of", lambda *a, **kw: {"line": ""})
    monkeypatch.setattr(oc_ask, "ledger_save", lambda entry: mutations.append("question receipt"))
    monkeypatch.setattr(oc_ask, "QuestionDigest", lambda *a: SimpleNamespace(
        record=lambda: None, prepare=lambda *a, **kw: None))
    return mutations


@pytest.mark.parametrize("key,sid", [
    ("CC_CONTEXT_EXECUTION_ID", C),
    ("AGY_CONTEXT_EXECUTION_ID", "agy-00000000-0000-4000-8000-000000000004"),
    ("OPENCODE_SESSION_ID", "ses_retired0001"),
])
@pytest.mark.parametrize("command", ["steer", "steer desk", "steer engine", "ask"])
def test_retired_cli_caller_is_fenced_without_host_identity_or_after_label_override(
        engine_dir, monkeypatch, key, sid, command):
    import asyncio
    import oc_ask
    import oc_steer
    _caller_identity(engine_dir, monkeypatch, key, sid)
    mutations = _offline_question(monkeypatch)
    monkeypatch.setattr(oc_steer, "read_text_source", lambda *a: "Report the fixture result.")
    async def send(*a, **kw):
        mutations.append("manager send")
        return 0
    monkeypatch.setattr(oc_steer, "run_manager", send)
    args = ["--manager", "primary", "--asks", "--file", "fixture"]
    args += ["--desk", "014"] if command == "steer desk" else []
    parsed = oc_steer.build_parser().parse_args(args)
    if command == "steer engine":
        parsed.engine = "Engine fixture"  # The existing code-only owner path, not a public parser flag.
    with pytest.raises(SystemExit) as stop:
        if command == "ask":
            oc_ask.main([W, "--file", "fixture", "--no-record", "--max", "1"])
        else:
            asyncio.run(oc_steer.run(parsed))
    assert stop.value.code == 5
    assert mutations == []


@pytest.mark.parametrize("role", ["worker", "Manager", "desk", "operator"])
def test_non_conductor_cli_callers_still_send_and_receive_normally(engine_dir, monkeypatch, role):
    import asyncio
    import oc_ask
    import oc_steer
    _caller_identity(engine_dir, monkeypatch, None if role == "operator" else "CC_CONTEXT_EXECUTION_ID",
                     W, role=role)
    mutations = _offline_question(monkeypatch)
    monkeypatch.setattr(oc_steer, "read_text_source", lambda *a: "Report the fixture result.")
    async def send(*a, **kw):
        mutations.append("manager send")
        return 0
    monkeypatch.setattr(oc_steer, "run_manager", send)
    args = ["--manager", "primary", "--asks", "--file", "fixture"]
    if role == "desk":
        args += ["--desk", "014"]
    assert asyncio.run(oc_steer.run(oc_steer.build_parser().parse_args(args))) == 0
    assert oc_ask.main([W, "--file", "fixture", "--no-record", "--max", "1"]) == 0
    assert "manager send" in mutations and "host send" in mutations


@pytest.mark.parametrize("backend", ["claude", "antigravity", "opencode"])
def test_retired_self_forks_exit_five_via_room_before_any_host_fork(
        engine_dir, monkeypatch, backend):
    from types import SimpleNamespace
    import oc_seat
    key, sid = {
        "claude": ("CC_CONTEXT_EXECUTION_ID", C),
        "antigravity": ("AGY_CONTEXT_EXECUTION_ID", "agy-00000000-0000-4000-8000-000000000004"),
        "opencode": ("OPENCODE_SESSION_ID", "ses_retired0001"),
    }[backend]
    _caller_identity(engine_dir, monkeypatch, key, sid)
    env = {key: sid, "CC_CONTEXT_BINDING": "fixture", "AGY_CONTEXT_BINDING": "fixture"}
    record = {"execution_id": sid, "role": "conductor", "labels": {"program_core": "PROG01", "registry_n": 2}}
    mutations = []
    host = SimpleNamespace(call=lambda *a, **kw: record)
    monkeypatch.setattr(oc_seat.oc_doorbell, "nearest_runtime", lambda env: backend)
    monkeypatch.setattr(oc_seat.oc_claude, "connect", lambda *a, **kw: host)
    monkeypatch.setattr(oc_seat.oc_claude, "host_manager_forks", lambda h: True)
    monkeypatch.setattr(oc_seat.oc_claude, "host_conductor_forks", lambda h: True)
    monkeypatch.setattr(oc_seat.oc_agy, "connect", lambda *a, **kw: host)
    monkeypatch.setattr(oc_seat.oc_agy, "supports_fork", lambda h: True)
    monkeypatch.setattr(oc_seat.oc_agy, "state", lambda *a: record)
    monkeypatch.setattr(oc_seat.oc_claude, "start", lambda *a, **kw: mutations.append("Claude fork"))
    monkeypatch.setattr(oc_seat.oc_agy, "fork", lambda *a, **kw: mutations.append("Neon fork"))
    monkeypatch.setattr(oc_common, "current_conductor", lambda *a: pytest.fail("No Workflowy authority fallback"))
    with pytest.raises(SystemExit) as stop:
        if backend == "antigravity":
            oc_seat._start_conductor_fork_agy(returns=[], note=None, env=env)
        else:
            oc_seat.start_conductor_fork(returns=[], note=None, environ=env)
    assert stop.value.code == 5
    assert mutations == []


def _self_fork_backend(backend):
    """One valid native calling identity for the two host-verified self-fork doors."""
    if backend == "claude":
        return "CC_CONTEXT_EXECUTION_ID", C
    return "AGY_CONTEXT_EXECUTION_ID", "agy-00000000-0000-4000-8000-000000000004"


def _self_fork_engine(tmp_path, monkeypatch, backend, *, holder):
    """A healthy store with ``holder`` live; a successor scenario keeps the caller out of meta_sessions."""
    _, me = _self_fork_backend(backend)
    folder = tmp_path / f"{backend}-engine"
    folder.mkdir(parents=True)
    store = Store.open(folder / FILE_NAME)
    try:
        index.ensure(store)
        from engine.seats import tenures as standing
        standing.ensure(store)
        cards = [make_card1(holder, phase="done", lifetime_class="conductor", program=P, role="conductor"),
                 make_card1(W, phase="running", lifetime_class="job")]
        tenures = [{"program": P, "number": 2, "session": holder, "state": "closed", "since": T0}]
        if holder == N:
            tenures.insert(0, {"program": P, "number": 2, "session": me, "state": "closed", "since": T0})
            tenures[1]["number"] = 3
        _plant(store, cards=cards, programmes=[{"handle": P, "name": "Demo", "kind": "full"}],
               tenures=tenures)
    finally:
        store.close()
    monkeypatch.setenv("OC_ENGINE_DIR", str(folder))


def _stub_self_fork_host(monkeypatch, backend):
    """Verified host reads plus spies: crossing the fence raises a marker before any launch machinery."""
    from types import SimpleNamespace
    import oc_seat
    key, me = _self_fork_backend(backend)
    env = {key: me, "CC_CONTEXT_BINDING": "fixture", "AGY_CONTEXT_BINDING": "fixture"}
    record = {"execution_id": me, "role": "conductor", "model": "fixture-model",
              "labels": {"program_core": "PROG01", "registry_n": 2}}
    host = SimpleNamespace(call=lambda *a, **kw: record)
    mutations = []
    monkeypatch.setattr(oc_seat.oc_doorbell, "nearest_runtime", lambda env: backend)
    monkeypatch.setattr(oc_seat.oc_claude, "connect", lambda *a, **kw: host)
    monkeypatch.setattr(oc_seat.oc_claude, "host_manager_forks", lambda h: True)
    monkeypatch.setattr(oc_seat.oc_claude, "host_conductor_forks", lambda h: True)
    monkeypatch.setattr(oc_seat.oc_agy, "connect", lambda *a, **kw: host)
    monkeypatch.setattr(oc_seat.oc_agy, "supports_fork", lambda h: True)
    monkeypatch.setattr(oc_seat.oc_agy, "state", lambda *a: record)
    monkeypatch.setattr(oc_seat.oc_claude, "start", lambda *a, **kw: mutations.append("Claude fork"))
    monkeypatch.setattr(oc_seat.oc_agy, "fork", lambda *a, **kw: mutations.append("Neon fork"))
    monkeypatch.setattr(oc_common, "current_conductor", lambda *a: pytest.fail("No Workflowy authority fallback"))
    crossed = RuntimeError("host-proven Conductor passed the hold fence")

    def after_fence(*args, **kwargs):
        raise crossed

    if backend == "claude":
        monkeypatch.setattr(oc_seat.oc_claude, "current_settings", after_fence)
    else:
        monkeypatch.setattr(oc_seat.oc_backend, "agy_launch_choice", after_fence)
    return env, crossed, mutations


def _call_self_fork(backend, env):
    import oc_seat
    if backend == "antigravity":
        return oc_seat._start_conductor_fork_agy(returns=[], note=None, env=env)
    return oc_seat.start_conductor_fork(returns=[], note=None, environ=env)


@pytest.mark.parametrize("backend", ["claude", "antigravity"])
def test_proven_conductor_self_fork_fails_closed_without_an_engine_store(
        backend, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "missing"))
    env, _, mutations = _stub_self_fork_host(monkeypatch, backend)
    with pytest.raises(SystemExit) as stop:
        _call_self_fork(backend, env)
    assert stop.value.code == 5
    error = capsys.readouterr().err.strip()
    assert error.startswith(f"Cannot verify Conductor hold for {P}:")
    assert error.endswith("; refusing write.")
    assert not (tmp_path / "missing").exists()
    assert mutations == []


@pytest.mark.parametrize("backend", ["claude", "antigravity"])
def test_proven_conductor_self_fork_refuses_an_unindexed_retired_caller(
        backend, tmp_path, monkeypatch, capsys):
    _self_fork_engine(tmp_path, monkeypatch, backend, holder=N)
    env, _, mutations = _stub_self_fork_host(monkeypatch, backend)
    with pytest.raises(SystemExit) as stop:
        _call_self_fork(backend, env)
    assert stop.value.code == 5
    assert capsys.readouterr().err.strip() == f"You are retired: Conductor -003 holds {P}; end your turn."
    assert mutations == []


@pytest.mark.parametrize("backend", ["claude", "antigravity"])
def test_proven_conductor_self_fork_holder_passes_without_an_identity_reread(
        backend, tmp_path, monkeypatch):
    from engine.room import Room
    _, me = _self_fork_backend(backend)
    _self_fork_engine(tmp_path, monkeypatch, backend, holder=me)
    env, crossed, mutations = _stub_self_fork_host(monkeypatch, backend)
    monkeypatch.setattr(Room, "session", lambda *a, **kw: pytest.fail("redundant Room.session identity read"))
    with pytest.raises(RuntimeError) as stop:
        _call_self_fork(backend, env)
    assert stop.value is crossed
    assert mutations == []


def test_conductor_wait_superseded_reports_only_a_definitive_handover(engine_dir):
    assert conductor_wait_superseded(P, N)() is False
    assert conductor_wait_superseded(P, C)() is True
    _engine_dir(engine_dir, silent=("antigravity",))
    with pytest.raises(ConductorHoldUnknown) as unknown:
        conductor_wait_superseded(P, C)()
    assert unknown.value.program == P and "unknown" in str(unknown.value)


# ------------------------------------------------------------------ the runtime records' one shared check

def test_workflowy_refusal_reads_birth_metadata_not_titles(engine_dir):
    conductor = {"labels": {"lifetime_class": "conductor", "program": P}, "role": "worker"}
    worker = {"labels": {"lifetime_class": "job"}, "role": "worker"}
    assert workflowy_refusal(conductor, C, "mcp__workflowy__node", {"verb": "edit"}) == (
        f"You are retired: Conductor -003 holds {P}; end your turn.")
    assert "You do not hold Conductor for" in workflowy_refusal(
        conductor, W, "mcp__workflowy__node", {"verb": "edit"})
    assert workflowy_refusal(conductor, C, "mcp__workflowy__node", {"verb": "read"}) is None
    assert workflowy_refusal(conductor, C, "mcp__workflowy__glimpse", {"verb": "run"}) is None
    assert workflowy_refusal(worker, C, "mcp__workflowy__node", {"verb": "edit"}) is None


# ------------------------------------------------------------------ runtime 2: the Claude host callback

class FakeHookSession:
    """Only what `NativeSession.hook_callback` touches on the retired-conductor-guard path."""

    from claude_headless.host import NativeSession as _NativeSession
    retired_conductor_hook = _NativeSession.retired_conductor_hook
    sid = C[3:]                                   # the retired Conductor -002's bare UUID
    generation = 1
    bash_in_flight = frozenset()
    adopted_turn = False

    def __init__(self, *, labels=None, program=None, role=None):
        self.record = {"labels": labels or {}, "program": program, "role": role}
        self.events, self.enqueued, self.bodies = [], [], []
        self.store = type("Store", (), {"permission": self._permission})()

    def _permission(self, sid, generation, rid, body=None, *, view="receipt", request_ref=None):
        if body is None:
            return None
        self.bodies.append(body)
        return {"behavior": body["behavior"]}

    def reset_settlement(self):
        pass

    def update(self, **values):
        self.record.update(values)

    def event(self, kind, body=None):
        self.events.append((kind, body))
        return len(self.events)

    def enqueue(self, data, kind, body):
        self.enqueued.append((kind, body, data))


def _claude_callback(session, tool_name, tool_input, rid="hook-1"):
    from claude_headless.host import NativeSession
    request = {"callback_id": "retired-conductor-guard",
               "input": {"hook_event_name": "PreToolUse", "tool_name": tool_name, "tool_input": tool_input}}
    text = json.dumps({"type": "control_request", "request": request})
    NativeSession.hook_callback(session, {"request_id": rid, "request": request}, text, 7)
    return json.loads(session.enqueued[-1][2].decode())["response"]["response"]


def test_claude_callback_denies_a_retired_conductor_mutating_workflowy_call(engine_dir):
    session = FakeHookSession(labels={"lifetime_class": "conductor", "program": P}, program=P, role="worker")
    answer = _claude_callback(session, "mcp__workflowy__node", {"verb": "edit", "params": {}})
    assert answer["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert answer["hookSpecificOutput"]["permissionDecisionReason"] == (
        f"You are retired: Conductor -003 holds {P}; end your turn.")
    assert session.bodies[-1]["behavior"] == "deny"
    assert session.bodies[-1]["retired_conductor_guard"]["reason"].startswith("You are retired:")
    assert [kind for kind, _ in session.events].count("retired_conductor_guard") == 1
    assert session.events[-1][1]["denied"] is True


def test_claude_callback_allows_reads_and_every_other_role(engine_dir):
    conductor = FakeHookSession(labels={"lifetime_class": "conductor", "program": P}, program=P)
    assert _claude_callback(conductor, "mcp__workflowy__node", {"verb": "read"}) == {}
    assert conductor.bodies[-1]["behavior"] == "no_opinion"
    worker = FakeHookSession(labels={"lifetime_class": "job"}, role="worker")
    assert _claude_callback(worker, "mcp__workflowy__node", {"verb": "edit"}) == {}
    assert worker.bodies[-1]["behavior"] == "no_opinion"


def test_claude_initialize_registers_the_deny_only_guard():
    from claude_headless.host import INITIALIZE_HOOKS, RETIRED_CONDUCTOR_HOOK, ROOT_SEARCH_HOOK
    assert INITIALIZE_HOOKS["PreToolUse"][0]["hookCallbackIds"] == [ROOT_SEARCH_HOOK]
    assert INITIALIZE_HOOKS["PreToolUse"][0]["matcher"] == "Bash|Grep|Glob"
    guard = INITIALIZE_HOOKS["PreToolUse"][1]
    assert guard["hookCallbackIds"] == [RETIRED_CONDUCTOR_HOOK]
    assert set(guard["matcher"].split("|")) == {"mcp__workflowy__node", "mcp__workflowy__anchor",
                                                "mcp__workflowy__tag"}
    assert guard["timeout"] == 3600


def test_host_witness_delegates_to_proc_witness():
    from claude_headless.host import witness
    from proc_witness import proc_witness
    live = proc_witness(os.getpid())
    assert live is not None
    assert witness(os.getpid()) == {"pid": os.getpid(), "start_ticks": str(live["start_ticks"]),
                                    "boot_id": live["boot_id"]}
    assert witness(2 ** 31 - 1) is None


# ------------------------------------------------------------------ runtime 3: the Neon pre-tool refusal

class FakeAgyStore:
    def __init__(self):
        self.events = []

    def agy_event(self, sid, generation, kind, body=None, **kwargs):
        self.events.append((kind, body))
        return len(self.events)


def test_neon_pre_tool_denies_before_any_workflowy_invocation(engine_dir):
    import asyncio
    from types import SimpleNamespace
    from claude_headless.antigravity import Runtime
    runtime = object.__new__(Runtime)
    runtime.store = FakeAgyStore()
    session = SimpleNamespace(sid=C, record={"execution_id": C, "generation": 1, "program": P,
                                            "labels": {"lifetime_class": "conductor", "program": P}})
    call = {"id": "call-1", "name": "mcp_workflowy_node", "args": {"verb": "edit", "params": {}}}
    answer = asyncio.run(Runtime.pre_tool(runtime, session, {"toolCall": call}, "", {}, 3))
    assert json.loads(answer) == {"decision": "deny",
                                 "reason": f"You are retired: Conductor -003 holds {P}; end your turn."}
    assert runtime.store.events[-1][0] == "retired_conductor_guard"
    assert runtime.store.events[-1][1]["tool_call_id"] == "call-1"


def test_neon_refusal_covers_the_lazy_route_and_leaves_other_roles_alone(engine_dir):
    from types import SimpleNamespace
    from claude_headless.antigravity import Runtime
    runtime = object.__new__(Runtime)
    runtime.store = FakeAgyStore()
    conductor = SimpleNamespace(sid=C, record={"execution_id": C, "generation": 1, "program": P,
                                              "labels": {"lifetime_class": "conductor", "program": P}})
    lazy = {"id": "call-2", "name": "call_mcp_tool",
            "args": {"ServerName": "workflowy", "ToolName": "anchor",
                     "Arguments": json.dumps({"verb": "point.capture", "params": {}})}}
    assert Runtime.retired_conductor_refusal(runtime, conductor, lazy).startswith("You are retired:")
    read = {"id": "call-3", "name": "mcp_workflowy_node", "args": {"verb": "read", "params": {}}}
    assert Runtime.retired_conductor_refusal(runtime, conductor, read) is None
    worker = SimpleNamespace(sid=W, record={"execution_id": W, "generation": 1, "labels": {}})
    edit = {"id": "call-4", "name": "mcp_workflowy_node", "args": {"verb": "edit"}}
    assert Runtime.retired_conductor_refusal(runtime, worker, edit) is None


# ------------------------------------------------------------------ runtime 1: the OpenCode plugin, by Node

GUARD_PROBE = r'''
import assert from "node:assert/strict"
const plugin = await import(process.env.GUARD_PLUGIN_URL)

const viewed = JSON.parse(process.env.GUARD_METADATA)
const program = viewed.program
const holder = process.env.GUARD_HOLDER
const sessions = {
  [holder]: { id: holder, metadata: { lifetime_class: "conductor", program } },
  [process.env.GUARD_RETIRED]: { id: process.env.GUARD_RETIRED,
                                metadata: { lifetime_class: "conductor", program } },
  [process.env.GUARD_WORKER]: { id: process.env.GUARD_WORKER, metadata: { lifetime_class: "job" } },
}
const spawns = []
const realRun = async (command, args, timeout) => {
  spawns.push([command, ...args])
  return plugin.processJSON(command, args, timeout)
}
const stubRun = async (command, args) => {
  spawns.push([command, ...args])
  return viewed.answer
}

function context() {
  const hooks = {}
  return { hooks, ctx: {
    session: { get: async ({ sessionID }) => ({ data: sessions[sessionID] }) },
    tool: { hook: async (name, callback) => { hooks[name] = callback } },
    permission: { hook: async (name, callback) => { hooks["permission." + name] = callback } },
  } }
}

async function decide(hooks, tool, input, sessionID, id) {
  await hooks["execute.before"]({ tool, input, sessionID, id })
  const event = { source: { type: "tool", id }, sessionID }
  hooks["permission.evaluate"](event)
  return event.effect === "deny" ? event.message : null
}

const out = { verbs: Object.fromEntries(Object.entries(plugin.MUTATING_VERBS).map(([k, v]) => [k, [...v]])),
              argv: plugin.holdCommand(program, holder), deadline: plugin.HOLD_DEADLINE_MS,
              oc_sh: process.env.GUARD_OC_SH }
const stub = context()
await plugin.setupRetiredConductorGuard(stub.ctx, { run: stubRun, ocSh: "/bound/scripts/oc.sh" })
out.stubbed_active = await decide(stub.hooks, "workflowy_node", { verb: "edit" }, holder, "c1")
assert.equal(spawns.at(-1)[0], "bash")
assert.deepEqual(spawns.at(-1).slice(1), ["/bound/scripts/oc.sh", ...out.argv])
out.spawns_for_stub = spawns.length

const live = context()
await plugin.setupRetiredConductorGuard(live.ctx, { ocSh: process.env.GUARD_OC_SH, run: realRun })
spawns.length = 0
out.active = await decide(live.hooks, "workflowy_node", { verb: "edit" }, holder, "c2")
out.retired = await decide(live.hooks, "workflowy_node", { verb: "edit" }, process.env.GUARD_RETIRED, "c3")
out.read_only = await decide(live.hooks, "workflowy_node", { verb: "read" }, holder, "c4")
out.glimpse = await decide(live.hooks, "workflowy_glimpse", { verb: "run" }, holder, "c5")
out.worker = await decide(live.hooks, "workflowy_node", { verb: "edit" }, process.env.GUARD_WORKER, "c6")
out.live_spawns = spawns.length
out.argv_live = spawns[0]
console.log(JSON.stringify(out))
'''


def _bound_snapshot(tmp_path: Path) -> Path:
    from test_published_source_fixture import stage_bound_worktree_view
    return stage_bound_worktree_view(tmp_path / "snapshot")


def _run_guard_probe(tmp_path, engine: Path, *, program=P, answer='{"ok": true, "data": {"ok": true}}'):
    snapshot = _bound_snapshot(tmp_path)
    script = tmp_path / "guard_probe.mjs"
    script.write_text(GUARD_PROBE, encoding="utf-8")
    env = {**os.environ, "OC_ENGINE_DIR": str(engine), "GUARD_PLUGIN_URL": (WORKTREE / "plugins" /
           "retired-conductor-guard.ts").as_uri(), "GUARD_OC_SH": str(snapshot / "scripts" / "oc.sh"),
           "GUARD_METADATA": json.dumps({"program": program, "answer": json.loads(answer)}),
           "GUARD_HOLDER": N, "GUARD_RETIRED": C, "GUARD_WORKER": W}
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=180, env=env)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_opencode_plugin_denies_through_the_exact_launcher(tmp_path):
    engine = _engine_dir(tmp_path / "engine")
    out = _run_guard_probe(tmp_path, engine)
    assert out["stubbed_active"] is None           # both ok's true: the call proceeds
    assert out["active"] is None
    assert out["retired"] == f"You are retired: Conductor -003 holds {P}; end your turn."
    assert out["read_only"] is None and out["glimpse"] is None and out["worker"] is None
    assert out["spawns_for_stub"] == 1            # the stub run saw exactly one question
    assert out["live_spawns"] == 2                # only the two mutating Conductor calls reached the launcher
    assert out["argv"][:2] == ["room", "holds"] and out["argv"][2] == f"program:{P}"
    assert out["argv"][3:] == ["--session", N, "--index-only", "--json"]
    assert out["argv_live"] == ["bash", out["oc_sh"], *out["argv"]]
    assert out["deadline"] == 5000
    assert {family: sorted(verbs) for family, verbs in out["verbs"].items()} == {
        family: sorted(verbs) for family, verbs in MUTATING_VERBS.items()}


def test_opencode_plugin_fails_closed_when_the_engine_is_unreadable(tmp_path):
    out = _run_guard_probe(tmp_path, tmp_path / "missing", answer='{"ok": true, "data": {"ok": null}}')
    assert out["active"].startswith(f"Cannot verify Conductor hold for {P}:")
    assert out["retired"].startswith(f"Cannot verify Conductor hold for {P}:")
    assert out["retired"].endswith("; refusing write.")


def test_the_exact_launcher_answers_holds_in_a_whole_isolated_snapshot(tmp_path):
    from test_published_source_fixture import stage_bound_worktree_view
    engine = _engine_dir(tmp_path / "engine")
    snapshot = stage_bound_worktree_view(tmp_path / "snapshot")
    env = {**os.environ, "OC_ENGINE_DIR": str(engine)}
    command = ["bash", str(snapshot / "scripts" / "oc.sh"), "room", "holds", f"program:{P}",
               "--session", N, "--index-only", "--json"]
    active = subprocess.run(command, capture_output=True, text=True, timeout=120, env=env)
    assert active.returncode == 0, active.stderr
    assert json.loads(active.stdout)["data"]["ok"] is True
    retired = subprocess.run([*command[:6], C, *command[7:]], capture_output=True, text=True, timeout=120, env=env)
    assert retired.returncode == 0, retired.stderr
    envelope = json.loads(retired.stdout)
    assert envelope["ok"] is True and envelope["data"]["ok"] is False
    assert envelope["data"]["refusal"] == f"You are retired: Conductor -003 holds {P}; end your turn."
    absent = {**os.environ, "OC_ENGINE_DIR": str(tmp_path / "missing")}
    unknown = subprocess.run(command, capture_output=True, text=True, timeout=120, env=absent)
    assert unknown.returncode == 5
    envelope = json.loads(unknown.stdout)
    assert envelope["data"] is None and envelope["error"]["code"] == "unknown_coverage"


@pytest.mark.parametrize("sid,code", [(N, None), (C, 9), (W, None)])
def test_cli_wait_arm_uses_real_hold_tristate(engine_dir, monkeypatch, sid, code):
    import oc_seat
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", sid)
    program, session, refused = oc_seat.conductor_wait_fence()
    assert refused == code
    assert (program, session) == ((None, None) if sid == W else (P, sid))


@pytest.mark.parametrize("target", ["cc-target", "agy-target", "ses_target"])
def test_wait_any_detects_real_mid_wait_retirement_on_each_backend(engine_dir, monkeypatch, target):
    import oc_seat
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", N)

    def wait(sid, *args, superseded=None, **kwargs):
        assert superseded() is None
        with Store.open(engine_dir / FILE_NAME) as store:
            with store.write("seats") as tx:
                tx.execute("DELETE FROM seats_tenures WHERE scope=?", (f"program:{P}",))
                put_tenures(tx, P, [{"number": 2, "session": C}, {"number": 3, "session": N},
                                    {"number": 4, "session": W}])
        assert "Conductor -004" in superseded()
        return 9

    monkeypatch.setattr(oc_seat.oc_claude, "wait", wait)
    monkeypatch.setattr(oc_seat.oc_agy, "wait", wait)
    monkeypatch.setattr(oc_seat, "do_wait", wait)
    assert oc_seat.wait_any(target, 30) == 9


def test_wait_any_unknown_lap_is_not_completion_or_handover(engine_dir, monkeypatch):
    import oc_seat
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", N)

    def wait(sid, *args, superseded=None, **kwargs):
        _engine_dir(engine_dir, silent=("antigravity",))
        superseded()
        raise AssertionError("unknown authority must not complete the wait")

    monkeypatch.setattr(oc_seat.oc_agy, "wait", wait)
    assert oc_seat.wait_any("agy-target", 30) == 5


def test_program_cli_owners_refuse_the_retired_before_effects(engine_dir, monkeypatch):
    import argparse
    import asyncio
    import oc_allocator_queue
    import oc_card
    import oc_pause
    import oc_quick
    import oc_registry
    import oc_relay
    import oc_seal
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", C)
    actions = [
        lambda: asyncio.run(oc_registry.run(argparse.Namespace(command="close", program=P))),
        lambda: asyncio.run(oc_pause.run(argparse.Namespace(program=P, status=False, undo=False, by="Dan",
                                                            why=None, ref=None, via="cli", dry_run=False, json=False))),
        lambda: asyncio.run(oc_seal.run(argparse.Namespace(program=P, unsealed=False, via="manager",
                                                           dry_run=False, json=False, authority="[ap:AUTH01]",
                                                           reopen=False, root_missing=False))),
        oc_quick.conductor_launch_fence, lambda: oc_card.require_hold(P),
        lambda: oc_allocator_queue.require_holds([P]), lambda: oc_relay.require_program_hold(P),
    ]
    for action in actions:
        with pytest.raises(SystemExit) as stop:
            action()
        assert stop.value.code == 5


def test_seat_and_launch_funnels_refuse_the_retired_before_starting(engine_dir, monkeypatch):
    import argparse
    import asyncio
    import oc_launch
    import oc_seat
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", C)
    monkeypatch.setattr(oc_seat, "cast_agent", lambda agent: None)
    args = argparse.Namespace(program=P, dry_run=False, seeded=True, resume=False, self_resume=False,
                              authority="[ap:AUTH01]", model="provider/model", brief=[])
    actions = [
        lambda: asyncio.run(oc_launch._run_launch(args, {})),
        lambda: oc_seat.create_base(program=P, agent="quick-x", model="provider/model", role="worker", maps=[],
                                    skyview=None, skyview_note="", lines=[], label=None, conductor=None),
        lambda: oc_seat.start_quick_fork(source="ses_source", before=None, socket="[ap:SOCK01]", program=P),
        lambda: oc_seat.start_dispatch(agent="quick-x", socket="[ap:SOCK01]", program=P),
        lambda: oc_seat.start_quick(agent="quick-x", socket="[ap:SOCK01]", program=P),
    ]
    for action in actions:
        with pytest.raises(SystemExit) as stop:
            action()
        assert stop.value.code == 5
