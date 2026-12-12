"""Program Core's durable record kinds, separate from its rebuildable index.

``meta.records`` is additive and independent of ``meta.index``. Only Program
Core writes these tables, through the Store's existing per-module authorizer.
Reads never create tables or turn unavailable Overlay data into a requirement
for a program to continue.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3
import time
from typing import Any

import nexus_adapter
import record_kinds
from anchor_ids import canonical_ap, own_ap
from nexus_adapter import (NexusAdapterError, parse_archive_export, parse_snapshot_v1, read_archive_export,
                           read_manifest_snapshot, snapshot_identity)
from ..store import RETENTION_DELETE_LIMIT, StoreError
from . import index
from .kinds import RULE_ORDER, classify, evidence, load_kinds, tags_of, title_of


SCHEMA_NAME = "meta.records"
SCHEMA = (
    (
        "CREATE TABLE meta_records("
        "ap TEXT PRIMARY KEY, kind TEXT NOT NULL, list_version INTEGER NOT NULL, "
        "program TEXT, node TEXT, carriers INTEGER, refs TEXT, source TEXT NOT NULL, rule TEXT, "
        "typed_at REAL NOT NULL, typed_by TEXT, created_at REAL, seen_at REAL)",
        "CREATE INDEX meta_records_program ON meta_records(program, kind)",
        "CREATE INDEX meta_records_node ON meta_records(node)",
        "CREATE TABLE meta_retypes(id INTEGER PRIMARY KEY AUTOINCREMENT, ap TEXT NOT NULL, at REAL NOT NULL, "
        "by TEXT NOT NULL, old TEXT, new TEXT NOT NULL, why TEXT)",
    ),
    # 2 · W6-Engine-Typed (L7WER9 rev 6 §6.2, §6.4): the DURABLE side of Meta's typed truth. Both tables live here,
    # beside meta_records/meta_retypes and OUTSIDE index.TABLES, so ``oc.sh meta rebuild`` (index.drop) never erases a
    # company restriction or a completed leg landing; the rebuildable index projects them back onto its own rows.
    (
        "CREATE TABLE IF NOT EXISTS meta_program_truth ("
        "handle TEXT PRIMARY KEY "
        "CHECK(substr(handle,1,4)='[ap:' AND substr(handle,-1,1)=']' AND length(handle)>=7), "
        "core TEXT NOT NULL UNIQUE, "
        "root_id TEXT NULL UNIQUE, "
        "kind TEXT NULL CHECK(kind IS NULL OR kind IN ('quick', 'full')), "
        "sensitivity_class TEXT NOT NULL DEFAULT 'standard' "
        "CHECK(sensitivity_class IN ('standard', 'company_restricted')), "
        "job_ap TEXT NULL "
        "CHECK(job_ap IS NULL OR (substr(job_ap,1,4)='[ap:' AND substr(job_ap,-1,1)=']' AND length(job_ap)>=7)), "
        "card_node_uuid TEXT NULL, "
        "working_notes_uuid TEXT NULL, "
        "skyview_ap TEXT NULL "
        "CHECK(skyview_ap IS NULL OR (substr(skyview_ap,1,4)='[ap:' AND substr(skyview_ap,-1,1)=']' "
        "AND length(skyview_ap)>=7)), "
        "brief_ap TEXT NULL "
        "CHECK(brief_ap IS NULL OR (substr(brief_ap,1,4)='[ap:' AND substr(brief_ap,-1,1)=']' "
        "AND length(brief_ap)>=7)), "
        "project_map_ap TEXT NULL "
        "CHECK(project_map_ap IS NULL OR (substr(project_map_ap,1,4)='[ap:' AND substr(project_map_ap,-1,1)=']' "
        "AND length(project_map_ap)>=7)), "
        "source_commit TEXT NULL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "updated_at REAL NOT NULL)",
        "CREATE INDEX IF NOT EXISTS meta_program_truth_sensitivity "
        "ON meta_program_truth(sensitivity_class) WHERE sensitivity_class = 'company_restricted'",
        "CREATE TABLE IF NOT EXISTS meta_leg_landings ("
        "socket TEXT PRIMARY KEY "
        "CHECK(substr(socket,1,4)='[ap:' AND substr(socket,-1,1)=']' AND length(socket)>=7), "
        "program TEXT NULL, "
        "status TEXT NOT NULL "
        "CHECK(status IN ('dispatched','running','partial','done','continues','abandoned')), "
        "outcome TEXT NULL CHECK(outcome IS NULL OR outcome IN ('done','partial','continues','failed')), "
        "landing_source TEXT NOT NULL "
        "CHECK(landing_source IN ('typed_api','socket_boundary','legacy_heading')), "
        "landing_seq INTEGER NOT NULL DEFAULT 1 CHECK(landing_seq >= 1), "
        "landing_heading_line INTEGER NULL, "
        "landing_heading_text TEXT NULL, "
        "human_ap TEXT NULL, "
        "result_execution_id TEXT NULL, "
        "result_input_uuid TEXT NULL, "
        "reopened_from_execution_id TEXT NULL, "
        "reopened_from_input_uuid TEXT NULL, "
        "reopened_at REAL NULL, "
        "note_revision TEXT NULL, "
        "landed_at REAL NULL, "
        "updated_at REAL NOT NULL)",
        "CREATE INDEX IF NOT EXISTS meta_leg_landings_program ON meta_leg_landings(program) "
        "WHERE program IS NOT NULL",
        "ALTER TABLE meta_records ADD COLUMN lane TEXT NULL "
        "CHECK(lane IS NULL OR lane IN ('program','working_notes','session_dock','standalone'))",
        "ALTER TABLE meta_records ADD COLUMN parent_unit_ap TEXT NULL",
        "ALTER TABLE meta_records ADD COLUMN leg_ordinal INTEGER NULL "
        "CHECK(leg_ordinal IS NULL OR leg_ordinal >= 0)",
        "ALTER TABLE meta_records ADD COLUMN owner_tenure_number INTEGER NULL "
        "CHECK(owner_tenure_number IS NULL OR owner_tenure_number >= 1)",
        "ALTER TABLE meta_records ADD COLUMN consolidation_kind TEXT NULL "
        "CHECK(consolidation_kind IS NULL OR consolidation_kind IN ('final','partial','remediation'))",
        "ALTER TABLE meta_records ADD COLUMN closure_state TEXT NOT NULL DEFAULT 'open' "
        "CHECK(closure_state IN ('open','settled','frozen','superseded'))",
        "ALTER TABLE meta_records ADD COLUMN closure_policy TEXT NULL",
        "ALTER TABLE meta_records ADD COLUMN settled_by_ap TEXT NULL",
        "ALTER TABLE meta_records ADD COLUMN human_ap TEXT NULL",
        "ALTER TABLE meta_records ADD COLUMN refs_json TEXT NOT NULL DEFAULT '[]' "
        "CHECK(json_valid(refs_json) AND json_type(refs_json) = 'array')",
    ),
    # 3 · Historical episode settlement belongs only to durable landing truth, never the rebuildable leg index.
    (
        "ALTER TABLE meta_leg_landings ADD COLUMN episode_settled INTEGER NOT NULL DEFAULT 0 "
        "CHECK(episode_settled IN (0, 1))",
    ),
)
COLUMNS = ("ap", "kind", "list_version", "program", "node", "carriers", "refs", "source", "rule",
           "typed_at", "typed_by", "created_at", "seen_at",
           "lane", "parent_unit_ap", "leg_ordinal", "owner_tenure_number", "consolidation_kind",
           "closure_state", "closure_policy", "settled_by_ap", "human_ap", "refs_json")
TRUTH_COLUMNS = ("handle", "core", "root_id", "kind", "sensitivity_class", "job_ap", "card_node_uuid",
                 "working_notes_uuid", "skyview_ap", "brief_ap", "project_map_ap", "source_commit",
                 "version", "updated_at")
LANDING_COLUMNS = ("socket", "program", "status", "outcome", "landing_source", "landing_seq", "landing_heading_line",
                   "landing_heading_text", "human_ap", "result_execution_id", "result_input_uuid",
                   "reopened_from_execution_id", "reopened_from_input_uuid", "reopened_at", "note_revision",
                   "landed_at", "updated_at", "episode_settled")
LANDING_STATUSES = ("dispatched", "running", "partial", "done", "continues", "abandoned")
LANDING_OUTCOMES = ("done", "partial", "continues", "failed")
LANDING_SOURCES = ("typed_api", "socket_boundary", "legacy_heading")
_CLOSURE_STATES = ("open", "settled", "frozen", "superseded")
_KINDS_WITHOUT_A_VOCABULARY_ENTRY = ("unknown",)


def ensure(store) -> None:
    """Apply the independent schema step through the Store's meta writer."""
    store.schema(SCHEMA_NAME, SCHEMA)


