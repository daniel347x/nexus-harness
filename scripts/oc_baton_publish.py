"""One-time C7 step 7b attended baton publisher (Unit 5 U5-P9): ``oc.sh baton_publish [--apply]``.

Publishes every remaining SQLite engine baton (the seven retired ``prog.bookkeeping`` and ``prog.rows`` tables)
to its Workflowy ConductorState page once before C7 step 7c drops those seven tables:

1. Verifies C7 stage 7a is done (``engine`` floors raised and ``state`` present in ``engine_schema``) on a
   read-only ``Store.reader()`` BEFORE ever calling ``Store.open()`` so this script never raises a floor itself.
2. Loads all remaining rows of present baton tables in ONE short closed ``read_snapshot()`` (determined solely
   from ``engine_schema``; refuses ``no_baton_rows`` under ``--apply`` when zero rows remain).
3. Strictly outside any store transaction, renders each program's baton whole with zero truncation, writes one
   plain timestamped JSON dump (exclusive create; a re-run never overwrites an earlier dump), hashes the exact
   written bytes, and records path + SHA-256 in ``--activation-record`` BEFORE any Workflowy page write.
4. Program by program, strictly outside any store transaction for NEXUS calls and readback:
   - ``page_shared`` (handle named by >1 program in the dump): keeps all naming programs' rows, names them, continues;
   - missing handle (blank/null handle or no ``prog_conductor_state`` row): preserved in dump, named, zero NEXUS
     calls, re-checked and deleted in one short ``Store.write("prog")`` transaction;
   - unique handle: reads the page once via ``node.read`` (``page_read_failed`` keeps rows and continues); if the
     title's ``ConductorState · v‹N›`` is later than ``prog_conductor_state.version``, writes nothing, runs the same
     re-check and delete, and names ``page_newer_than_row`` with both versions; otherwise writes whole via ordinary
     ``node.edit`` (part 1) + ``node.append_note(..., separator="")`` (remaining parts), reads back via ``node.read``,
     compares byte for byte; on equality opens one short ``Store.write("prog")`` transaction that re-checks that
     program's raw rows value for value (``rows_changed_since_export`` refuses without deleting) and deletes in
     FK-safe order; on mismatch, refusal, or error keeps that program's rows, names it, and continues.
5. Clears global ``prog_bookkeeping_meta`` and orphan ``prog_bookkeeping_reclaim`` rows only after zero
   per-program rows remain and their raw rows match the dump. Re-running is the whole crash and retry rule.

Removed at C7 step 11 with the other one-time cutover code.
"""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from typing import Any, Callable

import yaml

from anchor_ids import try_parse_handle
from engine.store import SCHEMA_CODE_VERSIONS, StaleBuildError, Store, StoreError, default_path
from oc_seal import unframe_note_read
from workflowy_invocation import WorkflowyToolError, tool_error

BOOKKEEPING_SCHEMA_NAME = "prog.bookkeeping"
ROWS_SCHEMA_NAME = "prog.rows"
BOOKKEEPING_TABLES: tuple[str, ...] = (
    "prog_bookkeeping_meta",
    "prog_conductor_state",
    "prog_conductor_items",
    "prog_operation_journals",
    "prog_bookkeeping_reclaim",
)
ROWS_TABLES: tuple[str, ...] = (
    "prog_bookkeeping_rows",
    "prog_ledger_items",
)
BATON_TABLES: tuple[str, ...] = (*BOOKKEEPING_TABLES, *ROWS_TABLES)
PER_PROGRAM_TABLES: tuple[str, ...] = (
    "prog_conductor_state",
    "prog_conductor_items",
    "prog_operation_journals",
    "prog_bookkeeping_reclaim",
    "prog_bookkeeping_rows",
    "prog_ledger_items",
)
DEFAULT_PART_MAX_BYTES = 32768


class BatonPublishRefused(RuntimeError):
    """Typed refusal before any publication work begins (exit 2)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ProgramBaton:
    """One program's raw rows across all per-program baton tables and its normalized state handle."""

    program: str
    raw_state_handle: str | None
    normalized_handle: str | None
    raw_rows: dict[str, list[dict[str, Any]]]
    dumped_journal_keys: frozenset[str]
    page_shared: bool
    shared_with: tuple[str, ...]


@dataclass(frozen=True)
class BatonSnapshot:
    """Immutable in-memory copy loaded from ONE closed ``read_snapshot()``."""

    present_families: frozenset[str]
    programs: tuple[ProgramBaton, ...]
    bookkeeping_meta: tuple[dict[str, Any], ...]
    orphan_reclaim: tuple[dict[str, Any], ...]
    shared_handles: dict[str, tuple[str, ...]]
    total_rows: int


# ------------------------------------------------------------------------------ strict decoding & value checks


def _strict_json_object(value: Any, what: str) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return deepcopy(dict(value))
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as error:
            raise ValueError(f"{what} is not valid JSON: {error}") from None
        if not isinstance(parsed, dict):
            raise ValueError(f"{what} must decode to a JSON object, not {type(parsed).__name__}")
        return parsed
    raise ValueError(f"{what} must be a JSON object or string, not {type(value).__name__}")


def _strict_optional_json_object(value: Any, what: str) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        return deepcopy(dict(value))
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as error:
            raise ValueError(f"{what} is not valid JSON: {error}") from None
        if parsed is None:
            return None
        if not isinstance(parsed, dict):
            raise ValueError(f"{what} must decode to a JSON object or null, not {type(parsed).__name__}")
        return parsed
    raise ValueError(f"{what} must be a JSON object, string, or None, not {type(value).__name__}")


def _strict_json_list(value: Any, what: str) -> list[Any]:
    if isinstance(value, (list, tuple)):
        return deepcopy(list(value))
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as error:
            raise ValueError(f"{what} is not valid JSON: {error}") from None
        if not isinstance(parsed, list):
            raise ValueError(f"{what} must decode to a JSON array, not {type(parsed).__name__}")
        return parsed
    raise ValueError(f"{what} must be a JSON array or string, not {type(value).__name__}")


