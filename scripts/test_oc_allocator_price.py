"""Price tags, common draws, native limits and the timing acceptance."""
import copy
import hashlib
import json
from pathlib import Path
import time

import pytest

import oc_allocator_compile as compiler
import oc_allocator_price as price


def selected(seat, pool, **extra):
    return {"seat": seat, "agent": seat, "rating": 1, "routes": [{"agent": seat, "pool": pool}], **extra}


@pytest.fixture
def context():
    path = Path(__file__).parent / "fixtures/allocator/price/context.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def plan(context):
    return {"program": "[ap:P]", "lines": 2, "audit_level": "thorough", "final_audit": False,
            "seats": {name: ladder["seats"][0] for name, ladder in context["program"]["ladders"].items()}}


def test_figures_labelled_weakest_wins_and_bytes_repeat(plan, context):
    before = copy.deepcopy((plan, context))
    first = price.price(plan, context)
    assert first == price.price(plan, context)
    assert before == (plan, context)
    figures = first["figures"]
    for key, value in figures.items():
        if key == "work":
            assert all(row["label"] in price.LABEL_ORDER for row in value.values())
        else:
            assert value["label"] in price.LABEL_ORDER
    assert figures["defects_left"]["label"] == "prior"
    assert figures["accepted_line_hours_per_day"]["label"] == "prior"
    expected = json.loads((Path(__file__).parent / "fixtures/allocator/price/byte-baseline.json").read_text())
    legacy = {key: value for key, value in first.items() if key != "work_limits"}
    assert hashlib.sha256(price._canonical(legacy).encode()).hexdigest() == expected["price_sha256"]
    assert all(row["spend"]["label"] == "prior" for row in first["windows"])
    assert price.weakest("measured", "prior", "unmeasured") == "unmeasured"
    # Duration and defect priors cannot become measured merely because prices are.
    context["rates"]["rows"][0]["pool_units"]["pooled_mean"]["label"] = "unmeasured"
    assert price.price(plan, context)["figures"]["work"]["done_line_hours"]["label"] == "unmeasured"


@pytest.fixture
def demand_a4():
    path = Path(__file__).parent / "fixtures/allocator/price/demand-a4.json"
    return json.loads(path.read_text())


@pytest.mark.parametrize("scenario", range(4))
def test_a4_demand_label_is_true_in_json_and_both_text_views(plan, context, demand_a4, scenario):
    from oc_allocator_cockpit import _price_text
    f = demand_a4["scenarios"][scenario]
    conductor = copy.deepcopy(context["program"]["ladders"]["prompts"])
    conductor["roles"] = ["conductor"]
    context["program"]["ladders"]["conductor"] = conductor
    context["program"]["overhead_seat_hours_per_hour"] = {"conductor": f["conductor"]}
    plan["seats"]["conductor"] = copy.deepcopy(conductor["seats"][0])
    rate = copy.deepcopy(context["rates"]["rows"][2])
    rate["role"] = "conductor"
    context["rates"]["rows"].append(rate)
    without_demand = price.price(plan, context)
    context["program"]["demand"] = {
        "duty": f["duty"], "conductor": f["conductor"], "guard": {"tripped": f["tripped"]}}
    before = copy.deepcopy((plan, context))
    tag = price.price(plan, context)
    assert tag["demand_label"] == f["label"]
    assert price._text(tag).count(f["label"]) == 1
    assert _price_text(tag).count(f["label"]) == 1
    # Adding the display metadata changes only the input hash and the new key.
    assert {k: v for k, v in tag.items() if k not in ("demand_label", "inputs_sha256")} == {
        k: v for k, v in without_demand.items() if k != "inputs_sha256"}
    assert (plan, context) == before
    # The simulation actually uses busy telemetry rates and this Conductor overhead.
    draws = {"draws": price._Draws(context.get("seed", 1)), "simulations": {}}
    with_label = price._simulation(plan, context["program"], context, draws)
    for simulation in with_label:
        hours = sum(hours for (role, _, _), hours in simulation["roles"].items()
                    if role == "conductor")
        assert hours == pytest.approx(simulation["hours"] * f["conductor"])
    raw_program = copy.deepcopy(context["program"])
    del raw_program["demand"]
    assert with_label == price._simulation(plan, raw_program, {**context, "program": raw_program}, {
        "draws": price._Draws(context.get("seed", 1)), "simulations": {}})


def test_a4_unadapted_price_text_and_tag_bytes_match_base(plan, context, demand_a4, monkeypatch):
    from oc_allocator_cockpit import _price_text
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        tag = price.price(plan, context)
        assert "demand_label" not in tag
        baseline = json.loads((Path(__file__).parent / "fixtures/allocator/price/byte-baseline.json").read_text())
        legacy = {key: value for key, value in tag.items() if key != "work_limits"}
        assert hashlib.sha256(price._canonical(legacy).encode()).hexdigest() == baseline["price_sha256"]
        assert hashlib.sha256(price._text(tag).encode()).hexdigest() == demand_a4["unadapted_price_text_sha256"]
        assert hashlib.sha256(_price_text(tag).encode()).hexdigest() == demand_a4["unadapted_cockpit_price_text_sha256"]
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.parametrize("block", [None, {}, {"duty": None, "guard": None}])
def test_a4_price_missing_demand_figures_are_not_recorded(plan, context, block):
    context["program"]["demand"] = block
    tag = price.price(plan, context)
    assert tag["demand_label"] == (
        "priced as continuous use; the plan uses duty d = not recorded; the Conductor figure not recorded")


def test_missing_seat_is_unmeasured_not_refused(plan, context):
    context["rates"] = {"rows": []}
    tag = price.price(plan, context)
    assert tag["figures"]["accepted_line_hours_per_day"]["label"] == "unmeasured"
    assert tag["fits_now"]["fits"]
    assert tag["fallbacks"]
    assert all(row["spend"]["mean"] is None for row in tag["windows"])


def test_no_backlog_never_gets_an_invented_finish(plan, context):
    del context["program"]["backlog_line_hours"]
    tag = price.price(plan, context)
    assert tag["figures"]["finish"] == {"median": None, "p90": None, "label": "unmeasured"}
    assert tag["figures"]["backlog_line_hours"] == {"value": None, "label": "unmeasured"}
    assert tag["figures"]["work"]["done_line_hours"]["value"] > 0


def test_deferred_and_lost_are_distinct(plan, context):
    context["horizon_hours"] = 24
    context["program"]["backlog_line_hours"] = 100
    for window in context["windows"]:
        window.update(limit=1, used=1, resets_at=context["now"] + 12 * 3600, seconds=12 * 3600)
    tag = price.price(plan, context)
    work = tag["figures"]["work"]
    assert work["deferred_line_hours"]["value"] > 0
    assert work["lost_line_hours"]["value"] > 0
    assert work["done_line_hours"]["value"] > 0
    assert tag["fits_now"]["rule"] == "hard_cap"
    assert tag["fits_now"]["short_by"]["amount"] > 0


