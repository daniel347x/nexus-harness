"""Offline cache/cadence tests with fake clocks and owned temporary roots only.

The operational Boom state is SQLite now; these tests cover the pure cadence policy, the byte-identical
account identity, the tool-mode planning numbers, the permanent question records and the immutable blob
helpers. No account/run/program JSON layout is asserted anywhere.
"""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path

import pytest

import oc_view_cache as vc


NOW = 1_800_000_000.0
OLD = NOW - vc.IDLE_SECONDS - 100
PROGRAM = "01234567-89ab-cdef-0123-456789abcdef"
CONFIG = {"model": "claude-opus-5-5", "effort": "high", "policy": vc.POLICY}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(vc.time, "time", lambda: NOW)


@pytest.fixture
def cache(tmp_path):
    return vc.Cache(PROGRAM, tmp_path / "cache", tmp_path / "scratch")


def account(*, at=NOW - vc.HOUR, hint=None, mode="summary", configuration=None,
            text="FOR\n\nThe story so far.\n\nSTATUS\nReady.", **extra):
    config = deepcopy(CONFIG if configuration is None else configuration)
    return {"program": PROGRAM, "hint": hint, "mode": mode,
            "account": {"status": "ready", "text": text, "at": at, "model": config.get("model"),
                        "effort": config.get("effort"), "seconds": 3.5, "usage": {"input": 123}},
            "configuration": config, "cut": {"nodes": ["observed"]},
            "purposeFingerprint": "purpose-v1", "watermark": {"conductor": 3},
            "lastFullAt": at, "deltaCount": 0, "estimatedTokens": 100_000,
            "lastUseAt": at, **extra}


def history(*rows):
    """The earlier-questions mapping keyed exactly as stored accounts are (tools decide the tool key)."""
    found = {}
    for row in rows:
        key = vc.account_key(PROGRAM, row.get("hint"), thread=row.get("thread"),
                             tools=bool(row.get("tools")))
        values = {name: value for name, value in row.items() if name != "tools"}
        values.setdefault("mode", "tools" if row.get("tools") else "summary")
        found[key] = account(**values)
    return found


def test_exact_unicode_hint_identity_and_fixed_utf8_key():
    hint = '  Why\nNow: unchanged\u2028\u2029 café 雪 "quoted"  '
    assert vc.effective_hint(hint) == hint
    expected = hashlib.sha256(json.dumps([PROGRAM, hint], ensure_ascii=False,
                                         separators=(",", ":")).encode("utf-8")).hexdigest()
    assert vc.account_key(PROGRAM, hint) == expected
    assert len(expected) == 64
    assert vc.account_key(PROGRAM, hint) != vc.account_key(PROGRAM, hint.strip())
    assert vc.account_key(PROGRAM, "Question") != vc.account_key(PROGRAM, "question")
    assert vc.account_key(PROGRAM, "a b") != vc.account_key(PROGRAM, "a  b")


def test_hint_forms_normalize_to_one_key():
    """--hint, --hint-file PATH and --hint-file - (a heredoc, possibly with Windows line endings) make one key."""
    inline = "What needs my decision?\nAnd why?"
    for variant in (inline + "\n", inline + "\r\n", inline + "\n\n", "What needs my decision?\r\nAnd why?\r\n"):
        assert vc.normalize_hint(variant) == inline
        assert vc.account_key(PROGRAM, variant) == vc.account_key(PROGRAM, inline)
    assert vc.normalize_hint("  spaced  ") == "  spaced  "


@pytest.mark.parametrize("hint", [None, "", " \t\n\r", "\u2028\u2029"])
def test_effectively_unhinted_keys_share_identity(hint):
    assert vc.effective_hint(hint) is None
    assert vc.account_key(PROGRAM, hint) == vc.account_key(PROGRAM, None)


def test_default_roots_and_program_directory(monkeypatch, tmp_path):
    assert vc.ROOT == Path.home() / ".local/state/opencode-companion/view-summaries/v2"
    assert vc.SCRATCH == Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/boom-research")
    monkeypatch.setattr(vc, "ROOT", tmp_path / "cache")
    monkeypatch.setattr(vc, "SCRATCH", tmp_path / "scratch")
    store = vc.Cache(PROGRAM)
    assert store.directory == tmp_path / "cache" / PROGRAM
    assert store.question_path("run-one") == store.directory / "questions/run-one.json"
    assert store.question_path("a/b") if False else True  # a path is refused below, never written
    with pytest.raises(ValueError):
        store.question_path("a/b")


def test_opus_estimate_is_characters_over_two_point_two():
    assert vc.opus_tokens("x" * 2200) == 1000 and vc.opus_tokens(3_552_238) == 1_614_654


# ----------------------------------------------------------------------------- the pure cadence policy