def present(store) -> bool:
    return store.table_exists("meta_records")


def _has_table(source, name: str) -> bool:
    """Whether ``name`` exists on a store, a read snapshot or an open transaction's store: never a write."""
    execute = getattr(source, "execute", None)
    if execute is not None:
        try:
            return execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None
        except sqlite3.Error:
            return False
    try:
        return bool(source is not None and source.table_exists(name))
    except (StoreError, sqlite3.Error, OSError):
        return False


def _rows(source, sql: str, args=()) -> list:
    """One read through a transaction or a store/snapshot, whichever the caller holds."""
    execute = getattr(source, "execute", None)
    if execute is not None:
        return execute(sql, args).fetchall()
    return source.read(sql, args)


def _kinds() -> set[str]:
    """The AP record vocabulary: every word ``config/record_kinds.toml`` names, plus the classifier's ``unknown``."""
    return set(load_kinds().records) | set(_KINDS_WITHOUT_A_VOCABULARY_ENTRY)


def _refs_json(value) -> str:
    """``refs_json`` as a JSON array's text: a list/tuple is dumped, text must already parse as a JSON array."""
    if value is None:
        return "[]"
    if isinstance(value, (list, tuple)):
        return json.dumps(list(value), ensure_ascii=False, sort_keys=True)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            raise ValueError(f"refs_json is not JSON: {value!r}") from None
        if not isinstance(parsed, list):
            raise ValueError(f"refs_json is not a JSON array: {value!r}")
        return value
    raise ValueError(f"refs_json is a list or JSON array text, not {type(value).__name__}")


