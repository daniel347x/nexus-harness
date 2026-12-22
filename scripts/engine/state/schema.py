"""Core first-class state DDL for Destination 2 (`programs`, `sessions`, `messages`, `cutover`).

Step 1 creates the four core tables (95 core fact columns + structural `cutover.id`) and 18 core secondary
indexes (9 `sessions` + 9 `messages`) settled on locked `packet-d33` rev 33 (`[ap:ZOOST3]`). Step 2
(`2c-hooks`, `CH-F1-1` / `[ap:8F4HCI]`) adds the 7 locked nullable F1/F3 `sessions` columns (zero SQL
defaults, `context_target` CHECK `(>0 AND <=1)`) and 2 partial indexes (`sessions_open_login_idx`,
`sessions_open_pool_idx`). Step 3 (`packet-d2d3-e`, Core LOCK amendment D-3 `[ap:VU743F]`) adds 2
nullable core `sessions` columns (`cwd`, `effort`; zero SQL defaults, zero indexes). Step 4 (C3 · F4 LOCK
`[ap:Q3ACVR]` §3.14.6 + Unit 5 B7 `[ap:Q1O3A5]`) adds nullable `programs.export_opt_out` (CHECK NULL/0/1,
zero SQL default, zero index) and partial index `idx_sessions_program_close_requested` on
`sessions(program) WHERE close_requested_at IS NOT NULL`. Step 5 (F4 LOCK `[ap:Q3ACVR]` §3.14.4 & §3.14.6)
adds 4 nullable F4 `messages` columns (`door`, `original_text`, `reply_segments_json`, `author_kind`, zero SQL
defaults) and 2 partial `sessions` indexes (`idx_sessions_open_started_at`, `idx_sessions_close_requested_at`).
Step 6 adds 2 additive partial indexes (`idx_messages_to_wake_id`, `idx_sessions_parent_id`). Step 7 (D4-12 CQ-2
`[ap:OG7C7M]`) adds nullable `messages.ref` (zero SQL default) and partial index `idx_messages_ref`, for 110
managed fact columns total. Step 8 (CQ-U9-1 / packet-so-r20) adds `idx_messages_sender_id` on
`messages(sender, id)`. Step 9 (Unit 2 Chain 4 r1 / `[ap:8LDW5W]` WO-1) adds partial index
`idx_sessions_daily_counted` on `sessions(started_by_job, id)` covering only potentially counted
`job:oc-engine-daily` rows (open rows on any engine or close-requested Claude/Neon rows whose current
generation has not been observed drained). Zero SQL defaults, zero foreign keys, zero triggers, and zero
`records` table (Dan `[ap:ERM79I]`). Step 10 ([ap:FK68LN], [ap:QAYD7K]) adds nullable,
birth-immutable sessions.app_act without backfill, bringing managed fact columns to 111. Step 11
([ap:X7XMQ5] rev 3 Gate G4a) adds nullable sessions.stop_note TEXT (zero SQL default, zero index, no
backfill), bringing managed fact columns to 112 while preserving compatibility floors 9. Step 12 (close spec
[ap:8A9S5O] rev 14) adds nullable sessions.parked_reason / parked_generation / parked_at / idle_at (116 managed
fact columns, no backfill) and drops and recreates six partial indexes on the logical-open predicate (the daily-counted
open arm on the active predicate), leaving idx_sessions_open_started_at and idx_sessions_close_requested_at unchanged;
narrowed partial indexes are a breaking change, so both compatibility floors rise to 12 in the same transaction.
Step 13 ([ap:AZQ9CC] rev 3) rebuilds messages through Store's RebuildTable step so kind also admits internal
away records, preserving the same 36 columns, 12 indexes and every row and id. Both floors rise to 13.
"""
from __future__ import annotations

from dataclasses import replace

from ..store import RebuildTable, Store

SCHEMA_NAME: str = "state"

