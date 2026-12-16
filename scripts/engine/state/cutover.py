"""One-time C7 three-stage cutover command (Unit 2 checkpoint 2h, U2-P9, §5.6 step 7).

Runs stages ``7a`` (open + kept schemas) -> ``7b`` (conditional one-time baton publication via built
``oc_baton_publish.publish_batons`` strictly when remaining baton rows > 0, skipping cleanly when == 0
so retries reach 7c with zero journal per T2DEH-1) -> ``7c`` (single atomic ``Store.cutover_write()``
transaction carrying ``programs``/0 ``sessions``/``messages``/``cutover``, dropping every retired table
children-first under ``PRAGMA foreign_keys = ON``, and deleting all 23 retired ``engine_schema`` rows).

Deleted at C7 step 11 after verified activation.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
import time
from typing import Any, Callable

import oc_baton_publish

from ..alloc import schema as alloc_schema
from ..app import schema as app_schema
from ..desk import schema as desk_schema
from ..dev_roots import schema as dev_roots_schema
from ..login import schema as login_schema
from ..mark import schema as mark_schema
from ..neon_gate import schema as neon_gate_schema
from ..operations import schema as operations_schema
from ..optimizer import schema as optimizer_schema
from ..prog import cards as prog_cards, reports as prog_reports, schema as prog_schema
from ..prog.boom import Boom
from ..proxy import schema as proxy_schema
from ..purge import schema as purge_schema
from ..refusals import schema as refusals_schema
from ..relay import schema as relay_schema
from ..seats import forks as seats_forks
from ..snapshots import schema as snapshots_schema
from ..store import SCHEMA_CODE_VERSIONS, Store
from ..supervision import schema as supervision_schema
from ..warm import schema as warm_schema
from . import cohort, schema as state_schema
from .cohort import CutoverRefused
from .process import BOOT_ID_PATH, _read_boot_id

# All 13 kept schemas built through Unit 4 4c-f5 in SCHEMA_CODE_VERSIONS order (excluding 'engine',
# which Store.open applies). Later locked schemas register here in the merge that lands their DDL.
KEPT_SCHEMA_ENSURERS: tuple[tuple[str, Callable[[Store], Any]], ...] = (
    ("state", state_schema.ensure),
    ("seats.forks", seats_forks.ensure),
    ("desk", desk_schema.ensure),
    ("alloc", alloc_schema.ensure),
    ("mark", mark_schema.ensure),
    ("prog.records", prog_schema.ensure),
    ("prog.boom", Boom.ensure),
    ("prog.cards", prog_cards.ensure),
    ("prog.reports", prog_reports.ensure),
    ("relay", relay_schema.ensure),
    ("warm", warm_schema.ensure),
    ("optimizer", optimizer_schema.ensure),
    ("supervision", supervision_schema.ensure),
    ("purge", purge_schema.ensure),
    ("dev_roots", dev_roots_schema.ensure),
    ("snapshots", snapshots_schema.ensure),
    ("login", login_schema.ensure),
    ("app", app_schema.ensure),
    ("refusals", refusals_schema.ensure),
    ("operations", operations_schema.ensure),
    ("neon_gate", neon_gate_schema.ensure),
    ("proxy", proxy_schema.ensure),
)

BATON_TABLES: tuple[str, ...] = (
    "prog_bookkeeping_meta",
    "prog_bookkeeping_reclaim",
    "prog_bookkeeping_rows",
    "prog_conductor_items",
    "prog_conductor_state",
    "prog_ledger_items",
    "prog_operation_journals",
)

REQUIRED_ENGINE_SOURCE_TABLES: tuple[str, ...] = (
    "meta_program_truth",
    "msg_messages",
    "msg_attempts",
)

_CORE_STATE_TABLES: tuple[str, ...] = (
    "programs",
    "sessions",
    "messages",
    "cutover",
)

_MSG_SELF_FK_COLUMNS: tuple[str, ...] = (
    "reply_to",
    "repeats",
    "answered_by",
    "delivered_via",
)

# Children-first drop order under PRAGMA foreign_keys = ON.
RETIRED_DROP_ORDER: tuple[str, ...] = (
    # msg_messages children first, then msg_messages (self-FK columns cleared before drop)
    "msg_attempts",
    "msg_records",
    "msg_handover_obligations",
    "msg_counters",
    "dk_decisions",
    "seats_batch_replies",
    "strand_losses",
    "msg_messages",
    # Baton tables children-first
    "prog_conductor_items",
    "prog_conductor_state",
    "prog_bookkeeping_meta",
    "prog_bookkeeping_reclaim",
    "prog_operation_journals",
    "prog_bookkeeping_rows",
    "prog_ledger_items",
    # meta_*
    "meta_session_closes",
    "meta_cursors",
    "meta_index_meta",
    "meta_legs",
    "meta_program_summaries",
    "meta_programs",
    "meta_sessions",
    "meta_tenures",
    "meta_leg_landings",
    "meta_program_truth",
    "meta_records",
    "meta_retypes",
    # Cut seats_*
    "seats_batches",
    "seats_counters",
    "seats_findings",
    "seats_findings_v4",
    "seats_item_keys",
    "seats_items",
    "seats_duties",
    "seats_coverage",
    "seats_mirror_conflicts",
    "seats_mirror_synced",
    "seats_waits",
    "seats_recoveries",
    "seats_meta",
    "seats_tenures",
    "seats_tenures_new",
    "seats_deliveries",
    # sb_*
    "sb_cursor",
    "sb_switch",
    "sb_actions",
    "sb_commitments",
    "sb_mirror",
    "sb_unsettled_episodes",
    "sb_watches",
    "sb_digest",
    # Remaining dk_*
    "dk_counters",
    "dk_handover_watermarks",
    # Cut desk/relay tables (children first)
    "desk_proxy_answers",
    "desk_proxy_rounds",
    "desk_deliveries",
    "relay_meta",
)

# Registered 12-12 fixture tables dropped explicitly by their registered engine_schema rows (U2-P9:64).
FIXTURE_SCHEMA_TABLES: dict[str, tuple[str, ...]] = {
    "desk.w4e_fixture": ("desk_w4e_idle",),
    "mark.w4e_fixture": ("mark_w4e_idle",),
}

RETIRED_SCHEMA_NAMES: tuple[str, ...] = tuple(
    name for name, (_ver, status) in SCHEMA_CODE_VERSIONS.items() if status == "retired"
)


def default_host_db_path() -> Path:
    """Default location of ``host.sqlite3`` under the user's state directory."""
    return Path.home() / ".local" / "state" / "opencode-companion" / "claude-headless" / "host.sqlite3"