def _iso_utc(value: Any, what: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{what} must be finite epoch seconds or None, not {value!r}")
    return datetime.fromtimestamp(float(value), timezone.utc).isoformat().replace("+00:00", "Z")


def _normalize_state_handle(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"state_handle must be a string or None, not {type(raw).__name__}")
    stripped = raw.strip()
    if not stripped:
        return None
    parsed = try_parse_handle(stripped)
    return parsed.canonical if parsed is not None else stripped


def _strict_value_equal(left: Any, right: Any) -> bool:
    """Exact type-preserving recursive equality for raw SQLite row comparisons."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        if set(left.keys()) != set(right.keys()):
            return False
        return all(_strict_value_equal(left[k], right[k]) for k in left)
    if isinstance(left, list):
        if len(left) != len(right):
            return False
        return all(_strict_value_equal(a, b) for a, b in zip(left, right))
    return bool(left == right)


# ------------------------------------------------------------------------------ whole untruncated baton renderer


def _render_in_flight(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in items:
        if item["item_kind"] != "in_flight":
            continue
        payload = item["payload"]
        socket = item.get("socket_ap")
        session = item.get("session_id")
        rows.append(
            {
                "socket": socket if socket is not None else payload.get("socket"),
                "session_id": session if session is not None else payload.get("session_id"),
                "role": payload.get("role"),
                "agent": payload.get("agent"),
                "status": payload.get("status") if payload.get("status") is not None else item["status"],
                "since": (
                    payload.get("since")
                    if payload.get("since") is not None
                    else _iso_utc(item.get("opened_at"), "in_flight.opened_at")
                ),
            }
        )
    return rows


def _render_waits(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in items:
        if item["item_kind"] != "wait":
            continue
        payload = dict(item["payload"])
        payload.setdefault("item_key", item["item_key"])
        rows.append(payload)
    return rows


def _render_scopes(items: Sequence[Mapping[str, Any]]) -> list[Any]:
    scopes: list[Any] = []
    for item in items:
        if item["item_kind"] != "scope_entry":
            continue
        payload = item["payload"]
        handle = payload.get("handle") if payload.get("handle") is not None else item["item_key"]
        if handle is not None:
            scopes.append(handle)
    return scopes


def _render_arrivals(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    arrivals = [item for item in items if item["item_kind"] == "unreviewed_arrival"]
    arrivals.sort(key=lambda item: (float(item["opened_at"]), str(item["item_key"])))
    return {"count": len(arrivals), "newest": [str(item["item_key"]) for item in arrivals]}


def render_baton_whole(
    state_row: Mapping[str, Any],
    open_items: Sequence[Mapping[str, Any]],
    *,
    updated_iso: str | None = None,
) -> tuple[str, str]:
    """Render one program's baton whole as fenced ``conductor_state`` YAML with zero truncation."""
    row = deepcopy(dict(state_row))
    if "state_extra" in row:
        extra = _strict_json_object(row["state_extra"], "state_extra")
    else:
        extra = _strict_json_object(row["state_extra_json"], "state_extra_json")
    if "next_reads" in row:
        reads = _strict_json_list(row["next_reads"], "next_reads")
    else:
        reads = _strict_json_list(row["next_reads_json"], "next_reads_json")
    if "pending_halt" in row:
        pending = _strict_optional_json_object(row["pending_halt"], "pending_halt")
    else:
        pending = _strict_optional_json_object(row.get("pending_halt_json"), "pending_halt_json")

    live: list[dict[str, Any]] = []
    for raw in open_items:
        item = deepcopy(dict(raw))
        if "status" not in item:
            raise ValueError("conductor item row is missing required 'status'")
        if item["status"] != "open":
            continue
        if "payload" in item:
            item["payload"] = _strict_json_object(item["payload"], "item.payload")
        else:
            item["payload"] = _strict_json_object(item["payload_json"], "item.payload_json")
        live.append(item)
    live.sort(key=lambda item: (float(item["opened_at"]), str(item["item_kind"]), str(item["item_key"])))

    document: dict[str, Any] = {
        "schema_version": 1,
        "version": int(row["version"]),
        "updated": updated_iso if updated_iso is not None else _iso_utc(row.get("updated_at"), "updated_at"),
        "history_dock": row.get("history_dock_ap"),
        "log_head": row.get("log_head_ap"),
    }
    for key, value in extra.items():
        document[key] = value
    if pending is not None:
        document["pending_halt"] = pending
    document["next_step"] = row.get("next_step")
    document["next_reads"] = reads
    document["in_flight"] = _render_in_flight(live)
    document["waits"] = _render_waits(live)
    document["active_scopes"] = _render_scopes(live)
    document["unreviewed_arrivals"] = _render_arrivals(live)
    if int(row["handoff_active"]) == 1:
        document["handoff_status"] = {
            "active": True,
            "reason": row.get("handoff_reason"),
            "predecessor_n": row.get("handoff_predecessor_n"),
            "successor_n": row.get("handoff_successor_n"),
            "stopped_at": _iso_utc(row.get("handoff_stopped_at"), "handoff_stopped_at"),
        }

    body = yaml.safe_dump({"conductor_state": document}, sort_keys=False, allow_unicode=True)
    parsed = yaml.safe_load(body)
    if not isinstance(parsed, dict) or "conductor_state" not in parsed:
        raise ValueError("rendered baton did not parse back as conductor_state YAML")
    note = "```yaml\n" + body + "```\n"
    return note, hashlib.sha256(note.encode("utf-8")).hexdigest()


def split_note_parts(text: str, max_bytes: int = DEFAULT_PART_MAX_BYTES) -> list[str]:
    """Split ``text`` into non-empty UTF-8-safe parts each <= ``max_bytes`` bytes, preserving exact concatenation."""
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError(f"part_max_bytes must be a positive integer, not {max_bytes!r}")
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return [text]
    parts: list[str] = []
    pos = 0
    total = len(encoded)
    while pos < total:
        end = min(pos + max_bytes, total)
        while end < total and (encoded[end] & 0xC0) == 0x80:
            end -= 1
        if end <= pos:
            raise ValueError(f"part_max_bytes={max_bytes} cannot fit multi-byte UTF-8 character at byte {pos}")
        parts.append(encoded[pos:end].decode("utf-8"))
        pos = end
    return parts


# ------------------------------------------------------------------------------ stage 7a check & closed snapshot


def _inspect_7a_on_reader(reader: Store) -> tuple[bool, str | None]:
    """Inspect C7 stage 7a readiness on an already-open read-only ``Store.reader()``."""
    required_engine = SCHEMA_CODE_VERSIONS["engine"][0]
    if not getattr(reader, "_has_floor_columns", False):
        return False, "engine_schema has no floor columns"
    rows = reader.read(
        "SELECT name, version, min_writer_version, min_reader_version "
        "FROM engine_schema WHERE name IN ('engine', 'state')"
    )
    by_name = {row["name"]: dict(row) for row in rows}
    engine_row = by_name.get("engine")
    if engine_row is None:
        return False, "engine row missing from engine_schema"
    if (
        int(engine_row["version"]) < required_engine
        or int(engine_row["min_writer_version"]) < required_engine
        or int(engine_row["min_reader_version"]) < 10
    ):
        return (
            False,
            f"engine floors ({engine_row['min_writer_version']}, {engine_row['min_reader_version']}) "
            f"and version {engine_row['version']} are below stage 7a requirement {required_engine}",
        )
    state_row = by_name.get("state")
    if state_row is None or int(state_row["version"]) < 1:
        return False, "state schema missing from engine_schema"
    return True, None


def check_7a_ready(db_path: Path) -> None:
    """Verify C7 stage 7a read-only via ``Store.reader()`` BEFORE any ``Store.open()``."""
    with Store.reader(db_path, raise_on_stale=True) as reader:
        ready, why = _inspect_7a_on_reader(reader)
    if not ready:
        raise BatonPublishRefused("cutover_7a_not_done", f"cutover_7a_not_done: {why}")


def load_baton_snapshot(store: Store) -> BatonSnapshot:
    """Load every remaining baton row inside ONE short closed ``read_snapshot()``."""
    with store.read_snapshot() as snap:
        schema_rows = snap.read(
            "SELECT name, version FROM engine_schema WHERE name IN (?, ?)",
            (BOOKKEEPING_SCHEMA_NAME, ROWS_SCHEMA_NAME),
        )
        present_families = frozenset(row["name"] for row in schema_rows if int(row["version"]) >= 1)

        if BOOKKEEPING_SCHEMA_NAME in present_families:
            meta_rows = [dict(r) for r in snap.read("SELECT * FROM prog_bookkeeping_meta ORDER BY key ASC")]
            state_rows = [dict(r) for r in snap.read("SELECT * FROM prog_conductor_state ORDER BY program ASC")]
            item_rows = [
                dict(r)
                for r in snap.read(
                    "SELECT * FROM prog_conductor_items ORDER BY program ASC, item_kind ASC, item_key ASC"
                )
            ]
            journal_rows = [
                dict(r)
                for r in snap.read("SELECT * FROM prog_operation_journals ORDER BY program ASC, journal_key ASC")
            ]
            reclaim_rows = [dict(r) for r in snap.read("SELECT * FROM prog_bookkeeping_reclaim ORDER BY path ASC")]
        else:
            meta_rows, state_rows, item_rows, journal_rows, reclaim_rows = [], [], [], [], []

        if ROWS_SCHEMA_NAME in present_families:
            bk_rows = [
                dict(r) for r in snap.read("SELECT * FROM prog_bookkeeping_rows ORDER BY program ASC, ap ASC")
            ]
            ledger_rows = [
                dict(r) for r in snap.read("SELECT * FROM prog_ledger_items ORDER BY program ASC, item_id ASC")
            ]
        else:
            bk_rows, ledger_rows = [], []

    # Grouping and handle normalization run strictly AFTER read_snapshot() has closed.
    states_by_prog: dict[str, list[dict[str, Any]]] = {}
    items_by_prog: dict[str, list[dict[str, Any]]] = {}
    journals_by_prog: dict[str, list[dict[str, Any]]] = {}
    journal_owner: dict[str, str] = {}
    bk_rows_by_prog: dict[str, list[dict[str, Any]]] = {}
    ledger_by_prog: dict[str, list[dict[str, Any]]] = {}

    for row in state_rows:
        states_by_prog.setdefault(row["program"], []).append(row)
    for row in item_rows:
        items_by_prog.setdefault(row["program"], []).append(row)
    for row in journal_rows:
        journals_by_prog.setdefault(row["program"], []).append(row)
        journal_owner[row["journal_key"]] = row["program"]
    for row in bk_rows:
        bk_rows_by_prog.setdefault(row["program"], []).append(row)
    for row in ledger_rows:
        ledger_by_prog.setdefault(row["program"], []).append(row)

    reclaim_by_prog: dict[str, list[dict[str, Any]]] = {}
    orphan_reclaim: list[dict[str, Any]] = []
    for row in reclaim_rows:
        owner = journal_owner.get(row["journal_key"])
        if owner is not None:
            reclaim_by_prog.setdefault(owner, []).append(row)
        else:
            orphan_reclaim.append(row)

    all_programs = sorted(
        set(states_by_prog)
        | set(items_by_prog)
        | set(journals_by_prog)
        | set(bk_rows_by_prog)
        | set(ledger_by_prog)
    )

    handle_owners: dict[str, list[str]] = {}
    norm_by_prog: dict[str, tuple[str | None, str | None]] = {}
    for prog in all_programs:
        p_states = states_by_prog.get(prog, [])
        raw_handle = p_states[0]["state_handle"] if p_states else None
        norm_handle = _normalize_state_handle(raw_handle)
        norm_by_prog[prog] = (raw_handle, norm_handle)
        if norm_handle is not None:
            handle_owners.setdefault(norm_handle, []).append(prog)

    shared_handles: dict[str, tuple[str, ...]] = {
        handle: tuple(owners) for handle, owners in sorted(handle_owners.items()) if len(owners) > 1
    }

    entries: list[ProgramBaton] = []
    for prog in all_programs:
        raw_handle, norm_handle = norm_by_prog[prog]
        shared_tuple = shared_handles.get(norm_handle, ()) if norm_handle is not None else ()
        p_journals = journals_by_prog.get(prog, [])
        raw_rows = {
            "prog_conductor_state": states_by_prog.get(prog, []),
            "prog_conductor_items": items_by_prog.get(prog, []),
            "prog_operation_journals": p_journals,
            "prog_bookkeeping_reclaim": reclaim_by_prog.get(prog, []),
            "prog_bookkeeping_rows": bk_rows_by_prog.get(prog, []),
            "prog_ledger_items": ledger_by_prog.get(prog, []),
        }
        entries.append(
            ProgramBaton(
                program=prog,
                raw_state_handle=raw_handle,
                normalized_handle=norm_handle,
                raw_rows=raw_rows,
                dumped_journal_keys=frozenset(r["journal_key"] for r in p_journals),
                page_shared=bool(shared_tuple),
                shared_with=shared_tuple,
            )
        )

    total_rows = (
        len(meta_rows)
        + len(state_rows)
        + len(item_rows)
        + len(journal_rows)
        + len(reclaim_rows)
        + len(bk_rows)
        + len(ledger_rows)
    )
    return BatonSnapshot(
        present_families=present_families,
        programs=tuple(entries),
        bookkeeping_meta=tuple(meta_rows),
        orphan_reclaim=tuple(orphan_reclaim),
        shared_handles=shared_handles,
        total_rows=total_rows,
    )


def _count_remaining_rows(store: Store, present_families: frozenset[str]) -> int:
    tables: list[str] = []
    if BOOKKEEPING_SCHEMA_NAME in present_families:
        tables.extend(BOOKKEEPING_TABLES)
    if ROWS_SCHEMA_NAME in present_families:
        tables.extend(ROWS_TABLES)
    if not tables:
        return 0
    with store.read_snapshot() as snap:
        return sum(int(snap.read(f"SELECT COUNT(*) FROM {table}")[0][0]) for table in tables)


# ------------------------------------------------------------------------------ plain JSON dump & activation record


def _write_plain_dump(
    backups_dir: Path,
    activation_id: str,
    payload: dict[str, Any],
    *,
    now_utc: datetime,
) -> tuple[Path, str, int]:
    """Write ONE plain timestamped JSON dump with exclusive create so re-runs never overwrite a prior dump."""
    dump_text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    dump_bytes = dump_text.encode("utf-8")
    dump_sha256 = hashlib.sha256(dump_bytes).hexdigest()

    second_name = f"baton-export-{activation_id}-{now_utc.strftime('%Y%m%dT%H%M%SZ')}.json"
    candidate = backups_dir / second_name
    try:
        with open(candidate, "xb") as fh:
            fh.write(dump_bytes)
        return candidate, dump_sha256, len(dump_bytes)
    except FileExistsError:
        micro_name = f"baton-export-{activation_id}-{now_utc.strftime('%Y%m%dT%H%M%S%fZ')}.json"
        micro_candidate = backups_dir / micro_name
        with open(micro_candidate, "xb") as fh:
            fh.write(dump_bytes)
        return micro_candidate, dump_sha256, len(dump_bytes)


def _append_activation_record(path: Path, entry: dict[str, Any]) -> None:
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line)


