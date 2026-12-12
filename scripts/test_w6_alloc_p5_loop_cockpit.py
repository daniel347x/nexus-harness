"""Immutable W6A-P5 crash proofs on perform_look, Allocator and the undo CLI.

The child driver dies with os._exit(9), not an exception or a cleanup handler.
External launches are harmless real OS processes in private process groups.
Only the solver's choice and external observations/transports are controlled;
production transactions, recovery, checkpointing and undo are not simulated.
Counterexamples deliberately remove a persisted protection in the test DB and
assert the named harm, so a vacuous crash harness cannot pass unnoticed.
"""
from __future__ import annotations

import copy
import inspect
import json
import os
from pathlib import Path
import pickle
import select
import signal
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from test_w6_alloc_p1_store import (
    NOW, P, Q, R, api, call, checkpoint, commit, database, fingerprint, hold,
    insert, live_mail, need, owner_operation, queue, rows,
)
from test_w6_alloc_p2_room_cli import cli, items, unwrap
from test_w6_alloc_p4_solver_price import typed_keys

pytestmark = pytest.mark.exclusive
HERE = Path(__file__).resolve()
INPUT = HERE.parent / "fixtures" / "allocator" / "loop" / "look.json"


def look_inputs(kind="steer", now=NOW):
    import oc_allocator_loop as loop
    f = json.loads(INPUT.read_text())
    old = f["now"]
    f["now"] = now
    for window in f["windows"]:
        window.update(used=0, resets_at=now + (window["resets_at"]-old), pace={})
    p = f["programs"]["programs"][0]
    p.update(key=P, program=P, words="A real W6 acceptance program", **{"class": "important"})
    p.update(start=None, hard=True, hold_lines=2, share=1)
    f["prices"]["programs"][P] = f["prices"]["programs"].pop("[ap:EXAMPLE]")
    state = loop.initial_state()
    state.update(mode="acting", frozen=False, acting_on=["*"], last_look_at=NOW-900,
                 spend_cursor={"started_at": None, "seen": {"already-charged": NOW-1000}})
    state["programs"][P] = {"state": "running", "lines": 1, "seats": {}, "role_seats": {},
                             "audit_level": "standard", "since": NOW-86400}
    f["running"]["sessions"] = [{"sid": "ses_w6_observed", "program": P, "seat_role": "implementer"}]
    if kind == "start":
        p.update(program=None, start=["quick", "--agent", "quick-sol61-xhigh"], hold_lines=1)
        key = "queue:" + loop.digest({"words": p["words"], "start": p["start"]})
        p["key"] = key
        f["prices"]["programs"][key] = f["prices"]["programs"].pop(P)
        state["programs"] = {key: {"state": "queued", "lines": 0, "seats": {}, "audit_level": "standard"}}
        f["running"]["sessions"] = []
    if kind == "login":
        seat = {"agent": "opus55-xhigh", "seat": "claude-opus-5-5@xhigh", "tier": "preferred",
                "q": 1, "rating": 1, "routes": [{"agent": "opus55-xhigh", "pool": "claude"}]}
        p.update(max_lines=1, hold_lines=1, **{"class": "critical"})
        p["ladders"] = {"implementers": {"roles": ["implementer"], "seats": [seat]}}
        template = f["windows"][0]
        f["windows"] = [
            {**template, "id": f"claude:{account}/weekly", "account": f"claude:{account}",
             "pool": "claude", "used": 10, "resets_at": now+hours*3600,
             "pace": {"projected_percent_at_reset": {"h1": 50, "h6": 50}}}
            for account, hours in (("third", 24), ("personal", 96))]
        f["prices"]["programs"][P].update(backlog_line_hours=None, prices={
            ("claude-opus-5-5@xhigh", "implementers"): {
                w["id"]: {"mean": .1, "p90": .1, "label": "measured"} for w in f["windows"]}})
        state["programs"][P]["seats"] = {"implementers": [{**seat, "lines": 1}]}
        f["running"]["claude_default_for_new_work"] = "personal"
        f["running"]["sessions"][0].update(agent="opus55-xhigh", model="claude-opus-5-5#xhigh",
                                          pool="claude:third")
    f["prices"] = typed_keys(f["prices"])
    return f, state