def kernel(window, profiles, program=None):
    now = 0
    return price.fits_now({}, {"now": now, "windows": [window], "profiles": {window["id"]: profiles},
                              "program": program or {}})


def window(**extra):
    return {"id": "pool:main/weekly", "account": "pool:main", "pool": "pool", "unit": "points",
            "scope": "account", "kind": "weekly", "limit": 100, "used": 50, "resets_at": 3600, "seconds": 3600,
             **extra}


def test_integration4_extras_grant_does_not_repeat_after_its_allowance_reset():
    w = window(used=0, resets_at=3600, seconds=3600)
    p = {"share": .1, "credit_hours": {w["id"]: -8}, "extras": {w["id"]: 100}}
    profile = [{"start": 3600, "end": 7200, "mean": 20, "p90": 20}]
    refused = kernel(w, profile, p)
    assert not refused["fits"] and refused["rule"] == "bucket"
    # A context grant is bookkeeping, not extra native capacity at the wall.
    assert not kernel(w, [{"start": 0, "end": 3600, "mean": 101, "p90": 101}], p)["fits"]


def test_integration4_selected_grant_reaches_a_recompiled_variant_without_mutation():
    plan = {"program": "[ap:P]", "class": "important", "extras": {"pool:main/weekly": 3}}
    variant = {"key": "[ap:P]", "class": "important", "care": "flexible", "share": .5}
    context = {"program": {"key": "[ap:P]", "class": "ordinary", "care": "flexible"},
               "program_variants": {price._canonical(["important", "flexible"]): variant}}
    before = copy.deepcopy(context)
    assert price._program(plan, context) == {**variant, "extras": plan["extras"]}
    assert context == before


def test_hard_cap_reserve_inflight_and_native_shortfall():
    profile = [{"start": 0, "end": 1800, "mean": 20, "p90": 30}]
    assert kernel(window(), profile)["fits"]
    refused = kernel(window(in_flight_p90=25), profile)
    assert refused == {"fits": False, "refused_by": "pool:main/weekly", "rule": "hard_cap",
                       "until": 3600, "short_by": {"amount": 5.0, "unit": "points", "label": "prior"}}
    assert not kernel(window(reserve_per_day=600), profile)["fits"]
    assert kernel(window(used=49.9), [{"start": 0, "end": 3600, "mean": 50, "p90": 50}])["fits"]


@pytest.mark.parametrize("pool", ["claude", "chatgpt"])
def test_fix20_weekly_has_no_ninety_percent_watch_but_rolling_still_does(pool):
    native = window(id=f"{pool}:main/weekly", pool=pool, account=f"{pool}:main", used=92)
    profile = [{"start": 0, "end": 3600, "mean": .1, "p90": .2}]
    assert kernel(native, profile)["fits"]
    native.update(kind="rolling_5h", seconds=18000, resets_at=None)
    assert kernel(native, profile)["rule"] == "window_watch"
    native.update(kind="weekly", seconds=604800, resets_at=3600, used=100)
    assert kernel(native, profile)["rule"] == "hard_cap"


def test_reset_does_not_refund_same_period_or_charge_next():
    profile = [{"start": 0, "end": 3600, "mean": 50, "p90": 50},
               {"start": 3600, "end": 7200, "mean": 100, "p90": 100}]
    assert kernel(window(), profile)["fits"]
    profile[0]["p90"] = 51
    assert kernel(window(), profile)["until"] == 3600


def test_bucket_and_cap_use_own_native_allowance():
    profile = [{"start": 0, "end": 3600, "mean": 20, "p90": 20}]
    p = {"share": 1 / 3}
    refused = kernel(window(), profile, p)
    assert refused["rule"] == "bucket"
    p["credit_hours"] = {"pool:main/weekly": 1}
    assert kernel(window(), profile, p)["fits"]
    p["cap"] = {"pool": "5%"}
    assert kernel(window(), profile, p)["short_by"]["amount"] == 15


@pytest.mark.parametrize("mean", [22.49, 22.5, 22.51])
def test_bucket_compares_mean_spend_not_p90(mean):
    # Half of the 45 points to the paced line is a 22.5-point bucket.
    profile = [{"start": 0, "end": 3600, "mean": mean, "p90": 30}]
    result = kernel(window(), profile, {"share": 0.5})
    if mean <= 22.5:
        assert result["fits"]
        assert result["rule"] is None
    else:
        assert not result["fits"]
        assert result["refused_by"] == "pool:main/weekly"
        assert result["rule"] == "bucket"
        assert result["until"] == 3600
        assert result["short_by"] == {
            "amount": pytest.approx(0.01), "unit": "points", "label": "prior",
        }


@pytest.mark.parametrize(("kind", "rule"), [("weekly", "hard_cap"), ("rolling_5h", "five_hour")])
def test_p90_walls_still_refuse_when_mean_fits(kind, rule):
    native = window()
    if kind == "rolling_5h":
        native.update(kind=kind, used=0, limit=50, resets_at=None, seconds=18000)
    profile = [{"start": 0, "end": 3600, "mean": 22.5, "p90": 51}]
    result = kernel(native, profile, {"share": 0.5})
    assert not result["fits"]
    assert result["rule"] == rule
    assert result["short_by"] == {"amount": 1.0, "unit": "points", "label": "prior"}


@pytest.mark.parametrize("later", [False, True])
def test_dated_p90_wall_only_protects_period_zero(later):
    native = window(resets_at=24 * 3600, seconds=24 * 3600)
    profile = [{"start": (6 if later else 0) * 3600, "end": (12 if later else 6) * 3600,
                "mean": 40, "p90": 60}]
    before = copy.deepcopy((native, profile))
    result = kernel(native, profile)
    assert result["fits"] is later
    assert result["rule"] == (None if later else "hard_cap")
    if not later:
        assert result["short_by"]["amount"] == 10
    assert (native, profile) == before


def test_whole_plan_keeps_later_mean_and_does_not_repeat_flying_commitments():
    native = window(resets_at=24 * 3600, seconds=24 * 3600, in_flight_p90=10,
                    committed_p90=10, other_commitments=[{"mean": 5, "p90": 10}])
    profile = [{"start": 0, "end": 6 * 3600, "mean": 5, "p90": 10},
               {"start": 6 * 3600, "end": 24 * 3600, "mean": 40, "p90": 70}]
    assert kernel(native, profile)["fits"]
    # The same standing commitments still protect the first period.
    native["in_flight_p90"] = 40
    assert kernel(native, profile)["rule"] == "hard_cap"
    native.update(in_flight_p90=0, committed_p90=0, other_commitments=[])
    profile[-1]["mean"] = 46
    assert kernel(native, profile)["rule"] == "hard_cap"


