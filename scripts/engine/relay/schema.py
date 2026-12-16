"""The series relay's one schema: the sixteen physical ``relay_*`` tables (v2).

Step 1 keeps the pre-C7 schema for existing stores; Step 2 (Destination 2 breaking step,
floors 2/2) drops ``relay_meta``, legacy owner columns, ``stall_minutes``/``unknown_minutes``,
and ``first_input_*``/wait/stall columns, and adds ``attempt_num``, ``m1_message_id``, and
``back_message_id`` on ``relay_legs``, ``relay_piece_checks``, and ``relay_audits`` while
preserving ``CHECK(record_format IN (1, 2, 3))`` (terminal format-1/2 history remains readable
in ``status``), ``relay_legs_session_idx``, and ``relay_leg_handups``.
"""
from __future__ import annotations

from typing import Any

from ..store import Store, StoreError

SCHEMA_NAME = "relay"

# The closed vocabularies of §4.2, one tuple per enumerated column.
SERIES_STATES: tuple[str, ...] = ("running", "checking", "auditing", "audit_running", "series_done", "stopped",
                                  "held", "step_up_wait", "cancelled")
RECORD_FORMATS: tuple[int, ...] = (1, 2, 3)
OUTCOME_CODES: tuple[int, ...] = (0, 1, 3)
CLOSING_CODES: tuple[int, ...] = (0, 1, 3)
OUTCOME_LANDING_STOPS: tuple[str, ...] = ("back", "held", "destructive")
LANDING_STOPS: tuple[str, ...] = OUTCOME_LANDING_STOPS
PLAN_PUSHES: tuple[str, ...] = ("required", "none")
LUMP_MODES: tuple[str, ...] = ("first", "second")
LEG_PHASES: tuple[str, ...] = ("build", "step_up", "remediation")
ROLES: tuple[str, ...] = ("step_down_implementer", "step_up_implementer", "implementer")
LEG_STATUSES: tuple[str, ...] = ("prepared", "starting", "running", "back", "evaluating", "landed", "processed",
                                 "sent_back", "stopped", "failed", "abandoned", "step_up_deferred", "unstarted")
BACK_PHASES: tuple[str, ...] = ("prepared", "waiting", "refused", "landed")
ATTEMPT_STATUSES: tuple[str, ...] = ("starting", "running", "start_refused", "provider_error", "failed", "landed",
                                     "imported")
UNSTARTED_DISPOSITIONS: tuple[str, ...] = ("unstarted", "step_up_deferred")
PIECE_STATES: tuple[str, ...] = ("open", "done", "reopened", "handed_up", "blocked", "retired")
RISKS: tuple[str, ...] = ("low", "high")
ROUTES: tuple[str, ...] = ("decide", "tests-first", "frontier")
CHECK_POLICIES: tuple[str, ...] = ("after",)
LANDINGS: tuple[str, ...] = ("next", "continues", "blocked", "done")
CONFIDENCES: tuple[str, ...] = ("high", "medium", "low")
FLAGS: tuple[str, ...] = ("none", "question", "contract", "scope", "failure")
HANDUP_LEG_STATUSES: tuple[str, ...] = ("credited", "back", "held", "stopped")
REF_KINDS: tuple[str, ...] = ("stale_line", "departure", "done_when_unsure", "new_fact", "dead_end")
EVALUATION_STATUSES: tuple[str, ...] = ("pending", "completed", "abandoned")
RESULT_ACTIONS: tuple[str, ...] = ("continue", "step_up", "back", "stop")
CHECK_PHASES: tuple[str, ...] = ("open", "prepared", "captured", "running", "followup", "landed", "resolved",
                                 "applied", "escalated", "failed")
CHECK_VERDICTS: tuple[str, ...] = ("accept", "repair: cheap", "repair: frontier", "contract")
CHECK_KINDS: tuple[str, ...] = ("build", "repair")
CHECK_ACTIONS: tuple[str, ...] = ("release", "reopen", "escalate", "not_applied")
AUDIT_ROLES: tuple[str, ...] = ("finder", "adjudicator")
AUDIT_STATUSES: tuple[str, ...] = ("none", "running", "deferred", "GO", "AMEND", "NO-GO")
AUDIT_SLOT_PHASES: tuple[str, ...] = ("prepared", "starting", "refused", "running", "done")
AUDIT_PARTIAL_ROLES: tuple[str, ...] = ("finder", "adjudicator")
FINDER_STATES: tuple[str, ...] = ("pending", "running", "complete", "partial", "failed")
VERDICTS: tuple[str, ...] = ("GO", "AMEND", "NO-GO")
SEVERITIES: tuple[str, ...] = ("blocker", "high", "medium", "low", "nit")
WORK_ORDER_STATUSES: tuple[str, ...] = ("open", "fixed", "waived", "deferred")
TEST_SCOPES: tuple[str, ...] = ("landing", "piece_check", "prescreen", "resume")
FACT_STATUSES: tuple[str, ...] = ("available", "unknown", "n/a")
ACCEPTANCE_KINDS: tuple[str, ...] = ("arming", "P0", "rerecorded")
ORDER_KINDS: tuple[str, ...] = ("reopen", "hand_up", "stop", "flag")

_AP_CHECK = "substr({field}, 1, 4) = '[ap:' AND substr({field}, -1, 1) = ']' AND length({field}) >= 7"
_UUID_GLOB = "-".join("[0-9a-f]" * count for count in (8, 4, 4, 4, 12))


def _ap_check(field: str) -> str:
    """The one AP-shape CHECK text: a whole ``[ap:CORE]`` handle, parameterized by column name."""
    return _AP_CHECK.format(field=field)


def _handle_check(field: str) -> str:
    """The one Workflowy-handle CHECK text: an ``[ap:CORE]`` AP or a canonical 36-character lowercase UUID."""
    return "(" + _ap_check(field) + ") OR (length({field}) = 36 AND {field} GLOB '{glob}')".format(
        field=field, glob=_UUID_GLOB)


def _nullable_ap(field: str) -> str:
    """``_ap_check`` for a nullable column: absent, or a whole AP handle."""
    return field + " IS NULL OR (" + _ap_check(field) + ")"


def _nullable_handle(field: str) -> str:
    """``_handle_check`` for a nullable column: absent, an AP handle, or a canonical lowercase UUID."""
    return field + " IS NULL OR " + _handle_check(field)


