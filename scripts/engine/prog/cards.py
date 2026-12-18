"""Retained card prose, typed Owed and record-once card page handles (Unit 5 U5-P7).

Step 2 uses copy-drop-copy and preserves every retained column and Owed owner.
Readers are SQL-only. Every card and Owed mutator enforces one in-transaction
authority gate inside its own prog transaction; first-render page recording
(require_hold=False) checks I-3 caller identity without requiring a seat.
"""
from __future__ import annotations

import math
import re
import time
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Callable

from actors_vocab import format_owed_prefix, normalize_owed_owners
from anchor_ids import parse_handle
from ..state import StateRefused, sessions
from ..store import ProgConflict, ProgInvalidRecord, ProgNotFound, Store

SCHEMA_NAME = "prog.cards"
MIN_WRITER_VERSION = MIN_READER_VERSION = 2
PURPOSE_WHYS = ("initial", "steered", "discovery", "backfill")
RESULT_STATES = ("done", "halted")
OWED_ACTION_KINDS = ("seal_only", "decision", "review", "action", "other")
OWED_STATES = ("open", "done", "withdrawn")
OWED_URGENCIES = ("immediate", "batch")
_CORE = re.compile(r"[A-Za-z0-9]{3,}")
_AP_CHECK = "substr({column}, 1, 4) = '[ap:' AND substr({column}, -1, 1) = ']' AND length({column}) >= 7"
_TABLES = (
    "CREATE TABLE IF NOT EXISTS prog_cards ("
    "program TEXT PRIMARY KEY CHECK(" + _AP_CHECK.format(column="program") + "), "
    "card_ap TEXT CHECK(card_ap IS NULL OR (" + _AP_CHECK.format(column="card_ap") + ")), "
    "purpose_text TEXT, purpose_rev INTEGER CHECK(purpose_rev IS NULL OR purpose_rev >= 1), "
    "purpose_why TEXT CHECK(purpose_why IS NULL OR purpose_why IN ('initial','steered','discovery','backfill')), "
    "purpose_at REAL, purpose_by TEXT, progress_text TEXT, progress_at REAL, progress_by TEXT, "
    "result_state TEXT CHECK(result_state IS NULL OR result_state IN ('done','halted')), result_text TEXT, "
    "result_report_ap TEXT CHECK(result_report_ap IS NULL OR (" + _AP_CHECK.format(column="result_report_ap") + ")), "
    "result_no_report_reason TEXT, result_at REAL, result_by TEXT, "
    "seal_request_why TEXT, seal_request_at REAL, seal_request_by TEXT, "
    "updated_at REAL NOT NULL, version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
    "CHECK((seal_request_why IS NULL AND seal_request_at IS NULL AND seal_request_by IS NULL) OR "
    "(seal_request_why IS NOT NULL AND length(trim(seal_request_why)) > 0 AND seal_request_at IS NOT NULL "
    "AND seal_request_by IS NOT NULL AND length(trim(seal_request_by)) > 0)))",
    "CREATE TABLE IF NOT EXISTS prog_owed ("
    "program TEXT NOT NULL REFERENCES prog_cards(program) ON DELETE CASCADE, "
    "owed_id TEXT NOT NULL CHECK(length(trim(owed_id)) > 0), "
    "action_kind TEXT NOT NULL CHECK(action_kind IN ('seal_only','decision','review','action','other')), "
    "text TEXT NOT NULL CHECK(length(trim(text)) > 0), "
    "state TEXT NOT NULL CHECK(state IN ('open','done','withdrawn')), "
    "urgency TEXT NOT NULL DEFAULT 'batch' CHECK(urgency IN ('immediate','batch')), source_ref TEXT, "
    "created_at REAL NOT NULL, updated_at REAL NOT NULL, version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
    "PRIMARY KEY(program, owed_id))",
    "CREATE INDEX IF NOT EXISTS prog_owed_state_idx ON prog_owed(program, state)",
    "CREATE TABLE IF NOT EXISTS prog_owed_owners (program TEXT NOT NULL, owed_id TEXT NOT NULL, "
    "actor TEXT NOT NULL CHECK(actor IN ('dan','manager','conductor','desk','worker','allocator','watch')), "
    "PRIMARY KEY(program, owed_id, actor), "
    "FOREIGN KEY(program, owed_id) REFERENCES prog_owed(program, owed_id) ON DELETE CASCADE)",
    "CREATE INDEX IF NOT EXISTS prog_owed_owners_actor_idx ON prog_owed_owners(actor, program)",
)
_CARD_COLUMNS = (
    "program, card_ap, purpose_text, purpose_rev, purpose_why, purpose_at, purpose_by, "
    "progress_text, progress_at, progress_by, result_state, result_text, result_report_ap, "
    "result_no_report_reason, result_at, result_by, seal_request_why, seal_request_at, "
    "seal_request_by, updated_at, version"
)
_CARD_COPY = _CARD_COLUMNS.replace(
    "result_state,", "CASE WHEN result_state IN ('done', 'halted') THEN result_state ELSE NULL END,")