def test_explicit_solver_period_zero_is_not_the_default_six_hours():
    native = window(used=0, resets_at=24 * 3600, seconds=24 * 3600)
    context = {"now": 0, "windows": [native],
               "periods": [{"start": 0, "end": 900}, {"start": 900, "end": 6 * 3600}]}
    profile = {native["id"]: [{"start": 900, "end": 3600, "mean": 60, "p90": 120}]}
    assert price.fits_now({}, context, profile)["fits"]
    del context["periods"]
    assert price.fits_now({}, context, profile)["rule"] == "hard_cap"
    # A longer explicit period is not silently shortened to the default either.
    context["periods"] = [{"start": 0, "end": 12 * 3600}]
    profile[native["id"]][0].update(start=6 * 3600, end=7 * 3600)
    assert price.fits_now({}, context, profile)["rule"] == "hard_cap"
    del context["periods"]
    assert price.fits_now({}, context, profile)["fits"]


@pytest.mark.parametrize("mean", [90, 101])
def test_later_dated_allowances_still_bind_at_mean(mean):
    native = window(used=100, resets_at=6 * 3600, seconds=24 * 3600)
    profile = [{"start": 6 * 3600, "end": 12 * 3600, "mean": mean, "p90": 120}]
    result = kernel(native, profile)
    assert result["fits"] is (mean <= 100)
    assert result["rule"] == (None if mean <= 100 else "hard_cap")


@pytest.mark.parametrize("first_use", [False, True])
@pytest.mark.parametrize(("hour", "mean", "fits"), [(11, 60, False), (13, 60, True), (13, 101, False)])
def test_rolling_and_first_use_p90_only_through_twelve_hours(first_use, hour, mean, fits):
    native = window(kind="rolling_5h", resets_at=None, seconds=5 * 3600, used=0,
                    opens_at_first_use=first_use)
    profile = [{"start": hour * 3600, "end": (hour + 1) * 3600, "mean": mean, "p90": 120}]
    result = kernel(native, profile)
    assert result["fits"] is fits
    assert result["rule"] == (None if fits else "hard_cap" if first_use else "five_hour")


@pytest.mark.parametrize("first_use", [False, True])
def test_near_term_boundary_checked_inside_a_long_profile_row(first_use):
    native = window(kind="rolling_5h", resets_at=None, seconds=5 * 3600, used=0,
                    opens_at_first_use=first_use)
    # The endpoint is after twelve hours and its mean fits. At twelve hours,
    # half the p90 is already 150, so omitting the switch breakpoint is wrong.
    profile = [{"start": 11 * 3600, "end": 13 * 3600, "mean": 80, "p90": 300}]
    result = kernel(native, profile)
    assert not result["fits"]
    assert result["short_by"]["amount"] == pytest.approx(50)


def test_capacity_and_price_use_mean_buckets_in_every_period(monkeypatch):
    native = window(used=0, limit=48 / .95, resets_at=24 * 3600, seconds=24 * 3600)
    program = {"share": .5, "backlog_line_hours": 24}
    context = {"now": 0, "horizon_hours": 24, "program": program, "windows": [native]}
    rates = {native["id"]: {"mean": 1, "p90": 1.5}}
    result = price._capacity({}, program, context, rates, throughput=1, target=24)
    done, deferred, lost, finish, histories, _ = result
    assert done == pytest.approx(24)
    assert deferred == 0 and lost == pytest.approx(0)
    assert finish == pytest.approx(24 * 3600)
    assert sum(row["mean"] for row in histories[native["id"]]) == pytest.approx(24)
    assert sum(row["p90"] for row in histories[native["id"]]) == pytest.approx(36)
    assert price.fits_now({}, context, histories)["fits"]

    # Controlled activity draws exercise the public tag as well as the envelope.
    # Their native cost per primary work unit is mean 1, p90 1.5.
    maker = selected("gpt-test@max", "pool")
    program["ladders"] = {"implementers": {"roles": ["implementer"], "seats": [maker]}}
    context.update(runs=2, rates=[{"seat": maker["seat"], "role": "implementer",
                                  "pool": "pool:main", "unit": "points", "mean": 1, "seat_hours": 2}])
    simulations = [{"hours": 24, "primary": 24, "accepted": 24, "defects": 0, "rounds": 0,
                    "roles": {("implementer", maker["seat"], "implementers"): hours}}
                   for hours in (12, 36)]
    monkeypatch.setattr(price, "_simulation", lambda *args: simulations)
    tag = price.price({"lines": 1, "seats": {"implementers": maker}}, context)
    assert tag["fits_now"]["fits"]
    assert tag["figures"]["work"]["done_line_hours"]["value"] == 24
    assert tag["figures"]["work"]["lost_line_hours"]["value"] == 0
    assert tag["windows"][0]["spend"]["mean"] == 24
    assert tag["windows"][0]["spend"]["p90"] == 36


@pytest.mark.parametrize(("hour", "expected"), [(0, 5), (6, 6)])
def test_capacity_uses_p90_only_on_the_first_dated_wall(hour, expected):
    native = window(used=80, resets_at=24 * 3600, seconds=24 * 3600)
    context = {"now": 0, "horizon_hours": hour + 6, "windows": [native]}
    program = {"backlog_line_hours": 6}
    result = price._capacity({"wait_until": hour * 3600}, program, context,
                             {native["id"]: {"mean": 2, "p90": 4}}, throughput=1, target=6)
    assert result[0] == pytest.approx(expected)
    assert result[2] == pytest.approx(6 - expected)
    assert price.fits_now({}, {**context, "program": program}, result[4])["fits"]


@pytest.mark.parametrize("first_use", [False, True])
@pytest.mark.parametrize(("hour", "expected"), [(0, 5), (13, 6)])
def test_capacity_uses_the_same_near_term_window_rule(first_use, hour, expected):
    native = window(kind="rolling_5h", resets_at=None, seconds=5 * 3600, used=0,
                    limit=10, opens_at_first_use=first_use)
    context = {"now": 0, "horizon_hours": hour + 1, "windows": [native]}
    program = {"backlog_line_hours": 6}
    result = price._capacity({"wait_until": hour * 3600}, program, context,
                             {native["id"]: {"mean": 1, "p90": 2}}, throughput=6, target=6)
    assert result[0] == pytest.approx(expected)
    assert result[2] == pytest.approx(6 - expected)
    assert price.fits_now({}, {**context, "program": program}, result[4])["fits"]


def test_rolling_breakpoints_catch_burst_and_aggregate_ages_evenly():
    rolling = window(kind="rolling_5h", resets_at=None, seconds=18000, used=50)
    # A burst between grid points. The maximum is at its endpoint, not 15 min.
    profile = [{"start": 123, "end": 124, "mean": 60, "p90": 60}]
    refused = kernel(rolling, profile)
    assert refused["rule"] == "five_hour" and refused["short_by"]["amount"] > 9
    profile = [{"start": 18000, "end": 18001, "mean": 60, "p90": 60}]
    assert kernel(rolling, profile)["fits"]
    rolling["opens_at_first_use"] = True
    assert not kernel(rolling, profile)["fits"]


