"""Meta's index (spec [ap:VXED27] §6): its own ``meta_*`` tables in the one store, derived from the feeds and the
records, droppable (``drop``; the next pass rebuilds), additive steps only. Nobody reads them but Meta (guard §9): the
five questions are the only way in. Only the step creates them (``ensure``); every read works on a store without
them (an empty index), so a read-only view of a store the keeper's Meta step never ran on is never written.
"""
from __future__ import annotations

import json
import time
import base64
from typing import Any, Mapping, Sequence

from ..store import (RETENTION_DELETE_LIMIT, RETENTION_EXAMINE_LIMIT, RetentionStep,
                     step_retention_delete)

SCHEMA_NAME = "meta.index"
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
)
VERSION = "sessions.version"     # meta_cursors' row: the last version a session row was written at
IDENTITY = "index.identity"      # meta_cursors' row: this index's identity (dropped with the index, then new)
# The App's change witnesses (P0 #3, 2026-12-10): every write a program or session listing can show advances one of
# these counters in the same transaction, so a reader proves "nothing it could show changed" with two primary-key
# lookups instead of PRAGMA data_version, which ticks on the engine heartbeat and every desk/seat/allocator write.
LISTING_PROGRAMS = "listing.programs"   # meta_programs, meta_legs, the record kinds, a listing write
LISTING_SESSIONS = "listing.sessions"   # meta_sessions, the close rows, a prune, a backend feed's coverage transition,
                                        # and meta_legs: their line/leg and conductor projections
                                        # ride every session row a cached session drain serves
LISTING_FEEDS = (LISTING_PROGRAMS, LISTING_SESSIONS)
PROGRAM_SUMMARIES_CURSOR = "program_summaries"   # meta_cursors' row: the materialized summaries' event cursor (W4-E)
PROGRAM_SUMMARIES_SCHEMA_VERSION = 1             # the summary_json payload's schema version (W4-E P1)
TABLES = ("meta_cursors", "meta_sessions", "meta_programs", "meta_legs", "meta_program_summaries")
SESSION_COLUMNS = ("id", "backend", "program", "socket", "parent", "conductor", "launched_by", "kind", "role", "place",
                   "line", "leg", "title", "created", "last_input", "last_input_at", "recency", "phase", "phase_at",
                   "archived", "busy", "tracked", "problems", "facts", "updated_at", "assignment", "version",
                   "state", "lifetime_class", "state_at", "state_source", "closed_at", "ended_at", "end_reason", "decider",
                   "assignment_at")
PROGRAM_COLUMNS = ("handle", "core", "root_id", "name", "kind", "promoted", "status", "registry", "conductor",
                   "conductor_n", "launched_by", "read_at", "version", "updated_at", "records",
                   "stage_config_handle", "policy_source", "policy_json", "policy_coverage", "policy_revision",
                   "superseded_root_policy", "policy_as_of", "policy_last_error")
LEG_COLUMNS = ("socket", "program", "line", "leg", "title", "status", "heading", "result", "dispatched_at",
               "started_at", "landed_at", "worker", "read_at", "node", "marker", "human", "noted", "execution_id",
               "message_uuid", "attributed", "note_revision")
_JSON = {"facts", "problems", "promoted", "registry", "records", "state_source", "decider", "policy_json"}


def ensure(store) -> None:
    store.schema(SCHEMA_NAME, SCHEMA)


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


# ------------------------------------------------------------------ listing witnesses

def advance(tx, feed: str) -> None:
    """Advance one listing witness inside the caller's meta transaction.

    A counter, never a timestamp: a write that changes no row a listing can show does not call this, and two writes
    in one transaction still move it. ``LISTING_PROGRAMS`` covers programs, legs, tenures and the record kinds a leg's
    stored kind filters by; ``LISTING_SESSIONS`` covers session rows, close receipts, prunes and a backend feed's
    coverage transitions (a silent or recovered feed projects its sessions unknown or known again). A leg or a tenure
    write advances BOTH: its line/leg and tenure/conductor projections ride every session row a cached session drain
    serves, so a session reader left on the old counter would serve pre-binding ``kind``/``conductorN``/``tenure``."""
    tx.execute("INSERT INTO meta_cursors(feed, cursor, state) VALUES (?, '1', 'ok') ON CONFLICT(feed) DO UPDATE SET "
               "cursor=CAST(CAST(meta_cursors.cursor AS INTEGER)+1 AS TEXT)",
               (feed,))