# The two open meanings (close spec [ap:8A9S5O] rev 14). Logical-open keeps idle-parked rows (live, unclosed,
# process freed); active is its subset still holding a process or slot. Partial indexes and Room's reads use these
# exact texts so SQLite can match every open read to an index; everyday-parked rows are in neither.
LOGICAL_OPEN_PREDICATE: str = "close_requested_at IS NULL AND (parked_reason IS NULL OR parked_reason = 'idle')"
ACTIVE_PREDICATE: str = "close_requested_at IS NULL AND parked_reason IS NULL"
RUNNING_PREDICATE: str = "live_state = 'running'"

# @beacon[
#   id=engine.state.schema@STATE_SCHEMA,
#   slice_labels=opc-data-map,opc-stores,
#   kind=ast,
#   comment=State DDL preserves steps 1-19 and appends step 20 (nullable immutable programs.folder_name + idx_programs_folder_name) with floors 20/19.,
# ]
STATE_SCHEMA: tuple[tuple[str, ...] | RebuildTable, ...] = (
    (
        """CREATE TABLE IF NOT EXISTS programs (
            id TEXT PRIMARY KEY NOT NULL,
            kind TEXT CHECK (kind IS NULL OR kind IN ('full', 'quick')),
            title TEXT,
            started_at REAL,
            started_by TEXT,
            excluded_families TEXT,
            paused_until TEXT,
            stance TEXT CHECK (stance IS NULL OR stance IN ('done', 'halted', 'waiting')),
            stance_note TEXT,
            stance_until REAL,
            stance_at REAL,
            stance_by TEXT,
            lifecycle TEXT CHECK (lifecycle IS NULL OR lifecycle IN ('open', 'sealed')),
            sealed_at REAL,
            sealed_by TEXT,
            pause_why TEXT,
            pause_ref TEXT,
            notes_ap TEXT,
            skyview TEXT,
            brief TEXT,
            project_map TEXT
        )""",
        """CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY NOT NULL,
            engine TEXT NOT NULL CHECK (engine IN ('claude', 'opencode', 'antigravity')),
            program TEXT,
            socket TEXT,
            parent TEXT,
            role TEXT NOT NULL,
            model TEXT,
            requested_model TEXT,
            requested_ladder TEXT,
            requested_rung TEXT,
            generation INTEGER,
            pid INTEGER,
            pid_start INTEGER,
            boot_id TEXT,
            binding_sha256 TEXT,
            spool TEXT,
            read_offset INTEGER,
            seat TEXT CHECK (
                seat IS NULL
                OR seat IN ('role:primary', 'role:inbox', 'role:desk', 'role:allocator')
                OR (
                    substr(seat, 1, 12) = 'program:[ap:'
                    AND substr(seat, -1) = ']'
                    AND length(seat) > 13
                    AND instr(substr(seat, 13, length(seat) - 13), ']') = 0
                    AND instr(substr(seat, 13, length(seat) - 13), ' ') = 0
                )
            ),
            seat_number INTEGER,
            holds_seat INTEGER NOT NULL CHECK (holds_seat IN (0, 1)),
            seat_input INTEGER,
            covered_seq INTEGER NOT NULL,
            stop_kind TEXT CHECK (
                stop_kind IS NULL OR stop_kind IN ('done', 'partial', 'failed', 'halted', 'waiting', 'handoff')
            ),
            stopped_at REAL,
            context_tokens INTEGER,
            context_window INTEGER,
            context_at REAL,
            started_at REAL,
            started_by_job TEXT,
            close_requested_at REAL,
            close_requested_by TEXT,
            engine_session_id TEXT,
            program_kind TEXT CHECK (program_kind IS NULL OR program_kind IN ('program', 'freestanding')),
            transcript_path TEXT,
            run_dir TEXT,
            run_scope TEXT,
            drained_generation INTEGER,
            close_on_done INTEGER NOT NULL CHECK (close_on_done IN (0, 1)),
            label TEXT,
            excluded_families TEXT,
            prompt_source TEXT
        )""",
        """CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY,
            key TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('steer', 'ask', 'answer', 'ring', 'notice', 'carry')),
            sender TEXT,
            "to" TEXT NOT NULL,
            body TEXT,
            record TEXT,
            reply_to INTEGER,
            supersedes INTEGER,
            carry_of INTEGER,
            wake TEXT NOT NULL CHECK (
                wake = 'now'
                OR (substr(wake, 1, 3) = 'at:' AND length(trim(substr(wake, 4))) > 0)
                OR (substr(wake, 1, 8) = 'covered:' AND length(trim(substr(wake, 9))) > 0)
                OR (substr(wake, 1, 5) = 'gone:' AND length(trim(substr(wake, 6))) > 0)
            ),
            delivery TEXT NOT NULL CHECK (delivery IN ('steer', 'queue')),
            created_at REAL NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('waiting', 'passing', 'passed', 'not known', 'returned')),
            passed_to TEXT,
            native_id TEXT,
            generation INTEGER,
            claim_pid INTEGER,
            claim_start INTEGER,
            claim_boot TEXT,
            claims INTEGER NOT NULL,
            rang_on TEXT CHECK (
                rang_on IS NULL OR rang_on IN (
                    'gone', 'closed', 'returned', 'time',
                    'covered:done', 'covered:partial', 'covered:failed',
                    'covered:halted', 'covered:waiting', 'covered:handoff'
                )
            ),
            marked_at REAL,
            passed_at REAL,
            passed_seq INTEGER,
            replied_at REAL,
            reply_error TEXT,
            refused_at REAL,
            refused_why TEXT,
            returned_why TEXT CHECK (
                returned_why IS NULL
                OR returned_why IN ('sealed', 'session_closed', 'superseded', 'dropped', 'covered', 'retired')
            ),
            body_dropped_at REAL
        )""",
        """CREATE TABLE IF NOT EXISTS cutover (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            boot_id TEXT NOT NULL,
            recorded_at REAL NOT NULL
        )""",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_key ON messages(key)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_passing_passed_to ON messages(passed_to) WHERE state = 'passing'",
        "CREATE INDEX IF NOT EXISTS idx_messages_supersedes ON messages(supersedes)",
        "CREATE INDEX IF NOT EXISTS idx_messages_state ON messages(state)",
        "CREATE INDEX IF NOT EXISTS idx_messages_carry_of ON messages(carry_of)",
        "CREATE INDEX IF NOT EXISTS idx_messages_passed_to_state ON messages(passed_to, state)",
        "CREATE INDEX IF NOT EXISTS idx_messages_owes_work ON messages(passed_to, passed_seq) WHERE state = 'passed' AND (sender IS NULL OR sender != 'job:oc-base-warm')",
        'CREATE INDEX IF NOT EXISTS idx_messages_to_state_id ON messages("to", state, id)',
        "CREATE INDEX IF NOT EXISTS idx_messages_drop_body ON messages(id) WHERE body IS NOT NULL AND state IN ('passed', 'returned')",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_seat_held ON sessions(seat) WHERE holds_seat = 1",
        "CREATE INDEX IF NOT EXISTS idx_sessions_seat_seat_number ON sessions(seat, seat_number) WHERE seat IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS idx_sessions_engine_session_id ON sessions(engine_session_id)",
        "CREATE INDEX IF NOT EXISTS idx_sessions_open_engine_role ON sessions(engine, role) WHERE close_requested_at IS NULL",
        "CREATE INDEX IF NOT EXISTS idx_sessions_open_parent_role ON sessions(parent, role) WHERE close_requested_at IS NULL",
        "CREATE INDEX IF NOT EXISTS idx_sessions_socket ON sessions(socket)",
        "CREATE INDEX IF NOT EXISTS idx_sessions_program ON sessions(program)",
        "CREATE INDEX IF NOT EXISTS idx_sessions_started_at ON sessions(started_at)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_open_label ON sessions(label) WHERE close_requested_at IS NULL",
    ),
    # Step 2 (2c-hooks · CH-F1-1 & F1/F3 LOCK [ap:8F4HCI]): 7 locked nullable sessions cols (zero defaults) + 2 partial indexes.
    (
        "ALTER TABLE sessions ADD COLUMN row TEXT",
        "ALTER TABLE sessions ADD COLUMN context_target REAL CHECK (context_target IS NULL OR (context_target > 0 AND context_target <= 1))",
        "ALTER TABLE sessions ADD COLUMN login TEXT",
        "ALTER TABLE sessions ADD COLUMN login_dir TEXT",
        "ALTER TABLE sessions ADD COLUMN login_scope TEXT",
        "CREATE INDEX IF NOT EXISTS sessions_open_login_idx ON sessions(login) WHERE close_requested_at IS NULL AND login IS NOT NULL",
        "ALTER TABLE sessions ADD COLUMN pool TEXT",
        "ALTER TABLE sessions ADD COLUMN pool_read TEXT",
        "CREATE INDEX IF NOT EXISTS sessions_open_pool_idx ON sessions(engine, pool) WHERE close_requested_at IS NULL AND pool IS NOT NULL",
    ),
    # Step 3 (packet-d2d3-e · Core LOCK amendment D-3 [ap:VU743F]): 2 nullable core sessions cols (zero defaults, zero indexes).
    (
        "ALTER TABLE sessions ADD COLUMN cwd TEXT",
        "ALTER TABLE sessions ADD COLUMN effort TEXT",
    ),
    # Step 4 (C3 · F4 LOCK [ap:Q3ACVR] §3.14.6 + Unit 5 B7 [ap:Q1O3A5]): programs.export_opt_out (zero default, zero index) + idx_sessions_program_close_requested.
    (
        "ALTER TABLE programs ADD COLUMN export_opt_out INTEGER CHECK (export_opt_out IS NULL OR export_opt_out IN (0, 1))",
        "CREATE INDEX IF NOT EXISTS idx_sessions_program_close_requested ON sessions(program) WHERE close_requested_at IS NOT NULL",
    ),
    # Step 5 (F4 LOCK [ap:Q3ACVR] §3.14.4 & §3.14.6): 4 nullable F4 messages cols (zero defaults) + 2 additive sessions partial indexes.
    (
        "ALTER TABLE messages ADD COLUMN door TEXT CHECK (door IS NULL OR substr(door, 1, 18) = 'cloudflare_access:' OR substr(door, 1, 7) = 'paired:' OR door = 'loopback')",
        "ALTER TABLE messages ADD COLUMN original_text TEXT",
        "ALTER TABLE messages ADD COLUMN reply_segments_json TEXT",
        "ALTER TABLE messages ADD COLUMN author_kind TEXT CHECK (author_kind IS NULL OR author_kind IN ('dan_app', 'app_notice', 'agent', 'job', 'author_not_recorded'))",
        "CREATE INDEX IF NOT EXISTS idx_sessions_open_started_at ON sessions(started_at) WHERE close_requested_at IS NULL",
        "CREATE INDEX IF NOT EXISTS idx_sessions_close_requested_at ON sessions(close_requested_at, started_at) WHERE close_requested_at IS NOT NULL",
    ),
    # Step 6 (C0 · M1 D4-12 window read [ap:L2POPW] + O2 Sub-sessions 15-s15:56 / [ap:MZAGJ0]; ruling [ap:3GYWJF]):
    # 2 additive partial indexes over already-locked core columns (zero new tables/columns).
    (
        'CREATE INDEX IF NOT EXISTS idx_messages_to_wake_id ON messages("to", wake, id) WHERE wake IS NOT NULL',
        "CREATE INDEX IF NOT EXISTS idx_sessions_parent_id ON sessions(parent, id) WHERE parent IS NOT NULL",
    ),
    # Step 7 (C2 · D4-12 CQ-2 [ap:OG7C7M]): nullable messages.ref (zero default) + partial index idx_messages_ref.
    (
        "ALTER TABLE messages ADD COLUMN ref TEXT",
        "CREATE INDEX IF NOT EXISTS idx_messages_ref ON messages(ref) WHERE ref IS NOT NULL",
    ),
    # Step 8 (CQ-U9-1 / packet-so-r20): additive messages(sender, id) index for L1 id-watermark reads.
    (
        "CREATE INDEX IF NOT EXISTS idx_messages_sender_id ON messages(sender, id)",
    ),
    # Step 9 (Unit 2 Chain 4 r1 · [ap:8LDW5W] WO-1, discharges [ap:HZZNEO]/F1): additive partial index for
    # bounded I-16 job:oc-engine-daily concurrency admission (excludes closed OpenCode and already-drained
    # closed Claude/Neon history so sessions.start never scans sessions or probes historical rows).
    (
        "CREATE INDEX IF NOT EXISTS idx_sessions_daily_counted ON sessions(started_by_job, id) "
        "WHERE started_by_job = 'job:oc-engine-daily' "
        "AND (close_requested_at IS NULL "
        "OR (engine IN ('claude', 'antigravity') "
        "AND (drained_generation IS NULL OR generation IS NULL OR drained_generation < generation)))",
    ),
    # Step 10 ([ap:FK68LN], checked delta [ap:QAYD7K]): explicit App act, written once by F1 X1.
    ("ALTER TABLE sessions ADD COLUMN app_act TEXT",),
    # Step 11 ([ap:X7XMQ5] rev 3 Gate G4a): additive nullable current last-stop scalar (zero default, zero index).
    ("ALTER TABLE sessions ADD COLUMN stop_note TEXT",),
    # Step 12 (close spec [ap:8A9S5O] rev 14): four additive nullable park columns, then DROP + recreate the six
    # narrowed partial indexes. CREATE INDEX IF NOT EXISTS alone would keep a v1-v11 store's old predicates.
    (
        "ALTER TABLE sessions ADD COLUMN parked_reason TEXT "
        "CHECK (parked_reason IS NULL OR parked_reason IN ('idle', 'everyday'))",
        "ALTER TABLE sessions ADD COLUMN parked_generation INTEGER CHECK ("
        "parked_reason IS NULL "
        "OR (engine = 'opencode' AND parked_generation IS NULL) "
        "OR (engine IN ('claude', 'antigravity') AND parked_generation IS NOT NULL AND parked_generation IS generation))",
        "ALTER TABLE sessions ADD COLUMN parked_at REAL",
        "ALTER TABLE sessions ADD COLUMN idle_at REAL",
        "DROP INDEX IF EXISTS idx_sessions_open_label",
        f"CREATE UNIQUE INDEX idx_sessions_open_label ON sessions(label) WHERE {LOGICAL_OPEN_PREDICATE}",
        "DROP INDEX IF EXISTS idx_sessions_open_engine_role",
        f"CREATE INDEX idx_sessions_open_engine_role ON sessions(engine, role) WHERE {LOGICAL_OPEN_PREDICATE}",
        "DROP INDEX IF EXISTS idx_sessions_open_parent_role",
        f"CREATE INDEX idx_sessions_open_parent_role ON sessions(parent, role) WHERE {LOGICAL_OPEN_PREDICATE}",
        "DROP INDEX IF EXISTS sessions_open_login_idx",
        f"CREATE INDEX sessions_open_login_idx ON sessions(login) WHERE {LOGICAL_OPEN_PREDICATE} AND login IS NOT NULL",
        "DROP INDEX IF EXISTS sessions_open_pool_idx",
        f"CREATE INDEX sessions_open_pool_idx ON sessions(engine, pool) WHERE {LOGICAL_OPEN_PREDICATE} AND pool IS NOT NULL",
        "DROP INDEX IF EXISTS idx_sessions_daily_counted",
        "CREATE INDEX idx_sessions_daily_counted ON sessions(started_by_job, id) "
        "WHERE started_by_job = 'job:oc-engine-daily' "
        f"AND (({ACTIVE_PREDICATE}) "
        "OR (engine IN ('claude', 'antigravity') "
        "AND (drained_generation IS NULL OR generation IS NULL OR drained_generation < generation)))",
    ),
    # Step 13 (carrier [ap:AZQ9CC] rev 3): one additional kind, no other table or index change.
    RebuildTable(
        table="messages",
        create_sql="""CREATE TABLE messages (
            id INTEGER PRIMARY KEY,
            key TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('steer', 'ask', 'answer', 'ring', 'notice', 'carry', 'away')),
            sender TEXT,
            "to" TEXT NOT NULL,
            body TEXT,
            record TEXT,
            reply_to INTEGER,
            supersedes INTEGER,
            carry_of INTEGER,
            wake TEXT NOT NULL CHECK (
                wake = 'now'
                OR (substr(wake, 1, 3) = 'at:' AND length(trim(substr(wake, 4))) > 0)
                OR (substr(wake, 1, 8) = 'covered:' AND length(trim(substr(wake, 9))) > 0)
                OR (substr(wake, 1, 5) = 'gone:' AND length(trim(substr(wake, 6))) > 0)
            ),
            delivery TEXT NOT NULL CHECK (delivery IN ('steer', 'queue')),
            created_at REAL NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('waiting', 'passing', 'passed', 'not known', 'returned')),
            passed_to TEXT,
            native_id TEXT,
            generation INTEGER,
            claim_pid INTEGER,
            claim_start INTEGER,
            claim_boot TEXT,
            claims INTEGER NOT NULL,
            rang_on TEXT CHECK (
                rang_on IS NULL OR rang_on IN (
                    'gone', 'closed', 'returned', 'time',
                    'covered:done', 'covered:partial', 'covered:failed',
                    'covered:halted', 'covered:waiting', 'covered:handoff'
                )
            ),
            marked_at REAL,
            passed_at REAL,
            passed_seq INTEGER,
            replied_at REAL,
            reply_error TEXT,
            refused_at REAL,
            refused_why TEXT,
            returned_why TEXT CHECK (
                returned_why IS NULL
                OR returned_why IN ('sealed', 'session_closed', 'superseded', 'dropped', 'covered', 'retired')
            ),
            body_dropped_at REAL,
            door TEXT CHECK (door IS NULL OR substr(door, 1, 18) = 'cloudflare_access:' OR substr(door, 1, 7) = 'paired:' OR door = 'loopback'),
            original_text TEXT,
            reply_segments_json TEXT,
            author_kind TEXT CHECK (author_kind IS NULL OR author_kind IN ('dan_app', 'app_notice', 'agent', 'job', 'author_not_recorded')),
            ref TEXT
        )""",
        index_sql=(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_key ON messages(key)",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_passing_passed_to ON messages(passed_to) WHERE state = 'passing'",
            "CREATE INDEX IF NOT EXISTS idx_messages_supersedes ON messages(supersedes)",
            "CREATE INDEX IF NOT EXISTS idx_messages_state ON messages(state)",
            "CREATE INDEX IF NOT EXISTS idx_messages_carry_of ON messages(carry_of)",
            "CREATE INDEX IF NOT EXISTS idx_messages_passed_to_state ON messages(passed_to, state)",
            "CREATE INDEX IF NOT EXISTS idx_messages_owes_work ON messages(passed_to, passed_seq) WHERE state = 'passed' AND (sender IS NULL OR sender != 'job:oc-base-warm')",
            'CREATE INDEX IF NOT EXISTS idx_messages_to_state_id ON messages("to", state, id)',
            "CREATE INDEX IF NOT EXISTS idx_messages_drop_body ON messages(id) WHERE body IS NOT NULL AND state IN ('passed', 'returned')",
            'CREATE INDEX IF NOT EXISTS idx_messages_to_wake_id ON messages("to", wake, id) WHERE wake IS NOT NULL',
            "CREATE INDEX IF NOT EXISTS idx_messages_ref ON messages(ref) WHERE ref IS NOT NULL",
            "CREATE INDEX IF NOT EXISTS idx_messages_sender_id ON messages(sender, id)",
        ),
    ),
)

