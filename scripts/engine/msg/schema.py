"""The mailbox's tables (W2-A §6.3 item 2, W2-B §4.1): five tables, their partial indexes, and three additive steps
carrying the custody-version column and the Mail authority's cutover counter.

Every hot predicate is a column or a partial index here; no SQL JSON extraction is used anywhere in the mailbox.
``Mail.ensure(store)`` applies these additive steps as module ``"msg"``; a store that already holds them is left as
it is, and a store that holds only earlier steps gains the later ones without losing a row. Both v2 lineages upgrade
cleanly: a ``27e744d4`` store applied the ``msg_counters`` step in step 2's slot and is left without
``msg_attempts.message_version``, so ``Mail.ensure`` runs ``MESSAGE_VERSION_ALTER_SQL`` only when its own guarded
``PRAGMA table_info`` proves the column absent — no ``duplicate column name`` on a ``1e3890ce`` store, no overwritten
counter on either.
"""
from __future__ import annotations

# The mailbox authority's cutover metadata (W2-C): these keys may already exist before the flip, and Mail.ensure must
# never overwrite them once W2-C has written them.
CUTOVER_COUNTER_KEYS: frozenset[str] = frozenset({"cutover_state", "cutover_phase", "cutover_run_id",
                                                  "cutover_flipped_at", "cutover_census_sha256"})

# The one additive column a v2 lineage may still be missing (W2-A Chain 1, WO-5): the schema step and Mail.ensure's
# guarded heal execute exactly these bytes, so the two can never drift.
MESSAGE_VERSION_ALTER_SQL = "ALTER TABLE msg_attempts ADD COLUMN message_version INTEGER;"