# Version 1: the contract's §4.2 DDL verbatim, one statement per string (the store applies a step's strings in order).
RELAY_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        # The cutover gate and the relay's own bookkeeping keys (``migrated_at`` today).
        "CREATE TABLE IF NOT EXISTS relay_meta ("
        "key TEXT PRIMARY KEY, "
        "value TEXT NOT NULL)",

        # 1 · the series root: its identity, its working roots, its plan policy, its typed runtime options, its
        # audit and closing state, its terminal outcome, its owner and its publication recovery witnesses.
        "CREATE TABLE IF NOT EXISTS relay_series ("
        "series_ap TEXT PRIMARY KEY CHECK(" + _ap_check("series_ap") + "), "
        "program_ap TEXT NOT NULL CHECK(" + _ap_check("program_ap") + "), "
        "unit_ap TEXT NULL CHECK(unit_ap IS NULL OR length(trim(unit_ap)) > 0), "
        "series_num INTEGER NOT NULL DEFAULT 1 CHECK(series_num >= 1), "
        "clause_ap TEXT NULL CHECK(" + _nullable_ap("clause_ap") + "), "
        "first_header_json TEXT NULL CHECK(first_header_json IS NULL OR json_valid(first_header_json)), "
        "standing_prompt_ap TEXT NOT NULL CHECK(" + _ap_check("standing_prompt_ap") + "), "
        "standing_prompt_sha256 TEXT NOT NULL, "
        "worktree_path TEXT NOT NULL, "
        "scratch_path TEXT NULL, "
        "branch TEXT NULL CHECK(branch IS NULL OR length(trim(branch)) > 0), "
        "base_sha TEXT NULL CHECK(base_sha IS NULL OR length(trim(base_sha)) > 0), "
        "head_sha TEXT NULL CHECK(head_sha IS NULL OR length(trim(head_sha)) > 0), "
        "credited_head_sha TEXT NULL, "
        "lump_with_ap TEXT NULL REFERENCES relay_series(series_ap) CHECK(" + _nullable_ap("lump_with_ap") + "), "
        "record_format INTEGER NOT NULL DEFAULT 3 CHECK(record_format IN (1, 2, 3)), "
        "state TEXT NOT NULL CHECK(state IN ('running', 'checking', 'auditing', 'audit_running', 'series_done', "
        "'stopped', 'held', 'step_up_wait', 'cancelled')), "
        "stop_reason TEXT, "
        "cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK(cancel_requested IN (0, 1)), "
        "ruling_ap TEXT NULL CHECK(" + _nullable_ap("ruling_ap") + "), "
        "clean INTEGER NOT NULL DEFAULT 1 CHECK(clean IN (0, 1)), "
        "series_result TEXT NULL, "
        "plan_push TEXT NOT NULL DEFAULT 'none' CHECK(plan_push IN ('required', 'none')), "
        "plan_test_run TEXT NOT NULL DEFAULT '', "
        "plan_allowed_paths_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(plan_allowed_paths_json)), "
        "plan_acceptance_files_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(plan_acceptance_files_json)), "
        "plan_test_paths_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(plan_test_paths_json)), "
        "leg_cap INTEGER NOT NULL DEFAULT 16 CHECK(leg_cap >= 1), "
        "stall_minutes REAL NOT NULL DEFAULT 30.0 CHECK(stall_minutes > 0), "
        "unknown_minutes REAL NOT NULL DEFAULT 10.0 CHECK(unknown_minutes > 0), "
        "lump_mode TEXT NULL CHECK(lump_mode IS NULL OR lump_mode IN ('first', 'second')), "
        "overlap_enabled INTEGER NOT NULL DEFAULT 0 CHECK(overlap_enabled IN (0, 1)), "
        "round_mode INTEGER NOT NULL DEFAULT 0 CHECK(round_mode IN (0, 1)), "
        "then_instruction TEXT NULL, "
        "cast_step_down_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(cast_step_down_json)), "
        "cast_step_up_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(cast_step_up_json)), "
        "cast_piece_check_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(cast_piece_check_json)), "
        "cast_implementer TEXT NULL, "
        "cast_finder TEXT NULL, "
        "cast_adjudicator TEXT NULL, "
        "step_up_unavailable_detail TEXT NULL, "
        "step_up_unavailable_agents_json TEXT NULL "
        "CHECK(step_up_unavailable_agents_json IS NULL OR json_valid(step_up_unavailable_agents_json)), "
        "piece_check_armed INTEGER NOT NULL DEFAULT 0 CHECK(piece_check_armed IN (0, 1)), "
        "piece_check_ruling_ap TEXT NULL CHECK(" + _nullable_ap("piece_check_ruling_ap") + "), "
        "piece_check_config_json TEXT NULL "
        "CHECK(piece_check_config_json IS NULL OR json_valid(piece_check_config_json)), "
        "closing_code INTEGER NULL CHECK(closing_code IS NULL OR closing_code IN (0, 1, 3)), "
        "closing_reason TEXT NULL, "
        "closing_detail TEXT NULL, "
        "prescreen_ap TEXT NULL CHECK(" + _nullable_handle("prescreen_ap") + "), "
        "prescreen_open_handle TEXT NULL CHECK(" + _nullable_handle("prescreen_open_handle") + "), "
        "prescreen_pending_run_id TEXT NULL, "
        "prescreen_pending_at REAL NULL, "
        "prescreen_base_sha TEXT NULL, "
        "prescreen_head_sha TEXT NULL, "
        "prescreen_artifact_path TEXT NULL, "
        "prescreen_artifact_sha256 TEXT NULL, "
        "prescreen_summary_json TEXT NULL "
        "CHECK(prescreen_summary_json IS NULL OR json_valid(prescreen_summary_json)), "
        "audit_dock_ap TEXT NULL CHECK(" + _nullable_ap("audit_dock_ap") + "), "
        "audit_finder_socket_ap TEXT NULL CHECK(" + _nullable_handle("audit_finder_socket_ap") + "), "
        "audit_adjudicator_socket_ap TEXT NULL CHECK(" + _nullable_handle("audit_adjudicator_socket_ap") + "), "
        "audit_status TEXT NOT NULL DEFAULT 'none' CHECK(audit_status IN ('none', 'running', 'deferred', 'GO', "
        "'AMEND', 'NO-GO')), "
        "audit_confidence TEXT NULL CHECK(audit_confidence IS NULL OR audit_confidence IN ('high', 'medium', 'low')), "
        "audit_verdict_socket_ap TEXT NULL CHECK(" + _nullable_handle("audit_verdict_socket_ap") + "), "
        "audit_work_order_count INTEGER NULL CHECK(audit_work_order_count IS NULL OR audit_work_order_count >= 0), "
        "audit_deferred_flag INTEGER NOT NULL DEFAULT 0 CHECK(audit_deferred_flag IN (0, 1)), "
        "audit_deferred_report_ap TEXT NULL CHECK(" + _nullable_handle("audit_deferred_report_ap") + "), "
        "audit_superseded_by_ap TEXT NULL CHECK(" + _nullable_handle("audit_superseded_by_ap") + "), "
        "audit_covered_by_series_ap TEXT NULL CHECK(" + _nullable_ap("audit_covered_by_series_ap") + "), "
        "audit_covered_by_report_ap TEXT NULL CHECK(" + _nullable_handle("audit_covered_by_report_ap") + "), "
        "audit_finder_slot_after TEXT NULL, "
        "audit_finder_slot_done INTEGER NOT NULL DEFAULT 0 CHECK(audit_finder_slot_done IN (0, 1)), "
        "audit_adjudicator_slot_after TEXT NULL, "
        "audit_adjudicator_slot_done INTEGER NOT NULL DEFAULT 0 CHECK(audit_adjudicator_slot_done IN (0, 1)), "
        "audit_slots_filled INTEGER NOT NULL DEFAULT 0 CHECK(audit_slots_filled IN (0, 1)), "
        "audit_partial_role TEXT NULL CHECK(audit_partial_role IS NULL OR audit_partial_role IN ('finder', "
        "'adjudicator')), "
        "audit_complete INTEGER NOT NULL DEFAULT 0 CHECK(audit_complete IN (0, 1)), "
        "initial_git_status TEXT NULL CHECK(initial_git_status IS NULL OR initial_git_status IN ('available', "
        "'unknown', 'n/a')), "
        "initial_git_detail TEXT NULL, "
        "series_git_diff_stat TEXT NULL, "
        "series_git_files_json TEXT NULL CHECK(series_git_files_json IS NULL OR json_valid(series_git_files_json)), "
        "acceptance_baseline_status TEXT NULL CHECK(acceptance_baseline_status IS NULL OR acceptance_baseline_status "
        "IN ('available', 'unknown', 'n/a')), "
        "acceptance_baseline_detail TEXT NULL, "
        "acceptance_baseline_json TEXT NULL "
        "CHECK(acceptance_baseline_json IS NULL OR json_valid(acceptance_baseline_json)), "
        "outcome_code INTEGER NULL CHECK(outcome_code IS NULL OR outcome_code IN (0, 1, 3)), "
        "outcome_reason TEXT NULL, "
        "outcome_detail TEXT NULL, "
        "outcome_landing_stop TEXT NULL CHECK(outcome_landing_stop IS NULL OR outcome_landing_stop IN ('back', "
        "'held', 'destructive')), "
        "interim_outcome_reason TEXT NULL, "
        "interim_report_ap TEXT NULL CHECK(" + _nullable_handle("interim_report_ap") + "), "
        "interim_consumed INTEGER NOT NULL DEFAULT 0 CHECK(interim_consumed IN (0, 1)), "
        "owner_pid INTEGER, "
        "owner_start TEXT, "
        "owner_boot_id TEXT, "
        "report_ap TEXT NULL CHECK(" + _nullable_handle("report_ap") + "), "
        "report_error TEXT NULL, "
        "report_key TEXT NULL, "
        "report_artifact_path TEXT NULL, "
        "report_artifact_sha256 TEXT NULL, "
        "report_detail_ap TEXT NULL CHECK(" + _nullable_handle("report_detail_ap") + "), "
        "evidence_home_ap TEXT NULL CHECK(" + _nullable_handle("evidence_home_ap") + "), "
        "config_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(config_json)), "
        "started_at REAL NOT NULL, "
        "updated_at REAL NOT NULL, "
        "finished_at REAL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "CHECK((outcome_code IS NULL) = (outcome_reason IS NULL)), "
        "CHECK((closing_code IS NULL) = (closing_reason IS NULL)))",
        "CREATE INDEX IF NOT EXISTS relay_series_program_idx ON relay_series(program_ap, state)",

        # 2 · the standing lines S1..Sn: one row per line, so no reader scans prose S-lines again.
        "CREATE TABLE IF NOT EXISTS relay_standing_lines ("
        "series_ap TEXT NOT NULL REFERENCES relay_series(series_ap) ON DELETE CASCADE, "
        "line_id TEXT NOT NULL CHECK(line_id GLOB 'S[0-9]*'), "
        "ordinal INTEGER NOT NULL CHECK(ordinal >= 1), "
        "binding INTEGER NOT NULL DEFAULT 0 CHECK(binding IN (0, 1)), "
        "text TEXT NOT NULL, "
        "active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)), "
        "PRIMARY KEY(series_ap, line_id))",

        # 3 · the structured piece plan: the live parse_piece_block and seat selection, one typed row per piece.
        "CREATE TABLE IF NOT EXISTS relay_pieces ("
        "series_ap TEXT NOT NULL REFERENCES relay_series(series_ap) ON DELETE CASCADE, "
        "piece_id TEXT NOT NULL CHECK(length(trim(piece_id)) > 0), "
        "ordinal INTEGER NOT NULL CHECK(ordinal >= 1), "
        "risk TEXT NOT NULL CHECK(risk IN ('low', 'high')), "
        "route TEXT NULL CHECK((risk = 'low' AND route IS NULL) OR (risk = 'high' AND route IS NOT NULL AND route IN "
        "('decide', 'tests-first', 'frontier'))), "
        "check_policy TEXT NULL CHECK(check_policy IS NULL OR check_policy IN ('after')), "
        "depends_on_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(depends_on_json)), "
        "touches_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(touches_json)), "
        "tests_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(tests_json)), "
        "size_calls INTEGER NOT NULL DEFAULT 0 CHECK(size_calls >= 0), "
        "size_land_by INTEGER NOT NULL DEFAULT 0 CHECK(size_land_by >= 0), "
        "done_when_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(done_when_json)), "
        "state TEXT NOT NULL DEFAULT 'open' CHECK(state IN ('open', 'done', 'reopened', 'handed_up', 'blocked', "
        "'retired')), "
        "spills INTEGER NOT NULL DEFAULT 0 CHECK(spills >= 0), "
        "step_up_pending INTEGER NOT NULL DEFAULT 0 CHECK(step_up_pending IN (0, 1)), "
        "step_up_reason TEXT, "
        "reopen_count INTEGER NOT NULL DEFAULT 0 CHECK(reopen_count >= 0), "
        "reopened_ruling_ap TEXT NULL CHECK(" + _nullable_ap("reopened_ruling_ap") + "), "
        "reopened_check_ap TEXT NULL CHECK(" + _nullable_handle("reopened_check_ap") + "), "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "PRIMARY KEY(series_ap, piece_id))",
        "CREATE INDEX IF NOT EXISTS relay_pieces_state_idx ON relay_pieces(series_ap, state, ordinal)",

        # 4 · the legs: implementer, step-up and remediation phases, each with every session it ever opened, the
        # back/evaluation recovery state and the typed per-leg git and measured-facts summary it was landed with.
        "CREATE TABLE IF NOT EXISTS relay_legs ("
        "series_ap TEXT NOT NULL REFERENCES relay_series(series_ap) ON DELETE CASCADE, "
        "leg_num INTEGER NOT NULL CHECK(leg_num >= 1), "
        "phase TEXT NOT NULL CHECK(phase IN ('build', 'step_up', 'remediation')), "
        "role TEXT NOT NULL CHECK(role IN ('step_down_implementer', 'step_up_implementer', 'implementer')), "
        "socket_ap TEXT NOT NULL CHECK(" + _handle_check("socket_ap") + "), "
        "session_id TEXT, "
        "own_sessions_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(own_sessions_json)), "
        "agent TEXT NOT NULL DEFAULT '', "
        "assigned_pieces_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(assigned_pieces_json)), "
        "status TEXT NOT NULL CHECK(status IN ('prepared', 'starting', 'running', 'back', 'evaluating', 'landed', "
        "'processed', 'sent_back', 'stopped', 'failed', 'abandoned', 'step_up_deferred', 'unstarted')), "
        "base_sha TEXT NOT NULL DEFAULT '', "
        "head_sha TEXT, "
        "header_json TEXT NULL CHECK(header_json IS NULL OR json_valid(header_json)), "
        "agent_list_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(agent_list_json)), "
        "agent_index INTEGER NOT NULL DEFAULT 0 CHECK(agent_index >= 0), "
        "start_error TEXT NULL, "
        "unknown_since REAL NULL, "
        "last_wait_code INTEGER NULL, "
        "last_wait_text TEXT NULL, "
        "stall_status TEXT NULL CHECK(stall_status IS NULL OR stall_status IN ('available', 'unknown', 'n/a')), "
        "stall_detail TEXT NULL, "
        "stall_value_json TEXT NULL CHECK(stall_value_json IS NULL OR json_valid(stall_value_json)), "
        "first_input_session TEXT NULL, "
        "first_input_answer TEXT NULL, "
        "first_input_witness_json TEXT NULL "
        "CHECK(first_input_witness_json IS NULL OR json_valid(first_input_witness_json)), "
        "first_input_retained INTEGER NULL CHECK(first_input_retained IS NULL OR first_input_retained IN (0, 1)), "
        "first_input_at REAL NULL, "
        "back_check TEXT NULL, "
        "back_reason TEXT NULL, "
        "back_message TEXT NULL, "
        "back_phase TEXT NULL CHECK(back_phase IS NULL OR back_phase IN ('prepared', 'waiting', 'refused', "
        "'landed')), "
        "back_scope_json TEXT NULL CHECK(back_scope_json IS NULL OR json_valid(back_scope_json)), "
        "back_counts_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(back_counts_json)), "
        "credited INTEGER NULL CHECK(credited IS NULL OR credited IN (0, 1)), "
        "landing_override TEXT NULL, "
        "landing_stop TEXT NULL CHECK(landing_stop IS NULL OR landing_stop IN ('back', 'held', 'destructive')), "
        "has_series_result INTEGER NULL CHECK(has_series_result IS NULL OR has_series_result IN (0, 1)), "
        "series_result TEXT NULL, "
        "destructive_ruling_ap TEXT NULL CHECK(" + _nullable_ap("destructive_ruling_ap") + "), "
        "destructive_ruling_findings_json TEXT NULL "
        "CHECK(destructive_ruling_findings_json IS NULL OR json_valid(destructive_ruling_findings_json)), "
        "resumed_after_json TEXT NULL CHECK(resumed_after_json IS NULL OR json_valid(resumed_after_json)), "
        "raw_addendum TEXT NULL, "
        "checks_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(checks_json)), "
        "observation_flags_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(observation_flags_json)), "
        "switches_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(switches_json)), "
        "git_diff_stat TEXT NULL, "
        "git_files_json TEXT NULL CHECK(git_files_json IS NULL OR json_valid(git_files_json)), "
        "git_acceptance_json TEXT NULL CHECK(git_acceptance_json IS NULL OR json_valid(git_acceptance_json)), "
        "facts_refreshed_at TEXT NULL, "
        "facts_sessions_json TEXT NULL CHECK(facts_sessions_json IS NULL OR json_valid(facts_sessions_json)), "
        "facts_calls INTEGER NULL CHECK(facts_calls IS NULL OR facts_calls >= 0), "
        "facts_tokens_json TEXT NULL CHECK(facts_tokens_json IS NULL OR json_valid(facts_tokens_json)), "
        "facts_tests_json TEXT NULL CHECK(facts_tests_json IS NULL OR json_valid(facts_tests_json)), "
        "facts_last_errors_json TEXT NULL CHECK(facts_last_errors_json IS NULL OR json_valid(facts_last_errors_json)), "
        "started_at REAL NOT NULL, "
        "ended_at REAL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "PRIMARY KEY(series_ap, leg_num), "
        "CHECK((destructive_ruling_ap IS NULL) = (destructive_ruling_findings_json IS NULL)))",
        "CREATE INDEX IF NOT EXISTS relay_legs_session_idx ON relay_legs(session_id) WHERE session_id IS NOT NULL",

        # 5 · the per-leg start, fallback and provider-error attempts: the canonical recovery rows the live code
        # kept in ``own_sessions`` and attempt lists, one typed row each (an ``imported`` row is session-only).
        "CREATE TABLE IF NOT EXISTS relay_leg_attempts ("
        "series_ap TEXT NOT NULL, "
        "leg_num INTEGER NOT NULL, "
        "attempt_num INTEGER NOT NULL CHECK(attempt_num >= 1), "
        "agent TEXT NULL CHECK(agent IS NULL OR length(trim(agent)) > 0), "
        "session_id TEXT NULL, "
        "status TEXT NOT NULL CHECK(status IN ('starting', 'running', 'start_refused', 'provider_error', 'failed', "
        "'landed', 'imported')), "
        "exit_code INTEGER NULL, "
        "detail TEXT NULL, "
        "started_at REAL NULL, "
        "ended_at REAL NULL, "
        "PRIMARY KEY(series_ap, leg_num, attempt_num), "
        "CHECK((status = 'imported' AND session_id IS NOT NULL AND length(trim(session_id)) > 0) OR (status != "
        "'imported' AND agent IS NOT NULL AND started_at IS NOT NULL)), "
        "FOREIGN KEY(series_ap, leg_num) REFERENCES relay_legs(series_ap, leg_num) ON DELETE CASCADE)",

        # 6 · the popped unstarted or step-up-deferred legs: socket reuse and evidence preserved without a
        # ``relay_legs.leg_num`` collision.
        "CREATE TABLE IF NOT EXISTS relay_unstarted_legs ("
        "series_ap TEXT NOT NULL REFERENCES relay_series(series_ap) ON DELETE CASCADE, "
        "seq INTEGER NOT NULL CHECK(seq >= 1), "
        "leg_num INTEGER NOT NULL CHECK(leg_num >= 1), "
        "disposition TEXT NOT NULL CHECK(disposition IN ('unstarted', 'step_up_deferred')), "
        "role TEXT NOT NULL CHECK(role IN ('step_down_implementer', 'step_up_implementer', 'implementer')), "
        "socket_ap TEXT NOT NULL CHECK(" + _handle_check("socket_ap") + "), "
        "header_json TEXT NULL CHECK(header_json IS NULL OR json_valid(header_json)), "
        "agent_list_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(agent_list_json)), "
        "attempts_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(attempts_json)), "
        "start_error TEXT NULL, "
        "recorded_at REAL NOT NULL, "
        "PRIMARY KEY(series_ap, seq))",

        # 7 · the structured hand-ups: one attempt's landing, its confidence and its credited status.
        "CREATE TABLE IF NOT EXISTS relay_leg_handups ("
        "series_ap TEXT NOT NULL, "
        "leg_num INTEGER NOT NULL, "
        "attempt INTEGER NOT NULL DEFAULT 1 CHECK(attempt >= 1), "
        "landing TEXT NOT NULL CHECK(landing IN ('next', 'continues', 'blocked', 'done')), "
        "confidence TEXT NOT NULL CHECK(confidence IN ('high', 'medium', 'low')), "
        "flag TEXT NOT NULL DEFAULT 'none' CHECK(flag IN ('none', 'question', 'contract', 'scope', 'failure')), "
        "head_sha TEXT NULL CHECK(head_sha IS NULL OR length(trim(head_sha)) > 0), "
        "base_sha TEXT NULL CHECK(base_sha IS NULL OR length(trim(base_sha)) > 0), "
        "leg_status TEXT NOT NULL CHECK(leg_status IN ('credited', 'back', 'held', 'stopped')), "
        "pieces_done_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(pieces_done_json)), "
        "piece_open TEXT, "
        "next_step TEXT, "
        "step_up TEXT NULL, "
        "doubts TEXT NOT NULL DEFAULT '', "
        "flag_detail TEXT NOT NULL DEFAULT '', "
        "evidence_path TEXT, "
        "evidence_sha256 TEXT, "
        "recorded_at REAL NOT NULL, "
        "PRIMARY KEY(series_ap, leg_num, attempt), "
        "FOREIGN KEY(series_ap, leg_num) REFERENCES relay_legs(series_ap, leg_num) ON DELETE CASCADE)",

        # 8 · the hand-up's declared refs: stale standing lines, departures and the rest.
        "CREATE TABLE IF NOT EXISTS relay_leg_refs ("
        "series_ap TEXT NOT NULL, "
        "leg_num INTEGER NOT NULL, "
        "attempt INTEGER NOT NULL, "
        "seq INTEGER NOT NULL CHECK(seq >= 1), "
        "ref_kind TEXT NOT NULL CHECK(ref_kind IN ('stale_line', 'departure', 'done_when_unsure', 'new_fact', "
        "'dead_end')), "
        "line_id TEXT NULL, "
        "piece_id TEXT NULL, "
        "detail TEXT NOT NULL, "
        "PRIMARY KEY(series_ap, leg_num, attempt, seq), "
        "FOREIGN KEY(series_ap, leg_num, attempt) REFERENCES relay_leg_handups(series_ap, leg_num, attempt) "
        "ON DELETE CASCADE)",

        # 9 · the leg evaluations and their crash-recoverable format-3 publication locators: the bulky payloads stay
        # immutable on disk by SHA-256, so only the typed summary, facts and publication witness live here.
        "CREATE TABLE IF NOT EXISTS relay_evaluations ("
        "series_ap TEXT NOT NULL, "
        "leg_num INTEGER NOT NULL, "
        "evaluation_num INTEGER NOT NULL CHECK(evaluation_num >= 1), "
        "status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'completed', 'abandoned')), "
        "running_command TEXT NULL, "
        "checks_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(checks_json)), "
        "ledger_status TEXT NULL CHECK(ledger_status IS NULL OR ledger_status IN ('available', 'unknown', 'n/a')), "
        "ledger_detail TEXT NULL, "
        "ledger_path TEXT NULL, "
        "ledger_sha256 TEXT NULL, "
        "git_status TEXT NULL CHECK(git_status IS NULL OR git_status IN ('available', 'unknown', 'n/a')), "
        "git_detail TEXT NULL, "
        "git_base_sha TEXT NULL, "
        "git_head_sha TEXT NULL, "
        "git_summary_json TEXT NULL CHECK(git_summary_json IS NULL OR json_valid(git_summary_json)), "
        "git_integrity_json TEXT NULL CHECK(git_integrity_json IS NULL OR json_valid(git_integrity_json)), "
        "receipts_status TEXT NULL CHECK(receipts_status IS NULL OR receipts_status IN ('available', 'unknown', "
        "'n/a')), "
        "receipts_detail TEXT NULL, "
        "facts_refreshed_at TEXT NULL, "
        "facts_sessions_json TEXT NULL CHECK(facts_sessions_json IS NULL OR json_valid(facts_sessions_json)), "
        "facts_calls INTEGER NULL CHECK(facts_calls IS NULL OR facts_calls >= 0), "
        "facts_tokens_json TEXT NULL CHECK(facts_tokens_json IS NULL OR json_valid(facts_tokens_json)), "
        "facts_tests_json TEXT NULL CHECK(facts_tests_json IS NULL OR json_valid(facts_tests_json)), "
        "facts_last_errors_json TEXT NULL CHECK(facts_last_errors_json IS NULL OR json_valid(facts_last_errors_json)), "
        "facts_claims_json TEXT NULL CHECK(facts_claims_json IS NULL OR json_valid(facts_claims_json)), "
        "facts_done_when_items_json TEXT NULL "
        "CHECK(facts_done_when_items_json IS NULL OR json_valid(facts_done_when_items_json)), "
        "result_action TEXT NULL CHECK(result_action IS NULL OR result_action IN ('continue', 'step_up', 'back', "
        "'stop')), "
        "result_reason TEXT NULL, "
        "result_detail TEXT NULL, "
        "result_complete INTEGER NULL CHECK(result_complete IS NULL OR result_complete IN (0, 1)), "
        "result_causes_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(result_causes_json)), "
        "result_flags_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(result_flags_json)), "
        "addendum_json TEXT NULL CHECK(addendum_json IS NULL OR json_valid(addendum_json)), "
        "raw_addendum TEXT NULL, "
        "pub_key TEXT NULL, "
        "evidence_handle TEXT NULL, "
        "evidence_file TEXT NULL, "
        "evidence_json_path_json TEXT NULL "
        "CHECK(evidence_json_path_json IS NULL OR json_valid(evidence_json_path_json)), "
        "evidence_bytes INTEGER NULL CHECK(evidence_bytes IS NULL OR evidence_bytes >= 0), "
        "evidence_sha256 TEXT NULL, "
        "summary_written INTEGER NOT NULL DEFAULT 0 CHECK(summary_written IN (0, 1)), "
        "credited INTEGER NOT NULL DEFAULT 0 CHECK(credited IN (0, 1)), "
        "abandoned INTEGER NOT NULL DEFAULT 0 CHECK(abandoned IN (0, 1)), "
        "created_at REAL NOT NULL, "
        "updated_at REAL NOT NULL, "
        "PRIMARY KEY(series_ap, leg_num, evaluation_num), "
        "FOREIGN KEY(series_ap, leg_num) REFERENCES relay_legs(series_ap, leg_num) ON DELETE CASCADE)",

        # 10 · the delegated piece-check phase container: one per series when C14a delegation runs.
        "CREATE TABLE IF NOT EXISTS relay_piece_check_phases ("
        "series_ap TEXT PRIMARY KEY REFERENCES relay_series(series_ap) ON DELETE CASCADE, "
        "active INTEGER NOT NULL DEFAULT 0 CHECK(active IN (0, 1)), "
        "leg_num INTEGER NULL CHECK(leg_num IS NULL OR leg_num >= 1), "
        "evaluation_num INTEGER NULL CHECK(evaluation_num IS NULL OR evaluation_num >= 1), "
        "queue_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(queue_json)), "
        "reasons_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(reasons_json)), "
        "current_check_id TEXT NULL, "
        "resolved_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(resolved_json)), "
        "cause_detail TEXT NULL, "
        "stop_reason TEXT NULL, "
        "stop_detail TEXT NULL, "
        "stop_landing_stop TEXT NULL CHECK(stop_landing_stop IS NULL OR stop_landing_stop IN ('back', 'held', "
        "'destructive')), "
        "stop_note TEXT NULL, "
        "transitioned INTEGER NOT NULL DEFAULT 0 CHECK(transitioned IN (0, 1)), "
        "note TEXT NULL, "
        "updated_at REAL NOT NULL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1))",

        # 11 · the delegated piece checks: one check per piece, its phase, its typed verdict, the staged singular
        # observation retry contract and its repair pin; a piece with checks can never be deleted (RESTRICT).
        "CREATE TABLE IF NOT EXISTS relay_piece_checks ("
        "series_ap TEXT NOT NULL REFERENCES relay_series(series_ap) ON DELETE CASCADE, "
        "check_id TEXT NOT NULL CHECK(length(trim(check_id)) > 0), "
        "piece_id TEXT NOT NULL, "
        "leg_num INTEGER NOT NULL, "
        "check_num INTEGER NOT NULL DEFAULT 1 CHECK(check_num >= 1), "
        "evaluation_num INTEGER NULL CHECK(evaluation_num IS NULL OR evaluation_num >= 1), "
        "kind TEXT NOT NULL DEFAULT 'build' CHECK(kind IN ('build', 'repair')), "
        "reason TEXT NULL, "
        "phase TEXT NOT NULL CHECK(phase IN ('open', 'prepared', 'captured', 'running', 'followup', 'landed', "
        "'resolved', 'applied', 'escalated', 'failed')), "
        "verdict TEXT NULL CHECK(verdict IS NULL OR verdict IN ('accept', 'repair: cheap', 'repair: frontier', "
        "'contract')), "
        "verdict_reason TEXT NULL, "
        "verdict_line TEXT NULL, "
        "findings_text TEXT NULL, "
        "socket_ap TEXT NULL CHECK(" + _nullable_handle("socket_ap") + "), "
        "session_id TEXT NULL, "
        "agent TEXT NULL, "
        "agent_index INTEGER NOT NULL DEFAULT 0 CHECK(agent_index >= 0), "
        "restarted INTEGER NOT NULL DEFAULT 0 CHECK(restarted IN (0, 1)), "
        "followup_sent INTEGER NOT NULL DEFAULT 0 CHECK(followup_sent IN (0, 1)), "
        "unknown_since REAL NULL, "
        "last_wait_code INTEGER NULL, "
        "last_wait_text TEXT NULL, "
        "landed_session_id TEXT NULL, "
        "landed_at REAL NULL, "
        "application_ap TEXT NULL CHECK(" + _nullable_handle("application_ap") + "), "
        "action TEXT NULL CHECK(action IS NULL OR action IN ('release', 'reopen', 'escalate', 'not_applied')), "
        "problem TEXT NULL, "
        "not_applied_reason TEXT NULL, "
        "observed_at REAL NULL, "
        "observation_value_json TEXT NULL CHECK(observation_value_json IS NULL OR json_valid(observation_value_json)), "
        "observation_published INTEGER NOT NULL DEFAULT 0 CHECK(observation_published IN (0, 1)), "
        "observation_error TEXT NULL, "
        "pin_from_sha TEXT NULL, "
        "pin_to_sha TEXT NULL, "
        "pin_prompt_sha256 TEXT NULL, "
        "attempts_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(attempts_json)), "
        "note TEXT, "
        "opened_at REAL NOT NULL, "
        "applied_at REAL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "PRIMARY KEY(series_ap, check_id), "
        "CHECK(observation_published = 0 OR observation_value_json IS NOT NULL), "
        "FOREIGN KEY(series_ap, piece_id) REFERENCES relay_pieces(series_ap, piece_id) ON DELETE RESTRICT)",
        "CREATE INDEX IF NOT EXISTS relay_piece_checks_piece_idx ON relay_piece_checks(series_ap, piece_id, phase)",

        # 12 · the audits: the finder and the adjudicator slots, their fill witnesses and their one verdict.
        "CREATE TABLE IF NOT EXISTS relay_audits ("
        "series_ap TEXT NOT NULL REFERENCES relay_series(series_ap) ON DELETE CASCADE, "
        "audit_id TEXT NOT NULL CHECK(length(trim(audit_id)) > 0), "
        "role TEXT NOT NULL CHECK(role IN ('finder', 'adjudicator')), "
        "socket_ap TEXT NOT NULL CHECK(" + _handle_check("socket_ap") + "), "
        "session_id TEXT, "
        "agent TEXT NULL, "
        "prescreen_run_id TEXT, "
        "slot_phase TEXT NOT NULL DEFAULT 'prepared' CHECK(slot_phase IN ('prepared', 'starting', 'refused', "
        "'running', 'done')), "
        "slot_filled INTEGER NOT NULL DEFAULT 0 CHECK(slot_filled IN (0, 1)), "
        "unknown_since REAL NULL, "
        "last_wait_code INTEGER NULL, "
        "last_wait_text TEXT NULL, "
        "first_input_session TEXT NULL, "
        "first_input_answer TEXT NULL, "
        "first_input_witness_json TEXT NULL "
        "CHECK(first_input_witness_json IS NULL OR json_valid(first_input_witness_json)), "
        "first_input_retained INTEGER NULL CHECK(first_input_retained IS NULL OR first_input_retained IN (0, 1)), "
        "first_input_at REAL NULL, "
        "detail TEXT NULL, "
        "finder_state TEXT NULL CHECK(finder_state IS NULL OR finder_state IN ('pending', 'running', 'complete', "
        "'partial', 'failed')), "
        "verdict TEXT NULL CHECK(verdict IS NULL OR verdict IN ('GO', 'AMEND', 'NO-GO')), "
        "confidence TEXT NULL CHECK(confidence IS NULL OR confidence IN ('high', 'medium', 'low')), "
        "verdict_ap TEXT NULL, "
        "started_at REAL NOT NULL, "
        "finished_at REAL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "PRIMARY KEY(series_ap, audit_id))",

        # 13 · the Work Order items: one typed row per finding, never a scraped numbered line.
        "CREATE TABLE IF NOT EXISTS relay_work_order_items ("
        "series_ap TEXT NOT NULL, "
        "audit_id TEXT NOT NULL, "
        "item_id TEXT NOT NULL CHECK(length(trim(item_id)) > 0), "
        "piece_id TEXT NULL, "
        "severity TEXT NOT NULL CHECK(severity IN ('blocker', 'high', 'medium', 'low', 'nit')), "
        "status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open', 'fixed', 'waived', 'deferred')), "
        "summary TEXT NOT NULL, "
        "PRIMARY KEY(series_ap, audit_id, item_id), "
        "FOREIGN KEY(series_ap, audit_id) REFERENCES relay_audits(series_ap, audit_id) ON DELETE CASCADE)",

        # 14 · the recorded test runs: the selector, the counts and the artifact's own hash.
        "CREATE TABLE IF NOT EXISTS relay_test_runs ("
        "run_id TEXT PRIMARY KEY, "
        "series_ap TEXT NOT NULL REFERENCES relay_series(series_ap) ON DELETE CASCADE, "
        "leg_num INTEGER NULL, "
        "scope_kind TEXT NOT NULL CHECK(scope_kind IN ('landing', 'piece_check', 'prescreen', 'resume')), "
        "test_selector TEXT NOT NULL, "
        "exit_code INTEGER NOT NULL, "
        "passed INTEGER NOT NULL DEFAULT 0 CHECK(passed >= 0), "
        "failed INTEGER NOT NULL DEFAULT 0 CHECK(failed >= 0), "
        "errors INTEGER NOT NULL DEFAULT 0 CHECK(errors >= 0), "
        "duration_s REAL NOT NULL CHECK(duration_s >= 0), "
        "artifact_path TEXT, "
        "artifact_sha256 TEXT, "
        "recorded_at REAL NOT NULL)",
        "CREATE INDEX IF NOT EXISTS relay_test_runs_series_idx ON relay_test_runs(series_ap, leg_num, recorded_at "
        "DESC)",

        # 15 · the acceptance hash recordings: arming, the P0 landing and a ruled rerecorded resume.
        "CREATE TABLE IF NOT EXISTS relay_acceptance_recordings ("
        "series_ap TEXT NOT NULL REFERENCES relay_series(series_ap) ON DELETE CASCADE, "
        "seq INTEGER NOT NULL CHECK(seq >= 1), "
        "kind TEXT NOT NULL CHECK(kind IN ('arming', 'P0', 'rerecorded')), "
        "head_sha TEXT NULL, "
        "ruling_ap TEXT NULL CHECK(" + _nullable_ap("ruling_ap") + "), "
        "after_leg_num INTEGER NULL CHECK(after_leg_num IS NULL OR after_leg_num >= 1), "
        "after_evaluation_num INTEGER NULL CHECK(after_evaluation_num IS NULL OR after_evaluation_num >= 1), "
        "paths_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(paths_json)), "
        "before_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(before_json)), "
        "after_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(after_json)), "
        "recorded_at REAL NOT NULL, "
        "PRIMARY KEY(series_ap, seq))",

        # 16 · the chronological series journal: reopen orders, ordered hand-ups, stops and flags.
        "CREATE TABLE IF NOT EXISTS relay_series_orders ("
        "series_ap TEXT NOT NULL REFERENCES relay_series(series_ap) ON DELETE CASCADE, "
        "seq INTEGER NOT NULL CHECK(seq >= 1), "
        "order_kind TEXT NOT NULL CHECK(order_kind IN ('reopen', 'hand_up', 'stop', 'flag')), "
        "piece_id TEXT NULL, "
        "leg_num INTEGER NULL CHECK(leg_num IS NULL OR leg_num >= 1), "
        "ruling_ap TEXT NULL CHECK(" + _nullable_ap("ruling_ap") + "), "
        "check_ap TEXT NULL CHECK(" + _nullable_handle("check_ap") + "), "
        "code INTEGER NULL, "
        "reason TEXT NULL, "
        "status TEXT NULL, "
        "flag_id TEXT NULL CHECK(flag_id IS NULL OR length(trim(flag_id)) > 0), "
        "landing_stop TEXT NULL CHECK(landing_stop IS NULL OR landing_stop IN ('back', 'held', 'destructive')), "
        "data_json TEXT NULL CHECK(data_json IS NULL OR json_valid(data_json)), "
        "step_up_json TEXT NULL CHECK(step_up_json IS NULL OR json_valid(step_up_json)), "
        "detail TEXT NOT NULL DEFAULT '', "
        "recorded_at REAL NOT NULL, "
        "PRIMARY KEY(series_ap, seq))",
        "CREATE INDEX IF NOT EXISTS relay_series_orders_kind_idx ON relay_series_orders(series_ap, order_kind, seq)",
    ),
    (
        # Version 2 (Destination 2 U8-P6 breaking step): drop relay_meta, owner_*, stall/unknown limits,
        # and first_input_*/wait/stall columns; add attempt_num, m1_message_id, back_message_id CAS columns
        # on relay_legs, relay_piece_checks, and relay_audits. Preserves CHECK(record_format IN (1, 2, 3)),
        # relay_legs_session_idx, and relay_leg_handups.
        "DROP TABLE IF EXISTS relay_meta",
        "ALTER TABLE relay_series DROP COLUMN owner_pid",
        "ALTER TABLE relay_series DROP COLUMN owner_start",
        "ALTER TABLE relay_series DROP COLUMN owner_boot_id",
        "ALTER TABLE relay_series DROP COLUMN stall_minutes",
        "ALTER TABLE relay_series DROP COLUMN unknown_minutes",
        "ALTER TABLE relay_legs DROP COLUMN unknown_since",
        "ALTER TABLE relay_legs DROP COLUMN last_wait_code",
        "ALTER TABLE relay_legs DROP COLUMN last_wait_text",
        "ALTER TABLE relay_legs DROP COLUMN stall_status",
        "ALTER TABLE relay_legs DROP COLUMN stall_detail",
        "ALTER TABLE relay_legs DROP COLUMN stall_value_json",
        "ALTER TABLE relay_legs DROP COLUMN first_input_session",
        "ALTER TABLE relay_legs DROP COLUMN first_input_answer",
        "ALTER TABLE relay_legs DROP COLUMN first_input_witness_json",
        "ALTER TABLE relay_legs DROP COLUMN first_input_retained",
        "ALTER TABLE relay_legs DROP COLUMN first_input_at",
        "ALTER TABLE relay_legs ADD COLUMN attempt_num INTEGER NOT NULL DEFAULT 1 CHECK(attempt_num >= 1)",
        "ALTER TABLE relay_legs ADD COLUMN m1_message_id INTEGER NULL",
        "ALTER TABLE relay_legs ADD COLUMN back_message_id INTEGER NULL",
        "ALTER TABLE relay_piece_checks DROP COLUMN unknown_since",
        "ALTER TABLE relay_piece_checks DROP COLUMN last_wait_code",
        "ALTER TABLE relay_piece_checks DROP COLUMN last_wait_text",
        "ALTER TABLE relay_piece_checks ADD COLUMN attempt_num INTEGER NOT NULL DEFAULT 1 CHECK(attempt_num >= 1)",
        "ALTER TABLE relay_piece_checks ADD COLUMN m1_message_id INTEGER NULL",
        "ALTER TABLE relay_piece_checks ADD COLUMN back_message_id INTEGER NULL",
        "ALTER TABLE relay_audits DROP COLUMN unknown_since",
        "ALTER TABLE relay_audits DROP COLUMN last_wait_code",
        "ALTER TABLE relay_audits DROP COLUMN last_wait_text",
        "ALTER TABLE relay_audits DROP COLUMN first_input_session",
        "ALTER TABLE relay_audits DROP COLUMN first_input_answer",
        "ALTER TABLE relay_audits DROP COLUMN first_input_witness_json",
        "ALTER TABLE relay_audits DROP COLUMN first_input_retained",
        "ALTER TABLE relay_audits DROP COLUMN first_input_at",
        "ALTER TABLE relay_audits ADD COLUMN attempt_num INTEGER NOT NULL DEFAULT 1 CHECK(attempt_num >= 1)",
        "ALTER TABLE relay_audits ADD COLUMN m1_message_id INTEGER NULL",
        "ALTER TABLE relay_audits ADD COLUMN back_message_id INTEGER NULL",
    ),
)