def test_meter_replaces_older_estimated_ledger_calls():
    rolling = window(kind="rolling_5h", resets_at=None, seconds=18000, used=20, meter_at=0,
                     calls=[{"at": -1, "amount": 90, "estimated": True}])
    assert kernel(rolling, [{"start": 1, "end": 2, "mean": 30, "p90": 30}])["fits"]
    rolling["calls"] = [{"at": 1, "amount": 90, "estimated": True}]
    assert not kernel(rolling, [{"start": 1, "end": 2, "mean": 1, "p90": 1}])["fits"]


def test_window_watch_includes_pool_wide_and_scoped_limits():
    profile = [{"start": 0, "end": 30, "mean": 1, "p90": 1}]
    assert kernel(window(used=95), profile)["fits"]
    assert kernel(window(used=95, scope="model"), profile)["fits"]
    assert kernel(window(kind="rolling_5h", used=95, resets_at=None, seconds=18000), profile)["rule"] == "window_watch"


def test_company_deciding_and_family_refusals(plan, context):
    context["program"]["company_facing"] = True
    plan["seats"]["implementers"] = selected("deepseek-test@max", "go")
    assert price.price(plan, context)["fits_now"]["rule"] == "rule:company_facing"
    context["program"]["company_facing"] = False
    plan["seats"]["deciding"] = selected("gpt-test@max", "chatgpt")
    assert price.price(plan, context)["fits_now"]["rule"] in ("care", "rule:deciding")
    context["program"]["ladders"]["deciding"]["seats"].append(plan["seats"]["deciding"])
    plan["seats"]["implementers"] = selected("gpt-test@max", "chatgpt")
    assert price.price(plan, context)["fits_now"]["rule"] == "rule:families"


@pytest.fixture
def compiled_care_program(tmp_path, monkeypatch):
    """Exercise the real compiler's block and role care definitions offline."""
    agents = tmp_path / "agents"
    agents.mkdir()
    for name, model in {"sol": "openai/gpt-test#max", "grok": "xai/grok-test#high"}.items():
        (agents / f"{name}.md").write_text(f"---\nmodel: {model}\n---\n", encoding="utf-8")
    monkeypatch.setattr(compiler, "_ledger_settings", lambda: {})

    def compile_program(care="careful", exceptions=None):
        statements = {
            "read_at": 0,
            "ladders": {"block": {
                "seat_ladders": {"implementers": {"preferred": ["sol"], "last_resort": ["grok"]}},
                "roles": {"implementer": "implementers", "repair leg": "implementers"},
                "rules": {"deciding_ladders": []},
            }},
            "queue": {"entries": [{"program": "[ap:P]", "words": "care fixture"}]},
            "programs": {"[ap:P]": {
                "policy": {"care": care, "exceptions": exceptions or {}},
                "cast": [{"role": "implementer", "agent": "grok"},
                         {"role": "repair leg", "agent": "grok"}],
            }},
        }
        result = compiler.compile_programs(statements, {}, str(agents))
        assert result["unresolved"] == []
        return result["programs"][0]

    return compile_program


@pytest.mark.parametrize("target", ["implementers", "implementer"])
@pytest.mark.parametrize("care", ["open", 2])
def test_kernel_uses_compiled_care_exception(compiled_care_program, target, care):
    program = compiled_care_program(exceptions={target: {"care": care}})
    assert program["importance"] == 8
    definition = (program["ladders"]["implementers"] if target == "implementers" else
                  program["role_overrides"]["implementer"])
    assert definition["importance"] == 2 and not definition["strict"]
    last_resort = next(row for row in definition["seats"] if row["rating"] == 7)
    plan = {"lines": 1, "seats": {"implementers": program["ladders"]["implementers"]["seats"][0]}}
    if target == "implementers":
        plan["seats"]["implementers"] = last_resort
    else:
        plan["role_seats"] = {"implementer": last_resort}
    context = {"now": 0, "windows": [], "program": program}
    before = copy.deepcopy((plan, context))
    assert price.fits_now(plan, context)["fits"]
    assert (plan, context) == before
    # The exception changes care, not any native-window wall.
    context["windows"] = [window(used=0)]
    profile = {window()["id"]: [{"start": 0, "end": 3600, "mean": 101, "p90": 101}]}
    assert price.fits_now(plan, context, profile)["rule"] == "hard_cap"


def test_kernel_still_refuses_rating_seven_without_exception(compiled_care_program):
    program = compiled_care_program()
    permitted = compiled_care_program(care="open")["ladders"]["implementers"]["seats"]
    last_resort = next(row for row in permitted if row["rating"] == 7)
    assert last_resort["seat"] not in {row["seat"] for row in program["ladders"]["implementers"]["seats"]}
    plan = {"lines": 1, "seats": {"implementers": last_resort}}
    result = price.fits_now(plan, {"now": 0, "windows": [], "program": program})
    assert not result["fits"] and result["rule"] == "care"


@pytest.mark.parametrize("target", ["implementers", "implementer"])
def test_kernel_keeps_tighter_care_exception_binding(compiled_care_program, target):
    program = compiled_care_program(care="open", exceptions={target: {"care": "careful"}})
    definition = (program["ladders"]["implementers"] if target == "implementers" else
                  program["role_overrides"]["implementer"])
    assert program["importance"] == 2 and definition["importance"] == 8
    last_resort = compiled_care_program(care="open")["ladders"]["implementers"]["seats"][-1]
    plan = {"lines": 1, "seats": {"implementers": program["ladders"]["implementers"]["seats"][0]}}
    if target == "implementers":
        plan["seats"]["implementers"] = last_resort
    else:
        plan["role_seats"] = {"implementer": last_resort}
    result = price.fits_now(plan, {"now": 0, "windows": [], "program": program})
    assert not result["fits"] and result["rule"] == "care"


@pytest.mark.parametrize("target", [None, "implementers", "implementer"])
def test_kernel_strict_still_keeps_only_the_compiled_cast(compiled_care_program, target):
    program = compiled_care_program(
        care="strict" if target is None else "careful",
        exceptions={target: {"care": "strict"}} if target else None,
    )
    definition = (program["role_overrides"]["implementer"] if target == "implementer" else
                  program["ladders"]["implementers"])
    assert definition["importance"] == 10 and definition["strict"]
    cast = definition["seats"][0]
    assert cast["seat"] == "grok-test@high" and cast["source"] == "cast"
    plan = {"lines": 1, "seats": {"implementers": program["ladders"]["implementers"]["seats"][0]}}
    if target == "implementer":
        plan["role_seats"] = {"implementer": cast}
    context = {"now": 0, "windows": [], "program": program}
    assert price.fits_now(plan, context)["fits"]
    replacement = selected("gpt-other@max", "chatgpt")
    if target == "implementer":
        plan["role_seats"]["implementer"] = replacement
    else:
        plan["seats"]["implementers"] = replacement
    assert price.fits_now(plan, context)["rule"] == "care"


@pytest.mark.parametrize(("importance", "expected"), [(8, False), (2, True), (10, True)])
def test_kernel_legacy_definition_falls_back_to_program_care(importance, expected):
    admitted = selected("grok-test@high", "xai", rating=7)
    program = {"importance": importance, "ladders": {"implementers": {"seats": [admitted]}}}
    # The admitted rating wins over a different rating supplied in the plan.
    plan = {"seats": {"implementers": {**admitted, "rating": 1}}}
    result = price.fits_now(plan, {"now": 0, "windows": [], "program": program})
    assert result["fits"] is expected
    assert result["rule"] == (None if expected else "care")


