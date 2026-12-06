"""U2 remediation, Leg B2 (WorkOrder [ap:6JAY76] W4, W5, W6; contract [ap:YTGG90] §§2 inv. 3, 6.2, 6.7, 6.8, 6.11):
the boundary tests that would have caught findings [ap:IQMLLR] F4, F9(b)(c) and F11(d), plus U2-A's named gap (a
``rule:ID`` rule chained after a ``page`` rule).

Every return runs through the real Switchboard pass (``Switchboard.step``) and the real route child
(``return_lanes.route_action``) on the test's own store; turn ends are read through the real native adapters patched
only at their transport (Leg A's fixtures); a PAGE runs the real U1 executor (``execute_step``) over U1's own fixture
runtime, entered through the PAGE child's real ``return_actions.run``. No live backend, store or Workflowy is touched.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone

import pytest

import conductor_bookkeeping
import test_engine_switchboard as base
from engine.switchboard import checks, commitments, digest, return_actions, return_lanes, watches
from test_engine_switchboard import T0
from test_return_loop_remediation_a import (  # noqa: F401 — the native transports, in their own shapes
    AGY, AGY_INPUT, DONE, REAL_SEAT_RETURN_EVIDENCE, WORKER, agy, arm, claude, of_kind, opencode, prepared, returns,
    start_once, start_rule, target, watch)
from test_switchboard_return_lanes import (  # noqa: F401 — the fixtures (the autouse ones apply here too)
    arm_request, child_on_lanes_board, lanes_board, no_live_observation_file, no_live_return_evidence)

P, S, COND = base.P, base.S, base.COND
FINDER = "[ap:FIND01]"
ADJ = "[ap:SOCKET]"          # the adjudicator's pre-made dock (U1's fixture names its existing socket so)
PAGE_B = "[ap:PAGE]"


def _page_b(monkeypatch, tmp_path):
    """Page B, already authored: one job ``adjudicator`` on its pre-made dock (``next.mode: existing``), its own
    run.id ``op-adjudicate``; U1's executor runs over its fixture runtime, and the planner reads the same note."""
    from test_conductor_bookkeeping_forms import run_block
    from test_oc_step import StepRuntime, install, quick_job, start_for
    runtime = StepRuntime(tmp_path / "u1-page-b")
    job = {**quick_job("existing", runtime, role="ADJUDICATOR"), "key": "adjudicator"}
    install(runtime, run_block(id="op-adjudicate", next=[job], start=[start_for("adjudicator", command="seat.quick")]))
    base.NOTES[PAGE_B] = runtime.notes[PAGE_B][1]

    class Seal:
        async def __aenter__(self):
            return runtime

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr("oc_seal.SealClient", Seal)
    monkeypatch.setattr(conductor_bookkeeping, "BookkeepingRuntime", lambda wf: runtime)
    return runtime


def _finder_arms_page_b(sb, rules=()):
    """Page A (operation ``op-finder``, job ``finder``) arms ``page: B`` on the finder's matching return."""
    page_rule = {"id": "adjudicate", "after": "job:finder", "when": {"source": "native_last_line", "equals": DONE},
                 "action": {"kind": "page", "page": PAGE_B}}
    return arm(sb, "op-finder", [page_rule, *rules], targets=[target(WORKER, job="finder", socket=FINDER)])


# ================================================================ W4 · a PAGE runs under its own page's identity

