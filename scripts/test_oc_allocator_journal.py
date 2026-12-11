"""The allocator's action recovery, carried by engine.sqlite3's ``alloc_actuations``.

The secondary journal file and the saved-look scan are retired (W6-Alloc): every attempted action is
one actuation row written by the Allocator, and ``attempted_actions`` reads that one table through
Room. These checks prove the recovery replays the same state, that no look file is opened, that the
recorded store is the only record, and that the invariant the old journal existed for — an attempt is
never resent — still holds.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

import oc_allocator_loop as loop


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    return tmp_path


def deny_look_reads(monkeypatch, directory):
    """Fail the test if recovery opens a saved look or any problem sidecar."""
    original = Path.open
    opened = []

    def guarded(path, *args, **kwargs):
        mode = args[0] if args else kwargs.get("mode", "r")
        if path.parent == Path(directory) / "looks" and "r" in mode:
            opened.append(str(path))
            pytest.fail(f"Action recovery opened a full look: {path.name}")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded)
    return opened


def database(tmp_path):
    from contextlib import contextmanager

    from engine.alloc import Allocator
    from engine.store import Store

    @contextmanager
    def opened():
        with Store.open() as store:
            writer = Allocator(store)
            writer.ensure_schema()
            yield store, writer

    return opened()


def steer(writer, ident, at, lines, *, key="example", seats=(), slot=None, **extra):
    """One recorded acting steer and the directive its replay reads."""
    directive_id = "directive-" + ident
    with writer.store.write("alloc") as tx:
        tx.execute("INSERT INTO alloc_directives (directive_id,payload_sha256,look_id,program,verb,"
                   "disposition,has_lines,lines,has_seats,why,created_at,created_by) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (directive_id, "a" * 64, "look-1", "[ap:EXAMPL]", "run", "superseded",
                    1, int(lines), int(bool(seats)), "fixture", at, "fixture"))
    values = dict(actuation_id=ident, look_id="look-1", slot=int(at) if slot is None else slot, kind="steer", subject=key,
                  mode="live", submission_state="failed", application_state="policy_committed",
                  line_changed=1, seat_changed=int(bool(seats)), now=at,
                  detail={"lines": lines, "seats": list(seats)}, **extra)
    row = writer.record_actuation(**values)
    with writer.store.write("alloc") as tx:
        tx.execute("UPDATE alloc_actuations SET directive_id=? WHERE actuation_id=?",
                   (directive_id, ident))
    return row


def test_recovery_reads_only_the_engine_store(tmp_path, monkeypatch):
    with database(tmp_path) as (store, writer):
        steer(writer, "one", 1, 1)
    opened = deny_look_reads(monkeypatch, tmp_path)
    state = loop.initial_state()
    loop.reconcile_actions(state, loop.attempted_actions(tmp_path))
    assert opened == []
    assert state["programs"]["example"]["last_action_id"] == "one"


def test_a_recorded_steer_replays_its_line_change_and_stand(tmp_path):
    with database(tmp_path) as (store, writer):
        steer(writer, "one", 5, 2)
    state = loop.initial_state()
    state["programs"]["example"] = {"lines": 1, "seats": {}, "last_steer_at": 0, "since": -1}
    loop.reconcile_actions(state, loop.attempted_actions(tmp_path))
    program = state["programs"]["example"]
    assert program["lines"] == 2
    assert program["last_steer_at"] == 5 and program["since"] == -1
    assert program["credit_at_last_change"] == {}


def test_a_definitely_unsent_steer_changes_nothing(tmp_path):
    with database(tmp_path) as (store, writer):
        writer.record_actuation(actuation_id="one", look_id="look-1", slot=0, kind="steer",
                                subject="example", mode="live", submission_state="not_sent",
                                application_state="failed", now=1)
    state = loop.initial_state()
    state["programs"]["example"] = {"lines": 1, "seats": {}, "last_steer_at": 0}
    before = copy.deepcopy(state)
    loop.reconcile_actions(state, loop.attempted_actions(tmp_path))
    assert state == before


def test_a_recorded_start_keeps_its_attempt_and_root(tmp_path):
    with database(tmp_path) as (store, writer):
        writer.record_actuation(actuation_id="start", look_id="look-1", slot=0, kind="start",
                                subject="queued", mode="live", submission_state="sent",
                                application_state="applied", detail={})
        writer.finish_external_actuation("start", submission_state="sent", application_state="applied",
                                         started_root="[ap:QUEUED]")
    state = loop.initial_state()
    loop.reconcile_actions(state, loop.attempted_actions(tmp_path))
    assert state["programs"]["queued"]["start_attempted"] is True
    assert state["programs"]["queued"]["started_root"] == "[ap:QUEUED]"


def test_a_login_switch_edge_anchor_replays_only_while_acting(tmp_path):
    with database(tmp_path) as (store, writer):
        writer.record_actuation(actuation_id="edge", look_id="look-1", slot=0, kind="login_switch",
                                subject="login:chatgpt", mode="live", submission_state="sent",
                                application_state="applied", pool="chatgpt", edge_anchor=7, now=7)
    acting = loop.initial_state()
    acting.update(mode="acting", acting_on=["*"], last_look_at=0)
    loop.reconcile_actions(acting, loop.attempted_actions(tmp_path))
    assert acting["chatgpt_edge_anchor"] == 7
    frozen = loop.initial_state()
    frozen.update(mode="acting", frozen=True, acting_on=["*"], last_look_at=0)
    loop.reconcile_actions(frozen, loop.attempted_actions(tmp_path))
    assert frozen["chatgpt_edge_anchor"] is None


def test_a_manager_notice_batch_replays_its_recommendations(tmp_path):
    with database(tmp_path) as (store, writer):
        writer.record_actuation(
            actuation_id="batch", look_id="look-1", slot=0, kind="manager_notice",
            subject="manager:recommendations", mode="live", submission_state="sent",
            application_state="applied", batch_sequence=2, now=9,
            detail={"notice_schema": "allocator-manager-notice/1", "sequence": 2,
                    "recommendations": {"manager:login:claude": {
                        "kind": "login_notice", "signature": {"kind": "login_notice", "value": {"pool": "claude"}},
                        "text": "A recommendation."}}})
    state = loop.initial_state()
    loop.reconcile_actions(state, loop.attempted_actions(tmp_path))
    last = state["last_manager_notice"]
    assert last["sequence"] == 2
    assert set(last["recommendations"]) == {"manager:login:claude"}


def test_actuations_replay_in_time_and_identifier_order(tmp_path):
    with database(tmp_path) as (store, writer):
        steer(writer, "b", 3, 3, slot=1)
        steer(writer, "a", 3, 2, slot=2)
        steer(writer, "c", 1, 1, slot=0)
    history = loop.attempted_actions(tmp_path)
    assert [action["id"] for action in history] == ["c", "a", "b"]
    state = loop.initial_state()
    loop.reconcile_actions(state, history)
    assert state["programs"]["example"]["lines"] == 3
    assert state["programs"]["example"]["last_action_id"] == "b"


def test_the_store_is_the_only_record_and_the_client_is_never_opened(tmp_path, monkeypatch):
    with database(tmp_path) as (store, writer):
        steer(writer, "one", 1, 2)
    monkeypatch.setattr(loop, "_launch", lambda *args, **kwargs: pytest.fail("A command was called."))
    history = loop.attempted_actions(tmp_path)
    assert json.loads(loop.canonical(history))[0]["id"] == "one"
    assert not list(tmp_path.glob("*.sqlite3-*"))
    assert not (tmp_path / "looks").exists()