# ------------------------------------------------------------------------------ NEXUS write + readback & delete tx


def _check_write_reply(reply: Any, operation: str) -> None:
    err = tool_error(reply)
    if err:
        raise WorkflowyToolError(f"{operation}: {json.dumps(err, ensure_ascii=False)}", error=err)
    payload: Any = None
    if isinstance(reply, dict):
        payload = reply
    elif isinstance(reply, str):
        text = reply.strip()
        if text.startswith("{"):
            try:
                payload = json.loads(text)
            except json.JSONDecodeError as error:
                raise WorkflowyToolError(
                    f"{operation}: malformed JSON reply: {error}",
                    error={"code": "malformed_reply", "message": str(error)},
                ) from None
    if isinstance(payload, dict) and (payload.get("success") is False or payload.get("error")):
        err_obj = payload.get("error") if isinstance(payload.get("error"), dict) else {"message": str(payload.get("error") or payload)}
        raise WorkflowyToolError(f"{operation}: {json.dumps(err_obj, ensure_ascii=False)}", error=err_obj)


_PAGE_TITLE_VERSION_RE = re.compile(r"\bConductorState\s*·\s*v(\d+)\b")


def _page_title_version(name: str) -> int | None:
    """Return integer version N from a ConductorState page title's ``ConductorState · v‹N›`` token, or None."""
    if not name:
        return None
    match = _PAGE_TITLE_VERSION_RE.search(name)
    return int(match.group(1)) if match is not None else None