# Consecutive steps preserve the locked SQL / rebuild / SQL order. Store.schema
# owns one transaction for all pending steps, including its foreign-key policy.
STATE_SCHEMA += (
    (
        "ALTER TABLE sessions ADD COLUMN live_state TEXT "
        "CHECK (live_state IS NULL OR live_state IN ('running', 'stopped'))",
        "ALTER TABLE sessions ADD COLUMN last_activity_at REAL",
        "ALTER TABLE sessions ADD COLUMN stop_act_generation INTEGER",
    ),
    replace(
        STATE_SCHEMA[12],
        create_sql=STATE_SCHEMA[12].create_sql.replace(
            "'sealed', 'session_closed', 'superseded'",
            "'sealed', 'session_closed', 'session_deleted', 'superseded'",
        ).replace("'gone', 'closed', 'returned', 'time'", "'gone', 'closed', 'deleted', 'returned', 'time'"),
    ),
    (
        "UPDATE sessions SET live_state = CASE "
        "WHEN close_requested_at IS NOT NULL OR parked_reason IS NOT NULL THEN 'stopped' ELSE 'running' END",
        "UPDATE sessions SET stop_act_generation = CASE WHEN engine IN ('claude', 'antigravity') THEN "
        "CASE WHEN parked_reason IS NOT NULL THEN parked_generation "
        "WHEN close_requested_at IS NOT NULL THEN generation ELSE NULL END ELSE NULL END",
        "UPDATE sessions SET last_activity_at = NULLIF(MAX("
        "COALESCE(idle_at, -1), COALESCE(context_at, -1), COALESCE(stopped_at, -1), "
        "COALESCE(parked_at, -1), COALESCE(close_requested_at, -1), COALESCE(started_at, -1)), -1)",
        "UPDATE sessions SET parked_reason = NULL, parked_generation = NULL, parked_at = NULL, "
        "idle_at = NULL, close_requested_at = NULL, close_requested_by = NULL",
        "DROP INDEX idx_sessions_open_label",
        "CREATE UNIQUE INDEX idx_sessions_open_label ON sessions(label) "
        "WHERE live_state = 'running' AND label IS NOT NULL",
        "DROP INDEX idx_sessions_open_engine_role",
        "CREATE INDEX idx_sessions_open_engine_role ON sessions(engine, role) WHERE live_state = 'running'",
        "DROP INDEX idx_sessions_open_parent_role",
        "CREATE INDEX idx_sessions_open_parent_role ON sessions(parent, role) WHERE live_state = 'running'",
        "DROP INDEX sessions_open_login_idx",
        "CREATE INDEX sessions_open_login_idx ON sessions(login) WHERE live_state = 'running' AND login IS NOT NULL",
        "DROP INDEX sessions_open_pool_idx",
        "CREATE INDEX sessions_open_pool_idx ON sessions(engine, pool) "
        "WHERE live_state = 'running' AND pool IS NOT NULL",
        "DROP INDEX idx_sessions_open_started_at",
        "CREATE INDEX idx_sessions_open_started_at ON sessions(started_at) WHERE live_state = 'running'",
        "DROP INDEX idx_sessions_daily_counted",
        "CREATE INDEX idx_sessions_daily_counted ON sessions(started_by_job, id) "
        "WHERE started_by_job = 'job:oc-engine-daily' AND (live_state = 'running' "
        "OR (engine IN ('claude', 'antigravity') "
        "AND (drained_generation IS NULL OR generation IS NULL OR drained_generation < generation)))",
        "DROP INDEX idx_sessions_close_requested_at",
        "DROP INDEX idx_sessions_program_close_requested",
        "CREATE INDEX idx_sessions_stopped_activity ON sessions(last_activity_at, id) WHERE live_state = 'stopped'",
        "CREATE INDEX idx_sessions_stopped_undrained ON sessions(engine, id) "
        "WHERE live_state = 'stopped' AND engine IN ('claude', 'antigravity') "
        "AND stop_act_generation IS generation AND (drained_generation IS NULL OR drained_generation < generation)",
        "CREATE INDEX idx_sessions_program_live_state ON sessions(program, live_state) WHERE program IS NOT NULL",
    ),
)

