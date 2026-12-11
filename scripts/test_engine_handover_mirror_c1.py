"""Non-T regression for W4-A Chain 1 Track C (WO-4, WO-6, WO-7).

Real Store/Room/Mail through the immutable W4-A acceptance fixtures; the Claude and
Antigravity launch paths through their existing offline hosts. Nothing reaches a live
service, and no file matching ``scripts/test_w4a_*.py`` is created or changed.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import oc_launch
import oc_room
import oc_registry
from engine.msg.handover import handover_snapshot
from engine.seats import tenures
from test_oc_claude import eid_of, live
from test_oc_launch_antigravity import agy_env, run_launch
from test_oc_launch_claude import PROG, env, launch, refused
from test_w4a_launch_bookkeeping_callers import install_workflowy
from test_w4a_seats_tenures_schema import (
    AUTH, BRIEFS, C, N, NOW, O, P, SCOPE,
    legacy_row, raw_interface, root_note, run, world,
)


# ------------------------------------------------------------------------------- WO-4 · numbering and recovery

@pytest.mark.parametrize("backend", ["claude", "antigravity"])
def test_wo4_normal_claude_and_agy_launch_recovers_after_transient_bind_failure(request, monkeypatch, backend):
    """P4.4 / F2 / F3: a reservation-free retry adopts the ignited Conductor; a bad one still refuses."""
    if backend == "claude":
        env_ = request.getfixturevalue("env")
        launcher = launch
        kwargs = {"seeded": True, "resume": False, "variant": "high"}
        # A live, labelled execution that was never ignited is not adoptable: OUT OF SYNC, zero writes.
        env_.host.records[eid_of(6)] = live(
            6, role="conductor", program=PROG, requested_model="claude-opus-5-5", requested_effort="high",
            labels={"title": f"{PROG}-002 · stray", "kind": "conductor", "registry_n": 2,
                    "program_core": "PROG01"})
        code, out = refused(**kwargs)
        assert "OUT OF SYNC" in str(code) and "already carries" in out and "a re-run cannot bind it" in out
        assert not env_.wf.edits
        env_.host.records.clear()
    else:
        env_ = request.getfixturevalue("agy_env")
        launcher = run_launch
        kwargs = {"seeded": True, "resume": False}

    real_bind = tenures.bind
    failures = {"left": 1}

    def refuse(*args, **more):
        if failures["left"]:
            failures["left"] -= 1
            raise tenures.TenureError("the store refused the compare-and-set")
        return real_bind(*args, **more)

    monkeypatch.setattr(tenures, "bind", refuse)
    code, out = launcher(**kwargs)
    assert code == 1 and "bind FAILED" in out, out
    assert len(env_.host.records) == 1, "the first attempt created exactly one Conductor"
    execution = next(iter(env_.host.records))

    env_.host.calls.clear()
    if backend == "claude":
        import oc_backend

        def no_quota(*args, **more):
            raise oc_backend.SeatError("❌ quota", oc_backend.EXIT_QUOTA)

        monkeypatch.setattr(oc_backend, "quota_guard", no_quota)
    code, out = launcher(**kwargs)
    assert code == 0, out
    assert "adopted session" in out and f"sid: {execution}" in out
    assert len(env_.host.records) == 1, "the retry adopted the one Conductor, never a second"
    if backend == "claude":
        assert "launch" not in env_.host.methods() and "send" not in env_.host.methods()
    else:
        assert not any(op in ("launch", "send") for op, _ in env_.host.calls)
    rows = {int(row["number"]): row for row in oc_launch.tenures_for_launch(PROG)}
    assert rows[2]["session"] == execution
    assert rows[1]["state"] == "stopped"


def test_wo4_off_next_legacy_reservation_refused_before_session_creation(tmp_path, monkeypatch):
    """P4.4 / F3: rn = 9 over a SQLite max of 1 refuses before any session or write."""
    with world(tmp_path, monkeypatch) as w:
        w.session(C)
        w.bind(C, expect=0)
        w.wf.notes[P] = root_note([legacy_row(9, None, state="registered")])
        w.install_room(monkeypatch)
        install_workflowy(w, monkeypatch, oc_launch)
        monkeypatch.setenv("OPENCODE_SESSION_ID", C)
        monkeypatch.setenv("OC_PROGRAM", P)
        monkeypatch.setattr(oc_launch, "oc_sessions", lambda: [])
        monkeypatch.setattr(oc_launch, "oc_status", lambda: (True, {}))
        monkeypatch.setattr(oc_launch, "claude_records", lambda *a, **k: (None, {}, None))
        args = SimpleNamespace(
            program=P, seeded=True, resume=False, self_resume=False, brief=[], authority=AUTH,
            model="openai/gpt-6.1-sol", variant=None, target=None, quick=False, human_present=False,
            name=None, force=False, dry_run=False, purpose=None, owed=None, handoff_facts_file=None)
        with pytest.raises(SystemExit) as raised:
            run(oc_launch._run_launch(args, {}))
        assert "row -009 is a legacy mirror reservation" in str(raised.value)
        assert "allocates -002" in str(raised.value)
        assert [int(r["number"]) for r in w.store.read("SELECT number FROM seats_tenures ORDER BY number")] == [1]
        assert not w.wf.writes, "no session creation, no Workflowy write"


# ------------------------------------------------------------------------------- WO-6 · the shared four-list notice

def _deliver(w, key: str, consumed: str) -> int:
    mid = int(w.store.read("SELECT id FROM msg_messages WHERE key=?", (key,))[0]["id"])
    with w.store.write("msg") as tx:
        tx.execute("UPDATE msg_messages SET state='delivered', consumed_state=?, delivered_at=? WHERE id=?",
                   (consumed, NOW, mid))
    return mid


def test_wo6_handover_snapshot_four_lists_and_answered_ask_exclusion(tmp_path, monkeypatch):
    """P4.3 / F6: the one snapshot reads every list and excludes an answered ask."""
    with world(tmp_path, monkeypatch) as w:
        unknown = w.mail.send(key="c1-unknown", kind="note", sender="manager", recipient=SCOPE,
                              body="Delivered but never consumed.", authority="manager", sender_actor="manager",
                              sender_class="standing_role", author_kind="agent_steer", when="now", program=P)
        not_consumed = w.mail.send(key="c1-not-consumed", kind="note", sender="manager", recipient=SCOPE,
                                   body="Delivered and refused by its reader.", authority="manager",
                                   sender_actor="manager", sender_class="standing_role", author_kind="agent_steer",
                                   when="now", program=P)
        unknown_id = _deliver(w, "c1-unknown", "unknown")
        not_consumed_id = _deliver(w, "c1-not-consumed", "not_consumed")
        assert w.store.read("SELECT * FROM msg_handover_obligations") == []
        snapshot = handover_snapshot(w.store, SCOPE, P)
        assert snapshot is not None
        assert f"M-{unknown_id}" in snapshot and f"M-{not_consumed_id}" in snapshot
        assert snapshot.splitlines()[0] == "Unconsumed admissions: " + ", ".join(
            f"M-{mid}" for mid in sorted((unknown_id, not_consumed_id))) + "."

        # Withdraw the delivered pair; an ask delivered but answered must not appear, so the snapshot is None.
        with w.store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET state='withdrawn' WHERE id IN (?,?)", (unknown_id, not_consumed_id))
        ask = w.mail.send(key="c1-answered-ask", kind="ask", sender="manager", recipient=SCOPE,
                          body="Answered already.", authority="manager", sender_actor="manager",
                          sender_class="standing_role", author_kind="agent_steer", when="now", program=P)
        ask_id = int(ask["id"])
        with w.store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET state='delivered', answered_by=?, answered_at=? WHERE id=?",
                       (unknown_id, NOW, ask_id))
        assert handover_snapshot(w.store, SCOPE, P) is None

        # W3-A's optional decisions table: strict program filter, revision shown, and a closed decision's unpaid debt.
        w.store._run(
            "CREATE TABLE dk_decisions(id TEXT PRIMARY KEY, program TEXT, state TEXT, effective_rev INTEGER, "
            "resume_owed INTEGER, resume_paid_at REAL)")
        for values in (("D-OPEN", P, "open", 3, 0, None),
                       ("D-DEBT", P, "cancelled", 2, 1, None),
                       ("D-PAID", P, "paid", 1, 1, NOW),
                       ("D-OTHER", "[ap:OTHER1]", "open", 1, 0, None)):
            w.store._run("INSERT INTO dk_decisions VALUES (?,?,?,?,?,?)", values)
        snapshot = handover_snapshot(w.store, SCOPE, P)
        assert snapshot is not None
        assert "Open decisions: D-OPEN (rev 3)." in snapshot
        assert "Unpaid resume debts: D-DEBT (rev 2)." in snapshot
        assert "D-PAID" not in snapshot and "D-OTHER" not in snapshot
        assert "Open asks" not in snapshot


def test_wo6_mirror_adoption_and_oc_registry_register_use_unified_notice_and_teardown(tmp_path, monkeypatch):
    """P4.3 / P8.5 / F6: the Keeper's adoption and the manual register share the notice; register tears down."""
    import engine.keeper as keeper_module
    from engine.seats import mirror as mirror_module

    with world(tmp_path, monkeypatch) as w:
        w.install_room(monkeypatch)
        w.session(C)
        w.session(O)
        for sid in ("ses_w4a_c1_keep", "ses_w4a_c1_notice", "ses_w4a_c1_reg"):
            w.session(sid)
        w.bind(C, expect=0)

        # (a) direct reconcile with NO builder: a forward row is adopted but no generic notice is invented.
        w.wf.notes[P] = root_note([legacy_row(2, O)])
        first = mirror_module.reconcile_mirror(
            w.store, w.roles, w.meta, w.wf, observations={P: raw_interface(w.wf.notes[P])["sessions"]},
            mail_send=w.mail.send, now=NOW)
        assert first.adopted == 1 and first.conflicts == []
        assert w.store.read("SELECT * FROM msg_messages WHERE kind='notice'") == []

        # (b) the Keeper's own step with empty obligations: still zero notices; with an open ask: the real four-list one.
        keeper = keeper_module.Keeper(w.store, w.seats, boot_at=None, clock=lambda: NOW, world={"wf": w.wf})
        monkeypatch.setattr(keeper.mail, "spawn", lambda *a, **k: None)
        keeper.meta.last_mirror_observations = {P: [legacy_row(3, "ses_w4a_c1_keep")]}
        zero = keeper._mirror_step(NOW + 1)
        assert any("adopted 1 unmirrored tenure" in line for line in zero["did"]), zero
        assert w.store.read("SELECT * FROM msg_messages WHERE kind='notice'") == []

        ask = w.mail.send(key="c1-keeper-ask", kind="ask", sender="manager", recipient=SCOPE,
                          body="An open handover question.", authority="manager", sender_actor="manager",
                          sender_class="standing_role", author_kind="agent_steer", when="now", program=P)
        keeper.meta.last_mirror_observations = {P: [legacy_row(4, "ses_w4a_c1_notice")]}
        noticed = keeper._mirror_step(NOW + 2)
        assert any("adopted 1 unmirrored tenure" in line for line in noticed["did"]), noticed
        notice = w.store.read("SELECT * FROM msg_messages WHERE key=?", (f"handover:{SCOPE}:4",))
        assert len(notice) == 1 and str(ask["id"]) in notice[0]["body"]
        assert notice[0]["kind"] == "notice"

        # (c) the manual register: same shared notice in the bind's own transaction, then the predecessor's teardown.
        from engine.door import Door
        retired = []

        def retire(self, sid, **kwargs):
            retired.append(sid)
            return {"ok": True, "session_id": sid, "deleted_shells": [], "excluded_shells": [],
                    "remaining_shells": [], "interrupted": False, "error": None}

        monkeypatch.setattr(Door, "retire_session", retire)
        w.session("ses_w4a_c1_reg")
        bound = run(oc_registry.register(w.wf, P, session_id="ses_w4a_c1_reg", authority=AUTH, briefs=BRIEFS,
                                         action="resume", human_present=False))
        assert (bound["number"], bound["session_id"], bound["state"]) == (5, "ses_w4a_c1_reg", "running")
        assert retired and set(retired) == {"ses_w4a_c1_notice"}, retired
        previous = tenures.get(w.store, SCOPE, "conductor", 4)
        assert previous.state == "ended" and previous.ending == "handed_over"
        closes = w.room.closes(session="ses_w4a_c1_notice")["items"]
        assert closes and closes[-1]["mode"] == "handover"
        notice = w.store.read("SELECT * FROM msg_messages WHERE key=?", (f"handover:{SCOPE}:5",))
        assert len(notice) == 1 and str(ask["id"]) in notice[0]["body"]