def seed(path, kind="steer"):
    f, state = look_inputs(kind)
    with database(path) as (store, writer):
        p = f["programs"]["programs"][0]
        if kind == "start":
            insert(store, "alloc_queue", queue_key=p["key"], words=p["words"],
                   start_cmd_json=json.dumps(p["start"]), updated_at=NOW, updated_by="fixture", source="dan")
        else:
            queue(store, words=p["words"])
            writer.set_policy(P, lines_cap=1, source="seed", updated_by="fixture", now=NOW-900)
        with store.write("alloc") as tx:
            tx.execute("UPDATE alloc_look_state SET loop_mode='acting',acting_on_json='[\"*\"]',"
                       "spend_cursor_at=?,spend_started_at=NULL,spend_seen_json=?,look_at=? WHERE scope='*'",
                       (NOW-900, json.dumps({"already-charged": NOW-1000}), NOW-900))
        live_mail(store)
    return f, state


def state_from_room(store):
    from engine.room import Room
    value = unwrap(need(Room.over(store), "allocator_loop_state")())
    # Only Room method signatures are fixed, not this question's inner
    # projection shape. Normalize the typed row or compatibility envelope in
    # the fixture, without inventing any persisted state or falling back to a
    # legacy file.
    value = value.get("state", value)
    if "mode" in value and isinstance(value.get("programs"), dict):
        return value
    look = value.get("look_state", value.get("look", value))
    if isinstance(look, list):
        look = next(row for row in look if row.get("scope") == "*")
    result = dict(value)
    for source, target in (("loop_mode", "mode"), ("loop_frozen", "frozen"),
                           ("last_look_id", "last_look_id"), ("look_at", "last_look_at")):
        if source in look:
            result[target] = look[source]
    result["acting_on"] = look.get("acting_on", json.loads(look.get("acting_on_json", "[]")))
    result["spend_cursor"] = {
        "at": look.get("spend_cursor_at"), "started_at": look.get("spend_started_at"),
        "seen": look.get("spend_seen", json.loads(look.get("spend_seen_json", "{}")))}
    programs = value.get("programs", value.get("queue", {}))
    if isinstance(programs, list):
        programs = {p.get("queue_key", p.get("program")): p for p in programs}
    result["programs"] = {
        key: {**row, **{k.removesuffix("_json"): json.loads(v) for k, v in row.items()
                        if k.endswith("_json") and isinstance(v, str)}} for key, row in programs.items()}
    return result


