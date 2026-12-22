"""WO-7 forcing checks for transcription-pane/static/help-content.js.

Verifies that:
1. Zero retired ask polling or Cut 1 answer-checker flags/phrases remain in help-content.js.
2. Every `oc.sh ask ...` invocation printed anywhere in help-content.js (evaluated as real JS
   data) parses cleanly against `scripts/oc_ask.py::build_parser()`.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory

import pytest

PANE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PANE_DIR.parent
HELP_CONTENT = PANE_DIR / "static" / "help-content.js"
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import oc_ask  # noqa: E402

BANNED_RE = re.compile(r"when-idle|check-answer|check-model|answer checker", re.IGNORECASE)
ASK_CMD_RE = re.compile(r"oc\.sh ask(?:\s+[^\n`'\"]+?(?=\s*(?:<<|\s·|\)|`|$)))?")


def _load_help_strings(*, entry_id: str | None = None) -> list[str]:
    script = f"""
const fs = require('node:fs');
const vm = require('node:vm');
const sandbox = {{ globalThis: null, window: null }};
sandbox.globalThis = sandbox;
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync({json.dumps(str(HELP_CONTENT))}, 'utf8'), sandbox);
const entryId = {json.dumps(entry_id)};
const scope = entryId === null ? sandbox.opcHelpContent : sandbox.opcHelpContent.tabs.find(tab => tab.id === entryId) || sandbox.opcHelpContent.tabs
  .flatMap(tab => tab.sections || [])
  .flatMap(section => [section, ...(section.items || [])])
  .find(item => item.id === entryId);