def test_rate_rows_use_roles_not_provisional_block_registry(plan, context):
    for row in context["rates"]["rows"]:
        row["block"] = "the wrong provisional block"
    tag = price.price(plan, context)
    assert all(row["spend"]["mean"] is not None for row in tag["windows"])
    own = context["rates"]["rows"][0]
    own["seat_hours"] = 0.1
    assert price._label(own) == "prior"


@pytest.mark.parametrize(("ratio", "basis", "expected_label"), [(16.3, "estimate", "prior"), (2, "representation", "measured")])
def test_parent_point_rates_multiply_into_child_allowances(context, ratio, basis, expected_label):
    parent = context["windows"][0]
    child = {**parent, "id": "chatgpt:main/child", "kind": "rolling_5h", "resets_at": None,
             "conversion": {"to": parent["id"], "ratio": ratio, "basis": basis,
                            "direction": "window_points_per_parent_point"}}
    for row in context["rates"]["rows"]:
        row["p90"] = 2.0
    rate = price._rate("gpt-test@max", "implementer", "implementers", child, context["program"], context)
    assert rate["mean"] == ratio
    assert rate["p90"] == 2 * ratio
    assert rate["label"] == expected_label
    # A directly priced child window is already in that allowance's units.
    direct = {**context["rates"]["rows"][0], "window": child["id"], "mean": 3.0, "p90": 4.0}
    context["rates"]["rows"].append(direct)
    rate = price._rate("gpt-test@max", "implementer", "implementers", child, context["program"], context)
    assert rate["mean"] == 3 and rate["p90"] == 4


def test_unknown_rolling_point_conversion_is_unmeasured_but_watch_still_applies(plan, context):
    rolling = {**context["windows"][0], "id": "chatgpt:main/five_hour", "kind": "rolling_5h",
               "seconds": 18000, "resets_at": None, "used": 95, "limit": 100}
    context["windows"].append(rolling)
    tag = price.price(plan, context)
    native = next(w for w in tag["windows"] if w["window"] == rolling["id"])
    assert native["spend"]["mean"] is None and native["spend"]["label"] == "unmeasured"
    assert tag["fits_now"]["rule"] == "window_watch"
    assert tag["fits_now"]["refused_by"] == rolling["id"]
    assert native["profile_basis"] == "estimate"
    assert all(w["spend"]["label"] == "unmeasured" for w in tag["windows"])


def test_physical_credits_do_not_need_a_percentage_allowance_conversion(context):
    rolling = {**context["windows"][0], "kind": "rolling_5h", "unit": "credits", "resets_at": None}
    for row in context["rates"]["rows"]:
        row["unit"] = "credits"
    rate = price._rate("gpt-test@max", "implementer", "implementers", rolling, context["program"], context)
    assert rate["mean"] == 1


@pytest.mark.parametrize("missing", ["used", "limit"])
def test_missing_meter_values_are_unmeasured_not_zero_or_an_error(plan, context, missing):
    context["windows"][0][missing] = None
    tag = price.price(plan, context)
    assert tag["fits_now"]["fits"]
    assert tag["windows"][0]["share_of_room"] is None
    assert tag["windows"][0]["share_of_room_label"] == "unmeasured"
    assert tag["figures"]["work"]["done_line_hours"]["label"] == "unmeasured"
    assert tag["figures"]["repair_rounds"]["label"] == "unmeasured"
    context["windows"][0].update(resets_at=context["now"], seconds=None)
    assert price.price(plan, context)["windows"][0]["share_of_room"] is None
    assert context["windows"][0][missing] is None


def test_option_ratios_native_prices_and_matched_speed(context):
    result = price.option_ratios(context["program"], context)
    assert len(result["options"]) == 3
    assert all(row["label"] == "prior" for row in result["options"])
    assert result["options"][0]["eta"]["deciding"] > 0
    assert result["prices"][("gpt-test@max", "implementers")]["chatgpt:main/weekly"]["mean"] == 1
    assert result["prices"][("gpt-test@max", "implementers")]["claude:main/weekly"]["mean"] == 0
    assert result["speed"]["gpt-test@max"] == {"value": 1.0, "label": "prior"}
    context["speed"] = {"gpt-test@max": {"value": 1.3, "label": "measured"}}
    assert price.option_ratios(context["program"], context)["speed"]["gpt-test@max"]["label"] == "measured"


def test_common_draws_are_branch_independent_and_no_zero_repair_cost(plan, context):
    shared = {"draws": price._Draws(context["seed"]), "simulations": {}}
    thorough = price._simulation(plan, context["program"], context, shared)
    standard = price._simulation({**plan, "audit_level": "standard"}, context["program"], context, shared)
    assert thorough[0]["primary"] == standard[0]["primary"]
    assert any(row["rounds"] > 0 and any(role == "repair leg" for role, _, _ in row["roles"]) for row in thorough)


def test_p90_correlation():
    rows = [{"mean": 10, "p90": 20}, {"mean": 10, "p90": 20}]
    assert price.aggregate_p90(rows, 0) < price.aggregate_p90(rows, 0.5) < price.aggregate_p90(rows, 1)
    profile = [{"start": 0, "end": 900, "mean": 10, "p90": 20},
               {"start": 900, "end": 1800, "mean": 10, "p90": 20}]
    assert kernel(window(limit=88), profile)["fits"]


def test_cached_prefix_spend_is_exact_at_every_bound_and_candidate(monkeypatch):
    history = [{"start": start, "end": start + 11, "mean": mean, "p90": mean * 1.9}
               for start, mean in [(0, 1.3), (11, 0), (22, 7.1), (33, .000003)]]
    for risk in (False, True):
        for start, end in [(-10, 0), (0, 11), (3, 45), (33, 40), (40, 55), (0, 100)]:
            cache = {}
            for work in (7.2, 0, 1e-12, 9.7, 1.3):
                profile = history + [{"start": 44, "end": 55, "mean": work, "p90": work * 2.1}]
                assert price._profile_spend(profile, start, end, risk, cache) == \
                    price._profile_spend(profile, start, end, risk)
    calls = []
    original = price._components

    def observed(profile, start, end):
        calls.append(len(profile))
        return original(profile, start, end)

    monkeypatch.setattr(price, "_components", observed)
    cache = {}
    for work in range(40):
        profile = history + [{"start": 44, "end": 55, "mean": work, "p90": work * 2}]
        price._profile_spend(profile, 0, 55, True, cache)
    assert calls.count(len(history)) == 1
    assert calls == [len(history)]