def test_wo6_oc_registry_activate_refuses_ended_tenure(tmp_path, monkeypatch):
    """P4.3 / F9: an ended tenure can never be acknowledged back to running."""
    with world(tmp_path, monkeypatch) as w:
        w.install_room(monkeypatch)
        w.session(C)
        w.bind(C, expect=0)
        tenures.end(w.store, w.roles, scope=SCOPE, role="conductor", expect=1, ending="ended")
        before = w.rows()
        with pytest.raises(oc_registry.RegistryError) as raised:
            run(oc_registry.activate(w.wf, P, 1))
        assert "not open; retired tenures cannot be reactivated" in str(raised.value)
        assert w.rows() == before and tenures.get(w.store, SCOPE, "conductor", 1).state == "ended"


# ------------------------------------------------------------------------------- WO-7 · envelope checks and convergence

def test_wo7_mirror_refuses_workflowy_tool_error_envelope(tmp_path, monkeypatch):
    """P2.4 / F12: a non-throwing refusal is an error, never a repair, and never a synced fingerprint."""
    from engine.seats import mirror as mirror_module

    with world(tmp_path, monkeypatch) as w:
        w.session(C)
        w.bind(C, expect=0)
        original = w.wf.call

        async def call(family, verb, params):
            if (family, verb) == ("node", "edit"):
                return json.dumps({"success": False, "error": {"code": "frozen_target", "message": "frozen"}})
            return await original(family, verb, params)

        w.wf.call = call
        result = mirror_module.reconcile_mirror(w.store, w.roles, w.meta, w.wf, observations={P: []}, now=NOW)
        assert result.repaired == 0 and result.ok is False and result.errors
        assert any("frozen_target" in error for error in result.errors), result.errors
        assert w.store.read("SELECT * FROM seats_mirror_synced") == []