@pytest.mark.parametrize("age", [0, 100, vc.HOUR - 0.001])
def test_reports_continuations_quick_legs_and_other_program_changes_wait_inside_hour(age):
    entry = account(at=NOW - age)
    result = vc.choose_action(entry, CONFIG, {"changed": True}, now=NOW)
    assert result["kind"] is None and result["regather"] is False
    assert result["nextAutomaticAt"] == entry["account"]["at"] + vc.HOUR


@pytest.mark.parametrize("age", [vc.HOUR, 2 * vc.HOUR, vc.DAY * 10])
def test_no_changes_means_no_call_whatever_account_age(age):
    result = vc.choose_action(account(at=NOW - age, lastFullAt=OLD, deltaCount=3), CONFIG,
                              {"changed": False}, now=NOW)
    assert result["kind"] is None and result["nextAutomaticAt"] is None


def test_message_and_outside_dependency_changes_are_not_program_triggers():
    result = vc.choose_action(account(at=OLD), CONFIG,
                              {"changed": False, "messagesChanged": True, "externalChanged": True,
                               "savedQueryChanged": True}, now=NOW)
    assert result["kind"] is None


@pytest.mark.parametrize("probe", [None, {}, {"changed": None}])
def test_unknown_freshness_after_hour_requests_probe_not_a_model_full(probe):
    result = vc.choose_action(account(at=OLD, deltaCount=3, estimatedTokens=100), CONFIG, probe, now=NOW)
    assert result["kind"] == "probe" and not result["regather"]


def test_missing_or_incompatible_account_is_focus_not_forced_regather():
    for entry in (None, {}, {"attempt": {"state": "failed", "at": NOW - vc.HOUR}},
                  account(at=NOW, configuration={**CONFIG, "model": "another-model"}),
                  account(at=NOW, configuration={**CONFIG, "effort": "medium"})):
        result = vc.choose_action(entry, CONFIG, {"changed": False}, now=NOW)
        assert result["kind"] == "focus" and not result["regather"]


@pytest.mark.parametrize("state,quota", [("failed", False), ("refused", True), ("quota-refused", False)])
@pytest.mark.parametrize("cold", [False, True])
@pytest.mark.parametrize("exception", ["missing", "configuration", "purpose", "policy"])
def test_failed_attempt_hour_precedes_cold_config_and_purpose_exceptions(state, quota, cold, exception):
    entry = {} if cold else account(at=OLD, lastFullAt=OLD, deltaCount=3)
    entry["attempt"] = {"state": state, "at": NOW - 100, "nextAutomaticAt": NOW + 3500,
                        "error": "The last attempt failed.", "quotaRefused": quota}
    probe = {"changed": True}
    config = dict(CONFIG)
    if exception == "configuration":
        config["model"] = "new-model"
    elif exception == "purpose":
        probe["purposeChanged"] = True
    elif exception == "policy":
        probe["policyChanged"] = True
    before = deepcopy(entry)
    result = vc.choose_action(entry, config, probe, now=NOW)
    assert result["kind"] is None and result["nextAutomaticAt"] == NOW + 3500
    assert entry == before


@pytest.mark.parametrize("cold", [False, True])
def test_explicit_refresh_overrides_failed_hour_and_regathers(cold):
    entry = {} if cold else account(at=NOW)
    entry["attempt"] = {"state": "failed", "at": NOW, "quotaRefused": True}
    result = vc.choose_action(entry, CONFIG, {"changed": False}, refresh=True, now=NOW)
    assert result["kind"] == "full" and result["regather"] and result["nextAutomaticAt"] is None


def test_failed_hour_boundary_allows_retry_without_moving_successful_state():
    entry = account(at=NOW - 7200, deltaCount=2, lastFullAt=NOW - 8000)
    entry["attempt"] = {"state": "failed", "at": NOW - vc.HOUR}
    before = deepcopy(entry)
    assert vc.choose_action(entry, CONFIG, {"changed": True}, now=NOW)["kind"] == "delta"
    assert entry == before
    assert vc.choose_action({"attempt": entry["attempt"]}, CONFIG, now=NOW)["kind"] == "focus"


def test_choose_action_honors_explicit_none_next_automatic_at():
    """An explicit nextAutomaticAt is the retry gate's sole authority: None permits an immediate retry (an owner
    death with no cooldown), a number holds until its instant, and only a keyless attempt keeps the hour fallback."""
    entry = account(at=OLD, lastFullAt=OLD)
    entry["attempt"] = {"state": "failed", "at": NOW - 10, "nextAutomaticAt": None}
    assert vc.choose_action(entry, CONFIG, {"changed": True}, now=NOW)["kind"] is not None

    entry["attempt"] = {"state": "failed", "at": NOW - 10, "nextAutomaticAt": NOW + 3590}
    held = vc.choose_action(entry, CONFIG, {"changed": True}, now=NOW)
    assert held["kind"] is None and held["nextAutomaticAt"] == NOW + 3590
    assert vc.choose_action(entry, CONFIG, {"changed": True}, now=NOW + 3590)["kind"] is not None

    entry["attempt"] = {"state": "failed", "at": NOW - 10}
    fallback = vc.choose_action(entry, CONFIG, {"changed": True}, now=NOW)
    assert fallback["kind"] is None and fallback["nextAutomaticAt"] == NOW - 10 + vc.HOUR