async def _write_and_verify_page(
    wf: Any,
    handle: str,
    expected_render: str,
    *,
    part_max_bytes: int,
) -> tuple[bool, str | None, dict[str, Any]]:
    parts = split_note_parts(expected_render, part_max_bytes)
    try:
        first_reply = await wf.call(
            "node",
            "edit",
            {"node_handle": handle, "note": parts[0], "diff": "none"},
        )
        _check_write_reply(first_reply, "node.edit")
        for idx, part in enumerate(parts[1:], start=2):
            append_reply = await wf.call(
                "node",
                "append_note",
                {"node_handle": handle, "text": part, "separator": ""},
            )
            _check_write_reply(append_reply, f"node.append_note(part {idx})")
    except Exception as exc:  # noqa: BLE001 — keep rows untouched, name failure, continue to next program
        err = tool_error(exc)
        return (
            False,
            "write_failed",
            {
                "parts": len(parts),
                "error_code": err.get("code") if err else type(exc).__name__,
                "error": str(exc),
            },
        )

    try:
        _name, actual_note = await wf.read_note(handle)
    except Exception as exc:  # noqa: BLE001 — keep rows untouched, name failure, continue to next program
        err = tool_error(exc)
        return (
            False,
            "readback_failed",
            {
                "parts": len(parts),
                "error_code": err.get("code") if err else type(exc).__name__,
                "error": str(exc),
            },
        )

    actual_note = unframe_note_read(actual_note)
    expected_bytes = expected_render.encode("utf-8")
    actual_bytes = actual_note.encode("utf-8")
    if actual_bytes != expected_bytes:
        return (
            False,
            "readback_mismatch",
            {
                "parts": len(parts),
                "expected_bytes": len(expected_bytes),
                "actual_bytes": len(actual_bytes),
                "expected_sha256": hashlib.sha256(expected_bytes).hexdigest(),
                "actual_sha256": hashlib.sha256(actual_bytes).hexdigest(),
            },
        )
    return True, None, {"parts": len(parts), "bytes": len(expected_bytes)}