# @beacon[
#   id=engine-meta-records@put,
#   slice_labels=opc-record-kinds,
#   kind=ast,
#   comment=Commit first AP kind judgments through the caller's meta transaction; every kind is checked against config/record_kinds.toml before any SQL runs (unknown ones are refused with zero rows changed), closure_state defaults open and refs_json defaults [] (a list or an already valid JSON array), and explicit births replace only inference or backfill and never an earlier birth or deliberate retype, with duplicate births reported separately.,
# ]
def put(tx, rows, *, findings=None) -> int:
    """Insert first judgments; births replace guesses, never births or retypes.

    The caller owns ``Store.write('meta')``. ``refs`` in input rows is a mapping
    or None, not JSON text. ``kind`` must be in ``config/record_kinds.toml`` (plus
    ``unknown``); every row is judged before the first statement runs, so an
    unknown kind changes nothing. A second birth is a finding, not a retype. The
    caller can join all judgments to the existing step transaction.
    """
    rows = list(rows)
    allowed = _kinds()
    unknown = sorted({str(row.get("kind")) for row in rows if row.get("kind") not in allowed})
    if unknown:
        raise ValueError(f"unknown record kind: {unknown[0]!r}")
    prepared = []
    for row in rows:
        values = dict(row)
        values["closure_state"] = values.get("closure_state") or "open"
        values["refs_json"] = _refs_json(values.get("refs_json"))
        prepared.append(values)
    count = 0
    for row in prepared:
        if row.get("source") == "birth" and findings is not None:
            prior = tx.execute("SELECT source FROM meta_records WHERE ap=?", (row["ap"],)).fetchone()
            if prior is not None and prior["source"] == "birth":
                findings.append(f"record kinds {row['ap']}: second birth not applied")
        values = tuple(json.dumps(row[c], ensure_ascii=False, sort_keys=True)
                       if c == "refs" and row.get(c) is not None else row.get(c) for c in COLUMNS)
        count += tx.execute(
            f"INSERT INTO meta_records({','.join(COLUMNS)}) VALUES ({','.join('?' for _ in COLUMNS)}) "
            "ON CONFLICT(ap) DO UPDATE SET "
            + ",".join(f"{c}=excluded.{c}" for c in COLUMNS if c != "ap")
            + " WHERE excluded.source='birth' AND meta_records.source IN ('inferred','backfill')",
            values).rowcount
    return count


# @beacon[
#   id=engine-meta-records@program_truth,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Read one program's durable truth row (sensitivity, job and card pointers, source commit, version) from meta_program_truth; a store without the table answers None so an older or read-only store keeps its own reading and never creates one.,
# ]
def program_truth(store_or_tx, handle: str) -> dict | None:
    """The durable ``meta_program_truth`` row for ``handle``, or None; never a write, never an invented default."""
    ap = canonical_ap(handle)
    if ap is None or not _has_table(store_or_tx, "meta_program_truth"):
        return None
    rows = _rows(store_or_tx, "SELECT * FROM meta_program_truth WHERE handle=?", (ap,))
    return dict(rows[0]) if rows else None


# @beacon[
#   id=engine-meta-records@put_program_truth,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Write one durable program truth row inside the caller's meta transaction: the core is derived from the handle when not given, an update bumps version, and an explicit expected_version is a compare-and-set that refuses a stale read with zero writes.,
# ]
def put_program_truth(tx, row, *, expected_version: int | None = None) -> dict:
    """Upsert one durable program truth row inside the caller's transaction; → the stored row."""
    ap = canonical_ap(row.get("handle"))
    if ap is None:
        raise ValueError(f"not an AP handle: {row.get('handle')!r}")
    core = canonical_ap(row.get("core")) or ap
    core = core[4:-1] if core.startswith("[ap:") else core
    prior = tx.execute("SELECT version FROM meta_program_truth WHERE handle=?", (ap,)).fetchone()
    if expected_version is not None and (prior is None or int(prior["version"]) != int(expected_version)):
        raise ValueError(f"{ap} program truth changed under expected version {expected_version}; nothing written")
    values = {
        "handle": ap, "core": core.strip().upper() or ap[4:-1], "root_id": row.get("root_id"),
        "kind": row.get("kind"), "sensitivity_class": row.get("sensitivity_class") or "standard",
        "job_ap": row.get("job_ap"), "card_node_uuid": row.get("card_node_uuid"),
        "working_notes_uuid": row.get("working_notes_uuid"), "skyview_ap": row.get("skyview_ap"),
        "brief_ap": row.get("brief_ap"), "project_map_ap": row.get("project_map_ap"),
        "source_commit": row.get("source_commit"),
        "version": int(prior["version"]) + 1 if prior is not None else int(row.get("version") or 1),
        "updated_at": row.get("updated_at") if row.get("updated_at") is not None else time.time(),
    }
    if values["kind"] not in (None, "quick", "full"):
        raise ValueError(f"kind is one of quick, full or None, not {values['kind']!r}")
    if values["sensitivity_class"] not in ("standard", "company_restricted"):
        raise ValueError(f"unknown sensitivity_class: {values['sensitivity_class']!r}")
    tx.execute(
        f"INSERT INTO meta_program_truth({','.join(TRUTH_COLUMNS)}) "
        f"VALUES ({','.join('?' for _ in TRUTH_COLUMNS)}) "
        "ON CONFLICT(handle) DO UPDATE SET "
        + ",".join(f"{c}=excluded.{c}" for c in TRUTH_COLUMNS if c not in ("handle", "version"))
        + ", version=meta_program_truth.version+1",
        tuple(values[c] for c in TRUTH_COLUMNS))
    return dict(tx.execute("SELECT * FROM meta_program_truth WHERE handle=?", (ap,)).fetchone())


# @beacon[
#   id=engine-meta-records@leg_landing,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Read one socket's durable landing truth (status, outcome, landing source and sequence, heading, episode ids, reopened episode, note revision) from meta_leg_landings; a store without the table answers None so an older or read-only store keeps its own reading.,
# ]
def leg_landing(store_or_tx, socket: str) -> dict | None:
    """The durable ``meta_leg_landings`` row for ``socket``, or None; never a write."""
    ap = canonical_ap(socket)
    if ap is None or not _has_table(store_or_tx, "meta_leg_landings"):
        return None
    rows = _rows(store_or_tx, "SELECT * FROM meta_leg_landings WHERE socket=?", (ap,))
    return dict(rows[0]) if rows else None


