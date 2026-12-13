"""A2: one adapter, raw flights, reader alignment and recorded exposure.

All looks are isolated copies. The real geometry is a committed frozen problem,
not the usage ledger or live state. Demand constants below are fixture inputs;
runtime demand numbers belong solely to the compiler's resolved block.
"""
import copy
import gzip
import importlib
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import subprocess
import tarfile
import types

import pytest

import oc_allocator_demand as demand
import oc_allocator_loop as loop
import oc_allocator_plan as plan
from test_oc_allocator_loop import fixture, isolated, seeded, typed_prices


DATA = Path(__file__).parent / "fixtures/allocator/demand/a2"
KEY = "[ap:EXAMPL]"
# Captured before the loop's autouse fixture replaces loop.subprocess.Popen with its
# fake launcher: this one read of a pinned Git tree is fixture input, not allocator actuation.
_REAL_POPEN = subprocess.Popen


def block():
    return json.loads((DATA / "figures.json").read_text())


def report(*, tripped=False, d=1 / 24, burst=1 / 6, conductor=.3):
    return {"duty": d, "duty_label": "stated", "burst": burst, "burst_label": "stated",
            "conductor": conductor, "conductor_label": "prior",
            "guard": {"tripped": tripped, "last_6h_line_hours": 3 if tripped else 1,
                      "threshold_line_hours": 2.25},
            "evidence": {"exposure_line_hours": 6, "evidence_days": .25, "windows": 1},
            "measures": {"H": 1}}


def quiet(f):
    """One running primary, one audit part and an always-on Conductor."""
    f["programs"]["horizon_hours"] = 6
    p = f["programs"]["programs"][0]
    p.update(demand=block(), share=1, start=None)
    primary = copy.deepcopy(p["ladders"]["implementers"]["seats"][0])
    primary["routes"] = [{"agent": primary["agent"], "pool": "claude"}]
    p["ladders"]["implementers"]["seats"] = [primary]
    for name, role, seat in (("audit", "auditor", "audit@high"),
                             ("conductor", "conductor", "conductor@high")):
        p["ladders"][name] = {"roles": [role], "strict": False, "exposure": 1,
                              "seats": [{**copy.deepcopy(primary), "seat": seat}]}
    dated = copy.deepcopy(f["windows"][0])
    dated.update(id="claude:personal/weekly", account="claude:personal", pool="claude",
                 used=0, limit=10000, resets_at=f["now"] + 24 * 3600, pace={})
    short = {**copy.deepcopy(dated), "id": "claude:personal/5h", "kind": "rolling_5h",
             "seconds": 18000, "resets_at": None, "rolling": True}
    f["windows"] = [dated, short]
    cells = f["prices"]["programs"][KEY]
    cells.update(backlog_line_hours=None, overhead_seat_hours_per_hour={"conductor": 1},
                 options=[{"audit_level": "standard", "q": 1, "accepted_per_line_hour": 1,
                           "label": "prior", "eta": {"implementers": 1, "audit": .05}}],
                 prices={(seat, ladder): {
                     w["id"]: {"mean": rate, "p90": rate, "label": "measured"}
                     for w in f["windows"]} for seat, ladder, rate in (
                         (primary["seat"], "implementers", 10),
                         ("audit@high", "audit", 50),
                         ("conductor@high", "conductor", 2))})
    for name in ("committed_p90", "in_flight_p90"):
        f["prices"].pop(name, None)
    f["prices"]["demand"] = {KEY: report()}
    state = seeded(f, running=True)
    state["programs"][KEY].update(
        observed_lines=1, seats={"implementers": [{**loop.clean_seat(primary), "lines": 1}],
                                 "audit": {"agent": primary["agent"], "seat": "audit@high"},
                                 "conductor": {"agent": primary["agent"], "seat": "conductor@high"}},
        logins={"claude": "personal"})
    return f, state


def build(f, state):
    return loop.build_problem(f["windows"], f["programs"], f["prices"], state, f["now"])


def test_f2_every_paced_part_has_one_look_plus_one_leg(fixture):
    f, state = quiet(fixture)
    pr = build(f, state)
    p = pr["programs"][0]
    assert p["demand"]["effective_burst"] == .375
    parts = loop.cost_profile(p, p["current"], pr["windows"], 6)
    assert p["options"][0]["eta"]["audit"] == pytest.approx(.01)
    assert [high for _, high in parts["claude:personal/weekly"]] == pytest.approx(
        [2.25 * 10, 2.25 * .05 * 50, 2.25 * 2])
    assert p["options"][0]["eta"]["implementers"] == 1


def test_f3_unpaced_support_still_draws_fifteen(fixture):
    f, state = quiet(fixture)
    pr = build(f, state)
    p = pr["programs"][0]
    parts = loop.cost_profile(p, p["current"], pr["windows"], 6)
    assert p["options"][0]["eta"]["audit"] == pytest.approx(.01)
    assert parts["claude:personal/5h"][1] == pytest.approx((15, 15))
    assert parts["claude:personal/5h"][0] == pytest.approx((60, 60))
    assert parts["claude:personal/5h"][2] == pytest.approx((12, 12))


def test_f4_no_section_keeps_clean_base_bytes_and_input_hash(fixture):
    # Captured before any source edit at 61293a27399a5e6949c2fff79b19b6574c0e3c57.
    state = loop.initial_state()
    state["programs"][KEY] = {"state": "queued", "lines": 0, "seats": {},
                               "audit_level": "standard", "since": fixture["now"] - 86400}
    pr = build(fixture, state)
    # Recaptured for the one typed-key codec and the fixture's own [ap:EXAMPL] key:
    # the figures are unchanged, only the typed price-key serialization differs from
    # the pre-codec packed text and the saved state now applies to this program.
    assert loop.digest(pr) == "64e177d05f42ec135662a3f1962cfd487922a3afe0adbd99e8679575bba562bb"
    assert loop.greedy_fill(pr)["inputs_sha256"] == loop.digest(pr)
    assert "demand" not in pr["programs"][0]


