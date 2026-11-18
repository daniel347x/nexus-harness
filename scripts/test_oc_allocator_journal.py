"""WO-3: indexed action recovery preserves the original replay, without look reads."""
import copy
import json
from pathlib import Path
import random
import sqlite3
import time

import pytest

import oc_allocator_loop as loop


def full_scan(directory):
    """The pre-WO-3 reader, kept here only as the independent test oracle."""
    return [action for path in sorted((directory / "looks").glob("*.json"))
            if not path.name.endswith(".problem.json")
            for action in json.loads(path.read_text()).get("actions", [])
            if action.get("attempted")]


def steer(ident, at, lines, *, seats=(), **extra):
    return {"id": ident, "at": at, "kind": "steer", "key": "example", "attempted": True,
            "arguments": [], "text": "A fixture steer.", "wait": None,
            "after": {"lines": lines, "seats": {"workers": list(seats)},
                      "role_seats": {}, "audit_level": "standard", "logins": {}},
            "before": {"lines": lines - 1}, **extra}


def save(directory, name, actions, **extra):
    path = directory / "looks" / name
    loop.atomic_json(path, {"actions": actions, **extra})
    return path


def deny_look_reads(monkeypatch, directory):
    original = Path.open
    opened = []

    def guarded(path, *args, **kwargs):
        mode = args[0] if args else kwargs.get("mode", "r")
        if path.parent == directory / "looks" and "r" in mode:
            opened.append(str(path))
            pytest.fail(f"Action recovery opened a full look: {path.name}")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded)
    return opened


@pytest.mark.parametrize("count", [100, 1000])
def test_history_ignores_large_saved_looks(tmp_path, monkeypatch, count):
    save(tmp_path, "00000.json", [steer("first", 1, 1)])
    loop.attempted_actions(tmp_path)
    large = save(tmp_path, "00001.json", [], payload="x" * 1024 * 1024)
    for index in range(2, count + 1):
        (large.parent / f"{index:05d}.json").hardlink_to(large)
    opened = deny_look_reads(monkeypatch, tmp_path)
    state = loop.initial_state()
    loop.reconcile_actions(state, loop.attempted_actions(tmp_path))
    assert state["programs"]["example"]["lines"] == 1
    assert opened == []


@pytest.mark.parametrize("last_at", [0, 1, 2, 3, 4, 5, 20])
@pytest.mark.parametrize("current_lines", [0, 2, 7])
def test_indexed_replay_equals_original_on_varied_states(tmp_path, monkeypatch,
                                                       last_at, current_lines):
    a, b = {"seat": "a", "agent": "a"}, {"seat": "b", "agent": "b"}
    actions = [
        steer("a", 1, 1, seats=[a], credit_at_change={"pool": 1}),
        steer("b", 2, 2, seats=[b], credit_at_change={"pool": 2}),
        steer("c", 3, 2, seats=[a], line_credit_at_change={"pool": 3}),
        steer("d", 4, 3, seats=[a], receipt={"delivery_state": "not sent"}),
        steer("e", 5, 2, seats=[a]),
        {"id": "start", "at": 6, "kind": "start", "key": "queued", "attempted": True,
         "real_attempt": True, "result": {"exit_code": 0, "stdout": "root [ap:QUEUED]"}},
        {"id": "edge", "at": 7, "kind": "login_switch", "key": "login:chatgpt",
         "pool": "chatgpt", "attempted": True, "edge_anchor": 7},
        {"id": "notice", "at": 8, "kind": "manager_notice", "key": "manager:recommendations",
         "attempted": True, "sequence": 1, "notice_schema": "allocator-manager-notice/1",
         "recommendations": {}, "receipt": {"delivery_state": "unknown"}},
        {**steer("dry", 9, 9), "attempted": False},
    ]
    actions[1]["after"]["sensitive"] = {"piece": "Keep the named audit."}
    for index, action in enumerate(actions):
        save(tmp_path, f"{index:03d}.json", [action])
    save(tmp_path, "ignored.problem.json", [], payload="Not an action record.")
    originals = {path: path.read_bytes() for path in (tmp_path / "looks").iterdir()}
    state = loop.initial_state()
    state.update(mode="acting", acting_on=["*"], last_look_at=0)
    state["programs"]["example"] = {
        "lines": current_lines, "seats": {"workers": [b]}, "role_seats": {},
        "last_steer_at": last_at, "credit_hours": {"pool": 9},
        "line_credit_hours": {"pool": 8}, "since": -10, "line_change_at": -20}
    expected = copy.deepcopy(state)
    loop.reconcile_actions(expected, full_scan(tmp_path))
    history = loop.attempted_actions(tmp_path)
    deny_look_reads(monkeypatch, tmp_path)
    loop.reconcile_actions(state, loop.attempted_actions(tmp_path))
    assert state == expected
    assert max(a["at"] for a in history if a["kind"] == "steer" and
               a.get("before", {}).get("lines") != a["after"]["lines"] and
               a.get("receipt", {}).get("delivery_state") != "not sent") == 5
    monkeypatch.undo()
    assert {path: path.read_bytes() for path in originals} == originals


