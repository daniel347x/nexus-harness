"""The one-time W4-D cutover importer: legacy ConductorState YAML and operation journals into ``prog.bookkeeping``.

What a caller learns:

- ``classify_journal_cohort(...)``: one pre-cutover journal's cohort from its existing ``journal.json`` /
  ``input.json`` shape. ``completed`` maps by age (``<= 90`` days is imported stamped, older is queued for disk
  reclaim), ``abandoned`` is a clean Cohort B row, and a non-terminal journal is Cohort A only when a completed
  Phase 2 is corroborated by at least one real witness (state readback SHA, a planned version at or past the
  imported one, or a tidied log head). Every other non-terminal journal aborts as Cohort C — never guessed.
- ``quarantine_corrupt(journal_dir, *, base_dir=None, now=None)``: the lock-checked operator escape hatch. The
  directory must be exactly ``<base>/<core>/<digest>``; ``_migrate.lock`` and its ``execution.lock`` are held
  ``LOCK_EX | LOCK_NB`` while only that directory moves to ``_quarantine/<ts>-<core>-<digest>``.
- ``await migrate_bookkeeping(store, *, wf, room, ...)``: the cutover itself, fail-closed with zero SQLite writes
  until one final transaction: busy Conductors refused (both ``own_turn`` and the fail-closed ``turn_live``
  fallback), one continuous exclusive lock span across ``_migrate.lock``, every core ``mutation.lock`` and every
  existing ``execution.lock``, a final live ``state_handle`` SHA-256 + version fence after the ``#pinned``
  ``📁 Conductor history`` Docks are set up for live roots (archived read-only roots keep ``history_dock_ap = None``
  with zero Dock writes), then state, items, journals, ``> 90 d`` reclaims and ``migrated_at`` committed atomically.

A dry run answers the same questions and takes the same locks, but creates no Dock, writes no row and leaves
``migrated_at`` unset.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import time
from typing import Any

import yaml

from .bookkeeping import (
    Bookkeeping,
    BookkeepingError,
    HISTORY_DOCK_PIN_REASON,
    arrival_item_key,
    default_bookkeeping_dir,
    in_flight_item_key,
    normalize_outcome,
    normalize_program,
    scope_entry_item_key,
    wait_item_key,
)

MIGRATION_CODES = frozenset({
    "conductor_busy_during_migrate",
    "lock_held_during_migrate",
    "conductor_state_changed_during_migrate",
    "corrupt_conductor_state",
    "corrupt_journal",
    "journal_lock_held",
    "duplicate_journal_sha_mismatch",
    "ambiguous_pre_cutover_phase2",
    "quarantine_path_invalid",
})

_AP_HANDLE = re.compile(r"^\[ap:[A-Za-z0-9]+\]$")
_AP_PREFIX = re.compile(r"^\s*\[ap:[A-Za-z0-9]+\]\s*")
_TRAILING_TAGS = re.compile(r"(?:\s+#[\w-]+)+\s*$")
_STATE_KEY_LINE = re.compile(r"^\s*conductor_state\s*:", re.M)
_BARE_STATE = re.compile(r"^conductor_state\s*:\s*\n((?:[ \t]+.*\n?)+)", re.M)

_HISTORY_TITLE = "📁 Conductor history"
_HISTORY_PREFIX = "📁 Conductor history · "
_HISTORY_DESCRIPTION = (
    "Bounded Conductor logs, Reports, and run receipts (W4-D); always writable, "
    "frozen children archive individually."
)
_ARCHIVED_ERROR = "archived_node_read_only"

_ROOM_LIMIT = 500
_RECENT_SECONDS = 90 * 86400

_STEP_PHASE = "record and human"
_HANDOFF_PHASE = "write the baton"
_STEP_TOUCHED = ("state before start", "record and human")
_HANDOFF_TOUCHED = ("log and tidy", "write the baton")
_STEP_LATER = ("start", "card and parse", "wait")
_HANDOFF_LATER = ("check records", "file the account", "link HTML", "freeze",
                  "seat the successor", "record successor", "card")
_STEP_EFFECT_PREFIXES = ("state field:", "step log ", "state before start", "record and human")
_HANDOFF_EFFECT_PREFIXES = ("handoff log ", "state field:", "write the baton", "log and tidy")
_LATER_STATUSES = ("in progress", "completed", "failed", "unknown")

_PROMOTED_STATE_KEYS = frozenset({
    "schema_version", "version", "updated", "next_step", "next_reads", "pending_halt",
    "handoff", "handoff_status", "in_flight", "waits", "wait", "active_scopes",
    "unreviewed_arrivals", "log_head",
})

_JSON = dict(ensure_ascii=False, sort_keys=True, default=str)


class MigrationError(BookkeepingError):
    """A fail-closed cutover refusal: a stable machine ``code`` and its evidence in ``details``."""

    def __init__(self, message: str, *, code: str, details: dict[str, Any] | None = None):
        if code not in MIGRATION_CODES:
            raise ValueError(f"unknown migration error code {code!r}")
        super().__init__(message, code=code)
        self.details = dict(details or {})


# ---------------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------------


class _UniqueLoader(yaml.SafeLoader):
    """A YAML loader whose mappings have exactly one value for each key."""


def _unique_mapping(loader, node, deep=False):
    loader.flatten_mapping(node)
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in result
        except TypeError:
            raise yaml.constructor.ConstructorError(
                None, None, "a YAML mapping key must be a scalar", key_node.start_mark
            ) from None
        if duplicate:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate YAML key: {key}", key_node.start_mark
            )
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)
# A live ConductorState's timestamps stay their authored strings, never PyYAML datetime objects.
_UniqueLoader.add_constructor("tag:yaml.org,2002:timestamp", lambda loader, node: loader.construct_scalar(node))


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _epoch(value: Any) -> float | None:
    """An ISO-8601 string or a numeric epoch as finite epoch seconds, else ``None``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        parsed = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            pass
        else:
            return number if math.isfinite(number) else None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    return None


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _ap(value: Any) -> str | None:
    if isinstance(value, str) and _AP_HANDLE.fullmatch(value.strip()):
        return value.strip()
    return None


def _title(row: Any) -> str:
    """A row's ordinary title: no leading AP-ID and no trailing ``#tags``."""
    if not isinstance(row, Mapping):
        return ""
    text = str(row.get("title") or row.get("name") or "")
    return _TRAILING_TAGS.sub("", _AP_PREFIX.sub("", text)).strip()


