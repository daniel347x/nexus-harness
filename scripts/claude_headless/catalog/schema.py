"""The Catalog's derived tables (contract rev 1 [ap:HHYXMF] §1, §2): ``cards`` and ``catalog_meta``, droppable.

Additive only: no existing table gains, loses or changes a column, index or trigger, and no trigger is created, so
yesterday's host opens this store and never sees these tables. The index list is exactly §2's, plus ``fault`` (rev 1
addition, [ap:BQKQDF] item 51); a new index is a contract revision. No reader outside this package reads ``cards``.
"""
import uuid

COLUMNS = ('sid', 'version', 'record_rowid', 'phase', 'busy', 'kept', 'settled', 'forget_pending', 'resident', 'fault',
           'role', 'program', 'socket', 'parent', 'launched_by', 'title', 'state', 'owner', 'generation', 'model',
           'window', 'created', 'recency', 'archived_at', 'settled_at', 'collecting', 'attention', 'quota_group',
           'quota_at', 'quota_seq', 'quota_ok', 'card')
"""Every card column, in table order (``card`` is the body, UTF-8 JSON)."""

TABLES = '''
CREATE TABLE IF NOT EXISTS catalog_meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS cards(
  sid TEXT PRIMARY KEY, version INTEGER NOT NULL, record_rowid INTEGER NOT NULL, phase TEXT NOT NULL,
  busy INTEGER NOT NULL, kept INTEGER NOT NULL, settled INTEGER NOT NULL, forget_pending INTEGER NOT NULL,
  resident INTEGER NOT NULL, fault INTEGER NOT NULL, role TEXT, program TEXT, socket TEXT, parent TEXT,
  launched_by TEXT, title TEXT, state TEXT, owner TEXT, generation INTEGER, model TEXT, window INTEGER, created REAL,
  recency REAL, archived_at REAL, settled_at REAL, collecting INTEGER NOT NULL, attention TEXT, quota_group TEXT,
  quota_at REAL, quota_seq INTEGER, quota_ok INTEGER, card TEXT NOT NULL);
'''

INDEXES = (
    ('cards_by_version', '(version)'),
    ('cards_live', "(sid) WHERE phase='live'"),
    ('cards_busy_socket', '(socket) WHERE busy=1'),
    ('cards_kept', '(sid) WHERE kept=1'),
    ('cards_by_role', '(role, sid)'),
    ('cards_by_program', '(program, sid)'),
    ('cards_by_socket', '(socket, sid)'),
    ('cards_by_parent', '(parent, sid)'),
    ('cards_by_launched_by', '(launched_by, sid)'),
    ('cards_by_title', '(title) WHERE title IS NOT NULL'),
    ('cards_by_recency', '(recency)'),
    ('cards_by_archived', '(archived_at) WHERE archived_at IS NOT NULL'),
    ('cards_by_quota', '(quota_group, quota_ok, quota_at, quota_seq) WHERE quota_at IS NOT NULL'),
    ('cards_by_model', '(model, recency) WHERE window IS NOT NULL'),
    ('cards_by_rowid', '(record_rowid)'),
    ('cards_unsettled', "(sid) WHERE settled=0 AND phase!='tombstone'"),
    ('cards_forget_pending', '(sid) WHERE forget_pending=1'),
    ('cards_ownership_unknown', "(sid) WHERE state='ownership_unknown'"),
    ('cards_fault', '(sid) WHERE fault=1'),
)
"""§2's indexes, exactly, and the ruled ``fault`` one."""


def exists(db):
    """Whether this store already carries the Catalog's tables (a read-only check)."""
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cards'").fetchone() is not None


# @beacon[
#   id=catalog-schema@ensure,
#   slice_labels=opc-host-store,
#   kind=ast,
#   comment=Create derived Catalog tables cards (32 columns, 19 indexes) and catalog_meta in host.sqlite3 when absent and mint a fresh catalog_meta.store token so followers resync in full.,
# ]
def ensure(db):
    """Create the Catalog's tables and indexes where absent, uncommitted (the caller commits); answer whether ``cards``
    was created now. A Catalog created now gets a new ``store`` token: callers holding another resync in full."""
    created = not exists(db)
    db.executescript('BEGIN;' + TABLES + ''.join(f'CREATE INDEX IF NOT EXISTS {name} ON cards{shape};\n'
                                                 for name, shape in INDEXES) + 'COMMIT;')
    if created or meta_get(db, 'store') is None:
        new_store(db)
    return created


def new_store(db):
    """A new opaque store token (a dropped or rebuilt Catalog): every answer carries it, so a follower resyncs."""
    token = uuid.uuid4().hex
    meta_set(db, 'store', token)
    return token


def meta_get(db, key, default=None):
    row = db.execute('SELECT value FROM catalog_meta WHERE key=?', (key,)).fetchone()
    return row[0] if row is not None else default


def meta_set(db, key, value):
    db.execute('INSERT OR REPLACE INTO catalog_meta VALUES (?,?)', (key, None if value is None else str(value)))