@pytest.mark.parametrize("count", [100, 1000, 10000])
def test_many_attempts_have_a_small_indexed_read(tmp_path, monkeypatch, request, count):
    (tmp_path / "looks").mkdir()
    for index in range(count):
        # These are pre-existing fixtures, not durability tests: avoid 20,000 fsyncs.
        (tmp_path / "looks" / f"{index:05d}.json").write_text(json.dumps({
            "actions": [steer(f"action-{index}", index + 1, 1 + index % 2)]}))
    oracle = loop.initial_state()
    loop.reconcile_actions(oracle, full_scan(tmp_path))
    loop.attempted_actions(tmp_path)
    deny_look_reads(monkeypatch, tmp_path)
    started = time.perf_counter()
    history = loop.attempted_actions(tmp_path)
    state = loop.initial_state()
    loop.reconcile_actions(state, history)
    elapsed = time.perf_counter() - started
    assert state == oracle
    assert len(history) < 20
    assert elapsed < .1
    request.node.user_properties.extend([
        ("recorded_actions", count), ("recovered_actions", len(history)),
        ("recovery_seconds", elapsed),
        ("recovered_payload_bytes", len(loop.canonical(history).encode()))])


def test_indexed_transitions_match_replay_with_ties_and_out_of_order_looks(tmp_path):
    rng = random.Random(2609)
    seats = [{"seat": name, "agent": name} for name in ("a", "b", "c")]
    for index in range(150):
        action = steer(str(rng.randrange(8)), rng.randrange(1, 80), rng.randrange(4),
                       seats=rng.sample(seats, rng.randrange(4)))
        action["key"] = f"program-{rng.randrange(3)}"
        action["before"] = {"lines": rng.randrange(4)}
        if rng.randrange(4) == 0:
            action["receipt"] = {"delivery_state": "not sent"}
        if rng.randrange(3) == 0:
            action["after"]["sensitive"] = {"piece": f"Piece {index}."}
        action["credit_at_change"] = {"pool": index}
        save(tmp_path, f"{index:04d}.json", [action])
    full = full_scan(tmp_path)
    history = loop.attempted_actions(tmp_path)
    for floor in (0, 1, 12, 30, 50, 79, 80):
        for lines in (0, 1, 3):
            state = loop.initial_state()
            state["programs"] = {f"program-{i}": {
                "lines": lines, "seats": {"workers": seats[:i]}, "last_steer_at": floor,
                "since": -1, "line_change_at": -2, "credit_hours": {"pool": 99}}
                for i in range(3)}
            expected = copy.deepcopy(state)
            loop.reconcile_actions(expected, full)
            loop.reconcile_actions(state, history)
            assert state == expected


def test_interrupted_backfill_rolls_back_and_is_idempotent(tmp_path, monkeypatch):
    first = save(tmp_path, "first.json", [steer("one", 1, 1)])
    second = save(tmp_path, "second.json", [steer("two", 2, 2)])
    originals = {path: path.read_bytes() for path in (first, second)}
    reader = loop.read_json

    def interrupted(path, *args):
        if Path(path) == second:
            raise RuntimeError("The fixture interrupted the backfill.")
        return reader(path, *args)

    monkeypatch.setattr(loop, "read_json", interrupted)
    with pytest.raises(RuntimeError, match="backfill"):
        loop.attempted_actions(tmp_path)
    with sqlite3.connect(tmp_path / "actions.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM journal").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM metadata").fetchone()[0] == 0
    monkeypatch.setattr(loop, "read_json", reader)
    loop.attempted_actions(tmp_path)
    loop.attempted_actions(tmp_path)
    with sqlite3.connect(tmp_path / "actions.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM journal").fetchone()[0] == 2
    assert {path: path.read_bytes() for path in originals} == originals


def test_final_annotations_append_without_rewriting_prior_snapshots(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "_launch", lambda *args: {
        "exit_code": 0, "stdout": "root [ap:QUEUED]", "stderr": ""})
    action = {"id": "start", "at": 1, "kind": "start", "key": "queued", "attempted": True,
              "real_attempt": True, "arguments": [], "text": ""}
    record, path = {"actions": []}, tmp_path / "looks" / "one.json"
    loop.record_action(record, path, action, execute=True)
    action["started_root"] = "[ap:QUEUED]"
    loop.journal_actions(record, path)
    loop.journal_actions(record, path)
    history = loop.attempted_actions(tmp_path)
    assert next(a for a in history if a["id"] == "start") == action
    with sqlite3.connect(tmp_path / "actions.sqlite3") as db:
        snapshots = [json.loads(row[0]) for row in db.execute("SELECT payload FROM journal ORDER BY event")]
    assert len(snapshots) == 3
    assert "result" not in snapshots[0]
    assert "started_root" not in snapshots[1]
    assert snapshots[2] == action