def child_command(directory, kind, fault, *, now=NOW, counterfactual=""):
    env = dict(os.environ, OC_ENGINE_DIR=str(directory), OC_ALLOCATOR_STATE=str(directory / "artifacts"),
               PYTHONPATH=str(HERE.parent), PYTHONDONTWRITEBYTECODE="1")
    return subprocess.Popen([sys.executable, str(HERE), "_look", str(directory), kind, fault, str(now),
                             counterfactual], env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def run_child(directory, kind="steer", fault="none", **kw):
    process = child_command(directory, kind, fault, **kw)
    stdout, stderr = process.communicate(timeout=45)
    assert process.returncode == (9 if fault != "none" else 0), (stdout, stderr)
    return stdout, stderr


def from_disk(directory, sql, args=()):
    from engine.store import Store
    with Store.reader(directory / "engine.sqlite3") as store:
        return [dict(row) for row in store.read(sql, args)]


def external_count(directory):
    path = directory / "external-calls"
    return len(path.read_text().splitlines()) if path.exists() else 0


def cleanup_groups(directory):
    """Only PIDs created by this test, verified against their recorded witness."""
    from proc_witness import witness_matches
    for row in from_disk(directory, "SELECT * FROM alloc_actuations WHERE child_pid IS NOT NULL"):
        record = {"pid": row["child_pid"], "start_ticks": row["child_start_ticks"],
                  "boot_id": row["child_boot_id"]}
        if witness_matches(record):
            try:
                os.killpg(row["child_pgid"], signal.SIGKILL)
            except ProcessLookupError:
                pass
    (directory / "release-external").touch()


def resolve(writer, ident, outcome, *, override=False):
    return call(writer, "resolve_external_actuation", actuation_id=ident, outcome=outcome,
                override_uncertainty=override, reason="The acceptance test inspected its private process group.",
                by="dan", actor="dan", owner_kind="dan", now=NOW+1)


def refused(fn, code):
    try:
        answer = fn()
    except (RuntimeError, ValueError, SystemExit, api().CoverageError) as error:
        assert code in str(error), error
    else:
        assert code in json.dumps(answer) and answer.get("ok") is False, answer


def test_a_real_post_commit_process_death_retries_without_mail_or_policy_duplication(tmp_path):
    seed(tmp_path / "engine.sqlite3")
    run_child(tmp_path, fault="after-directive")
    first = from_disk(tmp_path, "SELECT * FROM alloc_program_policy")
    assert len(from_disk(tmp_path, "SELECT * FROM msg_messages")) == 1
    assert len(from_disk(tmp_path, "SELECT * FROM alloc_actuations WHERE kind='steer'")) == 1
    run_child(tmp_path, kind="retry-directive")
    assert len(from_disk(tmp_path, "SELECT * FROM msg_messages")) == 1
    assert from_disk(tmp_path, "SELECT * FROM alloc_program_policy") == first
    assert len(from_disk(tmp_path, "SELECT * FROM alloc_actuations WHERE kind='steer'")) == 1


@pytest.mark.parametrize("kind", ["start", "login"])
def test_b_d_child_alive_blocks_resolution_even_with_override_then_dead_verifies_unlock(tmp_path, monkeypatch, kind):
    from engine.store import Store
    from engine.room import Room
    seed(tmp_path / "engine.sqlite3", kind)
    try:
        run_child(tmp_path, kind, "after-child")
        row = from_disk(tmp_path, "SELECT * FROM alloc_actuations WHERE kind=?",
                        ("login_switch" if kind == "login" else "start",))[0]
        assert row["submission_state"] == "submitted"
        assert row["owner_pid"] > 0 and row["owner_start_ticks"] is not None and row["owner_boot_id"]
        assert row["child_pid"] > 0 and row["child_pid"] == row["child_pgid"]
        assert row["child_start_ticks"] is not None and row["child_boot_id"]
        initial_calls = external_count(tmp_path)
        assert initial_calls == 1
        run_child(tmp_path, kind)  # Fresh look must recover, not resend.
        assert external_count(tmp_path) == initial_calls
        if kind == "login":
            notices = from_disk(tmp_path, "SELECT * FROM alloc_actuations WHERE kind='login_notice'")
            assert len(notices) == 1
        outcome = "not-switched" if kind == "login" else "never-started"
        monkeypatch.setattr(Room, "programs", lambda self, **kw: self._answer(items=[], coverage={}))
        with Store.open(tmp_path / "engine.sqlite3") as store:
            writer = api().Allocator(store)
            for override in (False, True):
                refused(lambda: resolve(writer, row["actuation_id"], outcome, override=override),
                        "external_child_still_alive")
            os.killpg(row["child_pgid"], signal.SIGKILL)
            # proc_witness regards a zombie as dead. Wait on the observation,
            # not an arbitrary minimum elapsed time.
            from proc_witness import witness_matches
            deadline = time.monotonic() + 15
            recorded = {"pid": row["child_pid"], "start_ticks": row["child_start_ticks"],
                        "boot_id": row["child_boot_id"]}
            while witness_matches(recorded) and time.monotonic() < deadline:
                time.sleep(.01)
            assert not witness_matches(recorded)
            resolve(writer, row["actuation_id"], outcome)
            final = rows(store, "alloc_actuations", "WHERE actuation_id=?", (row["actuation_id"],))[0]
            assert final["resolution_basis"] == "child_dead_verified"
            assert (final["submission_state"], final["application_state"]) == ("failed", "failed")
            if kind == "start":
                assert rows(store, "alloc_queue")[0]["start_attempted"] == 0
    finally:
        cleanup_groups(tmp_path)


@pytest.mark.parametrize("kind", ["start", "login"])
def test_c_unwitnessed_spawn_requires_explicit_operator_uncertainty_override(tmp_path, monkeypatch, kind):
    from engine.room import Room
    from engine.store import Store
    seed(tmp_path / "engine.sqlite3", kind)
    run_child(tmp_path, kind, "after-intent")
    row = from_disk(tmp_path, "SELECT * FROM alloc_actuations WHERE kind=?",
                    ("login_switch" if kind == "login" else "start",))[0]
    assert row["child_pid"] is None and external_count(tmp_path) == 0
    run_child(tmp_path, kind)
    assert external_count(tmp_path) == 0
    monkeypatch.setattr(Room, "programs", lambda self, **kw: self._answer(items=[], coverage={}))
    with Store.open(tmp_path / "engine.sqlite3") as store:
        writer = api().Allocator(store)
        outcome = "not-switched" if kind == "login" else "never-started"
        refused(lambda: resolve(writer, row["actuation_id"], outcome),
                "unwitnessed_spawn_window_requires_override")
        resolve(writer, row["actuation_id"], outcome, override=True)
        assert rows(store, "alloc_actuations", "WHERE actuation_id=?", (row["actuation_id"],))[0][
            "resolution_basis"] == "operator_uncertainty_override"


def test_owner_alive_cannot_be_overridden(tmp_path):
    from proc_witness import proc_witness
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store)
        witness = proc_witness(os.getpid())
        call(writer, "begin_external_actuation", actuation_id="live-owner", look_id="look", slot=0,
             kind="start", subject=P, queue_key=P, mode="live", expected_queue_version=1,
             expected_hold_id=None, expected_ladders_revision=0, expected_budget_revision=0,
             owner_pid=os.getpid(), owner_start_ticks=witness["start_ticks"],
             owner_boot_id=witness["boot_id"], now=NOW)
        refused(lambda: resolve(writer, "live-owner", "never-started", override=True), "owner_look_still_alive")