def test_f6_builds_and_preview_do_not_compound_or_mutate_inputs(fixture, monkeypatch):
    f, state = quiet(fixture)
    original = loop.canonical([f, state])
    calls = []
    actual = demand.adapt
    def track(p, *args, **kwargs):
        calls.append(p["key"])
        actual(p, *args, **kwargs)
    monkeypatch.setattr(demand, "adapt", track)
    first, second = build(f, state), build(f, state)
    assert loop.canonical(first) == loop.canonical(second)
    assert loop.canonical([f, state]) == original
    assert calls == [KEY, KEY]
    preview = copy.deepcopy(f)
    preview["prices"]["programs"][KEY]["options"] = []
    third = build(preview, state)
    for field in ("duty", "burst", "effective_burst", "conductor"):
        assert third["programs"][0]["demand"][field] == first["programs"][0]["demand"][field]
    assert first["programs"][0]["demand"]["ladder_duty"] == pytest.approx({"audit": .2})
    assert loop.canonical([f, state]) == original


def test_f7_commitments_follow_adapted_standing_costs(fixture):
    f, state = quiet(fixture)
    pr = build(f, state)
    p = pr["programs"][0]
    for w in pr["windows"]:
        parts = loop.cost_profile(p, p["current"], [w], 6, trusted=True)[w["id"]]
        expected = loop.combined_p90(parts, .5)
        assert p["committed_p90"][w["id"]] == pytest.approx(expected)
        assert w["committed_p90"] == pytest.approx(expected)
        assert plan._external_commitments(pr, w) == pytest.approx(0)
    assert p["committed_p90"]["claude:personal/weekly"] < 50


def test_f8_flights_use_raw_cells_and_existing_exclusions(fixture):
    f, state = quiet(fixture)
    session = {"sid": "busy primary", "program": KEY, "pool": "claude:personal",
               "seat_role": "implementer", "agent": "sol61-xhigh",
               "model": {"id": "gpt-6.1-sol", "variant": "xhigh"}}
    f["prices"].update(running={"sessions": [session]}, remaining_hours=2)
    pr = build(f, state)
    assert [w["in_flight_p90"] for w in pr["windows"]] == pytest.approx([20, 20])
    assert pr["programs"][0]["prices"][("gpt-6.1-sol@xhigh", "implementers")][
        "claude:personal/weekly"]["mean"] == pytest.approx(10 / 24)
    f["prices"]["programs"][KEY]["prices"][("gpt-6.1-sol@xhigh", "implementers")][
        "claude:personal/weekly"]["label"] = "unmeasured"
    assert next(w for w in build(f, state)["windows"] if w["kind"] == "weekly")[
        "in_flight_p90"] == 0


def test_f11_tripped_guard_applies_flat_out_but_keeps_display(fixture):
    f, state = quiet(fixture)
    f["prices"]["demand"][KEY] = report(tripped=True)
    pr = build(f, state)
    p = pr["programs"][0]
    assert p["demand"]["duty"] == 1 / 24
    assert p["demand"]["burst"] == 1 / 6
    assert p["demand"]["effective_burst"] == demand.applied_duty(p) == 1
    assert p["demand"]["conductor"] == p["overhead_seat_hours_per_hour"]["conductor"] == .3
    assert p["options"][0]["accepted_per_line_hour"] == 1
    assert p["options"][0]["eta"]["audit"] == .05
    assert p["demand"]["ladder_duty"] == {"audit": 1}
    assert "measures" not in p["demand"]


def test_f13_dans_hold_and_ceiling_beat_lines_possible(fixture):
    f, state = quiet(fixture)
    p = f["programs"]["programs"][0]
    p.update(hold_lines=2, max_lines=3)
    p["demand"]["lines_possible"] = 1
    pr = build(f, state)
    loop.apply_rules(pr, state)
    assert pr["programs"][0]["max_lines"] == pr["programs"][0]["rule"]["lines"] == 2
    p["max_lines"] = 1
    state["programs"][KEY]["observed_lines"] = 3
    assert build(f, state)["programs"][0]["max_lines"] == 1
    p["max_lines"], p["hold_lines"] = 3, None
    assert build(f, state)["programs"][0]["max_lines"] == 3


@pytest.mark.parametrize("tripped", [False, True])
def test_f21_backlog_is_not_fed(fixture, tripped):
    f, state = quiet(fixture)
    f["programs"]["programs"][0]["demand"]["work_left"] = {"pieces": 14}
    f["prices"]["demand"][KEY] = report(tripped=tripped)
    assert build(f, state)["programs"][0]["backlog_line_hours"] is None
    # Even a fixture's existing finite input is not overwritten by row 2.
    f["prices"]["programs"][KEY]["backlog_line_hours"] = 12
    assert build(f, state)["programs"][0]["backlog_line_hours"] == 12


def test_support_floor_one_factor_nulls_and_mixed_channels(fixture):
    f, state = quiet(fixture)
    cells = f["prices"]["programs"][KEY]
    cells["options"].append({**copy.deepcopy(cells["options"][0]), "audit_level": "thorough",
                             "eta": {"audit": .01}})
    raw_cell = cells["prices"][("audit@high", "audit")]["claude:personal/weekly"]
    raw_cell["p90"] = None
    pr = build(f, state)
    p = pr["programs"][0]
    assert p["demand"]["ladder_duty"]["audit"] == 1
    assert p["options"][1]["eta"]["audit"] == .01
    assert p["prices"][("audit@high", "audit")]["claude:personal/weekly"]["p90"] is None
    cells["overhead_seat_hours_per_hour"]["audit"] = .2
    p = build(f, state)["programs"][0]
    assert p["options"] == cells["options"] or p["options"][0]["eta"] == cells["options"][0]["eta"]
    assert p["prices"][("audit@high", "audit")] == cells["prices"][("audit@high", "audit")]
    assert any("both" in note and "audit" in note for note in p["demand"]["notes"])


