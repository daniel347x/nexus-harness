"""The explicit Neon exclusion is independent of posture, ladders and program ownership."""
import pytest

import background_seat_policy as policy
import oc_backend
import oc_seat


@pytest.mark.parametrize("stamp", [
    {"standing_role": "inbox"}, {"standing_role": "allocator"}, {"standing_role": "watch"},
    {"row": "MGR_TOOL"}, {"row": "MGR_TOOL.finder"}, {"row": "MGR_TOOL.desk_report"},
    {"row": "HELPER.Manager tools and relays"},
    {"launcher": "oc_view.find"}, {"launcher": "oc_view.helper"},
    {"launcher": "oc_view.sealed"},
    {"launcher": "memory.claim-writer"}, {"role": "engine-daily"}, {"role": "boom finder"}, {"role": "background helper"},
])
@pytest.mark.parametrize("choice", [
    {"agent": "quick-neon-xhigh"}, {"model": "antigravity/gemini-4-neon#xhigh"},
    {"model": {"providerID": "antigravity", "id": "gemini-4-neon"}},
    {"agent": "quick-neon-high"}, {"model": "antigravity/gemini-4-neon#high"},
    {"model": "quick-neon-high"}, {"model": "neon-high"},
])
def test_all_background_stamps_refuse_native_alias_and_actual_model(stamp, choice, monkeypatch):
    monkeypatch.setenv("OC_SEAT_POSTURE", "off")
    with pytest.raises(ValueError, match="Neon is forbidden"):
        policy.check_launch(**choice, **stamp)


@pytest.mark.parametrize("choice", [
    {"agent": "quick-neon-high"}, {"model": "quick-neon-high"}, {"model": "neon-high"},
    {"model": "antigravity/gemini-4-neon#high"},
])
def test_neon_high_names_are_neon_for_the_exclusion_like_xhigh(choice):
    """Unit 2 Neon `high`: the `high` alias and its bare level name are Neon by alias lookup AND as bare model
    strings, exactly as `quick-neon-xhigh` / `neon-xhigh` are; a lookalike is not."""
    assert policy.is_neon(**choice) is True
    for xhigh in ({"agent": "quick-neon-xhigh"}, {"model": "quick-neon-xhigh"}, {"model": "neon-xhigh"}):
        assert policy.is_neon(**xhigh) is True
    assert policy.is_neon(model="quick-sol61-high") is False and policy.is_neon(model="neon-higher") is False


@pytest.mark.parametrize("model", [
    "kimi-code-plan-global/k3.1-pro", "openai/gpt-6.1-sol", "anthropic/claude-opus-5-5",
    "xai/grok-4.7", "opendesign/deepseek-v4.1-flash", "google/gemini-3.8-flash",
])
def test_every_non_neon_provider_remains_allowed(model):
    policy.check_launch(model=model, standing_role="allocator")


@pytest.mark.parametrize("alias", ["quick-neon-xhigh", "quick-neon-high"])
def test_ordinary_neon_workers_conductors_booms_optimizers_and_human_managers_remain_allowed(alias):
    for stamp in (
        {}, {"row": "IMPL.primary"}, {"standing_role": "conductor"}, {"standing_role": "primary"},
        {"row": "MGR_TOOL.boom"}, {"launcher": "oc_view.research"}, {"launcher": "oc_view.answer"},
        {"row": "MGR_TOOL.boom", "launcher": "oc_view.research"},
        {"row": "MGR_TOOL.boom", "launcher": "oc_view.answer"},
        {"role": "boom gatherer"}, {"role": "boom answerer"},
        {"row": "ANALYST.wallclock"}, {"row": "ANALYST.tower"}, {"row": "HELPER.Analysts"},
        {"role": "wall-clock optimizer"}, {"role": "wallclock optimizer"},
        {"role": "tower"}, {"role": "the tower"}, {"role": "fleet-optimizer"},
        {"launcher": "oc_optimizer.fleet"},
    ):
        policy.check_launch(agent=alias, **stamp)