STATE_SCHEMA += (
    (
        "ALTER TABLE sessions ADD COLUMN explicit_closed INTEGER "
        "CHECK (explicit_closed IS NULL OR "
        "(typeof(explicit_closed) = 'integer' AND explicit_closed = 1))",
    ),
)


STATE_SCHEMA += (
    (
        """CREATE TABLE session_stop_receipts (
            stop_id TEXT PRIMARY KEY NOT NULL,
            session_id TEXT NOT NULL,
            engine TEXT NOT NULL CHECK (engine IN ('claude', 'opencode', 'antigravity')),
            generation INTEGER CHECK (generation IS NULL OR
                (typeof(generation) = 'integer' AND generation >= 1)),
            target_witness_json TEXT,
            intent_kind TEXT NOT NULL CHECK (intent_kind IN ('core_act', 'native_act')),
            actor TEXT NOT NULL,
            entry_point TEXT NOT NULL,
            door TEXT,
            recorded_at REAL NOT NULL,
            source_commit TEXT,
            requester_json TEXT,
            finish_mode TEXT NOT NULL CHECK (finish_mode IN ('immediate', 'after_turn')),
            boundary_json TEXT,
            completion_json TEXT,
            actuation_json TEXT,
            result_json TEXT,
            CHECK (engine != 'opencode' OR generation IS NULL)
        )""",
        "CREATE INDEX idx_session_stop_receipts_history "
        "ON session_stop_receipts(session_id, recorded_at, stop_id)",
        "CREATE INDEX idx_session_stop_receipts_pending "
        "ON session_stop_receipts(session_id, generation, stop_id) "
        "WHERE engine IN ('claude', 'antigravity') "
        "AND finish_mode = 'after_turn' AND result_json IS NULL",
    ),
)