def test_missing_report_uses_compiled_prior_without_a_wait(fixture):
    f, state = quiet(fixture)
    f["prices"].pop("demand")
    p = build(f, state)["programs"][0]
    assert p["demand"]["duty"] == p["demand"]["prior"]["d"]
    assert p["demand"]["conductor"] == .3
    assert p["demand"]["guard"]["tripped"] is False
    assert any("No demand report" in note for note in p["notes"])
    assert p["wait"] is None


def test_paced_predicate_includes_scoped_dated_not_first_use(fixture):
    f, state = quiet(fixture)
    f["windows"][0].update(scope="model", model="gpt-6.1-sol")
    pr = build(f, state)
    cell = pr["programs"][0]["prices"][("gpt-6.1-sol@xhigh", "implementers")][
        "claude:personal/weekly"]
    assert cell["mean"] == pytest.approx(10 / 24)
    f["windows"][0]["opens_at_first_use"] = True
    assert build(f, state)["programs"][0]["prices"][("gpt-6.1-sol@xhigh", "implementers")][
        "claude:personal/weekly"]["mean"] == 10


def test_f1_real_1200_no_hard_cap_sum_rises():
    from allocator_windows import has_paced_line
    raw = typed_prices(json.loads((DATA / "frozen-1200.problem.json").read_text()))
    adapted = copy.deepcopy(raw)
    hours = (raw["periods"][0]["end"] - raw["now"]) / 3600
    for p in adapted["programs"]:
        if p["state"] == "running":
            p["demand"] = block()
            demand.adapt(p, report(), now=raw["now"], first_period_hours=hours,
                         windows=raw["windows"])
            assert p["demand"]["duty"] == 1 / 24
    totals = []
    for problem in (raw, adapted):
        # A0 §5.3, steps 3–5, using the loop's own native parts and correlations.
        costs = {p["key"]: loop.cost_profile(p, p["current"], problem["windows"], hours,
                                             trusted=True)
                 for p in problem["programs"] if p["state"] == "running"}
        sums = {}
        for w in problem["windows"]:
            if not has_paced_line(w):
                continue
            groups = [parts[w["id"]] for parts in costs.values() if w["id"] in parts]
            pairs = [(sum(mu for mu, _ in group), loop.combined_p90(group, .5)) for group in groups]
            sums[w["id"]] = (w["used"] + w.get("in_flight_p90", 0) +
                              loop.combined_p90(pairs, .25) + loop.reserve(w, raw["now"]))
        totals.append(sums)
    assert all(totals[1][wid] <= high + 1e-9 for wid, high in totals[0].items())
    personal = "claude:personal/weekly"
    assert totals[1][personal] <= totals[0][personal]
    assert any(totals[1][wid] < totals[0][wid] - 1e-9 for wid in totals[0])
    # The reserve remains on the same recorded new-work login.
    assert [loop.reserve(w, raw["now"]) for w in raw["windows"]] == [
        loop.reserve(w, raw["now"]) for w in adapted["windows"]]


def test_f5_every_kimi_conductor_still_counts(monkeypatch):
    from test_oc_allocator_caps import capped_look, SPEC
    f, state = capped_look()
    for p in f["programs"]["programs"]:
        p["demand"] = block()
        f["prices"]["programs"][p["key"]]["backlog_line_hours"] = None
        f["prices"]["demand"] = {p["key"]: report(conductor=.1)
                                  for p in f["programs"]["programs"]}
    pr = build(f, state)
    loop.apply_rules(pr, state)
    assert all(p["overhead_seat_hours_per_hour"]["conductor"] == .1 for p in pr["programs"])
    model = plan._build_model(pr, relaxed=False)
    cap = next(row for row in model.rows if row.name == "remaining seat cap|kimi|0")
    assert len(cap.terms) == 6
    assert all("conductor" in model.names[col] for col in cap.terms)
    answer = plan.solve(pr, time_limit=30)
    assert answer["schema"] == "seat-allocation/2", answer
    count = lambda: sum(row["seats"].get("conductor", {}).get("seat") == SPEC["kimi"]
                        for row in answer["programs"])
    assert count() <= 4
    for row, p in zip(answer["programs"], pr["programs"]):
        row["seats"]["conductor"] = loop.clean_seat(p["ladders"]["conductor"]["seats"][0])
    loop.enforce_seat_caps(pr, answer)
    assert count() <= 4


@pytest.mark.parametrize("tripped", [False, True])
def test_recorded_care_variant_new_audit_and_seat_equal_one_fresh_adapt(fixture, tripped):
    f, state = quiet(fixture)
    figures = report(tripped=tripped)
    f["prices"]["demand"][KEY] = figures
    recorded = build(f, state)["programs"][0]
    original = loop.canonical(recorded)
    f["programs"]["programs"][0].pop("demand")
    raw = build(f, state)["programs"][0]
    # Commitments belong to the recorded look's window join, not the six
    # fields recompiled here; both variants keep those same recorded values.
    raw["committed_p90"] = copy.deepcopy(recorded["committed_p90"])
    settings = {"care": "open", "max_lines": 2, "demand": block()}
    settings["demand"]["lines_possible"] = 1
    expected, variant = copy.deepcopy(raw), copy.deepcopy(recorded)
    for p in (expected, variant):
        p.update(copy.deepcopy(settings))
        p["options"].append({"audit_level": "thorough", "q": 1,
                              "accepted_per_line_hour": .9, "eta": {"audit": .02}})
        p["prices"][("new-seat@high", "audit")] = {
            w["id"]: {"mean": 17, "p90": 23, "label": "prior"} for w in f["windows"]}
    demand.adapt(expected, figures, now=f["now"], first_period_hours=6, windows=f["windows"])
    demand.reapply_recorded(recorded, variant, now=f["now"], first_period_hours=6,
                            windows=f["windows"])
    assert loop.canonical(variant) == loop.canonical(expected)
    assert variant["demand"]["ladder_duty"]["audit"] == (1 if tripped else .5)
    assert loop.canonical(recorded) == original