def ensure(store: Store) -> int:
    """Apply ``relay`` v2 (floors 2/2); on a ``Store.reader()`` validate reader floors without writing."""
    if getattr(store, "read_only", False):
        store.check_reader_floors()
        return store.schema(SCHEMA_NAME, RELAY_SCHEMA)
    return store.schema(
        SCHEMA_NAME,
        RELAY_SCHEMA,
        min_writer_version=len(RELAY_SCHEMA),
        min_reader_version=len(RELAY_SCHEMA),
    )


# ------------------------------------------------------------------------------ pure normalizers


def _invalid(message: str) -> Exception:
    """The package's one invalid-record error, imported lazily: ``relay.store`` imports this module."""
    from .store import RelayInvalidRecord
    return RelayInvalidRecord(message)


def canon_ap(value: Any) -> str:
    """One whole AP handle in its one storage spelling (``[ap:CORE]``); anything else raises."""
    from anchor_ids import parse_handle
    try:
        handle = parse_handle(value)
    except (TypeError, ValueError):
        raise _invalid(f"{value!r} is not an AP handle like '[ap:CORE]'") from None
    if handle.kind != "ap":
        raise _invalid(f"{value!r} is not an AP handle like '[ap:CORE]'")
    return handle.canonical


def canon_handle(value: Any) -> str:
    """One whole Workflowy handle in its one storage spelling: ``[ap:CORE]`` or a lowercase 36-char UUID.

    A bare 8-hex prefix is deliberately refused: it is a resolver shorthand, not a storable handle.
    """
    from anchor_ids import parse_handle
    try:
        handle = parse_handle(value)
    except (TypeError, ValueError):
        raise _invalid(f"{value!r} is not an AP or UUID handle") from None
    if handle.kind not in ("ap", "uuid"):
        raise _invalid(f"{value!r} is not a full AP or UUID handle (an 8-hex prefix is not storable)")
    return handle.canonical


