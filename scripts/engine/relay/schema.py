"""The series relay's one schema (Tail Packet 3 §4.2): ``relay_meta`` and the ten physical ``relay_*`` tables.

A series replaces the legacy ``~/.local/state/opencode-companion/relay/<CORE>.json`` + ``.lock`` pair: one typed
root row (``relay_series``) with its standing lines, structured piece plan, legs, hand-ups (and their refs),
delegated piece checks, audits (and their Work Order items) and recorded test runs beside it. Every field the live
code ever scraped out of a name, a note or a Markdown block is a typed column or a whole-value JSON column here, and
no predicate reads inside the JSON: ``own_sessions_json``, ``assigned_pieces_json``, ``pieces_done_json``,
``depends_on_json``, ``done_when_json`` and ``config_json`` are validated by ``json_valid`` and read whole in Python,
so the schema carries zero ``json_extract``.

What a caller learns:

- ``SCHEMA_NAME`` (``"relay"``) and ``RELAY_SCHEMA`` (one version step holding every table and index, applied by
  ``store.schema("relay", RELAY_SCHEMA)``).
- ``ensure(store)``: apply the schema; on a ``Store.reader()`` verify its version and never write.
- The closed vocabularies of every enumerated column, and the pure normalizers the writer and the one-time importer
  share (``canon_ap``, ``normalize_role``, ``normalize_confidence``, ``normalize_verdict``,
  ``validate_piece_risk_route``), so a legacy spelling is normalized in exactly one place.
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
OUTCOME_LANDING_STOPS: tuple[str, ...] = ("back", "held", "destructive")
LEG_PHASES: tuple[str, ...] = ("build", "step_up", "remediation")
ROLES: tuple[str, ...] = ("step_down_implementer", "step_up_implementer", "implementer")
LEG_STATUSES: tuple[str, ...] = ("running", "evaluating", "landed", "sent_back", "stopped", "failed", "abandoned")
PIECE_STATES: tuple[str, ...] = ("open", "done", "reopened", "handed_up", "blocked")
RISKS: tuple[str, ...] = ("low", "high")
ROUTES: tuple[str, ...] = ("decide", "tests-first", "frontier")
CHECK_POLICIES: tuple[str, ...] = ("after",)
LANDINGS: tuple[str, ...] = ("next", "continues", "blocked", "done")
CONFIDENCES: tuple[str, ...] = ("high", "medium", "low")
FLAGS: tuple[str, ...] = ("none", "question", "contract", "scope", "failure")
HANDUP_LEG_STATUSES: tuple[str, ...] = ("credited", "back", "held", "stopped")
REF_KINDS: tuple[str, ...] = ("stale_line", "departure", "done_when_unsure", "new_fact", "dead_end")
CHECK_PHASES: tuple[str, ...] = ("open", "captured", "running", "landed", "applied", "escalated", "failed")
CHECK_VERDICTS: tuple[str, ...] = ("accept", "repair: cheap", "repair: frontier", "contract")
AUDIT_ROLES: tuple[str, ...] = ("finder", "adjudicator")
FINDER_STATES: tuple[str, ...] = ("pending", "running", "complete", "partial", "failed")
VERDICTS: tuple[str, ...] = ("GO", "AMEND", "NO-GO")
SEVERITIES: tuple[str, ...] = ("blocker", "high", "medium", "low", "nit")
WORK_ORDER_STATUSES: tuple[str, ...] = ("open", "fixed", "waived", "deferred")
TEST_SCOPES: tuple[str, ...] = ("landing", "piece_check", "prescreen", "resume")

_AP_CHECK = "substr({field}, 1, 4) = '[ap:' AND substr({field}, -1, 1) = ']' AND length({field}) >= 7"


def _ap_check(field: str) -> str:
    """The one AP-shape CHECK text, parameterized by column name."""
    return _AP_CHECK.format(field=field)


# Version 1: the contract's §4.2 DDL verbatim, one statement per string (the store applies a step's strings in order).
RELAY_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        # The cutover gate and the relay's own bookkeeping keys (``migrated_at`` today).
        "CREATE TABLE IF NOT EXISTS relay_meta ("
        "key TEXT PRIMARY KEY, "
        "value TEXT NOT NULL)",

        # 1 · the series root: its identity, its working roots, its state machine, its terminal outcome and its owner.
        "CREATE TABLE IF NOT EXISTS relay_series ("
        "series_ap TEXT PRIMARY KEY CHECK(" + _ap_check("series_ap") + "), "
        "program_ap TEXT NOT NULL CHECK(" + _ap_check("program_ap") + "), "
        "unit_ap TEXT NULL CHECK(unit_ap IS NULL OR (" + _ap_check("unit_ap") + ")), "
        "standing_prompt_ap TEXT NOT NULL CHECK(" + _ap_check("standing_prompt_ap") + "), "
        "standing_prompt_sha256 TEXT NOT NULL, "
        "worktree_path TEXT NOT NULL, "
        "scratch_path TEXT NULL, "
        "branch TEXT NOT NULL, "
        "base_sha TEXT NOT NULL, "
        "head_sha TEXT NOT NULL, "
        "lump_with_ap TEXT NULL REFERENCES relay_series(series_ap), "
        "record_format INTEGER NOT NULL DEFAULT 3 CHECK(record_format IN (1, 2, 3)), "
        "state TEXT NOT NULL CHECK(state IN ('running', 'checking', 'auditing', 'audit_running', 'series_done', "
        "'stopped', 'held', 'step_up_wait', 'cancelled')), "
        "stop_reason TEXT, "
        "outcome_code INTEGER NULL CHECK(outcome_code IS NULL OR outcome_code IN (0, 1, 3)), "
        "outcome_reason TEXT NULL, "
        "outcome_detail TEXT NULL, "
        "outcome_landing_stop TEXT NULL CHECK(outcome_landing_stop IS NULL OR outcome_landing_stop IN "
        "('back', 'held', 'destructive')), "
        "interim_outcome_reason TEXT NULL, "
        "interim_report_ap TEXT NULL CHECK(interim_report_ap IS NULL OR (" + _ap_check("interim_report_ap") + ")), "
        "interim_consumed INTEGER NOT NULL DEFAULT 0 CHECK(interim_consumed IN (0, 1)), "
        "owner_pid INTEGER, "
        "owner_start TEXT, "
        "owner_boot_id TEXT, "
        "report_ap TEXT NULL CHECK(report_ap IS NULL OR (" + _ap_check("report_ap") + ")), "
        "report_error TEXT NULL, "
        "evidence_home_ap TEXT NULL, "
        "config_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(config_json)), "
        "started_at REAL NOT NULL, "
        "updated_at REAL NOT NULL, "
        "finished_at REAL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "CHECK((outcome_code IS NULL) = (outcome_reason IS NULL)))",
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
        "done_when_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(done_when_json)), "
        "state TEXT NOT NULL DEFAULT 'open' CHECK(state IN ('open', 'done', 'reopened', 'handed_up', 'blocked')), "
        "spills INTEGER NOT NULL DEFAULT 0 CHECK(spills >= 0), "
        "step_up_pending INTEGER NOT NULL DEFAULT 0 CHECK(step_up_pending IN (0, 1)), "
        "step_up_reason TEXT, "
        "reopen_count INTEGER NOT NULL DEFAULT 0 CHECK(reopen_count >= 0), "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "PRIMARY KEY(series_ap, piece_id))",
        "CREATE INDEX IF NOT EXISTS relay_pieces_state_idx ON relay_pieces(series_ap, state, ordinal)",

        # 4 · the legs: implementer, step-up and remediation phases, each with every session it ever opened.
        "CREATE TABLE IF NOT EXISTS relay_legs ("
        "series_ap TEXT NOT NULL REFERENCES relay_series(series_ap) ON DELETE CASCADE, "
        "leg_num INTEGER NOT NULL CHECK(leg_num >= 1), "
        "phase TEXT NOT NULL CHECK(phase IN ('build', 'step_up', 'remediation')), "
        "role TEXT NOT NULL CHECK(role IN ('step_down_implementer', 'step_up_implementer', 'implementer')), "
        "socket_ap TEXT NOT NULL CHECK(" + _ap_check("socket_ap") + "), "
        "session_id TEXT, "
        "own_sessions_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(own_sessions_json)), "
        "agent TEXT NOT NULL, "
        "assigned_pieces_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(assigned_pieces_json)), "
        "status TEXT NOT NULL CHECK(status IN ('running', 'evaluating', 'landed', 'sent_back', 'stopped', 'failed', "
        "'abandoned')), "
        "base_sha TEXT NOT NULL, "
        "head_sha TEXT, "
        "started_at REAL NOT NULL, "
        "ended_at REAL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "PRIMARY KEY(series_ap, leg_num))",
        "CREATE INDEX IF NOT EXISTS relay_legs_session_idx ON relay_legs(session_id) WHERE session_id IS NOT NULL",

        # 5 · the structured hand-ups: one attempt's landing, its confidence and its credited status.
        "CREATE TABLE IF NOT EXISTS relay_leg_handups ("
        "series_ap TEXT NOT NULL, "
        "leg_num INTEGER NOT NULL, "
        "attempt INTEGER NOT NULL DEFAULT 1 CHECK(attempt >= 1), "
        "landing TEXT NOT NULL CHECK(landing IN ('next', 'continues', 'blocked', 'done')), "
        "confidence TEXT NOT NULL CHECK(confidence IN ('high', 'medium', 'low')), "
        "flag TEXT NOT NULL DEFAULT 'none' CHECK(flag IN ('none', 'question', 'contract', 'scope', 'failure')), "
        "head_sha TEXT NOT NULL, "
        "base_sha TEXT NOT NULL, "
        "leg_status TEXT NOT NULL CHECK(leg_status IN ('credited', 'back', 'held', 'stopped')), "
        "pieces_done_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(pieces_done_json)), "
        "piece_open TEXT, "
        "next_step TEXT, "
        "evidence_path TEXT, "
        "evidence_sha256 TEXT, "
        "recorded_at REAL NOT NULL, "
        "PRIMARY KEY(series_ap, leg_num, attempt), "
        "FOREIGN KEY(series_ap, leg_num) REFERENCES relay_legs(series_ap, leg_num) ON DELETE CASCADE)",

        # 6 · the hand-up's declared refs: stale standing lines, departures and the rest.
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

        # 7 · the delegated piece checks: one check per piece, its phase and its typed verdict.
        "CREATE TABLE IF NOT EXISTS relay_piece_checks ("
        "series_ap TEXT NOT NULL REFERENCES relay_series(series_ap) ON DELETE CASCADE, "
        "check_id TEXT NOT NULL CHECK(length(trim(check_id)) > 0), "
        "piece_id TEXT NOT NULL, "
        "leg_num INTEGER NOT NULL, "
        "phase TEXT NOT NULL CHECK(phase IN ('open', 'captured', 'running', 'landed', 'applied', 'escalated', "
        "'failed')), "
        "verdict TEXT NULL CHECK(verdict IS NULL OR verdict IN ('accept', 'repair: cheap', 'repair: frontier', "
        "'contract')), "
        "socket_ap TEXT NULL, "
        "session_id TEXT NULL, "
        "agent TEXT NULL, "
        "note TEXT, "
        "opened_at REAL NOT NULL, "
        "applied_at REAL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "PRIMARY KEY(series_ap, check_id), "
        "FOREIGN KEY(series_ap, piece_id) REFERENCES relay_pieces(series_ap, piece_id) ON DELETE CASCADE)",
        "CREATE INDEX IF NOT EXISTS relay_piece_checks_piece_idx ON relay_piece_checks(series_ap, piece_id, phase)",

        # 8 · the audits: the finder and the adjudicator, their states and their one verdict.
        "CREATE TABLE IF NOT EXISTS relay_audits ("
        "series_ap TEXT NOT NULL REFERENCES relay_series(series_ap) ON DELETE CASCADE, "
        "audit_id TEXT NOT NULL CHECK(length(trim(audit_id)) > 0), "
        "role TEXT NOT NULL CHECK(role IN ('finder', 'adjudicator')), "
        "socket_ap TEXT NOT NULL, "
        "session_id TEXT, "
        "prescreen_run_id TEXT, "
        "finder_state TEXT NULL CHECK(finder_state IS NULL OR finder_state IN ('pending', 'running', 'complete', "
        "'partial', 'failed')), "
        "verdict TEXT NULL CHECK(verdict IS NULL OR verdict IN ('GO', 'AMEND', 'NO-GO')), "
        "confidence TEXT NULL CHECK(confidence IS NULL OR confidence IN ('high', 'medium', 'low')), "
        "verdict_ap TEXT NULL, "
        "started_at REAL NOT NULL, "
        "finished_at REAL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "PRIMARY KEY(series_ap, audit_id))",

        # 9 · the Work Order items: one typed row per finding, never a scraped numbered line.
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

        # 10 · the recorded test runs: the selector, the counts and the artifact's own hash.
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
    ),
)


def ensure(store: Store) -> None:
    """Apply ``relay``; on a ``Store.reader()`` verify the version and never write."""
    if getattr(store, "read_only", False):
        rows = store.read("SELECT version FROM engine_schema WHERE name = ?", (SCHEMA_NAME,))
        if rows and int(rows[0][0]) >= len(RELAY_SCHEMA):
            return None
        raise StoreError(f"{SCHEMA_NAME} is not applied and a read-only store cannot apply it")
    store.schema(SCHEMA_NAME, RELAY_SCHEMA)
    return None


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