# @beacon[
#   id=engine-meta-records@put_leg_landing,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Write durable landing truth in the caller's meta transaction with closed status/outcome/source vocabularies and episode_settled defaulting to 0; the settlement flag lives only here while meta_legs rehydrates its landing projection from this row.,
# ]
def put_leg_landing(tx, row) -> dict:
    """Upsert durable landing truth; an omitted historical settlement flag defaults to 0."""
    socket = canonical_ap(row.get("socket"))
    if socket is None:
        raise ValueError(f"not an AP socket handle: {row.get('socket')!r}")
    status = row.get("status")
    if status not in LANDING_STATUSES:
        raise ValueError(f"status is one of {', '.join(LANDING_STATUSES)}, not {status!r}")
    outcome = row.get("outcome")
    if outcome is not None and outcome not in LANDING_OUTCOMES:
        raise ValueError(f"outcome is one of {', '.join(LANDING_OUTCOMES)} or None, not {outcome!r}")
    source = row.get("landing_source") or "typed_api"
    if source not in LANDING_SOURCES:
        raise ValueError(f"landing_source is one of {', '.join(LANDING_SOURCES)}, not {source!r}")
    values = {
        "socket": socket, "program": canonical_ap(row.get("program")), "status": status, "outcome": outcome,
        "landing_source": source, "landing_seq": int(row.get("landing_seq") or 1),
        "landing_heading_line": row.get("landing_heading_line"),
        "landing_heading_text": row.get("landing_heading_text"), "human_ap": row.get("human_ap"),
        "result_execution_id": row.get("result_execution_id"),
        "result_input_uuid": row.get("result_input_uuid"),
        "reopened_from_execution_id": row.get("reopened_from_execution_id"),
        "reopened_from_input_uuid": row.get("reopened_from_input_uuid"),
        "reopened_at": row.get("reopened_at"), "note_revision": row.get("note_revision"),
        "landed_at": row.get("landed_at"),
        "episode_settled": row.get("episode_settled") or 0,
        "updated_at": row.get("updated_at") if row.get("updated_at") is not None else time.time(),
    }
    tx.execute(
        f"INSERT INTO meta_leg_landings({','.join(LANDING_COLUMNS)}) "
        f"VALUES ({','.join('?' for _ in LANDING_COLUMNS)}) "
        "ON CONFLICT(socket) DO UPDATE SET "
        + ",".join(f"{c}=excluded.{c}" for c in LANDING_COLUMNS if c != "socket"),
        tuple(values[c] for c in LANDING_COLUMNS))
    return dict(tx.execute("SELECT * FROM meta_leg_landings WHERE socket=?", (socket,)).fetchone())


# @beacon[
#   id=engine-meta-records@is_episode_settled,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=The shared NULL-safe historical landing fence: retain a settled done/partial episode until a genuinely later session or input arrives; a missing historical input id compares clocks rather than None against today's input. Explicit reopen and newer Continuation are handled by the existing writers.,
# ]
def is_episode_settled(landing_row: Mapping[str, Any] | None,
                       current_episode: tuple[str, str | None] | None,
                       on_sessions: Sequence[Mapping[str, Any]]) -> bool:
    """Whether durable historical settlement still covers this socket's observed episode."""
    if (not landing_row or int(landing_row.get("episode_settled") or 0) != 1
            or landing_row.get("status") not in ("done", "partial")):
        return False
    if not on_sessions or current_episode is None:
        return True
    settled_at = float(landing_row.get("landed_at") or landing_row.get("updated_at") or 0.0)
    newest = max(on_sessions, key=lambda row: (row.get("created") or 0.0, row.get("id") or ""))
    sid, cur_mid = current_episode
    if (float(newest.get("created") or 0.0) > settled_at
            and newest.get("id") != landing_row.get("result_execution_id")):
        return False
    if landing_row.get("result_input_uuid") is None:
        return not any(float(row.get("created") or 0.0) > settled_at
                       or float(row.get("last_input_at") or 0.0) > settled_at for row in on_sessions)
    return not (sid == landing_row.get("result_execution_id")
                and cur_mid != landing_row["result_input_uuid"]
                and float(newest.get("last_input_at") or 0.0) > settled_at)


# @beacon[
#   id=engine-meta-records@birth_rows,
#   slice_labels=opc-engine,opc-record-kinds,
#   kind=ast,
#   comment=Project accepted journal birth metadata by AP and destination ancestry; known words or derivative source kinds retain birth provenance and unlisted words become unknown, without treating a socket birth as a later Result receipt. Meta.step supplies nodes from its instance-local snapshot cache and indexed root fallback.,
# ]
def birth_rows(store, lines, *, nodes, now, findings) -> list[dict]:
    """Project birth facts only, with no source writes or Workflowy calls."""
    catalog = load_kinds()
    out, pending = [], {}
    for line in lines:
        if line.get("outcome") != "accepted" or not isinstance(line.get("births"), list):
            continue
        for birth in line["births"]:
            try:
                if not isinstance(birth, dict):
                    raise ValueError("birth must be an object")
                ap = canonical_ap(birth.get("ap"))
                if ap is None:
                    continue
                word, refs = birth.get("record_kind"), birth.get("refs")
                if word is not None and (not isinstance(word, str) or not re.fullmatch(r"[a-z][a-z0-9_]{1,31}", word)):
                    raise ValueError("malformed record_kind")
                if refs is not None and (not isinstance(refs, dict) or
                                         any(not isinstance(k, str) or not isinstance(v, str) for k, v in refs.items())):
                    raise ValueError("refs must be an object of strings")
                if word is not None:
                    kind, rule = (word, "birth") if word in catalog.records else ("unknown", f"birth:{word}")
                else:
                    source_ap = canonical_ap(birth.get("derived_from"))
                    source = pending.get(source_ap) or record(store, source_ap)
                    if source is None:
                        continue
                    kind, rule = source["kind"], "derived"
                ancestry = line.get("parent_ancestors") if "parent_ancestors" in line else line.get("ancestors")
                chain = [nodes[uid] for uid in reversed(ancestry or []) if uid in nodes]
                program = classify({}, chain, catalog=catalog)["program"]
                row = {"ap": ap, "kind": kind, "list_version": catalog.list_version, "program": program,
                       "node": birth.get("node"), "carriers": 1, "refs": refs, "source": "birth", "rule": rule,
                       "typed_at": now, "typed_by": json.dumps(line["caller"], ensure_ascii=False, sort_keys=True)
                       if isinstance(line.get("caller"), dict) else line.get("caller"),
                       "created_at": _epoch(line.get("t")), "seen_at": now}
                out.append(row)
                # A repeated birth cannot become the source of a later derivative.
                held = record(store, ap)
                pending.setdefault(ap, held if held and held["source"] in ("birth", "retype") else row)
            except (ValueError, TypeError, KeyError) as error:
                findings.append(f"record kinds birth unreadable: {error}")
    return out