def test_entire_child_process_group_not_just_original_pid_is_checked(tmp_path, monkeypatch):
    from engine.store import Store
    from engine.room import Room
    seed(tmp_path / "engine.sqlite3", "start")
    try:
        run_child(tmp_path, "start", "after-child")
        row = from_disk(tmp_path, "SELECT * FROM alloc_actuations WHERE kind='start'")[0]
        # The external child forks a descendant, then exits its group leader.
        (tmp_path / "fork-descendant").touch()
        marker = tmp_path / "descendant-ready"
        deadline = time.monotonic() + 15
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert marker.exists()
        descendant = int(marker.read_text())
        assert os.getpgid(descendant) == row["child_pgid"]
        monkeypatch.setattr(Room, "programs", lambda self, **kw: self._answer(items=[], coverage={}))
        with Store.open(tmp_path / "engine.sqlite3") as store:
            refused(lambda: resolve(api().Allocator(store), row["actuation_id"], "never-started", override=True),
                    "external_child_still_alive")
        os.kill(descendant, signal.SIGKILL)
    finally:
        (tmp_path / "release-external").touch()
        cleanup_groups(tmp_path)


def test_e_crash_before_checkpoint_keeps_cursor_seen_and_ledger_then_late_call_charged_once(tmp_path):
    seed(tmp_path / "engine.sqlite3")
    before = from_disk(tmp_path, "SELECT spend_cursor_at,spend_seen_json FROM alloc_look_state WHERE scope='*'")[0]
    ledger = from_disk(tmp_path, "SELECT window_ledger_json FROM alloc_queue")[0]
    run_child(tmp_path, fault="before-checkpoint")
    assert from_disk(tmp_path, "SELECT spend_cursor_at,spend_seen_json FROM alloc_look_state WHERE scope='*'")[0] == before
    assert from_disk(tmp_path, "SELECT window_ledger_json FROM alloc_queue")[0] == ledger
    run_child(tmp_path, now=NOW+900)
    look = from_disk(tmp_path, "SELECT * FROM alloc_look_state WHERE scope='*'")[0]
    seen = json.loads(look["spend_seen_json"])
    assert look["spend_cursor_at"] == NOW+900
    assert "late-priced" in seen and "unpriced" not in seen
    proof = json.loads((tmp_path / "look-proof.json").read_text())
    assert proof["measured_spend"]["zai:main/weekly"] == 7
    committed_ledger = from_disk(tmp_path, "SELECT window_ledger_json FROM alloc_queue")[0]
    run_child(tmp_path, now=NOW+900)
    proof = json.loads((tmp_path / "look-proof.json").read_text())
    assert proof["measured_spend"].get("zai:main/weekly", 0) == 0
    assert from_disk(tmp_path, "SELECT window_ledger_json FROM alloc_queue")[0] == committed_ledger


