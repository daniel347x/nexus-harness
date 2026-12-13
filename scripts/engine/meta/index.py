"""Meta's index (spec [ap:VXED27] §6): its own ``meta_*`` tables in the one store, derived from the feeds and the
records, droppable (``drop``; the next pass rebuilds), additive steps only. Nobody reads them but Meta (guard §9): the
five questions are the only way in. Only the step creates them (``ensure``); every read works on a store without
them (an empty index), so a read-only view of a store the keeper's Meta step never ran on is never written.
"""
from __future__ import annotations

import json
import sqlite3
import time
import base64
import heapq
from itertools import islice, product
from typing import Any, Collection, Mapping, Sequence

from ..store import (RETENTION_DELETE_LIMIT, RETENTION_EXAMINE_LIMIT, RetentionStep, StoreError,
                     step_retention_delete)

SCHEMA_NAME = "meta.index"
# Step 11's meta_legs shape: the 21 indexed columns in their existing order (Step 1 plus Steps 2-4) and then the eight
# landing-projection columns. ``status`` is the ONE landing-status column and carries the closed vocabulary (a legacy
# free-form value moves to landing_heading_text during the rebuild); the eight projections are NULL until a durable
# meta_leg_landings row grades the leg, so a leg indexed from a listing has no invented landing truth.
# The post-cutover freeze (L7WER9 rev 6 §6.2): once prog_meta records the cutover, no writer may touch the eight
# deprecated W1-F3 cache columns, so a late old-snapshot oc_policy is aborted at the SQLite boundary (sqlite3.
# IntegrityError) while its accepted Workflowy edit is preserved for --verify. put_program never writes those columns.
# They are installed by ensure() rather than inside Step 11 because their WHEN clause reads prog_meta: SQLite compiles a
# trigger body when it fires, so on a store without the program schema (a bare Meta fixture) such a trigger would make
# every meta_programs write fail. ensure() installs them the moment the gate's table exists and re-checks each call, and
# the cutover's own apply() applies the program schema before it applies this one, so no gated store is ever unfenced.
_FREEZE_TRIGGERS = (
    ("meta_programs_freeze_legacy_policy_upd",
     "CREATE TRIGGER IF NOT EXISTS meta_programs_freeze_legacy_policy_upd "
     "BEFORE UPDATE OF stage_config_handle, policy_source, policy_json, policy_revision, policy_as_of "
     "ON meta_programs "
     "WHEN EXISTS (SELECT 1 FROM prog_meta WHERE key = 'engine_typed_migrated_at') "
     "BEGIN SELECT RAISE(ABORT, 'meta_programs legacy policy columns are frozen after engine_typed cutover'); END"),
    ("meta_programs_freeze_legacy_policy_ins",
     "CREATE TRIGGER IF NOT EXISTS meta_programs_freeze_legacy_policy_ins "
     "BEFORE INSERT ON meta_programs "
     "WHEN (NEW.stage_config_handle IS NOT NULL OR NEW.policy_source IS NOT NULL "
     "OR NEW.policy_json IS NOT NULL OR NEW.policy_revision IS NOT NULL OR NEW.policy_as_of IS NOT NULL) "
     "AND EXISTS (SELECT 1 FROM prog_meta WHERE key = 'engine_typed_migrated_at') "
     "BEGIN SELECT RAISE(ABORT, 'meta_programs legacy policy columns are frozen after engine_typed cutover'); END"),
)
_META_LEGS_V11_SQL = (
    "CREATE TABLE {name}(socket TEXT PRIMARY KEY, program TEXT, line TEXT, leg INTEGER, title TEXT, "
    "status TEXT NULL CHECK(status IS NULL OR status IN "
    "('dispatched','running','partial','done','continues','abandoned')), "
    "heading TEXT, result TEXT, dispatched_at REAL, started_at REAL, landed_at REAL, worker TEXT, read_at REAL, "
    "node TEXT, marker TEXT, human TEXT, noted REAL, execution_id TEXT, message_uuid TEXT, attributed TEXT, "
    "note_revision TEXT, "
    "outcome TEXT NULL CHECK(outcome IS NULL OR outcome IN ('done','partial','continues','failed')), "
    "landing_source TEXT NULL CHECK(landing_source IS NULL OR landing_source IN "
    "('typed_api','socket_boundary','legacy_heading')), "
    "landing_seq INTEGER NULL CHECK(landing_seq IS NULL OR landing_seq >= 1), "
    "landing_heading_line INTEGER NULL, landing_heading_text TEXT NULL, human_ap TEXT NULL, "
    "result_execution_id TEXT NULL, result_input_uuid TEXT NULL)"
)
SCHEMA = (
    ("CREATE TABLE meta_cursors(feed TEXT PRIMARY KEY, cursor TEXT, store_identity TEXT, at REAL, state TEXT, "
     "since REAL, why TEXT)",
     "CREATE TABLE meta_sessions(id TEXT PRIMARY KEY, backend TEXT, program TEXT, socket TEXT, parent TEXT, "
     "conductor TEXT, launched_by TEXT, kind TEXT, role TEXT, place TEXT, line TEXT, leg INTEGER, title TEXT, "
     "created REAL, last_input TEXT, last_input_at REAL, recency REAL, phase TEXT, phase_at REAL, archived INTEGER, "
     "busy INTEGER, tracked INTEGER, problems TEXT, facts TEXT, updated_at REAL)",
     "CREATE INDEX meta_sessions_program ON meta_sessions(program)",
     "CREATE INDEX meta_sessions_socket ON meta_sessions(socket)",
     "CREATE TABLE meta_programs(handle TEXT PRIMARY KEY, core TEXT, root_id TEXT, name TEXT, kind TEXT, "
     "promoted TEXT, status TEXT, registry TEXT, conductor TEXT, conductor_n INTEGER, launched_by TEXT, "
     "read_at REAL, version INTEGER NOT NULL DEFAULT 0, updated_at REAL)",
     "CREATE TABLE meta_legs(socket TEXT PRIMARY KEY, program TEXT, line TEXT, leg INTEGER, title TEXT, status TEXT, "
     "heading TEXT, result TEXT, dispatched_at REAL, started_at REAL, landed_at REAL, worker TEXT, read_at REAL, "
     "node TEXT)",
     "CREATE INDEX meta_legs_program ON meta_legs(program)",
     "CREATE TABLE meta_tenures(program TEXT NOT NULL, number INTEGER NOT NULL, session TEXT, state TEXT, since REAL, "
     "until REAL, PRIMARY KEY (program, number))"),
    # 2 · S0 (R7 of [ap:2QSGA4]): the root's records a ring reads (quick_state, the 📇 card's Result part) and a socket's
    # landing marks (its newest marker line, its human pointer), filled where the step already re-reads a root or a socket
    ("ALTER TABLE meta_programs ADD COLUMN records TEXT",
     "ALTER TABLE meta_legs ADD COLUMN marker TEXT",
     "ALTER TABLE meta_legs ADD COLUMN human TEXT"),
    # 3 · W6 of [ap:RZ9HAO]: when the step took a leg's status from its socket's note. NULL means never: the status is
    # its title's (every row indexed before this step, node-less rows included, and every leg read from a listing).
    # The step reads the open ones a few a pass (Meta._rehydrate); until then an answer listing one says so
    ("ALTER TABLE meta_legs ADD COLUMN noted REAL",),
    # 4 · U05 ([ap:E7O4O0] §3.2): a leg's attributed landing, the episode (session and input) its newest Result or
    # PARTIAL belongs to (``attributed``: ``named``, by its own header; ``observed``, the socket's current episode when
    # Program Core first saw it) and the note revision it was read from; a session's current assignment input (the
    # newest input whose send stamp is a launch or a follow-up), the episode a socket's Result is owed for
    ("ALTER TABLE meta_legs ADD COLUMN execution_id TEXT",
     "ALTER TABLE meta_legs ADD COLUMN message_uuid TEXT",
     "ALTER TABLE meta_legs ADD COLUMN attributed TEXT",
     "ALTER TABLE meta_legs ADD COLUMN note_revision TEXT",
     "ALTER TABLE meta_sessions ADD COLUMN assignment TEXT",
     # §2.6: a session row is an OpenCode session's card; each write gives it a version from one store-wide sequence
     # (meta_cursors' VERSION row), and the index's identity (IDENTITY, new whenever the index is emptied and rebuilt)
     # tells a consumer holding a version to start again
     "ALTER TABLE meta_sessions ADD COLUMN version INTEGER",
     "CREATE INDEX meta_sessions_version ON meta_sessions(version)"),
    # 5 · P3 E3.2: expression index on age for bounded retention steps
    ("CREATE INDEX IF NOT EXISTS meta_sessions_age ON meta_sessions(COALESCE(recency, created, 0))",),
    # 6 · W1-A: durable lifecycle, separate from a turn's phase and reading.
    ("ALTER TABLE meta_sessions ADD COLUMN state TEXT",
     "ALTER TABLE meta_sessions ADD COLUMN lifetime_class TEXT",
     "ALTER TABLE meta_sessions ADD COLUMN state_at REAL",
     "ALTER TABLE meta_sessions ADD COLUMN state_source TEXT",
     "ALTER TABLE meta_sessions ADD COLUMN closed_at REAL",
     "ALTER TABLE meta_sessions ADD COLUMN ended_at REAL",
     "ALTER TABLE meta_sessions ADD COLUMN end_reason TEXT",
     "ALTER TABLE meta_sessions ADD COLUMN decider TEXT",
     "CREATE INDEX IF NOT EXISTS meta_sessions_state ON meta_sessions(state, backend)",
     "UPDATE meta_sessions SET socket = '[ap:' || UPPER(socket) || ']' "
     "WHERE socket IS NOT NULL AND socket != '' AND socket NOT LIKE '[ap:%]'"),
    # 7 · F2-B: the accepted assignment's clock; closes uses its own meta.closes namespace.
    ("ALTER TABLE meta_sessions ADD COLUMN assignment_at REAL",),
    # 8 · W1-F3: cached authoritative program policy (reuses meta_programs.kind; zero profile column).
    ("ALTER TABLE meta_programs ADD COLUMN stage_config_handle TEXT",
     "ALTER TABLE meta_programs ADD COLUMN policy_source TEXT",
     "ALTER TABLE meta_programs ADD COLUMN policy_json TEXT",
     "ALTER TABLE meta_programs ADD COLUMN policy_coverage TEXT",
     "ALTER TABLE meta_programs ADD COLUMN policy_revision TEXT",
     "ALTER TABLE meta_programs ADD COLUMN superseded_root_policy INTEGER NOT NULL DEFAULT 0",
     "ALTER TABLE meta_programs ADD COLUMN policy_as_of REAL",
     "ALTER TABLE meta_programs ADD COLUMN policy_last_error TEXT"),
    # 9 · W4-A: Meta keeps no tenure copy of its own; seats_tenures is the one tenure authority.
    ("DROP TABLE IF EXISTS meta_tenures",),
    # 10 · W4-E P1: the materialized per-program listing summaries (rebuildable; written by Meta.step alone) and the
    # four indexes Room.programs reads: keyset order, status and kind filters, and the dual-boundary due partial index
    ("CREATE TABLE IF NOT EXISTS meta_program_summaries ("
     "handle TEXT PRIMARY KEY CHECK("
     "substr(handle, 1, 4) = '[ap:' "
     "AND substr(handle, -1, 1) = ']' "
     "AND length(handle) >= 6 "
     "AND substr(handle, 5, length(handle) - 5) NOT GLOB '*[^A-Za-z0-9]*'), "
     "is_running INTEGER NOT NULL CHECK(is_running IN (0, 1)), "
     "status TEXT NOT NULL CHECK(length(trim(status)) > 0), "
     "kind TEXT NOT NULL CHECK(length(trim(kind)) > 0), "
     "name TEXT, "
     "paused INTEGER NOT NULL CHECK(paused IN (0, 1)), "
     "turn_live INTEGER CHECK(turn_live IS NULL OR turn_live IN (0, 1)), "
     "quiet_since REAL, "
     "active_sessions INTEGER NOT NULL DEFAULT 0 CHECK(active_sessions >= 0), "
     "open_legs INTEGER NOT NULL DEFAULT 0 CHECK(open_legs >= 0), "
     "holder_session TEXT, holder_number INTEGER, holder_status TEXT, "
     "summary_json TEXT NOT NULL CHECK(json_valid(summary_json)), "
     "summary_sha256 TEXT NOT NULL CHECK(length(summary_sha256) = 64), "
     "coverage_fingerprint TEXT NOT NULL CHECK(length(coverage_fingerprint) = 64), "
     "next_transition_at REAL, "
     "source_rev INTEGER NOT NULL DEFAULT 0, "
     "updated_at REAL NOT NULL)",
     "CREATE INDEX IF NOT EXISTS meta_program_summaries_order "
     "ON meta_program_summaries(is_running DESC, handle ASC)",
     "CREATE INDEX IF NOT EXISTS meta_program_summaries_status "
     "ON meta_program_summaries(status, is_running DESC, handle ASC)",
     "CREATE INDEX IF NOT EXISTS meta_program_summaries_kind "
     "ON meta_program_summaries(kind, is_running DESC, handle ASC)",
     "CREATE INDEX IF NOT EXISTS meta_program_summaries_transition "
     "ON meta_program_summaries(next_transition_at) WHERE next_transition_at IS NOT NULL"),
    # 11 · W6-Engine-Typed (L7WER9 rev 6 §6.2–§6.4): the typed projection layer. Step 10 is shipped (live stores sit at
    # version 10) and is never touched; everything new is appended here. meta_programs gains the eight durable-truth
    # columns and the post-cutover legacy-policy freeze triggers, meta_sessions the seven typed columns plus one-time
    # has_card1 backfill, meta_legs a copy-drop-copy rebuild that reuses ``status`` for the landing vocabulary, and
    # meta_cursors the typed bookmark columns beside ONE singleton ``meta_index_meta``. Durable meta_program_truth and
    # meta_leg_landings stay in meta.records, outside TABLES, so a rebuild never erases company truth or landings.
    (
        "ALTER TABLE meta_programs ADD COLUMN sensitivity_class TEXT NOT NULL DEFAULT 'standard' "
        "CHECK(sensitivity_class IN ('standard', 'company_restricted'))",
        "ALTER TABLE meta_programs ADD COLUMN job_ap TEXT NULL "
        "CHECK(job_ap IS NULL OR (substr(job_ap,1,4)='[ap:' AND substr(job_ap,-1,1)=']' AND length(job_ap)>=7))",
        "ALTER TABLE meta_programs ADD COLUMN card_node_uuid TEXT NULL",
        "ALTER TABLE meta_programs ADD COLUMN working_notes_uuid TEXT NULL",
        "ALTER TABLE meta_programs ADD COLUMN skyview_ap TEXT NULL "
        "CHECK(skyview_ap IS NULL OR (substr(skyview_ap,1,4)='[ap:' AND substr(skyview_ap,-1,1)=']' "
        "AND length(skyview_ap)>=7))",
        "ALTER TABLE meta_programs ADD COLUMN brief_ap TEXT NULL "
        "CHECK(brief_ap IS NULL OR (substr(brief_ap,1,4)='[ap:' AND substr(brief_ap,-1,1)=']' "
        "AND length(brief_ap)>=7))",
        "ALTER TABLE meta_programs ADD COLUMN project_map_ap TEXT NULL "
        "CHECK(project_map_ap IS NULL OR (substr(project_map_ap,1,4)='[ap:' AND substr(project_map_ap,-1,1)=']' "
        "AND length(project_map_ap)>=7))",
        "ALTER TABLE meta_programs ADD COLUMN source_commit TEXT NULL",
        "CREATE INDEX IF NOT EXISTS meta_programs_sensitivity ON meta_programs(sensitivity_class) "
        "WHERE sensitivity_class = 'company_restricted'",
        "ALTER TABLE meta_sessions ADD COLUMN has_card1 INTEGER NOT NULL DEFAULT 0 CHECK(has_card1 IN (0, 1))",
        "ALTER TABLE meta_sessions ADD COLUMN job_root_ap TEXT NULL "
        "CHECK(job_root_ap IS NULL OR (substr(job_root_ap,1,4)='[ap:' AND substr(job_root_ap,-1,1)=']' "
        "AND length(job_root_ap)>=7))",
        "ALTER TABLE meta_sessions ADD COLUMN worktree_path TEXT NULL",
        "ALTER TABLE meta_sessions ADD COLUMN repo_root TEXT NULL",
        "ALTER TABLE meta_sessions ADD COLUMN seat_role_id TEXT NULL",
        "ALTER TABLE meta_sessions ADD COLUMN record_dock_uuid TEXT NULL",
        "ALTER TABLE meta_sessions ADD COLUMN assignment_purpose TEXT NULL "
        "CHECK(assignment_purpose IS NULL OR assignment_purpose IN ("
        "'implementation','support','audit','spec','conductor','manager',"
        "'helper','research','prose','housekeeping','experiment','other'))",
        "CREATE INDEX IF NOT EXISTS meta_sessions_has_card1 ON meta_sessions(backend, has_card1) WHERE has_card1 = 0",
        "CREATE INDEX IF NOT EXISTS meta_sessions_purpose ON meta_sessions(program, assignment_purpose) "
        "WHERE program IS NOT NULL",
        # The ONE permitted json_extract in scripts/engine/: a one-time additive backfill of a typed column (A9).
        "UPDATE meta_sessions SET has_card1 = CASE "
        "WHEN facts IS NOT NULL AND json_valid(facts) AND json_extract(facts, '$.card1') IS NOT NULL THEN 1 ELSE 0 END",
        _META_LEGS_V11_SQL.format(name="meta_legs_v11"),
        "INSERT INTO meta_legs_v11(socket, program, line, leg, title, status, heading, result, dispatched_at, "
        "started_at, landed_at, worker, read_at, node, marker, human, noted, execution_id, message_uuid, attributed, "
        "note_revision, outcome, landing_source, landing_seq, landing_heading_line, landing_heading_text, human_ap, "
        "result_execution_id, result_input_uuid) "
        "SELECT socket, program, line, leg, title, "
        "CASE WHEN status IN ('dispatched','running','partial','done','continues','abandoned') THEN status ELSE NULL "
        "END, heading, result, dispatched_at, started_at, landed_at, worker, read_at, node, marker, human, noted, "
        "execution_id, message_uuid, attributed, note_revision, NULL, NULL, NULL, NULL, "
        "CASE WHEN status IS NOT NULL AND status NOT IN "
        "('dispatched','running','partial','done','continues','abandoned') THEN status ELSE NULL END, "
        "NULL, NULL, NULL FROM meta_legs",
        "DROP TABLE meta_legs",
        _META_LEGS_V11_SQL.format(name="meta_legs"),
        "INSERT INTO meta_legs SELECT * FROM meta_legs_v11",
        "DROP TABLE meta_legs_v11",
        "CREATE INDEX IF NOT EXISTS meta_legs_program ON meta_legs(program)",
        "ALTER TABLE meta_cursors ADD COLUMN cursor_kind TEXT NOT NULL DEFAULT 'epoch' "
        "CHECK(cursor_kind IN ('int','float','path','token','json','epoch'))",
        "ALTER TABLE meta_cursors ADD COLUMN cursor_int INTEGER NULL",
        "ALTER TABLE meta_cursors ADD COLUMN cursor_path TEXT NULL",
        "ALTER TABLE meta_cursors ADD COLUMN cursor_offset INTEGER NULL",
        "CREATE TABLE IF NOT EXISTS meta_index_meta ("
        "id INTEGER PRIMARY KEY CHECK(id = 1), "
        "index_identity TEXT NOT NULL, "
        "schema_rev INTEGER NOT NULL DEFAULT 11, "
        "sessions_version INTEGER NOT NULL DEFAULT 0, "
        "listing_programs_rev INTEGER NOT NULL DEFAULT 0, "
        "listing_sessions_rev INTEGER NOT NULL DEFAULT 0, "
        "summaries_event_id INTEGER NOT NULL DEFAULT 0, "
        "summaries_schema_version INTEGER NOT NULL DEFAULT 0, "
        "summaries_coverage_fingerprint TEXT NULL, "
        "holds_snapshot_json TEXT NULL "
        "CHECK(holds_snapshot_json IS NULL OR json_valid(holds_snapshot_json)), "
        "seatbases_json TEXT NULL CHECK(seatbases_json IS NULL OR json_valid(seatbases_json)), "
        "updated_at REAL NOT NULL)",
        # ONE singleton out of the seven fake singleton rows; the JSON arrow operators read the packed W4-E cursor so
        # index.py keeps json_extract for the has_card1 backfill alone.
        "INSERT INTO meta_index_meta(id, index_identity, schema_rev, sessions_version, listing_programs_rev, "
        "listing_sessions_rev, summaries_event_id, summaries_schema_version, summaries_coverage_fingerprint, "
        "holds_snapshot_json, seatbases_json, updated_at) "
        "SELECT 1, "
        "COALESCE((SELECT cursor FROM meta_cursors WHERE feed='index.identity'), lower(hex(randomblob(16)))), 11, "
        "COALESCE((SELECT CAST(cursor AS INTEGER) FROM meta_cursors WHERE feed='sessions.version'), 0), "
        "COALESCE((SELECT CAST(cursor AS INTEGER) FROM meta_cursors WHERE feed='listing.programs'), 0), "
        "COALESCE((SELECT CAST(cursor AS INTEGER) FROM meta_cursors WHERE feed='listing.sessions'), 0), "
        "COALESCE((SELECT CAST(cursor ->> '$.event_id' AS INTEGER) FROM meta_cursors "
        "WHERE feed='program_summaries'), 0), "
        "COALESCE((SELECT CAST(cursor ->> '$.schema_version' AS INTEGER) FROM meta_cursors "
        "WHERE feed='program_summaries'), 0), "
        "(SELECT cursor ->> '$.coverage_fingerprint' FROM meta_cursors WHERE feed='program_summaries'), "
        "(SELECT cursor FROM meta_cursors WHERE feed='holds'), "
        "(SELECT cursor FROM meta_cursors WHERE feed='seatbases'), "
        "CAST(strftime('%s','now') AS REAL) "
        "WHERE NOT EXISTS (SELECT 1 FROM meta_index_meta WHERE id = 1)",
        "DELETE FROM meta_cursors WHERE feed IN ('sessions.version','index.identity','listing.programs',"
        "'listing.sessions','holds','seatbases','program_summaries')",
    ),
    # 12 · W5-B.6: an additive lookup for the small cohort launched by forklift leads.
    ("CREATE INDEX IF NOT EXISTS meta_sessions_launched_by ON meta_sessions(launched_by) "
     "WHERE launched_by IS NOT NULL",),
)
VERSION = "sessions.version"     # meta_index_meta: the last version a session row was written at
IDENTITY = "index.identity"      # meta_index_meta: this index's identity (a new one whenever the index is emptied)
PROGRAM_SUMMARIES_CURSOR = "program_summaries"   # meta_index_meta: the materialized summaries' event cursor (W4-E)
PROGRAM_SUMMARIES_SCHEMA_VERSION = 3             # five-status holder parity, never borrowing an ended tenure
LISTING_PROGRAMS = "listing.programs"             # meta_index_meta: the programs listing's revision witness
LISTING_SESSIONS = "listing.sessions"             # meta_index_meta: the sessions listing's revision witness
# The seven singleton feeds Step 11 moved out of meta_cursors: set_cursor routes them, and cursors() projects the two
# that a pre-P7 Meta still reads (holds, seatbases) from the singleton so nothing is lost before the cutover lands.
_RETIRED_FEEDS = (VERSION, IDENTITY, LISTING_PROGRAMS, LISTING_SESSIONS, PROGRAM_SUMMARIES_CURSOR, "holds", "seatbases")
_PROJECTED_FEEDS = ("holds", "seatbases")
TABLES = ("meta_cursors", "meta_index_meta", "meta_sessions", "meta_programs", "meta_legs", "meta_program_summaries")
SESSION_COLUMNS = ("id", "backend", "program", "socket", "parent", "conductor", "launched_by", "kind", "role", "place",
                   "line", "leg", "title", "created", "last_input", "last_input_at", "recency", "phase", "phase_at",
                   "archived", "busy", "tracked", "problems", "facts", "updated_at", "assignment", "version",
                   "state", "lifetime_class", "state_at", "state_source", "closed_at", "ended_at", "end_reason", "decider",
                   "assignment_at", "has_card1", "job_root_ap", "worktree_path", "repo_root", "seat_role_id",
                   "record_dock_uuid", "assignment_purpose")
