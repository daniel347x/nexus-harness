"""The allocator's SQLite authority: breaking step 4 (13 kept tables, zero DDL defaults, floors 4/4).

Steps 1–3 (W1-F2 + W6) remain intact at indices 0..2 so pre-C7 stores upgrade cleanly through breaking
step 4 (index 3), which drops the 6 cut look tables, clears and recreates all 11 kept tables with zero
DDL DEFAULT clauses and zero ``REFERENCES msg_messages(id)``, creates ``alloc_global_closures`` and
F3's ``alloc_session_background``, and raises ``alloc``'s writer and reader floors to 4.
"""
from __future__ import annotations

SCHEMA_NAME = "alloc"
ALLOC_CORE_TABLES = ("alloc_program_policy", "alloc_global_closures")

ALLOC_TABLES = (
    "alloc_program_policy",
    "alloc_global_closures",
    "alloc_queue",
    "alloc_holds",
    "alloc_hold_blockers",
    "alloc_spikes",
    "alloc_spike_programs",
    "alloc_spike_families",
    "alloc_ladders",
    "alloc_ladder_rungs",
    "alloc_directives",
    "alloc_directive_seats",
    "alloc_session_background",
)

# Legacy steps 1–2 (W1-F2) kept intact at indices 0..1 so pre-C7 stores upgrade through step 4.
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