MSG_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        # 1 · the message envelope, its state machine and every delivery outcome's columns
        """CREATE TABLE IF NOT EXISTS msg_messages(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK(kind IN ('steer','ask','answer','ruling','notice','wake','note','relay','batch','reminder','offer')),
    sender TEXT NOT NULL,
    sender_session TEXT,
    stamp TEXT,
    authority TEXT NOT NULL CHECK(authority IN ('dan','manager','desk','conductor','worker','system')),
    sender_actor TEXT NOT NULL,
    sender_class TEXT NOT NULL,
    author_kind TEXT NOT NULL,
    policy_kinds TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(policy_kinds)),
    delegation_ap TEXT CHECK(delegation_ap IS NULL OR delegation_ap LIKE '[ap:%]'),
    resume_grant TEXT NOT NULL DEFAULT 'none' CHECK(resume_grant IN ('none','dan_follow_up')),
    follow_up_ap TEXT CHECK(follow_up_ap IS NULL OR follow_up_ap LIKE '[ap:%]'),
    disposition TEXT CHECK(disposition IS NULL OR disposition IN ('take','decline')),
    recipient TEXT NOT NULL,
    program TEXT CHECK(program IS NULL OR program LIKE '[ap:%]'),
    "when" TEXT NOT NULL CHECK("when" IN ('now','idle','with_next')),
    not_before REAL,
    body TEXT,
    body_sha TEXT NOT NULL,
    reply_to INTEGER REFERENCES msg_messages(id),
    repeats INTEGER REFERENCES msg_messages(id),
    about TEXT,
    about_rev INTEGER,
    wake_landed INTEGER NOT NULL DEFAULT 0 CHECK(wake_landed IN (0,1)),
    no_redirect INTEGER NOT NULL DEFAULT 0 CHECK(no_redirect IN (0,1)),
    intended_session TEXT,
    intended_leg TEXT,
    state TEXT NOT NULL CHECK(state IN ('pending','delivering','uncertain','held','delivered','withdrawn','returned')),
    version INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    due_at REAL NOT NULL,
    delivered_at REAL,
    settled_at REAL,
    delivered_to TEXT,
    delivered_scope TEXT,
    delivered_tenure INTEGER,
    native_message_id TEXT,
    consumed_state TEXT CHECK(consumed_state IS NULL OR consumed_state IN ('consumed','not_consumed','unknown')),
    consumed_at REAL,
    answered_by INTEGER REFERENCES msg_messages(id),
    answered_at REAL,
    waiting_for TEXT CHECK(waiting_for IS NULL OR waiting_for IN ('busy','no_live_holder','unknown_coverage','not_before','resume_failed','invalid','fenced')),
    why TEXT,
    legacy INTEGER NOT NULL DEFAULT 0 CHECK(legacy IN (0,1)),
    delivered_via INTEGER REFERENCES msg_messages(id),
    CHECK(resume_grant = 'none' OR (authority = 'dan' AND follow_up_ap LIKE '[ap:%]')),
    CHECK(NOT (kind IN ('ruling','answer','notice') AND wake_landed != 0))
);""",
        """CREATE INDEX IF NOT EXISTS msg_messages_due ON msg_messages(state, "when", due_at, id) WHERE state IN ('pending','delivering','uncertain','held');""",
        """CREATE INDEX IF NOT EXISTS msg_messages_program ON msg_messages(program, state, id);""",
        """CREATE INDEX IF NOT EXISTS msg_messages_recipient ON msg_messages(recipient, state, "when", id);""",
        """CREATE INDEX IF NOT EXISTS msg_messages_movable_unconsumed ON msg_messages(id, recipient, delivered_tenure)
    WHERE state = 'delivered' AND (consumed_state IS NULL OR consumed_state != 'consumed')
      AND (recipient LIKE 'program:%' OR recipient LIKE 'role:%' OR recipient = 'manager')
      AND (about IS NULL OR about NOT LIKE 'handover:M-%');""",
        """CREATE INDEX IF NOT EXISTS msg_messages_open_asks ON msg_messages(id, program)
    WHERE kind = 'ask' AND state = 'delivered' AND answered_by IS NULL;""",
        """CREATE INDEX IF NOT EXISTS msg_messages_settled_at ON msg_messages(settled_at, id) WHERE settled_at IS NOT NULL;""",
        # 2 · the delivery records that hold steer/QA anchors
        """CREATE TABLE IF NOT EXISTS msg_records(
    message_id INTEGER NOT NULL REFERENCES msg_messages(id),
    role TEXT NOT NULL CHECK(role IN ('steer_record','qa','qa_pointer','asker_pointer')),
    parent_uuid TEXT NOT NULL,
    node_uuid TEXT NOT NULL,
    node_ap TEXT CHECK(node_ap IS NULL OR node_ap LIKE '[ap:%]'),
    created_at REAL NOT NULL,
    updated_at REAL,
    frozen_at REAL,
    PRIMARY KEY(message_id, role, parent_uuid)
);""",
        """CREATE INDEX IF NOT EXISTS msg_records_node_ap ON msg_records(node_ap) WHERE node_ap IS NOT NULL;""",
        # 3 · the attempted native deliveries: one custodian per session, witness and receipt retained
        """CREATE TABLE IF NOT EXISTS msg_attempts(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message INTEGER NOT NULL REFERENCES msg_messages(id),
    n INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('sending','admitted','refused','uncertain','abandoned','resolved')),
    requested_by TEXT NOT NULL,
    worker_boot_id TEXT NOT NULL,
    worker_pid INTEGER NOT NULL,
    worker_start_ticks INTEGER NOT NULL,
    worker_unit TEXT NOT NULL,
    taken_at REAL NOT NULL,
    session TEXT NOT NULL,
    target_leg TEXT,
    tenure INTEGER,
    adapter TEXT NOT NULL CHECK(adapter IN ('claude','opencode','antigravity','inbox')),
    resumed INTEGER NOT NULL DEFAULT 0 CHECK(resumed IN (0,1)),
    native_message_id TEXT NOT NULL,
    body_sha TEXT NOT NULL,
    composed_body TEXT,
    carried_note_ids TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(carried_note_ids)),
    write_started_at REAL,
    next_look_at REAL,
    admitted_at REAL,
    consumed_at REAL,
    unknown_since REAL,
    refusal TEXT,
    evidence TEXT,
    resolved_as TEXT,
    resolved_by TEXT,
    resolved_why TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(message, n)
);""",
        """CREATE UNIQUE INDEX IF NOT EXISTS msg_attempts_one_sending_per_session
    ON msg_attempts(session) WHERE state = 'sending';""",
        """CREATE INDEX IF NOT EXISTS msg_attempts_next_look
    ON msg_attempts(adapter, next_look_at, id) WHERE next_look_at IS NOT NULL;""",
        """CREATE INDEX IF NOT EXISTS msg_attempts_sending
    ON msg_attempts(state, taken_at, id) WHERE state = 'sending';""",
        # 4 · one open handover review per delivered message that may need a successor's attention
        """CREATE TABLE IF NOT EXISTS msg_handover_obligations(
    message INTEGER PRIMARY KEY REFERENCES msg_messages(id),
    scope TEXT NOT NULL,
    owner_scope TEXT,
    owner_tenure INTEGER,
    owner_session TEXT,
    notice INTEGER REFERENCES msg_messages(id),
    state TEXT NOT NULL CHECK(state IN ('open','resolved')),
    opened_at REAL NOT NULL,
    resolved_at REAL,
    resolved_by TEXT,
    resolution TEXT CHECK(resolution IS NULL OR resolution IN ('consumed','carried','handled','moot')),
    evidence TEXT,
    version INTEGER NOT NULL DEFAULT 1
);""",
        """CREATE INDEX IF NOT EXISTS msg_handover_open_scope ON msg_handover_obligations(scope, message) WHERE state = 'open';""",
        """CREATE INDEX IF NOT EXISTS msg_handover_open_owner ON msg_handover_obligations(owner_scope, owner_session, message) WHERE state = 'open';""",
    ),
    (
        # 5 · the exact msg_messages.version a worker took into custody, so the accepted write mark can refuse a row
        # that was touched (answered, withdrawn, resolved) between custody and its native input. Nullable: an attempt
        # recorded before this step carries NULL and is verified on its state and answer flag alone. One string, shared
        # with Mail.ensure's guarded heal, so the step and the heal can never disagree.
        MESSAGE_VERSION_ALTER_SQL,
    ),
    (
        # 6 · the Mail authority's cutover counter (W2-B §4.1): seeded pre-cutover; only W2-C flips it live
        """CREATE TABLE IF NOT EXISTS msg_counters(
    key TEXT PRIMARY KEY,
    value INTEGER NOT NULL,
    text_value TEXT,
    updated_at REAL NOT NULL
);""",
        """INSERT OR IGNORE INTO msg_counters(key, value, text_value, updated_at)
VALUES ('cutover_state', 0, 'pre_cutover', 0.0);""",
    ),
)
