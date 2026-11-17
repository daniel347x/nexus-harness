"""A2: one adapter, raw flights, reader alignment and recorded exposure.

All looks are isolated copies. The real geometry is a committed frozen problem,
not the usage ledger or live state. Demand constants below are fixture inputs;
runtime demand numbers belong solely to the compiler's resolved block.
"""
import copy
import importlib
import json
from pathlib import Path

import pytest

import oc_allocator_demand as demand
import oc_allocator_loop as loop
import oc_allocator_plan as plan
from test_oc_allocator_loop import fixture, isolated, seeded


DATA = Path(__file__).parent / "fixtures/allocator/demand/a2"
KEY = "[ap:EXAMPLE]"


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
                 prices={f"{seat}|{ladder}": {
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
    assert loop.digest(pr) == "87298ffdedf77e2ab959ddbfc489d03e8660a420713e0af7254ba474286945fc"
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
    assert pr["programs"][0]["prices"]["gpt-6.1-sol@xhigh|implementers"][
        "claude:personal/weekly"]["mean"] == pytest.approx(10 / 24)
    f["prices"]["programs"][KEY]["prices"]["gpt-6.1-sol@xhigh|implementers"][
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
    raw_cell = cells["prices"]["audit@high|audit"]["claude:personal/weekly"]
    raw_cell["p90"] = None
    pr = build(f, state)
    p = pr["programs"][0]
    assert p["demand"]["ladder_duty"]["audit"] == 1
    assert p["options"][1]["eta"]["audit"] == .01
    assert p["prices"]["audit@high|audit"]["claude:personal/weekly"]["p90"] is None
    cells["overhead_seat_hours_per_hour"]["audit"] = .2
    p = build(f, state)["programs"][0]
    assert p["options"] == cells["options"] or p["options"][0]["eta"] == cells["options"][0]["eta"]
    assert p["prices"]["audit@high|audit"] == cells["prices"]["audit@high|audit"]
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
    cell = pr["programs"][0]["prices"]["gpt-6.1-sol@xhigh|implementers"][
        "claude:personal/weekly"]
    assert cell["mean"] == pytest.approx(10 / 24)
    f["windows"][0]["opens_at_first_use"] = True
    assert build(f, state)["programs"][0]["prices"]["gpt-6.1-sol@xhigh|implementers"][
        "claude:personal/weekly"]["mean"] == 10


def test_f1_real_1200_no_hard_cap_sum_rises():
    from allocator_windows import has_paced_line
    raw = json.loads((DATA / "frozen-1200.problem.json").read_text())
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
        p["prices"]["new-seat@high|audit"] = {
            w["id"]: {"mean": 17, "p90": 23, "label": "prior"} for w in f["windows"]}
    demand.adapt(expected, figures, now=f["now"], first_period_hours=6, windows=f["windows"])
    demand.reapply_recorded(recorded, variant, now=f["now"], first_period_hours=6,
                            windows=f["windows"])
    assert loop.canonical(variant) == loop.canonical(expected)
    assert variant["demand"]["ladder_duty"]["audit"] == (1 if tripped else .5)
    assert loop.canonical(recorded) == original
