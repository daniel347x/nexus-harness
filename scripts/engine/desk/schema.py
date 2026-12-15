"""Desk tables in the shared engine store (Destination 2, F6 rev 37c / U8-P8): breaking step 4 (floors 4/4).

Steps 1-3 remain verbatim so fresh stores and existing v3 pre-C7 stores step cleanly into step 4.
Step 4 drops retired pre-C7 tables (`desk_proxy_answers`, `desk_proxy_rounds`, `desk_deliveries`,
`desk_import_errors`) and obsolete counters (`cutover_state`, `cutover_phase`, `sweep_heartbeat`),
creates `desk_relays` with bounded `desk_*` indexes, rebuilds `desk_runs`, `desk_run_items`,
`desk_rulings` (preserving pre-C7 history with `legacy_imported = 1` and read-only `pre_c7_report`
JSON, dropping `DEFAULT 'desk'` and legacy delivery/report columns), and `desk_modes` (`set_at_ms`,
dropping any seeded `'schema'` actor row). `ensure(store)` refuses via `DeskMigrationBlocked` when
an existing pre-C7 store still has open (`starting`/`running`) `desk_runs` rows.
"""
from __future__ import annotations

import time
import uuid

from ..store import Store, StoreError

SCHEMA_NAME = "desk"


class DeskMigrationBlocked(StoreError):
    """Pre-C7 Desk schema migration refused because one or more pre-C7 desk_runs are still open."""


# Kept solely for historical step 2 replay on fresh/pre-v2 stores.
_RULINGS_P2_SQL = """CREATE TABLE {} (
    ruling_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES desk_runs(run_id), item_ref TEXT NOT NULL,
    inbox_n INTEGER, program_ap TEXT,
    outcome TEXT NOT NULL CHECK (outcome IN ('settled','going-ahead','decided','to-dan','to-manager','parked','returned')),
    state TEXT NOT NULL CHECK (state IN ('active','answered','confirmed','overruled','wiped')),
    authority_rev INTEGER NOT NULL DEFAULT 1,
    authority_actor TEXT NOT NULL DEFAULT 'desk' CHECK (authority_actor IN ('desk','manager','dan','legacy_fate')),
    bar_json TEXT, bar_met INTEGER CHECK (bar_met IS NULL OR bar_met IN (0,1)),
    undoable INTEGER CHECK (undoable IS NULL OR undoable IN (0,1)),
    show_dan INTEGER CHECK (show_dan IS NULL OR show_dan IN (0,1)),
    attention INTEGER CHECK (attention IS NULL OR attention IN (1,2,3)),
    desk_label TEXT, written_by TEXT, written_at_ms INTEGER NOT NULL, written_day TEXT NOT NULL,
    delivery_key TEXT UNIQUE,
    delivery_state TEXT NOT NULL DEFAULT 'none' CHECK (delivery_state IN
        ('none','pending','claimed','dispatched','delivered','logged','failed','uncertain','queued','sending',
         'superseded','resolved_legacy','held','returned')),
    decision_id TEXT, report_id TEXT, report_folder TEXT, report_opened_at_ms INTEGER,
    report_writer TEXT, report_error TEXT,
    legacy_imported INTEGER NOT NULL DEFAULT 0 CHECK (legacy_imported IN (0,1)),
    updated_seq INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL
)"""

_DESK_RUNS_V4_SQL = """CREATE TABLE {name} (
    run_id TEXT PRIMARY KEY,
    desk_label TEXT,
    desk_session TEXT,
    dispatcher TEXT,
    state TEXT NOT NULL CHECK (state IN ('open','finished','superseded')),
    m1_message_id INTEGER,
    escalate_message_id INTEGER,
    card_notice_message_id INTEGER,
    for_dan_json TEXT,
    started_at REAL NOT NULL,
    finished_at REAL,
    why TEXT,
    mode_by_program_json TEXT,
    legacy_imported INTEGER NOT NULL CHECK (legacy_imported IN (0,1)),
    CHECK (legacy_imported = 1 OR (desk_session IS NOT NULL AND dispatcher IS NOT NULL AND m1_message_id IS NOT NULL))
)"""

_DESK_RUN_ITEMS_V4_SQL = """CREATE TABLE desk_run_items (
    run_id TEXT NOT NULL REFERENCES desk_runs(run_id),
    root_message_id INTEGER NOT NULL,
    source_message_id INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('open','done','released')),
    exit TEXT CHECK (exit IS NULL OR exit IN ('ruled','escalated')),
    ruling_id TEXT,
    prior_released_run_id TEXT,
    PRIMARY KEY (run_id, root_message_id)
)"""