def test_wo7_post_end_mirror_lag_heals_once_and_hostile_revival_after_sync_conflicts(tmp_path, monkeypatch):
    """P2.4 / P8.5 / F4: an unsynced end lags and heals; a synced stopped row flipped back is a conflict."""
    import oc_common
    from engine.seats import mirror as mirror_module

    with world(tmp_path, monkeypatch) as w:
        w.session(C)
        w.bind(C, expect=0)
        first = mirror_module.reconcile_mirror(
            w.store, w.roles, w.meta, w.wf, observations={P: [legacy_row(1, C)]}, now=NOW)
        assert (first.repaired, first.conflicts, first.errors) == (1, [], [])
        assert raw_interface(w.wf.notes[P])["sessions"][0]["state"] == "running"

        # The SQLite end commits with no immediate mirror write; the next pass tolerates and heals the lag once.
        tenures.end(w.store, w.roles, scope=SCOPE, role="conductor", expect=1, ending="ended")
        healed = mirror_module.reconcile_mirror(
            w.store, w.roles, w.meta, w.wf, observations={P: [legacy_row(1, C)]}, now=NOW + 1)
        assert (healed.repaired, healed.conflicts, healed.errors) == (1, [], [])
        assert raw_interface(w.wf.notes[P])["sessions"][0]["state"] == "stopped"

        # Flipping the already-synced stopped row back to running is a hostile revival: conflict, no tenure change.
        before = w.rows()
        w.wf.notes[P] = root_note([legacy_row(1, C)])
        hostile = mirror_module.reconcile_mirror(
            w.store, w.roles, w.meta, w.wf, observations={P: [legacy_row(1, C)]}, now=NOW + 2)
        assert "mirror_conflict" in json.dumps(hostile.to_dict(), default=str)
        assert w.rows() == before

        # oc_room's own end commits and rewrites the root mirror when Workflowy is reachable...
        w.session(O)
        w.bind(O, expect=0)
        w.wf.notes[P] = root_note([legacy_row(1, C, state="stopped")])
        ended = oc_room._tenure_end(w.room, {"arg2": SCOPE, "ending": "ended", "expect": 2})
        assert ended["data"]["state"] == "ended"
        rows = raw_interface(w.wf.notes[P])["sessions"]
        assert [int(row["number"]) for row in rows] == [1, 2] and rows[-1]["state"] == "stopped"

        # ...and still commits SQLite when Workflowy is unreachable.
        w.session(N)
        w.bind(N, expect=0)

        def offline(*args, **kwargs):
            raise OSError("Workflowy is not reachable")

        monkeypatch.setattr(oc_common, "WorkflowyHTTP", offline)
        ended = oc_room._tenure_end(w.room, {"arg2": SCOPE, "ending": "ended", "expect": 3})
        assert ended["data"]["state"] == "ended"
        assert tenures.get(w.store, SCOPE, "conductor", 3).state == "ended"
