"""Leg 27: known list prices reach native limits; no live readers or actions."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

import oc_allocator_loop as loop
import oc_allocator_price as evaluator
from test_oc_allocator_plan import NOW, program, seat, window


FIXTURE = Path(__file__).parent / "fixtures/allocator/price/unmeasured-prime27.json"
PRIME = "z-ai/glm-5.3-prime@default"
CASH = "openrouter:main/cash_day"


def inputs():
    data = json.loads(FIXTURE.read_text())
    p = program(choices=[seat(PRIME, "openrouter"), seat("alternative@max", "zai", tier="acceptable")])
    p.update(share=1, max_lines=1, hard=True)
    p["rule"]["lines"] = 1
    windows = [window("openrouter:main", kind="cash_day", reset=24, seconds=86400, unit="usd",
                      limit=20, used=0), window("zai:main", unit="credits", limit=100000)]
    compiled = {"programs": [p], "horizon_hours": 6}
    prices = {"rates": {"rows": [], "bootstrap": data["bootstrap"]},
              "programs": {p["key"]: {
                  "prices": {(PRIME, "implementers"): {CASH: {"mean": None, "p90": None, "label": "unmeasured"}},
                             ("alternative@max", "implementers"): {
                                 windows[1]["id"]: {"mean": .01, "p90": .01, "label": "measured"}}},
                  "options": copy.deepcopy(p["options"]), "backlog_line_hours": 6}}}
    state = loop.initial_state()
    state["programs"][p["key"]] = {"state": "running", "lines": 1, "seats": {}, "rule": p["rule"]}
    return windows, compiled, prices, state


def joined():
    w, c, r, s = inputs()
    return loop.build_problem(w, c, r, s, NOW)


def test_prime27_cash_native_cell_and_all_windows_use_existing_prior_spread():
    w, c, r, s = inputs()
    # The same route spends native dollars against both cash and an enabled wallet.
    w.append({**w[0], "id": "openrouter:main/wallet", "kind": "wallet"})
    c["pools"] = {"wallets": "on"}
    before = copy.deepcopy((w, c, r, s))
    p = loop.build_problem(w, c, r, s, NOW)["programs"][0]
    for wid in (CASH, "openrouter:main/wallet"):
        cell = p["prices"][(PRIME, "implementers")][wid]
        assert cell["mean"] == pytest.approx(10)
        assert cell["p90"] == pytest.approx(evaluator._prior_p90(10))
        assert cell["label"] == "unmeasured"
    assert (w, c, r, s) == before


@pytest.mark.parametrize("route", ["openrouter", "openrouter:main"])
def test_prime27_option_bootstrap_and_native_join_agree_without_measured_calls(route):
    w, c, r, _s = inputs()
    p = c["programs"][0]
    p["ladders"]["implementers"]["seats"][0]["routes"][0]["pool"] = route
    result = evaluator.option_ratios(p, {"now": NOW, "windows": w, "rates": r["rates"], "runs": 2})
    native = result["prices"][(PRIME, "implementers")][CASH]
    assert native == {"mean": 10, "p90": 21.81, "label": "unmeasured"}
    assert joined()["programs"][0]["prices"][(PRIME, "implementers")][CASH]["mean"] == native["mean"]


@pytest.mark.parametrize("label", ["measured", "prior", "unmeasured"])
def test_prime27_existing_numeric_cells_are_byte_identical(label):
    w, c, r, s = inputs()
    cell = {"mean": 1.234567891, "p90": 3.1415926535, "label": label, "basis": "Retain this source."}
    r["programs"][c["programs"][0]["key"]]["prices"][(PRIME, "implementers")][CASH] = cell
    before = evaluator._canonical(cell)
    actual = loop.build_problem(w, c, r, s, NOW)["programs"][0]["prices"][(PRIME, "implementers")][CASH]
    assert evaluator._canonical(actual) == before


def test_prime27_measured_and_prior_evaluator_cells_retain_baseline_bytes():
    # Independent hard-coded hashes cover the unchanged full original price tag.
    from test_oc_allocator_price import context as context_fixture
    context = context_fixture.__wrapped__()
    plan = {"program": "[ap:P]", "lines": 2, "audit_level": "thorough", "final_audit": False,
            "seats": {name: ladder["seats"][0] for name, ladder in context["program"]["ladders"].items()}}
    old = evaluator.price(plan, context)
    context["rates"]["bootstrap"] = json.loads(FIXTURE.read_text())["bootstrap"]
    new = evaluator.price(plan, context)
    # Capturing new inputs necessarily changes the input hash, not a priced byte.
    new.pop("inputs_sha256")
    comparison = {key: value for key, value in old.items() if key != "inputs_sha256"}
    assert evaluator._canonical(new) == evaluator._canonical(comparison)
    legacy = {key: value for key, value in old.items() if key != "work_limits"}
    baseline = json.loads((FIXTURE.parent / "byte-baseline.json").read_text())
    assert hashlib.sha256(evaluator._canonical(legacy).encode()).hexdigest() == baseline["price_sha256"]


def test_prime27_points_conversion_and_block_profile_are_native_and_account_local():
    data = json.loads(FIXTURE.read_text())["bootstrap"]
    context = {"rates": {"rows": [], "bootstrap": data}}
    w = window("chatgpt:personal")
    rate = evaluator._rate("gpt-fixture@max", "quick worker", "implementers", w, {}, context)
    assert rate["mean"] == pytest.approx(2)
    assert rate["label"] == "unmeasured"
    child = {**w, "id": "chatgpt:personal/model", "scope": "model:gpt-fixture",
             "conversion": {"to": w["id"], "ratio": .25, "basis": "representation"}}
    assert evaluator._rate("gpt-fixture@max", "quick worker", "implementers", child, {}, context)["mean"] == pytest.approx(.5)
    assert evaluator._rate("gpt-fixture@max", "implementer", "implementers",
                           {**w, "account": "chatgpt:work"}, {}, context)["mean"] is None


def test_prime27_native_schedule_wins_over_an_alias_with_only_dollars():
    data = json.loads(FIXTURE.read_text())["bootstrap"]
    listing = data["list_prices"]["openrouter"]["z-ai/glm-5.3-prime"]
    data["providers"]["zai"] = ["zai", "zai-coding-plan"]
    data["list_prices"]["zai"] = {"glm-5.3-flash": copy.deepcopy(listing)}
    data["list_prices"]["zai-coding-plan"] = {
        "glm-5.3-flash": {"credits": {key: value * 100 for key, value in listing["usd"].items()}}}
    context = {"rates": {"rows": [], "bootstrap": data}}
    rate = evaluator._rate("glm-5.3-flash@high", "implementer", "implementers",
                           window("zai:main", unit="credits"), {}, context)
    assert rate["mean"] == pytest.approx(1000)
    assert rate["label"] == "unmeasured"


def test_prime27_documentation_maintainer_borrows_only_the_list_fallback_profile():
    data = json.loads(FIXTURE.read_text())["bootstrap"]
    context = {"rates": {"rows": [], "bootstrap": data}}
    native = window("chatgpt:personal")
    rate = evaluator._rate("gpt-fixture@max", "documentation maintainer", "prose_writers",
                           native, {}, context)
    assert rate["mean"] == pytest.approx(2)
    assert rate["label"] == "unmeasured"
    assert "profile borrowed from the prose worker block" in rate["fallback"]
    # An observed own-role profile wins; the fallback never changes attribution.
    data["tokens_per_hour"]["documentation maintainer"] = {"input_uncached": 100000}
    own = evaluator._rate("gpt-fixture@max", "documentation maintainer", "prose_writers",
                          native, {}, context)
    assert own["mean"] == pytest.approx(.056)
    assert "profile borrowed" not in own["fallback"]
    assert "documentation maintainer" not in data["tokens_per_hour"]["block:implementers"]


@pytest.mark.parametrize("token_class", ["cache_write", "cache_read"])
def test_prime27_unpublished_cache_class_uses_input_price_visibly(token_class):
    w, c, r, s = inputs()
    bootstrap = r["rates"]["bootstrap"]
    profile = bootstrap["tokens_per_hour"]["implementer"]
    profile.update(cache_read=0, cache_write=0)
    profile[token_class] = 1000000
    listing = bootstrap["list_prices"]["openrouter"]["z-ai/glm-5.3-prime"]["usd"]
    listing.pop(token_class, None)
    context = {"rates": r["rates"]}
    rate = evaluator._rate(PRIME, "implementer", "implementers", w[0], {}, context)
    assert rate["mean"] == pytest.approx(10)
    assert rate["label"] == "unmeasured"
    noun = "cache writes" if token_class == "cache_write" else "cache reads"
    assert f"{noun} priced at the input rate" in rate["fallback"]
    cell = loop.build_problem(w, c, r, s, NOW)["programs"][0]["prices"][(PRIME, "implementers")][CASH]
    assert cell["mean"] == pytest.approx(10)
    assert f"{noun} priced at the input rate" in cell["basis"]
    # A published price wins, even if zero: this is not a new minimum price.
    listing[token_class] = .1e-6
    assert evaluator._rate(PRIME, "implementer", "implementers", w[0], {}, context)["mean"] == pytest.approx(7.3)
    listing[token_class] = 0
    assert evaluator._rate(PRIME, "implementer", "implementers", w[0], {}, context)["mean"] == pytest.approx(7.2)


@pytest.mark.parametrize("engine", ["fill", "solver", "fits_now", "price"])
def test_prime27_twenty_dollar_line_binds_in_every_engine(engine):
    problem = joined()
    p, cash = problem["programs"][0], problem["windows"][0]
    p["current"]["seats"] = {}
    if engine == "fill":
        room = loop.FillRoom(problem)
        fits, refused = room.take(p, "implementers", p["ladders"]["implementers"]["seats"][0], 1)
        assert not fits and refused["id"] == CASH
        answer = loop.greedy_fill(problem)
        row = answer["programs"][0]
        assert row["lines"] == 1 and row["wait"] is None
        assert row["seats"]["implementers"][0]["seat"] == "alternative@max"
    elif engine == "solver":
        import oc_allocator_plan
        answer = oc_allocator_plan.solve(problem, time_limit=10)
        assert answer.get("schema") == "seat-allocation/2", answer
        row = answer["programs"][0]
        assert row["lines"] == 1 and row["wait"] is None
        # The lower-quality but funded route wins over pretending Prime is free.
        assert row["seats"]["implementers"][0]["seat"] == "alternative@max"
        profile = answer["solver"]["profiles"][p["key"]].get(CASH, [])
        assert sum(part["mean"] for part in profile) <= 20
    elif engine == "fits_now":
        rate = p["prices"][(PRIME, "implementers")][CASH]
        # A null input must remain a null profile, not a fixture TypeError.
        profile = {CASH: [{"start": NOW, "end": NOW + 6 * 3600,
                          "mean": rate["mean"] * 6 if rate["mean"] is not None else None,
                          "p90": rate["p90"] * 6 if rate["p90"] is not None else None}]}
        refused = evaluator.fits_now({}, {**problem, "program": p}, profile)
        assert not refused["fits"] and refused["refused_by"] == CASH
    else:
        w, c, r, _s = inputs()
        from test_oc_allocator_price import context as context_fixture
        context = context_fixture.__wrapped__()
        full = context["program"]
        full["ladders"]["implementers"]["seats"] = p["ladders"]["implementers"]["seats"][:1]
        full.update(backlog_line_hours=6, share=1)
        context.update(now=NOW, windows=[w[0]], rates=r["rates"], runs=4, horizon_hours=6)
        plan = {"program": full["key"], "lines": 1, "audit_level": "thorough",
                "seats": {name: block["seats"][0] for name, block in full["ladders"].items()}}
        tag = evaluator.price(plan, context)
        assert not tag["fits_now"]["fits"]
        assert tag["fits_now"]["refused_by"] == CASH
        assert tag["windows"][0]["spend"]["mean"] > 0


def test_prime27_unpriced_selected_seats_are_one_fleet_note_and_are_not_refused():
    import oc_allocator_cockpit as cockpit
    w, c, r, s = inputs()
    r["rates"]["bootstrap"]["list_prices"] = {}
    other = copy.deepcopy(c["programs"][0])
    other.update(key="[ap:SECOND]", program="[ap:SECOND]", queue_place=2)
    c["programs"].append(other)
    s["programs"][other["key"]] = {"state": "running", "lines": 1, "seats": {}, "rule": other["rule"]}
    r["programs"][other["key"]] = copy.deepcopy(r["programs"][c["programs"][0]["key"]])
    p = loop.build_problem(w, c, r, s, NOW)
    answer = loop.greedy_fill(p)
    assert all(row["lines"] == 1 and row["wait"] is None for row in answer["programs"])
    for row in answer["programs"]:
        assert row["seats"]["implementers"][0]["seat"] == PRIME
    answer["notes"].extend(f"{program['words']}: {note}"
                           for program in p["programs"] for note in program["notes"])
    # Duplicate source notes must not duplicate actual seat instances.
    answer["notes"] *= 2
    text = cockpit.render(answer, s, c)
    assert text.count("2 selected seats have no price at all and are charged nothing") == 1
    assert "Unpriced seat:" not in text
    # An unpriced candidate that was not selected is not counted.
    answer["programs"][1]["seats"]["implementers"] = [seat("alternative@max", "zai")]
    text = cockpit.render(answer, s, c)
    assert text.count("1 selected seats have no price at all and are charged nothing") == 1


def test_prime27_unmeasured_inflight_count_is_one_fleet_fact():
    import oc_allocator_cockpit as cockpit
    w, c, r, s = inputs()
    other = copy.deepcopy(c["programs"][0])
    other.update(key="[ap:SECOND]", program="[ap:SECOND]", queue_place=2)
    c["programs"].append(other)
    r["running"] = {"sessions": [
        {"sid": "one", "program": c["programs"][0]["key"], "role": "unmapped"},
        {"sid": "two", "program": other["key"], "role": "unmapped"}]}
    problem = loop.build_problem(w, c, r, s, NOW)
    notes = [f"{p['words']}: {note}" for p in problem["programs"] for note in p.get("notes", [])]
    flight = [n for n in notes if "unmeasured in-flight commitment" in n]
    assert len(flight) == 1 and "2 running seats" in flight[0]
    rendered = cockpit._project_notes(notes, loop.greedy_fill(problem))
    assert [n for n in rendered if "unmeasured in-flight commitment" in n] == [
        "Fleet: 2 running seats have an unmeasured in-flight commitment; nothing pauses for that"]