def cursor(store, feed: str) -> str | None:
    """One feed's cursor by primary key: an O(1) read for a caller that needs one, never the whole table."""
    rows = _read(store, "SELECT cursor FROM meta_cursors WHERE feed=?", (feed,))
    return rows[0]["cursor"] if rows else None


# @beacon[
#   id=engine-meta-index@listing_revision,
#   slice_labels=opc-engine,opc-room-api,opc-programs,
#   kind=ast,
#   comment=The listings' O(1) change witness, from two meta_cursors counters advanced in the same transaction as every write a program or session listing can show: programs, legs, tenures and record kinds; session rows, close receipts, prunes, a backend feed's coverage transitions, and the legs and tenures whose line/leg and tenure/conductor projections ride every session row. Never ticks on engine_heartbeat, desk, seat or allocator writes, so an idle reader proves nothing changed without PRAGMA data_version or a table scan.,
# ]
def listing_revision(store) -> dict:
    """What a program or session listing can show, as counters that move only when that changes.

    ``{present, programs_rev, sessions_rev, pauses_rev, combined}``: ``pauses_rev`` is the programs counter (a pause
    lives in a program's own records) and ``combined`` is ``(programs_rev, sessions_rev)``. A leg or tenure write moves
    both counters (both listings project it). An absent index answers ``present: False`` and zeros — nothing of it is
    listed. Two primary-key lookups, no scan and no schema write."""
    if not present(store):
        return {"present": False, "programs_rev": 0, "sessions_rev": 0, "pauses_rev": 0, "combined": (0, 0)}
    held = {r["feed"]: r["cursor"] for r in
            _read(store, "SELECT feed, cursor FROM meta_cursors WHERE feed IN (?,?)", LISTING_FEEDS)}

    def count(value) -> int:
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 0

    programs, sessions = count(held.get(LISTING_PROGRAMS)), count(held.get(LISTING_SESSIONS))
    return {"present": True, "programs_rev": programs, "sessions_rev": sessions, "pauses_rev": programs,
            "combined": (programs, sessions)}


# ------------------------------------------------------------------ cursors and coverage

def cursors(store) -> dict[str, dict]:
    return {r["feed"]: dict(r) for r in _read(store, "SELECT * FROM meta_cursors")}


def set_cursor(tx, feed: str, cursor, *, store_identity=None, state="ok", why=None, now=None) -> None:
    """Advance one feed's cursor and say it was read (state ``ok``); a feed recovering from ``silent`` also advances the
    sessions witness, because its rows' coverage projection (and so their lifecycle) changes with it."""
    now = time.time() if now is None else now
    prior = tx.execute("SELECT state FROM meta_cursors WHERE feed=?", (feed,)).fetchone()
    tx.execute("INSERT INTO meta_cursors(feed, cursor, store_identity, at, state, since, why) VALUES (?,?,?,?,?,?,?) "
               "ON CONFLICT(feed) DO UPDATE SET cursor=excluded.cursor, store_identity=excluded.store_identity, "
               "at=excluded.at, state=excluded.state, since=NULL, why=NULL",
               (feed, None if cursor is None else str(cursor), store_identity, now, state, None, why))
    if prior is not None and prior["state"] == "silent":
        advance(tx, LISTING_SESSIONS)


def set_silent(tx, feed: str, why: str, *, now=None) -> None:
    """A feed that could not be read: its coverage reads ``silent`` from the first failure; its cursor is kept. The
    first silence of a feed advances the sessions witness (its rows now project unknown); a repeat does not."""
    now = time.time() if now is None else now
    prior = tx.execute("SELECT state FROM meta_cursors WHERE feed=?", (feed,)).fetchone()
    tx.execute("INSERT INTO meta_cursors(feed, at, state, since, why) VALUES (?,?,?,?,?) ON CONFLICT(feed) DO UPDATE "
               "SET state='silent', since=COALESCE(meta_cursors.since, excluded.since), why=excluded.why",
               (feed, None, "silent", now, why))
    if prior is None or prior["state"] != "silent":
        advance(tx, LISTING_SESSIONS)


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
    return base64.urlsafe_b64encode(json.dumps([row.get("recency") or row.get("created") or 0, row["id"]])
                                    .encode()).decode().rstrip("=")


