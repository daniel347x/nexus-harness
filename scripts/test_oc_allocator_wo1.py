"""WO-1: dormant choices, incumbent ties and the audit seat stand."""
import copy
import time

import pytest

import oc_allocator_loop as loop
import oc_allocator_plan as plan
from test_oc_allocator_plan import NOW, SOL, problem, program, seat, solved, solver, window


OTHER = "gpt-6.1-sol@xhigh"


def running_choice(*, work=0, audit="standard", incumbent=OTHER):
    p = program(work=work, choices=[seat(SOL, "chatgpt"), seat(OTHER, "chatgpt")])
    p.update(state="running", share=1, max_lines=1, audit_level_fixed=None)
    p["rule"]["lines"] = 1
    p["current"].update(
        lines=1, seats={"implementers": [{"agent": incumbent, "seat": incumbent, "lines": 1}]},
        audit_level=audit, since=NOW - 7 * 3600)
    p["audit_levels"] = [
        {"level": "thorough", "q": 1, "tier": "preferred"},
        {"level": "standard", "q": 1, "tier": "preferred"}]
    p["options"] = [{"audit_level": a["level"], "q": 1,
                     "accepted_per_line_hour": 1, "eta": {}} for a in p["audit_levels"]]
    return problem([p], [window("chatgpt:personal", reset=6, limit=1000, used=500)], horizon=6)


@solver
@pytest.mark.parametrize("audit", ["standard", "thorough"])
@pytest.mark.parametrize("probe", ["original", "meter_plus", "meter_minus", "spend_plus"])
def test_wo1_a_zero_funded_work_keeps_current_choices(audit, probe):
    pr = running_choice(audit=audit)
    p = pr["programs"][0]
    wid = "chatgpt:personal/weekly"
    p["measured_spend"][wid] = 1.0
    if probe.startswith("meter"):
        pr["windows"][0]["used"] += pr["windows"][0]["limit"] * .005 * (
            1 if probe == "meter_plus" else -1)
        pr["windows"][0]["paced_room"] = [loop.paced_room(
            pr["windows"][0], pr["periods"][0]["end"], NOW, .95)]
    if probe == "spend_plus":
        p["measured_spend"][wid] *= 1.01
        # The problem is already joined: carry the additional observed debit
        # into its bucket credit in the same native pace units as update_credits.
        pace = pr["windows"][0]["paced_room"][0] / 6
        p["credit_hours"][wid] = -.01 / pace
    answer = solved(pr)
    row = answer["programs"][0]
    assert answer["solver"]["forecasts"][p["key"]][0]["primary_hours"] == 0
    for field in ("seats", "role_seats", "audit_level"):
        assert row[field] == p["current"][field]
    assert loop.change_for(row, p, NOW) is None


@solver
@pytest.mark.parametrize("near", [False, True])
def test_wo1_b_equal_protected_values_keep_incumbent_before_ladder_order(near):
    pr = running_choice(work=3 if near else None, audit="thorough")
    pr["kappa_line_hours"] = 0
    if near:
        pr["programs"][0]["speed"][SOL] = 1.005
        # Isolate the subordinate speed tie. A smaller horizon room grant
        # caused by different paid hours would not be a protected-value tie.
        for cells in pr["programs"][0]["prices"].values():
            for cell in cells.values():
                cell.update(mean=0, p90=0)
    answer = solved(pr)
    row = answer["programs"][0]
    assert row["seats"] == pr["programs"][0]["current"]["seats"]
    assert answer["solver"]["forecasts"][row["key"]][0]["primary_hours"] == pytest.approx(3 if near else 6)


def test_wo1_c_audit_only_change_inside_stand_is_not_sent():
    pr = running_choice(work=None)
    p = pr["programs"][0]
    p["current"]["since"] = NOW - 3600
    row = loop.row_template(p)
    row.update(state="running", lines=1, seats=copy.deepcopy(p["current"]["seats"]),
               audit_level="thorough")
    loop.keep_stable(row, p, pr["language"]["defaults"], NOW, windows=pr["windows"])
    assert row["audit_level"] == "standard"
    assert loop.change_for(row, p, NOW) is None


@solver
def test_wo1_d_unknown_current_audit_stays_unknown_without_a_field():
    pr = running_choice(audit=None)
    p = pr["programs"][0]
    row = solved(pr)["programs"][0]
    assert row["audit_level"] is None
    assert "audit_level" not in (loop.change_for(row, p, NOW) or {})


@solver
def test_wo1_e_withdrawn_zero_weight_seat_uses_best_admitted_rung():
    pr = running_choice(incumbent="gpt-6.1-sol@max")
    p = pr["programs"][0]
    p["ladders"]["implementers"]["seats"][0].update(tier="acceptable", q=.85)
    answer = solved(pr)
    row = answer["programs"][0]
    assert row["seats"]["implementers"] == [{"agent": OTHER, "seat": OTHER, "lines": 1}]
    assert row["audit_level"] == p["current"]["audit_level"]