def test_read_live_queries_two_hour_overlap_from_committed_watermark(tmp_path, monkeypatch):
    import oc_allocator_loop as loop
    from engine.store import Store
    seed(tmp_path / "engine.sqlite3")
    f, _ = look_inputs()
    paths = {}
    for name in ("programs", "windows", "running"):
        path = tmp_path / (name + "-input.json")
        path.write_text(json.dumps(f[name]))
        paths[name] = str(path)
    scanned = []
    def telemetry(programs, since, now, **kwargs):
        scanned.append((since, now))
        return copy.deepcopy(f["prices"])
    monkeypatch.setattr(loop, "read_telemetry", telemetry)
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    with Store.reader(tmp_path / "engine.sqlite3") as store:
        state = state_from_room(store)
    args = SimpleNamespace(**paths, statements=None, now=NOW, prices=None, usage=None)
    loop.read_live(args, state)
    assert scanned == [(NOW-900-7200, NOW)]


@pytest.mark.parametrize("race", ["first hold", "queue edit", "ladder deletion", "rung edit", "budget withdrawal",
                                  "Conductor handoff"])
def test_f_solver_race_is_checked_at_production_commit_inside_BEGIN_IMMEDIATE(tmp_path, monkeypatch, race):
    import oc_allocator_loop as loop
    from engine.store import Store
    from engine.meta import index
    from engine.seats import tenures
    seed(tmp_path / "engine.sqlite3")
    with Store.open(tmp_path / "engine.sqlite3") as store:
        writer = api().Allocator(store, mail=live_mail(store))
        index.ensure(store)
        tenures.ensure(store)
        with store.write("meta") as tx:
            index.put_program(tx, {"handle": P, "core": "PROG01", "name": "A program", "kind": "full",
                                   "conductor": "ses_old", "status": "running", "updated_at": NOW,
                                   "version": 0})
        with store.write("seats") as tx:
            # W4-A: the observed Conductor's live tenure is a program-scoped seats_tenures row, not meta_tenures.
            tx.execute("INSERT INTO seats_tenures(scope, role, number, title, session, backend, state, started_at) "
                       "VALUES (?, 'conductor', 1, 'Conductor', 'ses_old', 'opencode', 'open', ?)",
                       (f"program:{P}", NOW - 100))
        insert(store, "alloc_ladders", ladder_id="ladder", scope_kind="global", scope_key="*",
               ladder_name="implementers", updated_at=NOW, updated_by="fixture", source="dan")
        insert(store, "alloc_ladder_rungs", ladder_id="ladder", tier="preferred", ordinal=0, agent="sol61-xhigh")
        with store.write("alloc") as tx:
            tx.execute("UPDATE alloc_look_state SET openrouter_dollars_a_day=10 WHERE scope='*'")
        original = loop.decide
        happened = []
        def during_solve(*args, **kwargs):
            result = original(*args, **kwargs)
            with Store.open(tmp_path / "engine.sqlite3") as other:
                if race == "first hold":
                    owner_operation(api().Allocator(other), "alloc_holds", "create", {
                        "hold_id": "concurrent-hold", "queue_key": P, "program": P, "owner_kind": "dan",
                        "held_at": NOW, "release_kind": "manual", "state": "active", "version": 1,
                        "reason_text": "Dan holds this program.",
                        "updated_at": NOW, "updated_by": "fixture"})
                elif race == "Conductor handoff":
                    with other.write("meta") as tx:
                        tx.execute("UPDATE meta_programs SET conductor='ses_new' WHERE handle=?", (P,))
                    with other.write("seats") as tx:
                        # W4-A: the handover ends the program-scoped Conductor tenure the look observed.
                        tx.execute("UPDATE seats_tenures SET state='ended', ending='handed_over', ended_at=? "
                                   "WHERE scope=? AND role='conductor' AND session=?",
                                   (NOW, f"program:{P}", "ses_old"))
                else:
                    owner = api().Allocator(other)
                    if race == "queue edit":
                        entry = rows(other, "alloc_queue")[0]
                        owner_operation(owner, "alloc_queue", "set", {**entry, "note": "New Dan instruction"},
                                        expected_version=entry["version"])
                    elif race == "budget withdrawal":
                        look = rows(other, "alloc_look_state", "WHERE scope='*'")[0]
                        owner_operation(owner, "alloc_look_state", "set",
                                        {"scope": "*", "openrouter_dollars_a_day": 0})
                    else:
                        ladder = rows(other, "alloc_ladders", "WHERE ladder_id='ladder'")[0]
                        if race == "ladder deletion":
                            owner_operation(owner, "alloc_ladders", "remove", ladder,
                                            expected_version=ladder["version"])
                        else:
                            rungs = rows(other, "alloc_ladder_rungs", "WHERE ladder_id='ladder'")
                            rungs[0]["banned"] = 1
                            owner_operation(owner, "alloc_ladders", "set", ladder, rungs=rungs,
                                            expected_version=ladder["version"])
            happened.append(True)
            return result
        monkeypatch.setattr(loop, "decide", during_solve)
        monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_old")
        before = len(rows(store, "msg_messages"))
        f, _ = look_inputs()
        state = state_from_room(store)
        try:
            loop.perform_look(f["windows"], f["programs"], f["prices"], f["running"],
                              state, tmp_path / "artifacts", NOW, allocator=writer)
        except Exception as error:
            assert isinstance(error, api().ConflictError) or type(error).__name__ == "ConductorRetiredError", error
        else:
            pytest.fail("The stale production look committed instead of refusing its observed generation")
        assert happened and len(rows(store, "msg_messages")) == before