def test_sweep_efficiency_and_hundred_rows_within_five_seconds(plan, context):
    # A realistic grid, not 100 copies of one plan: 5 line counts × 3 levels ×
    # 2 final choices × 4 waits. Every row gets all 200 replications.
    plans = [{**copy.deepcopy(plan), "lines": lines, "audit_level": level, "final_audit": final,
              "wait_until": context["now"] + wait * 3600}
             for lines, level, final, wait in __import__("itertools").product(
                 [1, 2, 3, 4, 5], ["light", "standard", "thorough"], [False, True], [0, 1, 2, 3])][:100]
    before = time.perf_counter()
    result = price.sweep(plans, context)
    elapsed = time.perf_counter() - before
    print(f"100 rows × 200 runs: {elapsed:.6f} seconds")
    assert elapsed <= 5
    assert len(result["rows"]) == 100
    assert any(row["efficient"] for row in result["rows"])
    assert any(not row["efficient"] for row in result["rows"])
    assert result["rows"][0]["efficient"]
    assert all(row["runs"] == 200 for row in result["rows"])
    expected = json.loads((Path(__file__).parent / "fixtures/allocator/price/byte-baseline.json").read_text())
    legacy = {**result, "rows": [{key: value for key, value in row.items() if key != "work_limits"}
                                for row in result["rows"]]}
    assert hashlib.sha256(price._canonical(legacy).encode()).hexdigest() == expected["sweep_sha256"]


def test_sweep_reuses_only_applicable_native_cells_within_one_call(plan, context, monkeypatch):
    calls = []
    original = price._rate

    def observed(seat, role, ladder, native, program, current):
        calls.append((seat, role, ladder, native["id"]))
        return original(seat, role, ladder, native, program, current)

    monkeypatch.setattr(price, "_rate", observed)
    plans = [{**copy.deepcopy(plan), "lines": lines} for lines in (1, 2, 3)]
    before = copy.deepcopy((plans, context))
    first = price.sweep(plans, context)
    assert len(first["rows"]) == 3
    assert len(calls) == len(set(calls))
    assert all(("gpt" in seat) == identifier.startswith("chatgpt:")
               for seat, _, _, identifier in calls)
    assert (plans, context) == before
    calls.clear()
    context["rates"]["rows"][0]["pool_units"]["pooled_mean"]["value"] *= 2
    second = price.sweep(plans, context)
    assert calls
    assert first != second
    # The optimized digest remains the exact canonical plan/context digest.
    for row in second["rows"]:
        expected = hashlib.sha256(price._canonical({"plan": row["plan"], "context": context}).encode()).hexdigest()
        assert row["inputs_sha256"] == expected


@pytest.fixture
def lines_and_native_room():
    return json.loads((Path(__file__).parent / "fixtures/allocator/price/lines-and-native-room.json").read_text())


def test_more_lines_name_the_true_native_work_limit(lines_and_native_room):
    context = lines_and_native_room
    program = context["program"]
    plans = [{"program": program["key"], "lines": lines, "audit_level": "light",
              "seats": {"implementers": seat, "support": program["ladders"]["support"]["seats"][0]}}
             for seat in program["ladders"]["implementers"]["seats"] for lines in (1, 2, 3)]
    result = price.sweep(plans, context)
    for agent, identifier in [("GLM", "zai:main/weekly"), ("Kimi", "kimi:main/monthly")]:
        rows = sorted((row for row in result["rows"] if row["plan"]["seats"]["implementers"]["agent"] == agent),
                      key=lambda row: row["plan"]["lines"])
        assert len({row["figures"]["accepted_line_hours_per_day"]["value"] for row in rows}) == 1
        for row in rows:
            assert row.get("work_limits") == [{"window": identifier, "rule": "bucket", "label": "prior"}]
            assert f"work limited by ~{identifier} (paced share)" in price._text(row)
    sol = sorted((row for row in result["rows"] if row["plan"]["seats"]["implementers"]["agent"] == "Sol"),
                 key=lambda row: row["plan"]["lines"])
    work = [row["figures"]["accepted_line_hours_per_day"]["value"] for row in sol]
    assert work[0] < work[1] < work[2]
    assert all(row["work_limits"] == [] for row in sol)
    # The envelope's actual limiter is not borrowed from fits_now's first
    # refusal of the much larger, unconstrained requested profile.
    glm = next(row for row in result["rows"] if row["plan"]["seats"]["implementers"]["agent"] == "GLM")
    context["windows"][0]["used"] = context["windows"][0]["limit"]
    context["windows"][0]["resets_at"] = 3600
    tag = price.price(glm["plan"], context)
    assert tag["fits_now"]["refused_by"] == "claude:main/weekly"
    assert any(row["window"] == "zai:main/weekly" for row in tag["work_limits"])


def test_native_room_not_a_hidden_line_or_session_cap(lines_and_native_room):
    context = lines_and_native_room
    for native in context["windows"]:
        native["limit"] = 1000000
    for seat in context["program"]["ladders"]["implementers"]["seats"][1:]:
        tags = [price.price({"lines": lines, "audit_level": "light", "seats": {"implementers": seat}}, context)
                for lines in (1, 2, 3)]
        work = [row["figures"]["accepted_line_hours_per_day"]["value"] for row in tags]
        assert work[0] < work[1] < work[2]
        assert all(row["work_limits"] == [] for row in tags)
    native = window(used=0, limit=100000)
    context = {"now": 0, "horizon_hours": 1, "windows": [native]}
    limits = set()
    price._capacity({}, {"cap": {"pool": .5}}, context,
                    {native["id"]: {"mean": 1, "p90": 1}}, 1, 1, limits)
    assert limits == {(native["id"], "cap")}
    limits.clear()
    price._capacity({"wait_until": 3600}, {}, context,
                    {native["id"]: {"mean": 1, "p90": 1}}, 1, 1, limits)
    assert not limits  # Waiting is not blamed on native room.


