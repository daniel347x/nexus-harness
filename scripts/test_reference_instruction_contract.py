"""Current parser contracts for the repaired operator-guide sections."""
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "docs" / "REFERENCE.md"


def test_history_guide_names_explicit_facts_and_month_operands():
    text = " ".join((ROOT / "docs" / "session-history.md").read_text(encoding="utf-8").split())
    assert "oc.sh history facts --backfill --limit 20" in text
    for required in (
        "oc.sh history compact-month YYYY-MM",
        "`facts` requires `--backfill`", "`--limit` is optional",
        "positional month or `--month MONTH`", "`YYYY-MM` or `unknown`",
        "not capture or native restore",
    ):
        assert required in text


def test_history_guide_names_purge_replan_and_batch_operands():
    text = " ".join((ROOT / "docs" / "session-history.md").read_text(encoding="utf-8").split())
    assert "oc.sh history purge --batch BATCH_FILE --apply" in text
    for required in (
        "oc.sh history purge --key KEY --replan",
        "`--replan` requires `--key KEY`", "`--batch BATCH_FILE` requires `--apply`",
        "UTF-8 file of targets, not a batch id",
        "not a new required flag for ordinary `capture` or `status`",
    ):
        assert required in text


def test_history_guide_distinguishes_capture_exit_state_from_complete_coverage():
    text = " ".join((ROOT / "docs" / "session-history.md").read_text(encoding="utf-8").split())
    capture = text.split("The 15-minute `oc-history-capture.timer`", 1)[1].split(
        "### Read the recorded capture gaps", 1
    )[0]
    assert "not a capture-completion deadline" in capture
    for required in (
        "`failed`", "`unresolved`", "`incomplete`", "`deferred`",
        "`neon_without_transcript_path`", "exit 0", "not complete source coverage",
        "`history status`", "stored receipts", "fifteen-minute coverage remains required",
    ):
        assert required in capture


def test_uncaptured_source_describes_recorded_gaps_not_a_native_backup_census():
    import ast

    module = ast.parse((ROOT / "scripts" / "oc_uncaptured.py").read_text(encoding="utf-8"))
    text = " ".join(ast.get_docstring(module).split())
    assert "recorded gaps" in text
    for required in (
        "not a census of every native conversation",
        "not a lossless-backup or successful-capture certificate",
        "60 seconds", "``--backend all``", "``--include-born``",
        "explicit ``--since`` and ``--until`` bounds",
    ):
        assert required in text


def test_history_guide_names_uncaptured_birth_bounds_and_display_limits():
    text = " ".join((ROOT / "docs" / "session-history.md").read_text(encoding="utf-8").split())
    assert "uncaptured --backend all" in text
    for required in (
        "default backend is `opencode`", "`never`", "`stale`", "60 seconds",
        "`--include-born` requires both `--since` and `--until`",
        "not a native-store census", "`--all`", "`--json`",
        "all stale rows", "24 hours", "20 displayed rows",
        "do not enlarge the selected backend or time window",
    ):
        assert required in text


def test_relay_guide_delegated_checks_consume_typed_verdicts_during_explicit_steps():
    text = " ".join((ROOT / "docs" / "relay.md").read_text(encoding="utf-8").split())
    checks = text.split("`--piece-check-ruling` and `--piece-check-agent` arm", 1)[1].split(
        "The checker's socket holds", 1
    )[0]
    assert "applies the checker's one line" not in checks
    for required in (
        "explicit `relay step` calls", "passed input ring", "committed typed verdict",
        "one keyed BACK", "one-follow-up", "two-failed-attempt",
        "no-extra-wake progression remains required",
    ):
        assert required in checks


def test_relay_guide_reuses_stage_rings_and_names_active_session_cancellation():
    text = " ".join((ROOT / "docs" / "relay.md").read_text(encoding="utf-8").split())
    stage = text.split("Advance the series with", 1)[1].split("`resume` admits", 1)[0]
    assert "`cancel` lets a running leg land" not in stage
    for required in (
        "existing canonical ring", "relay wait --series", "close_stage_session",
        "leg, piece-check and audit sessions", "actual Room", "not proof",
    ):
        assert required in stage


def test_relay_guide_command_index_includes_the_immediate_wait_door():
    text = (ROOT / "docs" / "relay.md").read_text(encoding="utf-8")
    commands = text.split("## Commands", 1)[1].split("The series' one record", 1)[0]
    assert 'bash scripts/oc.sh relay wait --series "[ap:SERIES]" [--json]' in commands
    assert 'bash scripts/oc.sh relay step [--series "[ap:SERIES]"] [--json]' in commands


def test_relay_guide_registration_failure_can_follow_committed_arming():
    text = " ".join((ROOT / "docs" / "relay.md").read_text(encoding="utf-8").split())
    registration = text.split("Every new arming refuses", 1)[1].split(
        "`relay artifacts` reads", 1
    )[0]
    assert "failed registration does not stop arming" not in registration
    for required in ("already committed", "raises", "Room", "required"):
        assert required in registration


def test_relay_guide_keeps_artifact_cleanup_separate_from_seal():
    text = " ".join((ROOT / "docs" / "relay.md").read_text(encoding="utf-8").split())
    lifetime = text.split("`--scratch` (default", 1)[1].split(
        "Workflowy reports, entry points", 1
    )[0]
    assert "repeat seals retry failures" not in lifetime
    for required in (
        "listed only", "not removed by seal", "already_sealed", "artifact owner",
        "at seal", "required",
    ):
        assert required in lifetime


def test_daily_archive_reference_distinguishes_cleanup_labels_from_root_removal():
    text = " ".join(_section("Archive daily").split())
    assert "nested `removed` and `held`" in text
    for required in (
        "outcomes `archived` and `would_archive`",
        "`already_archived` does not enter this cleanup branch",
        "`cleaned` and `would_clean` are wrapper labels",
        "not proof that every root was removed",
        "complete cleanup accounting remains required",
    ):
        assert required in text


def test_daily_archive_reference_distinguishes_notice_identity_from_an_answer():
    text = " ".join(_section("Archive daily").split())
    assert "kind `notice`" in text
    for required in (
        "archive-daily:<started ISO>:<body SHA-256>",
        "`reply_to` is not supplied",
        "not an answer to an ask",
        "stored message id", "Room", "passing is not handling",
    ):
        assert required in text