@pytest.mark.parametrize("mail_state,application", [
    ("delivered", "mail_delivered"), ("acknowledged", "mail_delivered"),
    ("returned", "mail_failed"), ("expired", "mail_failed"), ("failed", "mail_failed"),
])
def test_h_mail_settlement_is_truthful_and_failed_delivery_keeps_policy(tmp_path, mail_state, application):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store)
        writer.mail = live_mail(store)
        commit(writer)
        policy = rows(store, "alloc_program_policy")
        msg = rows(store, "msg_messages")[0]
        call(writer, "reconcile_step", now=NOW+1, sealed_programs=set(), card_resumes={},
             mail_states={msg["id"]: mail_state})
        a = rows(store, "alloc_actuations")[0]
        assert a["application_state"] == application
        assert rows(store, "alloc_program_policy") == policy
        if application == "mail_failed":
            notice = rows(store, "alloc_notices", "WHERE code='steer_mail_failed'")
            assert len(notice) == 1 and notice[0]["severity"] == "action"


def test_g_real_undo_uses_atomic_directive_commit_with_no_subprocess_steer(tmp_path, monkeypatch):
    import oc_allocator_loop as loop
    from engine.store import Store
    seed(tmp_path / "engine.sqlite3")
    run_child(tmp_path)
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path / "artifacts"))
    touched = []
    actual = need(api().Allocator, "commit_directive_and_notify")
    def observed(self, *args, **kw):
        touched.append(True)
        return actual(self, *args, **kw)
    monkeypatch.setattr(api().Allocator, "commit_directive_and_notify", observed)
    monkeypatch.setattr(loop, "_launch", lambda *a, **kw: pytest.fail("Undo must not spawn a steer"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("Undo must not spawn a steer"))
    with Store.reader(tmp_path / "engine.sqlite3") as store:
        before = len(rows(store, "msg_messages"))
    assert loop.main(["undo", P]) == 0
    assert touched
    with Store.reader(tmp_path / "engine.sqlite3") as store:
        assert len(rows(store, "msg_messages")) == before+1
        assert rows(store, "alloc_program_policy")[0]["lines_cap"] == 1
        assert rows(store, "alloc_queue")[0]["pinned_directive_id"] is not None


def test_g_undo_post_commit_crash_is_atomic_on_disk(tmp_path):
    seed(tmp_path / "engine.sqlite3")
    run_child(tmp_path)
    run_child(tmp_path, kind="undo", fault="after-directive")
    policy = from_disk(tmp_path, "SELECT * FROM alloc_program_policy")[0]
    directives = from_disk(tmp_path, "SELECT * FROM alloc_directives WHERE disposition='effective'")
    acts = from_disk(tmp_path, "SELECT * FROM alloc_actuations WHERE directive_id=?", (directives[0]["directive_id"],))
    assert policy["lines_cap"] == 1 and len(acts) == 1 and acts[0]["message_id"] is not None
    assert from_disk(tmp_path, "SELECT * FROM msg_messages WHERE id=?", (acts[0]["message_id"],))


def test_i_j_no_legacy_sidecars_and_cockpit_consumes_allocator_report(tmp_path, monkeypatch, capsys):
    import oc_allocator_cockpit as cockpit
    from engine.room import Room
    seed(tmp_path / "engine.sqlite3")
    run_child(tmp_path)
    prohibited = [p for p in tmp_path.rglob("*") if p.name in ("actions.sqlite3", "state.json")
                  or p.name.endswith(".problem.json")]
    assert prohibited == []
    seen = []
    original = need(Room, "allocator_report")
    def report(self, **kwargs):
        answer = original(self, **kwargs)
        assert unwrap(answer)["schema"] == "allocator_report/1"
        seen.append(True)
        return answer
    monkeypatch.setattr(Room, "allocator_report", report)
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path / "artifacts"))
    assert not hasattr(cockpit, "_attention") and not hasattr(cockpit, "_note_lines")
    assert cockpit.main(["status"]) in (None, 0)
    assert seen and capsys.readouterr().out.strip()