PROGRAM_TYPED_COLUMNS = ("sensitivity_class", "job_ap", "card_node_uuid", "working_notes_uuid", "skyview_ap",
                         "brief_ap", "project_map_ap", "source_commit")
# Every meta_programs column put_program writes: the eight deprecated W1-F3 policy caches are deliberately absent so a
# post-cutover write never trips meta_programs_freeze_legacy_policy_{ins,upd}.
PROGRAM_WRITE_COLUMNS = ("handle", "core", "root_id", "name", "kind", "promoted", "status", "registry", "conductor",
                         "conductor_n", "launched_by", "read_at", "version", "updated_at", "records",
                         *PROGRAM_TYPED_COLUMNS)
PROGRAM_COLUMNS = PROGRAM_WRITE_COLUMNS
LEG_COLUMNS = ("socket", "program", "line", "leg", "title", "status", "heading", "result", "dispatched_at",
               "started_at", "landed_at", "worker", "read_at", "node", "marker", "human", "noted", "execution_id",
               "message_uuid", "attributed", "note_revision", "outcome", "landing_source", "landing_seq",
               "landing_heading_line", "landing_heading_text", "human_ap", "result_execution_id", "result_input_uuid")
_LANDING_COLUMNS = ("status", "outcome", "landing_source", "landing_seq", "landing_heading_line", "landing_heading_text",
                    "human_ap", "result_execution_id", "result_input_uuid")