def test_server_lifecycle_distinguishes_instruction_updates_from_installed_files():
    text = (ROOT / "docs" / "server-lifecycle.md").read_text(encoding="utf-8")
    activation = " ".join(text.split("## Activate changes without a restart", 1)[1]
                          .split("\n## ", 1)[0].split())
    assert "epoch baseline" in activation
    for required in (
        "durable instruction-update notices", "actual Location",
        "not proof that a particular session received",
        "advisory source, not a running-binary observation",
    ):
        assert required in activation
    assert "updates reach a running session at its next turn" not in activation
    assert "`~/AGENTS.md` reaches new sessions; existing sessions retain" not in activation


def test_self_fork_reference_distinguishes_input_guidance_from_report_and_packet_effects():
    text = REFERENCE.read_text(encoding="utf-8")
    reads = text.split("**Its reads**", 1)[1].split("**Its result.**", 1)[0]
    assert "report-before-stop reminder" in reads
    assert "without `--close`" in reads
    assert "not a report commit" in reads
    assert "does not gather or attach these groups" in reads
    assert "Automatic collection, packet delivery, saving and retention" in reads


def test_server_lifecycle_retires_known_quick_carrier_only():
    text = (ROOT / "docs" / "server-lifecycle.md").read_text(encoding="utf-8")
    install = " ".join(text.split("4. Installs `config/opencode.json`", 1)[1].split("\n5.", 1)[0].split())
    assert "also staged to the legacy" not in install
    assert "retires only the known managed quick-worker file at" in install
    assert "`agent_catalog.QUICK_WORKER_DIR/AGENTS.md` (`/var/lib/opencode-companion/quick-worker`)" in install
    assert "`unlink(missing_ok=True)`" in install
    assert "absent is already retired, there is no quick-directory preflight, and the shared Location directory is not removed" in install
    assert "/var/lib/opencode-companion/quick-worker" in install
    assert "before installed mutations" not in install


def test_server_lifecycle_separates_shared_worker_location_from_effective_loading():
    text = (ROOT / "docs" / "server-lifecycle.md").read_text(encoding="utf-8")
    install = " ".join(text.split("4. Installs `config/opencode.json`", 1)[1].split("\n5.", 1)[0].split())
    assert "every conductor, seat, helper and worker" not in install
    for current in (
        "quick, cast, standing and daily sessions use the shared worker Location",
        "`QUICK_DIR` = `CAST_CWD`",
        "--cwd", "forwarded unchanged",
        "`sessions.prompt_source` remains `NULL`",
        "not proof of effective native instruction loading",
    ):
        assert current in install


def _section(heading: str) -> str:
    text = REFERENCE.read_text(encoding="utf-8")
    return text.split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]


def test_boom_source_docs_separate_live_brief_gaps_from_fixture_orientation():
    import inspect
    import oc_view_story

    gather_doc = inspect.getdoc(oc_view_story.gather_program)
    frame_doc = inspect.getdoc(oc_view_story.frame_text)
    assert "Room-backed Brief assignments remain not known" in gather_doc
    assert "historical reports, Briefs and Conductor numbers stay whole" not in gather_doc
    assert "non-Room fixture inputs" in frame_doc
    assert "does not discover invocation Briefs" in frame_doc


def test_boom_reference_packet_and_gatherer_frame_do_not_invent_live_brief_readings():
    text = " ".join(REFERENCE.read_text(encoding="utf-8").split())
    evidence = text.split("**Evidence and storage.**", 1)[1].split(
        "**Destination 2 Boom authority", 1
    )[0]
    packet = text.split("**The standing account's packet**", 1)[1].split(
        "**Failure and affordability.**", 1
    )[0]
    assert "historical/current Briefs" not in evidence
    assert "registry's Briefs and reports" not in evidence
    assert "seed's StageConfiguration" not in evidence
    for current in (
        "live-only scry", "archive-inclusive omission metadata", "Room-backed tenure history",
        "Current Briefs: not known", "non-Room fixture inputs",
        "live ConductorState", "stage_config_handle", "cut ledger",
    ):
        assert current in evidence
    assert "Room-backed invocation Briefs remain not known" in packet
    assert "not a discovered invocation reading set" in packet


def test_boom_emitted_source_order_does_not_promise_current_briefs():
    import oc_view_story

    result = oc_view_story.select_sources([], {}, program_kind="full")
    order = result["text"].split("Source order:", 1)[1].split("\n\n", 1)[0]
    assert "/SkyView/current Briefs" not in order
    assert "selected orientation" in order
    assert "Room-backed invocation Briefs are not known" in order
    assert "Source order is not authority" in order


def test_boom_lifecycle_reference_distinguishes_agent_groups_from_explicit_models():
    text = " ".join(REFERENCE.read_text(encoding="utf-8").split())
    lifecycle = text.split("**Every boom seat's lifecycle.**", 1)[1].split(
        "**Tool mode: every question, answered by one agent with tools**", 1
    )[0]
    for obsolete in (
        "company-facing: Grok", "environment twin", "rung 0",
        "even at a wall, with a warning", "one built-in default",
        "One posture reading", "never waiting or failing the boom",
    ):
        assert obsolete not in lifecycle
    for current in (
        "Room.allocator_ladders", "Room.program(P).excluded_families",
        "Room.allocator(P).closed_families", "passed_over",
        "requested agent", "pooled group", "remaining ladder groups",
        "explicit model", "not swapped", "unmapped role", "ladder_exhausted",
        "largest minimum remaining fraction", "not a warning-based default",
    ):
        assert current in lifecycle


def test_boom_lifecycle_reference_uses_room_completion_and_recorded_retry_gates():
    text = " ".join(REFERENCE.read_text(encoding="utf-8").split())
    lifecycle = text.split("**Every boom seat's lifecycle.**", 1)[1].split(
        "**Tool mode: every question, answered by one agent with tools**", 1
    )[0]
    for obsolete in (
        "one nudge", "UNKNOWN_BOUND_SECONDS", "3 hours", "turn end unknown",
        "A trim is one further turn", "at most two", "seat.backend_supports_resume",
        "does not deliver the trim assignment", "prepares trim instructions",
    ):
        assert obsolete not in lifecycle
    for current in (
        "Room.session", "Room.open_state_watch", "stop_kind", "close_requested_at",
        "attempt-scoped", "no unknown-state deadline", "no same-seat nudge",
        "launcher_exited_before_writeback", "one recorded attempt", "no second selection",
        "prepared launch inputs", "dispatch_two_tx", "pool", "ladder", "rung",
    ):
        assert current in lifecycle


def test_reading_seat_examples_separate_assignment_from_generation_resume():
    text = _section("Read once, independent seat jobs")
    for obsolete in ("--pre-pass", "--extend", "--line", "sol-fast",
                     "resume RETURNED_BASE_ID --socket"):
        assert obsolete not in text
    assert "--agent AGENT --lead" in text
    assert "oc.sh steer --sid BASE_ID --writes --file F" in text
    assert "does not reassign the recorded socket" in text
    assert "no pre-pass-specific extension" in text


