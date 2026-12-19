"""Focused regressions for caller-facing instructions; no command examples are executed."""
from pathlib import Path
from types import SimpleNamespace

import pytest


SCRIPTS = Path(__file__).resolve().parent


def test_manager_guide_does_not_claim_automatic_self_fork_reading_packets():
    source = (SCRIPTS.parent / "docs" / "claude-headless-manager.md").read_text(encoding="utf-8")
    text = source.split("**A job that rests on this conversation:", 1)[1].split(
        "An engage fork already at work", 1,
    )[0]
    assert "oc_fork_packet` gathers the fork's reading packets into its first message" not in text
    for current in (
        "declared read groups", "Manager self-fork:", "_start_self_fork",
        "does not invoke the collector", "automatic reading-packet integration remains unresolved",
        "fresh reads", "not a fresh policy or health observation",
    ):
        assert current in " ".join(text.split())


def test_reference_fork_reads_distinguishes_library_support_from_launch_delivery():
    source = (SCRIPTS.parent / "docs" / "REFERENCE.md").read_text(encoding="utf-8")
    text = " ".join(source.split("**Its reads**", 1)[1].split("**Its result.**", 1)[0].split())
    assert "the call gathers beside the start" not in text
    for current in ("declared library inventory", "_start_self_fork", "Manager self-fork:",
                    "Packet.save", "recorded created_at", "unresolved", "fresh reads"):
        assert current in text


def test_reference_fork_report_example_supplies_typed_identity_and_separates_mirror():
    source = (SCRIPTS.parent / "docs" / "REFERENCE.md").read_text(encoding="utf-8")
    text = " ".join(source.split("**Its result.**", 1)[1].split("**Finding it later.**", 1)[0].split())
    for current in (
        "--report-json REPORT_JSON", "--human-file HUMAN_FILE", "manager_session_num",
        "manager_session_id", "fork_kind", "route_kind", "existing receipt",
        "does not parse", "authored duty", "empty array", "commit precedes",
        "mirror failure", "automatic result-page creation", "unresolved",
    ):
        assert current in text
    assert "Before the first message the call makes" not in text
    assert "refused without it" not in text


def test_reference_fork_completion_uses_actual_input_ring_not_a_report_scanner():
    source = (SCRIPTS.parent / "docs" / "REFERENCE.md").read_text(encoding="utf-8")
    text = source.split("**Completion of the actual fork input**", 1)[-1].split(
        "A Manager self-fork runs through", 1,
    )[0]
    for obsolete in ("oc_seat.fork_wait", "launched_conductors", "idle-only Send",
                     "still running at `--max`"):
        assert obsolete not in text
    for current in ("actual first-input", "covered:", "Room", "not proof of success",
                    "no final-message parser", "unresolved", "no duplicate"):
        assert current in text


@pytest.mark.parametrize(
    "prefix",
    [
        "/** Interpret one I-15",
        "//   comment=Effect-native execute.before",
    ],
)
def test_relay_root_comment_examples_supply_the_chain_operand(prefix):
    import oc_room

    source = (SCRIPTS.parent / "plugins" / "relay-leg-guard.ts").read_text(encoding="utf-8")
    line = next(line for line in source.splitlines() if line.startswith(prefix))
    assert "oc.sh room relay roots --chain <id1,id2,...> --json" in line
    parsed = oc_room.parser().parse_args(
        ["relay", "roots", "--chain", "ses_example,ses_parent", "--json"],
    )
    assert parsed.chain == "ses_example,ses_parent"


@pytest.mark.parametrize("argv", [["--help"], ["--covers", "M-1", "--help"]])
def test_card_help_distinguishes_program_finish_from_input_coverage(argv, capsys):
    import oc_card

    with pytest.raises(SystemExit) as stopped:
        oc_card.main(argv)
    assert stopped.value.code == 0
    text = " ".join(capsys.readouterr().out.split()).lower()
    for wording in (
        "program lead", "--waiting", "while the program continues",
        "whole program is finished", "programs.stance", "stop-done", "role:inbox",
        "open, unpaused quick program", "no keep mark", "non-lead workers",
    ):
        assert wording in text