@pytest.mark.parametrize("tripped", [False, True])
def test_f12_payback_uses_busy_rate_and_trip_equals_today(fixture, tripped):
    f = fixture
    f["windows"][0].update(used=0, pace={})
    f["programs"]["programs"][0]["demand"] = block()
    f["prices"]["programs"][KEY]["backlog_line_hours"] = None
    f["prices"]["demand"] = {KEY: report(tripped=tripped)}
    state = seeded(f, running=True)
    state["programs"][KEY].update(
        seats={"implementers": [{"agent": "glm53sub-max", "seat": "glm-5.3@max", "lines": 1}]},
        logins={"zai": "main"})
    pr = build(f, state)
    loop.apply_rules(pr, state)
    p = pr["programs"][0]
    row = loop.row_template(p)
    row.update(state="running", lines=1, audit_level="standard",
               seats={"implementers": [{"agent": "sol61-xhigh",
                                         "seat": "gpt-6.1-sol@xhigh", "lines": 1}]})
    assert loop.seat_value(row, p, 6) == pytest.approx(6)
    if not tripped:
        scaled_gain = (6 * .2 * p["options"][0]["accepted_per_line_hour"])
        assert scaled_gain <= pr["language"]["defaults"]["kappa_line_hours"]
    chosen = loop.keep_stable(row, p, pr["language"]["defaults"], f["now"], windows=pr["windows"])
    assert chosen["seats"]["implementers"][0]["seat"] == "gpt-6.1-sol@xhigh"
    p["options"] = []
    assert loop.seat_value(row, p, 6) == 6  # The unfound-option default stays one.


@pytest.mark.parametrize("kind", ["solver", "fallback", "preview"])
@pytest.mark.parametrize("adapted,tripped", [(False, False), (True, False), (True, True)])
def test_f19_primary_hours_only_in_all_three_branches(fixture, kind, adapted, tripped):
    f, state = quiet(fixture)
    if not adapted:
        f["programs"]["programs"][0].pop("demand")
    f["prices"]["demand"][KEY] = report(tripped=tripped)
    pr = build(f, state)
    p = pr["programs"][0]
    d = 1 / 24 if adapted and not tripped else 1
    row = {**copy.deepcopy(p["current"]), "key": KEY, "state": "running",
           "preview_only": False}
    allocation = {"programs": [row]}
    fresh = {KEY: {"claude": "personal"}}
    if kind == "solver":
        p["role_overrides"] = {"quick worker": {"ladder": "implementers"},
                                "auditor": {"ladder": "audit"}}
        allocation["solver"] = {"forecasts": {KEY: [{"seat_hours": {
            "implementers": {("seat", "claude:personal"): 3},
            "role:quick worker": {("seat", "claude:personal"): 3},
            "audit": {("seat", "claude:personal"): 3},
            "role:auditor": {("seat", "claude:personal"): 2},
            "conductor": {("seat", "claude:personal"): 4}}}]}}
        expected = 6 * d + 9
    else:
        expected = 6 * d + 6 * p["options"][0]["eta"]["audit"] + \
            6 * p["overhead_seat_hours_per_hour"]["conductor"]
    pool = "claude"
    if kind == "preview":
        pool = "chatgpt"
        p["preview_only"] = row["preview_only"] = True
        pr["chatgpt_fleet"] = {"account": "chatgpt:personal"}
        dated = pr["windows"][0]
        for label in ("personal", "work"):
            w = {**copy.deepcopy(dated), "id": f"chatgpt:{label}/weekly",
                 "account": f"chatgpt:{label}", "pool": "chatgpt"}
            pr["windows"].append(w)
            for cells in p["prices"].values():
                cells[w["id"]] = copy.deepcopy(cells[dated["id"]])
        for ladder in p["ladders"].values():
            for seat in ladder["seats"]:
                for route in seat["routes"]:
                    route["pool"] = "chatgpt"
    work, choices = loop.planned_login_work(pr, allocation, fresh)
    assert work[pool]["personal"] == pytest.approx(expected)
    assert choices[pool] == "personal"
    if not adapted:
        # Exact old arithmetic, not an added informational field or a different type.
        assert loop.canonical(work[pool]) == loop.canonical({"personal": expected})


def proposed_look(monkeypatch, *, final_state="running", lines=2):
    """Keep the real look/state path while controlling only its decider result."""
    def decide(problem, last, **kwargs):
        p = problem["programs"][0]
        row = loop.row_template(p)
        row.update(copy.deepcopy(p["current"]))
        row.update(key=p["key"], state=final_state, lines=lines,
                   why="The fixture keeps this program running on its preferred seat")
        if final_state in {"paused", "waiting"}:
            row["wait"] = {"reason": "patience", "until": problem["now"] + 900, "for": "room"}
        return {"schema": "seat-allocation/2", "programs": [row], "notes": [],
                "needs_you": [], "waiting": [], "pools": [], "decider": "greedy"}
    monkeypatch.setattr(loop, "decide", decide)


def test_f6_both_perform_look_builds_apply_same_figures_once(fixture, tmp_path, monkeypatch):
    f, state = quiet(fixture)
    before = loop.canonical([f, state])
    actual, calls = demand.adapt, []
    def track(p, *args, **kwargs):
        actual(p, *args, **kwargs)
        calls.append({name: copy.deepcopy(p["demand"][name]) for name in (
            "duty", "burst", "effective_burst", "conductor", "ladder_duty")})
    monkeypatch.setattr(demand, "adapt", track)
    proposed_look(monkeypatch)
    loop.perform_look(f["windows"], f["programs"], f["prices"], f["running"],
                      state, tmp_path, f["now"])
    assert len(calls) == 2
    assert loop.canonical(calls[0]) == loop.canonical(calls[1])
    assert loop.canonical([f, state]) == before