def _count_batons_in_snapshot(snap: Any) -> int:
    present = snap.tables()
    total = 0
    for table in BATON_TABLES:
        if table in present:
            total += int(snap.read(f'SELECT COUNT(*) FROM "{table}"')[0][0])
    return total


def _count_batons_in_tx(tx: Any, present_tables: set[str]) -> int:
    total = 0
    for table in BATON_TABLES:
        if table in present_tables:
            total += int(tx.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
    return total


def count_remaining_baton_rows(db_path_or_store: Path | str | Store) -> int:
    """Count remaining rows across all present baton tables in one closed read-only snapshot."""
    if isinstance(db_path_or_store, Store):
        with db_path_or_store.read_snapshot() as snap:
            return _count_batons_in_snapshot(snap)
    with Store.reader(Path(db_path_or_store).expanduser(), raise_on_stale=True) as reader:
        with reader.read_snapshot() as snap:
            return _count_batons_in_snapshot(snap)


def _check_7a_in_snapshot(snap: Any) -> None:
    cols = {row["name"] for row in snap.read("PRAGMA table_info(engine_schema)")}
    if "min_writer_version" not in cols or "min_reader_version" not in cols:
        raise CutoverRefused("stage_7a_required", "stage_7a_required: engine_schema lacks floor columns")
    rows = {
        row["name"]: row
        for row in snap.read("SELECT name, version, min_writer_version, min_reader_version FROM engine_schema")
    }
    engine_row = rows.get("engine")
    if (
        engine_row is None
        or int(engine_row["version"]) < 10
        or int(engine_row["min_writer_version"]) < 10
        or int(engine_row["min_reader_version"]) < 10
    ):
        raise CutoverRefused(
            "stage_7a_required",
            "stage_7a_required: engine schema version and floors must be >= 10 before stage 7c",
        )
    state_row = rows.get("state")
    if state_row is None or int(state_row["version"]) < 1:
        raise CutoverRefused("stage_7a_required", "stage_7a_required: state schema is not installed")
    present = snap.tables()
    missing_core = [t for t in _CORE_STATE_TABLES if t not in present]
    if missing_core:
        raise CutoverRefused(
            "stage_7a_required",
            f"stage_7a_required: missing core state table(s): {', '.join(missing_core)}",
        )


def _check_7c_preconditions_in_snapshot(snap: Any) -> None:
    _check_7a_in_snapshot(snap)
    remaining_batons = _count_batons_in_snapshot(snap)
    if remaining_batons > 0:
        raise CutoverRefused(
            "baton_rows_remain",
            f"baton_rows_remain: {remaining_batons} baton row(s) still remain; finish stage 7b first",
        )
    present = snap.tables()
    missing_sources = [t for t in REQUIRED_ENGINE_SOURCE_TABLES if t not in present]
    if missing_sources:
        raise CutoverRefused(
            "missing_source_table",
            f"missing_source_table: required 7c source table(s) absent: {', '.join(missing_sources)}",
        )
    if int(snap.read("SELECT COUNT(*) FROM cutover")[0][0]) > 0:
        raise CutoverRefused("cutover_already_applied", "cutover_already_applied: cutover table already has a row")
    programs_n = int(snap.read("SELECT COUNT(*) FROM programs")[0][0])
    messages_n = int(snap.read("SELECT COUNT(*) FROM messages")[0][0])
    if programs_n > 0 or messages_n > 0:
        raise CutoverRefused(
            "cutover_targets_non_empty",
            f"cutover_targets_non_empty: target tables not empty (programs={programs_n}, messages={messages_n})",
        )


def _check_7c_preconditions_in_tx(tx: Any, present_tables: set[str]) -> None:
    remaining_batons = _count_batons_in_tx(tx, present_tables)
    if remaining_batons > 0:
        raise CutoverRefused(
            "baton_rows_remain",
            f"baton_rows_remain: {remaining_batons} baton row(s) still remain; finish stage 7b first",
        )
    missing_sources = [t for t in REQUIRED_ENGINE_SOURCE_TABLES if t not in present_tables]
    if missing_sources:
        raise CutoverRefused(
            "missing_source_table",
            f"missing_source_table: required 7c source table(s) absent: {', '.join(missing_sources)}",
        )
    if int(tx.execute("SELECT COUNT(*) FROM cutover").fetchone()[0]) > 0:
        raise CutoverRefused("cutover_already_applied", "cutover_already_applied: cutover table already has a row")
    programs_n = int(tx.execute("SELECT COUNT(*) FROM programs").fetchone()[0])
    messages_n = int(tx.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
    if programs_n > 0 or messages_n > 0:
        raise CutoverRefused(
            "cutover_targets_non_empty",
            f"cutover_targets_non_empty: target tables not empty (programs={programs_n}, messages={messages_n})",
        )


def apply_7a(db_path: Path | str) -> dict[str, Any]:
    """Stage 7a: open store (engine floor 10/10) and idempotently ensure all registered kept schemas."""
    resolved_db = Path(db_path).expanduser()
    with Store.open(resolved_db, create=True) as store:
        for _name, ensurer in KEPT_SCHEMA_ENSURERS:
            ensurer(store)
        rows = store.read("SELECT name, version, min_writer_version, min_reader_version FROM engine_schema")
        versions = {row["name"]: int(row["version"]) for row in rows}
        engine_row = next(row for row in rows if row["name"] == "engine")
        engine_floors = (int(engine_row["min_writer_version"]), int(engine_row["min_reader_version"]))
    return {
        "stage": "7a",
        "db_path": str(resolved_db),
        "engine_version": versions["engine"],
        "engine_floors": list(engine_floors),
        "kept_schemas": [name for name, _ in KEPT_SCHEMA_ENSURERS],
        "versions": {name: versions[name] for name, _ in KEPT_SCHEMA_ENSURERS},
    }


def apply_7b(
    *,
    db_path: Path | str,
    activation_record: Path | str,
    backups_dir: Path | str,
    client_factory: Callable[[], Any] | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """Standalone stage 7b wrapper over built ``oc_baton_publish.publish_batons`` (outside any write tx)."""
    resolved_db = Path(db_path).expanduser()
    resolved_record = Path(activation_record).expanduser()
    resolved_backups = Path(backups_dir).expanduser()

    oc_baton_publish.check_7a_ready(resolved_db)
    summary = asyncio.run(
        oc_baton_publish.publish_batons(
            db_path=resolved_db,
            activation_record=resolved_record,
            backups_dir=resolved_backups,
            client_factory=client_factory,
            now_fn=now_fn,
        )
    )
    remaining = count_remaining_baton_rows(resolved_db)
    if remaining > 0:
        raise CutoverRefused(
            "baton_rows_remain",
            f"baton_rows_remain: {remaining} baton row(s) still remain after stage 7b publication",
        )
    return summary


def apply_7c(
    *,
    db_path: Path | str,
    host_db_path: Path | str,
    boot_id_path: Path | str = BOOT_ID_PATH,
    now: float | None = None,
) -> dict[str, Any]:
    """Stage 7c: one atomic ``Store.cutover_write()`` carrying cohort, dropping retired tables & 23 schema rows."""
    resolved_db = Path(db_path).expanduser()
    resolved_host = Path(host_db_path).expanduser()
    resolved_boot = Path(boot_id_path)

    boot_id = _read_boot_id(resolved_boot)
    if boot_id is None:
        raise CutoverRefused(
            "boot_id_unreadable",
            f"boot_id_unreadable: cannot read kernel boot_id from {resolved_boot}",
        )

    # Read-only pre-open validation BEFORE Store.open so pre-7a stores are never mutated on out-of-order calls.
    with Store.reader(resolved_db, raise_on_stale=True) as reader:
        with reader.read_snapshot() as snap:
            _check_7c_preconditions_in_snapshot(snap)

    # Validate host.sqlite3 readability and required tables before opening a write transaction.
    cohort.load_completed_receipts(resolved_host)

    ts = float(time.time() if now is None else now)
    with Store.open(resolved_db) as store:
        with store.cutover_write() as tx:
            present_tables = {
                row["name"]
                for row in tx.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            _check_7c_preconditions_in_tx(tx, present_tables)

            carry_stats = cohort.carry_cohort(
                tx,
                host_db_path=resolved_host,
                boot_id=boot_id,
                now=ts,
            )

            # Clear self-FK columns on msg_messages so DROP TABLE succeeds under PRAGMA foreign_keys = ON.
            msg_cols = {
                row["name"]
                for row in tx.execute("PRAGMA table_info(msg_messages)").fetchall()
            }
            clear_cols = [col for col in _MSG_SELF_FK_COLUMNS if col in msg_cols]
            if clear_cols:
                assignments = ", ".join(f'"{col}" = NULL' for col in clear_cols)
                tx.execute(f"UPDATE msg_messages SET {assignments}")

            existing_schemas = {
                row["name"]
                for row in tx.execute("SELECT name FROM engine_schema").fetchall()
            }

            dropped_tables: list[str] = []
            for table in RETIRED_DROP_ORDER:
                if table in present_tables:
                    tx.execute(f'DROP TABLE "{table}"')
                    dropped_tables.append(table)
                    present_tables.remove(table)

            for schema_name, fixture_tables in FIXTURE_SCHEMA_TABLES.items():
                if schema_name in existing_schemas:
                    for table in fixture_tables:
                        if table in present_tables:
                            tx.execute(f'DROP TABLE "{table}"')
                            dropped_tables.append(table)
                            present_tables.remove(table)

            deleted_schema_rows: list[str] = []
            for schema_name in RETIRED_SCHEMA_NAMES:
                cur = tx.execute("DELETE FROM engine_schema WHERE name = ?", (schema_name,))
                if cur.rowcount > 0:
                    deleted_schema_rows.append(schema_name)

    return {
        "stage": "7c",
        "db_path": str(resolved_db),
        "host_db_path": str(resolved_host),
        "boot_id": boot_id,
        "recorded_at": ts,
        **carry_stats,
        "dropped_tables": dropped_tables,
        "deleted_schema_rows": deleted_schema_rows,
    }


def _validate_7b_paths(
    activation_record: Path | str | None,
    backups_dir: Path | str | None,
) -> tuple[Path, Path]:
    if activation_record is None or not str(activation_record).strip():
        raise CutoverRefused(
            "invalid_argument",
            "invalid_argument: --activation-record is required when baton rows remain for stage 7b",
        )
    act_path = Path(activation_record).expanduser()
    if not act_path.stem or act_path.is_dir():
        raise CutoverRefused(
            "invalid_argument",
            f"invalid_argument: --activation-record must name a file with a non-empty stem ({act_path})",
        )
    if not act_path.parent.is_dir():
        raise CutoverRefused(
            "invalid_argument",
            f"invalid_argument: --activation-record parent directory does not exist ({act_path.parent})",
        )
    if backups_dir is not None:
        if not str(backups_dir).strip():
            raise CutoverRefused(
                "invalid_argument",
                "invalid_argument: --backups-dir must be a non-empty directory",
            )
        bkp_path = Path(backups_dir).expanduser()
        if not bkp_path.is_dir():
            raise CutoverRefused(
                "invalid_argument",
                f"invalid_argument: --backups-dir is not an existing directory ({bkp_path})",
            )
    else:
        bkp_path = act_path.parent
    return act_path, bkp_path


# @beacon[
#   id=engine.state.cutover@apply,
#   slice_labels=opc-data-map,opc-stores,
#   kind=ast,
#   comment=One-time C7 three-stage cutover entry point (7a open + 11 kept schemas, 7b conditional baton publish iff remaining baton rows > 0 else skipped_zero_baton_rows without invoking publish_batons, 7c single atomic Store.cutover_write() carry + cutover boot record + FK-ordered drops + 23 retired schema deletions); removed at C7 step 11.,
# ]
def apply(
    *,
    db_path: Path | str,
    host_db_path: Path | str,
    activation_record: Path | str | None = None,
    backups_dir: Path | str | None = None,
    client_factory: Callable[[], Any] | None = None,
    now_fn: Callable[[], datetime] | None = None,
    boot_id_path: Path | str = BOOT_ID_PATH,
) -> dict[str, Any]:
    """Run C7 stages 7a -> (7b iff remaining baton rows > 0) -> 7c with zero journal."""
    resolved_db = Path(db_path).expanduser()
    resolved_host = Path(host_db_path).expanduser()

    r7a = apply_7a(resolved_db)

    remaining = count_remaining_baton_rows(resolved_db)
    if remaining > 0:
        act_path, bkp_path = _validate_7b_paths(activation_record, backups_dir)
        r7b = apply_7b(
            db_path=resolved_db,
            activation_record=act_path,
            backups_dir=bkp_path,
            client_factory=client_factory,
            now_fn=now_fn,
        )
    else:
        r7b = {
            "status": "skipped_zero_baton_rows",
            "remaining_baton_rows": 0,
        }

    ts = now_fn().timestamp() if now_fn is not None else time.time()
    r7c = apply_7c(
        db_path=resolved_db,
        host_db_path=resolved_host,
        boot_id_path=boot_id_path,
        now=ts,
    )
    return {
        "ok": True,
        "7a": r7a,
        "7b": r7b,
        "7c": r7c,
    }
