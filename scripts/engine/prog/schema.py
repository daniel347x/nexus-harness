"""The program records' one schema (W4-B §2.1): ``prog_meta`` and ``prog_records`` in ``engine.sqlite3``.

``prog_records`` holds the six lean kinds — ``wait``, ``milestone``, ``stop``, ``resume``, ``seal`` and
``seal_request`` — one primary key ``(program, kind, id)``, a compare-and-set ``version`` and a JSON ``body`` that
only ever carries the record's own payload. Every field the store queries is promoted to a typed column, so the
schema carries zero JSON-payload extraction predicates and zero expression indexes (W4-B A9).

``prog_meta`` holds the two keys W4-B owns: ``records_migrated_at`` (the fail-closed cutover gate every reader and
writer checks before touching ``prog_records``) and ``seal_queue_meta`` (the Seal Queue's global pause and counters).
"""
from __future__ import annotations

SCHEMA_NAME = "prog.records"

# The six lean kinds W4-B owns; W4-C (`prog.boom`) and W4-D (`prog.bookkeeping`) add their own sub-schemas, never a
# placeholder kind here.
RECORD_KINDS: tuple[str, ...] = ("wait", "milestone", "stop", "resume", "seal", "seal_request")
WAIT_SUBKINDS: tuple[str, ...] = ("decision", "scheduled_event")
SEAL_STATES: tuple[str, ...] = ("sealed", "reopened")
SEAL_OUTCOMES: tuple[str, ...] = ("completed", "stopped")
SEAL_REQUEST_STATES: tuple[str, ...] = ("queued", "running", "done", "refused", "cancelled", "uncertain")
SEAL_REQUEST_ACTIONS: tuple[str, ...] = ("seal", "reopen", "release", "release_revoke", "pause", "unpause")

# Version 1. Its DDL is the locked W4-B §2.1 text: the program handle's shape is enforced by CHECK (a bracketed
# [ap:ALNUM] core, nothing else), the kind's by CHECK (the six lean kinds only), the body's by json_valid, and the
# version's by CHECK(version >= 1). The four indexes are the only read paths the store plans for.
PROG_SCHEMA: tuple = (
    (
        "CREATE TABLE IF NOT EXISTS prog_meta ("
        "key TEXT PRIMARY KEY CHECK(length(trim(key)) > 0), "
        "value TEXT NOT NULL, "
        "updated_at REAL NOT NULL)",

        "CREATE TABLE IF NOT EXISTS prog_records ("
        "program TEXT NOT NULL CHECK("
        "substr(program, 1, 4) = '[ap:' "
        "AND substr(program, -1, 1) = ']' "
        "AND length(program) >= 6 "
        "AND substr(program, 5, length(program) - 5) NOT GLOB '*[^A-Za-z0-9]*'), "
        "kind TEXT NOT NULL CHECK("
        "kind IN ('wait', 'milestone', 'stop', 'resume', 'seal', 'seal_request')), "
        "id TEXT NOT NULL CHECK(length(trim(id)) > 0), "
        "subkind TEXT NULL, "
        "opened_at REAL NOT NULL, "
        "ended_at REAL NULL, "
        "ending TEXT NULL, "
        "due_at REAL NULL, "
        "body TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(body)), "
        "updated_at REAL NOT NULL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "PRIMARY KEY (program, kind, id))",

        "CREATE INDEX IF NOT EXISTS prog_records_kind_ending "
        "ON prog_records(kind, ending, program)",

        "CREATE INDEX IF NOT EXISTS prog_records_open_waits "
        "ON prog_records(program, subkind, due_at) "
        "WHERE kind = 'wait' AND ended_at IS NULL",

        "CREATE INDEX IF NOT EXISTS prog_records_queue_due "
        "ON prog_records(due_at, opened_at) "
        "WHERE kind = 'seal_request' AND ending IN ('queued', 'running')",

        "CREATE INDEX IF NOT EXISTS prog_records_updated "
        "ON prog_records(kind, updated_at)",
    ),
)
