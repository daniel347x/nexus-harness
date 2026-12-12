"""The allocator's SQLite authority: the 15 W6 normalized tables beside the two live W1-F2 rows.

Writer-only initialization (``ensure``) and read-only presence checks (``present_core``/``present_extended``).
Every bounded JSON column is encoded whole in Python and never queried inside SQL; every hot predicate is a typed
column or a partial index. Index names carry the ``alloc_idx_`` prefix because the engine store's authorizer lets
the alloc module create only ``alloc_*`` objects.
"""
from __future__ import annotations

import time

SCHEMA_NAME = "alloc"
ALLOC_CORE_TABLES = ("alloc_program_policy", "alloc_look_state")

W6_TABLES = (
    "alloc_queue", "alloc_holds", "alloc_hold_blockers", "alloc_spikes", "alloc_spike_programs",
    "alloc_spike_families", "alloc_ladders", "alloc_ladder_rungs", "alloc_directives", "alloc_directive_seats",
    "alloc_actuations", "alloc_price_runs", "alloc_price_cells", "alloc_artifacts", "alloc_notices",
)
ALLOC_TABLES = ALLOC_CORE_TABLES + W6_TABLES

# Additive ``alloc_look_state`` columns: applied one by one, only when ``PRAGMA table_info`` proves them absent, so an
# old W1-F2 row keeps every original column and CHECK byte-untouched and a second ``ensure`` changes nothing.
LOOK_COLUMN_STEPS = (
    ("loop_mode", "TEXT NOT NULL DEFAULT 'dry_run'"),
    ("loop_frozen", "INTEGER NOT NULL DEFAULT 0"),
    ("acting_on_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("last_look_id", "TEXT"),
    ("spend_cursor_at", "REAL"),
    ("spend_started_at", "REAL"),
    ("spend_seen_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("ladders_revision", "INTEGER NOT NULL DEFAULT 0"),
    ("budget_revision", "INTEGER NOT NULL DEFAULT 0"),
    ("chatgpt_edge_anchor", "REAL"),
    ("chatgpt_edge_reset_at", "REAL"),
    ("openrouter_dollars_a_day", "REAL"),
    ("claude_reserve_points_a_day", "REAL"),
    ("login_stands_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("imported_w6_at", "REAL"),
)

# The two live W1-F2 steps, byte-identical to the schema already applied on ``origin/main``: an old store keeps its
# rows, its CHECK and its version, and a fresh store gets exactly the same two tables before the W6 ones.
W1_F2_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS alloc_program_policy (
        program TEXT PRIMARY KEY CHECK(program LIKE '[ap:%]'),
        state TEXT NOT NULL DEFAULT 'active' CHECK(state IN ('active','paused','stopped','halted')),
        closed_families TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(closed_families)),
        role_seats TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(role_seats)),
        extra_seats TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(extra_seats)),
        line_summary TEXT,
        lines_cap INTEGER CHECK(lines_cap IS NULL OR lines_cap >= 0),
        source TEXT NOT NULL CHECK(source IN ('allocator_loop','allocator_seat','manager','dan','seed')),
        updated_by TEXT NOT NULL,
        updated_at REAL NOT NULL,
        version INTEGER NOT NULL DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS alloc_look_state (
        scope TEXT PRIMARY KEY CHECK(scope = '*' OR scope LIKE 'program:[ap:%]'),
        hard_accounts TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(hard_accounts)),
        closed_routes TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(closed_routes)),
        watch_accounts TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(watch_accounts)),
        look_at REAL NOT NULL,
        version INTEGER NOT NULL DEFAULT 1
    )""",
)

W6_STATEMENTS = (
    # 1 · the program queue and its per-program deterministic-loop ledger (retires [ap:153CP4] YAML and state.json)
    """CREATE TABLE IF NOT EXISTS alloc_queue (
        queue_key TEXT PRIMARY KEY,
        program TEXT UNIQUE CHECK(program IS NULL OR (length(program)=11 AND substr(program,1,4)='[ap:' AND substr(program,11,1)=']')),
        words TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        class TEXT NOT NULL DEFAULT 'important' CHECK(class IN ('critical','important','background')),
        care TEXT NOT NULL DEFAULT 'flexible' CHECK(care = lower(trim(care)) AND length(care) > 0),
        state TEXT NOT NULL DEFAULT 'active' CHECK(state IN ('active','queued','paused','halted','removed')),
        unlined INTEGER NOT NULL DEFAULT 0 CHECK(unlined IN (0, 1)),
        lines_min INTEGER CHECK(lines_min IS NULL OR lines_min >= 0),
        lines_max INTEGER CHECK(lines_max IS NULL OR lines_max >= 0),
        lines_fixed INTEGER CHECK(lines_fixed IS NULL OR lines_fixed >= 0),
        audit_level TEXT CHECK(audit_level IS NULL OR audit_level IN ('thorough','standard','light')),
        audit_final INTEGER NOT NULL DEFAULT 0 CHECK(audit_final IN (0, 1)),
        cap_pool TEXT,
        cap_kind TEXT CHECK(cap_kind IS NULL OR cap_kind IN ('fraction_of_limit','absolute')),
        cap_value REAL CHECK(cap_value IS NULL OR cap_value >= 0.0),
        cap_unit TEXT CHECK(cap_unit IS NULL OR cap_unit IN ('fraction','percent','usd','tokens','hours','points')),
        start_cmd_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(start_cmd_json) AND json_type(start_cmd_json)='array'),
        sort_order INTEGER NOT NULL DEFAULT 0,
        pinned_until REAL,
        pinned_directive_id TEXT,
        stand_since REAL,
        last_steer_at REAL,
        line_change_at REAL,
        start_attempted INTEGER NOT NULL DEFAULT 0 CHECK(start_attempted IN (0, 1)),
        started_root TEXT CHECK(started_root IS NULL OR (length(started_root)=11 AND substr(started_root,1,4)='[ap:' AND substr(started_root,11,1)=']')),
        line_credit_initialized INTEGER NOT NULL DEFAULT 0 CHECK(line_credit_initialized IN (0, 1)),
        window_ledger_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(window_ledger_json) AND json_type(window_ledger_json)='object'),
        demand_exposure_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(demand_exposure_json) AND json_type(demand_exposure_json)='array'),
        version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
        updated_at REAL NOT NULL,
        updated_by TEXT NOT NULL,
        source TEXT NOT NULL,
        CHECK((cap_kind IS NULL AND cap_value IS NULL) OR (cap_kind IS NOT NULL AND cap_value IS NOT NULL AND cap_pool IS NOT NULL))
    )""",
    "CREATE INDEX IF NOT EXISTS alloc_idx_queue_class_state ON alloc_queue (state, class, sort_order)",
    # 2 · holds and their normalized blocker programs
    """CREATE TABLE IF NOT EXISTS alloc_holds (
        hold_id TEXT PRIMARY KEY,
        queue_key TEXT NOT NULL REFERENCES alloc_queue(queue_key) ON DELETE CASCADE,
        program TEXT CHECK(program IS NULL OR (length(program)=11 AND substr(program,1,4)='[ap:' AND substr(program,11,1)=']')),
        state TEXT NOT NULL DEFAULT 'active' CHECK(state IN ('active','released','lifted')),
        owner_kind TEXT NOT NULL CHECK(owner_kind IN ('dan','manager','allocator')),
        held_at REAL NOT NULL,
        release_kind TEXT NOT NULL CHECK(release_kind IN ('resume','manual','sealed','at')),
        release_at REAL,
        reason_text TEXT NOT NULL DEFAULT '',
        released_at REAL,
        released_by TEXT,
        version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
        updated_at REAL NOT NULL,
        updated_by TEXT NOT NULL,
        CHECK((release_kind = 'at' AND release_at IS NOT NULL) OR (release_kind != 'at' AND release_at IS NULL))
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS alloc_idx_holds_active_queue ON alloc_holds (queue_key) WHERE state = 'active'",
    "CREATE INDEX IF NOT EXISTS alloc_idx_holds_active_release ON alloc_holds (state, release_kind, release_at)",
    "CREATE INDEX IF NOT EXISTS alloc_idx_holds_program_state ON alloc_holds (program, state)",
    """CREATE TABLE IF NOT EXISTS alloc_hold_blockers (
        hold_id TEXT NOT NULL REFERENCES alloc_holds(hold_id) ON DELETE CASCADE,
        blocker_program TEXT NOT NULL CHECK(length(blocker_program)=11 AND substr(blocker_program,1,4)='[ap:' AND substr(blocker_program,11,1)=']'),
        PRIMARY KEY (hold_id, blocker_program)
    )""",
    "CREATE INDEX IF NOT EXISTS alloc_idx_hold_blockers_prog ON alloc_hold_blockers (blocker_program)",
    # 3 · planned heavy-spend spikes and their explicit programs/families
    """CREATE TABLE IF NOT EXISTS alloc_spikes (
        spike_id TEXT PRIMARY KEY,
        label TEXT NOT NULL,
        starts_at REAL NOT NULL,
        release_by REAL NOT NULL CHECK(release_by > starts_at),
        pace REAL NOT NULL CHECK(pace > 0.0 AND pace <= 1.0),
        state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','late','started','expired')),
        first_spend_at REAL,
        cancelled_at REAL,
        cancelled_by TEXT,
        note TEXT NOT NULL DEFAULT '',
        version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
        updated_at REAL NOT NULL,
        updated_by TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS alloc_idx_spikes_state_times ON alloc_spikes (state, starts_at, release_by)",
    """CREATE TABLE IF NOT EXISTS alloc_spike_programs (
        spike_id TEXT NOT NULL REFERENCES alloc_spikes(spike_id) ON DELETE CASCADE,
        program TEXT NOT NULL CHECK(length(program)=11 AND substr(program,1,4)='[ap:' AND substr(program,11,1)=']'),
        PRIMARY KEY (spike_id, program)
    )""",
    """CREATE TABLE IF NOT EXISTS alloc_spike_families (
        spike_id TEXT NOT NULL REFERENCES alloc_spikes(spike_id) ON DELETE CASCADE,
        family TEXT NOT NULL CHECK(length(trim(family)) > 0),
        PRIMARY KEY (spike_id, family)
    )""",
    # 4 · caller-scoped ladders and their ordered rungs
    """CREATE TABLE IF NOT EXISTS alloc_ladders (
        ladder_id TEXT PRIMARY KEY,
        scope_kind TEXT NOT NULL CHECK(scope_kind IN ('global','crunch_overlay','program')),
        scope_key TEXT NOT NULL,
        ladder_name TEXT NOT NULL CHECK(length(trim(ladder_name)) > 0),
        roles_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(roles_json) AND json_type(roles_json)='array'),
        enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1)),
        pinned INTEGER NOT NULL DEFAULT 0 CHECK(pinned IN (0, 1)),
        no_chinese INTEGER NOT NULL DEFAULT 0 CHECK(no_chinese IN (0, 1)),
        version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
        updated_at REAL NOT NULL,
        updated_by TEXT NOT NULL,
        source TEXT NOT NULL,
        UNIQUE (scope_kind, scope_key, ladder_name)
    )""",
    "CREATE INDEX IF NOT EXISTS alloc_idx_ladders_lookup ON alloc_ladders (ladder_name, scope_kind, scope_key)",
    """CREATE TABLE IF NOT EXISTS alloc_ladder_rungs (
        ladder_id TEXT NOT NULL REFERENCES alloc_ladders(ladder_id) ON DELETE CASCADE,
        tier TEXT NOT NULL CHECK(tier IN ('preferred','acceptable','last_resort','company_facing')),
        ordinal INTEGER NOT NULL CHECK(ordinal >= 0),
        agent TEXT NOT NULL CHECK(length(trim(agent)) > 0),
        model TEXT NOT NULL DEFAULT '',
        effort TEXT NOT NULL DEFAULT '',
        account TEXT NOT NULL DEFAULT '',
        route_pool TEXT NOT NULL DEFAULT '',
        cash_route_ok INTEGER NOT NULL DEFAULT 0 CHECK(cash_route_ok IN (0, 1)),
        banned INTEGER NOT NULL DEFAULT 0 CHECK(banned IN (0, 1)),
        PRIMARY KEY (ladder_id, tier, ordinal),
        UNIQUE (ladder_id, tier, agent, account)
    )""",
    # 5 · immutable directive revisions, their presence flags and their normalized seat rungs
    """CREATE TABLE IF NOT EXISTS alloc_directives (
        directive_id TEXT PRIMARY KEY,
        payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256) = 64),
        look_id TEXT NOT NULL,
        program TEXT NOT NULL CHECK(length(program)=11 AND substr(program,1,4)='[ap:' AND substr(program,11,1)=']'),
        verb TEXT NOT NULL CHECK(verb IN ('run','pause','halt','stop')),
        disposition TEXT NOT NULL CHECK(disposition IN ('proposed','effective','superseded','withdrawn')),
        supersedes_directive_id TEXT REFERENCES alloc_directives(directive_id) ON DELETE SET NULL,
        has_lines INTEGER NOT NULL DEFAULT 0 CHECK(has_lines IN (0, 1)),
        lines INTEGER CHECK((has_lines=0 AND lines IS NULL) OR (has_lines=1 AND lines >= 0)),
        lines_held_by_dan INTEGER NOT NULL DEFAULT 0 CHECK(lines_held_by_dan IN (0, 1)),
        has_audit_level INTEGER NOT NULL DEFAULT 0 CHECK(has_audit_level IN (0, 1)),
        audit_level TEXT CHECK((has_audit_level=0 AND audit_level IS NULL) OR (has_audit_level=1 AND audit_level IN ('thorough','standard','light'))),
        has_seats INTEGER NOT NULL DEFAULT 0 CHECK(has_seats IN (0, 1)),
        has_closed_families INTEGER NOT NULL DEFAULT 0 CHECK(has_closed_families IN (0, 1)),
        closed_families_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(closed_families_json) AND json_type(closed_families_json)='array'),
        has_wait INTEGER NOT NULL DEFAULT 0 CHECK(has_wait IN (0, 1)),
        wait_until REAL CHECK(has_wait = 1 OR wait_until IS NULL),
        wait_reason TEXT NOT NULL DEFAULT '',
        wait_account TEXT NOT NULL DEFAULT '',
        why TEXT NOT NULL DEFAULT '',
        rendered_text TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        created_by TEXT NOT NULL
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS alloc_idx_directives_effective_program ON alloc_directives (program) WHERE disposition = 'effective'",
    "CREATE INDEX IF NOT EXISTS alloc_idx_directives_prog_time ON alloc_directives (program, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS alloc_idx_directives_look ON alloc_directives (look_id)",
    """CREATE TABLE IF NOT EXISTS alloc_directive_seats (
        directive_id TEXT NOT NULL REFERENCES alloc_directives(directive_id) ON DELETE CASCADE,
        role_or_ladder TEXT NOT NULL CHECK(length(trim(role_or_ladder)) > 0),
        rank_order INTEGER NOT NULL CHECK(rank_order >= 0),
        agent TEXT NOT NULL CHECK(length(trim(agent)) > 0),
        account TEXT NOT NULL DEFAULT '',
        slot_count INTEGER NOT NULL DEFAULT 1 CHECK(slot_count >= 1),
        PRIMARY KEY (directive_id, role_or_ladder, rank_order)
    )""",
    # 6 · the durable actuation and recovery ledger (retires actions.sqlite3)
    """CREATE TABLE IF NOT EXISTS alloc_actuations (
        actuation_id TEXT PRIMARY KEY,
        look_id TEXT NOT NULL,
        slot INTEGER NOT NULL CHECK(slot >= 0),
        kind TEXT NOT NULL CHECK(kind IN ('steer','start','login_switch','login_notice','manager_notice','overhead_notice','policy_sync','hold_sync')),
        subject TEXT NOT NULL,
        mode TEXT NOT NULL CHECK(mode IN ('live','rehearsal','dry_run')),
        submission_state TEXT NOT NULL CHECK(submission_state IN ('planned','submitted','sent','not_sent','uncertain','failed','skipped')),
        application_state TEXT NOT NULL CHECK(application_state IN ('policy_committed','mail_delivered','mail_failed','applied','pending','superseded','not_applicable','failed')),
        directive_id TEXT REFERENCES alloc_directives(directive_id) ON DELETE RESTRICT,
        message_id TEXT REFERENCES msg_messages(id) ON DELETE RESTRICT,
        policy_version INTEGER,
        line_changed INTEGER NOT NULL DEFAULT 0 CHECK(line_changed IN (0, 1)),
        seat_changed INTEGER NOT NULL DEFAULT 0 CHECK(seat_changed IN (0, 1)),
        credit_at_change_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(credit_at_change_json) AND json_type(credit_at_change_json)='object'),
        line_credit_at_change_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(line_credit_at_change_json) AND json_type(line_credit_at_change_json)='object'),
        started_root TEXT CHECK(started_root IS NULL OR (length(started_root)=11 AND substr(started_root,1,4)='[ap:' AND substr(started_root,11,1)=']')),
        pool TEXT NOT NULL DEFAULT '',
        selected_account TEXT NOT NULL DEFAULT '',
        target_account TEXT NOT NULL DEFAULT '',
        decision_kind TEXT NOT NULL DEFAULT '',
        decision_sequence INTEGER NOT NULL DEFAULT 0 CHECK(decision_sequence >= 0),
        edge_anchor REAL,
        notice_actuation_id TEXT REFERENCES alloc_actuations(actuation_id) ON DELETE SET NULL,
        batch_sequence INTEGER NOT NULL DEFAULT 0 CHECK(batch_sequence >= 0),
        owner_pid INTEGER CHECK(owner_pid IS NULL OR owner_pid > 0),
        owner_start_ticks INTEGER,
        owner_boot_id TEXT NOT NULL DEFAULT '',
        child_pid INTEGER CHECK(child_pid IS NULL OR child_pid > 0),
        child_pgid INTEGER CHECK(child_pgid IS NULL OR child_pgid > 0),
        child_start_ticks INTEGER,
        child_boot_id TEXT NOT NULL DEFAULT '',
        resolution_basis TEXT NOT NULL DEFAULT '' CHECK(resolution_basis IN ('','child_dead_verified','operator_uncertainty_override','effect_confirmed')),
        error_code TEXT NOT NULL DEFAULT '',
        detail_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(detail_json) AND json_type(detail_json)='object'),
        at REAL NOT NULL,
        UNIQUE (look_id, slot),
        CHECK(kind != 'steer' OR mode != 'live' OR submission_state IN ('planned','not_sent','failed','skipped') OR (message_id IS NOT NULL AND directive_id IS NOT NULL))
    )""",
    "CREATE INDEX IF NOT EXISTS alloc_idx_actuations_subject_kind ON alloc_actuations (kind, subject, at DESC)",
    "CREATE INDEX IF NOT EXISTS alloc_idx_actuations_pending_mail ON alloc_actuations (kind, submission_state, application_state) WHERE message_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS alloc_idx_actuations_pending_switch ON alloc_actuations (kind, notice_actuation_id) WHERE kind = 'login_switch' AND notice_actuation_id IS NULL",
    "CREATE INDEX IF NOT EXISTS alloc_idx_actuations_directive ON alloc_actuations (directive_id)",
    "CREATE INDEX IF NOT EXISTS alloc_idx_actuations_message ON alloc_actuations (message_id)",
    # 7 · deterministic pricing runs and their opaque cells
    """CREATE TABLE IF NOT EXISTS alloc_price_runs (
        run_id TEXT PRIMARY KEY,
        look_id TEXT,
        program TEXT CHECK(program IS NULL OR (length(program)=11 AND substr(program,1,4)='[ap:' AND substr(program,11,1)=']')),
        seed INTEGER NOT NULL DEFAULT 1,
        basis_fingerprint TEXT NOT NULL,
        schema_version TEXT NOT NULL DEFAULT 'allocator-price-run/1',
        created_at REAL NOT NULL,
        duration_ms INTEGER NOT NULL DEFAULT 0 CHECK(duration_ms >= 0)
    )""",
    "CREATE INDEX IF NOT EXISTS alloc_idx_price_runs_prog ON alloc_price_runs (program, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS alloc_idx_price_runs_time ON alloc_price_runs (created_at)",
    """CREATE TABLE IF NOT EXISTS alloc_price_cells (
        cell_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES alloc_price_runs(run_id) ON DELETE CASCADE,
        program TEXT NOT NULL,
        ladder TEXT NOT NULL,
        role TEXT NOT NULL,
        agent TEXT NOT NULL,
        model TEXT NOT NULL DEFAULT '',
        effort TEXT NOT NULL DEFAULT '',
        account TEXT NOT NULL DEFAULT '',
        pool TEXT NOT NULL DEFAULT '',
        window_id TEXT NOT NULL,
        mean_rate REAL,
        p90_rate REAL,
        evidence_label TEXT NOT NULL CHECK(evidence_label IN ('measured','prior','unmeasured')),
        speed_value REAL,
        speed_label TEXT NOT NULL DEFAULT 'prior' CHECK(speed_label IN ('measured','prior','unmeasured')),
        fallback_code TEXT NOT NULL DEFAULT '',
        UNIQUE (run_id, program, ladder, role, agent, account, window_id)
    )""",
    "CREATE INDEX IF NOT EXISTS alloc_idx_price_cells_lookup ON alloc_price_cells (program, agent, window_id)",
    # 8 · the look/problem/cockpit artifact registry (retires .problem.json sibling inference)
    """CREATE TABLE IF NOT EXISTS alloc_artifacts (
        artifact_id TEXT PRIMARY KEY,
        look_id TEXT NOT NULL,
        artifact_kind TEXT NOT NULL CHECK(artifact_kind IN ('look_snapshot','problem_input','cockpit_text','replay_bundle','pricing_sweep')),
        path TEXT NOT NULL,
        sha256 TEXT NOT NULL CHECK(length(sha256) = 64),
        size_bytes INTEGER NOT NULL CHECK(size_bytes >= 0),
        schema_name TEXT NOT NULL DEFAULT '',
        reclaim_eligible INTEGER NOT NULL DEFAULT 0 CHECK(reclaim_eligible IN (0, 1)),
        created_at REAL NOT NULL,
        UNIQUE (look_id, artifact_kind)
    )""",
    "CREATE INDEX IF NOT EXISTS alloc_idx_artifacts_kind_time ON alloc_artifacts (artifact_kind, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS alloc_idx_artifacts_reclaim ON alloc_artifacts (reclaim_eligible, created_at) WHERE reclaim_eligible = 1",
    # 9 · typed cockpit and manager notices (retires the cockpit's regex reparsing)
    """CREATE TABLE IF NOT EXISTS alloc_notices (
        notice_id TEXT PRIMARY KEY,
        look_id TEXT NOT NULL,
        scope TEXT NOT NULL CHECK(scope IN ('cockpit_attention','cockpit_note','manager_recommendation','overhead_overrun','login_switch')),
        code TEXT NOT NULL CHECK(code IN (
            'expiring_room','permissions_unread','unpriced_seat','fleet_note','pricing_fallback',
            'unmapped_role','overhead_overrun','cap_reached','login_switch_due','hold_release_due',
            'start_unconfirmed','steer_mail_failed','other'
        )),
        state TEXT NOT NULL DEFAULT 'active' CHECK(state IN ('pending','active','cleared','superseded')),
        severity TEXT NOT NULL DEFAULT 'info' CHECK(severity IN ('info','warn','action')),
        subject_program TEXT CHECK(subject_program IS NULL OR (length(subject_program)=11 AND substr(subject_program,1,4)='[ap:' AND substr(subject_program,11,1)=']')),
        subject_pool TEXT NOT NULL DEFAULT '',
        subject_seat TEXT NOT NULL DEFAULT '',
        subject_role TEXT NOT NULL DEFAULT '',
        signature_sha256 TEXT NOT NULL,
        observed_count INTEGER NOT NULL DEFAULT 1 CHECK(observed_count >= 1),
        batch_sequence INTEGER NOT NULL DEFAULT 0 CHECK(batch_sequence >= 0),
        first_seen_at REAL NOT NULL,
        last_seen_at REAL NOT NULL,
        cleared_at REAL,
        margin_value REAL,
        headline TEXT NOT NULL,
        detail_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(detail_json) AND json_type(detail_json)='object')
    )""",
    "CREATE INDEX IF NOT EXISTS alloc_idx_notices_scope_state ON alloc_notices (scope, state, last_seen_at DESC)",
    "CREATE INDEX IF NOT EXISTS alloc_idx_notices_look ON alloc_notices (look_id)",
)