def _row(value, *, catalog=None) -> dict:
    row = dict(value)
    row["refs"] = json.loads(row["refs"]) if row["refs"] else None
    row["family"] = record_kinds.family_of(row["kind"], catalog=catalog)
    return row


def _read(store, where="", args=()) -> list[dict]:
    """Unavailable Overlay data supplies no stored answer; never a read write."""
    try:
        if store is None or not present(store):
            return []
        catalog = record_kinds.catalog()
        return [_row(row, catalog=catalog)
                for row in store.read("SELECT * FROM meta_records" + where + " ORDER BY ap", args)]
    except (StoreError, sqlite3.Error, OSError, ValueError, KeyError):
        return []


# @beacon[
#   id=engine-meta-records@record,
#   slice_labels=opc-engine,opc-record-kinds,
#   kind=ast,
#   comment=Read one stored kind by canonical AP with its family and provenance; missing or unreadable Overlay data returns no stored answer so the caller retains its own Workflowy reading.,
# ]
def record(store, ap) -> dict | None:
    """The SQL row plus ``family`` and decoded ``refs``, or None; never inferred."""
    ap = canonical_ap(ap)
    rows = _read(store, " WHERE ap=?", (ap,)) if ap else []
    return rows[0] if rows else None


def kinds_of(store, aps) -> dict | None:
    """``{ap: kind}`` for the stored rows among ``aps`` (canonical handles), in one read per 500; an AP with no row is
    absent. None when no stored answer is available (no store, no table, or an unreadable one): the caller then keeps its
    own reading. Never a write, never a judgment."""
    try:
        if store is None or not present(store):
            return None
        wanted = [ap for ap in dict.fromkeys(canonical_ap(a) for a in aps or ()) if ap]
        out = {}
        for at in range(0, len(wanted), 500):
            chunk = wanted[at:at + 500]
            out.update((row["ap"], row["kind"]) for row in store.read(
                f"SELECT ap, kind FROM meta_records WHERE ap IN ({','.join('?' * len(chunk))})", tuple(chunk)))
        return out
    except (StoreError, sqlite3.Error, OSError, ValueError, KeyError):
        return None


# @beacon[
#   id=engine-meta-records@records,
#   slice_labels=opc-engine,opc-record-kinds,
#   kind=ast,
#   comment=List a program's stored record kinds in AP order with an optional kind filter; no program lists all records and an unavailable store lists no stored answers without classifying or writing.,
# ]
def records(store, program=None, kind=None) -> list[dict]:
    """Stored rows only; readers fall back to their own reading when absent."""
    where, args = [], []
    if program is not None:
        program = canonical_ap(program)
        if program is None:
            return []
        where.append("program=?")
        args.append(program)
    if kind is not None:
        where.append("kind=?")
        args.append(kind)
    return _read(store, " WHERE " + " AND ".join(where) if where else "", args)


# @beacon[
#   id=engine-meta-records@unknown,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=List stored unknown records for one program or every program without re-judging them; an unavailable store supplies no stored answers.,
# ]
def unknown(store, program=None) -> list[dict]:
    """The explicit ``unknown`` rows, not a fresh guess about untyped nodes."""
    return records(store, program, "unknown")


# @beacon[
#   id=engine-meta-records@retype,
#   slice_labels=opc-engine,opc-record-kinds,
#   kind=ast,
#   comment=Intentionally type or retype one AP and append its actor reason and old and new kind in the same meta transaction; preserve placement references and carrier facts with no confirmation step.,
# ]
def retype(store, ap, kind, by, why) -> dict:
    """Update one row and append one history row atomically; an untyped AP has old=None."""
    ap = canonical_ap(ap)
    if ap is None:
        raise ValueError("not an AP handle")
    catalog = load_kinds()
    if kind not in catalog.records:
        raise ValueError(f"not a record kind: {kind}")
    ensure(store)
    now = time.time()
    with store.write("meta") as tx:
        old = tx.execute("SELECT kind FROM meta_records WHERE ap=?", (ap,)).fetchone()
        tx.execute("INSERT INTO meta_records(ap,kind,list_version,source,typed_at,typed_by) VALUES (?,?,?,?,?,?) "
                   "ON CONFLICT(ap) DO UPDATE SET kind=excluded.kind, list_version=excluded.list_version, "
                   "source=excluded.source, rule=NULL, typed_at=excluded.typed_at, typed_by=excluded.typed_by",
                   (ap, kind, catalog.list_version, "retype", now, by))
        tx.execute("INSERT INTO meta_retypes(ap,at,by,old,new,why) VALUES (?,?,?,?,?,?)",
                   (ap, now, by, old["kind"] if old else None, kind, why))
        answer = _row(tx.execute("SELECT * FROM meta_records WHERE ap=?", (ap,)).fetchone())
    return answer