@pytest.mark.parametrize("start", [oc_seat.start_quick, oc_seat.start_quick_agy])
def test_shared_native_start_refuses_before_any_host_or_first_input(start, monkeypatch):
    monkeypatch.setattr(oc_seat.oc_agy, "connect", lambda **kw: pytest.fail("host contact"))
    monkeypatch.setattr(oc_seat, "record_first_input", lambda *a, **kw: pytest.fail("first-input write"))
    with pytest.raises(oc_backend.SeatError, match="Neon is forbidden"):
        start(agent="quick-neon-xhigh", socket="[ap:BG0001]", row="MGR_TOOL.finder")


@pytest.mark.parametrize("kind", ["proxy", "claim-writer", "engine-daily"])
def test_other_memory_launchers_refuse_neon_before_any_effect(tmp_path, kind):
    from memory.seats import start_seat
    with pytest.raises(oc_backend.SeatError, match="Neon is forbidden"):
        start_seat(kind, tmp_path, "A test prompt", model="antigravity/gemini-4-neon",
                    effort="xhigh", context_target=0.3)


@pytest.mark.parametrize("agent", ["quick-neon-xhigh", "quick-neon-high"])
def test_only_the_exact_memory_desk_launcher_is_exempt(agent):
    import oc_stamp
    from engine.meta import vocab
    policy.check_launch(agent=agent, launcher="memory.desk", row="MGR_TOOL", role="desk")
    stamp, _ = oc_stamp.launch_stamp(launcher="memory.desk", row="MGR_TOOL", row_by="default")
    labels, _ = vocab.antigravity(vocab.Start("desk", stamp), memory_role="desk")
    policy.check_record({"agent": agent, "labels": labels})
    for launcher in ("memory.proxy", "memory.claim-writer", "memory.engine-daily", "memory.desk.extra"):
        with pytest.raises(ValueError, match="Neon is forbidden"):
            policy.check_launch(agent=agent, launcher=launcher, row="MGR_TOOL", role="desk")
    with pytest.raises(ValueError, match="Neon is forbidden"):
        policy.check_launch(agent=agent, role="desk", row="MGR_TOOL")


def test_standing_adoption_and_explicit_override_refuse_before_page_or_commit():
    from engine.seats import Seats, load
    from engine.store import Store
    seats = Seats(Store.memory(), load())
    for role in ("allocator", "inbox", "watch"):
        with pytest.raises(ValueError, match="Neon is forbidden"):
            seats.hand_over(role, to="agy-11111111-2222-4333-8444-555555555555", title="Watch test")
        assert seats.holder(role) is None
    with pytest.raises(ValueError, match="Neon is forbidden"):
        seats.hand_over("allocator", agent="quick-neon-xhigh")


@pytest.mark.parametrize("role, environment", [
    ("gatherer", "OC_VIEW_RESEARCH_AGENT"), ("answerer", "OC_VIEW_ANSWER_AGENT"),
])
def test_boom_gatherer_and_answerer_allow_neon_overrides_and_ladder_rungs(role, environment, monkeypatch):
    import oc_view_research as research
    import oc_view_answer as answering
    assert research.seat_choices(role, "quick-neon-xhigh", reading=({}, {}))[0] == "quick-neon-xhigh"
    monkeypatch.setenv(environment, "quick-neon-xhigh")
    assert research.seat_choices(role, reading=({}, {}))[0] == "quick-neon-xhigh"
    monkeypatch.delenv(environment)
    ladder = research.BOOM_ROLES[role][0]
    choices = research.seat_choices(role, reading=({}, {
        ladder: {"preferred": ["neon-xhigh", "sol61-xhigh"]}}))
    assert choices == ["quick-neon-xhigh", "quick-sol61-xhigh"]
    if role == "answerer":
        assert answering.answer_agent_choice("quick-neon-xhigh") == "quick-neon-xhigh"


def test_boom_finder_overrides_and_helpers_ladder_still_exclude_neon(monkeypatch):
    import oc_view_research as research
    with pytest.raises(research.ResearchError, match="Neon is forbidden"):
        research.seat_choices("finder", "quick-neon-xhigh", reading=({}, {}))
    monkeypatch.setenv("OC_VIEW_FIND_AGENT", "quick-neon-xhigh")
    with pytest.raises(research.ResearchError, match="Neon is forbidden"):
        research.seat_choices("finder", reading=({}, {}))
    monkeypatch.delenv("OC_VIEW_FIND_AGENT")
    choices = research.seat_choices("finder", reading=({}, {
        "helpers": {"preferred": ["neon-xhigh", "sol61-xhigh"], "last_resort": ["neon-xhigh"]}}))
    assert choices == ["quick-sol61-xhigh"]