def test_attempt_and_receipt_are_committed_before_look_projection(tmp_path, monkeypatch):
    loop.attempted_actions(tmp_path)
    action = steer("one", 1, 2)
    record = {"actions": []}
    path = tmp_path / "looks" / "one.json"
    calls = []
    original = loop.atomic_json

    def projection(target, value):
        if Path(target) == path:
            persisted = next(a for a in loop.attempted_actions(tmp_path) if a["id"] == "one")
            assert persisted == action
        return original(target, value)

    monkeypatch.setattr(loop, "atomic_json", projection)
    monkeypatch.setattr(loop, "_launch", lambda *args: calls.append(args) or {
        "exit_code": None, "stdout": "", "stderr": "", "error": "Not started.",
        "not_started": True})
    loop.record_action(record, path, action, execute=True)
    assert len(calls) == 1
    history = loop.attempted_actions(tmp_path)
    assert next(a for a in history if a["id"] == "one")["receipt"]["delivery_state"] == "not sent"
    with sqlite3.connect(tmp_path / "actions.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM journal").fetchone()[0] >= 2


def test_crash_before_projection_keeps_intent_without_call(tmp_path, monkeypatch):
    loop.attempted_actions(tmp_path)
    path = tmp_path / "looks" / "one.json"
    original = loop.atomic_json

    def projection(target, value):
        if Path(target) == path:
            raise RuntimeError("The fixture stopped before the look projection.")
        return original(target, value)

    monkeypatch.setattr(loop, "atomic_json", projection)
    monkeypatch.setattr(loop, "_launch", lambda *args: pytest.fail("A command was called."))
    with pytest.raises(RuntimeError, match="look projection"):
        loop.record_action({"actions": []}, path, steer("one", 1, 2), execute=True)
    assert not path.exists()
    deny_look_reads(monkeypatch, tmp_path)
    state = loop.initial_state()
    loop.reconcile_actions(state, loop.attempted_actions(tmp_path))
    assert state["programs"]["example"]["last_action_id"] == "one"


def test_freeze_uses_only_journal_after_backfill(tmp_path, monkeypatch):
    save(tmp_path, "old.json", [steer("one", 1, 2)])
    loop.attempted_actions(tmp_path)
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    monkeypatch.setattr(loop, "_launch", lambda *args: pytest.fail("A command was called."))
    opened = deny_look_reads(monkeypatch, tmp_path)
    assert loop.main(["freeze"]) == 0
    assert loop.read_json(tmp_path / "state.json")["frozen"] is True
    assert opened == []


def test_journal_only_intent_is_not_resent_by_next_look(tmp_path, monkeypatch):
    import test_oc_allocator_loop as fixtures

    f = fixtures.free_preferred(json.loads(fixtures.FIXTURE.read_text()))
    f["prices"].pop("committed_p90", None)
    f["windows"][0]["used"] = 99
    f["programs"]["programs"][0]["hard"] = True
    state = fixtures.seeded(f, running=True)
    state.update(mode="acting", acting_on=["[ap:EXAMPLE]"])
    state["programs"]["[ap:EXAMPLE]"].update(
        lines=2, seats={"implementers": [
            {"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 2}]},
        logins={"chatgpt": "personal"})
    monkeypatch.setattr(loop, "decide", lambda problem, *args, **kwargs: loop.greedy_fill(problem))
    atomic = loop.atomic_json
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda *args: calls.append(args) or fixtures.manager_result())

    def crash_before_projection(path, value):
        if Path(path).parent == tmp_path / "looks" and not str(path).endswith(".problem.json"):
            raise RuntimeError("The fixture stopped before the full look.")
        return atomic(path, value)

    monkeypatch.setattr(loop, "atomic_json", crash_before_projection)
    with pytest.raises(RuntimeError, match="full look"):
        fixtures.run_fixture(f, tmp_path, state=state)
    assert calls == []
    history = loop.attempted_actions(tmp_path)
    assert any(a["kind"] == "steer" and a["attempted"] for a in history)
    monkeypatch.setattr(loop, "atomic_json", atomic)
    f["now"] += 900
    fixtures.run_fixture(f, tmp_path, state=state)
    assert not any(args[0][0] == "steer" and "[ap:EXAMPLE]" in args[0] for args in calls)
