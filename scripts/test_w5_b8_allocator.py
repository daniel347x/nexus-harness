"""W5-B.8 (LG-281): typed price and seat-hours keys are the only internal form.

The five pipe-string fallback shims are gone, so a typed ``(seat, ladder)`` or
``(seat, account)`` key is what every consumer reads and no consumer falls back
to a ``seat|ladder`` text key. The prompt-marker regex is one owner.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

import agent_catalog
import oc_allocator_demand as demand
import oc_allocator_loop as loop
import oc_allocator_plan as plan
import oc_allocator_price as price
import prompt_composer
from allocator_stability import oracle

SEAT = "gpt-6.1-sol@xhigh"
ACCOUNT = "chatgpt:personal"
WID = "chatgpt:personal/weekly"
FIGURES = Path(__file__).parent / "fixtures/allocator/demand/a2/figures.json"


def window():
    return {"id": WID, "account": ACCOUNT, "pool": "chatgpt", "kind": "weekly",
            "scope": "account", "model": None, "unit": "points", "limit": 100, "used": 0,
            "resets_at": 1_000_000, "seconds": 604800, "basis": "measured",
            "opens_at_first_use": False}


def block():
    return {"ladder": "implementers", "roles": ["implementer"], "strict": False,
            "seats": [{"seat": SEAT, "agent": SEAT, "routes": [{"agent": SEAT, "pool": "chatgpt"}]}]}


def test_the_pipe_string_fallback_helpers_are_gone():
    for module, names in ((plan, ("_typed_prices", "_seat_account")),
                          (oracle, ("_price_cells", "_seat_account")),
                          (loop, ("_price_parts", "_price_entry", "_split_pair"))):
        for name in names:
            assert not hasattr(module, name), f"{module.__name__}.{name} is a removed LG-281 shim"


def test_plan_routes_price_only_the_typed_seat_ladder_key():
    program = {"key": "P", "prices": {(SEAT, "implementers"): {WID: {"mean": 2, "p90": 3}}}}
    route = plan._routes({"windows": [window()]}, program, block())[0]["routes"][0]
    assert route["prices"] == {WID: (2, 3)}
    assert route["unknown"] == []
    program = copy.deepcopy(program)
    program["prices"] = {f"{SEAT}|implementers": program["prices"][(SEAT, "implementers")]}
    stale = plan._routes({"windows": [window()]}, program, block())[0]["routes"][0]
    assert stale["prices"] == {}
    assert stale["unknown"] == [WID]


def test_demand_adapt_multiplies_the_typed_price_key():
    program = {"demand": json.loads(FIGURES.read_text()), "max_lines": 1,
               "ladders": {"implementers": {"roles": ["implementer"]}},
               "options": [], "overhead_seat_hours_per_hour": {"implementers": 0},
               "prices": {(SEAT, "implementers"): {WID: {"mean": 1.0, "p90": 1.0}}}}
    demand.adapt(program, {}, now=0.0, first_period_hours=6, windows=[window()])
    cell = program["prices"][(SEAT, "implementers")][WID]
    assert cell["mean"] == pytest.approx(1 / 24)
    assert cell["p90"] == pytest.approx(2.25 / 6)
    assert program["demand"]["raw_inputs"]["prices"] == {
        (SEAT, "implementers"): {WID: {"mean": 1.0, "p90": 1.0}}}


def test_oracle_spend_tables_join_typed_prices_and_typed_seat_hours():
    program = {"key": "P", "role_overrides": {},
               "ladders": {"implementers": {"seats": [{"seat": SEAT}]}},
               "prices": {(SEAT, "implementers"): {WID: {"mean": 2.0, "p90": 4.0}}}}
    problem = {"windows": [window()], "programs": [program]}
    answer = {"solver": {"forecasts": {"P": [{
        "start": 0, "end": 10, "primary_hours": 2,
        "seat_hours": {"implementers": {(SEAT, ACCOUNT): 2.0}}}]}}}
    periods, mean, atoms, unknown = oracle.spend_tables(problem, answer)
    assert periods == [(0, 10)]
    assert mean[("P", WID, 0)] == pytest.approx(4.0)
    assert atoms[("P", WID, 0)][("implementers", SEAT, ACCOUNT)] == pytest.approx(4.0 / 1.28)
    assert not unknown
    problem["programs"][0]["prices"] = {
        f"{SEAT}|implementers": program["prices"][(SEAT, "implementers")]}
    _, _, _, stale = oracle.spend_tables(problem, answer)
    assert stale == {("P", WID, "implementers", SEAT)}


def test_loop_price_cell_and_same_plan_priors_read_typed_keys():
    program = {"key": "P",
               "prices": {(SEAT, "implementers"): {WID: {"mean": 2.0, "p90": 3.0}}}}
    assert loop.price_cell(program, {"seat": SEAT}, "implementers") == {
        WID: {"mean": 2.0, "p90": 3.0}}
    assert loop.price_cell({"prices": {f"{SEAT}|implementers": {}}}, {"seat": SEAT},
                           "implementers") == {}
    prices = {"programs": {"P": {"prices": {(SEAT, "implementers"): {
        WID: {"mean": 2.0, "p90": 3.0, "label": "measured"}}}}}}
    windows = [window(), {**window(), "id": "chatgpt:work/weekly", "account": "chatgpt:work"}]
    programs = {"programs": [{"key": "P", "role_overrides": {}, "ladders": {
        "implementers": {"seats": [{"seat": SEAT}]}}}]}
    got = loop.chatgpt_same_plan_priors(prices, windows, programs)
    cells = got["programs"]["P"]["prices"][(SEAT, "implementers")]
    assert cells["chatgpt:work/weekly"]["mean"] == pytest.approx(2.0)
    assert cells["chatgpt:work/weekly"]["prior_from"] == WID
    assert cells["chatgpt:work/weekly"]["prior_source_seat"] == SEAT


def test_price_multiplier_reads_only_the_typed_program_account_key():
    program, window_ = {"key": "P"}, {"account": ACCOUNT}
    typed = {("P", ACCOUNT): {"value": 2.5, "label": "measured"}}
    assert price._multiplier(program, window_, {"multipliers": typed}) == (2.5, "measured")
    text = {f"P|{ACCOUNT}": {"value": 2.5, "label": "measured"}}
    assert price._multiplier(program, window_, {"multipliers": text}) == (1.0, "prior")


def test_one_prompt_marker_regex_serves_composer_and_catalog():
    leak = prompt_composer.LEAK_RE
    assert agent_catalog.prompt_composer.LEAK_RE is leak
    for text in ("<!-- @slot:x -->", "<!-- @end:x-->", "<!-- opencode-only -->",
                 "<!-- /opencode-only -->", "<!-- worker-only: -->", "<!-- worker-only -->"):
        assert leak.search(text), text
    assert not leak.search("<!-- an ordinary comment -->")


def test_the_one_codec_round_trips_typed_keys_without_collision(tmp_path):
    from allocator_stability import frozen
    tag = "\u0000tuple\u0000"
    value = {
        (SEAT, "implementers"): {WID: {"mean": 1.0}},
        "ordinary": "plain",
        tag + "not-a-tuple": "an ordinary string that starts with the tag",
        "tagged-looking": {tag + "[\"x\",\"y\"]": "an ordinary key, not a tuple"},
        ("a", ("b", "c")): "nested tuple",
    }
    path = tmp_path / "codec.json"
    frozen.dump(path, value)
    assert frozen.load(path) == value
    assert frozen.loads(frozen.canonical(value)) == value
    plain = {"a": [1, {"b": None}], "c": "text"}
    assert frozen.canonical(plain) == json.dumps(
        plain, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    assert frozen.canonical({1: "a"}) == '{"1":"a"}'
    assert frozen.loads(frozen.canonical({1: "a"})) == {"1": "a"}


def test_loop_read_json_restores_typed_keys_from_the_shared_codec(tmp_path):
    loop.atomic_json(tmp_path / "prices.json", {"programs": {"P": {"prices": {
        (SEAT, "implementers"): {WID: {"mean": 2.0}}}}}})
    assert loop.read_json(tmp_path / "prices.json")["programs"]["P"]["prices"] == {
        (SEAT, "implementers"): {WID: {"mean": 2.0}}}


def test_the_one_codec_projects_typed_cap_and_lookback_values():
    from engine.alloc.models import Cap, Lookback
    from allocator_stability import frozen
    value = {"cap": Cap("fraction_of_limit", .5, "points"), "lookback": Lookback(3600),
             (SEAT, "implementers"): {"cap": Cap("absolute", 2, "usd")}}
    text = frozen.canonical(value)
    assert json.loads(text)["cap"] == {"kind": "fraction_of_limit", "value": .5, "unit": "points"}
    assert json.loads(text)["lookback"] == {"duration_seconds": 3600}
    assert loop.digest(value) == frozen.digest(value)