# Legacy step 3 (W6) kept intact at index 2 so pre-C7 stores upgrade through step 4.
W6_STATEMENTS = (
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

# Breaking step 4 (U6-P6 + F3 alloc_session_background): drop the 6 look tables, clear and recreate
# all 11 kept tables with zero DDL DEFAULTs and zero REFERENCES msg_messages(id), and create
# alloc_global_closures + alloc_session_background atomically inside Store.schema(..., 4, 4).
STEP_4_BREAKING = (
    # Drop the 6 cut look tables (children before parents).
    "DROP TABLE IF EXISTS alloc_actuations",
    "DROP TABLE IF EXISTS alloc_price_cells",
    "DROP TABLE IF EXISTS alloc_price_runs",
    "DROP TABLE IF EXISTS alloc_artifacts",
    "DROP TABLE IF EXISTS alloc_notices",
    "DROP TABLE IF EXISTS alloc_look_state",
    # Drop all 11 kept tables (children before parents) to clear pre-C7 rows and rebuild without defaults.
    "DROP TABLE IF EXISTS alloc_directive_seats",
    "DROP TABLE IF EXISTS alloc_directives",
    "DROP TABLE IF EXISTS alloc_ladder_rungs",
    "DROP TABLE IF EXISTS alloc_ladders",
    "DROP TABLE IF EXISTS alloc_spike_families",
    "DROP TABLE IF EXISTS alloc_spike_programs",
    "DROP TABLE IF EXISTS alloc_spikes",
    "DROP TABLE IF EXISTS alloc_hold_blockers",
    "DROP TABLE IF EXISTS alloc_holds",
    "DROP TABLE IF EXISTS alloc_queue",
    "DROP TABLE IF EXISTS alloc_program_policy",
    "DROP TABLE IF EXISTS alloc_global_closures",
    "DROP TABLE IF EXISTS alloc_session_background",
    # 1 · alloc_program_policy (sole writer: commit_directive_and_notify; zero source/extra_seats/defaults)
    """CREATE TABLE alloc_program_policy (
        program TEXT PRIMARY KEY CHECK(length(program)=11 AND substr(program,1,4)='[ap:' AND substr(program,11,1)=']'),
        state TEXT NOT NULL CHECK(state IN ('active','paused','stopped','halted')),
        closed_families TEXT CHECK(closed_families IS NULL OR (json_valid(closed_families) AND json_type(closed_families)='array')),
        role_seats TEXT CHECK(role_seats IS NULL OR (json_valid(role_seats) AND json_type(role_seats)='object')),
        line_summary TEXT,
        lines_cap INTEGER CHECK(lines_cap IS NULL OR lines_cap >= 0),
        updated_by TEXT NOT NULL,
        updated_at REAL NOT NULL,
        version INTEGER NOT NULL CHECK(version >= 1)
    )""",
    # 2 · alloc_queue (zero dead look cols, zero source, zero defaults; adds lines_fixed bool, demand_lines, share)
    """CREATE TABLE alloc_queue (
        queue_key TEXT PRIMARY KEY,
        program TEXT UNIQUE CHECK(program IS NULL OR (length(program)=11 AND substr(program,1,4)='[ap:' AND substr(program,11,1)=']')),
        words TEXT NOT NULL,
        note TEXT NOT NULL,
        class TEXT NOT NULL CHECK(class IN ('critical','important','background')),
        care TEXT NOT NULL CHECK(care = lower(trim(care)) AND length(care) > 0),
        state TEXT NOT NULL CHECK(state IN ('active','queued','paused','halted','removed')),
        unlined INTEGER NOT NULL CHECK(unlined IN (0, 1)),
        lines_min INTEGER CHECK(lines_min IS NULL OR lines_min >= 0),
        lines_max INTEGER CHECK(lines_max IS NULL OR lines_max >= 0),
        lines_fixed INTEGER CHECK(lines_fixed IS NULL OR lines_fixed IN (0, 1)),
        demand_lines INTEGER CHECK(demand_lines IS NULL OR demand_lines >= 0),
        share REAL CHECK(share IS NULL OR (share > 0.0 AND share <= 1.0)),
        audit_level TEXT CHECK(audit_level IS NULL OR audit_level IN ('thorough','standard','light')),
        audit_final INTEGER NOT NULL CHECK(audit_final IN (0, 1)),
        cap_pool TEXT,
        cap_kind TEXT CHECK(cap_kind IS NULL OR cap_kind IN ('fraction_of_limit','absolute')),
        cap_value REAL CHECK(cap_value IS NULL OR cap_value >= 0.0),
        cap_unit TEXT CHECK(cap_unit IS NULL OR cap_unit IN ('fraction','percent','usd','tokens','hours','points')),
        start_cmd_json TEXT NOT NULL CHECK(json_valid(start_cmd_json) AND json_type(start_cmd_json)='array'),
        sort_order INTEGER NOT NULL,
        version INTEGER NOT NULL CHECK(version >= 1),
        updated_at REAL NOT NULL,
        updated_by TEXT NOT NULL,
        CHECK((cap_kind IS NULL AND cap_value IS NULL) OR (cap_kind IS NOT NULL AND cap_value IS NOT NULL AND cap_pool IS NOT NULL))
    )""",
    "CREATE INDEX alloc_idx_queue_class_state ON alloc_queue (state, class, sort_order)",
    # 3 · alloc_holds (owner_seat + created_by replace owner_kind; zero defaults)
    """CREATE TABLE alloc_holds (
        hold_id TEXT PRIMARY KEY,
        queue_key TEXT NOT NULL REFERENCES alloc_queue(queue_key) ON DELETE CASCADE,
        program TEXT CHECK(program IS NULL OR (length(program)=11 AND substr(program,1,4)='[ap:' AND substr(program,11,1)=']')),
        state TEXT NOT NULL CHECK(state IN ('active','released','lifted')),
        owner_seat TEXT NOT NULL CHECK(owner_seat IN ('role:primary','role:allocator') OR (length(owner_seat)=19 AND substr(owner_seat,1,12)='program:[ap:' AND substr(owner_seat,19,1)=']')),
        created_by TEXT NOT NULL,
        held_at REAL NOT NULL,
        release_kind TEXT NOT NULL CHECK(release_kind IN ('resume','manual','sealed','at')),
        release_at REAL,
        reason_text TEXT NOT NULL,
        released_at REAL,
        released_by TEXT,
        version INTEGER NOT NULL CHECK(version >= 1),
        updated_at REAL NOT NULL,
        updated_by TEXT NOT NULL,
        CHECK((release_kind = 'at' AND release_at IS NOT NULL) OR (release_kind != 'at' AND release_at IS NULL))
    )""",
    "CREATE UNIQUE INDEX alloc_idx_holds_active_queue ON alloc_holds (queue_key) WHERE state = 'active'",
    "CREATE INDEX alloc_idx_holds_active_release ON alloc_holds (state, release_kind, release_at)",
    "CREATE INDEX alloc_idx_holds_program_state ON alloc_holds (program, state)",
    # 4 · alloc_hold_blockers
    """CREATE TABLE alloc_hold_blockers (
        hold_id TEXT NOT NULL REFERENCES alloc_holds(hold_id) ON DELETE CASCADE,
        blocker_program TEXT NOT NULL CHECK(length(blocker_program)=11 AND substr(blocker_program,1,4)='[ap:' AND substr(blocker_program,11,1)=']'),
        PRIMARY KEY (hold_id, blocker_program)
    )""",
    "CREATE INDEX alloc_idx_hold_blockers_prog ON alloc_hold_blockers (blocker_program)",
    # 5 · alloc_spikes (drops first_spend_at and 'started'; adds paired started_at/started_by; zero defaults)
    """CREATE TABLE alloc_spikes (
        spike_id TEXT PRIMARY KEY,
        label TEXT NOT NULL,
        starts_at REAL NOT NULL,
        release_by REAL NOT NULL CHECK(release_by > starts_at),
        pace REAL NOT NULL CHECK(pace > 0.0 AND pace <= 1.0),
        state TEXT NOT NULL CHECK(state IN ('pending','late','expired')),
        started_at REAL,
        started_by TEXT,
        cancelled_at REAL,
        cancelled_by TEXT,
        note TEXT NOT NULL,
        version INTEGER NOT NULL CHECK(version >= 1),
        updated_at REAL NOT NULL,
        updated_by TEXT NOT NULL,
        CHECK((started_at IS NULL) = (started_by IS NULL))
    )""",
    "CREATE INDEX alloc_idx_spikes_state_times ON alloc_spikes (state, starts_at, release_by)",
    # 6 · alloc_spike_programs
    """CREATE TABLE alloc_spike_programs (
        spike_id TEXT NOT NULL REFERENCES alloc_spikes(spike_id) ON DELETE CASCADE,
        program TEXT NOT NULL CHECK(length(program)=11 AND substr(program,1,4)='[ap:' AND substr(program,11,1)=']'),
        PRIMARY KEY (spike_id, program)
    )""",
    # 7 · alloc_spike_families
    """CREATE TABLE alloc_spike_families (
        spike_id TEXT NOT NULL REFERENCES alloc_spikes(spike_id) ON DELETE CASCADE,
        family TEXT NOT NULL CHECK(length(trim(family)) > 0),
        PRIMARY KEY (spike_id, family)
    )""",
    # 8 · alloc_ladders (drops no_chinese, source, and defaults)
    """CREATE TABLE alloc_ladders (
        ladder_id TEXT PRIMARY KEY,
        scope_kind TEXT NOT NULL CHECK(scope_kind IN ('global','crunch_overlay','program')),
        scope_key TEXT NOT NULL,
        ladder_name TEXT NOT NULL CHECK(length(trim(ladder_name)) > 0),
        roles_json TEXT NOT NULL CHECK(json_valid(roles_json) AND json_type(roles_json)='array'),
        enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
        pinned INTEGER NOT NULL CHECK(pinned IN (0, 1)),
        version INTEGER NOT NULL CHECK(version >= 1),
        updated_at REAL NOT NULL,
        updated_by TEXT NOT NULL,
        UNIQUE (scope_kind, scope_key, ladder_name)
    )""",
    "CREATE INDEX alloc_idx_ladders_lookup ON alloc_ladders (ladder_name, scope_kind, scope_key)",
    # 9 · alloc_ladder_rungs (drops 'company_facing' tier, cash_route_ok, and defaults)
    """CREATE TABLE alloc_ladder_rungs (
        ladder_id TEXT NOT NULL REFERENCES alloc_ladders(ladder_id) ON DELETE CASCADE,
        tier TEXT NOT NULL CHECK(tier IN ('preferred','acceptable','last_resort')),
        ordinal INTEGER NOT NULL CHECK(ordinal >= 0),
        agent TEXT NOT NULL CHECK(length(trim(agent)) > 0),
        model TEXT NOT NULL,
        effort TEXT NOT NULL,
        account TEXT NOT NULL,
        route_pool TEXT NOT NULL,
        banned INTEGER NOT NULL CHECK(banned IN (0, 1)),
        PRIMARY KEY (ladder_id, tier, ordinal),
        UNIQUE (ladder_id, tier, agent, account)
    )""",
    # 10 · alloc_directives (directive_version, message_id with no FK, line_summary/message_body flags, zero defaults)
    """CREATE TABLE alloc_directives (
        directive_id TEXT PRIMARY KEY,
        directive_version INTEGER NOT NULL CHECK(directive_version >= 1),
        payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256) = 64),
        program TEXT NOT NULL CHECK(length(program)=11 AND substr(program,1,4)='[ap:' AND substr(program,11,1)=']'),
        verb TEXT NOT NULL CHECK(verb IN ('run','pause','halt','stop')),
        disposition TEXT NOT NULL CHECK(disposition IN ('effective','superseded')),
        supersedes_directive_id TEXT REFERENCES alloc_directives(directive_id) ON DELETE SET NULL,
        message_id TEXT NOT NULL,
        has_lines INTEGER NOT NULL CHECK(has_lines IN (0, 1)),
        lines INTEGER CHECK((has_lines=0 AND lines IS NULL) OR (has_lines=1 AND lines >= 0)),
        lines_held_by_dan INTEGER NOT NULL CHECK(lines_held_by_dan IN (0, 1)),
        has_audit_level INTEGER NOT NULL CHECK(has_audit_level IN (0, 1)),
        audit_level TEXT CHECK((has_audit_level=0 AND audit_level IS NULL) OR (has_audit_level=1 AND audit_level IN ('thorough','standard','light'))),
        has_seats INTEGER NOT NULL CHECK(has_seats IN (0, 1)),
        has_closed_families INTEGER NOT NULL CHECK(has_closed_families IN (0, 1)),
        closed_families_json TEXT CHECK((has_closed_families=0 AND closed_families_json IS NULL) OR (has_closed_families=1 AND json_valid(closed_families_json) AND json_type(closed_families_json)='array')),
        has_wait INTEGER NOT NULL CHECK(has_wait IN (0, 1)),
        wait_until REAL CHECK(has_wait = 1 OR wait_until IS NULL),
        wait_reason TEXT NOT NULL,
        wait_account TEXT NOT NULL,
        why TEXT NOT NULL,
        has_line_summary INTEGER NOT NULL CHECK(has_line_summary IN (0, 1)),
        line_summary TEXT CHECK((has_line_summary=0 AND line_summary IS NULL) OR (has_line_summary=1 AND line_summary IS NOT NULL)),
        has_message_body INTEGER NOT NULL CHECK(has_message_body IN (0, 1)),
        message_body TEXT CHECK((has_message_body=0 AND message_body IS NULL) OR (has_message_body=1 AND length(trim(message_body)) > 0)),
        created_at REAL NOT NULL,
        created_by TEXT NOT NULL,
        UNIQUE (program, directive_version)
    )""",
    "CREATE UNIQUE INDEX alloc_idx_directives_effective_program ON alloc_directives (program) WHERE disposition = 'effective'",
    "CREATE INDEX alloc_idx_directives_prog_time ON alloc_directives (program, created_at DESC)",
    # 11 · alloc_directive_seats (zero defaults)
    """CREATE TABLE alloc_directive_seats (
        directive_id TEXT NOT NULL REFERENCES alloc_directives(directive_id) ON DELETE CASCADE,
        role_or_ladder TEXT NOT NULL CHECK(length(trim(role_or_ladder)) > 0),
        rank_order INTEGER NOT NULL CHECK(rank_order >= 0),
        agent TEXT NOT NULL CHECK(length(trim(agent)) > 0),
        account TEXT NOT NULL,
        slot_count INTEGER NOT NULL CHECK(slot_count >= 1),
        PRIMARY KEY (directive_id, role_or_ladder, rank_order)
    )""",
    # 12 · alloc_global_closures (singleton global pool-closures row)
    """CREATE TABLE alloc_global_closures (
        id INTEGER PRIMARY KEY CHECK(id = 1),
        closed_families TEXT CHECK(closed_families IS NULL OR (json_valid(closed_families) AND json_type(closed_families)='array')),
        version INTEGER NOT NULL CHECK(version >= 1),
        updated_by TEXT NOT NULL,
        updated_at REAL NOT NULL
    )""",
    # 13 · alloc_session_background (F3 R7 session background classification, FK to core sessions)
    """CREATE TABLE alloc_session_background (
        session_id TEXT PRIMARY KEY REFERENCES sessions(id),
        classification TEXT NOT NULL CHECK(classification IN ('background', 'foreground', 'not_recorded'))
    )""",
)

SCHEMA = (
    W1_F2_SCHEMA[0],
    W1_F2_SCHEMA[1],
    W6_STATEMENTS,
    STEP_4_BREAKING,
)

# Exact step-4 columns per kept table; JSON columns are encoded whole by the writer.
TABLE_COLUMNS = {
    "alloc_program_policy": (
        "program", "state", "closed_families", "role_seats", "line_summary", "lines_cap",
        "updated_by", "updated_at", "version",
    ),
    "alloc_global_closures": (
        "id", "closed_families", "version", "updated_by", "updated_at",
    ),
    "alloc_queue": (
        "queue_key", "program", "words", "note", "class", "care", "state", "unlined",
        "lines_min", "lines_max", "lines_fixed", "demand_lines", "share", "audit_level",
        "audit_final", "cap_pool", "cap_kind", "cap_value", "cap_unit", "start_cmd_json",
        "sort_order", "version", "updated_at", "updated_by",
    ),
    "alloc_holds": (
        "hold_id", "queue_key", "program", "state", "owner_seat", "created_by", "held_at",
        "release_kind", "release_at", "reason_text", "released_at", "released_by",
        "version", "updated_at", "updated_by",
    ),
    "alloc_hold_blockers": ("hold_id", "blocker_program"),
    "alloc_spikes": (
        "spike_id", "label", "starts_at", "release_by", "pace", "state", "started_at",
        "started_by", "cancelled_at", "cancelled_by", "note", "version", "updated_at",
        "updated_by",
    ),
    "alloc_spike_programs": ("spike_id", "program"),
    "alloc_spike_families": ("spike_id", "family"),
    "alloc_ladders": (
        "ladder_id", "scope_kind", "scope_key", "ladder_name", "roles_json", "enabled",
        "pinned", "version", "updated_at", "updated_by",
    ),
    "alloc_ladder_rungs": (
        "ladder_id", "tier", "ordinal", "agent", "model", "effort", "account",
        "route_pool", "banned",
    ),
    "alloc_directives": (
        "directive_id", "directive_version", "payload_sha256", "program", "verb",
        "disposition", "supersedes_directive_id", "message_id", "has_lines", "lines",
        "lines_held_by_dan", "has_audit_level", "audit_level", "has_seats",
        "has_closed_families", "closed_families_json", "has_wait", "wait_until",
        "wait_reason", "wait_account", "why", "has_line_summary", "line_summary",
        "has_message_body", "message_body", "created_at", "created_by",
    ),
    "alloc_directive_seats": (
        "directive_id", "role_or_ladder", "rank_order", "agent", "account", "slot_count",
    ),
    "alloc_session_background": ("session_id", "classification"),
}
JSON_COLUMNS = {
    "alloc_program_policy": ("closed_families", "role_seats"),
    "alloc_global_closures": ("closed_families",),
    "alloc_queue": ("start_cmd_json",),
    "alloc_ladders": ("roles_json",),
    "alloc_directives": ("closed_families_json",),
}
KEY_COLUMNS = {
    "alloc_program_policy": ("program",),
    "alloc_global_closures": ("id",),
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
    "alloc_session_background": ("session_id",),
}
VERSIONED_TABLES = frozenset({
    "alloc_program_policy",
    "alloc_global_closures",
    "alloc_queue",
    "alloc_holds",
    "alloc_spikes",
    "alloc_ladders",
})


def _table_names(store):
    return {r["name"] for r in store.read("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'alloc_%'")}


def present_core(store):
    """True when both core step-4 tables exist (alloc_program_policy and alloc_global_closures)."""
    return set(ALLOC_CORE_TABLES) <= _table_names(store)


present = present_core


def present_extended(store):
    """True when all 13 kept step-4 ``alloc_*`` tables exist."""
    return set(ALLOC_TABLES) <= _table_names(store)


def missing_tables(store):
    """The step-4 ``alloc_*`` tables this store does not hold yet, sorted."""
    return tuple(sorted(set(ALLOC_TABLES) - _table_names(store)))


# @beacon[
#   id=engine-alloc@ensure,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Writer-only initialization of the allocator's SQLite authority: turn on foreign keys and apply breaking step 4 via Store.schema(SCHEMA_NAME, SCHEMA, min_writer_version=4, min_reader_version=4), dropping the 6 look tables, clearing and recreating all 11 kept tables with zero DDL DEFAULTs, creating alloc_global_closures and alloc_session_background, and raising writer/reader floors to 4; readers never call it.,
# ]
def ensure(store):
    """Bring an ``alloc`` store to breaking step 4 (13 kept tables, floors 4/4); idempotent and writer-only."""
    store.enable_foreign_keys()
    store.schema(SCHEMA_NAME, SCHEMA, min_writer_version=4, min_reader_version=4)