CARDS_SCHEMA = (
    # Fresh stores use current columns; v1 stores skip step 1 and copy only retained columns.
    _TABLES,
    (
        "CREATE TABLE prog_cards_copy AS SELECT " + _CARD_COPY + " FROM prog_cards",
        "CREATE TABLE prog_owed_copy AS SELECT * FROM prog_owed",
        "CREATE TABLE prog_owed_owners_copy AS SELECT * FROM prog_owed_owners",
        "DROP TABLE prog_owed_owners", "DROP TABLE prog_owed", "DROP TABLE prog_cards",
        *_TABLES,
        "INSERT INTO prog_cards (" + _CARD_COLUMNS + ") SELECT * FROM prog_cards_copy",
        "INSERT INTO prog_owed SELECT * FROM prog_owed_copy",
        "INSERT INTO prog_owed_owners SELECT * FROM prog_owed_owners_copy",
        "DROP TABLE prog_owed_owners_copy", "DROP TABLE prog_owed_copy", "DROP TABLE prog_cards_copy",
        "DROP TABLE IF EXISTS prog_cards_meta",
    ),
)


def ensure(store: Store) -> int:
    """Apply step 2 and floors 2/2 through the store's schema authority."""
    return store.schema(SCHEMA_NAME, CARDS_SCHEMA, min_writer_version=2, min_reader_version=2)


def anchor_point(value: Any, field: str = "handle") -> str:
    try:
        handle = parse_handle(value)
    except (TypeError, ValueError):
        handle = None
    if handle is None or handle.kind != "ap":
        raise ProgInvalidRecord(f"{field} must be an Anchor Point handle, not {value!r}")
    return handle.canonical


def program_handle(value: Any) -> str:
    if isinstance(value, str) and _CORE.fullmatch(value.strip()):
        return f"[ap:{value.strip().upper()}]"
    return anchor_point(value, "program")


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProgInvalidRecord(f"{field} must be a non-empty string, not {value!r}")
    return value.strip()


def _optional_text(value: Any, field: str) -> str | None:
    return None if value is None else _required_text(value, field)


def _choice(value: Any, field: str, allowed: Sequence) -> str:
    if value not in allowed:
        raise ProgInvalidRecord(f"{field} {value!r} is not one of {', '.join(allowed)}")
    return value


def _optional_choice(value: Any, field: str, allowed: Sequence) -> str | None:
    return None if value is None else _choice(value, field, allowed)


def _optional_positive_int(value: Any, field: str) -> int | None:
    if value is not None and (type(value) is not int or value < 1):
        raise ProgInvalidRecord(f"{field} must be a positive integer, not {value!r}")
    return value