def _read_program_rows_tx(
    tx: Any,
    program: str,
    dumped_journal_keys: frozenset[str],
    present_families: frozenset[str],
) -> dict[str, list[dict[str, Any]]]:
    if BOOKKEEPING_SCHEMA_NAME in present_families:
        state_rows = [
            dict(r)
            for r in tx.execute(
                "SELECT * FROM prog_conductor_state WHERE program = ? ORDER BY program ASC",
                (program,),
            ).fetchall()
        ]
        item_rows = [
            dict(r)
            for r in tx.execute(
                "SELECT * FROM prog_conductor_items WHERE program = ? ORDER BY item_kind ASC, item_key ASC",
                (program,),
            ).fetchall()
        ]
        journal_rows = [
            dict(r)
            for r in tx.execute(
                "SELECT * FROM prog_operation_journals WHERE program = ? ORDER BY journal_key ASC",
                (program,),
            ).fetchall()
        ]
        all_jkeys = sorted(dumped_journal_keys | {r["journal_key"] for r in journal_rows})
        if all_jkeys:
            placeholders = ", ".join("?" for _ in all_jkeys)
            reclaim_rows = [
                dict(r)
                for r in tx.execute(
                    f"SELECT * FROM prog_bookkeeping_reclaim WHERE journal_key IN ({placeholders}) ORDER BY path ASC",
                    tuple(all_jkeys),
                ).fetchall()
            ]
        else:
            reclaim_rows = []
    else:
        state_rows, item_rows, journal_rows, reclaim_rows = [], [], [], []

    if ROWS_SCHEMA_NAME in present_families:
        bk_rows = [
            dict(r)
            for r in tx.execute(
                "SELECT * FROM prog_bookkeeping_rows WHERE program = ? ORDER BY ap ASC",
                (program,),
            ).fetchall()
        ]
        ledger_rows = [
            dict(r)
            for r in tx.execute(
                "SELECT * FROM prog_ledger_items WHERE program = ? ORDER BY item_id ASC",
                (program,),
            ).fetchall()
        ]
    else:
        bk_rows, ledger_rows = [], []

    return {
        "prog_conductor_state": state_rows,
        "prog_conductor_items": item_rows,
        "prog_operation_journals": journal_rows,
        "prog_bookkeeping_reclaim": reclaim_rows,
        "prog_bookkeeping_rows": bk_rows,
        "prog_ledger_items": ledger_rows,
    }


def _delete_program_if_unchanged(
    store: Store,
    entry: ProgramBaton,
    present_families: frozenset[str],
) -> tuple[bool, str | None]:
    """One short ``Store.write('prog')`` tx: re-check raw rows value for value, delete in FK-safe order."""
    with store.write("prog") as tx:
        live_rows = _read_program_rows_tx(tx, entry.program, entry.dumped_journal_keys, present_families)
        if not _strict_value_equal(live_rows, entry.raw_rows):
            return False, "rows_changed_since_export"
        if BOOKKEEPING_SCHEMA_NAME in present_families:
            tx.execute("DELETE FROM prog_conductor_items WHERE program = ?", (entry.program,))
            reclaim_paths = [r["path"] for r in entry.raw_rows["prog_bookkeeping_reclaim"]]
            if reclaim_paths:
                placeholders = ", ".join("?" for _ in reclaim_paths)
                tx.execute(
                    f"DELETE FROM prog_bookkeeping_reclaim WHERE path IN ({placeholders})",
                    tuple(reclaim_paths),
                )
            tx.execute("DELETE FROM prog_operation_journals WHERE program = ?", (entry.program,))
        if ROWS_SCHEMA_NAME in present_families:
            tx.execute("DELETE FROM prog_bookkeeping_rows WHERE program = ?", (entry.program,))
            tx.execute("DELETE FROM prog_ledger_items WHERE program = ?", (entry.program,))
        if BOOKKEEPING_SCHEMA_NAME in present_families:
            tx.execute("DELETE FROM prog_conductor_state WHERE program = ?", (entry.program,))
    return True, None


def _delete_global_if_unchanged(
    store: Store,
    dumped_meta: tuple[dict[str, Any], ...],
    dumped_orphan_reclaim: tuple[dict[str, Any], ...],
    present_families: frozenset[str],
) -> tuple[bool, str | None]:
    """Clear ``prog_bookkeeping_meta`` and orphan reclaim rows ONLY when zero per-program rows remain."""
    if BOOKKEEPING_SCHEMA_NAME not in present_families:
        return True, None
    if not dumped_meta and not dumped_orphan_reclaim:
        return True, None
    with store.write("prog") as tx:
        check_tables: list[str] = [
            "prog_conductor_state",
            "prog_conductor_items",
            "prog_operation_journals",
        ]
        if ROWS_SCHEMA_NAME in present_families:
            check_tables.extend(ROWS_TABLES)
        for table in check_tables:
            if int(tx.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]) != 0:
                return False, "per_program_rows_remain"
        live_meta = [
            dict(r) for r in tx.execute("SELECT * FROM prog_bookkeeping_meta ORDER BY key ASC").fetchall()
        ]
        live_reclaim = [
            dict(r) for r in tx.execute("SELECT * FROM prog_bookkeeping_reclaim ORDER BY path ASC").fetchall()
        ]
        if not _strict_value_equal(live_meta, list(dumped_meta)) or not _strict_value_equal(
            live_reclaim, list(dumped_orphan_reclaim)
        ):
            return False, "rows_changed_since_export"
        tx.execute("DELETE FROM prog_bookkeeping_meta")
        tx.execute("DELETE FROM prog_bookkeeping_reclaim")
    return True, None