SCHEMA = (
    W1_F2_SCHEMA[0],
    W1_F2_SCHEMA[1],
    W6_STATEMENTS,
)

# What a generic owner write may name, per table; JSON columns are encoded whole by the writer.
TABLE_COLUMNS = {
    "alloc_queue": ("queue_key", "program", "words", "note", "class", "care", "state", "unlined", "lines_min",
                    "lines_max", "lines_fixed", "audit_level", "audit_final", "cap_pool", "cap_kind", "cap_value",
                    "cap_unit", "start_cmd_json", "sort_order", "pinned_until", "pinned_directive_id", "stand_since",
                    "last_steer_at", "line_change_at", "start_attempted", "started_root", "line_credit_initialized",
                    "window_ledger_json", "demand_exposure_json", "version", "updated_at", "updated_by", "source"),
    "alloc_holds": ("hold_id", "queue_key", "program", "state", "owner_kind", "held_at", "release_kind",
                    "release_at", "reason_text", "released_at", "released_by", "version", "updated_at", "updated_by"),
    "alloc_hold_blockers": ("hold_id", "blocker_program"),
    "alloc_spikes": ("spike_id", "label", "starts_at", "release_by", "pace", "state", "first_spend_at",
                     "cancelled_at", "cancelled_by", "note", "version", "updated_at", "updated_by"),
    "alloc_spike_programs": ("spike_id", "program"),
    "alloc_spike_families": ("spike_id", "family"),
    "alloc_ladders": ("ladder_id", "scope_kind", "scope_key", "ladder_name", "roles_json", "enabled", "pinned",
                      "no_chinese", "version", "updated_at", "updated_by", "source"),
    "alloc_ladder_rungs": ("ladder_id", "tier", "ordinal", "agent", "model", "effort", "account", "route_pool",
                           "cash_route_ok", "banned"),
    "alloc_directives": ("directive_id", "payload_sha256", "look_id", "program", "verb", "disposition",
                         "supersedes_directive_id", "has_lines", "lines", "lines_held_by_dan", "has_audit_level",
                         "audit_level", "has_seats", "has_closed_families", "closed_families_json", "has_wait",
                         "wait_until", "wait_reason", "wait_account", "why", "rendered_text", "created_at",
                         "created_by"),
    "alloc_directive_seats": ("directive_id", "role_or_ladder", "rank_order", "agent", "account", "slot_count"),
    "alloc_actuations": ("actuation_id", "look_id", "slot", "kind", "subject", "mode", "submission_state",
                         "application_state", "directive_id", "message_id", "policy_version", "line_changed",
                         "seat_changed", "credit_at_change_json", "line_credit_at_change_json", "started_root",
                         "pool", "selected_account", "target_account", "decision_kind", "decision_sequence",
                         "edge_anchor", "notice_actuation_id", "batch_sequence", "owner_pid", "owner_start_ticks",
                         "owner_boot_id", "child_pid", "child_pgid", "child_start_ticks", "child_boot_id",
                         "resolution_basis", "error_code", "detail_json", "at"),
    "alloc_price_runs": ("run_id", "look_id", "program", "seed", "basis_fingerprint", "schema_version",
                         "created_at", "duration_ms"),
    "alloc_price_cells": ("cell_id", "run_id", "program", "ladder", "role", "agent", "model", "effort", "account",
                          "pool", "window_id", "mean_rate", "p90_rate", "evidence_label", "speed_value",
                          "speed_label", "fallback_code"),
    "alloc_artifacts": ("artifact_id", "look_id", "artifact_kind", "path", "sha256", "size_bytes", "schema_name",
                        "reclaim_eligible", "created_at"),
    "alloc_notices": ("notice_id", "look_id", "scope", "code", "state", "severity", "subject_program",
                      "subject_pool", "subject_seat", "subject_role", "signature_sha256", "observed_count",
                      "batch_sequence", "first_seen_at", "last_seen_at", "cleared_at", "margin_value", "headline",
                      "detail_json"),
}
JSON_COLUMNS = {
    "alloc_queue": ("start_cmd_json", "window_ledger_json", "demand_exposure_json"),
    "alloc_ladders": ("roles_json",),
    "alloc_directives": ("closed_families_json",),
    "alloc_actuations": ("credit_at_change_json", "line_credit_at_change_json", "detail_json"),
    "alloc_notices": ("detail_json",),
}
KEY_COLUMNS = {
    "alloc_queue": ("queue_key",),
    "alloc_holds": ("hold_id",),
    "alloc_hold_blockers": ("hold_id", "blocker_program"),
    "alloc_spikes": ("spike_id",),
    "alloc_spike_programs": ("spike_id", "program"),
    "alloc_spike_families": ("spike_id", "family"),
    "alloc_ladders": ("ladder_id",),
    "alloc_ladder_rungs": ("ladder_id", "tier", "ordinal"),
    "alloc_directives": ("directive_id",),
    "alloc_directive_seats": ("directive_id", "role_or_ladder", "rank_order"),
    "alloc_actuations": ("actuation_id",),
    "alloc_price_runs": ("run_id",),
    "alloc_price_cells": ("cell_id",),
    "alloc_artifacts": ("artifact_id",),
    "alloc_notices": ("notice_id",),
}
VERSIONED_TABLES = frozenset({"alloc_queue", "alloc_holds", "alloc_spikes", "alloc_ladders"})