@pytest.mark.parametrize("kind", ["start", "login"])
def test_protection_removed_external_ledger_counterexample_reproduces_duplicate_spawn(tmp_path, kind):
    seed(tmp_path / "engine.sqlite3", kind)
    try:
        run_child(tmp_path, kind, "after-child")
        assert external_count(tmp_path) == 1
        from engine.store import Store
        with Store.open(tmp_path / "engine.sqlite3") as store:
            with store.write("alloc") as tx:
                # Deliberately remove write-ahead memory, leaving the child alive.
                tx.execute("DELETE FROM alloc_actuations")
                tx.execute("UPDATE alloc_queue SET start_attempted=0")
        run_child(tmp_path, kind, "after-child")
        assert external_count(tmp_path) == 2, "Without the recovery ledger the second effect must reproduce"
    finally:
        (tmp_path / "release-external").touch()
        cleanup_groups(tmp_path)


def test_protection_removed_split_checkpoint_counterexample_loses_late_spend(tmp_path):
    seed(tmp_path / "engine.sqlite3")
    run_child(tmp_path, fault="before-checkpoint", counterfactual="advance-cursor-alone")
    run_child(tmp_path, now=NOW+900)
    proof = json.loads((tmp_path / "look-proof.json").read_text())
    assert proof["measured_spend"].get("zai:main/weekly", 0) == 0
    # The call was marked seen by the broken split commit, while its ledger
    # debit never committed. The positive crash proof above requires seven.


def test_protection_removed_idempotency_counterexample_duplicates_real_outbox_effect(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store)
        writer.mail = live_mail(store)
        commit(writer)
        # Remove the persisted semantic identity barrier, not the input key.
        # Mail's own key still deduplicates, but the same intended act bumps
        # policy again: Mail idempotence alone cannot protect the transaction.
        with store.write("alloc") as tx:
            tx.execute("DELETE FROM alloc_actuations")
            tx.execute("DELETE FROM alloc_directives")
        commit(writer)
        assert len(rows(store, "msg_messages")) == 1
        assert rows(store, "alloc_program_policy")[0]["version"] == 2


def _external(directory):
    directory = Path(directory)
    with (directory / "external-calls").open("a") as out:
        out.write(f"{os.getpid()}\n")
        out.flush()
        os.fsync(out.fileno())
    while not (directory / "release-external").exists():
        if (directory / "fork-descendant").exists():
            descendant = os.fork()
            if descendant:
                os._exit(0)
            (directory / "descendant-ready").write_text(str(os.getpid()))
            while not (directory / "release-external").exists():
                time.sleep(.01)
            os._exit(0)
        time.sleep(.01)