@pytest.mark.parametrize(
    "path",
    [
        "agents/prompts/conductor.md",
        "agents/prompts/worker_doctrine.md",
        "docs/program-cards.md",
        "docs/conductor-return-loop.md",
        "docs/memory.md",
        "docs/architecture/opc-session-lifecycle.md",
    ],
)
def test_shared_stop_teaching_separates_continuing_lead_from_finished_program(path):
    text = " ".join((SCRIPTS.parent / path).read_text(encoding="utf-8").split())
    assert "--waiting --covers" in text
    assert "while the program continues" in text
    assert "whole program" in text
    assert "stop-done" in text


@pytest.mark.parametrize("profile", ["opencode_conductor", "claude_conductor", "agy_conductor"])
def test_fresh_conductor_composition_keeps_program_finish_distinction(profile):
    import prompt_composer

    text = prompt_composer.compose(profile, strict=True)["text"]
    for wording in (
        "--waiting --covers", "while the program continues", "whole program is finished",
        "programs.stance", "stop-done", "role:inbox", "open, unpaused quick program",
        "no Keep mark", "Non-lead workers",
    ):
        assert wording in text


@pytest.mark.parametrize("path", ["oc_map_refresh.sh", "_oc_wsl_env.sh"])
def test_launcher_comments_name_current_wrappers(path):
    source = (SCRIPTS / path).read_text(encoding="utf-8")
    assert "oc_self_resume.sh" not in source


def test_history_restore_hints_keep_search_without_removed_show():
    source = (SCRIPTS / "history_trim.py").read_text(encoding="utf-8")
    assert "oc.sh history show" not in source
    assert source.count("oc.sh search") >= 2


def test_fork_packet_describes_saved_files_without_removed_command():
    source = (SCRIPTS / "oc_fork_packet.py").read_text(encoding="utf-8")
    assert "oc.sh seat fork-reads" not in source
    assert "saved files" in source


def test_check_in_hint_requires_caller_chosen_kind_and_file():
    import oc_standing

    body = oc_standing.CHECK_IN_BODY
    assert "--file F" in body
    assert "--rules" in body and "--writes" in body and "--asks" in body
    assert "choose" in body
    assert "--key check-in:<finding key>" in body


def test_launch_relay_hint_supplies_question_file():
    import oc_steer

    assert "oc.sh steer --manager --asks --file F" in oc_steer.RELAY_CLOSE


def test_guard_decision_and_answer_hints_name_required_inputs():
    from claude_headless import delete_guard as guard

    refusal = SimpleNamespace(kind="shell", code="default", piece="blocked delete", reason="review needed")
    message = guard._refusal_message(refusal)
    for token in ("--by-role ROLE", "--by-ref REF", "--reason-file F", "--apply <canonical_path>",
                  "oc.sh room answer M-<n> --file F"):
        assert token in message
    mismatch = guard.decision_mismatch_message(
        refusal, SimpleNamespace(reason="changed bytes", holder_evidence=None),
    )
    for token in ("--by-role ROLE", "--by-ref REF", "--reason-file F", "--apply <canonical_path>"):
        assert token in mismatch


@pytest.mark.parametrize("code", ["danger", "default"])
def test_guard_notice_answer_hint_has_target_and_file(code, monkeypatch):
    import oc_delete_guard

    bodies = []

    class CapturingMail:
        def __init__(self, store):
            pass

        def send(self, **kwargs):
            bodies.append(kwargs["body"])
            return {"id": 17, "sender": "test sender"}, True

    monkeypatch.setattr(oc_delete_guard, "Mail", CapturingMail)
    oc_delete_guard.send_denial_notice(
        object(), session="test session", call_id="test call", command_summary="blocked delete",
        refusal={"code": code, "reason": "review needed"}, cwd="/test", env={},
    )
    assert "oc.sh room answer M-<n> --file F" in bodies[0]
    if code == "default":
        for token in ("--by-role ROLE", "--by-ref REF", "--reason-file F", "--apply PATH"):
            assert token in bodies[0]


def test_preflight_null_lifecycle_hint_names_program_and_manager():
    import oc_preflight

    lines = []
    report = SimpleNamespace(
        bad=lambda label, text: lines.append((label, text)),
        ok=lambda *args: None,
    )
    room = SimpleNamespace(
        program=lambda *args, **kwargs: {
            "ok": True, "data": {"lifecycle": None, "excluded_families": []},
        },
        seat=lambda *args, **kwargs: {"ok": True, "data": {"status": "no_holder"}},
    )
    oc_preflight.check_program_room(report, "[ap:TEST01]", room=room)
    message = dict(lines)["program lifecycle"]
    assert 'oc.sh room reopen "[ap:TEST01]"' in message
    assert "Manager" in message