if (!scope) throw new Error('Help entry not found: ' + entryId);
const out = [];
(function walk(v) {{
  if (typeof v === 'string') out.push(v);
  else if (Array.isArray(v)) v.forEach(walk);
  else if (v && typeof v === 'object') Object.values(v).forEach(walk);
}})(scope);
console.log(JSON.stringify(out));
"""
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=15)
    return json.loads(proc.stdout)


def test_jobs_help_has_no_native_manager_quick_entry():
    strings = _load_help_strings(entry_id="kinds")
    assert "subagent" not in strings
    assert "quick-worker" in strings
    assert "fork" in strings


def test_doorbell_lead_does_not_teach_a_native_subagent_route():
    strings = _load_help_strings(entry_id="doorbells")
    lead = next(text for text in strings if text.startswith("A [[doorbell]]"))
    assert "native subagent" not in lead
    assert "actual input M number" in lead


def test_doorbell_rows_do_not_offer_manager_quick_completion():
    strings = _load_help_strings(entry_id="doorbells")
    assert not any("manager-quick" in text for text in strings)
    assert any("oc.sh seat quick --fork-self" in text for text in strings)


def test_finished_agent_edge_does_not_teach_a_manager_quick_exception():
    strings = _load_help_strings(entry_id="edges")
    value = strings[strings.index("Asking an agent that finished long ago") + 1]
    assert "manager-quick" not in value
    assert "[[trimmed]]" in value


def test_glossary_does_not_offer_the_native_subagent_job():
    strings = _load_help_strings()
    assert "Subagent" not in strings
    assert "Quick worker" in strings
    assert "Fork" in strings


def test_prepass_shapes_do_not_promise_a_warm_first_call():
    text = " ".join(_load_help_strings(entry_id="shapes"))
    for obsolete in ("starts warm", "starts its job warm", "warm from its first call"):
        assert obsolete not in text
    assert "cache reuse is measured" in text


def test_prepass_shape_reading_row_is_not_a_one_time_billing_guarantee():
    strings = _load_help_strings(entry_id="ps-heavy")
    value = strings[strings.index("The reading") + 2]
    assert "Paid once" not in value
    assert "not a one-time billing guarantee" in value


def test_conductor_prepass_help_separates_inherited_background_from_cache_warmth():
    text = " ".join(_load_help_strings(entry_id="cd-prompts"))
    for obsolete in ("does not start cold each time", "every prompt author start warm"):
        assert obsolete not in text
    for current in ("not a guaranteed warm cache", "actual first-new-call usage",
                    "current inputs", "already-read background"):
        assert current in text


def test_author_fork_help_describes_short_input_and_live_socket_authority():
    text = " ".join(_load_help_strings(entry_id="cd-p-fork"))
    for obsolete in ("The note is included in the message", "fork_claude_prompt",
                     "--- your socket's note, as of your start ---"):
        assert obsolete not in text
    for current in ("Fork of BASE_SESSION_ID (worker) for socket [ap:AUTHOR]",
                    "not pasted into the input", "read the current socket",
                    "cmd_fork", "background, not authority"):
        assert current in text


def test_author_fork_help_retains_the_session_for_same_job_corrections():
    strings = _load_help_strings(entry_id="cd-p-fork")
    command = next(text for text in strings if text.startswith("oc_seat.sh fork --base"))
    assert "--keep-open" in command
    assert any("actual Room session" in text for text in strings)


def test_shape_author_command_retains_the_expected_readiness_correction_session():
    strings = _load_help_strings(entry_id="ps-f-author")
    command = next(text for text in strings if text.startswith("oc.sh seat fork --base"))
    assert "--keep-open" in command


def test_same_worker_help_keeps_current_reads_and_cache_evidence_explicit():
    text = " ".join(_load_help_strings(entry_id="cd-next"))
    for obsolete in ("No warm-up, and nothing read twice", "and nothing is read twice"):
        assert obsolete not in text
    for current in ("current assigned inputs", "actual native usage",
                    "not a cache-hit guarantee", "already-read background"):
        assert current in text


def test_fresh_worker_help_names_current_quick_input_and_separate_socket_prompt():
    text = " ".join(_load_help_strings(entry_id="cd-n-fresh"))
    for obsolete in ("One fixed message", "`quick_prompt`"):
        assert obsolete not in text
    for current in ("cmd_quick", "explicit --map", "current socket",
                    "not automatically projected", "actual loaded instructions"):
        assert current in text


@pytest.mark.parametrize("entry_id", ["ps-f-helpers", "ps-r-arm"])
def test_helper_shape_uses_pool_choice_not_a_fixed_go_default(entry_id):
    text = " ".join(_load_help_strings(entry_id=entry_id))
    assert "room left at start" in text
    assert "company-facing" in text
    assert "outage order" in text
    assert "DeepSeek V4.1 Flash · max, on Go" not in text


def test_cast_glossary_distinguishes_subscription_pools_from_outage_order():
    strings = _load_help_strings()
    value = strings[strings.index("CAST") + 1]
    assert "four DeepSeek subscription pools" in value
    assert "room left at start" in value
    assert "separate outage order" in value
    assert "where DeepSeek may implement" in value


def test_helper_help_distinguishes_agent_request_from_fixed_pool_model():
    strings = _load_help_strings(entry_id="ps-f-helpers")
    assert "Pool request" in strings
    value = strings[strings.index("Pool request") + 1]
    assert "--agent quick-ds41go-flash" in value
    assert "--model" in value
    assert "config/agents.toml" in value
    assert "not a universally required flag" in value
    assert "not a successful-start receipt" in value


def test_deepseek_glossary_uses_pool_choice_without_cutting_implementer_policy():
    strings = _load_help_strings()
    value = next(text for text in strings if text.startswith("DeepSeek V4.1 Flash, a cheap Chinese model"))
    assert "four subscription pools" in value
    assert "room left at start" in value
    assert "outage order" in value
    assert "Go plan first" not in value
    assert "in a relay series or in a program you name for it" in value
    assert "never in a company-facing program" in value


def test_implementer_between_legs_requires_assignment_not_generation_resume():
    strings = _load_help_strings(entry_id="ps-f-impl")
    value = strings[strings.index("Between legs") + 1]
    assert "Mail follow-up" in value
    assert "actual Room session and context" in value
    assert "Native generation resume sends no assignment" in value
    assert "[ap:4OHHH0]" in value
    for choice in ("fresh author fork", "fresh pre-pass", "full seat", "consolidator"):
        assert choice in value


def test_allocator_seed_ask_names_question_input_and_read_only_wait_budget():
    strings = _load_help_strings(entry_id="al-answer")
    command = next(text for text in strings if text.startswith("oc.sh ask "))
    assert "--file F" in command
    args = oc_ask.build_parser().parse_args(shlex.split(command)[2:])
    assert args.file == "F"
    assert args.wait is False
    assert args.max == 540
    text = " ".join(strings)
    assert "default stdin" in text
    assert "read-only observation budget" in text
    assert "actual allocator session id" in text


@pytest.mark.parametrize("entry_id", ["ps-f-conductor", "ps-r-conductor"])
def test_conductor_shapes_use_current_program_cast_and_room_ladder(entry_id):
    strings = _load_help_strings(entry_id=entry_id)
    assert not any("Kimi K3.1 Pro · max first" in text for text in strings)
    for current in ("authorized Conductor cast", "current Room `conductor` ladder",
                    "exclusions", "allocator closures", "selected request"):
        assert any(current in text for text in strings)


def test_relay_conductor_shape_keeps_the_critical_program_policy():
    strings = _load_help_strings(entry_id="ps-r-conductor")
    assert any("critical program" in text and "Claude" in text for text in strings)
    assert any("only: [opus55-xhigh]" in text for text in strings)


def test_relay_conductor_care_setting_is_not_an_enforcement_receipt():
    text = " ".join(_load_help_strings(entry_id="ps-r-conductor"))
    assert "preferred Conductor is Kimi alone" not in text
    assert "not proof that this authored restriction was enforced" in text
    assert "careful" in text


def test_shape_clock_support_is_frontier_whole_program_work():
    strings = _load_help_strings(entry_id="ps-f-test")
    assert "Wall-clock optimizer" in strings
    text = " ".join(strings)
    for current in ("wallclock_optimizers", "frontier", "every few hours",
                    "tests and fixtures", "reading", "hand-overs", "audits"):
        assert current in text
    assert "test_sidecars" not in text
    assert "DeepSeek V4.1 Flash · max, on Go, first" not in text


def test_clock_glossary_keeps_old_display_names_without_the_cheap_sidecar_policy():
    strings = _load_help_strings()
    assert any(text.startswith("A frontier clock-mode seat") for text in strings)
    value = next(text for text in strings if text.startswith("A frontier clock-mode seat"))
    assert "tests and fixtures" in value
    assert "whole program" in value
    assert "every few hours" in value
    assert "test analyst" in strings
    assert "test sidecar" in strings
    assert "test_sidecars" not in " ".join(strings)


def test_tool_answerer_help_uses_live_stage_choice_not_a_fixed_model_default():
    strings = _load_help_strings(entry_id="tool-mode")
    value = next(text for text in strings if text.startswith("- **The [[answering agent]]**"))
    assert "Claude Opus 5.5 at xhigh by default" not in value
    for current in ("choose_boom_seat", "current `boom_answerers` role", "--answer-agent", "request"):
        assert current in value


def test_boom_stage_answerer_help_uses_live_stage_choice_not_a_fixed_model_default():
    strings = _load_help_strings(entry_id="boom-stages")
    value = next(text for text in strings if text.startswith("One [[answering agent]]"))
    assert "Claude Opus 5.5 at xhigh by default" not in value
    for current in ("choose_boom_seat", "current `boom_answerers` role", "--answer-agent", "request"):
        assert current in value


def test_answerer_glossary_uses_live_stage_choice_not_a_fixed_model_default():
    strings = _load_help_strings()
    value = strings[strings.index("Answering agent") + 1]
    assert "Claude Opus 5.5 at xhigh by default" not in value
    for current in ("choose_boom_seat", "current `boom_answerers` role", "--answer-agent", "request"):
        assert current in value


def test_tool_stage_lifecycle_help_does_not_promise_frozen_choices_or_same_seat_nudges():
    strings = _load_help_strings(entry_id="tool-mode")
    value = next(text for text in strings if text.startswith("- Seat lifecycle"))
    for retired in ("seats are chosen once up front", "clean missing deliverable nudges the same seat", "97%"):
        assert retired not in value
    for current in ("run_stage_seat", "one selected choice", "existing dispatcher", "Room",
                    "attempt's deliverable", "One attempt per run", "no second seat",
                    "same-seat completion nudge", "model replay"):
        assert current in value


def test_boom_glossary_removes_cut_pipeline_terms():
    strings = _load_help_strings()
    for term in ("Gatherer", "Thread", "Delta", "Manifest", "Dossier", "Ceiling", "Inline packet"):
        assert term not in strings


def test_app_boom_help_describes_only_saved_reads():
    strings = _load_help_strings(entry_id="boom-pane")
    value = "\n".join(strings)
    for current in ("read-only", "Fetch the latest", "cannot initiate generation", "record.answer",
                    "Boom.touch", "Source and publication ages"):
        assert current in value
    for retired in ("The cast list", "Ask a new question", "Run a new standing account", "boom-question.js"):
        assert retired not in value


def test_app_boom_read_help_names_direct_room_program_reads():
    strings = _load_help_strings(entry_id="boom-pane")
    value = strings[strings.index("How it runs") + 1]
    assert 'oc.sh view --json -v "[ap:PROG]"' not in value
    for current in ("list", "oc.sh view --json", "Room", "stored standing account", "verified"):
        assert current in value


def test_app_boom_fetch_help_does_not_promise_a_ten_minute_server_cache():
    strings = _load_help_strings(entry_id="boom-pane")
    assert "The server keeps a program’s payload for 10 minutes" not in "\n".join(strings)
    value = next(text for text in strings if text.startswith("- The browser keeps"))
    for current in ("last-good payloads", "Fetch the latest", "Room", "each read", "not a ten-minute"):
        assert current in value


def test_app_boom_open_help_distinguishes_reads_from_deliberate_enqueue():
    strings = _load_help_strings(entry_id="boom-pane")
    value = next(text for text in strings if text.startswith("- Opening a program"))
    assert "can start a background build" not in value
    for current in ("stored standing account", "does not enqueue", "Boom.touch", "reported"):
        assert current in value


def test_asked_help_uses_current_count_and_normalized_preview():
    strings = _load_help_strings(entry_id="asked")
    operands = strings[strings.index("The prompt goes in") + 1]
    output = strings[strings.index("What comes back") + 1]
    assert "30 by default" not in operands
    for current in ("10 by default", "--limit 0", "--all", "answered"):
        assert current in operands
    assert "first 160 characters" not in output
    assert "100 normalized characters" in output
    assert "newest answered first" in output


def test_asked_help_keeps_compact_asker_and_optional_node_shapes():
    strings = _load_help_strings(entry_id="asked")
    output = strings[strings.index("What comes back") + 1]
    assert "‹who asked› ‹session›" not in output
    for current in ("asker label", "omits the session id", "first recorded node", "no node"):
        assert current in output
    summary = next(text for text in strings if text.startswith("One row per stored answered question"))
    assert "first recorded node or `no node`" in summary


def test_asked_help_describes_verified_reading_without_backfill_or_timing_promise():
    text = "\n".join(_load_help_strings(entry_id="asked"))
    assert "first history read fills in" not in text
    assert "Seconds." not in text
    for current in ("stored answered questions", "not submitted or pending questions",
                    "Room.resolve_boom_program", "Cache.questions", "load_question",
                    "does not create missing historical records"):
        assert current in text
    overview = "\n".join(_load_help_strings(entry_id="questions"))
    assert "lists every question asked about a program, by anyone" not in overview


def test_answer_help_distinguishes_question_record_and_standing_body():
    strings = _load_help_strings(entry_id="answer")
    output = strings[strings.index("What comes back") + 1]
    for current in ("stored question record", "standing account", "verified body",
                    "400 lines", "250 head", "100 tail", "whole-answer locator",
                    "JSON does not apply this text crop"):
        assert current in output
    assert "Room.boom_answer" in "\n".join(strings)


def test_tool_mode_storage_help_separates_permanent_answers_from_retention_layers():
    strings = _load_help_strings(entry_id="tool-mode")
    field = strings[strings.index("The long answer lives") + 1]
    assert "lists every question asked" not in field
    assert "What it was built from ages out after seven idle days" not in field
    for current in ("stored answered questions", "permanent question record",
                    "Seven-day idle", "30-day terminal-run", "configured detail", "not one expiry"):
        assert current in field


def test_asked_storage_help_does_not_turn_source_material_into_one_idle_clock():
    strings = _load_help_strings(entry_id="asked")
    field = next(text for text in strings if text.startswith("- The records live under"))
    assert "What an answer was built from still ages out after seven idle days" not in field
    for current in ("permanent history", "account bodies",
                    "run rows", "detail", "different retention selections"):
        assert current in field


def test_boom_cache_glossary_names_sqlite_authority_and_current_retention_owner():
    strings = _load_help_strings()
    field = strings[strings.index("Boom cache") + 1]
    assert "Where the boom keeps its accounts, on disk" not in field
    for current in ("SQLite", "immutable content", "Boom.drive_step",
                    "seven-day idle", "30-day terminal-run", "boom_detail_retention_s",
                    "permanent question", "not a blanket all-program hold"):
        assert current in field


def test_no_summary_card_help_uses_the_shared_room_projection():
    strings = _load_help_strings(entry_id="no-summary-boom")
    text = "\n".join(strings)
    assert "It has four short fields" not in text
    assert "already built into every program" not in text
    for current in ("ProgramCards.load", "render_note", "retained prose",
                    "open typed Owed", "report provenance", "no card"):
        assert current in text
    assert "warns past 700 characters" in text
    assert "refuses past 1,400" in text


def test_no_summary_records_help_does_not_read_invocation_briefs_from_root_notes():
    strings = _load_help_strings(entry_id="no-summary-boom")
    field = strings[strings.index("What it shows") + 1]
    assert "unknown` when the root note is too big" not in field
    assert "the newest Briefs" not in field
    for current in ("Room.program", "Room.seat", "Room.reports",
                    "not recorded", "invocation reading set"):
        assert current in field


def test_no_summary_source_help_names_room_readers_not_private_status_stores():
    strings = _load_help_strings(entry_id="no-summary-boom")
    field = strings[strings.index("Where it comes from") + 1]
    assert "local Card, seal and star stores" not in field
    assert "one read of each shown program's root note" not in field
    for current in ("read_program_records", "program_records", "ProgramCards.load",
                    "native conversation readers", "not a root-note scan"):
        assert current in field


def test_no_summary_help_distinguishes_single_and_compact_expansion():
    strings = _load_help_strings(entry_id="no-summary-boom")
    field = strings[strings.index("What it shows") + 1]
    for current in ("at least three running programs", "every collected program",
                    "Single-program", "Compact", "two selected messages",
                    "eight other busy sessions", "four"):
        assert current in field
    output = strings[strings.index("What comes back") + 1]
    for current in ("Single-program", "350 characters at each end", "700 and 900",
                    "Compact", "two selected current messages", "160 and 100",
                    "four other busy sessions"):
        assert current in output


def test_no_summary_help_keeps_named_scope_and_avoids_fixed_size_or_time_promises():
    text = "\n".join(_load_help_strings(entry_id="no-summary-boom"))
    for obsolete in ("--no-summary` needs `-v` to mean anything",
                     "however big the program", "in seconds, every time",
                     "No tokens, no quota, no agent woken"):
        assert obsolete not in text
    for current in ("NOW view", "named program uses `-v --no-summary`",
                    "generation is disabled", "output size depends on the selected records",
                    "elapsed time depends on the reads"):
        assert current in text


def test_relay_help_explains_explicit_steps_and_committed_completion():
    text = "\n".join(_load_help_strings(entry_id="ps-r-relay"))
    assert "start` arms" in text
    assert "step` advances" in text
    assert "passed completion ring" in text
    assert "committed typed row" in text
    assert "exit 75" not in text
    assert "migration" not in text
    assert "one background wait" not in text.lower()
    conductor = "\n".join(_load_help_strings(entry_id="ps-r-conductor"))
    assert "each stage wake" in conductor
    assert "relay step" in conductor
    assert "Nothing per leg" not in conductor


def test_relay_shape_overview_does_not_promise_detached_series_execution():
    text = "\n".join(_load_help_strings(entry_id="shapes"))
    assert "no Conductor between" not in text
    assert "Conductor wakes once a series" not in text
    assert "One background wait" not in text
    assert "explicit `relay step`" in text
    assert "existing completion ring" in text


def test_relay_help_source_index_names_current_stage_owners():
    for entry in ("ps-r-relay", "ps-where"):
        text = "\n".join(_load_help_strings(entry_id=entry))
        assert "step_series" in text
        assert "Runtime.start_stage" in text
        assert "start_with_fallback" not in text
        assert "choose_seat" in text


def test_quick_worker_engine_help_uses_recorded_engine_and_shared_router():
    strings = _load_help_strings(entry_id="quick-worker")
    field = next(text for text in strings if text.startswith("- Which engine"))
    assert "any other runs on OpenCode" not in field
    for current in (
        "Room-recorded `engine`", "backend_for", "catalog", "Antigravity",
        "Claude backend", "claude", "antigravity", "opencode",
        "not the prefix",
    ):
        assert current in field


def test_manager_fork_help_separates_declared_read_groups_from_actual_input():
    strings = _load_help_strings(entry_id="fork")
    field = strings[strings.index("Its reads") + 1]
    for current in (
        "declared library inventory", "Manager self-fork:", "_start_self_fork",
        "does not collect or attach", "fresh reads", "unresolved requirement",
    ):
        assert current in field
    assert "Two groups of reads" not in field


def test_manager_fork_packet_files_are_not_a_launch_or_retention_receipt():
    strings = _load_help_strings(entry_id="fork")
    fine = next(text for text in strings if text.startswith("- The held-back reads"))
    for current in ("Packet.save", "recorded `created_at`", "only when", "not proof",
                    "automatic collection and retention"):
        assert current in fine
    assert "the newest 300 forks are kept" not in fine


def test_launching_fork_help_does_not_claim_automatic_health_or_policy_reads():
    strings = _load_help_strings(entry_id="forklift")
    fine = next(text for text in strings if text.startswith("- Its call"))
    assert "gathers the usual checks as it starts" not in fine
    for current in ("short assignment", "explicitly read", "not a fresh observation",
                    "automatic launch-check packet remains unresolved", "ROUTE"):
        assert current in fine


def test_launching_fork_rationale_does_not_claim_its_checks_arrive_prepared():
    strings = _load_help_strings(entry_id="forklift")
    rationale = next(text for text in strings if text.startswith("- **It can read the launch guidance.**"))
    assert "explicit fresh reads" in rationale
    assert "automatic packet" in rationale
    assert "unresolved" in rationale
    assert not any("Its launch reads gather the know-how" in text for text in strings)


def test_fork_boom_copy_rule_is_an_authored_duty_not_an_injected_or_validated_payload():
    strings = _load_help_strings(entry_id="fork-boom")
    rule = next(text for text in strings if text.startswith("- Byte-for-byte copying"))
    for current in ("authored duty", "not included", "short self-fork input",
                    "not a byte-copy validator"):
        assert current in rule
    assert "instruction, in its first message" not in rule


def test_quick_worker_command_label_supplies_its_required_socket():
    import oc_seat

    strings = _load_help_strings(entry_id="quick-worker")
    command = next(text for text in strings if text.startswith("oc.sh seat quick"))
    args = oc_seat.build_parser().parse_args(shlex.split(command.removeprefix("oc.sh seat ")))
    assert args.socket == "[ap:JOB]"
    assert args.agent == "AGENT"


@pytest.mark.parametrize("entry", ["how", "fork-report", "example"])
def test_fork_report_examples_supply_runtime_required_structured_fields(entry, monkeypatch):
    import oc_seat

    commands = [text for text in _load_help_strings(entry_id=entry)
                if text.startswith("oc.sh seat report ")]
    assert commands
    monkeypatch.setattr(
        oc_seat.identity, "session_identity",
        lambda env: "cc-00000000-0000-4000-8000-000000000101",
    )
    with TemporaryDirectory(prefix="fork-report-", dir=Path.home()) as scratch:
        report = Path(scratch) / "report.json"
        report.write_text(json.dumps({
            "manager_session_num": 420,
            "manager_session_id": "cc-00000000-0000-4000-8000-000000000100",
            "fork_kind": "quick_fork",
            "route_kind": "done",
            "programs": [{"disposition": "none", "note": "The fixture touched no program."}],
        }), encoding="utf-8")
        for command in commands:
            assert "--report-json REPORT_JSON" in command
            argv = shlex.split(command.removeprefix("oc.sh seat "))
            argv[argv.index("--report-json") + 1] = str(report)
            args = oc_seat.build_parser().parse_args(argv)
            payload = oc_seat._report_payload(args)
            assert payload["manager_session_num"] == 420
            assert payload["fork_session"] == "cc-00000000-0000-4000-8000-000000000101"
            assert payload["receipt_ap"]
            assert payload["programs"][0]["disposition"] == "none"
            assert args.no_human or args.human_file


def test_fork_report_help_names_structured_fields_and_no_prose_program_parser():
    text = "\n".join(_load_help_strings(entry_id="fork-report"))
    for current in (
        "manager_session_num", "manager_session_id", "fork_kind", "route_kind",
        "structured `programs`", "route_summary", "does not parse a `Programs:` block",
        "empty program array", "authored duty",
    ):
        assert current in text
    assert "report that touched no program, record `- none" not in text


def test_fork_report_help_distinguishes_committed_report_from_failed_mirror():
    text = "\n".join(_load_help_strings(entry_id="fork-report"))
    for current in (
        "existing receipt", "human_page_ap", "commit precedes",
        "mirror can fail after", "Room", "not an atomic",
    ):
        assert current in text
    assert "appends the rendered Markdown summary below the stub line" not in text


@pytest.mark.parametrize("entry", ["fork", "fork-report", "fork-bell"])
def test_fork_result_page_help_does_not_infer_failure_from_an_automatic_stub(entry):
    text = "\n".join(_load_help_strings(entry_id=entry))
    assert "automatic result-page creation" in text
    assert "unresolved" in text
    for obsolete in (
        "With no certain session Dock, or a Workflowy failure, the call makes no result page",
        "Only that line, after the fork has ended, means it stopped before reporting",
        "its result page holds only its stub line",
    ):
        assert obsolete not in text


@pytest.mark.parametrize("entry", ["back", "programs-block", "glossary"])
def test_fork_program_lines_remain_an_authoring_duty_not_a_prose_validation_gate(entry):
    text = "\n".join(_load_help_strings(entry_id=entry))
    for obsolete in (
        "A report without them is refused before anything is written",
        "report command refuses a report without it",
        "seat report` refuses a report without it",
    ):
        assert obsolete not in text
    assert "structured" in text
    assert "authored duty" in text


def test_worked_fork_report_is_an_authored_outline_not_literal_renderer_output():
    text = "\n".join(_load_help_strings(entry_id="example"))
    assert "authored outline" in text
    assert "not literal" in text
    assert "Every line below is in the scripts' own form" not in text
    assert "ROUTE: LAUNCHED" in text


def test_allocator_neon_operator_help_uses_manual_native_sign_in_and_identity_enrollment():
    strings = _load_help_strings(entry_id="al-how")
    paragraph = next(text for text in strings if text.startswith("**Neon") and "subscriptions enroll" in text)
    assert "--mode record" not in paragraph
    assert "--identity ID" in paragraph
    assert "agy acp --login" in paragraph
    assert "--mode manual" in paragraph
    assert "no declaration write" in paragraph
    assert "not proof of native sign-in" in paragraph


def test_allocator_neon_operator_help_keeps_missing_import_and_attribution_explicit():
    strings = _load_help_strings(entry_id="al-how")
    paragraph = next(text for text in strings if text.startswith("**Neon") and "subscriptions enroll" in text)
    assert "--import-reading" not in paragraph
    assert "oc.sh usage_neon --json" in paragraph
    assert "live host quota_read" in paragraph
    assert "Manual quota import" in paragraph
    assert "operator-declared attribution" in paragraph
    assert "unresolved requirements" in paragraph


def test_allocator_neon_meter_help_does_not_claim_hourly_cache_or_app_parity():
    paragraphs = [text for text in _load_help_strings(entry_id="al-how") if text.startswith("**Neon")]
    paragraph = paragraphs[0]
    for obsolete in ("one saved observation per account", "agy usage --json", "show the same account evidence"):
        assert obsolete not in paragraph
    for current in (
        "live host quota_read", "signed-out accounts", "not known",
        "hourly allowance", "historical/manual", "App interoperability",
        "unresolved requirements",
    ):
        assert current in paragraph


def test_allocator_wake_overview_separates_current_holder_from_dated_sessions():
    strings = _load_help_strings(entry_id="al-how")
    paragraph = next(text for text in strings if "Allocator-001" in text)
    assert "is one Claude Code session on Opus" not in paragraph
    for current in (
        "role:allocator", "Room", "current holder", "config/standing_roles.toml",
        "allocator_agent", "Historical 18 November",
    ):
        assert current in paragraph


@pytest.mark.parametrize(
    ("entry", "verb", "required"),
    [
        ("ps-r-relay", ["start"], ["--series", "--program", "--agent", "--audit", "--finder-agent", "--adjudicator-agent"]),
        ("ps-r-check", ["piece-check", "submit"], ["--series", "--check-id", "--verdict"]),
        ("ps-r-prescreen", ["prescreen"], ["--series"]),
        ("ps-r-finder", ["audit", "finder-complete"], ["--series", "--audit-id"]),
        ("ps-r-adj", ["audit", "verdict"], ["--series", "--audit-id", "--verdict", "--confidence"]),
    ],
)
def test_relay_help_commands_supply_required_stage_arguments(entry, verb, required):
    import oc_relay

    strings = _load_help_strings(entry_id=entry)
    commands = [text for text in strings if text.startswith("oc.sh relay ")]
    assert commands
    argv = shlex.split(commands[0])[2:]
    assert argv[:len(verb)] == verb
    for flag in required:
        assert flag in argv, (entry, flag, commands[0])
    parsed = oc_relay.parser().parse_args(argv)
    assert parsed.series == "[ap:SERIES]"
    if "--check-id" in required:
        assert parsed.check_id == "CHECK_ID"
    if "--audit-id" in required:
        assert parsed.audit_id == "AUDIT_ID"


def test_allocator_order_help_separates_rank_facts_from_policy_steps():
    text = "\n".join(_load_help_strings(entry_id="al-order"))
    assert "allocator's judgment" in text
    assert "does not calculate the 0.2-point saving" in text
    assert "not a current queue-write command" in text


def test_allocator_note_help_names_the_json_fact_not_an_automated_note_policy():
    text = "\n".join(_load_help_strings(entry_id="al-note"))
    assert "JSON" in text
    assert "text renderer does not print the note" in text
    assert "not an executable seat policy" in text
    assert "18 November" in text
    assert 'Dan: \'I\'m waiting for it to be done.\'' in text


def test_allocator_ladder_example_is_not_a_live_write_or_current_cast():
    text = "\n".join(_load_help_strings(entry_id="al-ladders"))
    assert "Historical ladder notation" in text
    assert "not a current cast or write command" in text
    assert "Room.allocator_ladders" in text


def _extract_ask_invocations(strings: list[str]) -> list[str]:
    found: list[str] = []
    # Match either backticked `oc.sh ask ...` spans or standalone command strings starting with (bash .../scripts/)?oc.sh ask
    backtick_re = re.compile(r"`([^`]*\boc\.sh ask[^`]*)`")
    for text in strings:
        if "oc.sh ask" not in text:
            continue
        matched_inline = False
        for m in backtick_re.finditer(text):
            matched_inline = True
            snippet = m.group(1).strip()
            idx = snippet.find("oc.sh ask")
            found.append(snippet[idx:])
        if not matched_inline:
            for line in text.splitlines():
                if "oc.sh ask" not in line:
                    continue
                idx = line.find("oc.sh ask")
                cmd = line[idx:].strip()
                # Strip engage-preview trailing ' · ‹note›' commentary.
                if " · " in cmd:
                    cmd = cmd.split(" · ", 1)[0].strip()
                # Only treat strings that are actual CLI lines (not prose sentences mentioning `oc.sh ask`).
                if cmd == "oc.sh ask" or cmd.startswith("oc.sh ask ") and not re.match(
                    r"^oc\.sh ask (?:cannot|creates|puts|continues|refuses|always|observes|and|to|with)\b", cmd
                ):
                    found.append(cmd)
    return found


def _normalize_to_argv(cmd: str) -> list[str]:
    # Strip shell heredoc trailer (<<'EOF' or <<EOF).
    body = re.sub(r"\s*<<.*$", "", cmd).strip()
    body = body.removeprefix("oc.sh ask").strip()
    if not body:
        return []
    # Collapse alternation like `‹id› | "[ap:PROG]"` or `‹cc-… | ses_… | "[ap:SOCKET]" | "[ap:PROG]"›` to one token.
    body = re.sub(r"‹[^›]*›(?:\s*\|\s*(?:\"[^\"]*\"|‹[^›]*›|\S+))*", "cc-11111111-1111-4111-8111-111111111111", body)
    body = body.replace("M-cc-11111111-1111-4111-8111-111111111111", "M-42")
    body = body.replace("cc-…", "cc-11111111-1111-4111-8111-111111111111")
    return shlex.split(body)


def test_help_content_has_zero_retired_ask_or_checker_mentions() -> None:
    raw = HELP_CONTENT.read_text(encoding="utf-8")
    hits = [
        f"{lineno}: {line.strip()}"
        for lineno, line in enumerate(raw.splitlines(), start=1)
        if BANNED_RE.search(line)
    ]
    assert hits == [], "retired ask/checker mentions remain:\n" + "\n".join(hits)


def test_help_teaches_next_pause_delivery_and_correlated_answers() -> None:
    strings = _load_help_strings()
    text = "\n".join(strings)
    for obsolete in (
        "Queued through Mail, never into a running turn",
        "ask` always writes one keyed queued Mail row",
        "Every `oc.sh ask` queues",
        "every ask queues through Mail",
        "queued through Mail",
        "always queues the question through Mail",
        "every message of the turn the question opened",
    ):
        assert obsolete not in text
    assert "next native pause" in text
    assert "correlated answer" in text
    assert "oc.sh room answer M-" in text


def test_quick_program_help_teaches_steering_and_explicit_answer_observation() -> None:
    strings = _load_help_strings(entry_id="quick-program")
    worker_asks = [text for text in strings if text.startswith("- A worker asks its Conductor with ")]
    assert len(worker_asks) == 1
    text = worker_asks[0]
    assert "every ask queues" not in text
    assert "between turns" not in text
    assert 'oc.sh ask "[ap:PROG]" --file F' in text
    assert "steering delivery" in text
    assert "next supported native pause" in text
    assert "Mail delivers the correlated answer directly" in text
    assert "Explicit `--queue`" in text
    assert "oc.sh steer --manager --asks" in text


def test_every_help_content_ask_command_parses_against_oc_ask_parser() -> None:
    strings = _load_help_strings()
    invocations = _extract_ask_invocations(strings)
    # Guard against empty extraction: help-content.js prints many `oc.sh ask ...` examples across tabs.
    flagged = [cmd for cmd in invocations if " --" in cmd]
    assert len(flagged) >= 15, f"expected >= 15 flagged oc.sh ask invocations, found {len(flagged)}: {flagged}"

    parser = oc_ask.build_parser()
    for cmd in invocations:
        argv = _normalize_to_argv(cmd)
        if not argv:
            continue
        parsed = parser.parse_args(argv)
        if "--wait" in argv:
            assert parsed.wait is True, f"--wait did not parse true for {cmd!r}"
        if "--wait-on" in argv:
            assert parsed.wait_on == "M-42", f"--wait-on did not parse for {cmd!r}"


def test_conductor_handoff_help_names_actual_input_and_explicit_model() -> None:
    import oc_handoff

    strings = _load_help_strings(entry_id="cd-c-self")
    text = "\n".join(strings)
    assert "oc_self_resume.sh" not in text
    assert "--self-resume" not in text
    assert "--covers M-<n>" in text
    assert "actual handled input" in text
    assert "--model MODEL --variant LEVEL" in text
    assert "Room" in text
    commands = [line for line in strings if line.startswith("oc.sh handoff ")]
    assert commands
    for command in commands:
        argv = shlex.split(command.removeprefix("oc.sh handoff ").replace("LEVEL", "xhigh"))
        args = oc_handoff.parser().parse_args(argv)
        assert args.covers == "M-<n>"


def test_manager_successor_help_has_current_required_launch_fields() -> None:
    strings = _load_help_strings(entry_id="cd-c-manager")
    text = "\n".join(strings)
    assert "--authority-file" not in text
    assert "--queue-note" not in text
    assert "--keep-hold" not in text
    commands = [line for line in strings if line.startswith('oc.sh launch "[ap:ROOT]" --resume')]
    assert commands
    for command in commands:
        assert "--model MODEL --variant LEVEL" in command


def test_delete_guard_help_teaches_desk_decisions_not_private_review_windows() -> None:
    text = "\n".join(_load_help_strings(entry_id="ab-g-reviewer"))
    for retired in ("delete_guard wait", "delete_guard_review.py", "15 minutes", "24 hours", "no tools"):
        assert retired not in text
    for current in (
        'oc.sh ask "role:desk" --file Q --key K',
        "--by-role ROLE --by-ref REF --reason-file R --apply PATH",
        "oc.sh room answer M-<n> --file A",
        "actual ask number",
        "History",
    ):
        assert current in text


def test_delete_guard_mode_help_names_room_as_the_live_owner() -> None:
    text = "\n".join(_load_help_strings(entry_id="ab-g-switch"))
    assert "Room.delete_guard_mode" in text
    assert "not known" in text
    assert "repository default or the switch" not in text


def test_allocator_duty_help_uses_standing_holder_facts() -> None:
    import oc_standing

    strings = _load_help_strings(entry_id="al-duty")
    text = "\n".join(strings)
    for retired in ("allocator_agent", "starting", "overdue", "65 minutes", "state.json"):
        assert retired not in text
    for current in ("held", "no_holder", "not known", "stand-down", "job:oc-standing-recover"):
        assert current in text
    commands = [line for line in strings if line.startswith("oc.sh standing ")]
    assert commands
    for command in commands:
        oc_standing.build_parser().parse_args(shlex.split(command.removeprefix("oc.sh standing ")))


def test_allocator_record_help_uses_checkin_and_a_real_scheduled_ring() -> None:
    text = "\n".join(_load_help_strings(entry_id="al-record"))
    for retired in ("allocator_agent", "oc.sh timer", "after `beat`", "300K tokens"):
        assert retired not in text
    for current in ("oc.sh checkin", "oc.sh ring --at +50m", "config/standing_roles.toml", "Room"):
        assert current in text


def test_allocator_hold_help_names_complete_inputs_and_the_unwired_resume_gap(tmp_path) -> None:
    import oc_allocator_queue

    strings = _load_help_strings(entry_id="al-hold")
    text = "\n".join(strings)
    for retired in ("--queue-hold", "--keep-hold", "--self-resume", "released_holds"):
        assert retired not in text
    assert "automatic release on a launch or steer is not established" in text
    for current in ("--why-file F --release RELEASE", "Allocator.release_on_resume", "reconcile_step", "on_program_sealed"):
        assert current in text
    commands = [line for line in strings if line.startswith("oc.sh allocator_queue ")]
    assert commands
    reason = tmp_path / "reason.txt"
    reason.write_text("The caller's actual hold or lift reason.", encoding="utf-8")
    for command in commands:
        argv = shlex.split(command.removeprefix("oc.sh allocator_queue "))
        if "--why-file" in argv:
            argv[argv.index("--why-file") + 1] = str(reason)
        oc_allocator_queue.parser().parse_args(argv)


def test_allocator_command_help_lists_current_writers_and_posture_options() -> None:
    text = "\n".join(_load_help_strings(entry_id="al-commands"))
    for retired in (
        "allocator_agent", "oc.sh timer", "--wake", "--aim", "--buffer", "--no-view",
        "allocator_queue show` · `check", "search and replace", "retries once",
        'steer "[ap:ROOT]" --allocator', "commit_look_checkpoint", "next_open", "read_bands",
    ):
        assert retired not in text
    for current in (
        "--queue-file FILE", "--no-queue", "oc.sh standing holder allocator",
        "oc.sh standing hand-over allocator", "oc.sh standing stop allocator",
        "oc.sh allocator actuate steer", "--decision D --expected-version V",
        "oc.sh ring --at +50m", "apply_queue_edit", "Room", "one-way",
    ):
        assert current in text


def test_allocator_lines_use_the_atomic_directive_writer_not_a_labeled_send() -> None:
    text = "\n".join(_load_help_strings(entry_id="al-run"))
    for current in (
        'oc.sh allocator actuate steer "[ap:ROOT]" --decision D --expected-version V',
        "commit_directive_and_notify", "actual decision JSON", "current version",
        "same transaction", "not a policy writer", "historical",
    ):
        assert current in text
    assert 'oc.sh steer "[ap:ROOT]" --allocator --writes --record' not in text
    pause = "\n".join(_load_help_strings(entry_id="al-pause"))
    assert "--decision D --expected-version V" in pause
    assert "same atomic directive act" in pause


def test_allocator_notices_have_complete_inputs_and_explicit_routing() -> None:
    import oc_steer

    strings = _load_help_strings(entry_id="al-notice")
    text = "\n".join(strings)
    for current in (
        "--file F", "role:primary", "role:inbox", "not an automatic redirect",
        "caller-chosen kind", "original ask", "Room.messages",
    ):
        assert current in text
    for retired in ("primary` or not", "runaway spike goes straight through", "within a day"):
        assert retired not in text
    commands = [line for line in strings if line.startswith("oc.sh steer ")]
    assert commands
    for command in commands:
        args = oc_steer.build_parser().parse_args(shlex.split(command.removeprefix("oc.sh steer ")))
        assert args.file == "F"
        assert sum(bool(getattr(args, kind)) for kind in ("rules", "writes", "asks", "notice")) == 1


def test_allocator_no_reply_notices_use_notice_not_writes() -> None:
    notice = "\n".join(_load_help_strings(entry_id="al-notice"))
    allocator = "\n".join(_load_help_strings(entry_id="ib-r-allocator"))
    assert "oc.sh steer --manager primary --notice --allocator --record --file F" in notice
    assert "oc.sh steer --manager primary --asks --allocator --record --file F" in notice
    assert "oc.sh steer --manager primary --notice --file F" in allocator
    for text in (notice, allocator):
        assert "oc.sh steer --manager primary --writes" not in text
    assert "`--notice` for one-way information" in notice
    assert "no answer" in notice


def test_allocator_obedience_uses_recorded_policy_and_declared_start_admission() -> None:
    text = "\n".join(_load_help_strings(entry_id="al-obeys"))
    for current in (
        "Room.allocator", "actual Mail sender", "not a text parser", "choose_seat",
        "excluded_families", "not recorded", "explicit model", "no band ranking",
        "per-seat work-line metadata", "not established",
    ):
        assert current in text
    for retired in (
        "that parses", "warns; it never refuses", "cached copy", "governed at defaults",
        "any `lines` keeps it running", "quick_state.allocator",
    ):
        assert retired not in text


def test_allocator_queue_and_ladders_do_not_invent_defaults_or_page_authority() -> None:
    text = "\n".join(sum((_load_help_strings(entry_id=entry) for entry in
                        ("al-class", "al-care", "al-ladders", "al-cast", "al-starts")), []))
    for retired in ("default `flexible`", "ordinary` reads as important", "cached copy", "it lifts itself"):
        assert retired not in text
    for current in ("explicit class", "explicit care", "Room.allocator_ladders",
                    "one-way", "excluded_families", "actual hold state"):
        assert current in text


def test_allocator_reading_separates_current_facts_from_unimplemented_policy_arithmetic() -> None:
    text = "\n".join(_load_help_strings(entry_id="al-reading"))
    for current in (
        "provider windows", "recorded USD", "Room session roles", "display_pace",
        "oc.sh usage_db pace --aim 95 --json", "not computed", "not known",
        "no automatic burn", "no login proposal", "no background meter wake",
    ):
        assert current in text
    for retired in ("`login_line`", "`family_table`", "`propose_logins`", "`_burns`",
                    "oc.sh usage --wake", "heals itself", "governed at defaults"):
        assert retired not in text


def test_allocator_replay_does_not_promise_old_meter_or_policy_reconstruction() -> None:
    for entry in ("al-posture", "al-example"):
        text = "\n".join(_load_help_strings(entry_id=entry))
        for current in ("recorded calls", "no provider meters", "current Room"):
            assert current in text
        assert "Every meter figure replays exactly" not in text
    example = "\n".join(_load_help_strings(entry_id="al-example"))
    assert "historical reading" in example
    assert "not current output" in example


def test_allocator_overview_does_not_assign_removed_arithmetic_to_the_reader() -> None:
    text = "\n".join(_load_help_strings(entry_id="al-how"))
    for current in ("reports facts", "does not compute bands", "Room.allocator",
                    "not a band", "not known"):
        assert current in text
    for retired in ("The script computes the bands", "A sort in `oc.sh posture`",
                    "`oc.sh posture` lists it under `runaways`"):
        assert retired not in text


def test_allocator_glance_names_typed_inputs_and_display_only_pages():
    text = "\n".join(_load_help_strings(entry_id="allocator"))
    assert "your words become typed records" in text
    assert "The **typed queue and ladders**" in text
    assert "The two Workflowy pages are one-way displays" in text
    assert "your words, on two pages" not in text


def test_allocator_how_card_does_not_teach_editing_the_ladder_mirror():
    strings = _load_help_strings(entry_id="al-how")
    card = strings[strings.index("What you do") + 1]
    assert "Edit your seat ladders" not in card
    for current in ("Tell the Manager", "authorized typed acts", "one-way mirrors"):
        assert current in card


def test_allocator_how_ownership_table_points_to_committed_records():
    strings = _load_help_strings(entry_id="al-how")
    order = strings[strings.index(
        "Your programs' order, how much each matters, how careful each must be, holds, notes, heavy days ahead"
    ) + 2]
    ladder = strings[strings.index("Which models may fill each role, best first") + 2]
    assert "typed queue, hold and spike records" in order
    assert "committed ladder records" in ladder
    assert "written on the status page" not in order
    assert "Your seat ladders page." != ladder


def test_allocator_queue_and_ladder_cards_name_mirrors_not_input_pages():
    strings = _load_help_strings(entry_id="al-you")
    queue = strings[strings.index("The queue display") + 1]
    ladder = strings[strings.index("The ladder display") + 1]
    for value in (queue, ladder):
        assert "one-way mirror" in value
        assert "Room" in value
    assert "In the committed queue" in strings


def test_allocator_glance_distinguishes_requested_cadence_from_automatic_schedule():
    strings = _load_help_strings(entry_id="allocator")
    assert "one Opus agent, by default steps" not in strings
    cadence = next(value for value in strings if value.startswith("The job calls for about 50-minute wakes"))
    assert "automatic schedule" in cadence
    assert "unresolved requirement" in cadence
    assert "holding the seat" in cadence


def test_allocator_how_meter_subtitle_does_not_promise_a_background_fresh_read():
    strings = _load_help_strings(entry_id="al-how")
    subtitle = strings[strings.index("Step 2 · The meters are read") + 1]
    assert "every five minutes; a fresh reading at each wake" != subtitle
    assert "explicit read" in subtitle
    assert "source time" in subtitle


def test_allocator_how_wake_recipe_keeps_missing_band_and_schedule_features_explicit():
    strings = _load_help_strings(entry_id="al-how")
    recipe = next(value for value in strings if value.startswith("**One wake, in order:**"))
    for current in ("committed queue", "actual evidence", "not computed",
                    "automatic schedule", "unresolved"):
        assert current in recipe
    assert "judge each subscription by its band" not in recipe
    assert "set a timer for the next one, 50 minutes off" not in recipe


def test_allocator_ladder_overview_does_not_claim_universal_rung_membership():
    strings = _load_help_strings(entry_id="al-ladders")
    value = strings[strings.index("For each kind of role, the models you allow, best first.") + 1]
    assert "a seat on no rung never runs there" not in value
    for current in ("three tiers", "explicit model", "explicit agent",
                    "ladder membership", "policy"):
        assert current in value


def test_allocator_ladder_policy_description_distinguishes_judgment_from_chooser():
    strings = _load_help_strings(entry_id="al-ladders")
    value = strings[strings.index("What it is for") + 1]
    for current in ("allocator's policy", "does not rank by band",
                    "explicit request", "not a universal launch predicate"):
        assert current in value
    assert "It never names a seat that is not on the role's ladder." not in value


def test_allocator_glossary_names_current_readers_and_keeps_missing_features_explicit() -> None:
    text = "\n".join(_load_help_strings(entry_id="glossary"))
    for retired in ("`login_line`", "`propose_logins`", "`posture_lines`",
                    "oc.sh usage --wake", "`ordinary` reads as important"):
        assert retired not in text
    for current in ("display_pace", "commit_directive_and_notify", "Room.allocator_ladders",
                    "automatic burn", "explicit class and care", "no band ranking"):
        assert current in text


def test_conductor_kind_help_uses_recorded_kind_and_complete_launch_modes() -> None:
    import oc_launch

    strings = _load_help_strings(entry_id="cd-m-field")
    text = "\n".join(strings)
    for current in ("Room.program_kind", "not recorded", "--birth", "--seeded",
                    "--exclusions EXCLUSIONS", "--model MODEL --variant LEVEL"):
        assert current in text
    for retired in ("any other value, or none, is a full program", "`quick_policy`"):
        assert retired not in text
    commands = [line for line in strings if line.startswith("oc.sh launch ")]
    assert len(commands) == 3
    for command in commands:
        argv = shlex.split(command.removeprefix("oc.sh launch ").replace("LEVEL", "xhigh"))
        args = oc_launch.build_parser().parse_args(argv)
        assert args.model == "MODEL"


def test_conductor_ignition_examples_match_current_pure_composers() -> None:
    import oc_launch

    strings = _load_help_strings(entry_id="cd-start")
    for resume, number in ((False, 1), (True, 4)):
        assert oc_launch.compose_ignition("[ap:ROOT]", resume, number, False, ["[ap:BRIEF]"]) in strings
    for resume, number in ((False, 1), (True, 2)):
        assert oc_launch.compose_quick_ignition("[ap:ROOT]", "[ap:JOB]", resume, number, False) in strings
    text = "\n".join(strings)
    for retired in ("Your model:", "_ignition_stamp", "registers and titles its own session",
                    "Closed rows are in an archive"):
        assert retired not in text
    for current in ("actual Room", "explicit invocation", "not known",
                    "Human-start binding", "briefs_known", "authored evidence"):
        assert current in text


def test_ignition_help_names_explicit_resume_branches_not_all_later_inputs() -> None:
    import oc_handoff
    import oc_launch

    text = "\n".join(_load_help_strings(entry_id="cd-s-message"))
    assert "explicit `resume` argument" in text
    assert "not inferred from the seat number" in text
    assert "`oc_handoff._handoff_m1_body`" in text
    assert "for every later one" not in text
    assert "Resuming from" in oc_launch.compose_ignition("[ap:ROOT]", True, 1, False)
    assert "Resuming from" not in oc_handoff._handoff_m1_body("[ap:ROOT]", 2, None)


def test_ignition_help_names_optional_human_present_input_without_extra_authority() -> None:
    import oc_launch

    text = "\n".join(_load_help_strings(entry_id="cd-s-message"))
    assert "`--human-present`" in text
    assert "omitted means `false`" in text
    assert "not a presence detector" in text
    assert "never extra permission" in text
    parser = oc_launch.build_parser()
    argv = ["[ap:ROOT]", "--resume", "--model", "MODEL", "--variant", "xhigh"]
    for option, expected in (([], False), (["--human-present"], True)):
        parsed = parser.parse_args(argv + option)
        assert parsed.human_present is expected
        assert f"human_present: {str(expected).lower()}." in oc_launch.compose_ignition(
            "[ap:ROOT]", True, 2, parsed.human_present
        )


def test_boom_packet_help_uses_live_inventory_and_room_owned_pointers() -> None:
    text = "\n".join(_load_help_strings(entry_id="boom-stages"))
    assert "live-only program inventory" in text
    assert "Room program pointers" in text
    assert "cut ledger" in text
    assert "archive-inclusive metadata" in text
    assert "the Briefs and reports on its registry" not in text


def test_boom_packet_labels_and_soft_brief_help_do_not_certify_invocation_readings() -> None:
    text = "\n".join(_load_help_strings(entry_id="boom-stages"))
    assert "section labels do not certify an invocation reading set" in text
    assert "Room-backed registry spine prints Briefs as not known" in text
    assert "recorded Brief pointer is labelled as that recorded pointer" in text
    assert "neither root-note YAML nor message prose reconstructs it" in text


def test_packet_and_registry_glossary_distinguish_authored_notes_from_room_sources() -> None:
    text = "\n".join(_load_help_strings(entry_id="glossary"))
    assert "live tenure reader is Room-backed" in text
    assert "authored root-note list is not a managed session binding" in text
    assert "live-only inventory and eligible cut-ledger earlier records" in text
    assert "not a complete archived-body or invocation-reading inventory" in text


def test_boom_frame_help_keeps_missing_live_briefs_distinct_from_fixture_selection() -> None:
    text = "\n".join(_load_help_strings(entry_id="boom-stages"))
    assert "An unrecorded complete invocation reading set remains `not known`" in text
    assert "recorded [[Brief|Briefs]]" in text
    assert "actual quick assignment" in text
    assert "all the Briefs on the newest Conductor" not in text


def test_brief_glossary_does_not_promote_authored_registry_rows_to_current_readings() -> None:
    text = "\n".join(_load_help_strings(entry_id="glossary"))
    assert "repeatable `--brief`" in text
    assert "authored registry row is not a managed invocation assignment" in text
    assert "absent readings remain not known" in text
    assert "the current Briefs are the current Conductor's" not in text


def test_boom_help_uses_explicit_options_without_environment_or_removed_scope_flags() -> None:
    text = "\n".join(_load_help_strings())
    for retired in (
        "OC_VIEW_FIND_AGENT", "OC_VIEW_RESEARCH_AGENT", "OC_VIEW_ANSWER_AGENT",
        "OC_VIEW_HELPER_AGENT", "OC_VIEW_COMBINER_MODEL", "--no-chinese",
        "An unknown agent warns and takes the ladder",
    ):
        assert retired not in text
    tool = "\n".join(_load_help_strings(entry_id="tool-mode"))
    assert "--answer-agent" in tool
    for retired in ("--research-agent", "--helper-agent", "--combiner-model"):
        assert retired not in tool
    assert "no environment override" in tool
    assert "Recorded program exclusions and native admission" in tool
    assert "not a successful substituted start" not in tool


def test_finder_help_describes_fresh_programless_search_without_company_inheritance() -> None:
    text = "\n".join(_load_help_strings(entry_id="find"))
    assert "fresh Room/History index" in text
    assert "no one-hour answer cache" in text
    assert "programless with an empty exclusions list" in text
    assert "automatic exclusion-policy inheritance remains unresolved" in text
    assert "renewed every six hours" not in text


def test_boom_tool_help_preserves_declared_exclusions_and_actual_web_guidance() -> None:
    text = "\n".join(_load_help_strings(entry_id="tool-mode"))
    assert "Room.program(P).excluded_families" in text
    assert "before choice and start" in text
    assert "actual provider catalog" in text
    assert "evidence and policy, not an invented session parent" in text


def test_conductor_fork_help_separates_explicit_child_from_automatic_return_owner() -> None:
    text = "\n".join(_load_help_strings(entry_id="cd-c-fork"))
    assert "role `conductor_fork`" in text
    assert "not a new program-seat holder" in text
    assert "native conversation inheritance is not a fresh read" in text
    assert "automatic return-loop integration remains unresolved" in text
    assert "generated reading packets" in text


def test_conductor_fork_help_names_conditional_boundary_and_real_assignment_receipt() -> None:
    import oc_seat

    strings = _load_help_strings(entry_id="cd-c-fork")
    text = "\n".join(strings)
    assert "OpenCode requires the actual plugin-supplied `--before`" in text
    assert "`--note 'short words'`" in text
    assert "printed session ID and M number identify the assignment" in text
    assert "completion ring is not a successful account" in text
    command = next(value for value in strings if value.startswith("oc_seat.sh fork "))
    args = oc_seat.build_parser().parse_args(shlex.split(command.removeprefix("oc_seat.sh ")))
    assert args.fork_self is True
    assert args.returns == ["[ap:OUTPUT]"]


def test_brief_and_promotion_help_keeps_projection_gaps_separate_from_kind() -> None:
    brief = "\n".join(_load_help_strings(entry_id="cd-r-brief"))
    for current in ("--brief", "explicit invocation", "briefs_known", "not known"):
        assert current in brief
    promotion = "\n".join(_load_help_strings(entry_id="cd-m-promote"))
    for current in ("declare_kind", "conflict", "unresolved", "not a managed kind change"):
        assert current in promotion
    assert 'oc.sh allocator_queue add "[ap:ROOT]"     #' not in promotion


def test_conductor_mode_lead_names_existing_promotion_without_claiming_projection():
    text = "\n".join(_load_help_strings(entry_id="cd-modes"))
    assert "That transition remains an unresolved feature" not in text
    assert "current program lead uses `oc.sh promote" in text
    assert "idempotent on full" in text
    assert "refuses a null kind" in text
    assert "declare_kind" in text
    assert "automatic registry, archive and Brief projection remain unresolved" in text


def test_conductor_help_separates_lead_input_coverage_from_whole_program_finish():
    text = "\n".join(_load_help_strings(entry_id="cd-how"))
    for wording in (
        "oc.sh card --waiting --covers M-<n>",
        "while the program continues", "whole program is finished",
        "programs.stance", "stop-done", "role:inbox", "without --close",
        "open, unpaused quick program", "no Keep mark", "Non-lead workers",
    ):
        assert wording in text


def test_active_allocator_help_does_not_teach_retired_lifecycle_or_queue_flags() -> None:
    text = "\n".join(_load_help_strings(entry_id="allocator"))
    assert "declares its `allocator_agent` ladder" in text
    for retired in (
        "oc.sh allocator_agent", "oc.sh timer", "--queue-note", "--queue-hold", "--queue-class",
        "--queue-care", "--keep-hold", "--self-resume", "--buffer", "--next-wake", "--no-view",
    ):
        assert retired not in text
    # --aim remains valid on usage_db pace, not on posture.
    assert re.search(r"oc\.sh posture[^\n`]*--aim\b", text) is None


def test_readme_standing_agents_describes_the_room_reader_without_child_cache() -> None:
    raw = (PANE_DIR / "README.md").read_text(encoding="utf-8")
    text = raw.split("**Standing agents.**", 1)[1].split("\n\nEvery full/quick program root", 1)[0]
    for retired in (
        "allocator_agent status", "inbox_agent status", "status reused 15 s",
        "log window 10 s", "stopped after 60 s", "Dan's two standing",
    ):
        assert retired not in text
    for current in (
        "config/standing_roles.toml", "Room.seat", "Room.session", "Room.messages",
        "systemctl show", "not known", "every request", "no cache",
        "recorded engine", "Items", "Batches", "Log",
    ):
        assert current in text


def test_inbox_lifecycle_help_uses_standing_acts_without_removed_shims() -> None:
    start = "\n".join(_load_help_strings(entry_id="ib-c-start"))
    stop = "\n".join(_load_help_strings(entry_id="ib-c-stop"))
    for retired in ("inbox_agent start", "inbox_agent stop", "standing health", "--successor-of",
                    "--page", "Grok 4.7", "30 minutes", "ends no process"):
        assert retired not in start + stop
    for current in ("--number N", "first bind", "--to SESSION", "--carry F", "config/standing_roles.toml"):
        assert current in start
    assert "request_close" in stop
    assert "job:oc-standing-recover" in stop


def test_inbox_status_help_names_the_actual_process_exit_codes() -> None:
    text = "\n".join(_load_help_strings(entry_id="ib-c-status"))
    for retired in ("standing health", "batch due", "watching", "exit 0 · 3 · 4 · 5", "**overdue**"):
        assert retired not in text
    for current in ("held", "no_holder", "alive", "not known", "gone", "close_requested_at",
                    "0", "3", "4", "5", "Room.seat", "Room.session", "Room.deadline"):
        assert current in text


def test_inbox_log_help_describes_bounded_core_messages_and_explicit_publication() -> None:
    import oc_inbox_agent

    strings = _load_help_strings(entry_id="ib-c-log")
    text = "\n".join(strings)
    for retired in ("--all", "--limit 0", "6 hours", "log.jsonl", "After each batch", "B0007"):
        assert retired not in text
    for current in ("50", "1 to 500", "Room.messages", "--publish --parent", "--window T",
                    "waiting", "passing", "passed", "not known", "returned"):
        assert current in text
    for command in (line for line in strings if line.startswith("oc.sh inbox_agent ")):
        oc_inbox_agent.build_parser().parse_args(shlex.split(command.removeprefix("oc.sh inbox_agent ")))


def test_inbox_command_reference_only_lists_the_current_cli_and_owners() -> None:
    text = "\n".join(_load_help_strings(entry_id="ib-commands"))
    for retired in ("standing health", "standing delivery", "inbox_agent start", "inbox_agent stop",
                    "inbox_agent watches", "inbox_agent finding", "inbox_agent tick", "inbox_agent done",
                    "engine/seats/batch.py", "switchboard/watches.py", "config/delivery.toml", "log.jsonl"):
        assert retired not in text
    for current in ("inbox_agent status", "inbox_agent beat", "inbox_agent show M-",
                    "inbox_agent queue", "inbox_agent log", "inbox_agent relay",
                    "--to desk|primary --items", "--key KEY", "Desk.record_inbox_relay"):
        assert current in text


def test_archive_cut_help_requires_explicit_pages_and_a_chosen_destination() -> None:
    import oc_archive_cut

    strings = _load_help_strings(entry_id="ab-y-cut")
    text = "\n".join(strings)
    for retired in ("freeze_sweep", "--snapshot", "quick program]] is never cut", "plan_cut"):
        assert retired not in text
    for current in ("--pages", "--target", "--create-target --parent", "--attest-snapshot",
                    "--attest-dock", "--move-root-to", "actual", "freeze.verify"):
        assert current in text
    commands = [line for line in strings if line.startswith("oc.sh archive_cut ")]
    assert commands
    for command in commands:
        args = oc_archive_cut._build_main_parser().parse_args(shlex.split(command.removeprefix("oc.sh archive_cut ")))
        assert args.pages
        assert bool(args.target) != bool(args.create_target)
        if args.create_target:
            assert args.parent


def test_daily_archive_help_names_the_attested_job_not_a_sweep_or_auto_seal() -> None:
    text = "\n".join(_load_help_strings(entry_id="ab-y-daily"))
    for retired in ("archive_schedule", "--sweep-apply", "--export-only", "1 MiB", "seals the quick"):
        assert retired not in text
    for current in ("job:oc-archive-daily", "Room.open_sessions", "config/archive.toml",
                    "dev_artifacts", "role:inbox", "archive_daily --status", "systemd"):
        assert current in text
    assert "does not freeze pages or seal programs" in text


def test_archive_install_help_names_the_combined_history_installer() -> None:
    text = "\n".join(_load_help_strings(entry_id="ab-y-on"))
    for retired in ("archive_schedule", "--sweep-apply", "newest due slot ran"):
        assert retired not in text
    for current in ("history install-capture", "History", "census", "archive_daily --status",
                    "systemd", "not proof"):
        assert current in text


def test_archive_release_help_has_current_pause_modes_and_no_actor_flag() -> None:
    text = "\n".join(_load_help_strings(entry_id="ab-y-release"))
    assert "--by Dan" not in text
    assert "--undo" not in text
    for current in ("--until T", "--forever", "--clear", "--status", "--reason-file F"):
        assert current in text


def test_archive_finished_help_uses_writer_freezes_without_a_retired_sweep() -> None:
    text = "\n".join(_load_help_strings(entry_id="ab-y-finished"))
    for retired in ("freeze_sweep", "five work days", "--sweep-apply", "close_evidence"):
        assert retired not in text
    for current in ("at the act", "--basis CODE", "--basis-ref", "pinned", "node.freeze.status"):
        assert current in text


def test_sealed_archive_help_distinguishes_retention_from_automatic_sealing() -> None:
    text = "\n".join(_load_help_strings(entry_id="ab-y-sealed"))
    for retired in ("seals itself", "--sealed-only", "self_seal", "QUIET_SECONDS"):
        assert retired not in text
    for current in ("config/archive.toml", "sealed_at", "Room.open_sessions", "keep",
                    "oc.sh archive_sealed", "--apply"):
        assert current in text


def test_archive_command_index_uses_current_forms_and_retention_owners() -> None:
    text = "\n".join(_load_help_strings(entry_id="ab-pages"))
    for retired in ("archive_schedule", "freeze_sweep", "--sweep-apply", "--by …", "--min-mib", "QUIET_SECONDS"):
        assert retired not in text
    for current in ("archive_daily --status", "history install-capture", "--pages PAGE --target DOCK",
                    "--basis CODE", "config/archive.toml", "archive_sealed_after_days"):
        assert current in text


def test_worker_start_help_uses_first_input_rings_not_retired_waits() -> None:
    for entry in ("quick-worker", "program-worker"):
        text = "\n".join(_load_help_strings(entry_id=entry))
        for retired in ("seat wait", "cmd_wait", "stamp --rows", "--tail N", "up to 540 s"):
            assert retired not in text
        assert "actual" in text
    for entry in ("quick-worker", "program-worker"):
        text = "\n".join(_load_help_strings(entry_id=entry))
        assert "oc.sh ring --on M-<n>" in text
        assert "first-input" in text
        assert "not proof" in text


def test_quick_program_start_help_names_exclusions_and_separate_purpose() -> None:
    strings = _load_help_strings(entry_id="quick-program")
    commands = [line for line in strings if line.startswith("oc.sh quick ")]
    assert commands
    for command in commands:
        assert "--exclusions EXCLUSIONS" in command
        assert "--authority-file A" in command
        assert "--purpose-file" not in command
        assert "fresh|scouted|fork" not in command
    text = "\n".join(strings)
    assert 'oc.sh card "[ap:ROOT]" --purpose-file P' in text
    assert "--row CODE` is optional" in text
    assert "oc.sh steer --manager --asks --file F" in text


def test_follow_up_help_separates_generation_resume_from_input_delivery() -> None:
    import oc_room
    import oc_seat
    import oc_steer

    strings = _load_help_strings(entry_id="follow-up")
    text = "\n".join(strings)
    for obsolete in ("seat wait", "--check-only", "--force", "--max 3000",
                     "follow_up_prompt", "CONTEXT_PROFILES", "Refused for a busy"):
        assert obsolete not in text
    assert "NO input" in text
    assert "OpenCode has no generation resume" in text
    assert "does not change the recorded socket" in text
    assert "caller-chosen kind" in text
    assert "actual follow-up message" in text
    assert "oc.sh ring --on M-<n>" in text
    commands = re.findall(r"`(oc\.sh seat resume SID)`", text)
    assert commands
    for command in commands:
        args = oc_seat.build_parser().parse_args(shlex.split(command.removeprefix("oc.sh seat ")))
        assert args.cmd == "resume"
        assert not hasattr(args, "socket")

    program_strings = _load_help_strings(entry_id="cd-r-followup")
    sealed = program_strings[program_strings.index("A sealed program") + 1]
    reopen_commands = re.findall(r"`(oc\.sh room reopen [^`]+)`", sealed)
    assert reopen_commands
    for command in reopen_commands:
        args = oc_room.parser().parse_args(shlex.split(command.removeprefix("oc.sh room ")))
        assert args.verb == "reopen" and args.target == "[ap:ROOT]"

    assignment = program_strings[program_strings.index("Not the Follow-up of the Jobs tab") + 1]
    commands = re.findall(r"`(oc\.sh steer [^`]+)`", assignment)
    assert commands
    for command in commands:
        args = oc_steer.build_parser().parse_args(shlex.split(command.removeprefix("oc.sh steer ")))
        assert args.sid == "SID" and args.writes and args.file == "F"
    assert "separate no-input act" in assignment
    settings = program_strings[program_strings.index("Allocator settings and holds") + 1]
    for removed in ("--queue-note", "--queue-class", "--queue-care-file", "--queue-hold-file", "--keep-hold"):
        assert removed not in settings


def test_prepass_help_uses_ordinary_dispatch_and_explicit_extension_inputs() -> None:
    for entry_id in ("ps-f-prepass", "cd-p-prepass"):
        text = "\n".join(_load_help_strings(entry_id=entry_id))
        for obsolete in ("--pre-pass", "--extend", "PLAN_THEN_READ", "dispatch_prompt"):
            assert obsolete not in text
        assert "ordinary lead seat" in text
        assert "reading assignment" in text
        assert "no pre-pass-specific extension" in text
    author = "\n".join(_load_help_strings(entry_id="ps-f-author"))
    assert '--socket "[ap:AUTHOR]"' in author


def test_conductor_continuation_help_has_no_retired_resume_or_registry_calls() -> None:
    for entry_id in ("cd-next", "cd-context", "cd-shape", "cd-pages"):
        text = "\n".join(_load_help_strings(entry_id=entry_id))
        for obsolete in ("--check-only", "--extend", "--pre-pass", "oc.sh registry",
                         "resume ‹id› --socket", "resume ‹worker id› --socket",
                         "oc_seat.sh wait", "fork | resume | wait"):
            assert obsolete not in text
    text = "\n".join(_load_help_strings(entry_id="cd-n-resume"))
    assert "oc.sh room session SID --json" in text
    assert "not known" in text
    assert "NO input" in text
    assert "oc.sh steer --sid SID --writes --file F" in text


def test_all_complete_quick_help_examples_have_current_required_inputs() -> None:
    strings = _load_help_strings()
    commands = [line for line in strings if line.startswith("oc.sh quick ")]
    assert len(commands) >= 4
    for command in commands:
        for required in ("--parent ", "--title ", "--job ", "--route ",
                         "--exclusions EXCLUSIONS", "--authority-file A"):
            assert required in command
        assert "--purpose-file" not in command
        assert "--queue-" not in command
    text = "\n".join(strings)
    assert 'oc.sh card "[ap:ROOT]" --purpose-file P' in text
    fork = "\n".join(_load_help_strings(entry_id="fork"))
    assert "OpenCode requires" in fork
    assert "--before MESSAGE_ID" in fork
    assert "actual native message boundary" in fork


def test_doorbell_reference_uses_input_rings_not_private_keeper_waits() -> None:
    text = "\n".join(_load_help_strings(entry_id="doorbells"))
    for obsolete in ("seat wait", "keeper", "Still running needs a re-arm",
                     "A session of its own never rings", "nearly always a wait"):
        assert obsolete not in text
    assert "actual input" in text
    assert "oc.sh ring --on M-" in text
    assert "correlated answer" in text
    assert "not proof of handling" in text
    raw = HELP_CONTENT.read_text(encoding="utf-8")
    assert "seat dispatch --lead --pre-pass" not in raw


def test_inbox_narrative_uses_core_mail_instead_of_private_batch_commands() -> None:
    text = "\n".join(_load_help_strings(entry_id="inbox"))
    for retired in (
        "inbox_agent hold", "inbox_agent done", "inbox_agent reply", "inbox_agent rule",
        "inbox_agent finding", "inbox_agent tick", "inbox_agent watch", "standing health",
        "standing delivery", "standing done watch", "config/delivery.toml",
        "engine.seats.batch", "oc_steer.run_inbox", "oc_inbox_agent.admit",
        "B0007", "📥7", "Grok 4.7", "tried again every 30 seconds",
    ):
        assert retired not in text
    for current in ("Room", "role:inbox", "Desk.record_inbox_relay", "actual input",
                    "not proof", "next supported native pause"):
        assert current in text


def test_inbox_routes_are_explicit_and_do_not_promise_a_holder_based_fallback() -> None:
    reaches = "\n".join(_load_help_strings(entry_id="ib-reaches"))
    fallback = "\n".join(_load_help_strings(entry_id="ib-fallback"))
    for current in (
        "bare `--manager`", "role:inbox", "`--manager primary`", "role:primary",
        "`--manager inbox`", "caller-chosen kind", "--file F",
    ):
        assert current in reaches
    for retired in ("goes straight to the primary", "go straight to the current primary",
                    "within 20 minutes", "starting or is overdue"):
        assert retired not in reaches + fallback
    assert "not an automatic redirect" in fallback
    assert "no_holder" in fallback


def test_inbox_custody_and_answers_use_current_parsers_and_actual_message_ids() -> None:
    import oc_inbox_agent
    import oc_steer
    import oc_room

    strings = sum((_load_help_strings(entry_id=entry) for entry in
                   ("ib-how", "ib-reaches", "ib-sorts", "ib-batch", "ib-answer", "ib-relay")), [])
    text = "\n".join(strings)
    for current in (
        "passed_to", "ring-rooted", "already_answered", "already_relayed",
        "relay_key_mismatch", "oc.sh room answer M-<n> --file A",
        "original ask", "not a transcript parser",
    ):
        assert current in text
    commands = [line for line in strings if line.startswith("oc.sh ")]
    assert commands
    for command in commands:
        if command.startswith("oc.sh inbox_agent "):
            oc_inbox_agent.build_parser().parse_args(shlex.split(command.removeprefix("oc.sh inbox_agent ")))
        elif command.startswith("oc.sh steer "):
            args = oc_steer.build_parser().parse_args(shlex.split(command.removeprefix("oc.sh steer ")))
            assert args.file == "F"
            assert sum(bool(getattr(args, kind)) for kind in ("rules", "writes", "asks", "notice")) == 1
        elif command.startswith("oc.sh room answer "):
            args = oc_room.parser().parse_args(shlex.split(command.removeprefix("oc.sh room ")))
            assert args.target == "M-<n>"
            assert args.file == "A"


def test_inbox_automation_gaps_remain_explicit_without_a_compatibility_route() -> None:
    text = "\n".join(_load_help_strings(entry_id="ib-batch") +
                     _load_help_strings(entry_id="ib-sorts") +
                     _load_help_strings(entry_id="ib-today"))
    for current in (
        "not established", "automatic batch window", "watch coverage",
        "halt disposition", "automatic finish classification", "no compatibility route",
    ):
        assert current in text
    assert "reads that reply from the primary" not in text


def test_inbox_manager_directory_help_matches_current_seat_projection() -> None:
    text = "\n".join(_load_help_strings(entry_id="ib-c-managers"))
    for retired in ("programs_ask", "`watch` with kind", "Programs ask:", "Watch:"):
        assert retired not in text
    for current in ("seats", "dan_waits", "you_may_steer", "held", "no_holder",
                    "not_known", "stand-down", "not proof of handling"):
        assert current in text


def test_inbox_desk_history_help_names_the_live_room_reader() -> None:
    text = "\n".join(_load_help_strings(entry_id="ib-c-desk"))
    for retired in ("reads the ruling files", "reuses a window", "read_rulings",
                    "one record each", "runs `oc.sh desk history --json` off"):
        assert retired not in text
    for current in ("Room.desk_history", "core", "cursor", "every request",
                    "no cache", "not the live query authority"):
        assert current in text


def test_readme_inbox_maintainer_note_names_mail_custody_and_unresolved_automation() -> None:
    raw = (PANE_DIR / "README.md").read_text(encoding="utf-8")
    text = raw.split("The inbox tab describes", 1)[1].split("The program shapes tab", 1)[0]
    for current in ("Room", "Desk.record_inbox_relay", "correlated answers", "unresolved"):
        assert current in text
    assert "its routing in" not in text


def test_steer_help_uses_current_kinds_receipts_and_explicit_recording():
    import oc_room
    import oc_steer

    strings = _load_help_strings(entry_id="steer")
    text = "\n".join(strings)
    for obsolete in ("unless `--force`", "start a wait on it", "Every one of them means the steer worked",
                     "even without `--record`", "One of two flags", "Exit 0 delivered"):
        assert obsolete not in text
    for current in ("--rules", "--writes", "--asks", "caller-chosen kind", "next supported native pause",
                    "reply_to", "read-only delivery observation", "--record", "notes_ap",
                    "M number", "waiting", "passing", "passed", "not known", "returned"):
        assert current in text
    commands = [line for line in strings if line.startswith("oc.sh steer ")]
    assert commands
    for command in commands:
        args = oc_steer.build_parser().parse_args(shlex.split(command.removeprefix("oc.sh steer ")))
        assert args.file
        assert sum(bool(getattr(args, kind)) for kind in ("rules", "writes", "asks")) == 1

    program_strings = _load_help_strings(entry_id="cd-r-steer")
    kinds = set()
    for command in program_strings:
        if command.startswith("oc.sh steer "):
            args = oc_steer.build_parser().parse_args(shlex.split(command.removeprefix("oc.sh steer ")))
            kinds.update(kind for kind in ("rules", "writes", "asks") if getattr(args, kind))
            assert args.file
            if args.record:
                assert args.socket == "[ap:NOTES]"
        elif command.startswith("oc.sh room answer "):
            args = oc_room.parser().parse_args(shlex.split(command.removeprefix("oc.sh room ")))
            assert args.verb == "answer" and args.target == "M-<ask>" and args.file == "answer.md"
    assert kinds == {"rules", "writes", "asks"}

    conductor_strings = _load_help_strings(entry_id="conductors")
    reply = conductor_strings[conductor_strings.index("`Question from worker on [ap:S] (not Dan).`") + 2]
    commands = re.findall(r"`(oc\.sh room answer [^`]+)`", reply)
    assert commands
    for command in commands:
        args = oc_room.parser().parse_args(shlex.split(command.removeprefix("oc.sh room ")))
        assert args.verb == "answer" and args.target == "M-<ask>" and args.file == "F"


def test_manager_question_help_supports_asks_and_original_message_answers():
    text = "\n".join(_load_help_strings(entry_id="steer-manager"))
    for obsolete in ("refuses a Manager", "oc.sh timer", "run_manager", "unless `--force`",
                     "while the [[inbox agent]] covers"):
        assert obsolete not in text
    for current in ("oc.sh ask --manager inbox --file F --key KEY", "role:inbox", "role:primary",
                    "oc.sh room answer M-<n> --file A", "--wait", "--wait-on",
                    "original ask", "not proof of handling"):
        assert current in text
    edges = "\n".join(_load_help_strings(entry_id="edges"))
    assert "Managers can't be asked" not in edges
    assert "which sends a fixed text" not in edges


def test_allocator_window_overview_distinguishes_evidence_from_missing_policy():
    text = "\n".join(_load_help_strings(entry_id="al-windows"))
    for obsolete in ("Four rules, all of them code", "family_table", "read_logins",
                     "The reading calls it stale 15 minutes", "The ledger wakes a load itself"):
        assert obsolete not in text
    for current in ("read_provider_meters", "display_pace", "display-only",
                    "automatic window aggregation", "reset-segmented burn",
                    "not current output", "unresolved"):
        assert current in text


def test_allocator_window_examples_keep_numbers_as_history_not_live_calculation():
    for entry in ("al-w-logins", "al-w-windows", "al-w-lengths"):
        text = "\n".join(_load_help_strings(entry_id=entry))
        assert "historical" in text.lower()
        assert "not current output" in text
        assert "not compute" in text
    logins = "\n".join(_load_help_strings(entry_id="al-w-logins"))
    assert "0.383 + 0.085 + 0.441 = 0.909" in logins
    assert "0.836" in logins
    windows = "\n".join(_load_help_strings(entry_id="al-w-windows"))
    assert "monthly:code" in windows
    assert "ratio 1.58" in windows


def test_allocator_plan_help_does_not_turn_estimates_into_bands_or_zero_defaults():
    route = "\n".join(_load_help_strings(entry_id="al-w-route"))
    models = "\n".join(_load_help_strings(entry_id="al-w-models"))
    deepseek = "\n".join(_load_help_strings(entry_id="al-w-deepseek"))
    for current in ("aggregate_spend", "recorded provider", "not a quota burn"):
        assert current in route
    assert "missing allowance or price is not zero capacity" in models
    for obsolete in ("estimate is banded", "Banded from an estimate", "Both are banded",
                     "Code`", "not counted at all"):
        assert obsolete not in models + deepseek
    for current in ("own calls", "historical estimate", "not current output",
                    "no automatic bands", "unresolved"):
        assert current in deepseek


def test_allocator_planned_spike_help_keeps_stored_schedule_separate_from_spend():
    text = "\n".join(_load_help_strings(entry_id="al-spike"))
    for obsolete in ("spike_state", "spike_factor", "Code** lowers", "LOWERED column",
                     "first wake at which a named program spends"):
        assert obsolete not in text
    for current in ("reconcile_step", "pending", "late", "expired", "not compute",
                    "spend-triggered", "unresolved", "historical"):
        assert current in text


def test_allocator_decision_help_does_not_claim_missing_automatic_policy_outputs():
    text = "\n".join(_load_help_strings(entry_id="al-decides"))
    for obsolete in ("allocator is an Opus agent", "else 2", "Code** measures it",
                     "`runaways` in `build_posture`", "reading prints *Measured runaway:*"):
        assert obsolete not in text
    for current in ("policy intent", "current Room", "unresolved", "atomic directive",
                    "does not compute", "DeepSeek", "historical"):
        assert current in text
    # Dan's quotations are not rewritten with the surrounding explanation.
    assert '"Your job is to decide." "It\'s just best effort." "It just has to be in the right direction."' in text


def test_allocator_coverage_matrix_names_current_owners_and_unresolved_features():
    text = "\n".join(_load_help_strings(entry_id="al-covered"))
    for obsolete in ("**Yes**: code flags and heals", "Governed at defaults:",
                     "real resume lifts", "code lists it as drift", "estimate, banded"):
        assert obsolete not in text
    for current in ("display_pace", "not recorded", "reconcile_step",
                    "release_on_resume", "unresolved", "no automatic band"):
        assert current in text


def test_allocator_status_and_page_comparisons_are_explicitly_dated_history():
    today = "\n".join(_load_help_strings(entry_id="al-today"))
    pages = "\n".join(_load_help_strings(entry_id="al-pages"))
    for current in ("historical snapshot", "18 November 2026", "not current",
                    "Room", "unresolved"):
        assert current in today
    assert "Today is true now" not in today
    assert "Historical comparison" in pages
    assert "not current implementation" in pages
    for current in ("commit_directive_and_notify", "display_pace", "Room"):
        assert current in pages


def test_promotion_help_names_the_existing_lead_only_managed_act():
    import oc_promote

    strings = _load_help_strings(entry_id="cd-m-promote")
    text = "\n".join(strings)
    for obsolete in ("managed promotion act remains unresolved", "missing managed transition",
                     "transition remains unresolved", "until its managed transition has an actual owner"):
        assert obsolete not in text
    for current in ("program lead", "programs.promote", "compare-and-set", "idempotent",
                    "null kind", "zero Workflowy writes", "authored records", "unresolved"):
        assert current in text
    commands = [line for line in strings if line.startswith("oc.sh promote ")]
    assert len(commands) == 1
    args = oc_promote.parser().parse_args(shlex.split(commands[0].removeprefix("oc.sh promote ")))
    assert args.program == "[ap:ROOT]"
    assert args.json
    modes = "\n".join(_load_help_strings(entry_id="cd-modes"))
    assert "missing transition writer remains unresolved" not in modes
    assert "oc.sh promote" in modes


def test_archive_overview_does_not_promise_an_implemented_work_day_wait():
    text = "\n".join(_load_help_strings(entry_id="ab-workflowy"))
    for current in ("explicit cut", "Room.open_sessions", "work-day", "unresolved"):
        assert current in text
    assert "frozen pages that have waited out their window" not in text
    overview = "\n".join(_load_help_strings(entry_id="ab-how"))
    assert "stayed untouched through two work days" not in overview
    assert "config/archive.toml" in overview


def test_archive_work_day_help_preserves_policy_without_claiming_a_journal_planner():
    text = "\n".join(_load_help_strings(entry_id="ab-y-window"))
    for obsolete in ("Counted at each plan", "top 20 ripe roots", "`work_days`, `waited`"):
        assert obsolete not in text
    for current in ("policy intent", "not implemented", "frozen_report",
                    "no write-journal", "release", "unresolved"):
        assert current in text


def test_archive_export_help_names_current_verified_files_and_retry_ownership():
    text = "\n".join(_load_help_strings(entry_id="ab-y-export") +
                     _load_help_strings(entry_id="ab-y-delete"))
    for obsolete in ("export_pending", "a repeat cut gets a dated name",
                     "fewer nodes than the cut recorded is thrown away", "after the one cache refresh"):
        assert obsolete not in text
    for current in ("export_cut_dock", "-retry-N", "verified export kept",
                    "archive_delete", "node_count", "role:primary"):
        assert current in text


def test_carry_forward_help_names_room_selection_and_explicit_retry_handles():
    text = "\n".join(_load_help_strings(entry_id="ab-y-carry"))
    for obsolete in ("--forward", "Planner", "keep_targets", "window_problem",
                     "last 24 hours", "Never within an hour", "keep_writable",
                     "Residue and the Board", "finished programs that only await a seal"):
        assert obsolete not in text
    for current in ("Room", "--from BLOCK --to DOCK", "--container DOCK --handles PAGE",
                    "--handles-none", "role:primary", "sealed and unkept",
                    "not a pure status read", "missing"):
        assert current in text


def test_archive_notice_help_uses_one_daily_mail_receipt_and_status_facts():
    text = "\n".join(_load_help_strings(entry_id="ab-m-archive"))
    for obsolete in ("archive_schedule", "clean run sends nothing", "only once the program is large",
                     "in its next batch", "status` still lists the holds"):
        assert obsolete not in text
    for current in ("role:inbox", "Mail", "every applied run", "archive_daily --status",
                    "not proof", "current cast"):
        assert current in text
    assert '"I want the Manager empowered every time it learns a program failed to archive.' in text


def test_archive_freeze_help_does_not_invent_an_automated_sweep_or_backfill():
    text = "\n".join(_load_help_strings(entry_id="ab-y-who"))
    for obsolete in ("freeze sweep", "oc_freeze_sweep", "backfill freezes", "daily archive's own run tells it"):
        assert obsolete not in text
    for current in ("accepting owner", "actual evidence", "does not freeze", "no automatic"):
        assert current in text
    workflowy = "\n".join(_load_help_strings(entry_id="ab-workflowy"))
    assert "archive_schedule" not in workflowy.split("Your windows", 1)[0].split("The frozen state", 1)[0]


def test_archive_release_help_does_not_treat_a_record_as_grace_enforcement():
    text = "\n".join(_load_help_strings(entry_id="ab-y-release"))
    assert "release_state" not in text
    for current in ("record is not", "grace selection remains unresolved", "policy intent"):
        assert current in text


def test_archive_glossary_names_current_owners_without_retired_commands():
    text = "\n".join(_load_help_strings(entry_id="glossary"))
    # Other glossary groups are separately assigned; this assertion is bounded to archive tooling.
    for obsolete in ("oc.sh archive_schedule", "oc.sh freeze_sweep",
                     "seals the quick programs that are done and quiet"):
        assert obsolete not in text
    for current in ("archive_daily --status", "work-day selection remains unresolved",
                    "explicit carry handles", "accepting owner"):
        assert current in text


def test_archive_timer_summaries_use_combined_installation_and_fact_only_status():
    text = "\n".join(_load_help_strings(entry_id="ab-timers"))
    for obsolete in ("archive_schedule", "--sweep-apply", "oc-strands",
                     "installs that pair alone", "next run reports the missed day"):
        assert obsolete not in text
    for current in ("job:oc-archive-daily", "history install-capture", "combined",
                    "census", "systemd facts", "missed-slot diagnosis remains unresolved"):
        assert current in text


def test_archive_summary_distinguishes_explicit_acts_and_no_automatic_quick_seal():
    text = "\n".join(_load_help_strings(entry_id="ab-how"))
    for obsolete in ("archive_schedule", "A done quick program seals itself", "All of it runs by itself"):
        assert obsolete not in text
    for current in ("explicit cut", "attested daily", "does not seal open quick programs",
                    "unresolved", "actual receipt"):
        assert current in text
    pages = "\n".join(_load_help_strings(entry_id="ab-pages"))
    assert "No: a dry run without `--apply`, and it contests nothing" not in pages
    assert "writes a receipt" in pages


def test_program_survival_help_separates_authored_records_from_managed_bindings():
    text = "\n".join(_load_help_strings(entry_id="ab-y-survive"))
    assert "its state, its [[Brief|Briefs]], every worker's prompt" not in text
    for current in ("Room", "authored", "not a managed binding",
                    "per-invocation Brief", "unresolved", "not a recovery receipt"):
        assert current in text


def test_release_and_pause_ui_help_do_not_claim_unverified_enforcement():
    text = "\n".join(_load_help_strings(entry_id="ab-y-release"))
    for obsolete in ("choose **📤 Release**", "Work ends it.", "its record is kept",
                     "never archived with an old Manager Session", "It is off, and this build"):
        assert obsolete not in text
    for current in ("program_handle", "program", "by", "reason", "display-only",
                    "programs.set_pause", "automatic cancellation", "unresolved",
                    "not a verified release", "not an automatic age-based release"):
        assert current in text


def test_history_trim_help_uses_current_f2_plan_and_delivery_sequence():
    text = "\n".join(_load_help_strings(entry_id="ab-s-trim"))
    for obsolete in ("Once 7 days", "nine or ten days", "It seals itself",
                     "R1 to R7", "trim_plan", "Only a ★ on the program does"):
        assert obsolete not in text
    for current in ("sweep_purges", "Room.trim_facts", "pending", "planned", "passed",
                    "plan_returned", "no seven-day", "open program", "session and program"):
        assert current in text


def test_history_quick_field_distinguishes_lead_stop_from_purge_and_daily_archive():
    strings = _load_help_strings(entry_id="ab-s-trim")
    field = strings[strings.index("A quick program") + 1]
    assert "A done card is not an automatic seal" not in field
    for current in (
        "held quick lead", "--done", "open, unpaused", "no Keep mark",
        "--waiting", "program continues", "Non-lead workers",
        "actual session/program facts", "daily Workflowy archive does not seal",
    ):
        assert current in field


def test_history_full_original_help_preserves_per_engine_restore_boundaries():
    sessions = "\n".join(_load_help_strings(entry_id="ab-sessions"))
    restore = "\n".join(_load_help_strings(entry_id="ab-s-restore"))
    for obsolete in ("seal is 7 days old", "sealed]] for a week",
                     "A week after a program is sealed"):
        assert obsolete not in sessions
    for current in ("Claude and OpenCode", "Neon", "reduced History", "not a new raw"):
        assert current in sessions
    for current in ("restore_purged", "files-only", "imports", "does not launch",
                    "antigravity_not_archived", "purged", "restored"):
        assert current in restore


def test_history_seal_timing_counterparts_do_not_teach_a_seven_day_clock():
    scopes = ("archiving", "ab-how", "ab-y-release", "ab-y-sealed", "ab-pages", "glossary")
    strings = "\n".join(line for scope in scopes for line in _load_help_strings(entry_id=scope))
    for obsolete in ("Removed a week after the seal", "conversations are trimmed after a week",
                     "7 days after the later", "trimmed a week later",
                     "A week after the seal", "Trimming's 7 days",
                     "waits 7 days after"):
        assert obsolete not in strings
    for current in ("F2", "session close", "passed plan notice", "per-engine"):
        assert current in strings