@pytest.mark.parametrize("probe", [{"purposeChanged": True}, {"policyChanged": True}])
def test_purpose_and_policy_regather_even_inside_successful_hour(probe):
    result = vc.choose_action(account(at=NOW), CONFIG, probe, now=NOW)
    assert result["kind"] == "full" and result["regather"]


def test_semantic_policy_change_regathers_but_unrelated_head_does_not():
    entry = account(at=NOW, configuration={**CONFIG, "policy": "older-collection-policy"})
    assert vc.choose_action(entry, CONFIG, {"changed": False}, now=NOW)["regather"]
    entry = account(at=NOW, configuration={**CONFIG, "head": "old-head"})
    assert vc.choose_action(entry, {**CONFIG, "head": "new-head"}, now=NOW)["kind"] is None


@pytest.mark.parametrize("count,kind,regather", [(0, "delta", False), (1, "delta", False),
                                                  (2, "delta", False), (3, "full", True)])
def test_three_successful_deltas_then_next_due_full(count, kind, regather):
    result = vc.choose_action(account(deltaCount=count), CONFIG, {"changed": True}, now=NOW)
    assert result["kind"] == kind and result["regather"] == regather


@pytest.mark.parametrize("last_full,kind", [(NOW - vc.DAY + 1, "delta"), (NOW - vc.DAY, "full")])
def test_full_age_only_selects_full_for_due_new_program_material(last_full, kind):
    result = vc.choose_action(account(lastFullAt=last_full), CONFIG, {"changed": True}, now=NOW)
    assert result["kind"] == kind and result["regather"] == (kind == "full")
    assert vc.choose_action(account(lastFullAt=last_full, at=NOW - 100), CONFIG,
                            {"changed": True}, now=NOW)["kind"] is None


def test_an_earlier_boom_s_question_delta_follows_the_ordinary_rules():
    # builtOnStanding no longer exempts a question: questions are never built on the standing account now.
    entry = account(hint="A question", deltaCount=5, lastFullAt=NOW - 3 * vc.DAY, builtOnStanding=True)
    result = vc.choose_action(entry, CONFIG, {"changed": True}, now=NOW)
    assert result["kind"] == "full" and result["regather"]


# ----------------------------------------------------------------------------- plan_build

def base(**extra):
    return account(**{"at": NOW - 600, "lastFullAt": NOW - 600, "deltaCount": 0, **extra})


def test_a_question_with_no_base_over_budget_is_always_a_full_gathered_build():
    for kind in ("focus", "delta"):
        plan = vc.plan_build({"kind": kind}, estimated=vc.BUDGET_TOKENS * 5, base={}, configuration=CONFIG,
                             changes_estimated=None, now=NOW)
        assert (plan["route"], plan["kind"]) == ("gathered", "full") and "no base account" in plan["reason"]


@pytest.mark.parametrize("estimated", [1_000, 100_000, vc.BUDGET_TOKENS])
def test_under_budget_every_build_is_a_full_direct_rebuild(estimated):
    for kind in ("delta", "focus", "full"):
        plan = vc.plan_build({"kind": kind}, estimated=estimated, base=base(), configuration=CONFIG,
                             changes_estimated=10, now=NOW)
        assert (plan["route"], plan["kind"], plan["overBudget"]) == ("direct", "full", False)


def test_over_budget_due_update_is_a_gathered_delta_on_a_fresh_base():
    plan = vc.plan_build({"kind": "delta"}, estimated=vc.BUDGET_TOKENS + 1, base=base(), configuration=CONFIG,
                         changes_estimated=40_000, now=NOW)
    assert (plan["route"], plan["kind"]) == ("gathered", "delta")


@pytest.mark.parametrize("why,kwargs", [
    ("no base", {"base": {}}),
    ("three deltas", {"base": base(deltaCount=3)}),
    ("a day", {"base": account(at=NOW - 600, lastFullAt=NOW - vc.DAY, deltaCount=1)}),
    ("another writer", {"base": base(configuration={**CONFIG, "effort": "medium"})}),
    ("changes over budget", {"changes_estimated": vc.BUDGET_TOKENS + 1}),
    ("changes unmeasured", {"changes_estimated": None}),
    ("owed full", {"action": {"kind": "full", "regather": True, "reason": "Explicit refresh."}}),
])
def test_over_budget_full_rebuild_is_owed(why, kwargs):
    params = {"action": {"kind": "delta"}, "base": base(), "changes_estimated": 10_000, **kwargs}
    plan = vc.plan_build(params.pop("action"), estimated=900_000, configuration=CONFIG, now=NOW, **params)
    assert (plan["route"], plan["kind"]) == ("gathered", "full"), why