_LANDING_STATUSES = ("dispatched", "running", "partial", "done", "continues", "abandoned")
_JSON = {"facts", "problems", "promoted", "registry", "records", "state_source", "decider", "policy_json"}


def ensure(store) -> None:
    """Apply the index schema, then install the post-cutover freeze triggers once their gate's table exists."""
    store.schema(SCHEMA_NAME, SCHEMA)
    _install_freeze_triggers(store)


def _install_freeze_triggers(store) -> None:
    """Create the two legacy-policy freeze triggers verbatim, idempotently, whenever ``prog_meta`` exists.

    A store that has not admitted the program schema yet keeps no trigger at all (its ``meta_programs`` writes must
    keep working); every later ``ensure`` re-checks, and ``typed_migrate.apply`` applies the program schema before this
    one, so the fence is in place before the gate it reads can ever be stamped.
    """
    if getattr(store, "read_only", False) or not store.table_exists("prog_meta"):
        return
    held = {row["name"] for row in store.read("SELECT name FROM sqlite_master WHERE type='trigger'")}
    wanted = [(name, sql) for name, sql in _FREEZE_TRIGGERS if name not in held]
    if not wanted:
        return
    with store.write("meta") as tx:
        for _, sql in wanted:
            tx.execute(sql)


def present(store) -> bool:
    """Whether the index's tables exist on this store (the keeper's Meta step has run on it)."""
    return store.table_exists("meta_sessions")


def _read(store, sql: str, args=()) -> list:
    return store.read(sql, args) if present(store) else []


def _has_program_summaries(store) -> bool:
    """Whether this store carries the materialized summaries table (an older or read-only store may not)."""
    return store.table_exists("meta_program_summaries")


def dump(value) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _row(row) -> dict:
    out = dict(row)
    for k in _JSON & set(out):
        out[k] = json.loads(out[k]) if out[k] else None
    return out


def cursor(store, feed: str) -> str | None:
    """One feed's cursor by primary key: an O(1) read for a caller that needs one, never the whole table."""
    rows = _read(store, "SELECT cursor FROM meta_cursors WHERE feed=?", (feed,))
    return rows[0]["cursor"] if rows else None


# ------------------------------------------------------------------ cursors and coverage

def cursors(store, feeds=None) -> dict[str, dict]:
    """Scoped feed bookmarks, including requested hold/seat-base projections from ``meta_index_meta``.

    ``meta_cursors`` itself carries zero rows for the seven retired singleton feeds (Step 11 moved them); the two that
    a pre-P7 ``Meta`` still reads through this map (``holds``, ``seatbases``) answer here from the singleton until the
    cutover turns those readers into the typed accessors below.
    """
    wanted = None if feeds is None else tuple(dict.fromkeys(feeds))
    if wanted == ():
        return {}
    sql = "SELECT * FROM meta_cursors"
    if wanted is not None:
        sql += f" WHERE feed IN ({','.join('?' * len(wanted))})"
    out = {r["feed"]: dict(r) for r in _read(store, sql, wanted or ())}
    projected = tuple(feed for feed in _PROJECTED_FEEDS if wanted is None or feed in wanted)
    held = index_meta(store) if projected else None
    if held:
        for feed in projected:
            value = held.get(f"{feed}_snapshot_json" if feed == "holds" else "seatbases_json")
            if value is not None and feed not in out:
                out[feed] = {"feed": feed, "cursor": value, "state": "ok"}
    return out


