"""The marks owner's tables: bounded JSON is encoded whole, never queried inside SQL."""

SCHEMA_NAME = "mark"

SCHEMA = ((
    """CREATE TABLE IF NOT EXISTS mark_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS mark_marks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject TEXT NOT NULL CHECK(length(subject) > 0),
        kind TEXT NOT NULL CHECK(kind IN ('star','keep','showcase','bookmark','tag','read','name','model')),
        value TEXT NOT NULL DEFAULT '',
        meta_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(meta_json)),
        set_at REAL NOT NULL,
        cleared_at REAL,
        version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1)
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS mark_marks_single
        ON mark_marks(subject, kind) WHERE kind != 'tag'""",
    """CREATE UNIQUE INDEX IF NOT EXISTS mark_marks_tag
        ON mark_marks(subject, kind, value) WHERE kind = 'tag'""",
    """CREATE INDEX IF NOT EXISTS mark_marks_kind_active
        ON mark_marks(kind, cleared_at, subject)""",
    """CREATE INDEX IF NOT EXISTS mark_marks_subject
        ON mark_marks(subject, kind)""",
    """CREATE TABLE IF NOT EXISTS mark_tag_defs (
        tag_id TEXT PRIMARY KEY CHECK(length(tag_id) BETWEEN 4 AND 24 AND tag_id NOT GLOB '*[^a-z0-9]*'),
        name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 40),
        color TEXT NOT NULL CHECK(color IN ('gray','blue','green','amber','red','purple','teal','pink','orange','cyan')),
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        cleared_at REAL,
        version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1)
    )""",
    """CREATE TABLE IF NOT EXISTS mark_notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject TEXT NOT NULL CHECK(length(subject) > 0),
        subject_kind TEXT NOT NULL CHECK(subject_kind IN ('turn','session','view_saved','view_recent','program')),
        subject_id TEXT NOT NULL CHECK(length(subject_id) > 0),
        text TEXT NOT NULL DEFAULT '',
        captured TEXT,
        captured_sha256 TEXT,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        noted_at REAL,
        state TEXT NOT NULL DEFAULT 'live' CHECK(state IN ('live','deleted')),
        version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
        UNIQUE(subject_kind, subject_id)
    )""",
    """CREATE INDEX IF NOT EXISTS mark_notes_subject ON mark_notes(subject, state)""",
    """CREATE INDEX IF NOT EXISTS mark_notes_kind_state ON mark_notes(subject_kind, state, updated_at DESC)""",
    """CREATE TABLE IF NOT EXISTS mark_note_parts (
        note_id INTEGER NOT NULL REFERENCES mark_notes(id) ON DELETE CASCADE,
        seq INTEGER NOT NULL CHECK(seq >= 0),
        kind TEXT NOT NULL CHECK(kind IN ('dan','summary','overview')),
        authorship_source TEXT NOT NULL CHECK(authorship_source IN ('human_typed','writer_structured','model_verified')),
        text TEXT NOT NULL,
        source_refs_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(source_refs_json)),
        PRIMARY KEY(note_id, seq)
    )""",
    """CREATE TABLE IF NOT EXISTS mark_views (
        view_id TEXT PRIMARY KEY CHECK(view_id GLOB 'vw_[0-9a-f]*' AND length(view_id) BETWEEN 11 AND 40),
        root_kind TEXT NOT NULL CHECK(root_kind IN ('node','subtree','dock','group','parcel','estate')),
        root_ref TEXT NOT NULL CHECK(length(root_ref) > 0),
        render_spec_json TEXT NOT NULL CHECK(json_valid(render_spec_json)),
        root_title TEXT,
        root_description TEXT,
        saved INTEGER NOT NULL DEFAULT 0 CHECK(saved IN (0, 1)),
        saved_at REAL,
        saved_device TEXT CHECK(saved_device IS NULL OR saved_device IN ('phone','desktop','page','framed')),
        last_opened_at REAL,
        last_device TEXT CHECK(last_device IS NULL OR last_device IN ('phone','desktop','page','framed')),
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        cleared_at REAL,
        version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
        UNIQUE(root_kind, root_ref)
    )""",
    """CREATE INDEX IF NOT EXISTS mark_views_saved ON mark_views(saved, cleared_at, saved_at DESC)""",
    """CREATE INDEX IF NOT EXISTS mark_views_recent ON mark_views(cleared_at, last_opened_at DESC)
        WHERE last_opened_at IS NOT NULL""",
    """CREATE TABLE IF NOT EXISTS mark_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        entity_kind TEXT NOT NULL CHECK(entity_kind IN ('mark','tag_def','note','view')),
        entity_id TEXT NOT NULL CHECK(length(entity_id) > 0),
        action TEXT NOT NULL CHECK(action IN ('set','clear','put','delete','save','forget','merge','displaced','retry','import')),
        version INTEGER NOT NULL CHECK(version >= 0),
        operation_id TEXT,
        payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
        recorded_at REAL NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS mark_history_entity ON mark_history(entity_kind, entity_id, id DESC)""",
    """CREATE INDEX IF NOT EXISTS mark_history_op ON mark_history(entity_kind, entity_id, operation_id)
        WHERE operation_id IS NOT NULL""",
), (
    "ALTER TABLE mark_notes ADD COLUMN capture_meta_json TEXT NULL "
    "CHECK(capture_meta_json IS NULL OR json_valid(capture_meta_json))",
))


def ensure(store):
    """Explicit writer initialization only; readers check sqlite_master instead."""
    store.schema(SCHEMA_NAME, SCHEMA)