def normalize_role(value: Any) -> str:
    """A leg role as the live spellings write it, in its one canonical form; unknown roles fail closed."""
    text = "" if value is None else str(value).strip().lower().replace("-", "_").replace(" ", "_")
    if text in ROLES:
        return text
    raise _invalid(f"{value!r} is not a relay leg role (one of {', '.join(ROLES)})")


def normalize_confidence(value: Any) -> str:
    """``'med'`` and the live spellings → ``'high' | 'medium' | 'low'``; anything else fails closed."""
    text = "" if value is None else str(value).strip().lower()
    if text == "med":
        text = "medium"
    if text in CONFIDENCES:
        return text
    raise _invalid(f"{value!r} is not a relay confidence (one of {', '.join(CONFIDENCES)})")


def normalize_verdict(value: Any) -> str:
    """``'NO_GO'`` and the live spellings → ``'GO' | 'AMEND' | 'NO-GO'``; anything else fails closed."""
    text = "" if value is None else str(value).strip().upper().replace("_", "-")
    if text in VERDICTS:
        return text
    raise _invalid(f"{value!r} is not an audit verdict (one of {', '.join(VERDICTS)})")


def validate_piece_risk_route(risk: Any, route: Any) -> tuple[str, str | None]:
    """``(risk, route)`` in its canonical pair: a low-risk piece's route is None, a high-risk one's is a live route."""
    text = "" if risk is None else str(risk).strip().lower()
    if text not in RISKS:
        raise _invalid(f"{risk!r} is not a relay piece risk (one of {', '.join(RISKS)})")
    if text == "low":
        if route is not None:
            raise _invalid("low-risk piece must have route=None")
        return (text, None)
    if route not in ROUTES:
        raise _invalid(f"a high-risk piece's route is one of {', '.join(ROUTES)}, not {route!r}")
    return (text, str(route))