def _has_index_meta(source) -> bool:
    """Whether the ONE typed singleton table exists on this store or this transaction's store (never a write)."""
    execute = getattr(source, "execute", None)
    if execute is not None:
        try:
            return execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta_index_meta'").fetchone() is not None
        except sqlite3.Error:
            return False
    try:
        return bool(source is not None and source.table_exists("meta_index_meta"))
    except (StoreError, sqlite3.Error, OSError):
        return False


def _singleton(source) -> dict | None:
    """``meta_index_meta``'s one row, or None when the table or its row is absent."""
    if not _has_index_meta(source):
        return None
    execute = getattr(source, "execute", None)
    rows = (execute("SELECT * FROM meta_index_meta WHERE id=1").fetchall() if execute is not None
            else source.read("SELECT * FROM meta_index_meta WHERE id=1"))
    return dict(rows[0]) if rows else None


# @beacon[
#   id=engine-meta-index@index_meta,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Read the ONE typed singleton (index identity, session version, both listing revision witnesses, summaries cursor, hold and seat-base snapshots) from meta_index_meta; a store that predates Step 11 answers None so callers keep their own reading and never create the table.,
# ]
def index_meta(store) -> dict | None:
    """``meta_index_meta``'s one row (``schema_rev`` 11), or None on a store that predates it; never a write."""
    return _singleton(store)


def _ensure_meta_row(tx, now: float | None = None) -> dict:
    """Insert the singleton when it is absent (a fresh store, or right after ``drop``) and return its row."""
    now = time.time() if now is None else now
    tx.execute("INSERT OR IGNORE INTO meta_index_meta(id, index_identity, schema_rev, updated_at) VALUES (1, ?, 11, ?)",
               (__import__("uuid").uuid4().hex, now))
    return dict(tx.execute("SELECT * FROM meta_index_meta WHERE id=1").fetchone())


# @beacon[
#   id=engine-meta-index@advance,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Advance one listing revision witness (listing.programs or listing.sessions) on the ONE typed singleton inside the caller's meta transaction and return the new revision; a feed that is not a listing witness is refused with nothing written.,
# ]
def advance(tx, feed: str, *, now: float | None = None) -> int:
    """Bump ``listing_programs_rev`` or ``listing_sessions_rev`` on ``meta_index_meta``; → the new revision."""
    column = {LISTING_PROGRAMS: "listing_programs_rev", LISTING_SESSIONS: "listing_sessions_rev"}.get(feed)
    if column is None:
        raise ValueError(f"{feed!r} is not a listing feed ({LISTING_PROGRAMS}, {LISTING_SESSIONS})")
    now = time.time() if now is None else now
    _ensure_meta_row(tx, now)
    tx.execute(f"UPDATE meta_index_meta SET {column}={column}+1, updated_at=? WHERE id=1", (now,))
    return int(tx.execute(f"SELECT {column} FROM meta_index_meta WHERE id=1").fetchone()[0])


def _set_singleton_feed(tx, feed: str, cursor, now: float) -> bool:
    """Route one retired singleton feed into ``meta_index_meta``; → whether it was routed (its table exists)."""
    if not _has_index_meta(tx):
        return False
    row = _ensure_meta_row(tx, now)
    if feed == VERSION:
        tx.execute("UPDATE meta_index_meta SET sessions_version=?, updated_at=? WHERE id=1",
                   (int(cursor or 0), now))
    elif feed == IDENTITY:
        if cursor is not None and str(cursor) != str(row["index_identity"]):
            tx.execute("UPDATE meta_index_meta SET index_identity=?, updated_at=? WHERE id=1", (str(cursor), now))
    elif feed in (LISTING_PROGRAMS, LISTING_SESSIONS):
        column = "listing_programs_rev" if feed == LISTING_PROGRAMS else "listing_sessions_rev"
        tx.execute(f"UPDATE meta_index_meta SET {column}=?, updated_at=? WHERE id=1", (int(cursor or 0), now))
    elif feed == PROGRAM_SUMMARIES_CURSOR:
        try:
            value = json.loads(cursor) if isinstance(cursor, str) and cursor else {}
        except ValueError:
            value = {}
        tx.execute("UPDATE meta_index_meta SET summaries_event_id=?, summaries_schema_version=?, "
                   "summaries_coverage_fingerprint=?, updated_at=? WHERE id=1",
                   (int(value.get("event_id") or 0), int(value.get("schema_version") or 0),
                    value.get("coverage_fingerprint"), now))
    elif feed in _PROJECTED_FEEDS:
        column = "holds_snapshot_json" if feed == "holds" else "seatbases_json"
        tx.execute(f"UPDATE meta_index_meta SET {column}=?, updated_at=? WHERE id=1",
                   (None if cursor is None else str(cursor), now))
    else:   # pragma: no cover — _RETIRED_FEEDS is the closed list this branch is called with
        return False
    return True


def _meta_cursor_columns(tx) -> bool:
    """Whether ``meta_cursors`` carries Step 11's typed bookmark columns yet (a pre-Step-11 store answers False)."""
    try:
        return "cursor_kind" in {row["name"] for row in tx.execute("PRAGMA table_info(meta_cursors)")}
    except sqlite3.Error:
        return False


def _cursor_kind(cursor, explicit: str | None) -> str:
    """The typed kind of one bookmark position, taken explicitly or inferred from the packed value it came as."""
    if explicit is not None:
        if explicit not in ("int", "float", "path", "token", "json", "epoch"):
            raise ValueError(f"unknown cursor_kind: {explicit!r}")
        return explicit
    if isinstance(cursor, bool):
        return "int"
    if isinstance(cursor, int):
        return "int"
    if isinstance(cursor, float):
        return "float"
    text = str(cursor or "").strip()
    return "json" if text[:1] in ("[", "{") else "token"


def set_cursor(tx, feed: str, cursor, *, store_identity=None, state="ok", why=None, now=None,
               cursor_kind=None, cursor_int=None, cursor_path=None, cursor_offset=None) -> None:
    """Advance one feed's cursor and say it was read (state ``ok``); a feed recovering from ``silent`` also advances the
    sessions witness, because its rows' coverage projection (and so their lifecycle) changes with it.

    The seven retired singleton feeds (``sessions.version``, ``index.identity``, ``listing.*``, ``program_summaries``,
    ``holds``, ``seatbases``) are routed into ``meta_index_meta`` whenever it exists, so ``meta_cursors`` stays a real
    feed-bookmark table; a real bookmark also carries its typed position (``cursor_kind``/``cursor_int``/``cursor_path``/
    ``cursor_offset``) beside ``store_identity`` and the packed ``cursor``.
    """
    now = time.time() if now is None else now
    if feed in _RETIRED_FEEDS and _set_singleton_feed(tx, feed, cursor, now):
        return
    if not _meta_cursor_columns(tx):
        # A store that has not reached Step 11 yet (the one-time W4-E cursor write): the seven packed columns it knows.
        tx.execute("INSERT INTO meta_cursors(feed, cursor, store_identity, at, state, since, why) "
                   "VALUES (?,?,?,?,?,?,?) ON CONFLICT(feed) DO UPDATE SET cursor=excluded.cursor, "
                   "store_identity=excluded.store_identity, at=excluded.at, state=excluded.state, since=NULL, why=NULL",
                   (feed, None if cursor is None else str(cursor), store_identity, now, state, None, why))
        return
    kind = _cursor_kind(cursor, cursor_kind)
    tx.execute("INSERT INTO meta_cursors(feed, cursor, store_identity, at, state, since, why, cursor_kind, "
               "cursor_int, cursor_path, cursor_offset) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
               "ON CONFLICT(feed) DO UPDATE SET cursor=excluded.cursor, "
               "store_identity=COALESCE(excluded.store_identity, meta_cursors.store_identity), "
               "at=excluded.at, state=excluded.state, since=NULL, why=NULL, cursor_kind=excluded.cursor_kind, "
               "cursor_int=excluded.cursor_int, cursor_path=excluded.cursor_path, "
               "cursor_offset=excluded.cursor_offset",
               (feed, None if cursor is None else str(cursor), store_identity, now, state, None, why, kind,
                cursor_int if cursor_int is not None else (int(cursor) if kind == "int" else None),
                cursor_path, cursor_offset))



def set_silent(tx, feed: str, why: str, *, now=None) -> None:
    """A feed that could not be read: its coverage reads ``silent`` from the first failure; its cursor is kept. The
    first silence of a feed advances the sessions witness (its rows now project unknown); a repeat does not."""
    now = time.time() if now is None else now
    prior = tx.execute("SELECT state FROM meta_cursors WHERE feed=?", (feed,)).fetchone()
    tx.execute("INSERT INTO meta_cursors(feed, at, state, since, why) VALUES (?,?,?,?,?) ON CONFLICT(feed) DO UPDATE "
               "SET state='silent', since=COALESCE(meta_cursors.since, excluded.since), why=excluded.why",
               (feed, None, "silent", now, why))



# ------------------------------------------------------------------ sessions

def session(store, sid: str) -> dict | None:
    rows = _read(store, "SELECT * FROM meta_sessions WHERE id=?", (sid,))
    return _row(rows[0]) if rows else None


def socket_handle(value) -> str | None:
    """Canonical bracketed socket, accepting legacy bare cores at the query and write boundaries."""
    if value is None or not str(value).strip():
        return None
    core = str(value).strip()
    if core.lower().startswith("[ap:") and core.endswith("]"):
        core = core[4:-1]
    return f"[ap:{core.upper()}]"


def session_cursor(row) -> str:
    """Opaque keyset continuation in recency and ID order."""
    return base64.urlsafe_b64encode(json.dumps(list(session_sort_key(row)))
                                     .encode()).decode().rstrip("=")


def session_sort_key(row) -> tuple[float, str]:
    """The SQL COALESCE order, including a real zero recency rather than borrowing created."""
    age = row.get("recency")
    if age is None:
        age = row.get("created")
    return (float(age if age is not None else 0), str(row["id"]))