def _is_history_dock(row: Any, root_id: Any) -> bool:
    """The one local direct child that is this program's bounded Conductor history Dock."""
    if not isinstance(row, Mapping) or row.get("parent_id") != root_id:
        return False
    title = _title(row)
    if title == _HISTORY_TITLE:
        return True
    return title.startswith(_HISTORY_PREFIX) and bool(title[len(_HISTORY_PREFIX):].strip())


def _row_ap(row: Any) -> str | None:
    if not isinstance(row, Mapping):
        return None
    direct = _ap(row.get("ap_id"))
    if direct:
        return direct
    match = re.match(r"^\s*(\[ap:[A-Za-z0-9]+\])", str(row.get("name") or ""))
    if match:
        return _ap(match.group(1))
    return _ap(row.get("id")) or _ap(row.get("uuid"))


def _json_payload(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _read_json_object(path: Path) -> dict[str, Any]:
    text = Path(path).read_bytes().decode("utf-8")
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("not a JSON object")
    return value


def _sequence(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _json_text(value: Any, fallback: str) -> str:
    return json.dumps(value, **_JSON) if value is not None else fallback


def _read_state(note: str) -> tuple[str, dict[str, Any] | None]:
    """The one ``conductor_state:`` mapping in a note, strict about duplicate keys and blocks.

    Returns ``("ok", document)``, ``("absent", None)`` when the note declares no such record, or
    ``("invalid", None)`` / ``("duplicate", None)`` when a declared record cannot be one exact mapping.
    """
    text = note or ""
    candidates = [body for body in re.findall(r"```(?:yaml|yml)?\s*\n(.*?)```", text, re.S)
                  if _STATE_KEY_LINE.search(body)]
    saw_key = bool(candidates)
    if not candidates:
        match = _BARE_STATE.search(text)
        if match:
            candidates = ["conductor_state:\n" + match.group(1)]
            saw_key = True
        elif _STATE_KEY_LINE.search(text):
            saw_key = True
    found: list[dict[str, Any]] = []
    for body in candidates:
        try:
            value = yaml.load(body, Loader=_UniqueLoader)
        except yaml.YAMLError:
            continue
        if isinstance(value, dict) and isinstance(value.get("conductor_state"), dict):
            found.append(dict(value["conductor_state"]))
    if len(found) > 1:
        return "duplicate", None
    if found:
        return "ok", found[0]
    return ("invalid", None) if saw_key else ("absent", None)


def _steps_by_name(steps: Any) -> dict[str, dict[str, Any]]:
    """Operation-journal steps as ``{name: entry}``, for both stored shapes (dict or list)."""
    rows: dict[str, dict[str, Any]] = {}
    if isinstance(steps, Mapping):
        for name, entry in steps.items():
            if isinstance(entry, Mapping):
                rows[str(name)] = dict(entry)
            elif isinstance(entry, str):
                rows[str(name)] = {"status": entry}
    elif isinstance(steps, (list, tuple)):
        for entry in steps:
            if isinstance(entry, Mapping) and entry.get("name"):
                rows[str(entry["name"])] = dict(entry)
    return rows


def _effect_names(effects: Any) -> list[str]:
    """The journal's effect keys, for both its dict form and its exported list form."""
    if isinstance(effects, Mapping):
        return [str(key) for key in effects]
    names = []
    for entry in _sequence(effects):
        if isinstance(entry, Mapping) and entry.get("name") is not None:
            names.append(str(entry["name"]))
        elif isinstance(entry, str):
            names.append(entry)
    return names


def _planned_after_version(input_data: Any, journal_data: Mapping[str, Any]) -> int | None:
    plan = _mapping(input_data).get("plan") if input_data is not None else None
    state_plan = _mapping(plan).get("state_plan") if plan is not None else None
    after = _mapping(state_plan).get("after") if state_plan is not None else None
    value = _mapping(after).get("version") if after is not None else None
    if value is None:
        value = journal_data.get("after_version")
    return _int_or_none(value)


def _phase_timestamp(steps: Mapping[str, Mapping[str, Any]], phase: str, fallback: float) -> float:
    """The Phase-2 step's own completion time when it recorded one, else the journal's last write."""
    entry = steps.get(phase) or {}
    for key in ("completed_at", "finished_at", "at", "updated_at", "since"):
        value = _epoch(entry.get(key))
        if value is not None:
            return value
    return fallback


def _corrupt_journal(journal_dir: Path, detail: Any) -> MigrationError:
    return MigrationError(
        f"corrupt journal at {journal_dir}; run oc.sh room bookkeeping migrate "
        f"--quarantine-corrupt {journal_dir}: {detail}",
        code="corrupt_journal",
        details={"dir": str(journal_dir)},
    )


# ---------------------------------------------------------------------------------
# Cohort classification
# ---------------------------------------------------------------------------------


# @beacon[
#   id=engine-prog@classify_journal_cohort,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=Classifies one pre-cutover operation journal fail-closed: completed by 90-day age, Cohort A with a real Phase-2 witness or a partial Phase-2 strictly superseded by a newer imported state version, Cohort B cleanly pre-Phase-2, and Cohort C aborts the whole cutover on current-head or unwitnessed ambiguity.,
# ]
def classify_journal_cohort(
    journal_data: Mapping[str, Any],
    input_data: Mapping[str, Any] | None,
    *,
    imported_state: Mapping[str, Any],
    imported_note_sha256: str,
    imported_yaml_version: int,
    now: float,
) -> tuple[str, dict[str, Any]]:
    """One journal's import cohort and row metadata; ambiguity raises ``ambiguous_pre_cutover_phase2``."""
    if not isinstance(journal_data, Mapping):
        raise MigrationError("an operation journal is not a JSON object", code="corrupt_journal")
    operation = str(journal_data.get("operation") or journal_data.get("operation_id") or "").strip()
    if not operation:
        raise MigrationError("an operation journal names no operation", code="corrupt_journal")
    kind = journal_data.get("kind")
    if kind not in ("step", "handoff"):
        raise MigrationError(
            f"operation journal {operation} has kind {kind!r}", code="corrupt_journal"
        )
    raw_outcome = journal_data.get("outcome")
    try:
        sql_outcome = normalize_outcome(raw_outcome) if isinstance(raw_outcome, str) else None
    except BookkeepingError:
        sql_outcome = None
    if sql_outcome is None:
        raise MigrationError(
            f"operation journal {operation} has outcome {raw_outcome!r}", code="corrupt_journal"
        )

    stamp_now = float(now)
    steps = _steps_by_name(journal_data.get("steps"))
    effects = journal_data.get("effects")
    after_version = _planned_after_version(input_data, journal_data)
    finished_at = _epoch(journal_data.get("finished_at"))
    updated_at = _epoch(journal_data.get("updated_at"))
    fallback = finished_at if finished_at is not None else (
        updated_at if updated_at is not None else stamp_now
    )

    if sql_outcome == "completed":
        # Completed work is imported stamped inside 90 days, otherwise only queued for disk reclaim.
        if stamp_now - fallback <= _RECENT_SECONDS:
            state_version = int(after_version) if after_version is not None else int(imported_yaml_version)
            return "completed_recent", {
                "outcome": "completed",
                "phase2_committed_at": fallback,
                "phase2_state_version": state_version,
                "finished_at": fallback,
            }
        return "completed_old", {"outcome": "completed", "finished_at": fallback}

    if sql_outcome == "abandoned":
        return "cohort_b", {
            "outcome": "abandoned",
            "phase2_committed_at": None,
            "phase2_state_version": None,
            "finished_at": fallback,
        }

    # Non-terminal and failed journals: locate the Phase-2 step for this operation kind.
    phase = _STEP_PHASE if kind == "step" else _HANDOFF_PHASE
    touched = _STEP_TOUCHED if kind == "step" else _HANDOFF_TOUCHED
    prefixes = _STEP_EFFECT_PREFIXES if kind == "step" else _HANDOFF_EFFECT_PREFIXES
    later = _STEP_LATER if kind == "step" else _HANDOFF_LATER

    def status(name: str) -> str | None:
        entry = steps.get(name)
        return entry.get("status") if isinstance(entry, Mapping) else None

    effect_names = _effect_names(effects)
    state_effects = any(name.startswith(prefixes) for name in effect_names)
    partial_phase = any(status(name) == "in progress" for name in touched)
    partial_phase = partial_phase or (state_effects and status(phase) != "completed")
    contradiction = (
        status(phase) == "completed"
        and after_version is not None
        and int(imported_yaml_version) < int(after_version)
    )
    if partial_phase and not contradiction and after_version is not None and int(after_version) < int(imported_yaml_version):
        phase2_committed_at = _phase_timestamp(steps, phase, fallback)
        return "cohort_a", {
            "outcome": sql_outcome,
            "phase2_committed_at": phase2_committed_at,
            "phase2_state_version": int(after_version),
            "finished_at": fallback if sql_outcome == "failed" else None,
        }
    if partial_phase or contradiction:
        raise MigrationError(
            f"operation journal {operation} is a half-applied pre-cutover Phase 2 "
            f"({kind}, phase {phase!r}, imported version {imported_yaml_version}, "
            f"planned version {after_version})",
            code="ambiguous_pre_cutover_phase2",
            details={"operation": operation, "kind": kind, "phase2_committed_at": fallback},
        )

    progressed = status(phase) == "completed" or any(
        status(name) in _LATER_STATUSES for name in later
    )
    state_readback = journal_data.get("state_readback")
    readback_sha = (
        state_readback.get("note_sha256") if isinstance(state_readback, Mapping) else None
    )
    produce = _mapping(journal_data.get("produce"))
    witnesses = [
        bool(imported_note_sha256) and readback_sha == imported_note_sha256,
        after_version is not None and int(after_version) <= int(imported_yaml_version),
        bool(journal_data.get("tidied_state"))
        and imported_state.get("log_head") is not None
        and imported_state.get("log_head") == produce.get("log"),
    ]
    if progressed and any(witnesses):
        phase2_committed_at = _phase_timestamp(steps, phase, fallback)
        return "cohort_a", {
            "outcome": sql_outcome,
            "phase2_committed_at": phase2_committed_at,
            "phase2_state_version": int(imported_yaml_version),
            "finished_at": fallback if sql_outcome == "failed" else None,
        }

    untouched = all(status(name) is None for name in touched)
    clean_pre_phase2 = (
        untouched
        and not state_effects
        and not isinstance(state_readback, Mapping)
        and not journal_data.get("tidied_state")
    )
    if clean_pre_phase2:
        return "cohort_b", {
            "outcome": sql_outcome,
            "phase2_committed_at": None,
            "phase2_state_version": None,
            "finished_at": fallback if sql_outcome == "failed" else None,
        }

    raise MigrationError(
        f"operation journal {operation} is ambiguous before cutover: Phase-2 step {phase!r} "
        f"is {status(phase)!r} and no real witness corroborates it",
        code="ambiguous_pre_cutover_phase2",
        details={"operation": operation, "kind": kind},
    )


# ---------------------------------------------------------------------------------
# Lock-checked quarantine
# ---------------------------------------------------------------------------------


@contextmanager
def _exclusive(path: Path, *, code: str) -> Iterator[Path]:
    """One non-blocking exclusive lock file, released however the caller leaves."""
    path = Path(path)
    stream = path.open("a+b")
    try:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise MigrationError(
                f"the lock {path} is held by another operation; nothing was changed",
                code=code,
                details={"lock_path": str(path)},
            ) from None
        yield path
    finally:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        finally:
            stream.close()


# @beacon[
#   id=engine-prog@quarantine_corrupt,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=Moves exactly one corrupt <base>/<core>/<digest> journal directory into _quarantine while holding _migrate.lock and its execution.lock non-blocking; a held lock or any path outside that one shape refuses with zero filesystem change.,
# ]
def quarantine_corrupt(
    journal_dir: str | Path,
    *,
    base_dir: Path | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Lock-checked, path-confined quarantine of one corrupt operation-journal directory."""
    root = (Path(base_dir) if base_dir is not None else default_bookkeeping_dir()).resolve()
    target = Path(journal_dir).resolve()
    confined = (
        target.is_relative_to(root)
        and target != root
        and target.parent != root
        and target.parent.parent == root
        and target.parent.name != "_quarantine"
        and target.is_dir()
    )
    if not confined:
        raise MigrationError(
            f"{target} is not a journal directory <base>/<core>/<digest> beneath {root}",
            code="quarantine_path_invalid",
            details={"path": str(target), "base_dir": str(root)},
        )
    stamp = float(time.time()) if now is None else float(now)
    destination = root / "_quarantine" / f"{int(stamp)}-{target.parent.name}-{target.name}"
    with ExitStack() as stack:
        stack.enter_context(_exclusive(root / "_migrate.lock", code="journal_lock_held"))
        stack.enter_context(_exclusive(target / "execution.lock", code="journal_lock_held"))
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(target), str(destination))
    return {
        "ok": True,
        "source": str(target),
        "destination": str(destination),
        "quarantined_at": stamp,
    }


# ---------------------------------------------------------------------------------
# Discovery helpers (Room and Workflowy boundaries)
# ---------------------------------------------------------------------------------


def _room_page(call: Any, *, what: str, **kwargs: Any) -> list[Any]:
    """Every row of one paged Room listing; an unreadable page aborts before any migration write."""
    rows: list[Any] = []
    cursor: str | None = None
    seen: set[str] = set()
    while True:
        answer = call(limit=_ROOM_LIMIT, cursor=cursor, **kwargs)
        if not isinstance(answer, Mapping) or answer.get("ok") is not True:
            error = answer.get("error") if isinstance(answer, Mapping) else answer
            raise BookkeepingError(
                f"the {what} list is unavailable: {error}", code="room_unavailable"
            )
        rows.extend(answer.get("items") or [])
        if not answer.get("has_more"):
            return rows
        next_cursor = answer.get("next_cursor")
        if next_cursor is None or next_cursor in seen:
            return rows
        seen.add(next_cursor)
        cursor = next_cursor


def _busy_conductors(room: Any) -> list[dict[str, Any]]:
    """Every live current Conductor mid-turn, from ``own_turn`` where it exists and the fail-closed ``turn_live``."""
    busy = []
    for row in _room_page(room.sessions, what="session"):
        if not isinstance(row, Mapping):
            continue
        if str(row.get("role") or "").lower() != "conductor":
            continue
        if str(row.get("state") or "").lower() in ("ended", "closed", "gone"):
            continue
        assessment = row.get("assessment") if isinstance(row.get("assessment"), Mapping) else {}
        tenure = row.get("tenure") if isinstance(row.get("tenure"), Mapping) else {}
        lifecycle = assessment.get("lifecycle") if isinstance(assessment.get("lifecycle"), Mapping) else {}
        if tenure.get("current") is False and str(lifecycle.get("process_state") or "").lower() == "none":
            continue
        work = assessment.get("work") if isinstance(assessment.get("work"), Mapping) else {}
        own_turn = work.get("own_turn")
        if own_turn == "busy" or (
            own_turn is None
            and (row.get("turn_live") is True or work.get("turn_live") is True)
        ):
            busy.append({"session": row.get("id"), "program": row.get("program")})
    return busy


def _selected_programs(programs: Sequence[str] | None) -> list[str] | None:
    if programs is None:
        return None
    return sorted({normalize_program(str(program)) for program in programs})


def _room_programs(room: Any) -> list[str]:
    handles: list[str] = []
    for row in _room_page(room.programs, what="program", include_sealed=False):
        if not isinstance(row, Mapping):
            continue
        if str(row.get("kind") or "full") != "full":
            continue
        handle = row.get("program") or row.get("handle")
        if not handle:
            continue
        try:
            normalized = normalize_program(str(handle))
        except BookkeepingError:
            continue
        if normalized not in handles:
            handles.append(normalized)
    return sorted(handles)


async def _root_children(wf: Any, program: str) -> tuple[str, list[dict[str, Any]], bool]:
    """The program root's id, its exact direct children at depth 1, and whether it is archived."""
    raw = await wf.call("node", "scry", {
        "root_handle": program,
        "depth": 1,
        "allow_anchor_dock": True,
        "size_limit": 0,
    })
    payload = _json_payload(raw)
    if (
        not isinstance(payload, Mapping)
        or payload.get("success") is False
        or payload.get("error")
        or not isinstance(payload.get("root"), Mapping)
    ):
        raise MigrationError(
            f"{program}'s children could not be read: {str(raw)[:300]}",
            code="corrupt_conductor_state",
            details={"program": program},
        )
    root = payload["root"]
    rows = [dict(row) for row in payload.get("children") or [] if isinstance(row, Mapping)]
    root_id = root.get("id") or root.get("uuid") or program
    archived = bool(payload.get("archived") or payload.get("archive_warning"))
    return str(root_id), rows, archived


# ---------------------------------------------------------------------------------
# Program state and open items
# ---------------------------------------------------------------------------------


def _unhandled_returns(base_dir: Path, program: str) -> list[dict[str, Any]]:
    """The program's complete, still-unhandled return observations (``returns.jsonl``)."""
    path = Path(base_dir) / program[4:-1] / "returns.jsonl"
    if not path.exists():
        return []
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise MigrationError(
            f"{program}'s return observations are unreadable at {path}: {error}",
            code="corrupt_conductor_state",
            details={"program": program, "path": str(path)},
        ) from error
    complete = raw[: raw.rfind(b"\n") + 1]
    merged: dict[str, dict[str, Any]] = {}
    for line in complete.splitlines():
        try:
            row = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise MigrationError(
                f"{program}'s return observations are malformed at {path}: {error}",
                code="corrupt_conductor_state",
                details={"program": program, "path": str(path)},
            ) from None
        if not isinstance(row, Mapping) or not row.get("return_id"):
            continue
        identifier = str(row["return_id"])
        previous = merged.get(identifier, {})
        if previous.get("handled_at") and not row.get("handled_at"):
            continue
        merged[identifier] = {**previous, **dict(row)}
    return [row for row in merged.values() if not row.get("handled_at")]


def _state_items(
    program: str, document: Mapping[str, Any], *, base_dir: Path, stamp: float
) -> list[dict[str, Any]]:
    """The program's open baton rows in their four item kinds, keyed deterministically."""
    items: dict[tuple[str, str], dict[str, Any]] = {}

    def add(kind: str, key: Any, *, socket: Any = None, session: Any = None,
            payload: Mapping[str, Any] | None = None, opened_at: Any = None) -> None:
        identifier = str(key or "").strip()
        if not identifier:
            return
        entry = (kind, identifier)
        if entry in items:
            return
        items[entry] = {
            "program": program,
            "item_kind": kind,
            "item_key": identifier,
            "socket_ap": _ap(socket),
            "session_id": str(session) if session is not None else None,
            "payload": dict(payload or {}),
            "opened_at": _epoch(opened_at) if _epoch(opened_at) is not None else stamp,
        }

    for index, entry in enumerate(_sequence(document.get("in_flight"))):
        if not isinstance(entry, Mapping):
            continue
        add("in_flight",
            in_flight_item_key(entry, index) or f"in_flight-{index}",
            socket=entry.get("socket"),
            session=entry.get("session_id") or entry.get("session"),
            payload=entry,
            opened_at=entry.get("since") or entry.get("opened_at"))

    waits = document.get("waits")
    if waits is None:
        waits = document.get("wait")
    for index, entry in enumerate(_sequence(waits)):
        if not isinstance(entry, Mapping):
            continue
        add("wait",
            wait_item_key(entry, index) or f"wait-{index}",
            socket=entry.get("socket"),
            session=entry.get("session_id") or entry.get("session"),
            payload=entry,
            opened_at=entry.get("since") or entry.get("opened_at"))

    for index, entry in enumerate(_sequence(document.get("active_scopes"))):
        if isinstance(entry, Mapping):
            handle = scope_entry_item_key(entry, index)
            payload = dict(entry)
        else:
            handle = scope_entry_item_key(entry, index)
            payload = {"handle": entry}
        add("scope_entry", handle or f"scope-{index}", payload=payload)

    handoff = _mapping(document.get("handoff"))
    arrival_index = 0
    for entry in _sequence(handoff.get("unhandled_returns")):
        if not isinstance(entry, Mapping):
            continue
        add("unreviewed_arrival",
            arrival_item_key(entry, arrival_index) or f"arrival-{arrival_index}",
            socket=entry.get("socket"),
            session=entry.get("session_id") or entry.get("session"),
            payload=entry,
            opened_at=entry.get("returned_at") or entry.get("at"))
        arrival_index += 1
    for entry in _unhandled_returns(base_dir, program):
        if not isinstance(entry, Mapping):
            continue
        add("unreviewed_arrival",
            arrival_item_key(entry, arrival_index) or f"arrival-{arrival_index}",
            socket=entry.get("socket"),
            session=entry.get("session_id") or entry.get("session"),
            payload=entry,
            opened_at=entry.get("returned_at") or entry.get("at"))
        arrival_index += 1

    return list(items.values())


async def _preflight_program(
    wf: Any, program: str, *, base_dir: Path, stamp: float
) -> dict[str, Any] | None:
    """Read one program's exact state and open items; ``None`` means it has no full ConductorState."""
    try:
        _, root_note = await wf.read_note(program)
    except Exception as error:
        raise MigrationError(
            f"the program root {program} is unreadable: {error}",
            code="corrupt_conductor_state",
            details={"program": program},
        ) from error
    if re.search(r"^\s*quick_state\s*:", root_note or "", re.M):
        return None  # a quick program keeps its state on the root and is not cut over

    root_id, rows, archived = await _root_children(wf, program)
    from oc_registry import state_node

    node, _pointer, _source, error = state_node(
        {"id": root_id, "name": program, "note": root_note, "ap_id": program}, rows
    )
    if error:
        raise MigrationError(
            f"{program}: {error}",
            code="corrupt_conductor_state",
            details={"program": program},
        )
    if node is None:
        return None

    state_handle = _row_ap(node) or str(
        node.get("id") or node.get("uuid") or ""
    ).strip()
    if not state_handle:
        raise MigrationError(
            f"{program}'s ConductorState has no handle",
            code="corrupt_conductor_state",
            details={"program": program},
        )
    try:
        _, note = await wf.read_note(state_handle)
    except Exception as error:
        raise MigrationError(
            f"{program}'s ConductorState {state_handle} is unreadable: {error}",
            code="corrupt_conductor_state",
            details={"program": program, "state_handle": state_handle},
        ) from error

    status, document = _read_state(note)
    if status != "ok" or document is None:
        raise MigrationError(
            f"{program}'s ConductorState {state_handle} does not parse as one mapping "
            f"({status})",
            code="corrupt_conductor_state",
            details={"program": program, "state_handle": state_handle},
        )
    version = document.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise MigrationError(
            f"{program}'s ConductorState {state_handle} has version {version!r}",
            code="corrupt_conductor_state",
            details={"program": program, "state_handle": state_handle},
        )

    dock_row = next((row for row in rows if _is_history_dock(row, root_id)), None)
    dock = None
    if dock_row is not None:
        dock = _row_ap(dock_row)
        if dock is None:
            identifier = str(dock_row.get("id") or dock_row.get("uuid") or "").strip()
            dock = await _resolve_ap(wf, identifier) if identifier else None
        if dock is None:
            raise MigrationError(
                f"{program}'s existing {_HISTORY_TITLE} Dock carries no [ap:] handle",
                code="corrupt_conductor_state",
                details={"program": program},
            )

    return {
        "program": program,
        "state_handle": state_handle,
        "note_sha256": _sha256(note),
        "yaml_version": version,
        "state": document,
        "root_id": root_id,
        "dock": dock,
        "archived": archived,
        "items": _state_items(program, document, base_dir=base_dir, stamp=stamp),
    }


# ---------------------------------------------------------------------------------
# Journal planning
# ---------------------------------------------------------------------------------


def _journal_program(journal_data: Mapping[str, Any], core: str) -> str:
    candidate = journal_data.get("program")
    if isinstance(candidate, str):
        try:
            return normalize_program(candidate)
        except BookkeepingError:
            pass
    try:
        return normalize_program(f"[ap:{core}]")
    except BookkeepingError:
        raise MigrationError(
            f"journal directory core {core!r} names no program", code="corrupt_journal"
        ) from None


def _journal_sha(journal_dir: Path) -> str | None:
    """One journal directory's input SHA-256 for the duplicate-key fence; unreadable is the planner's error."""
    try:
        data = _read_json_object(journal_dir / "journal.json")
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    sha = data.get("input_sha256")
    if not isinstance(sha, str) or not sha.strip():
        try:
            sha = _read_json_object(journal_dir / "input.json").get("input_sha256")
        except (OSError, UnicodeDecodeError, ValueError):
            return None
    return sha.strip() if isinstance(sha, str) and sha.strip() else None


def _plan_journal(
    journal_dir: Path,
    core: str,
    imports: Mapping[str, dict[str, Any]],
    stamp: float,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
    """Validate one journal directory whole and return its row (or reclaim row) and cohort."""
    journal_path = journal_dir / "journal.json"
    try:
        journal_data = _read_json_object(journal_path)
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise _corrupt_journal(journal_dir, error) from None

    raw_outcome = journal_data.get("outcome")
    try:
        sql_outcome = normalize_outcome(raw_outcome) if isinstance(raw_outcome, str) else None
    except BookkeepingError:
        sql_outcome = None
    if sql_outcome is None:
        raise _corrupt_journal(journal_dir, f"outcome {raw_outcome!r}")

    input_path = journal_dir / "input.json"
    input_data: dict[str, Any] | None = None
    input_error: Any = None
    if input_path.exists():
        try:
            input_data = _read_json_object(input_path)
        except (OSError, UnicodeDecodeError, ValueError) as error:
            input_error = error
    if input_error is not None and sql_outcome not in ("completed", "abandoned"):
        raise _corrupt_journal(journal_dir, f"input.json: {input_error}")

    try:
        program = _journal_program(journal_data, core)
    except MigrationError as error:
        raise _corrupt_journal(journal_dir, str(error)) from None
    imported = imports.get(program)
    if imported is None and sql_outcome not in ("completed", "abandoned"):
        raise MigrationError(
            f"journal at {journal_dir} is {sql_outcome} but its program {program} has no imported state",
            code="ambiguous_pre_cutover_phase2",
            details={"dir": str(journal_dir), "program": program},
        )
    imported_state = imported["state"] if imported is not None else {}
    imported_sha = imported["note_sha256"] if imported is not None else ""
    imported_version = imported["yaml_version"] if imported is not None else 0

    try:
        cohort, metadata = classify_journal_cohort(
            journal_data,
            input_data,
            imported_state=imported_state,
            imported_note_sha256=imported_sha,
            imported_yaml_version=imported_version,
            now=stamp,
        )
    except MigrationError as error:
        if error.code != "corrupt_journal":
            raise
        raise _corrupt_journal(journal_dir, str(error)) from None

    journal_key = f"{core.upper()}:{journal_dir.name}"
    if cohort == "completed_old":
        return None, {
            "path": str(journal_dir),
            "journal_key": journal_key,
            "kind": "journal_dir",
            "queued_at": stamp,
        }, cohort

    operation_id = str(
        journal_data.get("operation") or journal_data.get("operation_id") or ""
    ).strip()
    if not operation_id:
        raise _corrupt_journal(journal_dir, "the journal names no operation")
    kind = journal_data.get("kind")
    if kind not in ("step", "handoff"):
        raise _corrupt_journal(journal_dir, f"kind {kind!r}")
    input_sha = journal_data.get("input_sha256")
    if not isinstance(input_sha, str) or not input_sha.strip():
        input_sha = (input_data or {}).get("input_sha256")
    if not isinstance(input_sha, str) or not input_sha.strip():
        raise _corrupt_journal(journal_dir, "no input SHA-256")
    input_bytes = _int_or_none(journal_data.get("input_bytes"))
    if input_bytes is None:
        submitted = (input_data or {}).get("submitted")
        input_bytes = len(submitted.encode("utf-8")) if isinstance(submitted, str) else 0
    if input_bytes < 0:
        raise _corrupt_journal(journal_dir, f"input bytes {input_bytes!r}")

    instruction = journal_data.get("instruction")
    instruction_ref = str(instruction) if instruction is not None else None
    produce = _mapping(journal_data.get("produce"))
    receipt_ap = _ap(produce.get("receipt"))
    try:
        modified = journal_path.stat().st_mtime
    except OSError:
        modified = stamp
    started_at = _epoch(journal_data.get("started_at"))
    if started_at is None:
        started_at = modified
    updated_at = _epoch(journal_data.get("updated_at"))
    if updated_at is None:
        updated_at = started_at
    finished_at = _epoch(journal_data.get("finished_at"))
    if finished_at is None:
        finished_at = _epoch(metadata.get("finished_at"))
    next_step = journal_data.get("next")
    summary = {
        "outcome": raw_outcome,
        "operation": operation_id,
        "kind": kind,
        "cohort": cohort,
        "next": next_step if isinstance(next_step, str) else None,
    }
    row = {
        "journal_key": journal_key,
        "program": program,
        "operation_id": operation_id,
        "kind": kind,
        "instruction_ref": instruction_ref,
        "input_sha256": input_sha.strip(),
        "input_bytes": input_bytes,
        "outcome": metadata["outcome"],
        "phase2_committed_at": metadata.get("phase2_committed_at"),
        "phase2_state_version": metadata.get("phase2_state_version"),
        "receipt_ap": receipt_ap,
        "journal_dir": str(journal_dir),
        "journal_path": str(journal_path),
        "summary_json": json.dumps(summary, **_JSON),
        "started_at": started_at,
        "updated_at": updated_at,
        "finished_at": finished_at,
    }
    return row, None, cohort


# ---------------------------------------------------------------------------------
# Workflowy history Dock setup and the final fence
# ---------------------------------------------------------------------------------


async def _resolve_ap(wf: Any, handle: str) -> str | None:
    try:
        reply = await wf.call("node", "resolve", {"node_handle": handle})
    except Exception:  # a resolution failure is reported by the caller, not hidden as success
        return None
    payload = _json_payload(reply)
    if not isinstance(payload, Mapping):
        return None
    detail = payload.get("detail") if isinstance(payload.get("detail"), Mapping) else {}
    return _ap(payload.get("ap_id")) or _ap(detail.get("ap_id"))


def _is_archived_error(result: Any) -> bool:
    """Whether a NEXUS tool reply or exception carries the typed ``archived_node_read_only`` code."""
    from workflowy_invocation import tool_error_code

    return tool_error_code(result) == _ARCHIVED_ERROR


async def _create_history_dock(wf: Any, program: str) -> str | None:
    try:
        reply = await wf.call("anchor", "dock.create", {
            "parent_handle": program,
            "topic": f"{_HISTORY_TITLE} · {program}",
            "description": _HISTORY_DESCRIPTION,
            "local": True,
            "ap_id": "auto",
            "record_kind": "scope",
        })
    except Exception as error:
        if _is_archived_error(error):
            return None
        raise
    payload = _json_payload(reply)
    if (
        not isinstance(payload, Mapping)
        or payload.get("success") is False
        or payload.get("error")
    ):
        if _is_archived_error(payload if payload is not None else reply):
            return None
        raise RuntimeError(
            f"the history Dock for {program} was not acknowledged: {str(reply)[:300]}"
        )
    detail = payload.get("detail") if isinstance(payload.get("detail"), Mapping) else {}
    handle = _ap(detail.get("ap_id")) or _ap(payload.get("ap_id"))
    if handle:
        return handle
    uuid = (
        detail.get("uuid")
        or payload.get("uuid")
        or (detail.get("root_node_ids") or [None])[0]
        or (payload.get("root_node_ids") or [None])[0]
    )
    if uuid:
        resolved = await _resolve_ap(wf, str(uuid))
        if resolved:
            return resolved
    raise RuntimeError(
        f"the history Dock for {program} returned no [ap:] handle: {str(reply)[:300]}"
    )


async def _pin_history_dock(wf: Any, handle: str) -> None:
    try:
        reply = await wf.call("node", "pin", {
            "handles": [handle],
            "reason": HISTORY_DOCK_PIN_REASON,
            "by": "oc.sh room bookkeeping migrate",
        })
    except Exception as error:
        if _is_archived_error(error):
            return
        raise
    payload = _json_payload(reply)
    if isinstance(payload, Mapping) and (
        payload.get("success") is False or payload.get("error")
    ):
        if _is_archived_error(payload):
            return
        raise RuntimeError(f"the history Dock {handle} could not be pinned: {str(reply)[:300]}")


async def _fence_program(wf: Any, imported: Mapping[str, Any]) -> None:
    """The final live read: any direct-MCP or GUI drift aborts before the one SQLite write."""
    _, note = await wf.read_note(imported["state_handle"])
    live_sha = _sha256(note)
    status, document = _read_state(note)
    live_version = document.get("version") if status == "ok" and document is not None else None
    if live_sha != imported["note_sha256"] or live_version != imported["yaml_version"]:
        raise MigrationError(
            f"{imported['program']}'s ConductorState changed during the cutover "
            f"(note {imported['note_sha256'][:12]} -> {live_sha[:12]}, "
            f"version {imported['yaml_version']} -> {live_version})",
            code="conductor_state_changed_during_migrate",
            details={
                "program": imported["program"],
                "expected_sha256": imported["note_sha256"],
                "actual_sha256": live_sha,
                "expected_version": imported["yaml_version"],
                "actual_version": live_version,
            },
        )


# ---------------------------------------------------------------------------------
# The single transaction
# ---------------------------------------------------------------------------------


def _state_values(imported: Mapping[str, Any], dock: str | None, stamp: float) -> tuple:
    document = imported["state"]
    handoff_raw = document.get("handoff")
    active = 1 if handoff_raw else 0
    handoff = _mapping(handoff_raw)
    predecessor = handoff.get("predecessor")
    if isinstance(predecessor, Mapping):
        predecessor_n = _int_or_none(predecessor.get("number"))
    else:
        predecessor_n = _int_or_none(handoff.get("predecessor_n"))
    successor = handoff.get("successor")
    if isinstance(successor, Mapping):
        successor_n = _int_or_none(successor.get("number"))
    else:
        successor_n = _int_or_none(successor) if not isinstance(successor, bool) else None
        if successor_n is None:
            successor_n = _int_or_none(handoff.get("successor_n"))
    notes = handoff.get("chat_only_notes")
    if notes is None:
        notes = handoff.get("chat_notes")
    extra = {key: value for key, value in document.items() if key not in _PROMOTED_STATE_KEYS}
    next_step = document.get("next_step")
    if next_step is None:
        next_step = handoff.get("next_step")
    updated_at = _epoch(document.get("updated"))
    log_head = document.get("log_head")
    return (
        imported["program"],
        imported["state_handle"],
        imported["note_sha256"],
        dock,
        str(log_head) if isinstance(log_head, (str, int)) and not isinstance(log_head, bool) else None,
        str(next_step) if next_step is not None else None,
        json.dumps(_sequence(document.get("next_reads")), **_JSON),
        _json_text(document.get("pending_halt"), None),
        active,
        handoff.get("reason") if isinstance(handoff.get("reason"), str) else None,
        _epoch(handoff.get("stopped_at")),
        predecessor_n,
        successor_n,
        json.dumps(_sequence(notes), **_JSON),
        json.dumps(extra, **_JSON),
        updated_at if updated_at is not None else stamp,
        int(imported["yaml_version"]),
    )


def _insert_state(tx: Any, imported: Mapping[str, Any], dock: str | None, stamp: float) -> None:
    tx.execute(
        "INSERT OR REPLACE INTO prog_conductor_state("
        "program, state_handle, last_rendered_sha256, history_dock_ap, log_head_ap, next_step, "
        "next_reads_json, pending_halt_json, handoff_active, handoff_reason, handoff_stopped_at, "
        "handoff_predecessor_n, handoff_successor_n, handoff_chat_notes_json, state_extra_json, "
        "updated_at, version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        _state_values(imported, dock, stamp),
    )


def _insert_item(tx: Any, item: Mapping[str, Any]) -> None:
    tx.execute(
        "INSERT OR REPLACE INTO prog_conductor_items("
        "program, item_kind, item_key, socket_ap, session_id, status, payload_json, opened_at, "
        "settled_at, version) VALUES (?, ?, ?, ?, ?, 'open', ?, ?, NULL, 1)",
        (
            item["program"],
            item["item_kind"],
            item["item_key"],
            item["socket_ap"],
            item["session_id"],
            json.dumps(item["payload"], **_JSON),
            item["opened_at"],
        ),
    )


def _insert_journal(tx: Any, row: Mapping[str, Any]) -> None:
    tx.execute(
        "INSERT OR REPLACE INTO prog_operation_journals("
        "journal_key, program, operation_id, kind, instruction_ref, input_sha256, input_bytes, "
        "outcome, phase2_committed_at, phase2_state_version, receipt_ap, journal_dir, journal_path, "
        "summary_json, started_at, updated_at, finished_at, version) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
        (
            row["journal_key"],
            row["program"],
            row["operation_id"],
            row["kind"],
            row["instruction_ref"],
            row["input_sha256"],
            row["input_bytes"],
            row["outcome"],
            row["phase2_committed_at"],
            row["phase2_state_version"],
            row["receipt_ap"],
            row["journal_dir"],
            row["journal_path"],
            row["summary_json"],
            row["started_at"],
            row["updated_at"],
            row["finished_at"],
        ),
    )


# ---------------------------------------------------------------------------------
# The cutover
# ---------------------------------------------------------------------------------


async def _migrate_locked(
    store: Any,
    *,
    wf: Any,
    root: Path,
    handles: list[str],
    selected_cores: set[str] | None,
    dry_run: bool,
    stamp: float,
) -> dict[str, Any]:
    """Steps 3–7, run under the caller's continuous exclusive lock span."""
    with ExitStack() as stack:
        cores: list[Path] = []
        if root.exists():
            stack.enter_context(_exclusive(root / "_migrate.lock", code="lock_held_during_migrate"))
            cores = sorted(
                (path for path in root.iterdir() if path.is_dir() and path.name != "_quarantine"),
                key=lambda path: path.name,
            )
            for core_dir in cores:
                stack.enter_context(
                    _exclusive(core_dir / "mutation.lock", code="lock_held_during_migrate")
                )
            for core_dir in cores:
                for journal_dir in sorted(
                    (path for path in core_dir.iterdir() if path.is_dir()),
                    key=lambda path: path.name,
                ):
                    lock_path = journal_dir / "execution.lock"
                    if lock_path.exists():
                        stack.enter_context(_exclusive(lock_path, code="lock_held_during_migrate"))

        imports: dict[str, dict[str, Any]] = {}
        items: list[dict[str, Any]] = []
        for program in handles:
            imported = await _preflight_program(wf, program, base_dir=root, stamp=stamp)
            if imported is None:
                continue
            items.extend(imported["items"])
            imports[program] = imported

        journals: list[dict[str, Any]] = []
        reclaims: list[dict[str, Any]] = []
        cohorts = {"completed_recent": 0, "completed_old": 0, "cohort_a": 0, "cohort_b": 0}
        seen: dict[str, str] = {}
        for core_dir in cores:
            if selected_cores is not None and core_dir.name.upper() not in selected_cores:
                continue
            for journal_dir in sorted(
                (path for path in core_dir.iterdir() if path.is_dir()),
                key=lambda path: path.name,
            ):
                journal_key = f"{core_dir.name.upper()}:{journal_dir.name}"
                input_sha = _journal_sha(journal_dir)
                if journal_key in seen:
                    if input_sha is not None and seen[journal_key] is not None \
                            and seen[journal_key] != input_sha:
                        raise MigrationError(
                            f"two journal directories name {journal_key} with different input SHA-256 "
                            f"({seen[journal_key][:12]} vs {input_sha[:12]})",
                            code="duplicate_journal_sha_mismatch",
                            details={"journal_key": journal_key},
                        )
                    continue
                seen[journal_key] = input_sha
                row, reclaim, cohort = _plan_journal(journal_dir, core_dir.name, imports, stamp)
                cohorts[cohort] += 1
                if row is not None:
                    journals.append(row)
                if reclaim is not None:
                    reclaims.append(reclaim)

        if not dry_run:
            for program in sorted(imports):
                imported = imports[program]
                if imported.get("archived"):
                    continue
                dock = imported["dock"]
                if dock is None:
                    dock = await _create_history_dock(wf, program)
                    imported["dock"] = dock
                if dock is not None:
                    await _pin_history_dock(wf, dock)

            for program in sorted(imports):
                await _fence_program(wf, imports[program])

            with store.write("prog") as tx:
                for program in sorted(imports):
                    imported = imports[program]
                    _insert_state(tx, imported, imported["dock"], stamp)
                for item in items:
                    _insert_item(tx, item)
                for row in journals:
                    _insert_journal(tx, row)
                for reclaim in reclaims:
                    tx.execute(
                        "INSERT OR IGNORE INTO prog_bookkeeping_reclaim("
                        "path, journal_key, kind, queued_at) VALUES (?, ?, 'journal_dir', ?)",
                        (reclaim["path"], reclaim["journal_key"], reclaim["queued_at"]),
                    )
                tx.execute(
                    "INSERT OR REPLACE INTO prog_bookkeeping_meta(key, value) VALUES ('migrated_at', ?)",
                    (str(stamp),),
                )

    return {
        "ok": True,
        "already_migrated": False,
        "dry_run": dry_run,
        "migrated_at": None if dry_run else stamp,
        "programs": len(imports),
        "items": len(items),
        "journals": len(journals),
        "reclaim_queued": len(reclaims),
        "cohorts": cohorts,
    }


# @beacon[
#   id=engine-prog@migrate_bookkeeping,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=One fail-closed cutover from Workflowy ConductorState YAML and journal files into prog.bookkeeping: busy-Conductor gate, continuous exclusive lock span, Cohort A/B/C classification, pinned history Docks for live roots (archived read-only roots keep history_dock_ap NULL with zero Dock writes), a final live state SHA-256 and version fence, then one atomic commit of state items journals reclaims and migrated_at.,
# ]
async def migrate_bookkeeping(
    store: Any,
    *,
    wf: Any,
    room: Any,
    base_dir: Path | None = None,
    programs: Sequence[str] | None = None,
    allow_busy: bool = False,
    dry_run: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """Cut a live install over to ``prog.bookkeeping`` in one atomic transaction, or refuse untouched."""
    stamp = float(now) if now is not None else time.time()
    Bookkeeping.ensure(store)
    if Bookkeeping.is_migrated(store):
        return {
            "ok": True,
            "already_migrated": True,
            "migrated_at": Bookkeeping.require_migrated(store),
            "programs": 0,
            "items": 0,
            "journals": 0,
            "reclaim_queued": 0,
            "dry_run": bool(dry_run),
        }

    busy = _busy_conductors(room)
    if busy and not allow_busy:
        names = ", ".join(
            str(item.get("session") or "unknown") + (
                f" ({item['program']})" if item.get("program") else ""
            )
            for item in busy
        )
        raise MigrationError(
            f"a Conductor is mid-turn: {names}; rerun after the turn ends or pass allow_busy",
            code="conductor_busy_during_migrate",
            details={"busy_sessions": busy},
        )

    root = Path(base_dir) if base_dir is not None else default_bookkeeping_dir()
    if not dry_run:
        root.mkdir(parents=True, exist_ok=True)
    selected = _selected_programs(programs)
    handles = selected if selected is not None else _room_programs(room)
    selected_cores = {program[4:-1] for program in selected} if selected is not None else None
    return await _migrate_locked(
        store,
        wf=wf,
        root=root,
        handles=handles,
        selected_cores=selected_cores,
        dry_run=dry_run,
        stamp=stamp,
    )