def test_f20_unreadable_section_adds_only_one_attention_line(fixture, tmp_path, monkeypatch):
    f, state = quiet(fixture)
    p = f["programs"]["programs"][0]
    p.pop("demand")
    p["demand_error"] = "stage_configuration: unknown cadence"
    p["notes"] = ["Its demand section is unreadable; planned as today"]
    proposed_look(monkeypatch)
    record, saved, _ = loop.perform_look(f["windows"], f["programs"], f["prices"],
                                        f["running"], state, tmp_path, f["now"])
    assert "demand" not in record["problem"]["programs"][0]
    assert record["allocation"]["programs"][0]["state"] == "running"
    attention = [line for line in record["allocation"]["needs_you"] if "demand section" in line]
    assert len(attention) == 1
    assert "unknown cadence" in attention[0]
    assert any("planned as today" in note for note in record["allocation"]["notes"])
    assert "demand_exposure" not in saved["programs"][KEY]


@pytest.mark.parametrize("state_name,live,expected", [
    ("running", True, 2), ("starting", True, 2), ("running", False, 0),
    ("waiting", True, 0), ("paused", True, 0), ("held", True, 0)])
def test_f22_exposure_uses_final_state_and_any_observed_role(
        fixture, tmp_path, monkeypatch, state_name, live, expected):
    f, state = quiet(fixture)
    # A Conductor alone is sufficient, even though observed implementer lines is zero.
    f["running"]["sessions"] = ([{"sid": "live Conductor", "program": KEY, "role": "conductor"}]
                                if live else [])
    state["programs"][KEY]["demand_exposure"] = [[f["now"] - 14 * 86400 - 1, 2],
                                                [f["now"] - 900, 2]]
    proposed_look(monkeypatch, final_state=state_name)
    before = loop.canonical(state)
    _, saved, _ = loop.perform_look(f["windows"], f["programs"], f["prices"], f["running"],
                                    state, tmp_path, f["now"])
    assert saved["programs"][KEY]["demand_exposure"] == [[f["now"] - 900, 2], [f["now"], expected]]
    assert loop.canonical(state) == before


def test_f22_repeated_entries_zero_entries_and_declined_start(fixture, tmp_path, monkeypatch):
    f, state = quiet(fixture)
    f["running"]["sessions"] = [{"sid": "live Conductor", "program": KEY, "role": "conductor"}]
    proposed_look(monkeypatch, lines=1)
    times = []
    for i in range(24):
        times.append(f["now"])
        _, state, _ = loop.perform_look(f["windows"], f["programs"], f["prices"], f["running"],
                                       state, tmp_path, f["now"])
        f["now"] += 900
    assert state["programs"][KEY]["demand_exposure"] == [[at, 1] for at in times]
    proposed_look(monkeypatch, final_state="starting")
    f["programs"]["programs"][0]["start"] = ["launch", KEY]
    def refused(record, path, action, **kwargs):
        action["result"] = {"exit_code": 1, "stderr": "The fixture declines this start"}
        record["actions"].append(action)
    monkeypatch.setattr(loop, "record_action", refused)
    _, state, _ = loop.perform_look(f["windows"], f["programs"], f["prices"], f["running"],
                                   state, tmp_path, f["now"])
    assert state["programs"][KEY]["demand_exposure"][-1] == [f["now"], 0]


def test_queue_rekey_moves_demand_and_cockpit_gets_resolved_block(fixture, tmp_path, monkeypatch):
    import oc_allocator_cockpit as cockpit
    f, state = quiet(fixture)
    p = f["programs"]["programs"][0]
    p["program"] = None
    new_key = "queue:" + loop.digest({"words": p["words"], "start": p.get("start")})
    state["programs"][new_key] = state["programs"].pop(KEY)
    state["programs"][new_key]["started_root"] = "[ap:STARTED]"
    f["running"]["sessions"] = [{"sid": "live Conductor", "program": "[ap:STARTED]", "role": "conductor"}]
    f["prices"]["demand"][KEY] = report(conductor=.4)
    proposed_look(monkeypatch)
    captured = []
    monkeypatch.setattr(cockpit, "render", lambda allocation, state, programs:
                         captured.append(copy.deepcopy(programs)) or "The fixture cockpit\n")
    record, saved, _ = loop.perform_look(f["windows"], f["programs"], f["prices"], f["running"],
                                        state, tmp_path, f["now"])
    resolved = record["problem"]["programs"][0]["demand"]
    assert resolved["conductor"] == .4
    assert captured[0]["programs"][0]["demand"] == resolved
    assert "duty" not in record["programs"]["programs"][0]["demand"]
    assert saved["programs"][new_key]["demand_exposure"] == [[f["now"], 2]]


def stub_telemetry(monkeypatch, tmp_path):
    import allocator_telemetry as telemetry
    path = tmp_path / "fixture-ledger.sqlite"
    sqlite3.connect(path).close()
    monkeypatch.setenv("OC_USAGE_DB", str(path))
    seen = []
    def empty(db, *args, **kwargs):
        seen.append(db)
        assert db.in_transaction
        return {}
    for name in ("quota_fits", "seat_rates", "seat_speed", "program_multipliers", "daily_reserve"):
        monkeypatch.setattr(telemetry, name, empty)
    monkeypatch.setattr(telemetry, "_pool_fits", lambda report: {})
    monkeypatch.setattr(telemetry, "_rows", lambda db, *args: [])
    monkeypatch.setattr(telemetry, "_priced", lambda *args: [])
    def prepare(db, *args, **kwargs):
        empty(db)
        return {"long": {}, "reserve": {}, "priced_cells": []}
    monkeypatch.setattr(telemetry, "prepare_snapshot", prepare)
    return telemetry, seen