def session_after(cursor) -> tuple[float, str] | None:
    """Decode the one session keyset cursor shared by live and History pages."""
    if cursor is None:
        return None
    try:
        age, sid = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if not isinstance(age, (float, int)) or isinstance(age, bool) or not isinstance(sid, str):
            raise ValueError
        return (float(age), sid)
    except (ValueError, TypeError, UnicodeError):
        raise ValueError("invalid session cursor") from None


# @beacon[
#   id=engine-meta-index@sessions,
#   slice_labels=opc-room-api,opc-engine,
#   kind=ast,
#   comment=Read indexed session cohorts with since, program/launcher scopes and literal wildcard-escaped ID prefixes; each 500-value chunk uses the same global keyset cursor and limit before an exact descending k-way merge. No stored phase filter is introduced for lifecycle projections.,
# ]
def sessions(store, *, ids=None, program=None, socket=None, tracked=None, busy=None, phase=None,
             parents=None, state=None, lifetime_class=None, kind=None, backend=None, limit=None,
             cursor=None, since=None, programs=None, launched_by=None, prefix=None) -> list[dict]:
    """Read an exact globally ordered page, chunking every potentially large IN cohort at 500, with literal wildcard-escaped ID prefixes."""
    if program is not None and programs is not None:
        raise ValueError("program and programs are mutually exclusive")
    scopes = [(column, list(dict.fromkeys(values))) for column, values in (
        ("id", ids), ("parent", parents), ("program", programs), ("launched_by", launched_by))
        if values is not None]
    if any(not values for _, values in scopes):
        return []
    # A Cartesian partition is required when both program and launcher filters are chunked:
    # every matching row belongs to exactly one partition, with an identical cursor and limit.
    partitions = [[(column, values[at:at + 500]) for at in range(0, len(values), 500)]
                  for column, values in scopes]
    if any(len(chunks) > 1 for chunks in partitions):
        pages = []
        for partition in product(*partitions):
            selections = {{"id": "ids", "parent": "parents", "program": "programs"}.get(column, column): values
                          for column, values in partition}
            pages.append(sessions(
                store, program=program, socket=socket, tracked=tracked, busy=busy, phase=phase,
                state=state, lifetime_class=lifetime_class, kind=kind, backend=backend, limit=limit,
                cursor=cursor, since=since, prefix=prefix, **selections))
        merged = heapq.merge(*pages, key=session_sort_key, reverse=True)
        return list(merged) if limit is None else list(islice(merged, int(limit)))
    where, args = [], []
    if prefix is not None:
        if not isinstance(prefix, str):
            raise ValueError("prefix must be a string")
        escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("id LIKE ? ESCAPE '\\'")
        args.append(escaped + "%")
    if phase is not None:
        where.append("phase=?")
        args.append(phase)
    for column, values in scopes:
        where.append(f"{column} IN ({','.join('?' * len(values))})")
        args.extend(values)
    if program is not None:
        where.append("program=?")
        args.append(program)
    if socket is not None:
        where.append("socket=?")
        args.append(socket_handle(socket))
    if isinstance(state, (tuple, list)):
        if not state:
            return []
        where.append(f"state IN ({','.join('?' for _ in state)})")
        args.extend(state)
    elif state is not None:
        where.append("state=?")
        args.append(state)
    for column, value in (("lifetime_class", lifetime_class), ("kind", kind), ("backend", backend)):
        if value is not None:
            where.append(f"{column}=?")
            args.append(value)
    if tracked is not None:
        where.append("tracked=?")
        args.append(1 if tracked else 0)
    if busy is not None:
        where.append("busy=?")
        args.append(1 if busy else 0)
    if since is not None:
        where.append("COALESCE(recency, created, 0) >= ?")
        args.append(float(since))
    if cursor is not None:
        age, sid = session_after(cursor)
        where.append("(COALESCE(recency, created, 0), id) < (?, ?)")
        args.extend((age, sid))
    sql = ("SELECT * FROM meta_sessions" + (f" WHERE {' AND '.join(where)}" if where else "")
           + " ORDER BY COALESCE(recency, created, 0) DESC, id DESC")
    if limit is not None:
        if int(limit) < 1:
            raise ValueError("limit must be positive")
        sql += " LIMIT ?"
        args.append(int(limit))
    return [_row(r) for r in _read(store, sql, args)]


def cardless(store, backend: str, limit: int) -> list[dict]:
    """The newest ``limit`` session rows of ``backend`` whose typed ``has_card1`` is 0 (P3 [ap:Y1I5DT] E2.1: rows the
    card writer has not written yet, from before it or read as history), newest first, through
    ``meta_sessions_has_card1``. Read-only."""
    sql = ("SELECT * FROM meta_sessions WHERE backend=? AND has_card1 = 0 ORDER BY recency DESC, id LIMIT ?")
    return [_row(r) for r in _read(store, sql, (backend, int(limit)))]


def _session_version(tx) -> tuple[int, str]:
    """The store-wide session version head and this index's identity, from the singleton (or a pre-Step-11 store)."""
    held = _singleton(tx)
    if held is not None:
        return int(held["sessions_version"] or 0), str(held["index_identity"])
    row = tx.execute("SELECT cursor FROM meta_cursors WHERE feed=?", (VERSION,)).fetchone()
    identity = tx.execute("SELECT cursor FROM meta_cursors WHERE feed=?", (IDENTITY,)).fetchone()
    return int((row["cursor"] if row else None) or 0), str((identity["cursor"] if identity else "") or "")


def has_card1(row: Mapping) -> int:
    """The typed card fact of one session row: 1 when its ``facts`` hold a ``card1`` mapping, else 0."""
    if row.get("has_card1") is not None:
        return 1 if int(row["has_card1"]) else 0
    return 1 if isinstance((row.get("facts") or {}).get("card1"), dict) else 0


def put_sessions(tx, rows: list[dict], *, replace: bool = True) -> int:
    """Upsert whole session rows (one statement for the batch); ``replace=False`` adds only rows the index lacks (a
    writer beside the keeper never overwrites a row it wrote meanwhile). Each row written takes the next versions of
    the store-wide sequence (§2.6 of [ap:E7O4O0]: a card's version), ``has_card1`` is derived once from ``facts``, and
    the index gets its identity on its first write. → the rows written."""
    if not rows:
        return 0
    head, identity = _session_version(tx)
    rows = [{**r, "socket": socket_handle(r.get("socket")), "version": head + n, "has_card1": has_card1(r)}
            for n, r in enumerate(rows, 1)]
    if _has_index_meta(tx):
        _ensure_meta_row(tx)
        if not identity:
            tx.execute("UPDATE meta_index_meta SET index_identity=?, updated_at=? WHERE id=1",
                       (__import__("uuid").uuid4().hex, time.time()))
        tx.execute("UPDATE meta_index_meta SET sessions_version=?, updated_at=? WHERE id=1",
                   (head + len(rows), time.time()))
    else:
        tx.execute("INSERT INTO meta_cursors(feed, cursor, state) VALUES (?,?,'ok') ON CONFLICT(feed) DO UPDATE SET "
                   "cursor=excluded.cursor", (VERSION, str(head + len(rows))))
        tx.execute("INSERT OR IGNORE INTO meta_cursors(feed, cursor, state) VALUES (?,?,'ok')",
                   (IDENTITY, __import__("uuid").uuid4().hex))
    cols = ",".join(SESSION_COLUMNS)
    verb = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"
    return tx.executemany(f"{verb} INTO meta_sessions({cols}) VALUES ({','.join('?' * len(SESSION_COLUMNS))})",
                          [tuple(dump(r.get(c)) if c in _JSON else r.get(c) for c in SESSION_COLUMNS)
                           for r in rows]).rowcount


# @beacon[
#   id=engine-meta-index@session_changes,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=Read-only feed of changed session index rows from engine.sqlite3: returns the index identity, rows written after a numeric version cursor in version order (up to limit), and the head version; a mismatched identity after an index drop/rebuild resets and reads from 0.,
# ]
def session_changes(store, since: int = 0, *, identity: str | None = None, limit: int = 200) -> dict:
    """The session rows (OpenCode's cards among them) written after version ``since``, oldest first, at most ``limit``:
    ``{identity, version, reset, has_more, rows}``. ``identity``: the one the caller's cursor was read under; a different
    one (the index was emptied and rebuilt) is a reset, read from 0. ``version`` is the last row's while ``has_more``,
    else the head."""
    held = index_meta(store)
    if held is not None:
        now_is, head = str(held["index_identity"]), int(held["sessions_version"] or 0)
    else:
        legacy = cursors(store)
        now_is = (legacy.get(IDENTITY) or {}).get("cursor")
        head = int((legacy.get(VERSION) or {}).get("cursor") or 0)
    reset = identity is not None and identity != now_is
    since = 0 if reset else int(since or 0)
    rows = [_row(r) for r in _read(store, "SELECT * FROM meta_sessions WHERE version > ? ORDER BY version LIMIT ?",
                                   (since, int(limit) + 1))]
    more = len(rows) > limit
    rows = rows[:limit]
    return {"identity": now_is, "version": rows[-1]["version"] if more else head, "reset": reset, "has_more": more,
            "rows": rows}


# ------------------------------------------------------------------ programs, legs

def program(store, handle: str) -> dict | None:
    rows = _read(store, "SELECT * FROM meta_programs WHERE handle=?", (handle,))
    return _row(rows[0]) if rows else None


def programs(store) -> list[dict]:
    return [_row(r) for r in _read(store, "SELECT * FROM meta_programs ORDER BY handle")]