@solver
def test_wo1_a_zero_hour_role_block_keeps_its_current_choice():
    pr = running_choice(work=3, audit="thorough")
    p = pr["programs"][0]
    block = {"roles": ["navigator"], "seats": [seat(SOL, "chatgpt"), seat(OTHER, "chatgpt")],
             "strict": False, "exposure": 0, "care": "flexible", "ladder": "support"}
    p["ladders"]["support"] = block
    p["role_overrides"]["navigator"] = copy.deepcopy(block)
    p["current"]["role_seats"]["navigator"] = [{"agent": OTHER, "seat": OTHER}]
    for key in (SOL, OTHER):
        p["prices"][(key, "support")] = copy.deepcopy(p["prices"][(key, "implementers")])
    row = solved(pr)["programs"][0]
    assert row["role_seats"] == p["current"]["role_seats"]


@solver
def test_wo1_protected_value_does_not_yield_even_half_a_percent_for_incumbent():
    pr = running_choice(work=None, audit="thorough")
    pr["kappa_line_hours"] = 0
    pr["programs"][0]["speed"][SOL] = 1.005
    row = solved(pr)["programs"][0]
    assert row["seats"]["implementers"][0]["seat"] == SOL


def test_wo1_audit_change_needs_payback_after_the_stand_and_withdrawal_is_forced():
    pr = running_choice(work=None)
    p = pr["programs"][0]
    row = loop.row_template(p)
    row.update(state="running", lines=1, seats=copy.deepcopy(p["current"]["seats"]),
               audit_level="thorough")
    # Equal accepted value does not earn the existing quarter-line-hour cost.
    kept = loop.keep_stable(copy.deepcopy(row), p, pr["language"]["defaults"], NOW)
    assert kept["audit_level"] == "standard"
    p["audit_levels"][1]["q"] = .85
    changed = loop.keep_stable(copy.deepcopy(row), p, pr["language"]["defaults"], NOW)
    assert loop.change_for(changed, p, NOW)["audit_level"] == "thorough"
    p["current"]["since"] = NOW - 1
    p["audit_levels"] = p["audit_levels"][:1]
    forced = loop.keep_stable(copy.deepcopy(row), p, pr["language"]["defaults"], NOW)
    assert loop.change_for(forced, p, NOW)["audit_level"] == "thorough"


def test_wo1_recovered_audit_change_starts_the_same_stand_as_a_seat():
    pr = running_choice(work=None)
    before = copy.deepcopy(pr["programs"][0]["current"])
    state = loop.initial_state()
    state["programs"] = {"example": copy.deepcopy(before)}
    after = {**loop.allocation_fields(before), "audit_level": "thorough"}
    loop.reconcile_actions(state, [{
        "kind": "steer", "id": "audit change", "key": "example", "at": NOW,
        "after": after, "before": before, "wait": None}])
    assert state["programs"]["example"]["since"] == NOW


def test_wo1_audit_stand_does_not_change_an_independent_line_decision():
    pr = running_choice(work=None)
    p = pr["programs"][0]
    p["current"]["since"] = NOW - 3600
    row = loop.row_template(p)
    row.update(state="running", lines=2, audit_level="thorough",
               seats={"implementers": [{"agent": OTHER, "seat": OTHER, "lines": 2}]})
    loop.keep_stable(row, p, pr["language"]["defaults"], NOW)
    assert row["audit_level"] == "standard"
    assert row["lines"] == 2
    assert row["seats"]["implementers"][0]["lines"] == 2


@solver
def test_wo1_an_unfinished_tie_pass_is_not_labelled_proved(monkeypatch):
    pr = running_choice(work=3)
    model = plan._build_model(pr, relaxed=False, periods=pr["periods"][:1])
    model.whole_line_step = True
    deadline = time.perf_counter() + 60
    preferences = plan._tie_preferences
    with monkeypatch.context() as patch:
        def expired(model):
            result = preferences(model)
            patch.setattr(plan.time, "perf_counter", lambda: deadline + 1)
            return result
        patch.setattr(plan, "_tie_preferences", expired)
        run = plan._ordered_solve(model, deadline)
    assert run.required_accepted
    assert not run.complete
    assert run.phases[-1]["name"].startswith("ties · ")
    assert run.phases[-1]["status"] == "best_found"