# ----------------------------------------------------------------------------- tool mode's sizes and keys

SMALL = {"size": "small", "budget": 60_000, "selection": 48_000, "ceiling": 90_000}
MEDIUM = {"size": "medium", "budget": 150_000, "selection": 120_000, "ceiling": 225_000}
LARGE = {"size": "large", "budget": 250_000, "selection": 200_000, "ceiling": 375_000}


def test_tool_mode_constants():
    assert vc.TOOL_SIZES == {"small": 60_000, "medium": 150_000, "large": 250_000}
    assert (vc.THREAD_GUARD_TOKENS, vc.ELIDE_CHARS, vc.ELIDE_HEAD, vc.ELIDE_TAIL) == (80_000, 4_000, 2_500, 1_000)


@pytest.mark.parametrize("size,numbers,target_1m", [
    ("small", SMALL, 0.24), ("medium", MEDIUM, 0.375), ("large", LARGE, 0.525),
    (None, LARGE, 0.525), (" Medium\n", MEDIUM, 0.375), ("LARGE", LARGE, 0.525),
])
def test_tool_numbers_for_the_three_words_and_the_default(size, numbers, target_1m):
    assert vc.tool_numbers(size) == numbers
    assert vc.tool_numbers(size, window=1_000_000) == {**numbers, "target": target_1m}


@pytest.mark.parametrize("size", ["180K", "180k", "180000", 180_000, " 180K "])
def test_tool_numbers_for_a_token_count(size):
    base_numbers = {"size": "180K", "budget": 180_000, "selection": 144_000, "ceiling": 270_000}
    assert vc.tool_numbers(size) == base_numbers
    assert vc.tool_numbers(size, window=1_000_000) == {**base_numbers, "target": 0.42}


@pytest.mark.parametrize("size,label,budget", [("30K", "30K", 30_000), ("30000", "30K", 30_000),
                                               ("300K", "300K", 300_000), (300_000, "300K", 300_000),
                                               ("123456", "123456", 123_456), ("250K", "250K", 250_000)])
def test_tool_numbers_bounds_are_inclusive_and_a_count_keeps_its_own_label(size, label, budget):
    numbers = vc.tool_numbers(size)
    assert (numbers["size"], numbers["budget"]) == (label, budget) and "target" not in numbers
    with_window = vc.tool_numbers(size, window=1_000_000)
    assert with_window["target"] == (numbers["ceiling"] + 150_000) / 1_000_000


@pytest.mark.parametrize("size", ["29999", "29K", "301K", "300001", "0", 29_999, 301_000, "huge", "", " ",
                                  "180M", "1.5K", "-180K", "+180K", "180 K", "180_000", "[ap:TZ75CF]",
                                  True, 180_000.0])
def test_tool_numbers_refuses_anything_else_naming_the_valid_forms(size):
    with pytest.raises(ValueError) as error:
        vc.tool_numbers(size)
    assert str(error.value) == (f"invalid size {size!r}: use small (60K), medium (150K), large (250K, the default), "
                                "or a token count from 30K to 300K, written 180K, 180k or 180000")