_DESK_RULINGS_V4_SQL = """CREATE TABLE {name} (
    ruling_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL{run_fk},
    item_ref TEXT NOT NULL,
    inbox_n INTEGER,
    program_ap TEXT,
    outcome TEXT NOT NULL CHECK (outcome IN ('settled','going-ahead','decided','to-dan','to-manager','parked','returned')),
    state TEXT NOT NULL CHECK (state IN ('active','answered','confirmed','overruled','wiped')),
    authority_rev INTEGER NOT NULL DEFAULT 1,
    authority_actor TEXT NOT NULL CHECK (authority_actor IN ('desk','manager','dan','legacy_fate')),
    bar_json TEXT,
    bar_met INTEGER CHECK (bar_met IS NULL OR bar_met IN (0,1)),
    undoable INTEGER CHECK (undoable IS NULL OR undoable IN (0,1)),
    show_dan INTEGER CHECK (show_dan IS NULL OR show_dan IN (0,1)),
    attention INTEGER CHECK (attention IS NULL OR attention IN (1,2,3)),
    desk_label TEXT,
    written_by TEXT,
    written_at_ms INTEGER NOT NULL,
    written_day TEXT NOT NULL,
    root_message_id INTEGER,
    deliver TEXT CHECK (deliver IS NULL OR deliver IN ('answer','to-program','to-manager','recorded')),
    answer_message_id INTEGER,
    found_answer_id INTEGER,
    revises TEXT,
    ruling_message_id INTEGER,
    report_ap TEXT,
    grill_json TEXT,
    pre_c7_report TEXT,
    legacy_imported INTEGER NOT NULL CHECK (legacy_imported IN (0,1)),
    updated_seq INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    CHECK (legacy_imported = 1 OR (root_message_id IS NOT NULL AND deliver IS NOT NULL))
)"""

_DESK_MODES_V4_SQL = """CREATE TABLE {name} (
    scope TEXT PRIMARY KEY,
    bar_json TEXT NOT NULL,
    grill_mode TEXT NOT NULL CHECK (grill_mode IN ('auto','required','off')),
    set_by TEXT,
    set_at_ms INTEGER NOT NULL
)"""

_DESK_RELAYS_V4_SQL = """CREATE TABLE desk_relays (
    id INTEGER PRIMARY KEY,
    root_message_id INTEGER NOT NULL,
    source_message_id INTEGER NOT NULL,
    relay_message_id INTEGER NOT NULL,
    from_seat TEXT NOT NULL CHECK (from_seat IN ('role:inbox','role:desk','role:primary') OR from_seat LIKE 'program:[ap:%]'),
    to_seat TEXT NOT NULL CHECK (to_seat IN ('role:desk','role:primary') OR to_seat LIKE 'program:[ap:%]'),
    transfer_kind TEXT NOT NULL CHECK (transfer_kind IN ('inbox_relay','escalate','ruling_to_manager','ruling_to_program','primary_relay','primary_revision')),
    relayed_by TEXT NOT NULL,
    relayed_at REAL NOT NULL,
    run_id TEXT,
    seq INTEGER NOT NULL CHECK (seq >= 1),
    UNIQUE (root_message_id, seq)
)"""