def test_main_and_text_mark_priors_and_unknowns(plan, context, tmp_path, capsys):
    context_file, plan_file = tmp_path / "context.json", tmp_path / "plan.json"
    context_file.write_text(json.dumps(context))
    plan_file.write_text(json.dumps(plan))
    assert price.main(["--program", "[ap:P]", "--context", str(context_file), "--plan", str(plan_file), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["schema"] == "allocator-price-tag/1"
    tag = price.price(plan, context)
    text = price._text(tag)
    assert "~" in text and "defects left (estimate)" in text
    from oc_allocator_cockpit import _when
    assert _when(tag["figures"]["finish"]["median"]) in text and "% of room" in text
    assert "gpt-test@max" in text and "'routes':" not in text
    del context["program"]["backlog_line_hours"]
    assert "?unmeasured" in price._text(price.price(plan, context))


def test_display18_price_times_are_local_and_tag_is_unchanged(plan, context, monkeypatch):
    tag = price.price(plan, context)
    stamp = 1794883540
    tag["figures"]["finish"].update(median=stamp, p90=stamp + 3600)
    tag["fits_now"].update(fits=False, until=stamp, rule="bucket")
    before = copy.deepcopy(tag)
    try:
        with monkeypatch.context() as local:
            local.setenv("TZ", "America/New_York")
            time.tzset()
            text = price._text(tag)
            assert "Mon 16 Nov 21:45 EST" in text
            assert "Mon 16 Nov 22:45 EST" in text
            assert "UTC" not in text
            assert tag == before
    finally:
        time.tzset()


def test_display18_price_rows_round_and_name_zero_windows_without_losing_unknowns(plan, context):
    tag = price.price(plan, context)
    native = tag["windows"][0]
    touched = {**copy.deepcopy(native), "window": "pool:main/touched",
               "share_of_room": .5334999999999999, "share_of_room_label": "prior",
               "spend": {"mean": 1, "p90": 2, "label": "prior"}}
    zero = {**copy.deepcopy(native), "window": "pool:main/zero",
            "share_of_room": 0, "share_of_room_label": "unmeasured",
            "spend": {"mean": 0, "p90": 0, "label": "unmeasured"}, "periods": []}
    unknown = {**copy.deepcopy(native), "window": "pool:main/unknown",
               "share_of_room": None, "share_of_room_label": "unmeasured",
               "spend": {"mean": None, "p90": None, "label": "unmeasured"}}
    tag["windows"] = [touched, zero, unknown]
    before = copy.deepcopy(tag)
    text = price._text(tag)
    row = next(line for line in text.splitlines() if " | " in line and "pool:main/touched" in line)
    assert "~53.3% of room" in row and "999999" not in row
    assert "pool:main/unknown: ?unmeasured% of room" in row
    assert "pool:main/zero" not in row
    compact = next(line for line in text.splitlines() if "Zero projected spend" in line)
    assert "pool:main/zero" in compact and "0.0% of room" in compact and "unmeasured" in compact
    assert "--json" in text and "--all-windows" in text
    expanded = price._text(tag, all_windows=True)
    assert "pool:main/zero: ?0.0% of room" in expanded
    assert tag == before


def saved_look(tmp_path, look, *, problem_artifact=False, problem=None):
    """Register one committed look (and optionally its problem input) in the engine store."""
    import hashlib

    from engine.alloc import Allocator
    from engine.store import Store

    engine = tmp_path / "engine"
    engine.mkdir(exist_ok=True)
    path = tmp_path / "look.json"
    path.write_text(json.dumps(look))
    with Store.open(engine / "engine.sqlite3") as store:
        writer = Allocator(store)
        writer.ensure_schema()
        writer.register_artifact(artifact_id="look_record:look-1", look_id="look-1",
                                 artifact_kind="look_snapshot", path=str(path),
                                 sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                                 size_bytes=path.stat().st_size)
        if problem_artifact:
            side = tmp_path / "look-problem.json"
            side.write_text(json.dumps(problem if problem is not None else (look.get("problem") or {})))
            writer.register_artifact(artifact_id="problem_input:look-1", look_id="look-1",
                                     artifact_kind="problem_input", path=str(side),
                                     sha256=hashlib.sha256(side.read_bytes()).hexdigest(),
                                     size_bytes=side.stat().st_size)
        with store.write("alloc") as tx:
            tx.execute("UPDATE alloc_look_state SET last_look_id='look-1' WHERE scope='*'")
    return engine


@pytest.mark.parametrize("source", ["inline", "sidecar"])
def test_display18_price_uses_the_shared_recorded_plan_not_first_seats(context, tmp_path, monkeypatch, capsys, source):
    import oc_allocator_cockpit as cockpit
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    recorded = copy.deepcopy(context["program"])
    actual = selected("glm-5.3@max", "zai", lines=2)
    recorded["ladders"]["implementers"]["seats"].append(actual)
    recorded.update(audit_level_fixed="standard", current={"seats": {"implementers": [actual]}})
    row = {"key": "[ap:P]", "lines": 2, "audit_level": None, "seats": {
        "prompts": copy.deepcopy(recorded["ladders"]["prompts"]["seats"][0])}}
    look = {"look_id": "look-1", "allocation": {"look": context["now"], "mode": "dry_run", "programs": [row]},
            "problem": {"programs": [recorded]}, "evaluator_context": context}
    problem_input = look.get("problem")
    if source == "sidecar":
        look.pop("problem")
    engine = saved_look(tmp_path, look, problem_artifact=(source == "sidecar"), problem=problem_input)
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine))
    written = tmp_path / "look.json"
    before = copy.deepcopy(look)
    expected = cockpit._plan(row, recorded)
    calls = []
    shared = cockpit._plan
    def projection(*args, **kwargs):
        calls.append(copy.deepcopy(args))
        return shared(*args, **kwargs)
    monkeypatch.setattr(cockpit, "_plan", projection)
    assert price.main(["--program", "[ap:P]", "--json"]) == 0
    tag = json.loads(capsys.readouterr().out)
    assert tag["plan"] == expected
    assert calls and tag["plan"]["seats"]["implementers"][0]["seat"] == "glm-5.3@max"
    assert tag["plan"]["audit_level"] == "standard"
    monkeypatch.setattr(price, "price", lambda *args: tag)
    assert price.main(["--program", "[ap:P]"]) == 0
    text = capsys.readouterr().out
    assert "plan: as running at " + cockpit._when(context["now"]) in text
    assert "dry-run proposal" in text
    assert json.loads(written.read_text()) == before