def test_boom_helper_override_refuses_neon(monkeypatch):
    import oc_view_research as research
    with pytest.raises(research.ResearchError, match="Neon is forbidden"):
        research.helper_agent_choice("quick-neon-xhigh")
    monkeypatch.setenv("OC_VIEW_HELPER_AGENT", "quick-neon-xhigh")
    with pytest.raises(research.ResearchError, match="Neon is forbidden"):
        research.helper_agent_choice()


def test_an_explicit_non_neon_choice_is_not_refused_because_of_an_unused_neon_environment(monkeypatch):
    import oc_view_research as research
    import oc_view_answer as answering
    for role in ("gatherer", "answerer", "finder"):
        monkeypatch.setenv(research.BOOM_ROLES[role][2], "quick-neon-xhigh")
        choices = research.seat_choices(role, "quick-sol61-xhigh", reading=({}, {}))
        assert choices[0] == "quick-sol61-xhigh"
    assert answering.answer_agent_choice("quick-sol61-xhigh") == "quick-sol61-xhigh"
    monkeypatch.setenv("OC_VIEW_HELPER_AGENT", "quick-neon-xhigh")
    assert research.helper_agent_choice("quick-sol61-xhigh") == "quick-sol61-xhigh"


def test_background_parent_cannot_hide_its_policy_with_a_child_row(monkeypatch):
    monkeypatch.setattr(oc_seat, "quick_parent", lambda handle: ("ses_background_parent", None))
    monkeypatch.setitem(oc_seat._BACKGROUND_PARENTS, "ses_background_parent", "Desk")
    monkeypatch.setattr(oc_seat, "helper_seat", lambda agent, **kw: (agent, None, None))
    with pytest.raises(oc_backend.SeatError, match="Neon is forbidden"):
        oc_seat.start_quick(agent="quick-neon-xhigh", socket="[ap:BG0001]",
                            parent_seat="ses_background_parent", row="IMPL.primary")


@pytest.mark.parametrize("operation", ["resume", "load"])
def test_old_standing_native_records_cannot_create_new_generations(operation, monkeypatch):
    import oc_agy
    class Host:
        health = {"antigravity_operations": ["resume", "load"], "antigravity_native_resume": 1,
                  "antigravity_native_load": 1}
        def call(self, *args, **kwargs):
            assert kwargs["operation"] == "state", "No mutation may reach the host"
            return {"execution_id": "agy-fixture", "labels": {"standing_role": "allocator"}}
    with pytest.raises(oc_backend.SeatError, match="Neon is forbidden"):
        getattr(oc_agy, operation)(Host(), "agy-fixture")


def test_a_retained_background_source_cannot_be_forked_into_an_unstamped_neon_child():
    import oc_agy
    class Host:
        health = {"antigravity_operations": ["fork"], "antigravity_native_fork": 1}
        def call(self, *args, **kwargs):
            assert kwargs["operation"] == "state", "No fork may reach the host"
            return {"execution_id": "agy-fixture", "labels": {"standing_role": "allocator"}}
    with pytest.raises(oc_backend.SeatError, match="Neon is forbidden"):
        oc_agy.fork(Host(), "agy-fixture", host_uuid="11111111-2222-4333-8444-555555555555")


def test_legacy_standing_lifetime_stamp_alone_is_enough_to_refuse_a_new_generation():
    with pytest.raises(ValueError, match="Neon is forbidden"):
        policy.check_record({"labels": {"lifetime_class": "standing", "kind": "seat"}})


@pytest.mark.parametrize("role", [
    "INBOX_AGENT", "ALLOCATOR_AGENT", "desk-proxy", "claim-writer", "delete-reviewer",
])
def test_legacy_background_role_spellings_do_not_restore_neon(role):
    with pytest.raises(ValueError, match="Neon is forbidden"):
        policy.check_launch(model="antigravity/gemini-4-neon", role=role)