def test_manifest_base_reference_describes_literal_input_and_actual_session_identity():
    text = " ".join(_section("Seat bases, follow-ups and live model preflight").split())
    assert "- **Manifest seat bases" in text
    base = text.split("- **Manifest seat bases", 1)[1].split("- **Thinking level", 1)[0]
    for current in ("## Manifest", "literal text", "role: base", "Manifest page as its socket",
                    "actual session id", "new create key", "not content-addressed reuse",
                    "does not parse or render", "automatic rendering and item-error parity"):
        assert current in base
    for obsolete in ("kind=warm", "answers `ACK`", "byte-identical `create` reuses"):
        assert obsolete not in base


def test_reading_reference_does_not_teach_a_snapshot_handle_as_a_base_session():
    text = " ".join(_section("Read once, independent seat jobs").split())
    assert "`sb-" not in text
    assert "actual returned base session id" in text
    assert "Manifest AP is the input page, not the native session id" in text


def test_reading_reference_uses_native_usage_not_seat_info_for_cache_comparisons():
    text = " ".join(_section("Read once, independent seat jobs").split())
    assert "`oc.sh seat info` shows the first" not in text
    for current in ("`oc.sh seat info ID` reads declared Room session fields",
                    "`--tail N` is display-only", "actual native assistant-call usage",
                    "not a generated cache-hit account", "not an automatic CLI report"):
        assert current in text


def test_reading_reference_describes_room_warmth_and_queued_notices_not_idle_calls():
    text = " ".join(_section("Read once, independent seat jobs").split())
    assert "**Owned Claude base warmth.**" in text
    warmth = text.split("**Owned Claude base warmth.**", 1)[1].split(
        "**Cache evidence.**", 1
    )[0]
    for current in ("Room.warm_bases", "waiting rings", "context_at", "50 minutes",
                    "job:oc-base-warm", "queued Mail notice", "not a direct native call",
                    "only a sealed program", "not done or halted", "release SESSION",
                    "arm SESSION --max-age SECONDS"):
        assert current in warmth
    for obsolete in ("idle-only call", "until owner release, program done/halted/sealed"):
        assert obsolete not in warmth


def test_seat_reference_keeps_two_transaction_starts_distinct_from_keyed_replies():
    text = " ".join(_section("Seat bases, follow-ups and live model preflight").split())
    first_input = text.split("- **First-input idempotency", 1)[1]
    assert "commits session identity and M1 atomically" not in first_input
    for current in ("separate transactions", "Room.message_by_key", "actual Room session",
                    "unknown result", "not a native delivery guarantee"):
        assert current in first_input


def test_seat_follow_up_reference_uses_real_room_and_input_contract():
    text = _section("Seat bases, follow-ups and live model preflight")
    for obsolete in ("--check-only", 'resume SID --socket', "fork a fresh seat past"):
        assert obsolete not in text
    assert "NO input" in text
    assert "OpenCode has no generation resume" in text
    assert "oc.sh room session SID --json" in text
    assert "not known" in text


def test_fresh_seat_effort_reference_uses_catalog_and_selected_requests():
    text = _section("Seat bases, follow-ups and live model preflight")
    level = " ".join(text.split("**Thinking level (`--variant`):**", 1)[1]
                     .split("- **Follow-up input:**", 1)[0].split())
    assert "agent file" not in level
    for current in ("config/agents.toml", "agent_catalog", "selected request",
                    "ladder candidate", "explicit `--variant`", "not generated Markdown"):
        assert current in level


def test_base_fork_effort_reference_keeps_native_routes_distinct():
    text = _section("Seat bases, follow-ups and live model preflight")
    level = " ".join(text.split("**Thinking level (`--variant`):**", 1)[1]
                     .split("- **Follow-up input:**", 1)[0].split())
    assert "every fork copies it" not in level
    for current in ("OpenCode `fork --base`", "recorded", "explicit `--model`",
                    "self-fork", "Generation resume", "effective model", "cache"):
        assert current in level


def test_reference_layout_names_catalog_registration_not_agent_files():
    text = _section("What lives here")
    row = next(line for line in text.splitlines() if line.startswith("| `agents/` |"))
    assert "agents/agent/*.md" not in row
    for current in ("config/agents.toml", "agent_catalog", "rendered",
                    "agents/prompts/**", "agents/memory/*.md"):
        assert current in row


@pytest.mark.parametrize("row", ("ANALYST.wallclock", "ANALYST.{tower|veto}"))
def test_optimizer_launch_reference_includes_captured_socket_and_program(row):
    text = _section("The wall-clock optimizer: `oc.sh optimizer`")
    command = next(
        part for part in text.split("`")
        if part.startswith("oc_seat.sh quick ") and f"--row {row}" in part
    )
    assert '--socket "[ap:PASS]"' in command
    assert '--program "[ap:ROOT]"' in command


def test_optimizer_once_over_reference_names_its_captured_socket_not_a_parent():
    text = " ".join(_section("The wall-clock optimizer: `oc.sh optimizer`").split())
    once_over = text.split("- `once-over [--dry-run]`:", 1)[1].split("- `install ", 1)[0]
    assert "socket=socket_ap, program=None" in once_over
    assert "pass socket" in text
    assert "parent operand" in text


def test_optimizer_digest_reference_uses_recorded_classification_not_socket_titles():
    text = " ".join(_section("The wall-clock optimizer: `oc.sh optimizer`").split())
    digest = text.split('- `digest "[ap:ROOT]"', 1)[1].split("- `once-over", 1)[0]
    assert "current Workflowy cache title" not in digest
    for current in (
        "assignment_purpose", "allocator_providers.declared_rows()", "IMPL.",
        "parentage never classifies", "not known", "no socket-title or Workflowy-cache classification",
        "not a productive-time or utilization certificate",
    ):
        assert current in digest


def test_optimizer_digest_reference_does_not_promise_native_hook_clocks():
    text = " ".join(_section("The wall-clock optimizer: `oc.sh optimizer`").split())
    digest = text.split('- `digest "[ap:ROOT]"', 1)[1].split("- `once-over", 1)[0]
    assert "timed from the host's own hook records" not in digest
    for current in (
        "Room program members", "sessions.program",
        "Claude phases are unavailable", "problems and unsupported",
        "question-wait and audit-gating measurements remain required",
    ):
        assert current in digest