def _key(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def test_ordinary_keys_stay_byte_identical_beside_tool_mode():
    # Digests computed on main before tool mode: every stored account keeps its key, and POLICY stays.
    words = "Tell me more about that."
    assert vc.account_key(PROGRAM, None) == "cd521bbc7d0ebc6bdf161ad0cbc5e3947e7ddc9b8ca6e61b78dcf60a26a99928"
    assert vc.account_key(PROGRAM, words) == "744fac59f889ef71656fd88fefbac780a7dd97baf801ef87014889b27af87359"
    assert (vc.account_key(PROGRAM, words, thread=["k1", "k2"]) == vc.account_key(PROGRAM, words, ("k1", "k2"))
            == "892d37d9ce56cb27f2306d26451d41997b23f8d30e377ed276605cb7c3e68eef")
    assert vc.account_key(PROGRAM, "Où en est-on ? 雪") == "10d8bd0c13d8444d1419e2c3318bdda1ba16b58b98e85696c4604c565c199198"
    assert vc.account_key(PROGRAM, words, thread=["k1", "k2"], tools=False) == _key([PROGRAM, words, ["k1", "k2"]])
    assert vc.account_key(PROGRAM, words, tools=None) == vc.account_key(PROGRAM, words, thread=[], tools=False)


def test_tool_and_bypass_keys_are_distinct_from_ordinary_keys_and_from_each_other():
    words, offered = "Tell me more about that.", ["k1", "k2", "k3"]
    own = vc.account_key(PROGRAM, words, tools=True)
    selected = vc.account_key(PROGRAM, words, thread=["k2"], tools=True)
    bypass = vc.account_key(PROGRAM, words, thread={"all": offered}, tools=True)
    assert own == _key([PROGRAM, words, "tools"])
    assert selected == _key([PROGRAM, words, ["k2"], "tools"])
    assert bypass == _key([PROGRAM, words, {"all": offered}, "tools"])
    ordinary = {vc.account_key(PROGRAM, words), vc.account_key(PROGRAM, words, thread=["k2"]),
                vc.account_key(PROGRAM, words, thread=offered)}
    tool = {own, selected, bypass, vc.account_key(PROGRAM, words, thread=offered, tools=True)}
    assert len(ordinary) == 3 and len(tool) == 4 and not ordinary & tool
    assert (vc.account_key(PROGRAM, words, thread=[], tools=True) == vc.account_key(PROGRAM, words, thread=None, tools=True)
            == vc.account_key(PROGRAM, words, thread={"all": []}, tools=True) == own)
    assert (vc.account_key(PROGRAM, words, tools=vc.tool_numbers("small"))
            == vc.account_key(PROGRAM, words, tools=vc.tool_numbers("300K")) == own)
    assert vc.account_key(PROGRAM, words, thread={"all": ("k1", "k2", "k3")}, tools=True) == bypass
    with pytest.raises(ValueError, match="bypass thread"):
        vc.account_key(PROGRAM, words, thread={"related": ["k2"]}, tools=True)


@pytest.mark.parametrize("size", ["small", "medium", "large", "30K", "300K"])
def test_plan_build_with_a_tool_budget_always_gathers_and_names_its_job(size):
    budget = vc.tool_numbers(size)["budget"]
    for action in ({"kind": "focus"}, {"kind": "delta"}, {"kind": "full", "regather": True, "reason": "Explicit refresh."}):
        for estimated, route, job in ((1_000, "direct", "outside"), (budget, "direct", "outside"),
                                      (budget + 1, "gathered", "select"), (vc.CEILING_TOKENS * 2, "gathered", "select")):
            plan = vc.plan_build(action, estimated=estimated, base=base(), configuration=CONFIG,
                                 changes_estimated=10, now=NOW, budget=budget)
            assert (plan["kind"], plan["route"], plan["job"], plan["overBudget"]) == ("full", route, job, route == "gathered")
            assert (plan["estimatedTokens"], plan["budgetTokens"], plan["changesEstimatedTokens"]) == (estimated, budget, 10)
            assert plan["reason"].startswith("Tool mode: ") and ("over the budget" in plan["reason"]) == (route == "gathered")


def test_plan_build_without_a_budget_is_today_s_plan_byte_for_byte():
    # Pinned on main before tool mode: the sealed boom's plans gain no job and no budget.
    cases = [
        (dict(action={"kind": "focus"}, estimated=120_000, base={}, changes_estimated=None),
         '{"kind": "full", "route": "direct", "reason": "The whole packet fits the budget; the writer reads all of it '
         'with the question.", "overBudget": false, "estimatedTokens": 120000, "changesEstimatedTokens": null}'),
        (dict(action={"kind": "delta"}, estimated=vc.BUDGET_TOKENS + 1, base=base(), changes_estimated=40_000),
         '{"kind": "delta", "route": "gathered", "reason": "The packet is over the budget; the gatherer selects the '
         'evidence. A delta: the base account plus what the gatherer selects from the changes since it.", '
         '"overBudget": true, "estimatedTokens": 300001, "changesEstimatedTokens": 40000}'),
        (dict(action={"kind": "focus"}, estimated=900_000, base={}, changes_estimated=None),
         '{"kind": "full", "route": "gathered", "reason": "The packet is over the budget; the gatherer selects the '
         'evidence. There is no base account to build on; this is a full build.", "overBudget": true, '
         '"estimatedTokens": 900000, "changesEstimatedTokens": null}'),
    ]
    for params, expected in cases:
        action = params.pop("action")
        assert json.dumps(vc.plan_build(action, configuration=CONFIG, now=NOW, **params)) == expected
        assert json.dumps(vc.plan_build(action, configuration=CONFIG, now=NOW, budget=None, **params)) == expected
    with pytest.raises(TypeError):  # --research's forced gather is gone with it ([ap:GMOCN3] §12)
        vc.plan_build({"kind": "focus"}, estimated=5_000, base={}, configuration=CONFIG, now=NOW, forced=True)


# ----------------------------------------------------------------------------- follow-up candidates (pure)

def test_follow_up_key_adds_the_earlier_questions_in_order_and_zero_is_today_s_key():
    words = "Tell me more about that."
    today = hashlib.sha256(json.dumps([PROGRAM, words], ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    assert vc.account_key(PROGRAM, words) == vc.account_key(PROGRAM, words, thread=[]) == today
    assert vc.account_key(PROGRAM, words, thread=None) == today
    one, two = vc.account_key(PROGRAM, words, thread=["k1"]), vc.account_key(PROGRAM, words, thread=["k2"])
    assert len({today, one, two}) == 3
    assert vc.account_key(PROGRAM, words, thread=["k1", "k2"]) != vc.account_key(PROGRAM, words, thread=["k2", "k1"])
    assert vc.account_key(PROGRAM, None) == vc.account_key(PROGRAM, None, thread=[])


def test_earlier_questions_are_the_newest_ten_answered_questions_oldest_first():
    questions = [{"hint": f"Question {n}", "at": NOW - 1000 + n} for n in range(12)]
    rows = vc.earlier_questions(history({"hint": None, "at": NOW - 50}, *questions), "Same words")
    keys = [vc.account_key(PROGRAM, row["hint"]) for row in questions]
    assert [row["key"] for row in rows] == keys[2:]
    assert [row["hint"] for row in rows][:2] == ["Question 2", "Question 3"] and rows[-1]["at"] == NOW - 1000 + 11
    assert len(vc.earlier_questions(history(*questions), "Another")) == 10
    assert vc.earlier_questions({}, "Any") == []


def test_a_question_stored_standalone_joins_the_shared_history_like_any_other():
    """B1 ([ap:NO3P6I] §1.1, Dan: "no standalone mode"): a stored `standalone` mark no longer keeps a question out of
    the earlier questions; it is offered like any other."""
    dans, agents = {"hint": "Dan's question", "at": NOW - 20}, {"hint": "An agent's question", "at": NOW - 10, "standalone": True}
    found = history(dans, agents)
    assert [row["key"] for row in vc.earlier_questions(found, "Next")] == list(found)


def test_dans_own_newest_questions_join_the_window_when_more_than_ten_author_questions_crowd_them_out():
    manager = {"kind": "manager", "program": None, "own": False}
    dans = [{"hint": f"Dan's question {n}", "at": NOW - 2000 + n, "asker": manager} for n in range(5)]
    authors = [{"hint": f"Author question {n}", "at": NOW - 1000 + n, "promptAuthor": True} for n in range(12)]
    entries = history({"hint": None, "at": NOW - 3000}, *dans, *authors)
    rows = vc.earlier_questions(entries, "Following up on that: why?")
    dans_keys = [vc.account_key(PROGRAM, row["hint"]) for row in dans]
    author_keys = [vc.account_key(PROGRAM, row["hint"]) for row in authors]
    assert [row["key"] for row in rows] == dans_keys[2:] + author_keys[2:]
    assert [row["promptAuthor"] for row in rows] == [False] * 3 + [True] * 10
    assert len(rows) == vc.THREAD_WINDOW + vc.THREAD_HUMAN_RESERVE
    shuffled = dict(reversed(list(entries.items())))
    assert [row["key"] for row in vc.earlier_questions(shuffled, "Following up on that: why?")] == \
        dans_keys[2:] + author_keys[2:]
    late = {"hint": "Dan's late question", "at": NOW - 500, "asker": manager}
    entries.update(history(late))
    rows = vc.earlier_questions(entries, "Next?")
    assert [row["key"] for row in rows] == dans_keys[3:] + author_keys[3:] + [vc.account_key(PROGRAM, late["hint"])]
    assert vc.earlier_questions(entries, "Next?", reserve=0) == rows[2:]


def test_an_unmarked_history_is_dans_and_gives_exactly_the_newest_ten():
    rows = [{"hint": f"Question {n}", "at": NOW - 1000 + n} for n in range(14)]
    found = vc.earlier_questions(history(*rows), "Another")
    assert [row["key"] for row in found] == [vc.account_key(PROGRAM, row["hint"]) for row in rows[4:]]
    assert not any(row["promptAuthor"] for row in found)


def test_words_dan_asked_stay_his_when_a_prompt_author_asks_them_again():
    dans = {"hint": "What changed?", "at": NOW - 30, "asker": {"kind": "manager", "program": None, "own": False}}
    author = {"hint": "What changed?", "at": NOW - 10, "promptAuthor": True, "tools": True}
    alone = {"hint": "Only the author asked this", "at": NOW - 20, "promptAuthor": True}
    rows = vc.earlier_questions(history(dans, author, alone), "Next")
    assert [(row["hint"], row["promptAuthor"]) for row in rows] == [("Only the author asked this", True),
                                                                   ("What changed?", False)]
    assert vc.account_key(PROGRAM, dans["hint"]) not in [row["key"] for row in rows]


@pytest.mark.parametrize("asker, marker, expected", [
    (None, False, {"kind": "not_recorded"}),
    ({"kind": "manager", "program": None, "own": False}, False, None),
    ({"kind": "fork", "program": None, "own": False}, False, None),
    ({"kind": "unknown", "program": None, "own": False}, False, {"kind": "unknown"}),
    ({"kind": "conductor", "program": "[ap:PROGRM]", "own": True}, False, {"kind": "conductor", "own": True}),
    ({"kind": "worker", "program": "[ap:OTHER1]", "own": False}, False, {"kind": "worker", "own": False}),
    ({"kind": "helper", "program": None, "own": False}, False, {"kind": "helper"}),
    ({"kind": "session", "program": None, "own": False}, False, {"kind": "session"}),
    ({"kind": "inbox", "program": None, "own": False}, False, {"kind": "inbox"}),
    (None, True, {"kind": "prompt_author"}),
    ({"kind": "prompt_author", "program": "[ap:PROGRM]", "own": True}, True, {"kind": "prompt_author"}),
    ({"kind": "prompt_author", "program": "[ap:PROGRM]", "own": True}, False, None),
])
def test_who_asked_an_entry_is_dan_or_an_agent_by_its_asker_and_its_marker(asker, marker, expected):
    assert vc.agent_asker(asker, prompt_author=marker) == expected
    if not asker:
        assert vc.agent_asker(asker) == {"kind": "not_recorded"}
    elif asker["kind"] == "prompt_author":
        assert vc.agent_asker(asker) == {"kind": "prompt_author", "own": True}
    else:
        assert vc.agent_asker(asker) == expected


def test_agents_questions_are_marked_and_never_crowd_out_dans_own():
    manager = {"kind": "manager", "session": "cc-m", "runtime": "claude", "program": None, "own": False}
    fork = {"kind": "fork", "session": "cc-f", "runtime": "claude", "program": None, "own": False}
    dans = [{"hint": f"Dan's question {n}", "at": NOW - 2000 + n, "asker": manager if n % 2 else fork}
            for n in range(4)]
    conductor = {"kind": "conductor", "session": "cc-c", "runtime": "claude", "program": "[ap:PROGRM]", "own": True}
    worker = {"kind": "worker", "session": "ses_w", "runtime": "opencode", "program": "[ap:OTHER1]", "own": False}
    agents = [{"hint": f"Agent question {n}", "at": NOW - 1000 + n, "asker": conductor if n % 2 else worker}
              for n in range(11)]
    rows = vc.earlier_questions(history({"hint": None, "at": NOW - 3000}, *dans, *agents), "Following up on that: why?")
    dans_keys = [vc.account_key(PROGRAM, row["hint"]) for row in dans]
    agent_keys = [vc.account_key(PROGRAM, row["hint"]) for row in agents]
    assert [row["key"] for row in rows] == dans_keys[1:] + agent_keys[1:]
    assert [row["asker"] for row in rows[:3]] == [None] * 3 and not any(row["promptAuthor"] for row in rows)
    assert rows[3]["asker"] == {"kind": "conductor", "own": True} and rows[4]["asker"] == {"kind": "worker", "own": False}
    entries = history({"hint": None, "at": NOW - 3000}, *dans, *agents, {"hint": "Agent question 10", "at": NOW - 100, "asker": manager})
    again = {row["hint"]: row for row in vc.earlier_questions(entries, "Next?")}
    assert again["Agent question 10"]["asker"] is None


def test_earlier_questions_offer_one_candidate_per_words_the_newest_answer_of_either_mode():
    entries = history(
        {"hint": "Why did unit 3 change its approach?", "at": NOW - 900},
        {"hint": "Why did unit 3 change its approach?", "at": NOW - 100, "tools": True},
        {"hint": "What does the code do now?", "at": NOW - 800, "tools": True},
        {"hint": "What does the code do now?", "at": NOW - 200},
        {"hint": "Tell me more.", "at": NOW - 700, "thread": ["thread-a"]},
        {"hint": "Tell me more.", "at": NOW - 300, "thread": ["thread-b"]},
        {"hint": "And the tests?", "at": NOW - 600},
        {"hint": "Who decided?", "at": NOW - 650},
        {"hint": "Who decided?", "at": NOW - 40, "tools": True, "standalone": True},
        {"hint": "Next question", "at": NOW - 30, "tools": True},
        {"hint": "Next question", "at": NOW - 20},
    )
    assert len(entries) == 11
    rows = vc.earlier_questions(entries, "Next question")
    assert [row["hint"] for row in rows] == ["And the tests?", "Tell me more.", "What does the code do now?",
                                             "Why did unit 3 change its approach?", "Who decided?"]
    assert [row["at"] for row in rows] == [NOW - 600, NOW - 300, NOW - 200, NOW - 100, NOW - 40]
    assert rows[-2]["entry"]["mode"] == "tools" and rows[-3]["entry"]["mode"] == "summary"


def test_the_ten_earlier_questions_count_distinct_words():
    rows, keys = [], []
    for n in range(12):
        rows.append({"hint": f"Question {n}", "at": NOW - 1000 + 2 * n})
        rows.append({"hint": f"Question {n}", "at": NOW - 1000 + 2 * n + 1, "tools": True})
        keys.append(vc.account_key(PROGRAM, f"Question {n}", tools=True))
    found = vc.earlier_questions(history(*rows), "Another")
    assert [row["key"] for row in found] == keys[2:]
    assert [row["hint"] for row in found] == [f"Question {n}" for n in range(2, 12)]


# ----------------------------------------------------------------------------- gathering, threads, questions, blobs

def test_shared_packet_replacement_survives_scratch_deletion(cache):
    source = cache.scratch / "old-run" / "evidence.txt"
    source.parent.mkdir(parents=True)
    source.write_text("Actual rendered text, including 雪.\n", encoding="utf-8")
    cache.store_gathering({"text": source.read_text(encoding="utf-8"), "at": OLD, "servedHint": "Question A"})
    source.unlink()
    assert cache.load_gathering()["text"] == "Actual rendered text, including 雪.\n"
    cache.store_gathering({"text": "Replacement full gathering.\n", "at": OLD, "hint": "Question B", "mode": "research"})
    loaded = cache.load_gathering()
    assert loaded["text"] == "Replacement full gathering.\n" and loaded["hint"] == "Question B"
    assert (cache.directory / "gathering.md").read_text() == loaded["text"]
    assert "text" not in json.loads((cache.directory / "gathering.json").read_text())
    assert len(list(cache.directory.glob("gathering*"))) == 2


def test_partial_or_damaged_packet_cannot_be_presented_as_coherent(cache, monkeypatch):
    cache.store_gathering({"text": "A self-contained gathering.\n", "at": OLD})
    (cache.directory / "gathering.md").write_text("Different bytes.")
    assert cache.load_gathering() is None
    original = vc._publish_json

    def fail_metadata(path, value):
        if path.name == "gathering.json":
            raise OSError("Injected metadata write failure.")
        return original(path, value)

    monkeypatch.setattr(vc, "_publish_json", fail_metadata)
    with pytest.raises(OSError, match="metadata write"):
        cache.store_gathering({"text": "New text with no acknowledged metadata.", "at": OLD})
    assert cache.load_gathering() is None


def test_follow_up_decisions_are_kept_per_words_and_pruned_after_a_week(cache):
    cache.save_thread("old", {"candidates": ["a"], "related": []}, now=NOW - vc.IDLE_SECONDS - 1)
    cache.save_thread("words", {"candidates": ["a", "b"], "related": ["b"]}, now=NOW)
    assert cache.load_thread("words") == {"candidates": ["a", "b"], "related": ["b"], "at": NOW}
    assert cache.load_thread("old") is None and cache.load_thread("missing") is None


def test_a_program_locks_through_two_cache_handles(cache):
    other = vc.Cache(PROGRAM, cache.root, cache.scratch)
    with cache.lock():
        with pytest.raises(BlockingIOError):
            with other.lock(blocking=False):
                pytest.fail("A second program flock was admitted.")
        with other.lock("run-one", blocking=False):
            pass
    with other.lock(blocking=False):
        pass


def test_body_and_cut_blobs_are_atomic_verified_and_run_keyed(cache):
    body_path, body_sha = cache.write_body_blob("run-one", "THE ANSWER · café — ✅\n")
    assert Path(body_path).name == "run-one.md"
    assert hashlib.sha256(Path(body_path).read_bytes()).hexdigest() == body_sha
    assert cache.read_body_blob(body_path, body_sha) == "THE ANSWER · café — ✅\n"
    with pytest.raises(ValueError, match="body_sha256_mismatch"):
        cache.read_body_blob(body_path, "0" * 64)
    Path(body_path).write_text("Corrupted bytes.", encoding="utf-8")
    with pytest.raises(ValueError, match="body_sha256_mismatch"):
        cache.read_body_blob(body_path, body_sha)
    cut = {"nodes": {"one": {"fingerprint": "fixture", "modifiedAt": 100}}}
    cut_path, cut_sha = cache.write_cut_blob("run-one", cut)
    assert Path(cut_path).name == "run-one.cut.json"
    assert cache.read_cut_blob(cut_path, cut_sha) == cut
    with pytest.raises(ValueError, match="cut_sha256_mismatch"):
        cache.read_cut_blob(cut_path, "0" * 64)
    assert not list(cache.directory.glob("blobs/.*.tmp-*"))


def test_the_permanent_question_record_is_fsynced_and_never_swept(cache):
    record = vc.question_record(record="run-one", program=PROGRAM, key="key", question="Why?",
                                answer="Because.", asked_at=NOW - 10, answered_at=NOW,
                                asker={"kind": "manager"})
    cache.save_question(record)
    stored = cache.load_question("run-one")
    assert stored["answer"] == "Because." and stored["program"] == PROGRAM
    assert json.loads(cache.question_path("run-one").read_text())["runId"] == "run-one"
    assert cache.questions() == [stored] and cache.questions(limit=0) == [stored]
    assert cache.backfill_questions() == 0 and cache.ensure_question("key") is None