def sessions(store, *, ids=None, program=None, socket=None, tracked=None, busy=None, phase=None,
             parents=None, state=None, lifetime_class=None, kind=None, backend=None, limit=None,
             cursor=None) -> list[dict]:
    """Read indexed sessions; state accepts a scalar or a sequence, with unchanged keyset paging."""
    where, args = [], []
    if phase is not None:
        where.append("phase=?")
        args.append(phase)
    if ids is not None:
        ids = list(ids)
        if not ids:
            return []
        where.append(f"id IN ({','.join('?' * len(ids))})")
        args.extend(ids)
    if parents is not None:      # the sessions these ones started (each row's parent link)
        parents = list(parents)
        if not parents:
            return []
        where.append(f"parent IN ({','.join('?' * len(parents))})")
        args.extend(parents)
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
    if cursor is not None:
        try:
            age, sid = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
            if not isinstance(age, (float, int)) or not isinstance(sid, str):
                raise ValueError
        except (ValueError, TypeError, UnicodeError):
            raise ValueError("invalid session cursor") from None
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
    """The newest ``limit`` session rows of ``backend`` whose facts hold no ``card1`` (P3 [ap:Y1I5DT] E2.1: rows the card
    writer has not written yet, from before it or read as history), newest first. Read-only."""
    sql = ("SELECT * FROM meta_sessions WHERE backend=? AND instr(COALESCE(facts, ''), '\"card1\"') = 0 "
           "ORDER BY recency DESC, id LIMIT ?")
    return [_row(r) for r in _read(store, sql, (backend, int(limit)))]


def put_sessions(tx, rows: list[dict], *, replace: bool = True) -> int:
    """Upsert whole session rows (one statement for the batch); ``replace=False`` adds only rows the index lacks (a
    writer beside the keeper never overwrites a row it wrote meanwhile). Each row written takes the next versions of
    the store-wide sequence (§2.6 of [ap:E7O4O0]: a card's version), and the index gets its identity on its first
    write. → the rows written."""
    if not rows:
        return 0
    row = tx.execute("SELECT cursor FROM meta_cursors WHERE feed=?", (VERSION,)).fetchone()
    head = int((row["cursor"] if row else None) or 0)
    rows = [{**r, "socket": socket_handle(r.get("socket")), "version": head + n} for n, r in enumerate(rows, 1)]
    tx.execute("INSERT INTO meta_cursors(feed, cursor, state) VALUES (?,?,'ok') ON CONFLICT(feed) DO UPDATE SET "
               "cursor=excluded.cursor", (VERSION, str(head + len(rows))))
    tx.execute("INSERT OR IGNORE INTO meta_cursors(feed, cursor, state) VALUES (?,?,'ok')",
               (IDENTITY, __import__("uuid").uuid4().hex))
    advance(tx, LISTING_SESSIONS)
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
    held = cursors(store)
    now_is = (held.get(IDENTITY) or {}).get("cursor")
    reset = identity is not None and identity != now_is
    since = 0 if reset else int(since or 0)
    rows = [_row(r) for r in _read(store, "SELECT * FROM meta_sessions WHERE version > ? ORDER BY version LIMIT ?",
                                   (since, int(limit) + 1))]
    more = len(rows) > limit
    rows = rows[:limit]
    head = int((held.get(VERSION) or {}).get("cursor") or 0)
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

    A launch-seeded policy row is not discovery: ``Meta.seed_program_policy`` writes only the cached policy
    columns (``read_at IS NULL``, ``root_id IS NULL``), and its root, records and tenures still wait for the
    first keeper read."""
    return [r["program"] for r in _read(store, "SELECT program, MAX(COALESCE(recency, created, 0)) AS last FROM "
                                               "meta_sessions WHERE program IS NOT NULL AND program NOT IN (SELECT "
                                               "handle FROM meta_programs WHERE read_at IS NOT NULL) GROUP BY program "
                                               "ORDER BY last DESC LIMIT ?",
                                        (limit,))]


def put_program(tx, row: dict) -> None:
    cols = ",".join(PROGRAM_COLUMNS)
    tx.execute(f"INSERT OR REPLACE INTO meta_programs({cols}) VALUES ({','.join('?' * len(PROGRAM_COLUMNS))})",
               tuple(dump(row.get(c)) if c in _JSON else row.get(c) for c in PROGRAM_COLUMNS))
    advance(tx, LISTING_PROGRAMS)


# @beacon[
#   id=engine-meta-index@upsert_program_policy,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=Upsert only a program row's cached policy columns (Migration 8) without disturbing its root identity, records, registry or counters; the sole SQLite statement behind Meta.seed_program_policy and Meta.upsert_program_policy and never Workflowy-aware.,
# ]
def upsert_program_policy(tx, *, handle: str, core: str | None, kind: str | None,
                          stage_config_handle: str | None, policy_source: str | None,
                          policy_json: dict | None, policy_coverage: str | None,
                          policy_revision: str | None, superseded_root_policy: int,
                          policy_as_of: float | None, policy_last_error: str | None, now: float) -> None:
    tx.execute(
        "INSERT INTO meta_programs(handle, core, kind, stage_config_handle, policy_source, policy_json, "
        "policy_coverage, policy_revision, superseded_root_policy, policy_as_of, policy_last_error, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(handle) DO UPDATE SET "
        "core=COALESCE(excluded.core, meta_programs.core), "
        "kind=COALESCE(excluded.kind, meta_programs.kind), "
        "stage_config_handle=excluded.stage_config_handle, "
        "policy_source=excluded.policy_source, "
        "policy_json=excluded.policy_json, "
        "policy_coverage=excluded.policy_coverage, "
        "policy_revision=excluded.policy_revision, "
        "superseded_root_policy=excluded.superseded_root_policy, "
        "policy_as_of=excluded.policy_as_of, "
        "policy_last_error=excluded.policy_last_error, "
        "updated_at=excluded.updated_at",
        (handle, core, kind, stage_config_handle, policy_source, dump(policy_json), policy_coverage,
         policy_revision, int(bool(superseded_root_policy)), policy_as_of, policy_last_error, now),
    )


def bump(tx, handle: str, now: float) -> None:
    """A program's answer changed: its version moves (``Changes`` and the overview's cards carry it)."""
    tx.execute("UPDATE meta_programs SET version=version+1, updated_at=? WHERE handle=?", (now, handle))
    advance(tx, LISTING_PROGRAMS)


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
    return bool(_read(store, "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)))


def _tenure_row(row) -> dict:
    """One ``seats_tenures`` row in the shape the program/session views read (``program`` mapped from its scope)."""
    item = dict(row)
    scope = str(item.get("scope") or "")
    item["program"] = scope[len("program:"):] if scope.startswith("program:") else None
    item["tenure_state"] = item.get("state")
    return item


def tenures_for(store, program: str) -> list[dict]:
    """One program's Conductor tenures from the seats_tenures authority (W4-A), in number order, read-only."""
    if not _has_table(store, "seats_tenures"):
        return []
    return [_tenure_row(r) for r in _read(
        store, "SELECT * FROM seats_tenures WHERE scope=? AND role='conductor' "
               "ORDER BY (state = 'open') DESC, number, sub_ordinal", (f"program:{program}",))]