def test_manager_fork_reference_names_conditional_boundary_and_title():
    text = _section("Manager forks")
    assert "OpenCode self-forks require" in text
    assert "`oc_self_fork`" in text
    assert "--before MESSAGE_ID" in text
    assert "--fork-self --title 'Short title'" in text


def test_root_readme_self_fork_names_the_title_and_actual_opencode_boundary():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    forks = text.split("### Quick programs and forks\n", 1)[1].split("\n## ", 1)[0]
    for current in ("--fork-self --title 'Short title'", "OpenCode", "`oc_self_fork`",
                    "--before MESSAGE_ID", "actual native boundary"):
        assert current in forks


def test_root_readme_fork_ring_is_not_a_launched_program_completion_receipt():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    forks = text.split("### Quick programs and forks\n", 1)[1].split("\n## ", 1)[0]
    assert "its program is running or done" not in forks
    for current in ("first input", "`M-‹n›`", "not a program-completion subscription",
                    "report validation", "actual Room outcome"):
        assert current in forks


def test_root_readme_fork_report_keeps_page_and_authored_projection_gaps_explicit():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    forks = text.split("### Quick programs and forks\n", 1)[1].split("\n## ", 1)[0]
    for current in ("existing receipt", "structured", "post-commit", "automatic result-page",
                    "full authored-report projection", "unresolved"):
        assert current in forks


def test_root_readme_boom_names_current_single_writer_and_answerer_routes():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for obsolete in ("OC_VIEW_RESEARCH_AGENT", "--research-agent", "boom_gatherers"):
        assert obsolete not in text
    for current in ("freshly collected deterministic packet", "one shared writer",
                    "one tool-enabled answering agent", "not a crop of the packet file"):
        assert current in text


def test_root_readme_boom_answerer_uses_current_ladder_policy_not_a_fixed_model():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "boom_answerers`, Claude Opus 5.5 by default" not in text
    for current in ("--answer-agent AGENT", "The ladder name does not fix the current model",
                    "Room program exclusions and pool closures"):
        assert current in text
    # The sealed standing writer is a distinct route with its own real default.
    assert "the sealed writer defaults to `claude-opus-5-5:high`" in text


def test_root_readme_history_distinguishes_stored_answers_from_pending_questions():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for current in (
        "Every stored answered question", "newest ten", "newest answered first",
        "`--limit 0` or `--all`", "not pending questions",
        "`oc.sh view --answer RUN`", "verified stored result without a new build",
    ):
        assert current in text


def test_root_readme_no_summary_names_its_now_view_scope():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "without `-v`, `--no-summary` changes nothing" not in text
    assert "`--no-summary` belongs to the NOW view" in text
    assert "with a named program, use `-v --no-summary`" in text


def test_root_readme_boom_frame_does_not_promise_discovered_invocation_briefs():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "behind one always-read frame (the 📇 card, the SkyView, the current Briefs)" not in text
    for current in (
        "selected orientation", "Room-backed invocation Briefs are not known",
        "root-note registry", "does not reconstruct", "remains required",
    ):
        assert current in text


def test_root_readme_named_boom_rows_are_room_facts_not_authored_registry_bindings():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "prints active plus the last 3 registry rows" not in text
    for current in (
        "Room's program, seat, report and open-session facts",
        "latest three collected Conductor rows",
        "not the authored root-note registry",
        "does not discover an invocation reading set",
    ):
        assert current in text


def test_root_readme_sealed_writer_setting_is_not_a_generation_certificate():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "the sealed writer defaults to `claude-opus-5-5:high`" in text
    assert "That default is a setting, not proof of a successful generation" in text
    assert "current producer/callee integration still requires repair" in text


def test_root_readme_verbose_card_is_the_room_projection_not_four_fixed_fields():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "four short fields kept with `oc.sh card`" not in text
    for current in ("`ProgramCards.load`", "whole card renderer", "retained prose",
                    "Owed and report facts", "not the program's root note"):
        assert current in text


def test_root_readme_verbose_selection_keeps_rounds_and_minimum_running_context():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "plus the newest running ones up to 10" not in text
    for current in ("newest observed round", "previous Conductor's closing-turn selection",
                    "at least three running programs", "every collected program"):
        assert current in text


def test_pane_readme_describes_current_session_readers_and_known_ui_gap():
    text = (ROOT / "transcription-pane" / "README.md").read_text(encoding="utf-8")
    for obsolete in ("oc.sh unbog show --json", "oc_meta.places", "Meta's answers",
                     "browser census consumer", "reader-contract gap"):
        assert obsolete not in text
    assert "Room.running_sessions" in text
    assert "os_probes.list_processes" in text
    assert "safeToSignIn" in text