DESK_SCHEMA = ((
    """CREATE TABLE desk_counters (
        key TEXT PRIMARY KEY, value INTEGER NOT NULL, text_value TEXT, updated_at_ms INTEGER NOT NULL
    )""",
    """CREATE TABLE desk_modes (
        scope TEXT PRIMARY KEY, bar_json TEXT NOT NULL,
        grill_mode TEXT NOT NULL CHECK (grill_mode IN ('off','auto','required')),
        set_by TEXT, updated_at_ms INTEGER NOT NULL
    )""",
    """CREATE TABLE desk_runs (
        run_id TEXT PRIMARY KEY, desk_label TEXT, batch_id TEXT,
        state TEXT NOT NULL CHECK (state IN ('starting','running','finished','failed','withdrawn',
            'none accepted','abandoned','imported_orphan')),
        desk_session TEXT, proxy_session TEXT, proxy_round INTEGER NOT NULL DEFAULT 0,
        proxy_round_completed INTEGER NOT NULL DEFAULT 0,
        offer_role TEXT, offer_batch TEXT, offer_token TEXT, offer_accepted_at_ms INTEGER,
        first_input_uuid TEXT, card_notice_delivery_key TEXT REFERENCES desk_deliveries(delivery_key),
        creator_pid INTEGER, creator_start_ticks TEXT, started_at_ms INTEGER NOT NULL, finished_at_ms INTEGER,
        explain_enrolled_at_ms INTEGER, explain_done_at_ms INTEGER, why TEXT, mode_by_program_json TEXT
    )""",
    "CREATE INDEX desk_runs_started ON desk_runs(started_at_ms DESC, run_id DESC)",
    "CREATE INDEX desk_runs_state ON desk_runs(state, started_at_ms)",
    """CREATE INDEX desk_runs_explain_pending ON desk_runs(explain_enrolled_at_ms, run_id)
       WHERE explain_enrolled_at_ms IS NOT NULL AND explain_done_at_ms IS NULL""",
    """CREATE INDEX desk_runs_pending_acceptance ON desk_runs(started_at_ms)
       WHERE offer_token IS NOT NULL AND offer_accepted_at_ms IS NULL AND state IN ('starting','running')""",
    """CREATE TABLE desk_run_items (
        run_id TEXT NOT NULL REFERENCES desk_runs(run_id), item_ref TEXT NOT NULL, inbox_n INTEGER,
        program_ap TEXT, sender TEXT, reply_address TEXT, asked_at_ms INTEGER, decision_id TEXT,
        accepted INTEGER NOT NULL DEFAULT 1 CHECK (accepted IN (0,1)), unaccepted_why TEXT,
        ruling_id TEXT UNIQUE REFERENCES desk_rulings(ruling_id), item_payload_json TEXT,
        PRIMARY KEY (run_id, item_ref)
    )""",
    """CREATE INDEX desk_run_items_pending ON desk_run_items(run_id) WHERE accepted = 1 AND ruling_id IS NULL""",
    """CREATE TABLE desk_rulings (
        ruling_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES desk_runs(run_id), item_ref TEXT NOT NULL,
        inbox_n INTEGER, program_ap TEXT,
        outcome TEXT NOT NULL CHECK (outcome IN ('settled','going-ahead','decided','to-dan','to-manager','parked','returned')),
        state TEXT NOT NULL CHECK (state IN ('active','answered','confirmed','overruled','wiped')),
        authority_rev INTEGER NOT NULL DEFAULT 1,
        authority_actor TEXT NOT NULL DEFAULT 'desk' CHECK (authority_actor IN ('desk','manager','dan','legacy_fate')),
        bar_json TEXT, bar_met INTEGER CHECK (bar_met IS NULL OR bar_met IN (0,1)),
        undoable INTEGER CHECK (undoable IS NULL OR undoable IN (0,1)),
        show_dan INTEGER CHECK (show_dan IS NULL OR show_dan IN (0,1)),
        attention INTEGER CHECK (attention IS NULL OR attention IN (1,2,3)),
        desk_label TEXT, written_by TEXT, written_at_ms INTEGER NOT NULL, written_day TEXT NOT NULL,
        delivery_key TEXT UNIQUE REFERENCES desk_deliveries(delivery_key),
        delivery_state TEXT NOT NULL DEFAULT 'none' CHECK (delivery_state IN
            ('none','pending','claimed','dispatched','delivered','logged','failed','uncertain','queued','sending',
             'superseded','resolved_legacy')),
        decision_id TEXT, report_id TEXT, report_folder TEXT, report_opened_at_ms INTEGER,
        report_writer TEXT, report_error TEXT,
        legacy_imported INTEGER NOT NULL DEFAULT 0 CHECK (legacy_imported IN (0,1)),
        updated_seq INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL
    )""",
    """CREATE UNIQUE INDEX desk_rulings_live_item ON desk_rulings(run_id, item_ref) WHERE legacy_imported = 0""",
    "CREATE INDEX desk_rulings_run ON desk_rulings(run_id, item_ref)",
    """CREATE INDEX desk_rulings_open_cards ON desk_rulings(written_at_ms, ruling_id)
       WHERE outcome IN ('to-dan','to-manager') AND state = 'active'""",
    """CREATE INDEX desk_rulings_settled ON desk_rulings(written_at_ms DESC, ruling_id DESC)
       WHERE outcome IN ('settled','going-ahead','decided') AND state != 'wiped'""",
    "CREATE INDEX desk_rulings_written_at ON desk_rulings(written_at_ms DESC, ruling_id DESC)",
    "CREATE INDEX desk_rulings_program ON desk_rulings(program_ap, written_at_ms DESC)",
    "CREATE INDEX desk_rulings_updated_at ON desk_rulings(updated_at_ms, ruling_id)",
    "CREATE UNIQUE INDEX desk_rulings_updated_seq ON desk_rulings(updated_seq)",
    """CREATE INDEX desk_rulings_decision ON desk_rulings(decision_id) WHERE decision_id IS NOT NULL""",
    """CREATE TABLE desk_ruling_bodies (
        ruling_id TEXT PRIMARY KEY REFERENCES desk_rulings(ruling_id),
        title TEXT, question TEXT, ruling_text TEXT, recommend TEXT, waiting_json TEXT, gate1_json TEXT,
        grill_json TEXT, see_also_json TEXT, item_meta_json TEXT, extra_json TEXT,
        legacy_git_path TEXT, legacy_git_blob TEXT, legacy_git_commit TEXT
    )""",
    """CREATE TABLE desk_ruling_notes (
        ruling_id TEXT NOT NULL REFERENCES desk_rulings(ruling_id), note_n INTEGER NOT NULL,
        basis TEXT NOT NULL CHECK (basis IN ('quoted','fact','inferred')),
        load_bearing INTEGER NOT NULL CHECK (load_bearing IN (0,1)),
        level INTEGER, q TEXT, a TEXT, quote TEXT, ref TEXT, date_text TEXT, pointer TEXT, checked_at TEXT,
        PRIMARY KEY (ruling_id, note_n)
    )""",
    """CREATE TABLE desk_ruling_evidence (
        ruling_id TEXT NOT NULL REFERENCES desk_rulings(ruling_id), seq INTEGER NOT NULL,
        ref TEXT, level INTEGER, effective_level INTEGER, climbs_to TEXT, said_at TEXT, age_days REAL,
        current INTEGER CHECK (current IS NULL OR current IN (0,1)),
        verified INTEGER CHECK (verified IS NULL OR verified IN (0,1)), PRIMARY KEY (ruling_id, seq)
    )""",
    """CREATE TABLE desk_ruling_fates (
        ruling_id TEXT NOT NULL REFERENCES desk_rulings(ruling_id), fate_seq INTEGER NOT NULL,
        command TEXT NOT NULL CHECK (command IN ('close','confirm','overrule','wipe')),
        new_state TEXT NOT NULL CHECK (new_state IN ('answered','confirmed','overruled','wiped')),
        actor_kind TEXT NOT NULL CHECK (actor_kind IN ('desk','manager','dan','legacy_fate')),
        actor_ref TEXT, by_turn TEXT, note TEXT, at_ms INTEGER NOT NULL, PRIMARY KEY (ruling_id, fate_seq)
    )""",
    """CREATE TABLE desk_deliveries (
        delivery_key TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES desk_runs(run_id),
        ruling_id TEXT REFERENCES desk_rulings(ruling_id),
        kind TEXT NOT NULL CHECK (kind IN ('ruling_to_program','ruling_to_manager','card_notice')),
        route_kind TEXT NOT NULL CHECK (route_kind IN ('direct_steer','standing_role')), door_key TEXT,
        target_address TEXT NOT NULL, fallback_program TEXT, voice_label TEXT, message_text TEXT NOT NULL,
        message_sha256 TEXT,
        state TEXT NOT NULL CHECK (state IN ('pending','claimed','dispatched','delivered','logged','failed','uncertain',
            'queued','sending','superseded','resolved_legacy')),
        delivery_native_state TEXT, attempt_seq INTEGER NOT NULL DEFAULT 0, retry_count INTEGER NOT NULL DEFAULT 0,
        next_retry_at_ms INTEGER, last_error TEXT,
        legacy_imported INTEGER NOT NULL DEFAULT 0 CHECK (legacy_imported IN (0,1)),
        claim_pid INTEGER, claim_start_ticks TEXT, claim_unit TEXT,
        first_claimed_at_ms INTEGER, claimed_at_ms INTEGER, s10_request_id TEXT,
        dispatched_session TEXT, dispatched_backend TEXT, dispatched_message_id TEXT, dispatched_at_ms INTEGER,
        reconcile_checks INTEGER NOT NULL DEFAULT 0, receipt_text TEXT, settled_at_ms INTEGER,
        created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL,
        CHECK ((route_kind = 'standing_role' AND door_key IS NOT NULL)
            OR (route_kind = 'direct_steer' AND door_key IS NULL)),
        CHECK ((kind = 'card_notice' AND ruling_id IS NULL)
            OR (kind IN ('ruling_to_program','ruling_to_manager') AND ruling_id IS NOT NULL))
    )""",
    """CREATE INDEX desk_deliveries_work ON desk_deliveries(state, next_retry_at_ms, created_at_ms)
       WHERE state IN ('pending','claimed','dispatched','uncertain','failed') AND legacy_imported = 0""",
    """CREATE INDEX desk_deliveries_legacy_open ON desk_deliveries(state, created_at_ms)
       WHERE legacy_imported = 1 AND state IN ('pending','claimed','dispatched','uncertain','failed')""",
    "CREATE INDEX desk_deliveries_ruling ON desk_deliveries(ruling_id) WHERE ruling_id IS NOT NULL",
    "CREATE INDEX desk_deliveries_run ON desk_deliveries(run_id)",
    """CREATE TABLE desk_import_errors (
        import_run_id TEXT NOT NULL, source_path TEXT NOT NULL, source_blob TEXT, ruling_id TEXT,
        error TEXT NOT NULL, raw_bytes_sha256 TEXT, recorded_at_ms INTEGER NOT NULL, resolved_at_ms INTEGER,
        PRIMARY KEY (import_run_id, source_path)
    )""",
    "CREATE TABLE desk_seq_log (seq INTEGER PRIMARY KEY, chain_hash TEXT NOT NULL)",
), (
    # 2 · W2-B P2: historical step 2 kept verbatim for replay on fresh/pre-v2 stores.
    _RULINGS_P2_SQL.format("desk_rulings_v2"),
    "INSERT INTO desk_rulings_v2 SELECT * FROM desk_rulings",
    "DROP TABLE desk_rulings",
    _RULINGS_P2_SQL.format("desk_rulings"),
    "INSERT INTO desk_rulings SELECT * FROM desk_rulings_v2",
    "DROP TABLE desk_rulings_v2",
    """CREATE UNIQUE INDEX desk_rulings_live_item ON desk_rulings(run_id, item_ref) WHERE legacy_imported = 0""",
    "CREATE INDEX desk_rulings_run ON desk_rulings(run_id, item_ref)",
    """CREATE INDEX desk_rulings_open_cards ON desk_rulings(written_at_ms, ruling_id)
       WHERE outcome IN ('to-dan','to-manager') AND state = 'active'""",
    """CREATE INDEX desk_rulings_settled ON desk_rulings(written_at_ms DESC, ruling_id DESC)
       WHERE outcome IN ('settled','going-ahead','decided') AND state != 'wiped'""",
    "CREATE INDEX desk_rulings_written_at ON desk_rulings(written_at_ms DESC, ruling_id DESC)",
    "CREATE INDEX desk_rulings_program ON desk_rulings(program_ap, written_at_ms DESC)",
    "CREATE INDEX desk_rulings_updated_at ON desk_rulings(updated_at_ms, ruling_id)",
    "CREATE UNIQUE INDEX desk_rulings_updated_seq ON desk_rulings(updated_seq)",
    """CREATE INDEX desk_rulings_decision ON desk_rulings(decision_id) WHERE decision_id IS NOT NULL""",
), (
    # 3 · W6-Engine-Typed P4: historical step 3 kept verbatim for replay on fresh/pre-v3 stores.
    """CREATE TABLE IF NOT EXISTS desk_proxy_rounds (
        round_id TEXT PRIMARY KEY CHECK(length(trim(round_id)) > 0),
        run_id TEXT NOT NULL REFERENCES desk_runs(run_id),
        round_num INTEGER NOT NULL CHECK(round_num >= 1),
        ruling_id TEXT NULL REFERENCES desk_rulings(ruling_id),
        item_ref TEXT NULL,
        question_num INTEGER NOT NULL CHECK(question_num >= 1),
        question_text TEXT NOT NULL CHECK(length(trim(question_text)) > 0),
        state TEXT NOT NULL DEFAULT 'claiming'
            CHECK(state IN ('claiming', 'dispatched', 'answered', 'abandoned')),
        proxy_session TEXT NOT NULL,
        round_input_uuid TEXT NOT NULL,
        first_prompt_text TEXT NULL,
        mail_key TEXT NULL,
        claim_pid INTEGER NULL,
        claim_start_ticks INTEGER NULL,
        claim_boot_id TEXT NULL,
        asked_at_ms INTEGER NOT NULL,
        dispatched_at_ms INTEGER NULL,
        completed_at_ms INTEGER NULL,
        UNIQUE(run_id, round_num, question_num)
    )""",
    "CREATE INDEX IF NOT EXISTS desk_proxy_rounds_run ON desk_proxy_rounds(run_id, round_num)",
    """CREATE INDEX IF NOT EXISTS desk_proxy_rounds_ruling ON desk_proxy_rounds(ruling_id)
       WHERE ruling_id IS NOT NULL""",
    """CREATE INDEX IF NOT EXISTS desk_proxy_rounds_open ON desk_proxy_rounds(run_id, state)
       WHERE state IN ('claiming', 'dispatched')""",
    """CREATE TABLE IF NOT EXISTS desk_proxy_answers (
        answer_id INTEGER PRIMARY KEY AUTOINCREMENT,
        round_id TEXT NOT NULL UNIQUE REFERENCES desk_proxy_rounds(round_id),
        status TEXT NOT NULL CHECK(status IN ('answered', 'below-bar', 'none')),
        basis TEXT NULL CHECK(basis IS NULL OR basis IN ('quoted', 'fact', 'inferred', 'none')),
        level INTEGER NULL CHECK(level IS NULL OR level BETWEEN 1 AND 6),
        load_bearing INTEGER NOT NULL DEFAULT 0 CHECK(load_bearing IN (0, 1)),
        verified INTEGER NOT NULL DEFAULT 0 CHECK(verified IN (0, 1)),
        answer_text TEXT NOT NULL DEFAULT '',
        quote_text TEXT NULL,
        pointer TEXT NULL,
        date_text TEXT NULL,
        checked_at TEXT NULL,
        evidence_refs_json TEXT NOT NULL DEFAULT '[]'
            CHECK(json_valid(evidence_refs_json) AND json_type(evidence_refs_json) = 'array'),
        why TEXT NULL,
        needs_fact TEXT NULL,
        answered_at_ms INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS desk_proxy_answers_round ON desk_proxy_answers(round_id)",
), (
    # 4 · Destination 2 F6 rev 37c / U8-P8 breaking step (floors 4/4):
    # Safe under PRAGMA foreign_keys=ON and zero ALTER TABLE RENAME (side-table rebuilds only).
    "DROP TABLE IF EXISTS desk_proxy_answers",
    "DROP TABLE IF EXISTS desk_proxy_rounds",
    "DROP TABLE IF EXISTS desk_run_items",
    "DROP TABLE IF EXISTS desk_import_errors",
    # Stage and empty the 4 kept child tables of desk_rulings so desk_rulings/desk_runs rebuild cleanly with FK=ON.
    """CREATE TABLE desk_ruling_bodies_v4_bak (
        ruling_id TEXT PRIMARY KEY,
        title TEXT, question TEXT, ruling_text TEXT, recommend TEXT, waiting_json TEXT, gate1_json TEXT,
        grill_json TEXT, see_also_json TEXT, item_meta_json TEXT, extra_json TEXT,
        legacy_git_path TEXT, legacy_git_blob TEXT, legacy_git_commit TEXT
    )""",
    "INSERT INTO desk_ruling_bodies_v4_bak SELECT * FROM desk_ruling_bodies",
    "DELETE FROM desk_ruling_bodies",
    """CREATE TABLE desk_ruling_notes_v4_bak (
        ruling_id TEXT NOT NULL, note_n INTEGER NOT NULL,
        basis TEXT NOT NULL, load_bearing INTEGER NOT NULL,
        level INTEGER, q TEXT, a TEXT, quote TEXT, ref TEXT, date_text TEXT, pointer TEXT, checked_at TEXT,
        PRIMARY KEY (ruling_id, note_n)
    )""",
    "INSERT INTO desk_ruling_notes_v4_bak SELECT * FROM desk_ruling_notes",
    "DELETE FROM desk_ruling_notes",
    """CREATE TABLE desk_ruling_evidence_v4_bak (
        ruling_id TEXT NOT NULL, seq INTEGER NOT NULL,
        ref TEXT, level INTEGER, effective_level INTEGER, climbs_to TEXT, said_at TEXT, age_days REAL,
        current INTEGER, verified INTEGER, PRIMARY KEY (ruling_id, seq)
    )""",
    "INSERT INTO desk_ruling_evidence_v4_bak SELECT * FROM desk_ruling_evidence",
    "DELETE FROM desk_ruling_evidence",
    """CREATE TABLE desk_ruling_fates_v4_bak (
        ruling_id TEXT NOT NULL, fate_seq INTEGER NOT NULL,
        command TEXT NOT NULL, new_state TEXT NOT NULL, actor_kind TEXT NOT NULL,
        actor_ref TEXT, by_turn TEXT, note TEXT, at_ms INTEGER NOT NULL, PRIMARY KEY (ruling_id, fate_seq)
    )""",
    "INSERT INTO desk_ruling_fates_v4_bak SELECT * FROM desk_ruling_fates",
    "DELETE FROM desk_ruling_fates",
    # Stage pre-C7 desk_rulings -> desk_rulings_v4 (preserving 5 old report columns in pre_c7_report JSON).
    _DESK_RULINGS_V4_SQL.format(name="desk_rulings_v4", run_fk=""),
    """INSERT INTO desk_rulings_v4 (
        ruling_id, run_id, item_ref, inbox_n, program_ap, outcome, state,
        authority_rev, authority_actor, bar_json, bar_met, undoable, show_dan, attention,
        desk_label, written_by, written_at_ms, written_day,
        root_message_id, deliver, answer_message_id, found_answer_id, revises,
        ruling_message_id, report_ap, grill_json, pre_c7_report,
        legacy_imported, updated_seq, updated_at_ms
    )
    SELECT
        ruling_id, run_id, item_ref, inbox_n, program_ap, outcome, state,
        authority_rev, authority_actor, bar_json, bar_met, undoable, show_dan, attention,
        desk_label, written_by, written_at_ms, written_day,
        NULL, NULL, NULL, NULL, NULL,
        NULL, NULL, NULL,
        CASE WHEN report_id IS NOT NULL OR report_folder IS NOT NULL OR report_opened_at_ms IS NOT NULL
                  OR report_writer IS NOT NULL OR report_error IS NOT NULL
             THEN json_object(
                 'id', report_id,
                 'folder', report_folder,
                 'opened_at_ms', report_opened_at_ms,
                 'writer', report_writer,
                 'error', report_error
             )
             ELSE NULL END,
        1, updated_seq, updated_at_ms
    FROM desk_rulings""",
    # Stage pre-C7 desk_runs -> desk_runs_v4 (failing closed on open pre-C7 starting/running rows).
    _DESK_RUNS_V4_SQL.format(name="desk_runs_v4"),
    """INSERT INTO desk_runs_v4 (
        run_id, desk_label, desk_session, dispatcher, state,
        m1_message_id, escalate_message_id, card_notice_message_id, for_dan_json,
        started_at, finished_at, why, mode_by_program_json, legacy_imported
    )
    SELECT
        run_id, desk_label, desk_session, NULL,
        CASE WHEN state = 'finished' THEN 'finished'
             WHEN state IN ('starting', 'running') THEN 'open_pre_c7_blocked'
             ELSE 'superseded' END,
        NULL, NULL, NULL, NULL,
        started_at_ms / 1000.0,
        CASE WHEN finished_at_ms IS NOT NULL THEN finished_at_ms / 1000.0 ELSE NULL END,
        CASE WHEN state = 'finished' THEN why
             ELSE 'pre_c7:' || state || COALESCE(': ' || why, '') END,
        mode_by_program_json,
        1
    FROM desk_runs""",
    # Break any v1 desk_runs -> desk_deliveries FK before dropping desk_deliveries, desk_rulings, desk_runs.
    "UPDATE desk_runs SET card_notice_delivery_key = NULL",
    "DROP TABLE IF EXISTS desk_deliveries",
    "DROP TABLE desk_rulings",
    "DROP TABLE desk_runs",
    # Install final v4 desk_runs + desk_* indexes.
    _DESK_RUNS_V4_SQL.format(name="desk_runs"),
    "INSERT INTO desk_runs SELECT * FROM desk_runs_v4",
    "DROP TABLE desk_runs_v4",
    "CREATE UNIQUE INDEX desk_runs_open_session ON desk_runs(desk_session) WHERE state = 'open'",
    "CREATE INDEX desk_runs_open ON desk_runs(started_at ASC, run_id ASC) WHERE state = 'open'",
    "CREATE INDEX desk_runs_started ON desk_runs(started_at DESC, run_id DESC)",
    # Install final v4 desk_run_items + desk_* indexes (pre-C7 item rows dropped per FFE6L8:104).
    _DESK_RUN_ITEMS_V4_SQL,
    "CREATE UNIQUE INDEX desk_run_items_open_root ON desk_run_items(root_message_id) WHERE state = 'open'",
    "CREATE INDEX desk_run_items_root_source ON desk_run_items(root_message_id, source_message_id, state)",
    "CREATE INDEX desk_run_items_source ON desk_run_items(source_message_id, root_message_id ASC, run_id ASC)",
    "CREATE INDEX desk_run_items_root_released ON desk_run_items(root_message_id, run_id DESC) WHERE state = 'released'",
    # Install final v4 desk_rulings + desk_* indexes.
    _DESK_RULINGS_V4_SQL.format(name="desk_rulings", run_fk=" REFERENCES desk_runs(run_id)"),
    "INSERT INTO desk_rulings SELECT * FROM desk_rulings_v4",
    "DROP TABLE desk_rulings_v4",
    """CREATE UNIQUE INDEX desk_rulings_live_root ON desk_rulings(run_id, root_message_id)
       WHERE legacy_imported = 0 AND root_message_id IS NOT NULL""",
    "CREATE INDEX desk_rulings_run ON desk_rulings(run_id, item_ref)",
    "CREATE INDEX desk_rulings_root ON desk_rulings(root_message_id) WHERE root_message_id IS NOT NULL",
    """CREATE INDEX desk_rulings_explain_owed ON desk_rulings(written_at_ms ASC, ruling_id ASC)
       WHERE report_ap IS NULL""",
    """CREATE INDEX desk_rulings_open_cards ON desk_rulings(written_at_ms, ruling_id)
       WHERE outcome IN ('to-dan','to-manager') AND state = 'active'""",
    """CREATE INDEX desk_rulings_settled ON desk_rulings(written_at_ms DESC, ruling_id DESC)
       WHERE outcome IN ('settled','going-ahead','decided') AND state != 'wiped'""",
    "CREATE INDEX desk_rulings_written_at ON desk_rulings(written_at_ms DESC, ruling_id DESC)",
    "CREATE INDEX desk_rulings_program ON desk_rulings(program_ap, written_at_ms DESC)",
    "CREATE INDEX desk_rulings_updated_at ON desk_rulings(updated_at_ms, ruling_id)",
    "CREATE UNIQUE INDEX desk_rulings_updated_seq ON desk_rulings(updated_seq)",
    # Restore the 4 kept child tables of desk_rulings and drop staging backups.
    "INSERT INTO desk_ruling_bodies SELECT * FROM desk_ruling_bodies_v4_bak",
    "DROP TABLE desk_ruling_bodies_v4_bak",
    "INSERT INTO desk_ruling_notes SELECT * FROM desk_ruling_notes_v4_bak",
    "DROP TABLE desk_ruling_notes_v4_bak",
    "INSERT INTO desk_ruling_evidence SELECT * FROM desk_ruling_evidence_v4_bak",
    "DROP TABLE desk_ruling_evidence_v4_bak",
    "INSERT INTO desk_ruling_fates SELECT * FROM desk_ruling_fates_v4_bak",
    "DROP TABLE desk_ruling_fates_v4_bak",
    # Create NEW desk_relays + desk_* indexes.
    _DESK_RELAYS_V4_SQL,
    "CREATE UNIQUE INDEX desk_relays_relay_root ON desk_relays(relay_message_id, root_message_id)",
    "CREATE INDEX desk_relays_root ON desk_relays(root_message_id, seq DESC)",
    "CREATE INDEX desk_relays_relay_msg ON desk_relays(relay_message_id, id ASC)",
    "CREATE INDEX desk_relays_to_seat ON desk_relays(to_seat, id DESC)",
    # Rebuild desk_modes (updated_at_ms -> set_at_ms, dropping any seeded 'schema' actor row).
    _DESK_MODES_V4_SQL.format(name="desk_modes_v4"),
    """INSERT INTO desk_modes_v4 (scope, bar_json, grill_mode, set_by, set_at_ms)
       SELECT scope, bar_json, grill_mode, set_by, updated_at_ms
       FROM desk_modes
       WHERE set_by IS NULL OR set_by != 'schema'""",
    "DROP TABLE desk_modes",
    _DESK_MODES_V4_SQL.format(name="desk_modes"),
    "INSERT INTO desk_modes SELECT * FROM desk_modes_v4",
    "DROP TABLE desk_modes_v4",
    # Drop retired protocol counters while keeping store_id, ruling_seq, ruling_chain_hash, desk_label, DR-*.
    "DELETE FROM desk_counters WHERE key IN ('cutover_state', 'cutover_phase', 'sweep_heartbeat')",
),)


# @beacon[
#   id=engine-desk@schema,
#   slice_labels=opc-desk-rulings,opc-engine,opc-memory,
#   kind=ast,
#   comment=Applies breaking Desk schema v4 (floors 4/4) in engine.sqlite3: refuses pre-C7 open runs via DeskMigrationBlocked (checked through PRAGMA table_info with zero sqlite_master probe), creates desk_relays, rebuilds desk_runs/desk_run_items/desk_rulings/desk_modes with desk_* indexes and read-only pre_c7_report history, drops retired tables/counters/'schema' mode, and seeds store_id/ruling_seq/ruling_chain_hash on writable stores.,
# ]
def ensure(store: Store) -> int:
    """Apply Desk schema v4 (floors 4/4) on a writable store and seed core witness counters."""
    cols = {row["name"] for row in store.read("PRAGMA table_info(desk_runs)")}
    if "started_at_ms" in cols:
        open_runs = store.read(
            "SELECT run_id FROM desk_runs WHERE state IN ('starting', 'running') ORDER BY run_id"
        )
        if open_runs:
            ids = ", ".join(row["run_id"] for row in open_runs)
            raise DeskMigrationBlocked(
                f"cannot migrate desk schema to v4 while pre-C7 desk_runs are open: {ids}"
            )
    version = store.schema(SCHEMA_NAME, DESK_SCHEMA, min_writer_version=4, min_reader_version=4)
    at = int(time.time() * 1000)
    with store.write("desk") as tx:
        for key, value, text in (
            ("store_id", 1, str(uuid.uuid4())),
            ("ruling_seq", 0, "0" * 64),
            ("ruling_chain_hash", 0, "0" * 64),
        ):
            tx.execute("INSERT OR IGNORE INTO desk_counters VALUES (?,?,?,?)", (key, value, text, at))
    return version