def test_telemetry_demand_uses_existing_read_only_snapshot(fixture, tmp_path, monkeypatch):
    f, state = quiet(fixture)
    telemetry, seen = stub_telemetry(monkeypatch, tmp_path)
    p = f["programs"]["programs"][0]
    p["ladders"]["conductor"]["roles"] = ["Conductor", "verdict_author"]
    exposure = {KEY: [[f["now"] - 900, 1]]}
    def reader(db, since, until, *, programs, exposure, prepared):
        assert db is seen[0]
        assert since == until - 14 * 86400
        assert programs == {KEY: {"root": KEY, "primary_roles": ["implementer", "quick worker"],
                                  "conductor_roles": ["Conductor", "verdict_author"],
                                  "prior": block()["prior"], "constants": block()["constants"]}}
        assert exposure == {KEY: [[f["now"] - 900, 1]]}
        assert prepared == {}
        return {KEY: report()}
    monkeypatch.setattr(telemetry, "program_demand", reader, raising=False)
    result = loop.read_telemetry(f["programs"], f["now"] - 900, f["now"], exposure=exposure)
    assert result["demand"] == {KEY: report()}
    assert all(db is seen[0] for db in seen)
    p.pop("demand")
    monkeypatch.setattr(telemetry, "program_demand", lambda *a, **k: pytest.fail("No adapted program"))
    assert "demand" not in loop.read_telemetry(f["programs"], f["now"] - 900, f["now"])
    p["demand"] = block()
    monkeypatch.delattr(telemetry, "program_demand")
    assert "demand" not in loop.read_telemetry(f["programs"], f["now"] - 900, f["now"])


def test_read_live_passes_started_root_and_exposure_without_mutation(
        fixture, tmp_path, monkeypatch):
    import oc_allocator_price as evaluator
    f, state = quiet(fixture)
    p = f["programs"]["programs"][0]
    p["program"] = None
    state["programs"][KEY].update(started_root="[ap:STARTED]", demand_exposure=[[f["now"] - 900, 1]])
    original = loop.canonical(state)
    for name in ("programs", "windows", "running"):
        (tmp_path / f"{name}.json").write_text(json.dumps(f[name]))
    args = types.SimpleNamespace(now=f["now"], statements=None, prices=None, usage=None,
                                 **{name: str(tmp_path / f"{name}.json") for name in
                                    ("programs", "windows", "running")})
    def telemetry(programs, since, now, *, exposure):
        assert programs["programs"][0]["program"] == "[ap:STARTED]"
        assert exposure == {KEY: [[f["now"] - 900, 1]]}
        return copy.deepcopy(f["prices"])
    monkeypatch.setattr(loop, "read_telemetry", telemetry)
    monkeypatch.setattr(evaluator, "option_ratios", lambda *a: {
        name: copy.deepcopy(f["prices"]["programs"][KEY][name]) for name in ("options", "prices", "speed")})
    _, programs, prices, _, _, _ = loop.read_live(args, state)
    assert programs["programs"][0]["program"] is None
    assert prices["demand"][KEY] == report()
    assert loop.canonical(state) == original


def real_example_inputs(*, reset_hours=12, in_flight=False, queued=False, full_time=False):
    """F-9/F-10 inputs for A5; no solves, ledger reads or live commands.

    Copy the latest completed look at A2's start. Keep every window, the
    original period cuts and reserve owner, then vary only the named example.
    Moving Claude resets adds those reset cuts without losing the saved cuts.
    A3's resolved daily prior wins once its compiler lands; the hand-written
    A0-format prior lets this constructor build before that parallel leg.
    """
    import oc_allocator
    import oc_allocator_compile as compiler
    import oc_allocator_price as evaluator
    with gzip.open(DATA / "latest-real-look.json.gz", "rt") as source:
        saved = json.load(source)
    original, now = saved["problem"], saved["problem"]["now"]
    statements = copy.deepcopy(saved["statements"])
    key = "[ap:DANEXAMPLE]"
    count = 5 if full_time else 1
    section = {"shape": "full", "cadence": "flat_out" if full_time else "daily",
               "lines": {"possible_now": count}}
    statements["queue"]["entries"] = [{"program": key, "words": "Dan's example",
                                        "class": "ordinary", "care": "flexible",
                                        "start": ["launch", key, "--seeded", "--authority", "routine"]}]
    statements["programs"] = {key: {"title": "Dan's example", "company_facing": False,
                                   "cast": [], "policy_present": True,
                                   "policy": {"care": "flexible", "max_lines": 5 if full_time else 3,
                                              **({"hold_lines": 5} if full_time else {}),
                                              "demand": section}}}
    statements["ladders"]["block"]["seat_ladders"]["implementers"] = {
        "preferred": ["opus55-max"], "acceptable": [], "last_resort": []}
    programs = compiler.compile_programs(statements, {}, str(oc_allocator.AGENTS_DIR))
    programs["seat_caps"] = copy.deepcopy(original["seat_cap_limits"])
    programs["horizon_hours"] = original["horizon_hours"]
    programs["seed"] = original["seed"]
    programs["language"]["defaults"]["period_grid_hours"] = [
        (period["end"] - now) / 3600 for period in original["periods"]
        if period["end"] < now + original["horizon_hours"] * 3600]
    p = programs["programs"][0]
    if "demand" not in p:
        p["demand"] = block()
        p["demand"].update(source="policy", cadence=section["cadence"], lines_possible=count)
        p["demand"]["prior"]["conductor"] = 1
        if full_time:
            p["demand"]["prior"].update(d=1, d90=1)
    windows = copy.deepcopy(original["windows"])
    for w in windows:
        if loop.dated(w) and w.get("scope", "account") == "account":
            w["used"] = .9 * w["limit"]
        if w["pool"] == "claude" and loop.dated(w) and w.get("scope", "account") == "account":
            w["resets_at"] = now + reset_hours * 3600
        w.pop("paced_room", None)  # The join recomputes it for the moved resets.
    context = copy.deepcopy(saved["context"])
    context.update(now=now, windows=windows)
    ratios = evaluator.option_ratios(p, context)
    reserve_account = next(w["account"] for w in windows if w.get("reserve_per_day", 0) > 0)
    login = reserve_account.split(":", 1)[1]
    running = {"sessions": [], "claude_default_for_new_work": login,
               "chatgpt_selected": "personal", "asOf": now * 1000}
    if in_flight:
        running["sessions"] = [{"sid": "Dan's example leg in flight", "program": key,
                                 "seat_role": "implementer", "agent": "opus55-max",
                                 "pool": reserve_account,
                                 "model": {"id": "claude-opus-5-5", "variant": "max"}}]
    state = loop.initial_state()
    seats = {name: loop.clean_seat(ladder["seats"][0])
             for name, ladder in p["ladders"].items() if ladder.get("seats")}
    seats["implementers"] = [{**seats["implementers"], "lines": count}]
    state["programs"][key] = {
        "state": "queued" if queued else "running", "lines": 0 if queued else count,
        "observed_lines": 0 if queued else count, "seats": {} if queued else seats,
        "role_seats": {}, "logins": {"claude": login, "chatgpt": "personal"},
        "audit_level": p["audit_levels"][0]["level"], "since": now - 86400}
    known_stand = original.get("login_stability", {}).get("claude", {})
    if known_stand.get("since") is not None:
        state["login_stands"] = {"claude": {"selected": login, "since": known_stand["since"]}}
    state["pools"] = {w["account"]: {"unfilled_looks": 0} for w in windows}
    f = {"now": now, "windows": windows, "programs": programs, "running": running,
         "prices": {"programs": {key: {**ratios, "backlog_line_hours": None}},
                    "rates": context.get("rates", {}), "context": context, "running": running,
                    "remaining_hours": oc_allocator.DEFAULT_REMAINING_HOURS},
         "source": saved["meta"], "statements": statements}
    return f, state