def _optional_epoch(value: Any, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ProgInvalidRecord(f"{field} must be finite epoch seconds, not {value!r}")
    return float(value)


def _positive_limit(value: Any, field: str = "limit") -> int:
    if value is None:
        raise ProgInvalidRecord(f"{field} must be a positive integer")
    return _optional_positive_int(value, field)


def _seal_request_columns(value: Any) -> dict:
    if value is None:
        return dict(seal_request_why=None, seal_request_at=None, seal_request_by=None)
    if not isinstance(value, Mapping) or set(value) != {"why", "at", "by"}:
        raise ProgInvalidRecord("seal_request needs exactly why, at and by")
    why, by = (_required_text(value[k], f"seal_request.{k}") for k in ("why", "by"))
    at = _optional_epoch(value["at"], "seal_request.at")
    if at is None or any(c in value[k] for k in ("why", "by") for c in "\r\n"):
        raise ProgInvalidRecord("seal_request needs a clock and single-line why and by")
    return dict(seal_request_why=why, seal_request_at=at, seal_request_by=by)


def _row(row: Any) -> dict | None:
    return None if row is None else dict(row)


def _open_owners(tx: Any, program: str, owed_id: str) -> list[str]:
    return [r[0] for r in tx.execute(
        "SELECT actor FROM prog_owed_owners WHERE program = ? AND owed_id = ? ORDER BY actor",
        (program, owed_id)).fetchall()]


# @beacon[
#   id=engine-prog@CardsStore,
#   slice_labels=opc-cards-reports,opc-engine,opc-program-core,
#   kind=ast,
#   comment=Own retained card prose and Owed with ONE in-transaction _authorize_write gate across all five mutators (commit_card, upsert_card, put_owed, close_owed, record_card_page(require_hold=True)) admitting program:<P>, role:primary, and settled Option 2.1a active open non-legacy desk-run closure of verified manager/desk-owned Owed items via core sessions.active_desk_run; step 2 preserves Owed owners and raises both floors without migration gates or event writes.,
# ]
class CardsStore:
    """The retained card and Owed writer; Workflowy never supplies its values."""

    def __init__(self, store: Store, *, clock: Callable = time.time):
        self.store, self.clock = store, clock
        ensure(store)

    @staticmethod
    def _card_values(**fields) -> dict:
        values = {}
        text = ("purpose_text", "purpose_by", "progress_text", "progress_by", "result_text",
                "result_no_report_reason", "result_by")
        for key, value in fields.items():
            if key in text:
                values[key] = _optional_text(value, key)
            elif key in ("purpose_at", "progress_at", "result_at"):
                values[key] = _optional_epoch(value, key)
            elif key in ("card_ap", "result_report_ap"):
                values[key] = None if value is None else anchor_point(value, key)
            elif key == "purpose_rev":
                values[key] = _optional_positive_int(value, key)
            elif key == "purpose_why":
                values[key] = _optional_choice(value, key, PURPOSE_WHYS)
            elif key == "result_state":
                values[key] = _optional_choice(value, key, RESULT_STATES)
            elif key == "seal_request":
                values.update(_seal_request_columns(value))
            else:
                raise ProgInvalidRecord(f"unknown card field: {key}")
        return values

    @staticmethod
    def _authorize_write(
        tx: Any,
        handle: str,
        *,
        caller: str | None,
        env: Mapping[str, Any] | None = None,
        desk_run_owed_close_ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Single in-transaction write-authority gate for all five CardsStore mutators."""
        caller_row = sessions.check_caller(tx, caller, env)
        cid = str(caller_row["id"])
        if sessions.holds_program_authority(tx, caller_row, handle, allow_desk_run=False):
            return caller_row
        if desk_run_owed_close_ids and sessions.active_desk_run(tx, caller_row) is not None:
            for owed_id in desk_run_owed_close_ids:
                old = tx.execute(
                    "SELECT 1 FROM prog_owed WHERE program = ? AND owed_id = ?",
                    (handle, owed_id),
                ).fetchone()
                if old is None:
                    raise ProgNotFound(f"no Owed item {handle}/{owed_id}")
                owners = _open_owners(tx, handle, owed_id)
                if not owners or not (set(owners) <= {"manager", "desk"}):
                    raise StateRefused(
                        "no_authority",
                        f"active desk-run {cid} may close only manager/desk-owned Owed items; "
                        f"{handle}/{owed_id} has owners {owners!r}",
                    )
            return caller_row
        suffix = " (nor an eligible active desk-run Owed closure)" if desk_run_owed_close_ids else ""
        raise StateRefused(
            "no_authority",
            f"{cid} holds neither program:{handle} nor role:primary{suffix}",
        )

    @staticmethod
    def check_write_authority(
        store: Store,
        program: str,
        *,
        caller: str | None = None,
        env: Mapping[str, Any] | None = None,
        desk_run_owed_close_ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Read-snapshot preflight executing the exact same _authorize_write gate as Store.write('prog')."""
        handle = program_handle(program)
        with store.read_snapshot() as snap:
            snap_tx = sessions._SnapshotTx(snap)
            return CardsStore._authorize_write(
                snap_tx,
                handle,
                caller=caller,
                env=env,
                desk_run_owed_close_ids=desk_run_owed_close_ids,
            )

    @staticmethod
    def _upsert_card_tx(tx, handle, values, stamp, expected_version):
        old = tx.execute("SELECT version FROM prog_cards WHERE program = ?", (handle,)).fetchone()
        if expected_version is not None and (old is None or old[0] != expected_version):
            raise ProgConflict(f"card version conflict for {handle}: expected {expected_version}")
        if old is None:
            columns = dict(program=handle, **values, updated_at=stamp, version=1)
            tx.execute("INSERT INTO prog_cards (" + ", ".join(columns) + ") VALUES (" +
                       ", ".join("?" for _ in columns) + ")", tuple(columns.values()))
        else:
            assignments = "".join(f"{key} = ?, " for key in values)
            tx.execute(f"UPDATE prog_cards SET {assignments}updated_at = ?, version = version + 1 "
                       "WHERE program = ?", (*values.values(), stamp, handle))
        return CardsStore.project_card(tx.execute(
            "SELECT * FROM prog_cards WHERE program = ?", (handle,)).fetchone())

    def upsert_card(self, program, *, caller=None, env=None, updated_at=None, expected_version=None, **fields):
        """Write supplied columns only; omitted columns retain their stored values."""
        handle = program_handle(program)
        values = self._card_values(**fields)
        stamp = _optional_epoch(self.clock() if updated_at is None else updated_at, "updated_at")
        with self.store.write("prog") as tx:
            self._authorize_write(tx, handle, caller=caller, env=env)
            return self._upsert_card_tx(tx, handle, values, stamp, expected_version)

    def _owed_values(self, owed_id, *, action_kind, text, owners, state="open", urgency="batch",
                     source_ref=None, created_at=None, now=None):
        stamp = _optional_epoch(self.clock() if now is None else now, "now")
        return dict(owed_id=_required_text(owed_id, "owed_id"),
                    action_kind=_choice(action_kind, "action_kind", OWED_ACTION_KINDS),
                    text=_required_text(text, "text"), owners=list(normalize_owed_owners(owners)),
                    state=_choice(state, "state", OWED_STATES), urgency=_choice(urgency, "urgency", OWED_URGENCIES),
                    source_ref=_optional_text(source_ref, "source_ref"), updated_at=stamp,
                    created_at=stamp if created_at is None else _optional_epoch(created_at, "created_at"))

    @staticmethod
    def _put_owed_tx(tx, handle, values, expected_version):
        ident = values["owed_id"]
        old = tx.execute("SELECT * FROM prog_owed WHERE program = ? AND owed_id = ?", (handle, ident)).fetchone()
        if expected_version is not None and (old is None or old["version"] != expected_version):
            raise ProgConflict(f"Owed version conflict for {handle}/{ident}: expected {expected_version}")
        columns = {k: v for k, v in values.items() if k != "owners"}
        if old is None:
            columns = dict(program=handle, **columns, version=1)
            tx.execute("INSERT INTO prog_owed (" + ", ".join(columns) + ") VALUES (" +
                       ", ".join("?" for _ in columns) + ")", tuple(columns.values()))
        else:
            columns.pop("owed_id")
            columns.pop("created_at")
            tx.execute("UPDATE prog_owed SET " + ", ".join(f"{k} = ?" for k in columns) +
                       ", version = version + 1 WHERE program = ? AND owed_id = ?",
                       (*columns.values(), handle, ident))
        tx.execute("DELETE FROM prog_owed_owners WHERE program = ? AND owed_id = ?", (handle, ident))
        for actor in values["owners"]:
            tx.execute("INSERT INTO prog_owed_owners VALUES (?, ?, ?)", (handle, ident, actor))
        result = dict(tx.execute("SELECT * FROM prog_owed WHERE program = ? AND owed_id = ?", (handle, ident)).fetchone())
        return dict(result, owners=list(values["owners"]))

    def put_owed(self, program, owed_id, *, caller=None, env=None, expected_version=None, **fields):
        handle = program_handle(program)
        values = self._owed_values(owed_id, **fields)
        with self.store.write("prog") as tx:
            self._authorize_write(tx, handle, caller=caller, env=env)
            return self._put_owed_tx(tx, handle, values, expected_version)

    @staticmethod
    def _close_owed_tx(tx, handle, ident, state, stamp, expected_version):
        old = tx.execute("SELECT * FROM prog_owed WHERE program = ? AND owed_id = ?", (handle, ident)).fetchone()
        if old is None:
            raise ProgNotFound(f"no Owed item {handle}/{ident}")
        if expected_version is not None and old["version"] != expected_version:
            raise ProgConflict(f"Owed version conflict for {handle}/{ident}: expected {expected_version}")
        tx.execute("UPDATE prog_owed SET state = ?, updated_at = ?, version = version + 1 "
                   "WHERE program = ? AND owed_id = ?", (state, stamp, handle, ident))
        result = dict(tx.execute("SELECT * FROM prog_owed WHERE program = ? AND owed_id = ?", (handle, ident)).fetchone())
        return dict(result, owners=_open_owners(tx, handle, ident))

    def close_owed(self, program, owed_id, *, caller=None, env=None, state="done", now=None, expected_version=None):
        handle = program_handle(program)
        state = _choice(state, "state", ("done", "withdrawn"))
        stamp = _optional_epoch(self.clock() if now is None else now, "now")
        with self.store.write("prog") as tx:
            self._authorize_write(tx, handle, caller=caller, env=env, desk_run_owed_close_ids=(owed_id,))
            return self._close_owed_tx(tx, handle, owed_id, state, stamp, expected_version)

    # @beacon[
    #   id=engine-prog@CardsStore.commit_card,
    #   slice_labels=opc-cards-reports,opc-engine,
    #   kind=ast,
    #   comment=Commit supplied card fields and the Owed plan in one prog transaction through CardsStore._authorize_write (admitting program:<P>, role:primary, and Option 2.1a active desk-run closure of verified manager/desk-owned Owed items when owed_closes is the sole mutation); refusals roll everything back and no Workflowy call runs inside it.,
    # ]
    def commit_card(self, program, *, caller, env=None, clear_open_owed=(), owed_puts=(), owed_closes=(),
                    updated_at=None, expected_version=None, **fields):
        handle = program_handle(program)
        values = self._card_values(**fields)
        stamp = _optional_epoch(self.clock() if updated_at is None else updated_at, "updated_at")
        puts = [(self._owed_values(now=stamp, **{k: v for k, v in p.items() if k != "expected_version"}),
                 p.get("expected_version")) for p in owed_puts]
        is_owed_close_only = (not values and not clear_open_owed and not puts and bool(owed_closes))
        close_ids = [item["owed_id"] for item in owed_closes] if is_owed_close_only else None
        with self.store.write("prog") as tx:
            self._authorize_write(tx, handle, caller=caller, env=env, desk_run_owed_close_ids=close_ids)
            card = self._upsert_card_tx(tx, handle, values, stamp, expected_version)
            for item in clear_open_owed:
                self._close_owed_tx(tx, handle, item["owed_id"], "withdrawn", stamp, item["expected_version"])
            for item, version in puts:
                self._put_owed_tx(tx, handle, item, version)
            for item in owed_closes:
                self._close_owed_tx(tx, handle, item["owed_id"], "done", stamp, item.get("expected_version"))
        return card

    def record_card_page(self, program, page, *, caller, env=None, require_hold=False):
        """Return (recorded handle, wrote it), using the nullable page compare-and-set."""
        handle, page = program_handle(program), anchor_point(page, "card_ap")
        with self.store.write("prog") as tx:
            if require_hold:
                self._authorize_write(tx, handle, caller=caller, env=env)
            elif not (isinstance(caller, str) and caller.startswith("app:")):
                sessions.check_caller(tx, caller, env)
            cursor = tx.execute(
                "INSERT INTO prog_cards(program, card_ap, updated_at, version) VALUES (?, ?, ?, 1) "
                "ON CONFLICT(program) DO UPDATE SET card_ap = excluded.card_ap, updated_at = excluded.updated_at, "
                "version = prog_cards.version + 1 WHERE prog_cards.card_ap IS NULL",
                (handle, page, float(self.clock())))
            recorded = tx.execute("SELECT card_ap FROM prog_cards WHERE program = ?", (handle,)).fetchone()[0]
            return recorded, cursor.rowcount == 1

    @staticmethod
    def project_card(row):
        card = dict(row)
        card["seal_request"] = (None if card["seal_request_why"] is None else
                                dict(why=card["seal_request_why"], at=card["seal_request_at"], by=card["seal_request_by"]))
        return card

    @staticmethod
    def get_card(store, program):
        rows = store.read("SELECT * FROM prog_cards WHERE program = ?", (program_handle(program),))
        return CardsStore.project_card(rows[0]) if rows else None

    @staticmethod
    def list_cards(store, *, limit=20):
        return [CardsStore.project_card(r) for r in store.read(
            "SELECT * FROM prog_cards ORDER BY updated_at DESC, program ASC LIMIT ?", (_positive_limit(limit),))]

    @staticmethod
    def list_owed(store, *, program=None, state=None, actor=None, exclude_action_kinds=(), limit=100):
        where, args = [], []
        if program is not None:
            where.append("o.program = ?")
            args.append(program_handle(program))
        if state is not None:
            where.append("o.state = ?")
            args.append(_choice(state, "state", OWED_STATES))
        if actor is not None:
            where.append("EXISTS (SELECT 1 FROM prog_owed_owners w WHERE w.program = o.program "
                         "AND w.owed_id = o.owed_id AND w.actor = ?)")
            args.append(normalize_owed_owners([actor])[0])
        for action in exclude_action_kinds:
            where.append("o.action_kind != ?")
            args.append(_choice(action, "action_kind", OWED_ACTION_KINDS))
        clause = " WHERE " + " AND ".join(where) if where else ""
        rows = store.read("SELECT o.* FROM prog_owed o" + clause +
                          " ORDER BY o.created_at, o.owed_id LIMIT ?", (*args, _positive_limit(limit)))
        result = []
        for row in rows:
            owners = [r[0] for r in store.read(
                "SELECT actor FROM prog_owed_owners WHERE program = ? AND owed_id = ? ORDER BY actor",
                (row["program"], row["owed_id"]))]
            result.append(dict(row, owners=owners))
        return result

    @staticmethod
    def needs_you_owed(store, program):
        return CardsStore.list_owed(store, program=program, state="open", actor="dan", limit=2**63 - 1)

    @staticmethod
    def render_card_markdown(card, owed_items=(), reports=()):
        """Pure compact prose over explicit retained records."""
        lines = [f"📇 Card · {card['program']}"]
        for key in ("purpose", "progress", "result"):
            if card.get(f"{key}_text") is not None:
                lines.append(f"{key.title()}: {card[f'{key}_text']}")
        if card.get("seal_request"):
            lines.append(f"Seal: {card['seal_request']['why']}")
        lines.append("Owed:")
        lines.extend(f"- {format_owed_prefix(i['owners'])}: {i['text']}" for i in owed_items)
        lines.extend(f"- {r['title']} · {r['report_ap']}" for r in reports)
        return "\n".join(lines) + "\n"