def _table_names(store):
    return {r["name"] for r in store.read("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'alloc_%'")}


def present_core(store):
    """True when both W1-F2 tables exist; the publication-safe check ``Room.allocator`` uses."""
    return set(ALLOC_CORE_TABLES) <= _table_names(store)


#: ``W1-F2`` callers import ``present``; it must keep meaning the core pair.
present = present_core


def present_extended(store):
    """True when all 17 ``alloc_*`` tables exist; the extended-read/write admission check."""
    return set(ALLOC_TABLES) <= _table_names(store)


def missing_tables(store):
    """The ``alloc_*`` tables this store does not hold yet, sorted."""
    return tuple(sorted(set(ALLOC_TABLES) - _table_names(store)))


def _add_missing_look_columns(store):
    existing = {r["name"] for r in store.read("PRAGMA table_info(alloc_look_state)")}
    missing = [(name, ddl) for name, ddl in LOOK_COLUMN_STEPS if name not in existing]
    if not missing:
        return
    with store.write("alloc") as tx:
        for name, ddl in missing:
            tx.execute(f"ALTER TABLE alloc_look_state ADD COLUMN {name} {ddl}")


def _ensure_message_parent(store):
    """Create the mailbox schema the actuation ledger's ``message_id`` foreign key references.

    The alloc schema declares ``message_id REFERENCES msg_messages(id)``, and SQLite refuses an insert into a child
    whose parent table is absent even when the foreign-key value is NULL, so the outbox must exist before the first
    actuation row. ``Mail.ensure`` owns those tables and is idempotent; it writes no allocator table.
    """
    from ..msg import Mail

    Mail.ensure(store)