def unindexed_programs(store, limit: int = 50) -> list[str]:
    """Programs the indexed sessions name whose discovery never completed (the step's backlog of first reads).

    A launch-seeded policy row is not discovery: a policy-only seed writes the cached policy columns and
    nothing else (``read_at IS NULL``, ``root_id IS NULL``), and its root, records and tenures still wait for
    the first keeper read."""
    return [r["program"] for r in _read(store, "SELECT program, MAX(COALESCE(recency, created, 0)) AS last FROM "
                                               "meta_sessions WHERE program IS NOT NULL AND program NOT IN (SELECT "
                                               "handle FROM meta_programs WHERE read_at IS NOT NULL) GROUP BY program "
                                               "ORDER BY last DESC LIMIT ?",
                                        (limit,))]


def _durable_truth(source, handle) -> dict | None:
    """The durable program truth of ``handle`` from ``meta.records`` (one lazily imported reader; never a write)."""
    from . import records as durable

    return durable.program_truth(source, handle)


def _durable_landing(source, socket) -> dict | None:
    """The durable leg landing of ``socket`` from ``meta.records`` (one lazily imported reader; never a write)."""
    from . import records as durable

    return durable.leg_landing(source, socket)


# @beacon[
#   id=engine-meta-index@put_program,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Upsert one rebuildable program row inside the caller's meta transaction with the DURABLE meta_program_truth fields (sensitivity, job and card pointers, project map, source commit) and its durable kind overlaid, defaulting sensitivity to standard; the eight deprecated W1-F3 policy columns are never written, so a post-cutover write cannot trip meta_programs_freeze_legacy_policy_{ins,upd}.,
# ]
def put_program(tx, row: dict) -> None:
    """Upsert one program row, overlaying the durable truth of ``meta_program_truth`` when this store holds one.

    The overlay is what survives ``drop``: a rebuild re-ingests Workflowy and lands a standard projection, then this
    reader of the durable table restores ``company_restricted`` and the typed pointers. The legacy policy cache columns
    stay untouched by design (they are deprecated; the typed authority is ``prog_records(kind='program_config')``).
    """
    values = dict(row)
    durable = _durable_truth(tx, values.get("handle"))
    if durable is not None:
        for column in PROGRAM_TYPED_COLUMNS:
            values[column] = ((durable.get(column) or "standard") if column == "sensitivity_class"
                              else durable.get(column))
        if durable.get("kind") is not None:
            values["kind"] = durable["kind"]
        if values.get("root_id") is None and durable.get("root_id") is not None:
            values["root_id"] = durable["root_id"]
    values["sensitivity_class"] = values.get("sensitivity_class") or "standard"
    cols = ",".join(PROGRAM_WRITE_COLUMNS)
    updates = ",".join(f"{column}=excluded.{column}" for column in PROGRAM_WRITE_COLUMNS if column != "handle")
    tx.execute(f"INSERT INTO meta_programs({cols}) VALUES ({','.join('?' * len(PROGRAM_WRITE_COLUMNS))}) "
               f"ON CONFLICT(handle) DO UPDATE SET {updates}",
               tuple(dump(values.get(c)) if c in _JSON else values.get(c) for c in PROGRAM_WRITE_COLUMNS))


def bump(tx, handle: str, now: float) -> None:
    """A program's answer changed: its version moves (``Changes`` and the overview's cards carry it)."""
    tx.execute("UPDATE meta_programs SET version=version+1, updated_at=? WHERE handle=?", (now, handle))


def leg(store, socket: str) -> dict | None:
    rows = _read(store, "SELECT * FROM meta_legs WHERE socket=?", (socket,))
    return _row(rows[0]) if rows else None


# @beacon[
#   id=engine-meta-index@legs_by_socket,
#   slice_labels=opc-engine,opc-room-api,
#   kind=ast,
#   comment=Read many indexed legs by socket handle in one grouped read per 500 (a batch's answer, never one query per session); each value is leg()'s own row.,
# ]
def legs_by_socket(store, sockets) -> dict[str, dict]:
    """``leg(socket)`` for each handle at once: ``{socket: row}``, absent for a socket with no leg (one query per
    500 handles, never one per session)."""
    wanted = [socket for socket in dict.fromkeys(socket_handle(s) for s in sockets or ()) if socket]
    out: dict[str, dict] = {}
    for at in range(0, len(wanted), 500):      # SQLite's bound on parameters (as Meta.sessions' BATCH)
        chunk = wanted[at:at + 500]
        for r in _read(store, f"SELECT * FROM meta_legs WHERE socket IN ({','.join('?' * len(chunk))})", chunk):
            out[r["socket"]] = _row(r)
    return out


def legs(store, program: str) -> list[dict]:
    return [_row(r) for r in _read(store, "SELECT * FROM meta_legs WHERE program=? ORDER BY dispatched_at, socket",
                                   (program,))]


def legs_by_program(store) -> dict[str, list[dict]]:
    """Every indexed leg grouped by program, each program's in ``legs()``' own order, from one read (a listing's
    batch, never one query per program)."""
    out: dict[str, list[dict]] = {}
    for r in _read(store, "SELECT * FROM meta_legs WHERE program IS NOT NULL ORDER BY program, dispatched_at, socket"):
        out.setdefault(r["program"], []).append(_row(r))
    return out


_SESSION_LIST_COLUMNS = ("id", "backend", "program", "socket", "parent", "kind", "role", "place", "line", "leg",
                         "title", "created", "recency", "phase", "phase_at", "archived", "busy", "facts",
                         "updated_at", "state", "state_at", "state_source", "closed_at", "ended_at", "end_reason",
                         "last_input")


def sessions_by_program(store) -> dict[str, list[dict]]:
    """Every indexed session with a program grouped by that handle, each program's in ``sessions(program=)``' own
    order, from one read of only the columns a program view reads."""
    out: dict[str, list[dict]] = {}
    for r in _read(store, f"SELECT {','.join(_SESSION_LIST_COLUMNS)} FROM meta_sessions "
                          "WHERE program IS NOT NULL ORDER BY program"):
        out.setdefault(r["program"], []).append(_row(r))
    for rows in out.values():          # the per-program order sessions(program=) answers with: age desc, id desc
        rows.sort(key=lambda r: r["id"], reverse=True)
        rows.sort(key=lambda r: -(r["recency"] if r.get("recency") is not None else (r.get("created") or 0)))
    return out


def _has_table(store, name: str) -> bool:
    return store.table_exists(name)


def _tenure_row(row) -> dict:
    """One ``seats_tenures`` row in the shape the program/session views read (``program`` mapped from its scope)."""
    item = dict(row)
    scope = str(item.get("scope") or "")
    item["program"] = scope[len("program:"):] if scope.startswith("program:") else None
    item["tenure_state"] = item.get("state")
    return item


# @beacon[
#   id=engine-meta-index@tenures_for,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=The one read seam into the tenure authority (W4-A): one program's Conductor rows straight from seats_tenures, open rows first then number and sub-ordinal, shaped for the program and session views. Meta keeps no tenure table of its own; an absent seats_tenures returns no rows rather than an invented one.,
# ]
def tenures_for(store, program: str) -> list[dict]:
    """One program's Conductor tenures from the seats_tenures authority (W4-A), in number order, read-only."""
    if not _has_table(store, "seats_tenures"):
        return []
    return [_tenure_row(r) for r in _read(
        store, "SELECT * FROM seats_tenures WHERE scope=? AND role='conductor' "
               "ORDER BY (state = 'open') DESC, number, sub_ordinal", (f"program:{program}",))]


def tenures_by_program(store, programs: Collection[str] | None = None) -> dict[str, list[dict]]:
    """Conductor tenures grouped by program, optionally reading only the requested session cohort."""
    out: dict[str, list[dict]] = {}
    wanted = None if programs is None else tuple(dict.fromkeys(programs))
    if wanted == ():
        return out
    if not _has_table(store, "seats_tenures"):
        return out
    if wanted is not None and len(wanted) > 500:
        for at in range(0, len(wanted), 500):
            out.update(tenures_by_program(store, programs=wanted[at:at + 500]))
        return out
    sql = "SELECT * FROM seats_tenures WHERE role='conductor'"
    args = ()
    if wanted is None:
        sql += " AND scope LIKE 'program:%'"
    else:
        sql += f" AND scope IN ({','.join('?' * len(wanted))})"
        args = tuple(f"program:{p}" for p in wanted)
    sql += " ORDER BY scope, (state = 'open') DESC, number, sub_ordinal"
    for r in _read(store, sql, args):
        item = _tenure_row(r)
        if item.get("program"):
            out.setdefault(item["program"], []).append(item)
    return out


def program_session_ids(store, handles) -> dict[str, dict]:
    """Only non-warm member IDs and birth times, grouped for exact live plus archive reach."""
    wanted = list(dict.fromkeys(handles))
    out = {handle: {"ids": set(), "first_created_at": None} for handle in wanted}
    for at in range(0, len(wanted), 500):
        chunk = wanted[at:at + 500]
        for row in _read(store, "SELECT program, id, created FROM meta_sessions WHERE program IN ("
                         + ",".join("?" * len(chunk)) + ") AND COALESCE(kind, '') != 'warm'", chunk):
            group = out[row["program"]]
            group["ids"].add(row["id"])
            created = row["created"]
            if created is not None:
                previous = group["first_created_at"]
                group["first_created_at"] = float(created) if previous is None else min(previous, float(created))
    return out


def existing_program_session_ids(store, handles, ids) -> set[str]:
    """Only the requested History candidate identities already live in the selected program cohort."""
    programs, candidates = list(dict.fromkeys(handles)), list(dict.fromkeys(ids))
    found = set()
    for at in range(0, len(programs), 500):
        chunk = programs[at:at + 500]
        for pos in range(0, len(candidates), 500):
            part = candidates[pos:pos + 500]
            found.update(row["id"] for row in _read(
                store, "SELECT id FROM meta_sessions WHERE program IN (" + ",".join("?" * len(chunk))
                + ") AND id IN (" + ",".join("?" * len(part)) + ")", (*chunk, *part)))
    return found