# ------------------------------------------------------------------------------ orchestration (dry-run & apply)


def dry_run_inventory(
    db_path: Path,
    *,
    part_max_bytes: int = DEFAULT_PART_MAX_BYTES,
    activation_record: Path | None = None,
    backups_dir: Path | None = None,
) -> dict[str, Any]:
    """Read-only inventory via ``Store.reader()``; never calls ``Store.open()`` and writes nothing."""
    with Store.reader(db_path, raise_on_stale=True) as reader:
        ready, why = _inspect_7a_on_reader(reader)
        snapshot = load_baton_snapshot(reader)
    missing_handles = [p.program for p in snapshot.programs if p.normalized_handle is None]
    publishable = [
        {"program": p.program, "handle": p.normalized_handle}
        for p in snapshot.programs
        if p.normalized_handle is not None and not p.page_shared
    ]
    return {
        "mode": "dry_run",
        "db_path": str(db_path),
        "stage_7a_ready": ready,
        "stage_7a_reason": why,
        "present_families": sorted(snapshot.present_families),
        "total_rows": snapshot.total_rows,
        "program_count": len(snapshot.programs),
        "publishable_programs": publishable,
        "missing_handle_programs": missing_handles,
        "shared_handles": {h: list(progs) for h, progs in snapshot.shared_handles.items()},
        "bookkeeping_meta_rows": len(snapshot.bookkeeping_meta),
        "orphan_reclaim_rows": len(snapshot.orphan_reclaim),
        "part_max_bytes": part_max_bytes,
        "activation_record": str(activation_record) if activation_record is not None else None,
        "backups_dir": str(backups_dir) if backups_dir is not None else None,
    }