def test_w4_a_page_runs_under_its_own_pages_identity(lanes_board, child_on_lanes_board, opencode, monkeypatch,
                                                     tmp_path):
    """[ap:IQMLLR] F4's probe: Page A (job ``finder``) arms ``page: B`` (job ``adjudicator``, ``next.mode:
    existing``); the finder returns matching. B is planned at arming (its own operation id and input digest); its
    ``run_page`` row, its start row and its P9 label are B's own; the adjudicator starts once under them; the action
    closes done with no "remains unproved" notice and no start row for the finder's socket; the automatic-start counter
    counts one."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    runtime = _page_b(monkeypatch, tmp_path)
    own = sb.commit(P, after="ses_author", start=ADJ, agent="quick-opus55-max", by=COND, now=T0)   # B's socket's P9
    other = sb.commit(P, after="ses_other", start=FINDER, agent="quick-opus55-max", by=COND, now=T0)   # A's socket's
    got = _finder_arms_page_b(sb)
    record = watch(store, got["watches"][0])["return_arms"]["op-finder:job:finder"]
    assert record["pages"]["adjudicate"] == {
        "page": PAGE_B, "operation": "op-adjudicate",
        "input_sha256": hashlib.sha256(base.NOTES[PAGE_B].encode()).hexdigest(),
        "jobs": [{"key": "adjudicator", "mode": "existing", "socket": ADJ}]}          # planned at arming

    opencode.ends(WORKER, f"The findings are written.\n{DONE}")
    _, new = returns(sb, store, spawns, WORKER, subject="FIND01", at=T0 + 60)
    page_row, = of_kind(store, new, "run_page")
    assert page_row["rule"] == "page:op-adjudicate"                                   # B's operation, never op-finder

    claimed: list = []
    real_start = runtime.start

    async def start(compiled, *, journal, job):        # what the store holds at the moment U1 starts B's job
        claimed.append([(r["rule"], r["target"], r["state"])
                        for r in store.read("SELECT * FROM sb_actions WHERE kind='start_seat' AND would=0")])
        return await real_start(compiled, journal=journal, job=job)
    monkeypatch.setattr(runtime, "start", start)
    got = return_actions.run(page_row["id"], store=store, now=T0 + 70)
    assert got["did"].startswith("ran:")
    assert len(runtime.started) == 1 and runtime.events.count("start adjudicator") == 1   # once
    assert claimed == [[("page:op-adjudicate:adjudicator", ADJ, "intended")]]          # its own row, before its start
    assert runtime.commitment_labels == {"adjudicator": own["label"]}                 # its own socket's P9 claim
    assert other["label"] not in str(runtime.commitment_labels)                       # never the arming page's
    rows = store.read("SELECT * FROM sb_actions WHERE kind='start_seat' AND would=0")
    assert [(r["rule"], r["target"], r["state"]) for r in rows] == [("page:op-adjudicate:adjudicator", ADJ, "done")]
    assert not [r for r in rows if r["target"] == FINDER]                             # no row for the finder's socket
    done = return_actions._row(store, page_row["id"], by_id=True)
    assert done["state"] == "done"
    assert store.read("SELECT outcome FROM engine_once WHERE key=?", (page_row["key"],))[0]["outcome"] == "done"
    assert not [text for _, text in adapter.sent if "remains unproved" in text] and adapter.sent == []
    assert checks.within_cap(checks.Ctx(store, meta, T0 + 80, None, {"program": P}, P)).found.startswith(
        "1 automatic start(s)")                                                         # the counter counts one
    # a restart of the same child replays nothing
    assert "nothing done" in return_actions.run(page_row["id"], store=store, now=T0 + 90)["did"]
    assert len(runtime.started) == 1

    # two page rules of one operation never share rows: each fires under its own target page's identity
    from test_switchboard_return_lanes import u1_page
    u1_page("[ap:PAGEX1]", "op-x", {"main": "[ap:XJOB01]"})
    u1_page("[ap:PAGEY1]", "op-y", {"main": "[ap:YJOB01]"})
    two = arm(sb, "op-two", [
        {"id": "x", "after": "job:a", "when": {"source": "native_last_line", "equals": DONE},
         "action": {"kind": "page", "page": "[ap:PAGEX1]"}},
        {"id": "y", "after": "job:b", "when": {"source": "native_last_line", "equals": DONE},
         "action": {"kind": "page", "page": "[ap:PAGEY1]"}}],
        targets=[target("ses_a", job="a", socket="[ap:JOBA01]"), target("ses_b", job="b", socket="[ap:JOBB01]")],
        now=T0 + 100)
    assert len(two["watches"]) == 2
    tags = []
    for session, subject, at in (("ses_a", "JOBA01", T0 + 160), ("ses_b", "JOBB01", T0 + 190)):
        opencode.ends(session, DONE)
        _, new = returns(sb, store, spawns, session, subject=subject, at=at)
        tags += [r["rule"] for r in of_kind(store, new, "run_page")]
    assert tags == ["page:op-x", "page:op-y"]


def test_w4_a_rule_chained_after_a_page_rule_is_armed_on_its_started_worker(lanes_board, child_on_lanes_board,
                                                                            opencode, claude, monkeypatch, tmp_path):
    """U2-A's named gap: a ``rule:ID`` rule authored after a ``page`` rule is armed on the worker that PAGE started,
    once its start is established (its native session, from U1's own per-job receipt), and fires on that worker's
    own matching return."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    runtime = _page_b(monkeypatch, tmp_path)
    NEXT = "[ap:CHAIN1]"
    prepared(notes, NEXT)
    _finder_arms_page_b(sb, [start_rule("after the adjudicator", NEXT, after="rule:adjudicate", equals="GO")])
    assert commitments.armed_on(store, NEXT) is None             # no target before the PAGE's worker exists
    opencode.ends(WORKER, DONE)
    _, new = returns(sb, store, spawns, WORKER, subject="FIND01", at=T0 + 60)
    page_row, = of_kind(store, new, "run_page")
    return_actions.run(page_row["id"], store=store, now=T0 + 70)
    worker = runtime.native["adjudicator"]["target"]
    chained, = [w for w in watches.live(store) if w.get("target") == worker]
    assert chained["return_target"]["session"] == worker and chained["return_target"]["socket"] == ADJ
    arm_record = chained["return_arms"]["op-finder:rule:adjudicate:adjudicator"]
    cid = arm_record["commitments"]["after the adjudicator"]
    assert commitments.get(store, cid)["after"] == worker and commitments.get(store, cid)["state"] == "armed"
    assert return_actions.run(page_row["id"], store=store, now=T0 + 75)["did"].endswith("nothing done")

    claude.ends(worker, "The verdict is written.\nGO")              # the PAGE's worker returns: its chained rule fires
    _, new = returns(sb, store, spawns, worker, subject="SOCKET", at=T0 + 120)
    child, = of_kind(store, new, "run_return_start")
    assert child["commitment"] == cid
    assert watch(store, chained["id"])["episode"]["matched_ids"] == ["after the adjudicator"]


# ================================================================ W5 · clock starts arm alone and suspend visibly

def test_w5_a_no_start_pages_clock_start_suspends_visibly_and_confirm_fires_it_once(lanes_board,
                                                                                     child_on_lanes_board):
    """[ap:IQMLLR] F9(b)(c)'s probe: a page that starts no worker arms an ``after: {at}`` start (its scheduled item
    holds custody alone); a Manager's steer arrives before the instant. At the instant the item reaches its firing,
    the commitment's own checks suspend it — never skipped silently — and (WorkOrder [ap:D8JDI1] U2F-W1) exactly one
    Door send wakes the Conductor with the engine's ``confirm N`` line; after ``confirm`` the job starts once, under
    the same scheduled key, with no further send."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    NIGHT = "[ap:NIGHT1]"
    prepared(notes, NIGHT)
    meta.sockets[NIGHT] = {"status": "dispatched"}
    at_text = datetime.fromtimestamp(T0 + 300, timezone.utc).isoformat().replace("+00:00", "Z")
    rule = {"id": "start off-peak", "after": {"at": at_text}, "when": {"source": "clock", "equals": "due"},
            "action": start_rule("x", NIGHT)["action"]}
    got = sb.returns.arm(arm_request(operation="op-night", input_sha256="7" * 64, targets=[],
                                     then={"schema_version": 1, "waits": [], "rules": [rule]}), by=COND, now=T0)
    cid, = got["commitments"]
    holder = watch(store, got["watches"][0])
    assert holder["target"] == "clock:op-night" and holder["return_target"]["kind"] == "clock"
    (key, item), = holder["scheduled"].items()
    assert item["state"] == "waiting" and item["commitment"] == cid               # custody without a worker target

    store.event("meta", "steer.arrived", at=T0 + 100, program=P, session=COND, cause="manager", input="m-late")
    sb.step(T0 + 200)                                                              # before the instant: nothing
    assert watch(store, holder["id"])["scheduled"][key]["state"] == "waiting"
    sb.step(T0 + 310)                                                              # the instant
    assert commitments.get(store, cid)["state"] == "suspended"
    assert watch(store, holder["id"])["scheduled"][key]["state"] == "suspended"   # visible, never skipped
    assert not of_kind(store, spawns, "run_return_start")
    (to, text), = adapter.sent                                                    # the Conductor woken, once (F1)
    assert to == COND and "is suspended because a Manager's word reached the program" in text
    assert f"oc.sh switchboard confirm {cid}" in text and f"oc.sh switchboard cancel {cid}" in text
    assert not [d for d in digest.queued(store, P) if f"confirm {cid}" in d["text"]]   # delivered, not left queued
    assert watch(store, holder["id"])["state"] == "closed"                        # nothing left waiting on it
    sb.step(T0 + 320)
    assert len(adapter.sent) == 1                                                 # a later pass sends nothing more

    sb.confirm(cid, by=COND, now=T0 + 400)
    sb.step(T0 + 401)
    sb.step(T0 + 402)
    child, = [r for r in of_kind(store, spawns, "run_return_start") if r["commitment"] == cid]
    fired = watch(store, holder["id"])["scheduled"][key]
    assert fired["state"] == "fired" and fired.get("refired_at") == T0 + 401      # the same scheduled key
    ran = start_once(store, child, "ses_night", NIGHT, now=T0 + 403)
    assert len(ran) == 1
    sb.step(T0 + 404)
    sb.step(T0 + 405)
    assert commitments.get(store, cid)["state"] == "fired"
    assert len(of_kind(store, spawns, "run_return_start")) == 1                   # once
    assert len(adapter.sent) == 1                                                 # the start itself woke nobody


# ================================================================ W6 · the lane-2 notice says what returned

def test_w6_a_no_rule_return_notice_names_its_socket_and_return_id(lanes_board, child_on_lanes_board, agy,
                                                                   monkeypatch):
    """[ap:IQMLLR] F11(d)'s probe: at the Door boundary, an adopted return that matches no rule delivers one
    outcome-first notice naming its socket and its return id, its report, its source page and rule, the field read,
    the prepared alternative still armed with its cancel command, and the U1 receipt pointer; the digest attaches."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    monkeypatch.setattr(conductor_bookkeeping, "seat_return_evidence", REAL_SEAT_RETURN_EVIDENCE)
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})
    ALT = "[ap:ALT001]"
    prepared(notes, ALT)
    meta.sockets[S] = {"status": "done", "heading": "## Result"}
    digest.add(store, P, "an earlier fact", now=T0)
    got = arm(sb, "op-notice", [start_rule("on GO the adjudicator", ALT, equals="GO")],
              targets=[target(AGY, input_id=AGY_INPUT)])
    cid, = got["commitments"]
    agy.ends(AGY, [["Reading the sources."], ["Two findings need a repair.", "AMEND"]])
    returns(sb, store, spawns, AGY, subject="WORK01", at=T0 + 60)
    (to, text), = adapter.sent
    return_id = watch(store, got["watches"][0])["episode"]["return_id"]
    assert to == COND and return_id and return_id == REAL_SEAT_RETURN_EVIDENCE(AGY, program=P)["return_id"]
    assert f"{S} returned · no rule matched: native_last_line is 'AMEND'" in text        # outcome first
    assert f"Return id: {return_id}." in text and S in text
    assert f"output {S} (done: ## Result)" in text                                   # as text.landed reads it
    assert "Source: page [ap:PAGE01] · operation op-notice · job:main · no rule matched." in text
    label = commitments.get(store, cid)["label"]
    assert f"prepared alternative {label} on {ALT}" in text and f"oc.sh switchboard cancel {cid} --why-file F" in text
    assert "U1 receipt: operation op-notice of [ap:PAGE01]" in text
    assert "The fork lane is off." in text and "an earlier fact" in text and digest.HEADER in text   # one notice