def real_example_problem(**settings):
    """Build A0 §8.4 through the rules and stand; A5 owns decide and its solves."""
    f, state = real_example_inputs(**settings)
    first = build(f, state)
    loop.update_credits(first, state, {}, since=f["now"])
    problem = build(f, state)
    loop.apply_rules(problem, state)
    loop.apply_login_stands(problem, state, f["running"])
    return problem, state, f


@pytest.mark.parametrize("reset_hours", [12, 48, 120])
@pytest.mark.parametrize("in_flight,queued", [(False, False), (True, False),
                                            (False, True), (True, True)])
@pytest.mark.parametrize("full_time", [False, True])
def test_f9_f10_real_geometry_constructors_smoke(reset_hours, in_flight, queued, full_time):
    problem, state, f = real_example_problem(
        reset_hours=reset_hours, in_flight=in_flight, queued=queued, full_time=full_time)
    with gzip.open(DATA / "latest-real-look.json.gz", "rt") as source:
        saved = json.load(source)
    assert len(problem["windows"]) == len(saved["problem"]["windows"])
    assert problem["periods"][0] == saved["problem"]["periods"][0]
    assert {period["end"] for period in saved["problem"]["periods"]} <= {
        period["end"] for period in problem["periods"]}
    assert {w["id"]: w.get("reserve_per_day") for w in problem["windows"]} == {
        w["id"]: w.get("reserve_per_day") for w in saved["problem"]["windows"]}
    assert all(w["used"] == .9 * w["limit"] for w in problem["windows"]
               if loop.dated(w) and w.get("scope", "account") == "account")
    p = problem["programs"][0]
    assert p["words"] == "Dan's example" and p["care"] == "flexible"
    assert p["ladders"]["implementers"]["seats"][0]["agent"] == "opus55-max"
    assert p["ladders"]["implementers"]["seats"][0]["tier"] == "preferred"
    assert p["demand"]["lines_possible"] == (5 if full_time else 1)
    assert p["demand"]["cadence"] == ("flat_out" if full_time else "daily")
    assert p["demand"]["duty"] == p["demand"]["prior"]["d"]
    assert p["demand"]["effective_burst"] >= min(
        1, p["demand"]["constants"]["burst_floor_hours"] / p["demand"]["first_period_hours"])
    assert p["backlog_line_hours"] is None
    assert any(w["in_flight_p90"] > 0 for w in problem["windows"]) is in_flight
    model = plan._build_model(problem, relaxed=False)
    assert model.rows and model.names  # Construction only; A5 runs the 600-second solves.


def test_f4_fresh_live_compile_and_both_geometries_keep_base_bytes(tmp_path, monkeypatch):
    import oc_allocator
    import oc_allocator_compile as compiler
    with gzip.open(DATA / "latest-real-look.json.gz", "rt") as source:
        saved = json.load(source)
    with gzip.open(DATA / "unadapted-baseline.json.gz", "rt") as source:
        baseline = json.load(source)
    # Use the same cast and Go pool as the saved input (19c1bacc). New routes such
    # as those added in 995bc532 are not demand-planning changes.
    # The allocator's subprocess.run stays blocked for this entire test. This
    # one read of a pinned Git tree is fixture input, not allocator actuation.
    with _REAL_POPEN(["git", "archive", "19c1bacc", "agents/agent"],
                     cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE) as git:
        try:
            archive, _ = git.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            git.kill()
            raise
        assert git.returncode == 0, "could not read the frozen agent manifests"
    with tarfile.open(fileobj=BytesIO(archive)) as manifests:
        manifests.extractall(tmp_path, filter="data")
    monkeypatch.setattr(compiler, "_ledger_settings", lambda: {"ledger:go": {"providers": ["opencode-go"]}})
    compiled = compiler.compile_programs(saved["statements"], {}, str(tmp_path / "agents/agent"))
    compiled.setdefault("seat_caps", copy.deepcopy(oc_allocator.STANDING_SEAT_CAPS))
    assert all("demand" not in p for p in compiled["programs"])
    for row in baseline["entries"].values():
        f = row["input"]
        assert loop.canonical(compiled) == loop.canonical(f["programs"])
        f["programs"] = copy.deepcopy(compiled)
        # The captured input predates the typed (seat, ladder) keys; convert its
        # packed cells so the one codec's build reads the same prices it recorded.
        f["prices"] = typed_prices(copy.deepcopy(f["prices"]))
        before = loop.canonical(f)
        p = build(f, f["state"])
        assert loop.canonical(p) == row["canonical"]
        assert loop.digest(p) == row["inputs_sha256"]
        assert loop.canonical(f) == before


