"""Current parser contracts for the repaired operator-guide sections."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "docs" / "REFERENCE.md"


def _section(heading: str) -> str:
    text = REFERENCE.read_text(encoding="utf-8")
    return text.split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]


def test_reading_seat_examples_separate_assignment_from_generation_resume():
    text = _section("Read once, independent seat jobs")
    for obsolete in ("--pre-pass", "--extend", "--line", "sol-fast",
                     "resume RETURNED_BASE_ID --socket"):
        assert obsolete not in text
    assert "--agent AGENT --lead" in text
    assert "oc.sh steer --sid BASE_ID --writes --file F" in text
    assert "does not reassign the recorded socket" in text
    assert "no pre-pass-specific extension" in text


def test_seat_follow_up_reference_uses_real_room_and_input_contract():
    text = _section("Seat bases, follow-ups and live model preflight")
    for obsolete in ("--check-only", 'resume SID --socket', "fork a fresh seat past"):
        assert obsolete not in text
    assert "NO input" in text
    assert "OpenCode has no generation resume" in text
    assert "oc.sh room session SID --json" in text
    assert "not known" in text


def test_manager_fork_reference_names_conditional_boundary_and_title():
    text = _section("Manager forks")
    assert "OpenCode self-forks require" in text
    assert "`oc_self_fork`" in text
    assert "--before MESSAGE_ID" in text
    assert "--fork-self --title 'Short title'" in text


def test_pane_readme_describes_current_session_readers_and_known_ui_gap():
    text = (ROOT / "transcription-pane" / "README.md").read_text(encoding="utf-8")
    for obsolete in ("oc.sh unbog show --json", "oc_meta.places", "Meta's answers"):
        assert obsolete not in text
    assert "Room.open_sessions" in text
    assert "browser census consumer" in text
    assert "safeToSignIn" in text


def test_pane_readme_usage_and_boom_have_no_retired_build_flags():
    text = (ROOT / "transcription-pane" / "README.md").read_text(encoding="utf-8")
    assert "oc.sh usage --account LABEL --refresh" not in text
    assert "Automatic force reads use `--refresh-only`" not in text
    assert "carry `--no-chinese`" not in text
    assert "Boom.enqueue_run" in text
    assert "Program exclusions" in text


def test_manager_account_guide_has_current_login_and_usage_owners():
    text = (ROOT / "docs" / "claude-headless-manager.md").read_text(encoding="utf-8")
    for obsolete in ("claude_accounts setup-token", "use `setup-token LABEL`",
                     "`--refresh` remains", "`--refresh-only` forces",
                     "monthly fallback", "detached native zero-turn"):
        assert obsolete not in text
    assert "oc.sh claude_accounts login LABEL" in text
    assert "Room.login_watch_health" in text
    assert "annual credential admits no Claude start" in text
    assert "same token bytes" in text


def test_allocator_reference_uses_typed_queue_and_explicit_hold_inputs():
    text = _section("The allocator overlay")
    for obsolete in ("--queue-", "--keep-hold", "read-only `check`", "`normalize`",
                     "default to `resume`", "important, flexible", "retries a changed entry"):
        assert obsolete not in text
    assert "one-way display mirror" in text
    assert "--class CLASS --care-file C" in text
    assert '--why-file W --release RELEASE' in text
    assert "no verified launch or steer caller" in text
    assert "not recorded" in text


def test_reference_peek_and_freeze_examples_match_their_current_parsers():
    text = REFERENCE.read_text(encoding="utf-8")
    assert '--wait-steer "[ap:STEER]" --deadline' not in text
    assert '[--by WHO]' not in text
    assert "Room.open_state_watch" in text
    import oc_freeze
    parsed = oc_freeze.parser().parse_args(
        ["freeze", "[ap:PAGE]", "--basis", "accepted", "--basis-ref", "[ap:RESULT]"]
    )
    assert parsed.command == "freeze"
    assert not hasattr(parsed, "by")


def test_boom_reference_uses_recorded_exclusions_and_explicit_stage_options():
    text = REFERENCE.read_text(encoding="utf-8")
    for obsolete in (
        "OC_VIEW_NO_CHINESE", "NO_CHINESE_PROGRAMS", "**`--no-chinese`**",
        "`--research-agent`, `--no-chinese`", "OC_VIEW_RESEARCH_AGENT",
        "OC_VIEW_FIND_AGENT", "OC_VIEW_ANSWER_AGENT", "OC_VIEW_HELPER_AGENT",
        "OC_VIEW_COMBINER_MODEL", "an unknown agent warns and uses the default",
        "under `--no-chinese`", "`allocator pools` reads",
    ):
        assert obsolete not in text
    for current in (
        "Room.program(P).excluded_families", "--programless --exclusions FAMILIES",
        "read_stage_exclusions", "choose_boom_seat", "exclusions_not_recorded",
        "program-filtered App cast", "finder policy inheritance",
        "no automatic exclusion-policy inheritance",
    ):
        assert current in text


def test_find_reference_describes_fresh_search_without_a_reuse_cache():
    text = REFERENCE.read_text(encoding="utf-8")
    find = text.split("**Finding a program:", 1)[1].split("**One verbose boom", 1)[0]
    for obsolete in ("same\nquestion within the hour", "kept six hours", "swept\nafter seven days"):
        assert obsolete not in find
    for current in ("fresh", "no one-hour answer cache", "KEEP_RUNS", "programless",
                    "exclusions", "no environment override"):
        assert current in find


def test_host_manager_fork_reference_names_the_required_inline_title():
    text = (ROOT / "docs" / "claude-headless-host.md").read_text(encoding="utf-8")
    assert "Manager forks use `oc.sh seat quick --fork-self --title 'Short title'`" in text


def test_manager_guide_separates_operator_doors_from_attested_standing_jobs():
    text = (ROOT / "docs" / "claude-headless-manager.md").read_text(encoding="utf-8")
    assert "holder|hand-over|recover|stop|wait-on|check-in" not in text
    assert "job:oc-standing-recover" in text
    assert "not caller-run" in text
    assert "oc.sh seat quick --fork-self --title 'Short title'" in text


def test_manager_prompt_helper_examples_include_the_actual_socket():
    root = ROOT / "agents" / "prompts" / "overlays"
    claude = (root / "claude_manager_runtime.md").read_text(encoding="utf-8")
    agy = (root / "agy_manager_runtime.md").read_text(encoding="utf-8")
    assert 'oc.sh seat quick --socket "[ap:JOB]" --helper --no-wait' in claude
    assert 'oc.sh seat quick --agent AGENT --socket "[ap:JOB]"' in agy