def test_display18_price_labels_the_default_without_recorded_seats(context, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    (tmp_path / "context.json").write_text(json.dumps(context))
    assert price.main(["--program", "[ap:P]", "--context", str(tmp_path / "context.json")]) == 0
    text = capsys.readouterr().out
    assert "default plan: each ladder's first seat" in text
    assert "gpt-test@max" in text


def test_price_main_answers_help():
    with pytest.raises(SystemExit) as result:
        price.main(["--help"])
    assert result.value.code == 0


def test_saved_context_comes_from_the_look_record(plan, context, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    assert price.main(["--program", "[ap:P]"]) == 2
    assert "No saved evaluator look" in capsys.readouterr().err
    engine = saved_look(tmp_path, {"evaluator_context": context})
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine))
    assert price.main(["--program", "[ap:P]", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["schema"] == "allocator-price-tag/1"
    assert not (tmp_path / "context.json").exists()


def test_one_login_and_model_window_only_charge_the_matching_seat(plan, context):
    later = {**context["windows"][0], "id": "chatgpt:other/weekly", "account": "chatgpt:other",
             "resets_at": context["now"] + 7 * 86400}
    model_window = {**context["windows"][1], "id": "claude:main/model", "scope": "model", "model": "claude-other"}
    context["windows"] += [later, model_window]
    tag = price.price(plan, context)
    by_id = {w["window"]: w for w in tag["windows"]}
    assert by_id["chatgpt:other/weekly"]["spend"]["mean"] == 0
    assert by_id["claude:main/model"]["spend"]["mean"] == 0


@pytest.mark.parametrize("scope", ["model:Fable", "model:claude-fable-5-2", "product"])
def test_ruling2_canonical_fable_allowance_matches_prices_and_kernel(scope):
    allowance = window(id="claude:third/weekly:fable", account="claude:third", pool="claude",
                       scope=scope, model="Fable", used=91)
    seats = [selected(model + "@max", "claude")
             for model in ("claude-opus-5-5", "claude-fable-5-2")]
    program = {"ladders": {"implementers": {"roles": ["implementer"], "seats": seats}}, "audit_levels": []}
    context = {"now": 0, "windows": [allowance], "program": program,
               "rates": [{"seat": s["seat"], "role": "implementer", "pool": "claude:third",
                          "window": allowance["id"], "mean": .1, "p90": .1, "seat_hours": 100,
                          "label": "measured"} for s in seats]}
    ratios = price.option_ratios(program, context)["prices"]
    assert ratios[(seats[0]["seat"], "implementers")][allowance["id"]]["mean"] == 0
    assert ratios[(seats[1]["seat"], "implementers")][allowance["id"]]["mean"] == .1
    profiles = {allowance["id"]: [{"start": 0, "end": 3600, "mean": .1, "p90": .1}]}
    opus = {"lines": 1, "seats": {"implementers": seats[0]}, "logins": {"claude": "third"}}
    fable = {**opus, "seats": {"implementers": seats[1]}}
    assert price.fits_now(opus, context, profiles)["fits"]
    assert price.fits_now(fable, context, profiles)["fits"]


def test_an_unrelated_exhausted_pool_cannot_refuse_the_plan(plan, context):
    context["windows"].append({
        "id": "other:main/five_hour", "account": "other:main", "pool": "other",
        "unit": "points", "scope": "account", "kind": "rolling_5h",
        "limit": 100, "used": 99, "resets_at": None, "seconds": 18000,
    })
    assert price.price(plan, context)["fits_now"]["fits"]
    context["windows"][-1]["used"] = None
    tag = price.price(plan, context)
    assert tag["fits_now"]["fits"]
    assert tag["figures"]["work"]["done_line_hours"]["label"] == "prior"


def test_role_seats_are_not_unioned_with_the_ladder(plan, context):
    context["program"]["role_overrides"] = {
        "adjudicator": {"ladder": "deciding", "roles": ["adjudicator"],
                        "seats": [selected("claude-test@max", "claude")], "strict": True},
    }
    plan["role_seats"] = {"adjudicator": selected("gpt-test@max", "chatgpt")}
    assert price.price(plan, context)["fits_now"]["rule"] == "rule:deciding"


def test_omitting_role_seats_does_not_waive_a_role_exception(plan, context):
    context["program"]["role_overrides"] = {
        "implementer": {"ladder": "implementers", "roles": ["implementer"],
                        "seats": [selected("glm-test@max", "zai")]},
    }
    assert price.fits_now(plan, context)["rule"] == "care"


def test_unused_ladder_default_does_not_join_effective_maker_families(plan, context):
    maker = selected("glm-test@max", "zai")
    context["program"]["role_overrides"] = {
        role: {"ladder": "implementers", "roles": [role], "seats": [maker]}
        for role in ("implementer", "repair leg")
    }
    plan["role_seats"] = {role: maker for role in ("implementer", "repair leg")}
    judge = selected("gpt-test@max", "chatgpt")
    context["program"]["ladders"]["deciding"]["seats"] = [judge]
    plan["seats"]["deciding"] = judge
    assert price.fits_now(plan, context)["fits"]


def test_empty_backlog_finishes_now_and_has_no_repairs(plan, context):
    context["program"]["backlog_line_hours"] = 0
    tag = price.price(plan, context)
    assert tag["figures"]["finish"]["median"] == context["now"]
    assert tag["figures"]["repair_rounds"]["value"] == 0


def test_explicit_conductor_overhead_is_priced(plan, context):
    original = price.price(plan, context)["windows"][1]["spend"]["mean"]
    context["program"]["ladders"]["conductor"] = {"roles": ["Conductor"], "seats": [selected("claude-test@max", "claude")]}
    context["program"]["overhead_seat_hours_per_hour"] = {"Conductor": 1}
    context["rates"]["rows"].append({
        "role": "Conductor", "seat": "claude-test@max", "pool": "claude:main", "unit": "points",
        "seat_hours": 2, "pool_units": {"pooled_mean": {"value": 1.0, "label": "measured"}},
    })
    assert price.price(plan, context)["windows"][1]["spend"]["mean"] > original


def test_ruling3_conductor_overhead_never_becomes_line_eta(context):
    context["program"]["ladders"]["conductor"] = {
        "roles": ["Conductor"], "seats": [selected("claude-test@max", "claude")]}
    context["program"]["overhead_seat_hours_per_hour"] = {"Conductor": 1}
    ratios = price.option_ratios(context["program"], context)
    assert all("conductor" not in row["eta"] for row in ratios["options"])


@pytest.mark.parametrize("native", [
    window(kind="rolling_5h", used=95, resets_at=-1, seconds=18000),
    window(used=100, basis="stale")])
def test_ruling4_stale_kernel_and_price_capacity_only_warn(native):
    profile = [{"start": 0, "end": 3600, "mean": 100, "p90": 200}]
    result = kernel(native, profile, {"share": .01, "credit_hours": {native["id"]: -100}})
    assert result["fits"]
    assert len(result.get("warnings", [])) == 1
    context = {"now": 0, "horizon_hours": 6, "windows": [native]}
    capacity = price._capacity({}, {}, context, {native["id"]: {"mean": 100, "p90": 200}}, 1, 6)
    assert capacity[0] == 6


def test_import_paths():
    import oc_allocator_compile
    import oc_allocator_statements
    root = Path(__file__).resolve().parent
    for module in (oc_allocator_compile, oc_allocator_statements, price):
        print(module.__file__)
        assert Path(module.__file__).resolve().parent == root


def test_a_missing_cell_borrows_its_ladder_roles_block_by_metas_one_reading():
    """A ladder role with no token profile of its own is priced from its block's (oc_allocator_price._list_rate): the
    block is Meta's one table over the role's derived row (rules.role_block over rules.role_reading, ruling
    [ap:72T3YU] item 3). A whole-unit auditor (AUDIT_IMPL.single) reads the findings block, where the allocator's own
    word table had no entry and left the cell unpriced; a spike still reads the implementers block."""
    window = {"unit": "usd", "account": "a", "pool": "p", "id": "w"}
    listing = {"m@high": {"usd": {"input_uncached": 0.001, "output": 0.01}}}
    profiles = {"block:findings": {"input_uncached": 1000.0, "output": 100.0},
                "block:implementers": {"input_uncached": 2000.0, "output": 50.0}}
    context = {"list_prices": listing, "rates": {"bootstrap": {"tokens_per_hour": profiles, "providers": {},
                                                               "list_prices": {}}}}
    assert price._list_rate("m@high", "whole unit auditor", "deciding", window, context)[0] == pytest.approx(2.0)
    assert price._list_rate("m@high", "spike", "implementers", window, context)[0] == pytest.approx(2.5)
    assert price._list_rate("m@high", "audit challenge reviewer", "deciding", window, context) == (None, [])