# @beacon[
#   id=engine-meta-records@read_snapshot,
#   slice_labels=opc-engine,opc-record-kinds,
#   kind=ast,
#   comment=Read the explicit or daemon manifest-named nodes snapshot through nexus_adapter's one strict decoder, without a daemon call or a source write, and return its path and nodes. The default path reads the manifest-named v1 snapshot; Meta shares one instance-local cache across births and hourly kinds cycles, a cache hit costs one stat and zero JSON decodes, and a miss releases the old list before parsing, so only one copy is ever resident (the 275 MiB RSS bound).,
# ]
def read_snapshot(snapshot=None, *, _cache: dict | None = None) -> tuple[Path, list]:
    """Return ``(path, nodes)`` through the one strict NEXUS decoder.

    ``snapshot is None`` reads the daemon's manifest-named v1 snapshot. Meta alone supplies its private one-entry
    cache: a hit costs one stat and no decode; a miss releases the old nodes before parsing, and a file that changes
    during the read is returned but not cached, just as a direct read may observe the file before a concurrent
    replacement.
    """
    cache = _cache if _cache is not None else {}
    if snapshot is None:
        runtime = nexus_adapter.runtime_path()
        if runtime is None:
            raise FileNotFoundError("no daemon runtime found")
        manifest, snap = read_manifest_snapshot(runtime, cache=cache)
        return snap.source_path or manifest.snapshot_path, snap.nodes
    path = Path(snapshot)
    try:
        identity = snapshot_identity(path)
    except FileNotFoundError as error:
        raise NexusAdapterError("missing", f"no snapshot at {path}") from error
    except OSError as error:
        raise NexusAdapterError("unreadable", f"cannot stat {path}: {error}") from error
    if _cache is not None and cache.get("identity") == identity and isinstance(cache.get("nodes"), list):
        return path, cache["nodes"]
    cache.clear()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as error:
        raise NexusAdapterError("missing", f"no snapshot at {path}") from error
    except OSError as error:
        raise NexusAdapterError("unreadable", f"cannot read {path}: {error}") from error
    except UnicodeError as error:
        raise NexusAdapterError("malformed", f"{path}: not UTF-8: {error}") from error
    except ValueError as error:
        raise NexusAdapterError("malformed", f"{path}: not JSON: {error}") from error
    if isinstance(data, dict) and "archive" in data:
        nodes = parse_archive_export(data, source_path=path).nodes
    elif isinstance(data, dict) and "snapshot_schema_version" in data:
        nodes = parse_snapshot_v1(data, source_path=path).nodes
    else:
        raise NexusAdapterError("invalid_snapshot_envelope", f"{path}: unrecognized snapshot/export envelope")
    if _cache is not None:
        try:
            if snapshot_identity(path) == identity:
                cache.update(identity=identity, nodes=nodes)
        except OSError:
            pass  # the successful read remains usable; a later call checks the path again.
    return path, nodes


def _ancestors(row, nodes):
    """Walk real parent links nearest first, without a depth cap or a cycle loop."""
    seen = {row["id"]}
    parent = row.get("parent_id")
    while parent in nodes and parent not in seen:
        seen.add(parent)
        row = nodes[parent]
        yield row
        parent = row.get("parent_id")


def _program_hints(nodes, exports, errors):
    """Reuse recorded cut identity, not a second placement inference or a filename guess."""
    from oc_archive_cut import ledger_read
    hints = defaultdict(set)
    root_tag = record_kinds.program_root_tag()
    try:
        for event in ledger_read():
            program = canonical_ap(event.get("program"))
            if not program:
                root = nodes.get(event.get("root"), {})
                program = own_ap(root.get("name")) if root_tag in tags_of(root) else None
            if not program:
                continue
            keys = [event.get("dock"), *(event.get("frozen_roots") or ()),
                    *(item.get("root") for item in event.get("placements") or () if isinstance(item, dict))]
            for key in keys:
                if key:
                    hints[key].add(program)
    except (OSError, ValueError) as error:
        errors.append(f"cut ledger: {error}")
    moved = re.compile(r"^Moved out of (\[ap:[a-z0-9]{3,}\])(?=\s|$)", re.I)
    named = re.compile(r"(?:\bprogram\s*[:·]\s*|\bearlier record (?:of|for)\s+)(\[ap:[a-z0-9]{3,}\])", re.I)
    for key, row in nodes.items():
        # This is the existing earlier-record Dock's own provenance sentence,
        # not an arbitrary citation in a worker's instructions.
        if "earlier record" in title_of(row).lower():
            match = moved.match(str(row.get("note") or ""))
            if match:
                hints[key].add(canonical_ap(match[1]))
            for match in named.finditer(str(row.get("name") or "")):
                hints[key].add(canonical_ap(match[1]))
    for header, roots in exports:
        values = {canonical_ap(header.get(key)) for key in ("program", "program_ap")}
        values.discard(None)
        for match in named.finditer(str(header.get("name") or "")):
            values.add(canonical_ap(match[1]))
        for root in roots:
            hints[root].update(values)
    return hints


def _epoch(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number / 1000 if number > 1e11 else number
    except (ValueError, TypeError):
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).timestamp()
        except ValueError:
            return None