def tenures_by_program(store) -> dict[str, list[dict]]:
    """Every program's Conductor tenures grouped by that handle, each in ``tenures_for()``' order, from one read."""
    out: dict[str, list[dict]] = {}
    if not _has_table(store, "seats_tenures"):
        return out
    for r in _read(store, "SELECT * FROM seats_tenures WHERE role='conductor' AND scope LIKE 'program:%' "
                          "ORDER BY scope, (state = 'open') DESC, number, sub_ordinal"):
        item = _tenure_row(r)
        if item.get("program"):
            out.setdefault(item["program"], []).append(item)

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
#   comment=Upsert one indexed leg row and advance BOTH listing witnesses in the caller's meta transaction: a leg's line and number project onto its session rows, so a cached session listing is stale too, never only the program listing.,
# ]
def put_leg(tx, row: dict) -> None:
    """Upsert one leg row; its line/leg project onto its session rows, so both listing witnesses advance."""
    cols = ",".join(LEG_COLUMNS)
    tx.execute(f"INSERT OR REPLACE INTO meta_legs({cols}) VALUES ({','.join('?' * len(LEG_COLUMNS))})",
               tuple(row.get(c) for c in LEG_COLUMNS))
    advance(tx, LISTING_PROGRAMS)
    advance(tx, LISTING_SESSIONS)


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
    """The materialization cursor (``event_id``, ``schema_version``, ``coverage_fingerprint``) or None."""
    rows = _read(store, "SELECT cursor FROM meta_cursors WHERE feed=?", (PROGRAM_SUMMARIES_CURSOR,))
    if not rows or not rows[0]["cursor"]:
        return None
    try:
        value = json.loads(rows[0]["cursor"])
        return {"event_id": int(value["event_id"]), "schema_version": int(value["schema_version"]),
                "coverage_fingerprint": str(value["coverage_fingerprint"])}
    except (TypeError, ValueError, KeyError):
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
        if step.deleted:      # a row a session listing could show left the index
            advance(tx, LISTING_SESSIONS)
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
