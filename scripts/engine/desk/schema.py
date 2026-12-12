"""Desk tables in the shared engine store; step 2 rebuilds desk_rulings in place, step 3 adds the typed Grill Me
proxy rounds and answers. The Desk's live command paths enter them since D-4."""
from __future__ import annotations

import time
import uuid

from ..store import Store

SCHEMA_NAME = "desk"
PROTOCOL_VERSION = 1

# W2-B P2's rebuilt desk_rulings: Step 1's columns in Step 1's order, with two differences — the desk_deliveries
# foreign key on delivery_key is gone, and delivery_state admits the Mail states 'held' and 'returned'. The same DDL
# installs both the side table and the final table, so the two shapes can never drift.
RULINGS_P2_SQL = """CREATE TABLE {} (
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

# W2-C's rebuild shapes: Step 1's columns and checks with the obsolete desk_deliveries foreign keys removed. The
# rulings shape is RULINGS_P2_SQL's own (delivery_key stays UNIQUE, delivery_state still admits held/returned), so the
# two copies cannot drift. Store.rebuild_table_drop_fk copies every row through a side table, preserving column order,
# UNIQUE and index shapes identically.
RUNS_CLEAN_SQL = """CREATE TABLE desk_runs (
    run_id TEXT PRIMARY KEY, desk_label TEXT, batch_id TEXT,
    state TEXT NOT NULL CHECK (state IN ('starting','running','finished','failed','withdrawn',
        'none accepted','abandoned','imported_orphan')),
    desk_session TEXT, proxy_session TEXT, proxy_round INTEGER NOT NULL DEFAULT 0,
    proxy_round_completed INTEGER NOT NULL DEFAULT 0,
    offer_role TEXT, offer_batch TEXT, offer_token TEXT, offer_accepted_at_ms INTEGER,
    first_input_uuid TEXT, card_notice_delivery_key TEXT,
    creator_pid INTEGER, creator_start_ticks TEXT, started_at_ms INTEGER NOT NULL, finished_at_ms INTEGER,
    explain_enrolled_at_ms INTEGER, explain_done_at_ms INTEGER, why TEXT, mode_by_program_json TEXT
)"""
RUNS_INDEX_SQLS = (
    "CREATE INDEX desk_runs_started ON desk_runs(started_at_ms DESC, run_id DESC)",
    "CREATE INDEX desk_runs_state ON desk_runs(state, started_at_ms)",
    """CREATE INDEX desk_runs_explain_pending ON desk_runs(explain_enrolled_at_ms, run_id)
       WHERE explain_enrolled_at_ms IS NOT NULL AND explain_done_at_ms IS NULL""",
    """CREATE INDEX desk_runs_pending_acceptance ON desk_runs(started_at_ms)
       WHERE offer_token IS NOT NULL AND offer_accepted_at_ms IS NULL AND state IN ('starting','running')""",
)
RULINGS_CLEAN_SQL = RULINGS_P2_SQL.format("desk_rulings")
RULINGS_INDEX_SQLS = (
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
)

# Before cutover_phase == 'phase4_moving' and while cutover_state != (1, 'live'), import_legacy Phase 2
# replaces desk_seq_log and re-seeds ruling_seq and ruling_chain_hash from genesis (0 / '0'*64) through the
# imported generation, preserves store_id (generated once at schema init; never wiped or rotated), and advances
# the protocol counters (cutover_state, cutover_phase, cutover_run_id, import_nexus_head, archive_commit) only as
# [ap:FJZJ5K] section 6.9's phase machine already states. Once cutover_phase == 'phase4_moving', Phase 2 does not
# run again. Once cutover_state == (1, 'live'), desk_seq_log is append-only: zero UPDATE, zero DELETE, zero
# age-pruning in D-1. Any later age-pruning floor is strictly > 730 days.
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
    # The named UNIQUE index is the column's uniqueness constraint and the incremental read's declared B-tree.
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
    # 2 · W2-B P2: desk_rulings is rebuilt so a Mail-backed ruling needs no desk_deliveries row at all. The foreign
    # key on delivery_key goes (W2-C owns desk_deliveries' drop) and delivery_state admits the two Mail states the
    # Desk mirrors ('held', 'returned'). Column order is Step 1's, so INSERT … SELECT copies every existing row.
    # Store.open runs with SQLite's default foreign_keys=OFF, so the rebuild is legal on fresh and existing stores.
    # The new shape is installed under its final name rather than via ALTER TABLE RENAME: SQLite's rename fixup
    # reads and rewrites sqlite_temp_master, and the store's one-database rule refuses a statement aimed at temp.
    RULINGS_P2_SQL.format("desk_rulings_v2"),
    "INSERT INTO desk_rulings_v2 SELECT * FROM desk_rulings",
    "DROP TABLE desk_rulings",
    RULINGS_P2_SQL.format("desk_rulings"),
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
    # 3 · W6-Engine-Typed P4: Grill Me proxy rounds and their answers become typed rows. A round is claimed with
    # its exclusive pre-effect witness before any host contact (so two callers cannot both start a seat), the
    # durable prompt text and the pre-minted native input identity ride in the same row, and one answer row per
    # question round is the only completion record. Integer milliseconds only; every closed set is a CHECK.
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
),)


# @beacon[
#   id=engine-desk@schema,
#   slice_labels=opc-desk-rulings,opc-engine,opc-memory,
#   kind=ast,
#   comment=Creates the Desk tables and indexed read and delivery seams in the shared store, then in step 2 rebuilds desk_rulings in place (same column order) to drop the desk_deliveries foreign key on delivery_key and admit the Mail states held and returned, copying every row through a side table and recreating all nine indexes, and in step 3 adds the typed Grill Me proxy rounds and answers with their four indexes (one round row per question, one answer row per round, both integer-millisecond timestamped and closed by CHECK); W2-C then rebuilds desk_runs through Store.rebuild_table_drop_fk to drop its own obsolete desk_deliveries foreign key, preserving every row, column name, UNIQUE constraint and index shape. Seeds pre-cutover protocol counters and one permanent store identity. A current Store.reader is a no-op. Phase 2 may replace the sequence witness only before phase4_moving; live history is append-only with zero D-1 pruning.,
# ]
def ensure(store: Store) -> None:
    """Apply the schema steps, retire the obsolete desk_deliveries foreign keys, and seed defaults without altering
    existing counters or a current reader.

    Step 2 is the one shipped rebuild: a fresh store runs it straight after step 1, an existing one runs it alone, and
    every ruling row survives because the two table shapes share their column order. Step 3 is additive: the typed
    Grill Me proxy rounds and answers arrive on a fresh and an existing store alike with no row rewrite. W2-C's
    rebuilds then remove the remaining References to desk_deliveries: desk_rulings is already clean after step 2,
    desk_runs is rebuilt in place, and each call is an idempotent no-op once its table is clean."""
    store.schema(SCHEMA_NAME, DESK_SCHEMA)
    if getattr(store, "read_only", False):
        return
    store.rebuild_table_drop_fk("desk_runs", RUNS_CLEAN_SQL, RUNS_INDEX_SQLS)
    store.rebuild_table_drop_fk("desk_rulings", RULINGS_CLEAN_SQL, RULINGS_INDEX_SQLS)
    at = int(time.time() * 1000)
    with store.write("desk") as tx:
        tx.execute("INSERT OR IGNORE INTO desk_modes VALUES ('default','[1, 2]','auto','schema',?)", (at,))
        for key, value, text in (
            ("cutover_state", 0, "pre_cutover"), ("cutover_phase", 0, "pre_cutover"),
            ("store_id", 1, str(uuid.uuid4())), ("ruling_seq", 0, "0" * 64),
            ("ruling_chain_hash", 0, "0" * 64),
        ):
            tx.execute("INSERT OR IGNORE INTO desk_counters VALUES (?,?,?,?)", (key, value, text, at))