@solver
@pytest.mark.parametrize("quick", [False, True])
def test_wo1_a_closed_agent_route_does_not_survive_an_open_alias(quick):
    pr = running_choice(incumbent=SOL)
    p = pr["programs"][0]
    p["ladders"]["implementers"]["seats"] = [
        {**seat(SOL, "chatgpt"), "routes": [
            {"agent": SOL, "pool": "chatgpt"}, {"agent": "open-route", "pool": "grok"}]}]
    p["current"]["logins"] = {"chatgpt": "personal"}
    if quick:
        p["current"]["seats"]["implementers"][0]["agent"] = f"quick-{SOL}"
    p["current"]["since"] = NOW - 1
    p["rule"]["hard"] = ["chatgpt:personal"]
    pr["windows"].append(window("grok:main", reset=6, limit=1000, used=500))
    p["prices"][(SOL, "implementers")]["grok:main/weekly"] = {"mean": .01, "p90": .01}
    answer = solved(pr)
    row = answer["programs"][0]
    period0 = answer["solver"]["forecasts"][p["key"]][0]
    assert row["seats"]["implementers"][0]["agent"] == "open-route"
    loop.keep_stable(row, p, pr["language"]["defaults"], NOW, windows=pr["windows"], period0=period0)
    assert row["seats"]["implementers"][0]["agent"] == "open-route"


@solver
def test_wo1_an_open_route_alias_keeps_the_observed_incumbent():
    pr = running_choice(incumbent=SOL)
    p = pr["programs"][0]
    p["current"]["seats"]["implementers"][0]["agent"] = f"quick-{SOL}"
    row = solved(pr)["programs"][0]
    assert row["seats"] == p["current"]["seats"]


def test_wo1_funded_stand_does_not_redecide_a_dormant_role_choice():
    pr = running_choice(work=3)
    p = pr["programs"][0]
    p["current"]["since"] = NOW - 1
    p["role_overrides"]["navigator"] = {
        "ladder": "support", "roles": ["navigator"], "seats": [seat(SOL, "chatgpt")], "strict": False}
    p["current"]["role_seats"] = {"navigator": [{"agent": "closed-route", "seat": SOL}]}
    row = loop.row_template(p)
    row.update(lines=1, state="running", audit_level="thorough",
               seats={"implementers": [{"agent": SOL, "seat": SOL, "lines": 1}]},
               role_seats={"navigator": [{"agent": "open-route", "seat": SOL}]})
    period0 = {"primary_hours": 3, "seat_hours": {"implementers": {(SOL, "chatgpt:personal"): 3}}}
    loop.keep_stable(row, p, pr["language"]["defaults"], NOW, period0=period0)
    assert row["seats"] == p["current"]["seats"]
    assert row["role_seats"]["navigator"][0]["agent"] == "open-route"
    assert row["audit_level"] == "standard"


def test_wo1_indexed_audit_transition_starts_stand_at_the_change(tmp_path):
    from engine.alloc import Allocator
    from engine.store import Store
    pr = running_choice(work=3)
    before = copy.deepcopy(pr["programs"][0]["current"])
    standard = loop.allocation_fields(before)
    thorough = {**standard, "audit_level": "thorough"}
    actions = [{
        "kind": "steer", "id": f"action-{i}", "key": "example", "at": NOW + i,
        "attempted": True, "after": copy.deepcopy(after), "wait": None}
        for i, after in enumerate((standard, thorough, thorough))]
    # Recovery now reads the engine store: one steer actuation per action, each joined
    # to the directive whose after-allocation its replay carries.
    with Store.open() as store:
        writer = Allocator(store)
        for i, after in enumerate((standard, thorough, thorough)):
            directive = f"directive-{i}"
            with store.write("alloc") as tx:
                tx.execute(
                    "INSERT INTO alloc_directives (directive_id,payload_sha256,look_id,program,verb,"
                    "disposition,has_lines,lines,has_audit_level,audit_level,why,created_at,created_by) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (directive, "a" * 64, f"look-{i}", "[ap:EXAMPL]", "run", "superseded",
                     1, int(after["lines"]), 1, after["audit_level"], "fixture", NOW + i, "fixture"))
            writer.record_actuation(
                actuation_id=f"action-{i}", look_id=f"look-{i}", slot=i, kind="steer",
                subject="example", mode="live", submission_state="failed",
                application_state="policy_committed", line_changed=0,
                seat_changed=1 if i == 1 else 0, now=NOW + i)
            with store.write("alloc") as tx:
                tx.execute("UPDATE alloc_actuations SET directive_id=? WHERE actuation_id=?",
                           (directive, f"action-{i}"))
        history = loop.attempted_actions(tmp_path, allocator=writer)
    state = loop.initial_state()
    state["programs"] = {"example": copy.deepcopy(before)}
    expected = copy.deepcopy(state)
    loop.reconcile_actions(expected, actions)
    loop.reconcile_actions(state, history)
    assert state == expected
    assert state["programs"]["example"]["since"] == NOW + 1
    assert state["programs"]["example"]["last_steer_at"] == NOW + 2