async def publish_batons(
    *,
    db_path: Path,
    activation_record: Path,
    backups_dir: Path,
    part_max_bytes: int = DEFAULT_PART_MAX_BYTES,
    client_factory: Callable[[], Any] | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """Execute C7 step 7b baton publication under ``--apply``."""
    # 1. Verify C7 stage 7a on Store.reader() BEFORE Store.open() so pre-7a stores stay byte-identical.
    check_7a_ready(db_path)

    clock = now_fn or (lambda: datetime.now(timezone.utc))
    if client_factory is None:
        import oc_view

        factory = oc_view.Workflowy
    else:
        factory = client_factory
    activation_id = activation_record.stem

    store = Store.open(db_path)
    try:
        # 2. ONE closed read_snapshot() loads every remaining baton row into memory.
        snapshot = load_baton_snapshot(store)
        if snapshot.total_rows == 0:
            raise BatonPublishRefused("no_baton_rows", "no_baton_rows: zero baton rows remain across all 7 tables")

        # 3. Render whole and write ONE plain timestamped JSON dump strictly OUTSIDE any store transaction.
        now_utc = clock()
        now_iso = now_utc.isoformat().replace("+00:00", "Z")
        renders: dict[str, tuple[str, str]] = {}
        dump_programs: list[dict[str, Any]] = []
        for entry in snapshot.programs:
            state_rows = entry.raw_rows["prog_conductor_state"]
            render_note: str | None = None
            render_sha256: str | None = None
            if state_rows:
                render_note, render_sha256 = render_baton_whole(
                    state_rows[0],
                    entry.raw_rows["prog_conductor_items"],
                )
                renders[entry.program] = (render_note, render_sha256)
            dump_programs.append(
                {
                    "program": entry.program,
                    "raw_state_handle": entry.raw_state_handle,
                    "normalized_handle": entry.normalized_handle,
                    "page_shared": entry.page_shared,
                    "shared_with": list(entry.shared_with),
                    "raw_rows": entry.raw_rows,
                    "render": render_note,
                    "render_sha256": render_sha256,
                }
            )

        dump_payload = {
            "schema_version": 1,
            "step": "7b",
            "activation_id": activation_id,
            "exported_at": now_iso,
            "db_path": str(db_path),
            "present_families": sorted(snapshot.present_families),
            "total_rows": snapshot.total_rows,
            "shared_handles": {h: list(progs) for h, progs in snapshot.shared_handles.items()},
            "bookkeeping_meta": list(snapshot.bookkeeping_meta),
            "orphan_reclaim": list(snapshot.orphan_reclaim),
            "programs": dump_programs,
        }
        dump_path, dump_sha256, dump_bytes = _write_plain_dump(
            backups_dir,
            activation_id,
            dump_payload,
            now_utc=now_utc,
        )
        _append_activation_record(
            activation_record,
            {
                "step": "7b",
                "event": "baton_dump",
                "at": now_iso,
                "activation_id": activation_id,
                "db_path": str(db_path),
                "dump_path": str(dump_path),
                "dump_sha256": dump_sha256,
                "dump_bytes": dump_bytes,
                "total_rows": snapshot.total_rows,
                "program_count": len(snapshot.programs),
                "shared_handles": {h: list(progs) for h, progs in snapshot.shared_handles.items()},
                "missing_handle_programs": [
                    p.program for p in snapshot.programs if p.normalized_handle is None
                ],
            },
        )

        # 4. Program-by-program publish loop (NEXUS + readback outside any tx; short delete tx on equal).
        results: list[dict[str, Any]] = []
        published: list[str] = []
        page_newer_than_row_list: list[str] = []
        missing_handle_deleted: list[str] = []
        page_shared_list: list[str] = []
        rows_changed_list: list[str] = []
        failed_list: list[str] = []

        needs_nexus = any(
            entry.normalized_handle is not None and not entry.page_shared and entry.program in renders
            for entry in snapshot.programs
        )

        async def _run_loop(wf: Any | None) -> None:
            for entry in snapshot.programs:
                if entry.page_shared:
                    page_shared_list.append(entry.program)
                    results.append(
                        {
                            "program": entry.program,
                            "handle": entry.normalized_handle,
                            "status": "page_shared",
                            "shared_with": list(entry.shared_with),
                        }
                    )
                    continue

                if entry.normalized_handle is None or entry.program not in renders:
                    deleted, reason = _delete_program_if_unchanged(store, entry, snapshot.present_families)
                    if deleted:
                        missing_handle_deleted.append(entry.program)
                        results.append(
                            {
                                "program": entry.program,
                                "handle": None,
                                "status": "missing_handle_deleted",
                            }
                        )
                    else:
                        rows_changed_list.append(entry.program)
                        results.append(
                            {
                                "program": entry.program,
                                "handle": None,
                                "status": reason,
                            }
                        )
                    continue

                expected_render, expected_sha = renders[entry.program]
                assert wf is not None
                try:
                    page_name, _page_note = await wf.read_note(entry.normalized_handle)
                except Exception as exc:  # noqa: BLE001 — keep rows untouched, name failure, continue to next program
                    err = tool_error(exc)
                    failed_list.append(entry.program)
                    results.append(
                        {
                            "program": entry.program,
                            "handle": entry.normalized_handle,
                            "status": "page_read_failed",
                            "error_code": err.get("code") if err else type(exc).__name__,
                            "error": str(exc),
                        }
                    )
                    continue

                page_version = _page_title_version(page_name)
                row_version = int(entry.raw_rows["prog_conductor_state"][0]["version"])
                if page_version is not None and page_version > row_version:
                    deleted, reason = _delete_program_if_unchanged(store, entry, snapshot.present_families)
                    if not deleted:
                        rows_changed_list.append(entry.program)
                        results.append(
                            {
                                "program": entry.program,
                                "handle": entry.normalized_handle,
                                "status": reason,
                                "page_version": page_version,
                                "row_version": row_version,
                            }
                        )
                        continue
                    page_newer_than_row_list.append(entry.program)
                    results.append(
                        {
                            "program": entry.program,
                            "handle": entry.normalized_handle,
                            "status": "page_newer_than_row",
                            "page_version": page_version,
                            "row_version": row_version,
                        }
                    )
                    continue

                ok, fail_status, detail = await _write_and_verify_page(
                    wf,
                    entry.normalized_handle,
                    expected_render,
                    part_max_bytes=part_max_bytes,
                )
                if not ok:
                    failed_list.append(entry.program)
                    results.append(
                        {
                            "program": entry.program,
                            "handle": entry.normalized_handle,
                            "status": fail_status,
                            **detail,
                        }
                    )
                    continue

                deleted, reason = _delete_program_if_unchanged(store, entry, snapshot.present_families)
                if not deleted:
                    rows_changed_list.append(entry.program)
                    results.append(
                        {
                            "program": entry.program,
                            "handle": entry.normalized_handle,
                            "status": reason,
                            "render_sha256": expected_sha,
                        }
                    )
                    continue

                published.append(entry.program)
                results.append(
                    {
                        "program": entry.program,
                        "handle": entry.normalized_handle,
                        "status": "published",
                        "render_sha256": expected_sha,
                        **detail,
                    }
                )

        if needs_nexus:
            async with factory() as wf:
                await _run_loop(wf)
        else:
            await _run_loop(None)

        # 5. Global cleanup ONLY when every per-program entry succeeded.
        global_status = "not_needed"
        if snapshot.bookkeeping_meta or snapshot.orphan_reclaim:
            if not page_shared_list and not failed_list and not rows_changed_list:
                cleaned, reason = _delete_global_if_unchanged(
                    store,
                    snapshot.bookkeeping_meta,
                    snapshot.orphan_reclaim,
                    snapshot.present_families,
                )
                global_status = "cleaned" if cleaned else str(reason)
            else:
                global_status = "kept_pending_programs"

        remaining_rows = _count_remaining_rows(store, snapshot.present_families)
    finally:
        store.close()

    summary_iso = clock().isoformat().replace("+00:00", "Z")
    summary = {
        "step": "7b",
        "event": "baton_publish_summary",
        "at": summary_iso,
        "activation_id": activation_id,
        "db_path": str(db_path),
        "dump_path": str(dump_path),
        "dump_sha256": dump_sha256,
        "dump_bytes": dump_bytes,
        "published": published,
        "page_newer_than_row": page_newer_than_row_list,
        "missing_handle_deleted": missing_handle_deleted,
        "page_shared": page_shared_list,
        "rows_changed_since_export": rows_changed_list,
        "failed": failed_list,
        "global_cleanup": global_status,
        "remaining_rows": remaining_rows,
        "results": results,
    }
    _append_activation_record(activation_record, summary)
    return summary


# ------------------------------------------------------------------------------ CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oc.sh baton_publish",
        description="One-time C7 step 7b attended baton publisher (dry-run by default; --apply publishes).",
    )
    parser.add_argument("--apply", action="store_true", help="Dump, publish, verify, and delete remaining batons.")
    parser.add_argument(
        "--activation-record",
        default=None,
        help="Path to C7 activation record JSONL (required with --apply).",
    )
    parser.add_argument(
        "--backups-dir",
        default=None,
        help="Directory for plain JSON baton dump (defaults to --activation-record's parent on --apply).",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Path to engine.sqlite3 (defaults to engine.store.default_path()).",
    )
    parser.add_argument(
        "--part-max-bytes",
        type=int,
        default=DEFAULT_PART_MAX_BYTES,
        help=f"Maximum UTF-8 bytes per NEXUS write part (positive integer, default {DEFAULT_PART_MAX_BYTES}).",
    )
    parser.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    return parser


