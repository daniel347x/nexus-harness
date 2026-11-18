"""The launch-time posture check for quick seats (oc_seat_posture): a stamp line always, a loud line with the next open
ladder seat when a seat's family reads hot or wall, and never a refusal or a raise (to-do [ap:43O459])."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_seat_posture as sp  # noqa: E402

FAMILIES = {"anthropic": "claude", "openai": "chatgpt", "kimi-code-plan-global": "kimi", "zai-coding-plan": "glm",
            "xai": "grok", "opencode-go": "go"}
LADDERS = {
    "conductor": {"preferred": ["kimi31-max"], "acceptable": ["opus55-xhigh", "sol61-xhigh"], "last_resort": ["grok47"]},
    "implementers": {"preferred": ["sol61-xhigh", "sol61-fast-xhigh"],
                     "acceptable": ["opus55-xhigh", "ghost-seat", "glm53sub-max"], "last_resort": ["grok47sub-high"]},
}
OPEN = {"claude": "on line", "chatgpt": "cold", "kimi": "on line", "glm": "cold", "grok": "cold"}
OPUS, SOL_FAST = "anthropic/claude-opus-5-5#xhigh", "openai/gpt-6.1-sol-fast#xhigh"


@pytest.fixture
def agents(tmp_path):
    d = tmp_path / "agents"
    d.mkdir()
    for name, model in {
        "kimi31-max": "kimi-code-plan-global/k3.1-pro#max", "opus55-xhigh": OPUS, "sol61-xhigh": "openai/gpt-6.1-sol#xhigh",
        "quick-sol61-xhigh": "openai/gpt-6.1-sol#xhigh", "quick-sol61-fast-xhigh": SOL_FAST,
        "grok47": "xai/grok-4.7#xhigh", "glm53sub-max": "zai-coding-plan/glm-5.3#max",
        "quick-glm53sub-max": "zai-coding-plan/glm-5.3#max", "grok47sub-high": "xai/grok-4.7#high",
        "quick-ds41go-flash": "opencode-go/deepseek-v4.1-flash#max",
    }.items():
        (d / f"{name}.md").write_text(f"---\ndescription: x\nmode: subagent\nmodel: {model}\n---\nbody\n", encoding="utf-8")
    return d


def lines(seats, agents, *, bands, ladders=LADDERS, flag="--agent"):
    return sp.posture_lines(seats, flag=flag, bands=bands, at="20:10 UTC", ladders=ladders, families=FAMILIES,
                            agents=agents)


def test_open_families_print_one_stamp_line_and_nothing_else(agents):
    out = lines([("conductor", "Conductor", OPUS), ("implementers", "worker", SOL_FAST)], agents, bands=OPEN)
    assert out == ["🎛️ posture 20:10 UTC · Conductor claude on line · worker chatgpt cold"]


def test_a_wall_conductor_names_the_next_open_conductor_seat_by_model_and_level(agents):
    out = lines([("conductor", "Conductor", OPUS)], agents, bands={**OPEN, "claude": "wall"}, flag="--worker")
    assert out[0] == "🎛️ posture 20:10 UTC · Conductor claude wall"
    assert len(out) == 2 and out[1].startswith("⚠️🎛️ the Conductor's subscription family claude reads WALL")
    assert "sol61-xhigh (--model openai/gpt-6.1-sol --variant xhigh)" in out[1]
    assert "kimi31-max" not in out[1]
    assert "never refuses" in out[1]


def test_quick_conductor_skips_kimi_even_when_it_is_the_only_open_family(agents):
    bands = {**OPEN, "claude": "hot", "chatgpt": "wall", "grok": "wall"}
    out = lines([("conductor", "Conductor", OPUS)], agents, bands=bands)
    assert "no open seat found" in out[1] and "kimi31-max" not in out[1]


def test_explicit_kimi_conductor_is_not_replaced_or_refused_by_posture(agents):
    out = lines([("conductor", "Conductor", "kimi-code-plan-global/k3.1-pro#max")], agents,
                bands={**OPEN, "kimi": "hot"})
    assert out[0] == "🎛️ posture 20:10 UTC · Conductor kimi hot"
    assert "opus55-xhigh" in out[1] and "Starting as asked" in out[1]


def test_a_hot_worker_skips_its_own_family_and_any_other_short_family(agents):
    bands = {**OPEN, "chatgpt": "hot", "claude": "wall"}
    out = lines([("implementers", "worker", SOL_FAST)], agents, bands=bands, flag="--worker")
    # sol61-* (chatgpt, hot) and opus55 (claude, wall) are skipped; ghost-seat has no agent file; GLM is open.
    assert "glm53sub-max (--worker quick-glm53sub-max)" in out[1]
    assert "HOT" in out[1]


def test_a_seat_with_only_a_quick_twin_still_resolves(agents):
    assert sp.seat_model("sol61-fast-xhigh", agents) == SOL_FAST
    assert sp.seat_model("ghost-seat", agents) is None


def test_no_open_seat_and_unreadable_ladders_are_said_plainly(agents):
    shut = {f: "wall" for f in ("claude", "chatgpt", "kimi", "glm", "grok")}
    out = lines([("conductor", "Conductor", OPUS)], agents, bands=shut)
    assert "no open seat found on the conductor ladder" in out[1]
    out = sp.posture_lines([("conductor", "Conductor", OPUS)], bands=shut, at="t", ladders={}, families=FAMILIES,
                           agents=agents)
    assert "is unreadable" in out[1]


def test_an_unmetered_or_unknown_family_never_warns(agents):
    out = lines([("implementers", "worker", "opencode-go/deepseek-v4.1-flash#max"),
                 ("implementers", "helper", "mystery/model")], agents, bands=OPEN)
    assert out == ["🎛️ posture 20:10 UTC · worker go unmetered · helper family unknown"]


def test_an_unreadable_posture_is_one_line_and_the_launch_goes_on(agents, monkeypatch):
    monkeypatch.delenv("OC_SEAT_POSTURE", raising=False)
    monkeypatch.setattr(sp, "read_bands", lambda: (None, None, "no reading within 25 s"))
    out = sp.posture_lines([("conductor", "Conductor", OPUS)], families=FAMILIES, agents=agents)
    assert out == ["🎛️ posture unreadable (no reading within 25 s): seats not checked against the allocator's bands. "
                   "Read `oc.sh posture` yourself if Claude or ChatGPT may be short."]


def test_a_failure_inside_the_check_never_raises(agents, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("bad ladder")
    monkeypatch.setattr(sp, "next_open", boom)
    out = lines([("conductor", "Conductor", OPUS)], agents, bands={**OPEN, "claude": "hot"})
    assert out == ["🎛️ posture check failed (bad ladder): seats not checked."]


def test_the_suite_switch_skips_the_live_check(agents):
    # conftest sets OC_SEAT_POSTURE=off: no quick launch under test reads the live usage database.
    assert sp.disabled()
    assert sp.posture_lines([("conductor", "Conductor", OPUS)], families=FAMILIES, agents=agents) == []


def test_read_bands_takes_each_familys_band_from_the_posture_json(tmp_path, monkeypatch):
    fake = tmp_path / "posture.py"
    report = {"at": "2026-11-18T20:10:00Z", "families": [{"family": "claude", "band": "hot"},
                                                         {"family": "chatgpt", "band": "cold"}]}
    fake.write_text(f"import json, sys\nassert '--no-view' in sys.argv and '--json' in sys.argv\n"
                    f"print(json.dumps({json.dumps(report)!s}))\n", encoding="utf-8")
    monkeypatch.setattr(sp, "POSTURE", fake)
    bands, at, why = sp.read_bands()
    assert (bands, at, why) == ({"claude": "hot", "chatgpt": "cold"}, "20:10 UTC", None)
    fake.write_text("import sys\nsys.stderr.write('database is locked\\n')\nsys.exit(3)\n", encoding="utf-8")
    assert sp.read_bands() == (None, None, "database is locked")


def test_cached_ladders_are_the_fallback_when_the_page_read_fails(tmp_path, monkeypatch):
    state = tmp_path / "allocator"
    state.mkdir()
    (state / "statements.json").write_text(json.dumps({"ladders": {"handle": "[ap:UM3CSW]",
                                                                   "block": {"seat_ladders": LADDERS}}}), encoding="utf-8")
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(state))
    import oc_common
    monkeypatch.setattr(oc_common, "run_bounded", lambda *_a, **_k: (_ for _ in ()).throw(TimeoutError()))
    ladders, source = sp.read_ladders()
    assert ladders == LADDERS and "cached copy" in source