def test_f22_exposure_end_to_end_with_a1_reader(fixture, tmp_path, monkeypatch):
    import allocator_telemetry as telemetry
    from usage_db_store import connect
    reader = getattr(telemetry, "program_demand", None)
    if reader is None:
        pytest.skip("A1 has not landed its program_demand reader yet")
    f, state = quiet(fixture)
    start = f["now"]
    f["running"]["sessions"] = [{"sid": "live Conductor", "program": KEY, "role": "conductor"}]
    proposed_look(monkeypatch, lines=1)
    for _ in range(24):
        _, state, _ = loop.perform_look(f["windows"], f["programs"], f["prices"], f["running"],
                                       state, tmp_path / "looks", f["now"])
        f["now"] += 900
    timeline = state["programs"][KEY]["demand_exposure"]
    assert timeline == [[start + i * 900, 1] for i in range(24)]
    path = tmp_path / "usage.sqlite"
    connect(path).close()  # The usage schema is created only in this isolated fixture.
    p = block()
    p["constants"].update(idle_split_hours=2, prior_weight_days=1)
    programs = {KEY: {"root": KEY, "primary_roles": ["implementer", "quick worker"],
                       "conductor_roles": ["conductor"], "prior": p["prior"],
                       "constants": p["constants"]}}
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        def exposure(entries):
            result = reader(db, f["now"] - 14 * 86400, f["now"],
                            programs=programs, exposure={KEY: entries})
            return result[KEY]["evidence"]["exposure_line_hours"]
        whole = exposure(timeline)
        one_missing = exposure(timeline[:10] + timeline[11:])
        two_missing = exposure(timeline[:10] + timeline[12:])
    assert whole == pytest.approx(6, abs=.25)
    assert one_missing == pytest.approx(whole, abs=1e-9)
    assert whole - two_missing == pytest.approx(.25, abs=.01)


def test_f22_compiled_root_counts_beside_a_saved_started_root(fixture, tmp_path, monkeypatch):
    f, state = quiet(fixture)
    f["programs"]["programs"][0]["program"] = "[ap:COMPILED]"
    state["programs"][KEY]["started_root"] = "[ap:STARTED]"
    f["running"]["sessions"] = [{"sid": "live Conductor", "program": "[ap:COMPILED]",
                                 "role": "conductor"}]
    proposed_look(monkeypatch)
    _, saved, _ = loop.perform_look(f["windows"], f["programs"], f["prices"],
                                    f["running"], state, tmp_path, f["now"])
    assert saved["programs"][KEY]["demand_exposure"] == [[f["now"], 2]]


@pytest.mark.parametrize("tripped", [False, True])
def test_recorded_variant_after_real_care_recompile(tripped):
    import oc_allocator
    import oc_allocator_compile as compiler
    import oc_allocator_price as evaluator
    f, state = real_example_inputs()
    key = f["programs"]["programs"][0]["key"]
    figures = report(tripped=tripped)
    f["prices"]["demand"] = {key: figures}
    pr = build(f, state)
    recorded = pr["programs"][0]
    old = loop.canonical(recorded)
    statements = copy.deepcopy(f["statements"])
    statements["programs"][key]["policy"]["care"] = "open"
    compiled = compiler.compile_programs(statements, {}, str(oc_allocator.AGENTS_DIR))["programs"][0]
    # A3 owns resolution; before it lands this hand-written compiled block is
    # exactly the same format the adapter already records.
    compiled.setdefault("demand", {name: copy.deepcopy(recorded["demand"][name]) for name in (
        "schema", "source", "shape", "cadence", "lines_possible", "work_left", "prior", "constants")})
    assert len(compiled["audit_levels"]) > len(recorded["audit_levels"])
    assert any({seat["seat"] for seat in block["seats"]} -
               {seat["seat"] for seat in recorded["ladders"][name]["seats"]}
               for name, block in compiled["ladders"].items())
    variant = copy.deepcopy(recorded)
    for name, value in compiled.items():
        if name not in {"key", "program"}:
            variant[name] = copy.deepcopy(value)
    raw = copy.deepcopy(variant)
    raw.update(copy.deepcopy(recorded["demand"]["raw_inputs"]))
    context = {**copy.deepcopy(f["prices"]["context"]), "windows": pr["windows"]}
    ratios = evaluator.option_ratios(variant, context)
    # The same overhead is added and subtracted inside option_ratios, so
    # today's new levels are independent of the recorded Conductor figure.
    assert ratios == evaluator.option_ratios(raw, context)
    for p in (variant, raw):
        for name, cells in ratios["prices"].items():
            p.setdefault("prices", {}).setdefault(name, copy.deepcopy(cells))
        levels = {option["audit_level"] for option in p["options"]}
        p["options"].extend(copy.deepcopy(option) for option in ratios["options"]
                             if option["audit_level"] not in levels)
        for seat, speed in ratios["speed"].items():
            p.setdefault("speed", {}).setdefault(seat, copy.deepcopy(speed))
    hours = (pr["periods"][0]["end"] - pr["now"]) / 3600
    demand.adapt(raw, figures, now=pr["now"], first_period_hours=hours, windows=pr["windows"])
    demand.reapply_recorded(recorded, variant, now=pr["now"],
                            first_period_hours=hours, windows=pr["windows"])
    assert loop.canonical(variant) == loop.canonical(raw)
    assert loop.canonical(recorded) == old


def test_recorded_mixed_channel_keeps_exactly_one_note(fixture):
    f, state = quiet(fixture)
    f["prices"]["programs"][KEY]["overhead_seat_hours_per_hour"]["audit"] = .2
    recorded = build(f, state)["programs"][0]
    raw, variant = copy.deepcopy(recorded), copy.deepcopy(recorded)
    raw.update(copy.deepcopy(recorded["demand"]["raw_inputs"]))
    for p in (raw, variant):
        p["demand"], p["notes"] = block(), []
    demand.adapt(raw, report(), now=f["now"], first_period_hours=6, windows=f["windows"])
    demand.reapply_recorded(recorded, variant, now=f["now"],
                            first_period_hours=6, windows=f["windows"])
    assert loop.canonical(variant) == loop.canonical(raw)
    assert len([note for note in variant["demand"]["notes"] if "both" in note]) == 1