def _driver(directory, kind, fault, now, counterfactual):
    """Executed only by a test subprocess, never during collection."""
    import oc_allocator_loop as loop
    from engine.store import Store
    directory, now = Path(directory), float(now)
    source_kind = "steer" if kind in ("undo", "retry-directive") else kind
    f, fallback_state = look_inputs(source_kind, now)
    with Store.open(directory / "engine.sqlite3") as store:
        writer = api().Allocator(store, mail=live_mail(store))
        if kind == "retry-directive":
            with (directory / "directive-input.pickle").open("rb") as source:
                positional, named = pickle.load(source)
            result = need(writer, "commit_directive_and_notify")(*positional, **named)
            assert len(result) == 4
            return
        state = state_from_room(store)
        # Compatibility projection is still allocator state, not a new authority.
        assert isinstance(state.get("programs"), dict)
        state.setdefault("mode", "acting")
        state.setdefault("acting_on", ["*"])
        for key, value in fallback_state["programs"].items():
            current = state["programs"].setdefault(key, {})
            for field, field_value in value.items():
                current.setdefault(field, field_value)
        f["prices"].pop("spend", None)
        f["prices"]["priced_cells"] = [
            {"id": "already-charged", "timestamp": NOW-1000, "program": P, "cost": 3,
             "pool": "zai:main", "unit": "credits", "role": "implementer"},
            {"id": "late-priced", "timestamp": NOW-1800, "program": P, "cost": 7,
             "pool": "zai:main", "unit": "credits", "role": "implementer"},
            {"id": "unpriced", "timestamp": NOW-1700, "program": P, "cost": None,
             "pool": "zai:main", "unit": "credits", "role": "implementer"},
        ] if kind not in ("start", "login", "undo") else []
        # Drive a known solver choice through the real production look.
        def decision(problem, previous, **kwargs):
            result = loop.greedy_fill(problem)
            for row in result["programs"]:
                row.update(state="starting" if kind == "start" else "running",
                           lines=1 if kind in ("start", "login") else 2, wait=None,
                           why="The deterministic acceptance choice.")
                if kind == "login":
                    row["logins"] = {"claude": "third"}
                    kwargs.get("fresh_logins", {})[row["key"]] = {"claude": "third"}
            return result
        loop.decide = decision
        actual_popen = subprocess.Popen
        def spawn(argv, *args, **kwargs):
            assert kwargs.get("start_new_session") is True, "External allocator effects require a private session"
            kwargs.update(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return actual_popen([sys.executable, str(HERE), "_external", str(directory)], *args, **kwargs)
        # A real Popen executes only the harmless fixture command. No real
        # account, launch, Workflowy, service or native runtime is touched.
        subprocess.Popen = spawn
        def transport(arguments, text=None):
            if "--dry-run" in arguments:
                return {"exit_code": 0, "stdout": "{}", "stderr": "", "error": None}
            if any(x in arguments for x in ("switch", "launch", "quick")):
                raise AssertionError("External effects must use the witnessed Popen path")
            return {"exit_code": 0, "stdout": "{}", "stderr": "", "error": None}
        loop._launch = transport
        cls = type(writer)
        boundary = {"after-directive": "commit_directive_and_notify", "after-intent": "begin_external_actuation",
                    "after-child": "attach_external_child", "before-checkpoint": "commit_look_checkpoint"}.get(fault)
        if boundary:
            original = need(cls, boundary)
            def crash(self, *args, **kwargs):
                if fault == "before-checkpoint":
                    if counterfactual == "advance-cursor-alone":
                        with self.store.write("alloc") as tx:
                            tx.execute("UPDATE alloc_look_state SET spend_cursor_at=?,spend_seen_json=? WHERE scope='*'",
                                       (now, json.dumps({"already-charged": NOW-1000, "late-priced": NOW-1800})))
                    os._exit(9)
                if fault == "after-directive":
                    # Capture the actual production call before it commits;
                    # a fresh interpreter retries these exact semantic bytes.
                    named = {k: v for k, v in kwargs.items() if k not in {"mail", "tx", "store"}
                             and v is not getattr(api(), "UNSET", None)}
                    with (directory / "directive-input.pickle").open("wb") as out:
                        pickle.dump((args, named), out)
                        out.flush()
                        os.fsync(out.fileno())
                result = original(self, *args, **kwargs)
                if fault == "after-child":
                    deadline = time.monotonic() + 15
                    while not (directory / "external-calls").exists() and time.monotonic() < deadline:
                        time.sleep(.01)
                    assert (directory / "external-calls").exists()
                os._exit(9)
            setattr(cls, boundary, crash)
        artifacts = directory / "artifacts"
        artifacts.mkdir(exist_ok=True)
        if kind == "undo":
            assert loop.main(["undo", P]) == 0
            return
        record, saved, cockpit = loop.perform_look(
            f["windows"], f["programs"], f["prices"], f["running"], state, artifacts, now, allocator=writer)
        observed = record["problem"]["programs"][0].get("measured_spend", {})
        (directory / "look-proof.json").write_text(json.dumps({"measured_spend": observed}))


if __name__ == "__main__":
    if sys.argv[1] == "_external":
        _external(sys.argv[2])
    else:
        assert sys.argv[1] == "_look"
        _driver(*sys.argv[2:])