def _seed_fresh_look(store):
    """Stamp a brand-new database: one global look row with ``imported_w6_at`` set, and no row on an old W1-F2 store.

    The absence of both W1-F2 tables' rows is the cutover test: an existing store is imported by ``import-w6``
    later, so its global row keeps ``imported_w6_at`` NULL until that import commits. The seed is a direct insert,
    never ``record_look``: it must write no journal event and leave ``version = 0`` so the first real look is 1.
    """
    if store.read("SELECT 1 FROM alloc_program_policy LIMIT 1") or store.read("SELECT 1 FROM alloc_look_state LIMIT 1"):
        return
    with store.write("alloc") as tx:
        tx.execute(
            "INSERT INTO alloc_look_state (scope, hard_accounts, closed_routes, watch_accounts, look_at, version, "
            "imported_w6_at) VALUES ('*', '[]', '{}', '[]', 0, 0, ?)",
            (time.time(),),
        )


# @beacon[
#   id=engine-alloc@ensure,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Writer-only initialization of the allocator's SQLite authority: turn on foreign keys, apply the two W1-F2 steps and the 15 W6 tables with their partial indexes, add the 15 alloc_look_state columns only when PRAGMA table_info proves them absent, ensure the msg_messages parent the actuation foreign key references, and stamp imported_w6_at only on a database that holds no W1-F2 row; readers never call it.,
# ]
def ensure(store):
    """Bring an ``alloc`` store to the full 17-table generation; idempotent and writer-only."""
    store.enable_foreign_keys()
    store.schema(SCHEMA_NAME, SCHEMA)
    _add_missing_look_columns(store)
    _ensure_message_parent(store)
    _seed_fresh_look(store)