# @beacon[
#   id=engine-meta-records@backfill_kinds,
#   slice_labels=opc-engine,opc-record-kinds,
#   kind=ast,
#   comment=Type absent APs once from a snapshot or already-read nodes and optional archives; agreeing carriers keep their kind and program with the earliest deciding rule but no chosen UUID; source is provenance only and dry runs never write. Writes commit in bounded 500-row transactions (or return remaining rows past write_limit for stepped hourly passes).,
# ]
def backfill_kinds(store, *, snapshot=None, archives=True, source="backfill", dry_run=False,
                   write_limit: int | None = None) -> dict:
    """One corpus pass, with a complete report and no source mutations.

    Repeated exports of one UUID are one carrier. Agreeing observations keep the
    kind and program with the earliest rule in RULE_ORDER, never a chosen UUID.
    Disagreement stays unknown. Existing APs are skipped before classification,
    including stored unknowns.
    """
    started, now = time.monotonic(), time.time()
    catalog = load_kinds()
    root_tag = record_kinds.program_root_tag()
    report = {"dry_run": dry_run, "source": source, "list_version": catalog.list_version, "snapshot": None, "archives": {},
              "live": {}, "counts": {}, "families": {}, "rules": {}, "planned": 0, "inserted": 0, "skipped": 0,
              "duplicates": [], "unknowns": [], "tag_findings": [], "outside_evidence": {"total": 0, "recovered": 0,
              "without_program": 0}, "errors": []}
    try:
        if isinstance(snapshot, list):
            live = snapshot
        else:
            path, live = read_snapshot(snapshot)
            report["snapshot"] = str(path)
    except (OSError, ValueError) as error:
        report["errors"].append(str(error))
        return {**report, "elapsed_seconds": time.monotonic() - started}
    if archives is True or archives is None:
        from oc_history_settings import load
        archives = Path(load().library_dir) / "workflowy"
    archives = Path(archives) if archives is not False else None
    nodes = {row["id"]: row for row in live}
    live_ids = set(nodes)
    observations = [(row, "live") for row in live if own_ap(row.get("name"))]
    archive_files = archive_nodes = archive_aps = 0
    exports = []
    try:
        paths = sorted(archives.glob("*.json")) if archives is not None and archives.is_dir() else []
        if archives is not None and not archives.is_dir():
            report["errors"].append(f"archives directory not found: {archives}")
        for path in paths:
            try:
                exported = read_archive_export(path)
                header, rows = exported.archive, exported.nodes
            except (OSError, ValueError) as error:
                report["errors"].append(str(error))
                continue
            archive_files += 1
            archive_nodes += len(rows)
            local_ids = {row["id"] for row in rows}
            exports.append((header, header.get("root_ids") or
                            [row["id"] for row in rows if row.get("parent_id") not in local_ids]))
            for row in rows:
                nodes.setdefault(row["id"], row)
                if own_ap(row.get("name")):
                    archive_aps += 1
                    observations.append((row, "archive"))
    except OSError as error:
        report["errors"].append(str(error))
    hints = _program_hints(nodes, exports, report["errors"])
    live_ap = {own_ap(row.get("name")) for row in live}
    live_ap.discard(None)
    archive_ap = {own_ap(row.get("name")) for row, origin in observations if origin == "archive"}
    archive_ids = {row["id"] for row, origin in observations if origin == "archive"}
    report["live"] = {"nodes": len(live), "ap_bearing": sum(own_ap(row.get("name")) is not None for row in live),
                      "distinct_aps": len(live_ap), "kinds": {}, "rules": {}, "program_kinds": {},
                      "program_ap_bearing": 0, "program_without_ap": 0}
    report["archives"] = {"enabled": archives is not None, "directory": str(archives) if archives else None,
                          "files": archive_files, "nodes": archive_nodes,
                          "ap_bearing": archive_aps, "distinct_aps": len(archive_ap),
                          "distinct_carriers": len(archive_ids), "also_live": sorted(live_ap & archive_ap)}
    # Read the durable key set once. No schema call on this path, including a dry run.
    try:
        known = {row["ap"] for row in store.read("SELECT ap FROM meta_records")} if store and present(store) else set()
    except (StoreError, sqlite3.Error, OSError) as error:
        report["errors"].append(f"stored record keys: {error}")
        return {**report, "elapsed_seconds": time.monotonic() - started}
    groups = defaultdict(list)
    for row, origin in observations:
        groups[own_ap(row.get("name"))].append((row, origin))
    live_counts, live_rules, program_counts = Counter(), Counter(), Counter()
    counts, families, rules = Counter(), Counter(), Counter()
    pending = []
    for ap, versions in sorted(groups.items()):
        if ap in known:
            report["skipped"] += 1
            continue
        decisions, outside, recovered = [], False, False
        for row, origin in versions:
            chain = list(_ancestors(row, nodes))
            answer = classify(row, chain, catalog=catalog)
            in_program = any(root_tag in tags_of(item) for item in (row, *chain))
            if not in_program and answer["rule"] in RULE_ORDER[:4]:
                outside = True
                for parent in (row, *chain):
                    owners = hints.get(parent["id"], set())
                    if owners:
                        answer["program"] = next(iter(owners)) if len(owners) == 1 else None
                        recovered |= answer["program"] is not None
                        break
            decisions.append(answer)
            if origin == "live":
                live_counts[answer["kind"]] += 1
                live_rules[answer["rule"] or "none"] += 1
                if in_program:
                    program_counts[answer["kind"]] += 1
            if "tag" in (votes := evidence(row, catalog)):
                if any(value != votes["tag"] for key, value in votes.items() if key != "tag"):
                    report["tag_findings"].append({"ap": ap, "uuid": row["id"], "name": row["name"],
                                                   "source": origin, "votes": votes})
        signatures = {(d["kind"], d["program"]) for d in decisions}
        if len(signatures) == 1:
            kind, program = signatures.pop()
            rule = next((r for r in RULE_ORDER if any(d["rule"] == r for d in decisions)), None)
        else:
            kind, program, rule = "unknown", None, None
        family = catalog.records[kind]["family"]
        carriers = {row["id"] for row, _ in versions if row["id"] in live_ids}
        all_ids = {row["id"] for row, _ in versions}
        if len(all_ids) > 1:
            report["duplicates"].append({"ap": ap, "live_carriers": len(carriers),
                                         "carriers": sorted(all_ids), "kind": kind, "program": program})
        if outside:
            report["outside_evidence"]["total"] += 1
            report["outside_evidence"]["recovered" if recovered and program else "without_program"] += 1
        if kind == "unknown":
            report["unknowns"].append({"ap": ap, "titles": sorted({row["name"] for row, _ in versions}),
                                       "program": program, "carriers": sorted(all_ids)})
        created = {_epoch(row.get("createdAt", row.get("created"))) for row, _ in versions}
        pending.append({"ap": ap, "kind": kind, "list_version": catalog.list_version, "program": program,
                        "node": next(iter(carriers)) if len(carriers) == 1 else None, "carriers": len(carriers),
                        "refs": None, "source": source, "rule": rule, "typed_at": now, "typed_by": None,
                        "created_at": created.pop() if len(created) == 1 else None, "seen_at": now})
        counts[kind] += 1
        families[family] += 1
        rules[rule or "none"] += 1
    # The AP-less nodes stay untyped, but count them for the census comparison.
    for row in live:
        if not own_ap(row.get("name")) and any(root_tag in tags_of(item)
                                              for item in (row, *_ancestors(row, nodes))):
            report["live"]["program_without_ap"] += 1
    report["live"].update(kinds=dict(live_counts), rules=dict(live_rules), program_kinds=dict(program_counts),
                          program_ap_bearing=sum(program_counts.values()))
    report.update(counts={kind: counts[kind] for kind in catalog.records}, families=dict(families), rules=dict(rules),
                  planned=len(pending))
    if not dry_run:
        ensure(store)
        if write_limit is not None:
            first, rest = pending[:write_limit], pending[write_limit:]
            with store.write("meta") as tx:
                report["inserted"] = put(tx, first)
            report["remaining"] = rest
        else:
            inserted = 0
            for at in range(0, len(pending), RETENTION_DELETE_LIMIT):
                with store.write("meta") as tx:
                    inserted += put(tx, pending[at:at + RETENTION_DELETE_LIMIT])
            report["inserted"] = inserted
    report["elapsed_seconds"] = time.monotonic() - started
    return report