def program_kinds(store, handles) -> dict[str, str | None]:
    """Indexed kind facts for a requested program cohort, without materializing full program rows."""
    wanted = list(dict.fromkeys(handles))
    out = {}
    for at in range(0, len(wanted), 500):
        chunk = wanted[at:at + 500]
        out.update((row["handle"], row["kind"]) for row in _read(
            store, "SELECT handle, kind FROM meta_programs WHERE handle IN ("
            + ",".join("?" * len(chunk)) + ")", chunk))
    return out


def legs_for_sockets(store, sockets) -> list[dict]:
    """Every leg of every named socket in one read: a session page shares sockets, so never one query per row."""
    wanted = [s for s in dict.fromkeys(sockets or ()) if s]
    out = []
    for at in range(0, len(wanted), 500):
        chunk = wanted[at:at + 500]
        out.extend(_row(r) for r in _read(
            store, f"SELECT * FROM meta_legs WHERE socket IN ({','.join('?' * len(chunk))})", chunk))
    return out


def unnoted(store, statuses, limit: int, *, skip=()) -> list[dict]:
    """Legs in ``statuses`` whose status was never taken from their socket's note (``noted`` NULL), newest first, at
    most ``limit``, none named in ``skip``: the step's rehydration reads them (``Meta._rehydrate``)."""
    skip, statuses = set(skip), tuple(statuses)
    rows = _read(store, f"SELECT * FROM meta_legs WHERE noted IS NULL AND status IN ({','.join('?' * len(statuses))}) "
                        "ORDER BY dispatched_at DESC, socket LIMIT ?", (*statuses, int(limit) + len(skip)))
    return [_row(r) for r in rows if r["socket"] not in skip][:limit]


# @beacon[
#   id=engine-meta-index@put_leg,
#   slice_labels=opc-engine,opc-room-api,opc-programs,
#   kind=ast,
#   comment=Upsert one indexed leg row inside the caller's meta transaction, overlaying the socket's DURABLE meta_leg_landings truth (status, outcome, landing source and sequence, heading, episode ids) when one exists and otherwise moving a non-enum legacy status into landing_heading_text with status NULL; status stays the one landing column and both listing witnesses advance through the same step.,
# ]
def put_leg(tx, row: dict) -> None:
    """Upsert one leg row, overlaying the durable landing and normalising a legacy non-enum status.

    An unbacked legacy row (a heading the earlier engine stored as a status) keeps its words in
    ``landing_heading_text`` and answers NULL for the closed status vocabulary, so the CHECK never refuses an import.
    """
    values = dict(row)
    values["socket"] = socket_handle(values.get("socket"))
    landing = _durable_landing(tx, values["socket"])
    if landing is not None:
        for column in _LANDING_COLUMNS:
            values[column] = landing.get(column)
        for column in ("landed_at", "note_revision"):
            if landing.get(column) is not None:
                values[column] = landing[column]
    elif values.get("status") is not None and values["status"] not in _LANDING_STATUSES:
        values["landing_heading_text"] = values.get("landing_heading_text") or values["status"]
        values["status"] = None
    cols = ",".join(LEG_COLUMNS)
    tx.execute(f"INSERT OR REPLACE INTO meta_legs({cols}) VALUES ({','.join('?' * len(LEG_COLUMNS))})",
               tuple(values.get(c) for c in LEG_COLUMNS))


# ------------------------------------------------------------------ program summaries (W4-E)

# The materialized row's columns in DDL order: the write and the decode both read a row through this one tuple.
_PROGRAM_SUMMARY_COLUMNS = (
    "handle", "is_running", "status", "kind", "name", "paused", "turn_live", "quiet_since", "active_sessions",
    "open_legs", "holder_session", "holder_number", "holder_status", "summary_json", "summary_sha256",
    "coverage_fingerprint", "next_transition_at", "source_rev", "updated_at",
)


def _program_summaries_read(store, sql: str, args=()) -> list:
    return store.read(sql, args) if _has_program_summaries(store) else []


def _decode_program_summary(row) -> dict:
    """One stored summary row as a dict: the three flags back to bool/None, and ``summary`` decoded beside its JSON."""
    item = dict(row)
    item["is_running"] = bool(item["is_running"])
    item["paused"] = bool(item["paused"])
    item["turn_live"] = None if item["turn_live"] is None else bool(item["turn_live"])
    item["summary"] = json.loads(item["summary_json"])
    return item


# @beacon[
#   id=engine-meta@put_program_summaries,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Bulk-upserts one materialized program-summary row per handle inside the caller's Meta transaction (insert, or every non-key column replaced from excluded); rows are read in DDL order, an empty sequence writes nothing, and it returns the number of rows written.,
# ]
def put_program_summaries(tx, rows: Sequence[Mapping[str, Any]]) -> int:
    """Write the given summary rows in one transaction (caller's ``Store.write("meta")``); → the rows written."""
    rows = list(rows)
    if not rows:
        return 0
    columns = ",".join(_PROGRAM_SUMMARY_COLUMNS)
    updates = ",".join(f"{column}=excluded.{column}" for column in _PROGRAM_SUMMARY_COLUMNS if column != "handle")
    sql = (f"INSERT INTO meta_program_summaries({columns}) VALUES "
           f"({','.join('?' * len(_PROGRAM_SUMMARY_COLUMNS))}) ON CONFLICT(handle) DO UPDATE SET {updates}")
    tx.executemany(sql, [tuple(row.get(column) for column in _PROGRAM_SUMMARY_COLUMNS) for row in rows])
    return len(rows)


def delete_program_summaries(tx, handles: Sequence[str]) -> int:
    """Delete the summary rows of ``handles`` (deduplicated, 500 per statement); → the rows deleted."""
    unique = list(dict.fromkeys(handles))
    deleted = 0
    for start in range(0, len(unique), 500):
        chunk = unique[start:start + 500]
        deleted += tx.execute(f"DELETE FROM meta_program_summaries WHERE handle IN "
                              f"({','.join('?' * len(chunk))})", tuple(chunk)).rowcount
    return deleted


# @beacon[
#   id=engine-meta@program_summaries_page,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=ONE indexed keyset page of materialized program summaries in (is_running DESC, handle ASC) order, limit+1 rows so a caller learns has_more: optional running/status/kind filters, sealed rows excluded unless asked (or status='sealed'), and after=(not_running, handle) continues strictly past that row.,
# ]
def program_summaries_page(store, *, running: bool = False, status: str | None = None, kind: str | None = None,
                           include_sealed: bool = False, limit: int = 20,
                           after: tuple[bool, str] | None = None) -> list[dict[str, Any]]:
    """Up to ``limit + 1`` decoded summaries, keyset-ordered; → the page (the caller trims to ``limit``)."""
    if not _has_program_summaries(store):
        return []
    where, args = [], []
    if running:
        where.append("is_running = 1")
    if status is not None:
        where.append("status = ?")
        args.append(status)
    if kind is not None:
        where.append("kind = ?")
        args.append(kind)
    if not include_sealed and status != "sealed":
        where.append("status != 'sealed'")
    if after is not None:
        not_running, after_handle = after
        after_is_running = 0 if not_running else 1
        where.append("(is_running < ? OR (is_running = ? AND handle > ?))")
        args.extend((after_is_running, after_is_running, str(after_handle)))
    tail = (" WHERE " + " AND ".join(where)) if where else ""
    args.append(int(limit) + 1)
    return [_decode_program_summary(row) for row in store.read(
        "SELECT * FROM meta_program_summaries" + tail + " ORDER BY is_running DESC, handle ASC LIMIT ?", tuple(args))]


def program_summaries_by_handles(store, handles: Sequence[str]) -> dict[str, dict[str, Any]]:
    """The decoded summaries of ``handles`` (deduplicated, 500 per statement), keyed by handle."""
    unique = list(dict.fromkeys(handles))
    if not unique:
        return {}
    found: dict[str, dict[str, Any]] = {}
    for start in range(0, len(unique), 500):
        chunk = unique[start:start + 500]
        for row in _program_summaries_read(
                store, f"SELECT * FROM meta_program_summaries WHERE handle IN ({','.join('?' * len(chunk))})",
                tuple(chunk)):
            found[row["handle"]] = _decode_program_summary(row)
    return found


def due_program_summary_transitions(store, now: float) -> list[str]:
    """Handles whose dual-boundary ``next_transition_at`` has come due at ``now`` (the partial index's query)."""
    return [row["handle"] for row in _program_summaries_read(
        store, "SELECT handle FROM meta_program_summaries WHERE next_transition_at IS NOT NULL "
               "AND next_transition_at <= ? ORDER BY handle ASC", (float(now),))]


def summary_coverage_mismatches(store, coverage_fingerprint: str, *,
                                handles: Sequence[str] | None = None) -> list[str]:
    """Sorted handles whose stored coverage fingerprint differs from ``coverage_fingerprint`` (optionally scoped)."""
    unique = None if handles is None else list(dict.fromkeys(handles))
    if unique == []:
        return []
    if unique is None:
        return [row["handle"] for row in _program_summaries_read(
            store, "SELECT handle FROM meta_program_summaries WHERE coverage_fingerprint != ? ORDER BY handle ASC",
            (str(coverage_fingerprint),))]
    found: set[str] = set()
    for start in range(0, len(unique), 499):
        chunk = unique[start:start + 499]
        found.update(row["handle"] for row in _program_summaries_read(
            store, f"SELECT handle FROM meta_program_summaries WHERE coverage_fingerprint != ? AND handle IN "
                   f"({','.join('?' * len(chunk))})", (str(coverage_fingerprint), *chunk)))
    return sorted(found)