STATE_SCHEMA += (
    (
        "UPDATE sessions SET stop_act_generation = 0 "
        "WHERE engine = 'opencode' AND live_state = 'stopped' AND stop_act_generation IS NULL",
    ),
)


STATE_SCHEMA += (
    (
        "ALTER TABLE programs ADD COLUMN folder_name TEXT "
        "CHECK ("
        "folder_name IS NULL OR ("
        "length(folder_name) >= 5 "
        "AND folder_name = trim(folder_name) "
        "AND instr(folder_name, '/') = 0 "
        "AND instr(folder_name, '\\') = 0 "
        "AND instr(folder_name, '..') = 0 "
        "AND instr(folder_name, ' ') = 0"
        "))",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_programs_folder_name "
        "ON programs(folder_name) WHERE folder_name IS NOT NULL",
    ),
)


MIN_WRITER_VERSION = len(STATE_SCHEMA)
MIN_READER_VERSION = 19


# @beacon[
#   id=engine.state.schema@ensure,
#   slice_labels=opc-data-map,opc-stores,
#   kind=ast,
#   comment=Apply preserved steps 1-19 and additive step 20 (programs.folder_name + idx_programs_folder_name) with writer/reader floors 20/19; source publication is not schema or resident activation.,
# ]
def ensure(store: Store) -> int:
    """Install steps through step 20 (programs.folder_name) with writer/reader floors 20/19."""
    return store.schema(
        SCHEMA_NAME,
        STATE_SCHEMA,
        min_writer_version=MIN_WRITER_VERSION,
        min_reader_version=MIN_READER_VERSION,
    )