def put_kinds_step(store, rows: list[dict]) -> int:
    """Commit one bounded batch of inferred kind rows in a single ``meta`` transaction."""
    if not rows:
        return 0
    ensure(store)
    with store.write("meta") as tx:
        return put(tx, rows)


def carrier_map(nodes) -> dict[str, list[dict]]:
    """Compact ``{ap: [{id, name}, ...]}`` built once from a snapshot's nodes so stepped carrier reconciliation
    reuses one snapshot through ``anchor_ids.lookup_ap`` without holding full node dicts or notes."""
    from collections.abc import Mapping

    from anchor_ids import own_ap

    by_ap: dict[str, list[dict]] = {}
    for node in nodes.values() if isinstance(nodes, Mapping) else nodes:
        name = node.get("name") or node.get("nm")
        ap = own_ap(name)
        if ap is not None:
            uuid = node.get("id") or node.get("uuid")
            by_ap.setdefault(ap, []).append({"id": uuid, "name": name or ""})
    return by_ap


def reconcile_carriers_step(store, carriers: dict[str, list[dict]], *, now=None,
                            after: str | None = None,
                            limit: int = RETENTION_DELETE_LIMIT) -> tuple[int, str | None, bool]:
    """Update at most ``limit`` ``meta_records`` rows in ``ap`` primary-key order from a compact ``carrier_map``
    via ``anchor_ids.lookup_ap``, in one ``BEGIN IMMEDIATE`` transaction. Returns ``(updated, next_after, exhausted)``."""
    from anchor_ids import lookup_ap

    if not present(store):
        return 0, None, True
    now = time.time() if now is None else now
    with store.write("meta") as tx:
        rows = (tx.execute("SELECT ap FROM meta_records ORDER BY ap LIMIT ?", (limit + 1,)).fetchall()
                if after is None else
                tx.execute("SELECT ap FROM meta_records WHERE ap > ? ORDER BY ap LIMIT ?", (after, limit + 1)).fetchall())
        exhausted = len(rows) <= limit
        batch = rows[:limit]
        if not batch:
            return 0, None, True
        updates = []
        for row in batch:
            ap = row["ap"]
            found = lookup_ap(ap, carriers.get(ap, ()))
            count = found["match_count"]
            node = found["candidates"][0]["uuid"] if count == 1 else None
            updates.append((count, node, now, ap))
        tx.executemany("UPDATE meta_records SET carriers=?, node=?, seen_at=? WHERE ap=?", updates)
    return len(updates), None if exhausted else batch[-1]["ap"], exhausted


# @beacon[
#   id=engine-meta-records@reconcile_carriers,
#   slice_labels=opc-engine,opc-record-kinds,
#   kind=ast,
#   comment=Recount every typed AP's live UUID carriers from the hourly pass's shared nodes snapshot via carrier_map and bounded 500-row ap-keyed transactions (reconcile_carriers_step); updates only carriers, node and seen_at through the meta writer with no chosen duplicate carrier and no new kind judgment.,
# ]
def reconcile_carriers(store, nodes, *, now=None, limit: int = RETENTION_DELETE_LIMIT) -> int:
    """Reconcile live placement only; ``nodes`` is the backfill's already read snapshot.

    Builds ``carrier_map(nodes)`` once and drains ``reconcile_carriers_step`` in bounded 500-row ``ap``-ordered
    transactions so no single write holds the engine store for the whole table.
    """
    if not present(store):
        return 0
    now = time.time() if now is None else now
    carriers = carrier_map(nodes)
    total, after = 0, None
    while True:
        updated, after, exhausted = reconcile_carriers_step(store, carriers, now=now, after=after, limit=limit)
        total += updated
        if exhausted:
            break
    return total