def test_pane_readme_usage_and_boom_have_no_retired_build_flags():
    text = (ROOT / "transcription-pane" / "README.md").read_text(encoding="utf-8")
    assert "oc.sh usage --account LABEL --refresh" not in text
    assert "Automatic force reads use `--refresh-only`" not in text
    assert "carry `--no-chinese`" not in text
    assert "The App cannot initiate generation" in text
    assert "Room.boom" in text
    assert "History reads carry no build flags" in text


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
        "--research-agent", "--helper-agent", "--combiner-model",
    ):
        assert obsolete not in text
    for current in (
        "Room.program(P).excluded_families", "--programless --exclusions FAMILIES",
        "read_stage_exclusions", "choose_boom_seat", "exclusions_not_recorded",
        "read-only App", "finder policy inheritance",
        "no automatic exclusion-policy inheritance", "one recorded attempt",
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
    import prompt_composer

    root = ROOT / "agents" / "prompts" / "overlays"
    claude = (root / "claude_manager_runtime.md").read_text(encoding="utf-8")
    agy_composed = prompt_composer.compose("agy_manager", strict=True)["text"]
    assert 'oc.sh seat quick --socket "[ap:JOB]" --helper --no-wait' in claude
    assert 'oc.sh seat quick --agent … --socket "[ap:JOB]"' in agy_composed


def test_archive_cut_reference_requires_explicit_pages_and_one_destination():
    import oc_archive_cut

    text = _section("Archive cut at a wave boundary")
    for obsolete in ("[--list]", "--snapshot ", "--read-route", "--scry-dir",
                     "--keep-scry", "--inventory-out", "--plan-out", "OC_ARCHIVE_"):
        assert obsolete not in text
    for current in ('--pages "[ap:PAGE]" --target "[ap:DOCK]"',
                    '--create-target --parent "[ap:PARENT]"',
                    'archive_cut target "[ap:PROG]" "[ap:DOCK]"',
                    'archive_cut export "[ap:DOCK]"',
                    "--attest-snapshot", "--attest-dock", "--attest-apply",
                    "does not select pages automatically", "after` and `before` are null"):
        assert current in text
    parsed = oc_archive_cut._build_main_parser().parse_args(
        ["[ap:PROG]", "--pages", "[ap:PAGE]", "--target", "[ap:DOCK]"]
    )
    assert parsed.pages == ["[ap:PAGE]"]
    assert parsed.target == "[ap:DOCK]"


def test_frozen_reference_does_not_claim_a_sweep_or_computed_ripeness():
    text = _section("The frozen state: freeze, unfreeze, frozen, pin, unpin, release")
    for obsolete in ("What the sweep reads", "**S1**", "**S5**", "--by Dan", "--via app:",
                     "ripe vs waiting", "work-day evidence", "before calling the daemon"):
        assert obsolete not in text
    for current in ("Room.program", "node.freeze.status", "no computed ripeness",
                    "does not enforce the work-day window or release grace",
                    "work-based cancellation", "not proved by recording a release"):
        assert current in text


def test_daily_archive_reference_names_attested_owner_and_fact_only_status():
    text = _section("Archive daily")
    status = text.split("**Is archiving working?**", 1)[1]
    for obsolete in ("--program", "--export-only", "--sealed-only", "--min-mib", "--limit N",
                     "quick seals", "daily/schedule/holds.json", "oc_steer.ARCHIVE_CAP"):
        assert obsolete not in text
    for current in ("job:oc-archive-daily", "Room.archive_target",
                    "archive_sealed_after_days", "does not seal open quick programs",
                    "work-day and release-grace eligibility",
                    "one Mail notice to `role:inbox`", "not a per-program preview"):
        assert current in text
    assert "systemd facts only" in status
    assert "not the newest report" in status
    assert "no healthy-versus-failed exit verdict" in status


def test_carry_reference_uses_room_inventory_and_explicit_retry_identity():
    text = " ".join(_section("Carry forward: archive old Manager Sessions").split())
    for obsolete in ("--forward", "last 24 hours", "cut lock", "keep_writable.nodes",
                     "can be sealed from the Manager App afterwards"):
        assert obsolete not in text
    for current in ("Room.programs", "Room.marks", "lifecycle is `open`",
                    '--from "[ap:OLD]" --to "[ap:CURRENT]"',
                    '--container "[ap:BOX]" --handles "[ap:CARRIED]"',
                    '--container "[ap:BOX]" --handles-none',
                    "sealed and unkept", "does not read Residue or Board",
                    "keeps the verified file"):
        assert current in text


def test_manager_gap_guide_uses_one_connect_and_room_facts():
    text = (ROOT / "docs" / "claude-headless-manager.md").read_text(encoding="utf-8")
    for obsolete in ("Required launch/Send/steer calls wait through",
                     "no elapsed cutoff on that", "account-admission ticket",
                     "120-second", "twelve-second", "one follower follows `changes`",
                     "query the original receipt", "required callers wait through a connection gap"):
        assert obsolete not in text
    for current in ("HostNotSent", "HostReplyLost", "connect_wait", "Room.session",
                    "claude_context_mcp.bound_call", "no host wait or context cache",
                    "not an automatic re-admission", "Missing producer receipts remain unresolved"):
        assert current in " ".join(text.split())
    assert "#host-gaps-one-attempt-transport-and-recorded-state" in text


def test_manager_restart_guide_separates_operation_outcomes_from_fleet_notices():
    text = (ROOT / "docs" / "claude-headless-manager.md").read_text(encoding="utf-8")
    for obsolete in ("New notices have a hard", "next queued restart/switch",
                     "Notice episodes retain", "use the guarded restart, not `--warm`"):
        assert obsolete not in text
    for current in ("terminal Windows pop-up", "selection_answer", "not a fleet migration",
                    "automatic continuation and coverage remain unresolved"):
        assert current in " ".join(text.split())


def test_host_client_guide_does_not_promote_legacy_wait_into_retry():
    text = (ROOT / "docs" / "claude-headless-host.md").read_text(encoding="utf-8")
    assert "`connect_wait=True` waits only here" not in text
    assert "legacy `connect_wait` and `on_reconnect` keywords are unused" in text
    assert "one connect attempt" in text


def test_history_guide_installation_names_all_four_timer_pairs():
    text = (ROOT / "docs" / "session-history.md").read_text(encoding="utf-8")
    assert "validates both timers" not in text
    for current in ("capture, sweep, daily archive and census", "combined installer",
                    "field_ownership.toml"):
        assert current in text


def test_manager_collection_guide_does_not_teach_removed_host_flags_or_predicates():
    text = (ROOT / "docs" / "claude-headless-manager.md").read_text(encoding="utf-8")
    for obsolete in ("--collection-threshold", "--collection-cadence",
                     "collection.collection_refusal", "collection_native_proof",
                     "close_input", "Settled automatic collection",
                     "launch.collector_envelope", "make settled seats collectable",
                     "failure warns and uses pipes"):
        assert obsolete not in text
    for current in ("Automatic process collection remains unresolved", "Host.serve",
                    "channels.tail_tick", "F2 purge is not an idle-process collector",
                    "does not replace native processes", "no three-hour collection certificate"):
        assert current in " ".join(text.split())


def _boom_readme() -> str:
    text = (ROOT / "transcription-pane" / "README.md").read_text(encoding="utf-8")
    return " ".join(text.split("### 💥 Boom in View:", 1)[1].split("\n### ", 1)[0].split())


def test_boom_readme_separates_room_reads_from_the_only_list_child():
    text = _boom_readme()
    for obsolete in ("on a worker thread", "Identical requests in flight share one child",
                     "kept 10 minutes", "through `--answer RUN --json`",
                     "through `--wait-on`"):
        assert obsolete not in text
    for current in ("Room.boom", "Room.boom_answer",
                     "oc_view_cache.Cache.questions", "only CLI child",
                     "cacheHit: false", "Boom.touch", "no bridge worker thread",
                     "Those three read modes start no CLI child"):
        assert current in text


def test_boom_readme_does_not_certify_static_cast_as_program_admission():
    text = _boom_readme()
    for obsolete in ("restricted/company-facing program (rule:no_chinese) is offered no",
                     "defaults and environment overrides decide",
                     "one program's permitted agents", "companyFacing", "nonChinese"):
        assert obsolete not in text
    for current in ("The App cannot initiate generation, select a cast or compose a question",
                     "There is no App producer or operation observer"):
        assert current in text


def test_boom_readme_preserves_the_actual_enqueue_integration_gap():
    text = _boom_readme()
    for current in ("There is no App producer or operation observer",
                     "no managed failure is turned into successful empty data",
                     "without registering Boom state",
                     "full program projection remains an integration requirement"):
        assert current in text
    assert "Boom.enqueue_run" not in text
    assert "boom_enqueue_unavailable" not in text


def test_boom_readme_preserves_browser_progress_gap_and_question_answer_shape():
    text = _boom_readme()
    for current in ("record.answer", "top-level `text` and `body`",
                     "A question choice never replaces the standing account",
                     "actual pending/error run facts", "Each selection names its permanent record",
                     "start.sh restart FIRST", "actual resident ancestry"):
        assert current in text


def _account_readme() -> str:
    text = (ROOT / "transcription-pane" / "README.md").read_text(encoding="utf-8")
    return " ".join(text.split("### Claude accounts:", 1)[1].split("\n## Teams ", 1)[0].split())


def test_account_readme_uses_recorded_warning_thresholds_not_fixed_token_dates():
    text = _account_readme()
    for obsolete in ("three days before", "unchanged earliest cutoff", "early cutoff and final date"):
        assert obsolete not in text
    for current in ("claude_login_warn_lead_s", "claude_signin_reminder_days",
                    "not an annual-token expiry estimate", "fresh account-status read"):
        assert current in text


def test_account_readme_distinguishes_app_selector_act_and_room_counts_from_cli():
    text = _account_readme()
    for obsolete in ("actual process-account counts", "runs `oc.sh claude_accounts use LABEL --json` once",
                     "restarts the host once genuine Claude work is quiet",
                     "are listed durably and ended"):
        assert obsolete not in text
    for current in ("commit_selection", "expected_version", "Room.open_sessions",
                    "not a host-process census", "no automatic fleet migration",
                    "restart_operations"):
        assert current in text


def test_account_readme_usage_route_does_not_teach_removed_cache_or_renewal():
    text = _account_readme()
    for obsolete in ("within five minutes of expiry", "one bounded background cache",
                     "A banked-only 429", "no poll — `refresh=1` included",
                     "Claude Code `-p /context`"):
        assert obsolete not in text
    for current in ("schemaVersion: 1", 'backend: "usage"', "oc_subscriptions.readings",
                    "providers", "accounts", "saved_error", "saved_readings",
                    "Other queries", "are 400", "HTTP 200", "HTTP 503"):
        assert current in text


def test_account_readme_neon_does_not_invent_manual_or_hourly_reading_routes():
    text = _account_readme()
    for obsolete in ("--mode record", "next hourly native read", "One shared batch serves every view"):
        assert obsolete not in text
    for current in ("provider-filtered", "provider=neon", "Every enrolled Neon login",
                    "providers[].active", "dated `saved` windows", "no manual attribution writer"):
        assert current in text


def test_manager_guide_distinguishes_cli_status_from_app_running_account_projection():
    text = (ROOT / "docs" / "claude-headless-manager.md").read_text(encoding="utf-8")
    assert "Status retains `active` as an alias" not in text
    for current in ("`selection` and `default_for_new_work`", "`signin` and `watch`",
                    "App-only", "not a process census"):
        assert current in " ".join(text.split())


def test_reference_proxy_observation_does_not_teach_seat_wait_or_info_relay():
    text = REFERENCE.read_text(encoding="utf-8")
    text = " ".join(text.split("- **Workflowy daemon restarts:**", 1)[1]
                    .split("Numerical accounting stays", 1)[0].split())
    for obsolete in ("seat wait", "seat info SID --relay", "final text 2 min", "5 UNKNOWN",
                     "raw retry", "still running at `--max`"):
        assert obsolete not in text
    for current in ("/_proxy/status", "no duration threshold", "Room.session",
                    "not a completion or hang verdict", "oc_stream_status.status_lines"):
        assert current in text


def test_reference_native_info_has_only_room_fields_and_optional_display_tail():
    text = " ".join(_section("Rings and native session inspection (`oc.sh ring`, `oc.sh seat info`)").split())
    assert "--diagnostics" not in text
    assert "committed `turn_reply`" not in text
    for current in ("Room.session", "--tail N", "display-only", "not native delivery proof"):
        assert current in text


def test_pane_sub_session_guide_does_not_teach_a_caller_stamp():
    text = (ROOT / "transcription-pane" / "README.md").read_text(encoding="utf-8")
    assert "`--session 219-b`" not in text
    assert "actual declaration outcome" in text
    assert "attested caller identity" in text


def _login_folder_guide() -> str:
    text = (ROOT / "docs" / "claude-headless-manager.md").read_text(encoding="utf-8")
    return " ".join(text.split("#### Login folder is not cwd", 1)[1].split("\n#### ", 1)[0].split())


def test_login_folder_guide_does_not_claim_a_read_only_then_stopped_preference_plan():
    text = _login_folder_guide()
    for obsolete in ("plan read-only", "then applies it after the old host exits",
                     "full stopped maintenance may mirror", "label/identity/epoch"):
        assert obsolete not in text
    for current in ("_verify_account_target", "before stopping the old host",
                    "not read-only", "mirror_preferences=False",
                    "does not mirror `.claude.json` preferences"):
        assert current in text


def test_login_folder_guide_separates_enrollment_host_and_app_preparation():
    text = _login_folder_guide()
    for current in ("Enrollment", "Host.use_account", "App's direct selector act",
                    "does not call the shared-directory preparer",
                    "cross-account parity remains operator acceptance",
                    "login_dir", "login_scope"):
        assert current in text


def test_running_recent_reference_points_to_proxy_facts_not_a_removed_info_flag():
    text = " ".join(REFERENCE.read_text(encoding="utf-8").split())
    assert "seat info SID --relay" not in text
    assert "exact proxy inventory is at `/_proxy/status?session=SID`" in text


def test_sidebar_quota_guide_distinguishes_browser_envelope_from_the_live_route():
    text = (ROOT / "transcription-pane" / "README.md").read_text(encoding="utf-8")
    text = " ".join(text.split("* **Quota row**", 1)[1].split("* **Re-check settings**", 1)[0].split())
    for obsolete in ("same cached", "no click reads before", "5 s while the server refreshes"):
        assert obsolete not in text
    for current in ("schemaVersion: 1", 'backend: "usage"', "providers[].active",
                    "last_sampled_at", "saved_error", "without a refresh query",
                    "HTTP failures retain the last accepted reply", "60 s"):
        assert current in text


def test_quota_source_comments_do_not_claim_a_removed_server_cache():
    text = (ROOT / "transcription-pane" / "static" / "sessions-quota.js").read_text(encoding="utf-8")
    for obsolete in ("server gives each Claude login one bounded cache",
                     "reads the cached GET", "server-bounded and waits out a provider backoff"):
        assert obsolete not in text
    for current in ("subscription owner supplies the one usage reply",
                    "failed HTTP read retains the last accepted reply"):
        assert current in text


def _gpt_readme() -> str:
    text = (ROOT / "transcription-pane" / "README.md").read_text(encoding="utf-8")
    return " ".join(text.split("### ChatGPT accounts:", 1)[1].split("\n### ", 1)[0].split())


def test_gpt_guide_separates_current_room_evidence_from_the_unrepaired_display():
    text = _gpt_readme()
    for obsolete in ("qualified billing sample", "marks evidence stale at 24 hours",
                     "beside the catalog verdict"):
        assert obsolete not in text
    for current in ("Room.proxy_exchanges_by_account", "last_completed", "last_failed",
                    "no age threshold", "different evidence shape",
                    "dated account display", "independent failure presentation"):
        assert current in text


def test_gpt_guide_uses_one_switch_and_live_readback_not_a_probe_or_restoration():
    text = _gpt_readme()
    for obsolete in ("shared switch-and-prove", "waits for the observed catalogs",
                     "one low-effort exact-model", "read the same caller-ID receipt"):
        assert obsolete not in text
    for current in ("observational preflight", "not engine CAS",
                    "switched_not_verified", "no verification turn, retry or rollback",
                    "old stored prompts", "actual resident ancestry"):
        assert current in text


def test_gpt_quota_guide_keeps_direct_read_and_browser_envelope_distinct():
    text = _gpt_readme()
    for obsolete in ("ChatGptUsage", "UsageReadings",
                     "default `/api/usage` retains legacy Codex quota",
                     "independent caches/backoff are unchanged"):
        assert obsolete not in text
    for current in ("oc_usage.chatgpt_account_usage", "raw reading",
                    "schemaVersion", "integration gap", "not forwarded",
                    "no token rotation or credential write",
                    "banked-reset, historical and independent failure displays",
                    "no default-home fallback"):
        assert current in text


def test_phone_usage_comments_distinguish_supplied_fields_from_server_features():
    text = (ROOT / "transcription-pane" / "static" / "m.js").read_text(encoding="utf-8")
    for obsolete in ("an annual fallback keeps any retained list",
                     "same cached default usage reading",
                     "an explicit Refresh asks for a fresh provider read",
                     "waiting out the Claude rate limit"):
        assert obsolete not in text
    for current in ("default normalized usage reply", "validating version and backend",
                    "Accepted replies remain visible after named HTTP failures",
                    "without a retired refresh query"):
        assert current in text


def test_phone_chip_guide_does_not_promise_a_cache_or_free_provider_reads():
    text = (ROOT / "transcription-pane" / "README.md").read_text(encoding="utf-8")
    phone = " ".join(text.split("### Phone Manager page `/m`", 1)[1].split("\n### ", 1)[0].split())
    for obsolete in ("That costs no provider calls of its own", "ReadingCache",
                     "cross-process snapshot, shared with `oc.sh usage`"):
        assert obsolete not in phone
    for current in ("STRIP_USAGE_MS", "90 s", "15 s", "raw CLI object",
                    "versioned usage envelope", "not a server cache"):
        assert current in phone


def test_steer_reference_uses_explicit_recipients_not_coverage_or_prefix_resolution():
    text = " ".join(_section("Steering: `oc.sh steer`").split())
    assert "bare `--manager`, `current` and `inbox` address `role:inbox`" in text
    for current in (
        "`--manager desk` addresses `role:desk`",
        "`--manager primary` addresses `role:primary`",
        "exact recorded session id", "not a unique-prefix lookup",
        "not watch coverage or a page tag",
    ):
        assert current in text
    for obsolete in ("else the current primary", "standing agent page", "or unique prefix"):
        assert obsolete not in text


def test_steer_reference_separates_recorded_sender_labels_from_ruling_authority():
    text = " ".join(_section("Steering: `oc.sh steer`").split())
    assert "other ordinary callers use `session ID`" in text
    for current in (
        "recorded primary-seat metadata", "integer seat number",
        "`manager_fork` alone is non-Manager",
        "missing session identity is refused",
        "complete role-specific label projection", "actual ruling grant",
    ):
        assert current in text
    assert "from a Manager or its fork, relays Dan" not in text


def test_steer_reference_names_the_optional_record_parent_and_commit_boundary():
    text = " ".join(_section("Steering: `oc.sh steer`").split())
    assert "capture requires explicit `--record`" in text
    for current in (
        "target's recorded socket", "caller's recorded socket",
        "program's recorded `notes_ap`", "no root or ConductorState fallback",
        "post-commit freeze failure", "does not undo the committed message",
        "keyed retry", "required filing",
    ):
        assert current in text
    for obsolete in ("always recorded", "with or without `--record`", "`in_flight`"):
        assert obsolete not in text


def test_steer_reference_does_not_teach_ignored_reminder_or_idle_force_behavior():
    text = " ".join(_section("Steering: `oc.sh steer`").split())
    assert "no current worker-reminder injection" in text
    for current in (
        "`--no-reminder` is parsed", "direct-steer reminder remains required",
        "`--force-context`", "not an idle-worker override",
        "pre-commit refusal", "replacement command is not guaranteed",
    ):
        assert current in text
    assert "`--force` sends even if the worker is idle" not in text


def test_ask_refusal_output_does_not_claim_that_an_existing_ask_was_never_sent():
    import ast

    source = (ROOT / "scripts" / "oc_ask.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    main = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    text = ast.get_source_segment(source, main)
    assert "Nothing sent." not in text
    assert "REFUSED:" in text


def test_ask_refusal_docstring_distinguishes_observation_from_a_no_send_receipt():
    import ast

    source = (ROOT / "scripts" / "oc_ask.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    refused = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name == "Refused")
    text = ast.get_docstring(refused)
    assert "does not imply" in text
    assert "observation" in text
    assert "Mail message committed" in text


def test_manager_help_counts_its_declared_linux_job_inventory():
    import ast

    source = (ROOT / "scripts" / "oc_managers.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    inventory = next(
        node.value for node in module.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "UNIT8_LINUX_UNITS"
    )
    count = len(ast.literal_eval(inventory))
    assert f"the {count} Unit 8 Linux units" in ast.get_docstring(module)


def test_now_module_docs_name_room_records_not_retired_local_stores():
    import ast

    source = (ROOT / "scripts" / "oc_view_now.py").read_text(encoding="utf-8")
    text = " ".join(ast.get_docstring(ast.parse(source)).split())
    assert "local 📇 card store" not in text
    for current in (
        "Room", "ProgramCards.load", "History", "report_messages",
        "read_program_records", "--records", "--no-workflowy",
        "not Workflowy root-note scraping", "not a native-process census",
    ):
        assert current in text


def test_now_reference_names_current_room_and_message_reading_owners():
    text = " ".join(_section("The boom").split("**Finding a program:", 1)[0].split())
    assert "OpenCode's own database read-only" not in text
    for current in (
        "Room.open_sessions", "Room.sessions_overlapping", "Room.programs",
        "ProgramCards.load", "Room.marks", "report_messages",
        "Room.program", "Room.seat", "Room.reports",
        "not a Workflowy root-note read", "not a native-process census",
    ):
        assert current in text
    assert "cards, seals and stars from their local stores" not in text


def test_now_reference_separates_text_rows_from_observed_json_agent_counts():
    text = " ".join(_section("The boom").split("**Finding a program:", 1)[0].split())
    assert "total agents across both backends" not in text
    for current in (
        "paused programs first", "running, needs-you and finished",
        "open Owed", "agentCount", "larger of", "not an exact lifetime union",
        "does not print that agent count", "--all", "selected window",
    ):
        assert current in text


def test_now_reference_keeps_no_summary_selection_and_variable_output_explicit():
    text = " ".join(_section("The boom").split("**Finding a program:", 1)[0].split())
    assert "deterministic and back in seconds" not in text
    for current in (
        "all needs-you programs", "at least three running programs",
        "current Conductor's newest two selected messages",
        "whole recorded card projection", "ProgramCards.load",
        "160 characters", "100 at the end", "up to four other busy sessions",
        "no fixed time or token-size guarantee", "non-verbose named selector rejects",
    ):
        assert current in text
    assert "cache-only read of each shown root note" not in text


def test_now_reference_names_three_source_statuses_and_visible_core_errors():
    text = " ".join(_section("The boom").split())
    assert "`sourceStatus` names actual OpenCode and Claude availability." not in text
    for current in (
        "`opencode`, `claude` and `antigravity`",
        "Room-backed NOW observation", "not a direct native-health probe",
        "core read failure", "error envelope", "not a certified empty inventory",
    ):
        assert current in text


def test_find_result_hints_do_not_certify_a_historical_fork_as_a_live_reader():
    import ast

    source = (ROOT / "scripts" / "oc_view_find.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    function = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "match_lines")
    text = ast.get_source_segment(source, function)
    assert "the fork still holds its context" not in text
    for current in (
        "--file QUESTION_FILE", "recorded fork id, not proof of a live reader",
        "this row supplies no current ask recipient",
    ):
        assert current in text


def test_view_module_docs_distinguish_inspection_from_enabled_generation():
    import ast

    source = (ROOT / "scripts" / "oc_view.py").read_text(encoding="utf-8")
    text = " ".join(ast.get_docstring(ast.parse(source)).split())
    assert "Observation only: this script never sends a message" not in text
    for current in (
        "Ordinary inspection does not message the observed sessions",
        "not completion or acceptance",
        "Enabled NOW account/question work delegates to oc_view_summary",
        "--no-summary", "generation and display",
    ):
        assert current in text


def test_fork_result_view_hints_do_not_certify_a_recorded_session_as_live():
    import ast

    source = (ROOT / "scripts" / "oc_view.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    function = next(node for node in module.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "run_result_pages")
    text = ast.get_source_segment(source, function)
    assert "the fork still holds its context" not in text
    for current in (
        "--file QUESTION_FILE", "recorded fork id, not proof of a live reader",
        "the page alone does not establish a current recipient",
    ):
        assert current in text


def test_named_recent_reference_preserves_the_unrepaired_window_contract():
    text = " ".join(_section("The boom").split())
    assert "window.failed" not in text
    assert "window.status_ok" in text
    for current in (
        "status_ok", "before session rendering", "modal request can precede",
        "complete named/recent visualization remains required",
        "not the authored root-note registry", "not successful runtime proof",
        "programless sessions remain separate entries",
    ):
        assert current in text


def test_running_verification_and_account_reference_do_not_invent_root_deadlines():
    text = " ".join(_section("The boom").split())
    assert "cache-only records read replaces its live enrichment" not in text
    for current in (
        "Room.programs(running=True)", "up to four", "Room.program",
        "no Workflowy root-note byte/deadline plan",
        "24 calls", "64 KiB", "max_lines 24",
        "no 4.5-second deadline", "errors propagate",
    ):
        assert current in text
    assert "count/byte/deadline bounded" not in text


def test_recent_reference_names_projected_labels_and_actual_group_boundaries():
    text = " ".join(_section("The boom").split())
    assert "label field is not forwarded" in text
    assert "label and seat-number fields are not forwarded" not in text
    for current in (
        "(unlabelled)", "every collected member", "without helper or same-socket merging",
        "only standalone Manager entries", "no parked-base exclusion",
        "complete ownership-aware visualization remains required",
    ):
        assert current in text
    assert "Recorded Manager conversations are excluded before selecting N." not in text


def test_full_reference_does_not_promise_a_parked_base_filter():
    text = " ".join(_section("The boom").split())
    assert "excluding parked bases" not in text
    for current in (
        "collected entry member not already emitted", "without parked-base filtering",
        "intended parked-base treatment remains required", "not successful runtime proof",
    ):
        assert current in text


def test_sid_reference_preserves_exact_then_unique_room_resolution():
    text = " ".join(_section("The boom").split())
    assert "`--sid` accepts an exact ID or a unique recorded prefix" in text
    for current in (
        "Room.session", "Room.session_by_prefix", "actual `window.status_ok` fact",
        "not an engine inferred from SID spelling",
    ):
        assert current in text


def test_view_reference_keeps_room_shows_distinct_from_lifecycle_overlays():
    text = " ".join(_section("The boom").split())
    assert "`shows` is a display projection, not a lifecycle enum" in text
    for current in (
        "`running`", "`prompt open`", "`waiting (requires action)`", "`not known`",
        "`waiting on WAKE`", "`no prompt open`", "null when no turn or ring",
        "`passing_since`", "`refused`", "`last_stop`", "`close_requested`",
    ):
        assert current in text
    assert "status (`busy`, `waiting`, `starting`, `recovering`" not in text


def test_worker_reference_distinguishes_named_detail_and_lean_projection():
    text = " ".join(_section("The boom").split())
    assert "Lean recent rows do not consult `--workers`" in text
    for current in (
        "rows matching `phase_live`", "at most one newest remaining worker",
        "not a liveness certificate", "reads selected worker histories",
        "detail roster selects one row", "not a complete named/recent visualization certificate",
    ):
        assert current in text