def program_summary_cursor(store) -> dict[str, Any] | None:
    """The materialization cursor (``event_id``, ``schema_version``, ``coverage_fingerprint``) or None.

    Read from the ONE typed singleton when it exists (Step 11), else from the packed W4-E meta_cursors row a store
    that predates Step 11 still carries.
    """
    held = index_meta(store)
    if held is not None:
        if not (held.get("summaries_event_id") or held.get("summaries_schema_version")
                or held.get("summaries_coverage_fingerprint")):
            return None
        return {"event_id": int(held["summaries_event_id"] or 0),
                "schema_version": int(held["summaries_schema_version"] or 0),
                "coverage_fingerprint": str(held["summaries_coverage_fingerprint"] or "")}
    rows = _read(store, "SELECT cursor FROM meta_cursors WHERE feed=?", (PROGRAM_SUMMARIES_CURSOR,))
    if not rows or not rows[0]["cursor"]:
        return None
    try:
        value = json.loads(rows[0]["cursor"])
        return {"event_id": int(value["event_id"]), "schema_version": int(value["schema_version"]),
                "coverage_fingerprint": str(value["coverage_fingerprint"])}
    except (TypeError, ValueError, KeyError):
        return None


# @beacon[
#   id=engine-meta-index@holds_snapshot,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Read the hold-reconciliation snapshot the hold step remembers between passes from the ONE typed singleton (holds_snapshot_json); a store that predates Step 11 answers None so the step starts from its own state.,
# ]
def holds_snapshot(store) -> dict | None:
    """The remembered hold snapshot (``{"seen", "held", "left"}``), or None when none was recorded."""
    held = index_meta(store)
    return _load_json(held.get("holds_snapshot_json")) if held else None


def set_holds_snapshot(tx, payload, *, now=None) -> None:
    """Record the hold step's snapshot on the typed singleton inside the caller's meta transaction."""
    now = time.time() if now is None else now
    _ensure_meta_row(tx, now)
    tx.execute("UPDATE meta_index_meta SET holds_snapshot_json=?, updated_at=? WHERE id=1",
               (dump(payload) if payload is not None else None, now))


# @beacon[
#   id=engine-meta-index@seatbases_snapshot,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Read the last seat-base map the hold step saw from the ONE typed singleton (seatbases_json); a store that predates Step 11 answers None so the step keeps its own reading.,
# ]
def seatbases_snapshot(store) -> dict | None:
    """The last registered seat-base map (``{session id: handle}``), or None when none was recorded."""
    held = index_meta(store)
    return _load_json(held.get("seatbases_json")) if held else None


def set_seatbases_snapshot(tx, payload, *, now=None) -> None:
    """Record the seat-base map the hold step saw on the typed singleton inside the caller's meta transaction."""
    now = time.time() if now is None else now
    _ensure_meta_row(tx, now)
    tx.execute("UPDATE meta_index_meta SET seatbases_json=?, updated_at=? WHERE id=1",
               (dump(payload) if payload is not None else None, now))


def _load_json(text):
    """One decoded JSON column from the singleton, or None for an absent or unreadable value."""
    if not text:
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def set_program_summary_cursor(tx, *, event_id: int, schema_version: int, coverage_fingerprint: str,
                               now: float) -> None:
    """Advance the materialization cursor as one compact JSON meta_cursors row (state ``ok``, at ``now``)."""
    cursor = json.dumps({"event_id": int(event_id), "schema_version": int(schema_version),
                         "coverage_fingerprint": str(coverage_fingerprint)},
                        sort_keys=True, separators=(",", ":"))
    set_cursor(tx, PROGRAM_SUMMARIES_CURSOR, cursor, now=now)


def stale_summary_handles(tx_or_store) -> list[str]:
    """Sorted summary handles with no ``meta_programs`` row any more (deleted programs; Meta.step removes them)."""
    store = getattr(tx_or_store, "store", tx_or_store)
    if not _has_program_summaries(store) or not store.table_exists("meta_programs"):
        return []
    return [row["handle"] for row in store.read(
        "SELECT s.handle FROM meta_program_summaries s LEFT JOIN meta_programs p ON p.handle = s.handle "
        "WHERE p.handle IS NULL ORDER BY s.handle ASC")]


def missing_summary_handles(tx_or_store, *, handles: Sequence[str] | None = None) -> list[str]:
    """Sorted ``meta_programs`` handles that have no ``meta_program_summaries`` row yet (lost/deleted summaries)."""
    store = getattr(tx_or_store, "store", tx_or_store)
    if not _has_program_summaries(store) or not store.table_exists("meta_programs"):
        return []
    unique = None if handles is None else list(dict.fromkeys(handles))
    if unique == []:
        return []
    if unique is None:
        return [row["handle"] for row in store.read(
            "SELECT p.handle FROM meta_programs p LEFT JOIN meta_program_summaries s ON s.handle = p.handle "
            "WHERE s.handle IS NULL ORDER BY p.handle ASC")]
    found: set[str] = set()
    for start in range(0, len(unique), 500):
        chunk = unique[start:start + 500]
        found.update(row["handle"] for row in store.read(
            "SELECT p.handle FROM meta_programs p LEFT JOIN meta_program_summaries s ON s.handle = p.handle "
            f"WHERE s.handle IS NULL AND p.handle IN ({','.join('?' * len(chunk))})",
            tuple(chunk)))
    return sorted(found)


def dirty_program_summary_handles(store, *, since_event_id: int, kinds: Sequence[str], now: float,
                                  handles: Sequence[str] | None = None) -> list[str]:
    """Programs needing a summary pass: unfurled ``kinds`` events after ``since_event_id`` plus due transitions."""
    if not _has_program_summaries(store):
        return []
    has_programs = store.table_exists("meta_programs")
    kinds = list(kinds)
    unique = None if handles is None else list(dict.fromkeys(handles))
    if unique == []:
        return []

    def one_scope(scope: Sequence[str] | None) -> list[str]:
        legs, args = [], []
        if kinds:
            leg = ("SELECT DISTINCT program AS handle FROM engine_events WHERE id > ? AND kind IN "
                   f"({','.join('?' * len(kinds))}) AND program IS NOT NULL")
            if scope is not None:
                leg += f" AND program IN ({','.join('?' * len(scope))})"
            legs.append(leg)
            args.extend((int(since_event_id), *kinds, *(scope or ())))
        due = ("SELECT handle FROM meta_program_summaries WHERE next_transition_at IS NOT NULL "
               "AND next_transition_at <= ?")
        if scope is not None:
            due += f" AND handle IN ({','.join('?' * len(scope))})"
        legs.append(due)
        args.append(float(now))
        args.extend(scope or ())
        if has_programs:
            # A program whose summary row was deleted is missing, not clean: recover it in this same query.
            missing = ("SELECT p.handle AS handle FROM meta_programs p "
                       "LEFT JOIN meta_program_summaries s ON s.handle = p.handle "
                       "WHERE s.handle IS NULL")
            if scope is not None:
                missing += f" AND p.handle IN ({','.join('?' * len(scope))})"
            legs.append(missing)
            args.extend(scope or ())
        return [row["handle"] for row in store.read(" UNION ".join(legs) + " ORDER BY handle ASC", tuple(args))]

    if unique is None:
        return one_scope(None)
    found: set[str] = set()
    for start in range(0, len(unique), 150):
        found.update(one_scope(unique[start:start + 150]))
    return sorted(found)


# ------------------------------------------------------------------ rebuild and housekeeping

def drop(store) -> int:
    """Empty the rebuildable index tables, never durable kinds (``oc.sh meta rebuild``); the next pass starts afresh."""
    ensure(store)
    with store.write("meta") as tx:
        return sum(tx.execute(f"DELETE FROM {table}").rowcount for table in TABLES)


def prune_step(store, now: float, *, days: float = 30, after: tuple[float, int] | None = None,
               delete_limit: int = RETENTION_DELETE_LIMIT,
               examine_limit: int = RETENTION_EXAMINE_LIMIT) -> RetentionStep:
    """One bounded indexed retention step over ``meta_sessions`` (P3 E3.2): examines at most ``examine_limit`` entries
    in ``(COALESCE(recency, created, 0), rowid)`` order below ``now - days * 86400`` and deletes at most
    ``delete_limit`` rows whose ``busy`` is ``0`` or ``NULL`` (not busy) and program is absent or not
    ``running``/``halted``, evaluated inside the same ``BEGIN IMMEDIATE`` transaction."""
    if not present(store):
        return RetentionStep(0, 0, None, True)
    ensure(store)
    old = now - days * 86400
    with store.write("meta") as tx:
        live = {r[0] for r in tx.execute("SELECT handle FROM meta_programs WHERE status IN ('running','halted')")}
        step = step_retention_delete(
            tx, table="meta_sessions", age_expr="COALESCE(recency, created, 0)", cutoff=old, after=after,
            columns="busy, program",
            predicate=lambda row: not row["busy"] and (row["program"] is None or row["program"] not in live),
            delete_limit=delete_limit, examine_limit=examine_limit,
        )
        return step


# @beacon[
#   id=engine-meta@index_prune,
#   slice_labels=opc-program-core,opc-engine,opc-stores,
#   kind=ast,
#   comment=Delete old quiet session index rows in bounded 500-of-2000 indexed (COALESCE(recency, created, 0), rowid) steps (prune_step) with not-busy (busy 0 or NULL) and the non-running/non-halted program filter evaluated inside each deleting transaction; paused programs have no separate exemption. Prunes rebuildable index rows and never closes or reaps runtime sessions.,
# ]
def prune(store, now: float, *, days: float = 30, delete_limit: int = RETENTION_DELETE_LIMIT,
          examine_limit: int = RETENTION_EXAMINE_LIMIT) -> int:
    """Sessions archived or ended more than ``days`` ago that belong to no live program leave the index (§6),
    drained in bounded indexed ``prune_step`` transactions."""
    if not present(store):
        return 0
    total, cursor = 0, None
    while True:
        step = prune_step(store, now, days=days, after=cursor, delete_limit=delete_limit, examine_limit=examine_limit)
        total += step.deleted
        if step.exhausted:
            break
        cursor = step.cursor
    return total