def _validate_args(args: argparse.Namespace) -> tuple[Path, Path | None, Path | None, int]:
    if args.part_max_bytes is None or isinstance(args.part_max_bytes, bool) or args.part_max_bytes <= 0:
        raise BatonPublishRefused(
            "invalid_argument",
            f"invalid_argument: --part-max-bytes must be a positive integer, not {args.part_max_bytes!r}",
        )

    if args.db is not None:
        if not args.db.strip():
            raise BatonPublishRefused("invalid_argument", "invalid_argument: --db must be a non-empty path")
        db_path = Path(args.db).expanduser()
    else:
        db_path = default_path()

    activation_record: Path | None = None
    if args.activation_record is not None:
        if not args.activation_record.strip():
            raise BatonPublishRefused(
                "invalid_argument",
                "invalid_argument: --activation-record must be a non-empty path",
            )
        activation_record = Path(args.activation_record).expanduser()
        if not activation_record.stem or activation_record.is_dir():
            raise BatonPublishRefused(
                "invalid_argument",
                f"invalid_argument: --activation-record must name a file with a non-empty stem ({activation_record})",
            )
        if not activation_record.parent.is_dir():
            raise BatonPublishRefused(
                "invalid_argument",
                f"invalid_argument: --activation-record parent directory does not exist ({activation_record.parent})",
            )
    elif args.apply:
        raise BatonPublishRefused(
            "invalid_argument",
            "invalid_argument: --activation-record is required with --apply",
        )

    backups_dir: Path | None = None
    if args.backups_dir is not None:
        if not args.backups_dir.strip():
            raise BatonPublishRefused("invalid_argument", "invalid_argument: --backups-dir must be a non-empty directory")
        backups_dir = Path(args.backups_dir).expanduser()
        if not backups_dir.is_dir():
            raise BatonPublishRefused(
                "invalid_argument",
                f"invalid_argument: --backups-dir is not an existing directory ({backups_dir})",
            )
    elif args.apply:
        assert activation_record is not None
        backups_dir = activation_record.parent

    return db_path, activation_record, backups_dir, int(args.part_max_bytes)


def _format_dry_run(report: Mapping[str, Any]) -> str:
    lines = [
        f"baton_publish dry-run · db={report['db_path']}",
        f"  stage_7a_ready: {report['stage_7a_ready']}"
        + (f" ({report['stage_7a_reason']})" if report["stage_7a_reason"] else ""),
        f"  present_families: {', '.join(report['present_families']) or 'none'}",
        f"  total_rows: {report['total_rows']} · programs: {report['program_count']} "
        f"· meta_rows: {report['bookkeeping_meta_rows']} · orphan_reclaim: {report['orphan_reclaim_rows']}",
        f"  part_max_bytes: {report['part_max_bytes']}",
    ]
    if report["activation_record"] is not None:
        lines.append(f"  activation_record: {report['activation_record']}")
    if report["backups_dir"] is not None:
        lines.append(f"  backups_dir: {report['backups_dir']}")
    for item in report["publishable_programs"]:
        lines.append(f"  publishable: {item['program']} -> {item['handle']}")
    for prog in report["missing_handle_programs"]:
        lines.append(f"  missing_handle: {prog}")
    for handle, progs in report["shared_handles"].items():
        lines.append(f"  page_shared: {handle} <- {', '.join(progs)}")
    return "\n".join(lines)


def _format_apply_summary(summary: Mapping[str, Any]) -> str:
    lines = [
        f"baton_publish --apply · dump={summary['dump_path']} sha256={summary['dump_sha256']}",
        f"  published={len(summary['published'])} page_newer_than_row={len(summary['page_newer_than_row'])} "
        f"missing_handle_deleted={len(summary['missing_handle_deleted'])} "
        f"page_shared={len(summary['page_shared'])} rows_changed={len(summary['rows_changed_since_export'])} "
        f"failed={len(summary['failed'])} global_cleanup={summary['global_cleanup']} "
        f"remaining_rows={summary['remaining_rows']}",
    ]
    for row in summary["results"]:
        status = row["status"]
        prog = row["program"]
        handle = row.get("handle")
        if status == "page_shared":
            lines.append(f"  page_shared: {prog} ({handle}) shared with {', '.join(row['shared_with'])}")
        elif status == "missing_handle_deleted":
            lines.append(f"  missing_handle: {prog} (exported to dump and deleted)")
        elif status == "page_newer_than_row":
            lines.append(
                f"  page_newer_than_row: {prog} ({handle}) "
                f"page v{row['page_version']} > row v{row['row_version']} (page kept, rows deleted)"
            )
        elif status == "published":
            lines.append(f"  published: {prog} -> {handle} ({row['bytes']} B, {row['parts']} part(s))")
        elif status == "rows_changed_since_export":
            lines.append(f"  rows_changed_since_export: {prog} ({handle or 'missing_handle'}) kept untouched")
        else:
            detail = row.get("error") or (
                f"expected {row.get('expected_bytes')} B != actual {row.get('actual_bytes')} B"
                if status == "readback_mismatch"
                else status
            )
            lines.append(f"  {status}: {prog} ({handle}) kept untouched — {detail}")
    return "\n".join(lines)


# @beacon[
#   id=oc-baton-publish@main,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=One-time C7 step 7b attended baton publisher (oc.sh baton_publish [--apply]): verifies stage 7a read-only before Store.open, loads remaining baton rows in one closed read_snapshot, renders whole without truncation, writes one plain timestamped JSON dump and activation-record entry before any page write, reads each unique page once before writing (keeping any page whose title vN is newer than its row as page_newer_than_row and deleting its rows after re-check), otherwise writes/reads back each page outside any transaction, re-checks raw rows and deletes in a short prog write transaction (removed at step 11).,
# ]
def main(
    argv: Sequence[str] | None = None,
    *,
    client_factory: Callable[[], Any] | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        db_path, activation_record, backups_dir, part_max_bytes = _validate_args(args)
        if not args.apply:
            report = dry_run_inventory(
                db_path,
                part_max_bytes=part_max_bytes,
                activation_record=activation_record,
                backups_dir=backups_dir,
            )
            if args.json:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                print(_format_dry_run(report))
            return 0

        assert activation_record is not None and backups_dir is not None
        summary = asyncio.run(
            publish_batons(
                db_path=db_path,
                activation_record=activation_record,
                backups_dir=backups_dir,
                part_max_bytes=part_max_bytes,
                client_factory=client_factory,
                now_fn=now_fn,
            )
        )
    except BatonPublishRefused as exc:
        if args.json:
            print(json.dumps({"ok": False, "code": exc.code, "message": exc.message}, ensure_ascii=False))
        print(f"baton_publish: {exc.message}", file=sys.stderr)
        return 2
    except (StoreError, StaleBuildError, ValueError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "code": type(exc).__name__, "message": str(exc)}, ensure_ascii=False))
        print(f"baton_publish: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(_format_apply_summary(summary))
    return 0 if summary["remaining_rows"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
