"""The one-time relay cutover: legacy ``relay/*.json`` (+ their ``.lock`` files) -> typed ``relay_*`` rows, atomically.

What a caller learns:

- ``migrate(store, *, relay_dir=None, apply=False, verify=False, now=None)``: the one fail-closed importer.
  ``relay_dir`` defaults to ``$XDG_STATE_HOME/opencode-companion/relay`` (``~/.local/state`` when the variable is
  unset), the legacy ``SeriesStore``'s own folder.
- **Both record dialects are normalized.** A live ``schema`` of ``relay-series/1`` is accepted as written (an omitted
  or null ``schema`` is legacy and valid); any other present non-null ``schema`` is refused. Production records omit
  ``record_format`` and land as ``1``. ``standing_prompt`` may be the production ``{"ap", "sha256"}`` mapping or the
  canonical bare AP plus ``standing_prompt_sha256``. Every typed column the contract gained after the first cutover is
  populated: options and cast, closing/prescreen/report recovery, audit slots and deferral, per-leg runtime phase and
  role, attempts, evaluations, hand-ups, piece checks, audits, acceptance recordings and the series order journal.
- **No live owner, ever.** Every ``<series>.lock`` the legacy folder carries is taken non-blocking exclusive
  (``fcntl.flock``, no ``O_CREAT`` on a dry run) and held until the one database transaction commits; a held lock, or
  a legacy record whose ``ownerBootId`` is still that live process, raises ``RelayOwnerAlive``
  (``code='relay_owner_alive'``) with **zero writes**.
- **Everything is parsed, normalized and validated in memory first.** The complete normalized plan - all sixteen
  ``relay_*`` tables - is replayed into a throwaway in-memory SQLite database carrying ``RELAY_SCHEMA`` with foreign
  keys on, so a dry run fails exactly where the applied transaction would: any malformed handle, enum, timestamp,
  ``done_when`` item, risk/route pair, acceptance ``kind``, ``destructive_ruling`` pair, outcome pair, missing or
  cyclic ``lump_with_ap`` parent, or schema constraint raises ``RelayInvalidRecord`` before SQLite is touched.
- **Lumped histories** load as one candidate set: every standalone ``<CORE>.json`` plus any embedded
  ``lumped_records[]``; a standalone file always wins over a stale embedded copy, and candidates are inserted in
  strict parent-before-child topological order (a cycle or an absent parent fails closed).
- A leg's ``phase`` is split into its kind (``build|step_up|remediation``) and its runtime status: a production
  runtime phase becomes ``relay_legs.status`` and the kind is derived from the normalized role and the reopened set.
  A canonical ``AT-T3-12`` minimal attempt (``{"session": ...}``) imports as a paired ``status='imported'`` row with
  no fabricated agent or timestamp; a partial or malformed attempt fails closed.
- ``apply=False`` (the default; ``verify=True`` reads and validates the same way) writes nothing and returns
  ``{"applied": False, "series_count", "series", "migrated"}``. ``apply=True`` UPSERTs every series, standing line,
  piece, leg, attempt, unstarted leg, hand-up, ref, evaluation, piece-check phase and check, audit, Work Order item,
  test run, acceptance recording and series order, stamps ``relay_meta['migrated_at']`` and emits one
  ``relay.series_changed`` - all in ONE ``Store.write("relay")`` transaction. UPSERT (never
  ``INSERT OR REPLACE``) means a re-run never deletes rows it did not import, in particular protected piece checks.
- The legacy enums are normalized exactly as the live code spelled them: ``'step-down implementer'`` ->
  ``'step_down_implementer'``, ``'med'`` -> ``'medium'``, ``'NO_GO'`` -> ``'NO-GO'``, and a low-risk piece keeps
  ``route = NULL`` (any non-null low-risk route is refused, never coerced). A stopped legacy record lands with
  ``owner_boot_id = NULL``: no boot witness is ever fabricated.
"""
from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Mapping

from ..store import Store
from .schema import (
    ACCEPTANCE_KINDS,
    ATTEMPT_STATUSES,
    AUDIT_PARTIAL_ROLES,
    AUDIT_ROLES,
    AUDIT_SLOT_PHASES,
    BACK_PHASES,
    CHECK_ACTIONS,
    CHECK_KINDS,
    CHECK_PHASES,
    CHECK_POLICIES,
    CHECK_VERDICTS,
    FACT_STATUSES,
    FINDER_STATES,
    FLAGS,
    HANDUP_LEG_STATUSES,
    LANDINGS,
    LANDING_STOPS,
    LEG_PHASES,
    LEG_STATUSES,
    LUMP_MODES,
    OUTCOME_CODES,
    OUTCOME_LANDING_STOPS,
    PIECE_STATES,
    PLAN_PUSHES,
    RECORD_FORMATS,
    REF_KINDS,
    RELAY_SCHEMA,
    RESULT_ACTIONS,
    SERIES_STATES,
    SEVERITIES,
    TEST_SCOPES,
    UNSTARTED_DISPOSITIONS,
    WORK_ORDER_STATUSES,
    canon_ap,
    canon_handle,
    ensure,
    normalize_confidence,
    normalize_role,
    normalize_verdict,
    validate_piece_risk_route,
)
from .store import MIGRATED_KEY, RelayInvalidRecord, RelayOwnerAlive, RelayStore

SCHEMA_TAG = "relay-series/1"
DEFAULT_STATE = "stopped"

# The runtime phases a production leg records in ``legs[].phase`` (the leg kind lives in ``LEG_PHASES``).
RUNTIME_LEG_PHASES: tuple[str, ...] = ("prepared", "starting", "running", "back", "landed", "processed",
                                       "step_up_deferred")
LIVE_ATTEMPT_STATUSES: tuple[str, ...] = tuple(status for status in ATTEMPT_STATUSES if status != "imported")
FINDER_STATE_FROM_SLOT: dict[str, str] = {"prepared": "pending", "starting": "pending", "refused": "failed",
                                          "running": "running", "done": "complete"}
_MISSING = object()


# ------------------------------------------------------------------ small typed readers


def _epoch(value: Any, what: str, *, optional: bool = False) -> float | None:
    """Epoch seconds from a finite number or an ISO-8601 string (``...Z`` or an explicit offset; naive is UTC)."""
    if value is None and optional:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            if optional:
                return None
            raise RelayInvalidRecord(f"{what} is epoch seconds or an ISO-8601 time, not an empty string")
        try:
            moment = datetime.fromisoformat(text[:-1] + "+00:00" if text[-1] in "Zz" else text)
        except ValueError:
            raise RelayInvalidRecord(f"{what} is epoch seconds or an ISO-8601 time, not {value!r}") from None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.timestamp()
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise RelayInvalidRecord(f"{what} is epoch seconds or an ISO-8601 time, not {value!r}")
    return float(value)


def _refreshed_at(value: Any, what: str) -> str | None:
    """A facts ``refreshed_at`` as the typed TEXT column: a string stays, a finite epoch keeps its exact spelling."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise RelayInvalidRecord(f"{what} is a string or a finite epoch, not {value!r}")
    return repr(value)


def _ap(value: Any, what: str) -> str:
    return canon_ap(value)


def _handle(value: Any, what: str, *, optional: bool = False) -> str | None:
    """A canonical Workflowy node handle: an ``[ap:...]`` AP or a 36-character lowercase UUID."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if optional:
            return None
        raise RelayInvalidRecord(f"{what} is an AP handle or a 36-character lowercase UUID, not {value!r}")
    try:
        return canon_handle(value)
    except RelayInvalidRecord:
        raise RelayInvalidRecord(f"{what} is an AP handle or a 36-character lowercase UUID, "
                                 f"not {value!r}") from None


def _text(value: Any, what: str, *, optional: bool = False, default: str | None = None) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if optional:
            return None
        if default is not None:
            return default
        raise RelayInvalidRecord(f"{what} is a non-empty string, not {value!r}")
    if not isinstance(value, str):
        raise RelayInvalidRecord(f"{what} is a non-empty string, not {value!r}")
    return value


def _path(value: Any, what: str, *, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise RelayInvalidRecord(f"{what} is a string, not {value!r}")
    return value


def _int(value: Any, what: str, *, optional: bool = False, minimum: int | None = None) -> int | None:
    if value is None:
        if optional:
            return None
        raise RelayInvalidRecord(f"{what} is a whole number, not {value!r}")
    if isinstance(value, bool) or not isinstance(value, int):
        raise RelayInvalidRecord(f"{what} is a whole number, not {value!r}")
    if minimum is not None and value < minimum:
        raise RelayInvalidRecord(f"{what} is a whole number >= {minimum}, not {value!r}")
    return value


def _number(value: Any, what: str, *, optional: bool = False, positive: bool = False) -> float | None:
    if value is None:
        if optional:
            return None
        raise RelayInvalidRecord(f"{what} is a number, not {value!r}")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise RelayInvalidRecord(f"{what} is a finite number, not {value!r}")
    number = float(value)
    if positive and number <= 0:
        raise RelayInvalidRecord(f"{what} is a positive number, not {value!r}")
    return number


def _enum(value: Any, what: str, allowed: tuple, *, optional: bool = False, default: Any = None) -> Any:
    if value is None or (isinstance(value, str) and not value.strip()):
        if optional:
            return None
        if default is not None:
            return default
        raise RelayInvalidRecord(f"{what} is one of {', '.join(map(str, allowed))}, not {value!r}")
    if isinstance(value, bool) or value not in allowed:
        raise RelayInvalidRecord(f"{what} is one of {', '.join(map(str, allowed))}, not {value!r}")
    return value


def _flag(value: Any) -> int:
    return 1 if value else 0


def _mapping(value: Any, what: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise RelayInvalidRecord(f"{what} is a JSON object, not {type(value).__name__}")
    return value


def _sequence(value: Any, what: str) -> list:
    if value is None:
        return []
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise RelayInvalidRecord(f"{what} is a JSON array, not {type(value).__name__}")
    return list(value)


def _strings(value: Any, what: str) -> list[str]:
    items = _sequence(value, what)
    for item in items:
        if not isinstance(item, str):
            raise RelayInvalidRecord(f"{what} holds only strings, not {item!r}")
    return items


def _dump(value: Any, what: str = "a JSON value") -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise RelayInvalidRecord(f"{what} is JSON-serializable ({error})") from None


def _json_or_none(value: Any, what: str) -> str | None:
    if value is None:
        return None
    return _dump(value, what)


def _agent(value: Any, what: str) -> str | None:
    """A cast/attempt agent name; the live ``'none'`` sentinel means no agent."""
    text = _text(value, what, optional=True)
    if text is None or text.strip().lower() == "none":
        return None
    return text


def _unit(value: Any, what: str) -> str | None:
    """The unit label (``'U29'``, ``'T6 scratch unit'``) as a trimmed non-empty string, never an AP."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str):
        raise RelayInvalidRecord(f"{what} is a text label, not {value!r}")
    return value.strip()


def _sessions(leg: Mapping[str, Any], attempts: list[dict]) -> list[str]:
    """Every session a legacy leg ever opened: its current one, its own list and each attempt's session."""
    ordered: list[str] = []
    candidates: list[Any] = [leg.get("session_id") or leg.get("session")]
    candidates += _strings(leg.get("own_sessions"), "leg.own_sessions")
    for attempt in attempts:
        candidates.append(attempt.get("session_id"))
    for candidate in candidates:
        if isinstance(candidate, str) and candidate and candidate not in ordered:
            ordered.append(candidate)
    return ordered


def _sha_value(value: Any, what: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        return _text(value.get("sha256"), f"{what}.sha256", optional=True)
    return _text(value, what, optional=True)


# ------------------------------------------------------------------ the legacy owner check and locks


def _legacy_owner_alive(data: Mapping[str, Any], what: str) -> bool:
    """Whether a legacy record's own boot witness still names that live process (a witness without one: never)."""
    boot = data.get("ownerBootId")
    if not boot:
        return False
    raw_pid = data.get("ownerPid") if data.get("ownerPid") is not None else data.get("owner_pid")
    try:
        pid = int(raw_pid)
    except (TypeError, ValueError):
        raise RelayInvalidRecord(f"{what} carries an ownerBootId with no integer ownerPid") from None
    start = data.get("ownerStart") if data.get("ownerStart") is not None else data.get("owner_start")
    from proc_witness import witness_matches
    return witness_matches({"pid": pid, "start_ticks": start, "boot_id": str(boot)}) is True


class _LegacyLocks:
    """Every legacy ``<series>.lock`` taken non-blocking exclusive, held until the one import commits."""

    def __init__(self) -> None:
        self.fds: list[int] = []

    def acquire(self, lock_paths: list[Path], *, create: bool) -> None:
        for path in lock_paths:
            if not path.exists() and not create:
                continue
            try:
                fd = os.open(path, (os.O_RDWR | os.O_CREAT) if create else os.O_RDWR, 0o600)
            except OSError as error:
                raise RelayOwnerAlive(f"the legacy relay lock {path} cannot be opened ({error.strerror}): nothing "
                                      "was written") from None
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                self.release()
                raise RelayOwnerAlive(f"an active relay owner holds the legacy lock {path}: nothing was written") \
                    from None
            self.fds.append(fd)

    def release(self) -> None:
        for fd in self.fds:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass
        self.fds = []


# ------------------------------------------------------------------ the record dialect rules


def _schema_tag(data: Mapping[str, Any], what: str) -> None:
    """An omitted or null ``schema`` is legacy and valid; any other present value must be ``relay-series/1``."""
    value = data.get("schema", _MISSING)
    if value is _MISSING or value is None:
        return
    if not isinstance(value, str) or value != SCHEMA_TAG:
        raise RelayInvalidRecord(f"{what}'s schema is {SCHEMA_TAG!r} (or omitted), not {value!r}")


def _record_format(data: Mapping[str, Any], what: str) -> int:
    """A legacy record without ``record_format`` is format 1 (live ``record_format_of``); explicit values 1..3 stay."""
    value = data.get("record_format")
    if value is None:
        return 1
    if isinstance(value, bool) or value not in RECORD_FORMATS:
        raise RelayInvalidRecord(f"{what}'s record_format is one of {', '.join(map(str, RECORD_FORMATS))}, "
                                 f"not {value!r}")
    return int(value)


def _standing_prompt(data: Mapping[str, Any], what: str) -> tuple[str, str]:
    """The production mapping ``{ap, sha256}`` or the canonical bare AP plus the top-level sha256."""
    value = data.get("standing_prompt")
    if isinstance(value, Mapping):
        prompt_ap = _ap(value.get("ap"), f"{what}.standing_prompt.ap")
        digest = _text(value.get("sha256"), f"{what}.standing_prompt.sha256")
    elif isinstance(value, str):
        prompt_ap = _ap(value, f"{what}.standing_prompt")
        digest = _text(data.get("standing_prompt_sha256"), f"{what}.standing_prompt_sha256")
    else:
        raise RelayInvalidRecord(f"{what}'s standing_prompt is an {{ap, sha256}} object or an AP handle, "
                                 f"not {value!r}")
    return prompt_ap, digest


def _plan_pieces(data: Mapping[str, Any]) -> list:
    """``plan.pieces`` when a production plan is present, else the canonical top-level ``pieces``."""
    plan = data.get("plan")
    if isinstance(plan, Mapping) and "pieces" in plan:
        return _sequence(plan.get("pieces"), "plan.pieces")
    return _sequence(data.get("pieces"), "pieces")


def _done_when(value: Any, what: str) -> list:
    """Typed ``parse_piece_block`` done-when dicts or canonical string lists, every key and type checked."""
    items = _sequence(value, what)
    result: list[Any] = []
    for item in items:
        if isinstance(item, str):
            result.append(item)
            continue
        data = _mapping(item, f"{what} entry")
        kind = data.get("kind")
        if kind in ("test", "check"):
            if set(data) != {"id", "kind", "run", "expect"}:
                raise RelayInvalidRecord(f"{what} {kind} entry is exactly id, kind, run and expect, "
                                         f"not {sorted(data)}")
            ident = _text(data.get("id"), f"{what}.id")
            run = _text(data.get("run"), f"{what}.run")
            expect = _mapping(data.get("expect"), f"{what}.expect")
            if not expect or set(expect) - {"exit", "stdout_contains", "stdout_equals"}:
                raise RelayInvalidRecord(f"{what}.expect is a non-empty object of exit/stdout_contains/"
                                         f"stdout_equals, not {sorted(expect)}")
            checked: dict[str, Any] = {}
            for key, expected in expect.items():
                if key == "exit":
                    if isinstance(expected, bool) or not isinstance(expected, int):
                        raise RelayInvalidRecord(f"{what}.expect.exit is a whole number, not {expected!r}")
                elif not isinstance(expected, str):
                    raise RelayInvalidRecord(f"{what}.expect.{key} is a string, not {expected!r}")
                checked[key] = expected
            result.append({"id": ident, "kind": str(kind), "run": run, "expect": checked})
        elif kind == "review":
            if set(data) != {"id", "kind", "text"}:
                raise RelayInvalidRecord(f"{what} review entry is exactly id, kind and text, not {sorted(data)}")
            result.append({"id": _text(data.get("id"), f"{what}.id"), "kind": "review",
                           "text": _text(data.get("text"), f"{what}.text")})
        else:
            raise RelayInvalidRecord(f"{what} entry kind is test, check or review, not {kind!r}")
    return result


# ------------------------------------------------------------------ the in-memory plan


def _plan_series(data: Mapping[str, Any], stamp: float) -> dict[str, Any]:
    """One legacy series record as exactly the rows it becomes; every field validated, nothing written."""
    what = "a legacy relay record"
    _schema_tag(data, what)
    series_ap = _ap(data.get("series"), "series")
    program_ap = _ap(data.get("program"), "program")
    standing_prompt_ap, standing_prompt_sha256 = _standing_prompt(data, what)
    options = _mapping(data.get("options"), "options")
    plan = _mapping(data.get("plan"), "plan")
    plan_series = _mapping(plan.get("series"), "plan.series")
    first_header = _mapping(data.get("first_header"), "first_header")

    unit_ap = _unit(data.get("unit"), "unit")
    series_num = _int(data.get("n"), "n", optional=True, minimum=1) or 1
    clause_ap = _ap(data.get("clause"), "clause") if data.get("clause") else None
    ruling_ap = _ap(data.get("ruling"), "ruling") if data.get("ruling") else None
    lump_with_ap = None
    for candidate in (data.get("lump_with"), options.get("lump_with")):
        if candidate:
            lump_with_ap = _ap(candidate, "lump_with")
            break

    outcome = _mapping(data.get("outcome"), "outcome")
    outcome_code = None
    outcome_reason = None
    outcome_detail = None
    outcome_landing_stop = None
    if outcome:
        raw_code = outcome.get("code")
        raw_reason = outcome.get("reason")
        if (raw_code is None) != (raw_reason is None):
            raise RelayInvalidRecord(f"{what} carries an outcome code and reason together, never one of them alone")
        if raw_code is not None:
            if isinstance(raw_code, bool) or raw_code not in OUTCOME_CODES:
                raise RelayInvalidRecord(f"{what}'s outcome.code is one of {', '.join(map(str, OUTCOME_CODES))}, "
                                         f"not {raw_code!r}")
            outcome_code = int(raw_code)
            outcome_reason = _text(raw_reason, "outcome.reason")
            outcome_detail = _text(outcome.get("detail"), "outcome.detail", optional=True)
            outcome_landing_stop = _enum(outcome.get("landing_stop"), "outcome.landing_stop",
                                         OUTCOME_LANDING_STOPS, optional=True)

    interim = _mapping(data.get("interim_return"), "interim_return")
    interim_outcome = _mapping(interim.get("outcome"), "interim_return.outcome")
    interim_outcome_reason = None
    interim_report_ap = None
    interim_consumed = 0
    if interim:
        raw_reason = interim_outcome.get("reason") or interim.get("reason")
        interim_outcome_reason = _text(raw_reason, "interim_return.reason", optional=True)
        interim_report_ap = _handle(interim.get("report"), "interim_return.report", optional=True)
        interim_consumed = _flag(interim.get("consumed"))

    closing = _mapping(data.get("closing"), "closing")
    closing_code = None
    closing_reason = None
    closing_detail = None
    if closing:
        raw_code = closing.get("code")
        raw_reason = closing.get("reason")
        if (raw_code is None) != (raw_reason is None):
            raise RelayInvalidRecord(f"{what} carries a closing code and reason together, never one of them alone")
        if raw_code is not None:
            closing_code = _int(raw_code, "closing.code")
            if closing_code not in (0, 1, 3):
                raise RelayInvalidRecord(f"{what}'s closing.code is one of 0, 1, 3, not {raw_code!r}")
            closing_reason = _text(raw_reason, "closing.reason")
            closing_detail = _text(closing.get("detail"), "closing.detail", optional=True)

    audit = _mapping(data.get("audit"), "audit")
    audit_progress = _mapping(data.get("audit_progress"), "audit_progress")
    audit_sockets = _mapping(data.get("audit_sockets"), "audit_sockets")
    slots = _mapping(audit_progress.get("slots"), "audit_progress.slots")

    audit_status = _audit_status(audit, interim_outcome_reason, what)
    audit_confidence = normalize_confidence(audit.get("confidence")) if audit.get("confidence") else None
    audit_verdict_socket_ap = _handle(audit.get("socket"), "audit.socket", optional=True)
    audit_work_order_count = _work_order_count(audit.get("work_order_items"), what)
    deferred_audit = _mapping(data.get("deferred_audit"), "deferred_audit")
    audit_deferred_report_ap = _handle(deferred_audit.get("report"), "deferred_audit.report", optional=True)
    audit_superseded_by_ap = _handle(deferred_audit.get("superseded_by"), "deferred_audit.superseded_by",
                                     optional=True)
    covered_by = _mapping(audit.get("covered_by"), "audit.covered_by")
    audit_covered_by_series_ap = _ap(covered_by.get("series"), "audit.covered_by.series") \
        if covered_by.get("series") else None
    audit_covered_by_report_ap = _handle(covered_by.get("report"), "audit.covered_by.report", optional=True)

    finder_slot_after, finder_slot_done = _audit_slot(slots, audit_progress, "finder")
    adjudicator_slot_after, adjudicator_slot_done = _audit_slot(slots, audit_progress, "adjudicator")
    audit_partial_role = _enum(audit_progress.get("partial"), "audit_progress.partial",
                               AUDIT_PARTIAL_ROLES, optional=True)

    piece_check_phase_raw = data.get("piece_check_phase")
    piece_check_phase = (_piece_check_phase(piece_check_phase_raw, fallback=stamp)
                         if piece_check_phase_raw is not None else None)

    state = _series_state(data, audit_status=audit_status, piece_check_phase=piece_check_phase,
                          interim_outcome_reason=interim_outcome_reason, closing_code=closing_code)

    worktree_path = _path(options.get("worktree") if options.get("worktree") is not None else data.get("worktree"),
                          "worktree")
    scratch_value = options.get("scratch") if "scratch" in options else data.get("scratch")
    scratch_path = _text(scratch_value, "scratch", optional=True)

    branch = _text(data.get("branch"), "branch", optional=True)
    base_sha = _text(data.get("base_sha") if data.get("base_sha") is not None else data.get("base"),
                     "base_sha", optional=True)
    head_sha = _text(data.get("head_sha") if data.get("head_sha") is not None else data.get("head"),
                     "head_sha", optional=True)
    credited_head_sha = _text(data.get("credited_head_sha") if data.get("credited_head_sha") is not None
                              else data.get("credited_head"), "credited_head_sha", optional=True)

    initial_git = data.get("initial_git")
    initial_git_status = None
    initial_git_detail = None
    if initial_git is not None:
        initial = _mapping(initial_git, "initial_git")
        initial_git_status = _enum(initial.get("status"), "initial_git.status", FACT_STATUSES)
        initial_git_detail = _text(initial.get("detail"), "initial_git.detail", optional=True)
        if initial_git_status != "available":
            base_sha = None
            head_sha = None

    series_git = _mapping(data.get("series_git"), "series_git") if data.get("series_git") is not None else {}
    series_git_diff_stat = _text(series_git.get("diff_stat"), "series_git.diff_stat", optional=True)
    series_git_files_json = _json_or_none(series_git.get("files"), "series_git.files") \
        if "files" in series_git else None

    baseline = data.get("acceptance_baselines")
    acceptance_baseline_status = None
    acceptance_baseline_detail = None
    acceptance_baseline_json = None
    if baseline is not None:
        baseline_data = _mapping(baseline, "acceptance_baselines")
        acceptance_baseline_status = _enum(baseline_data.get("status"), "acceptance_baselines.status",
                                           FACT_STATUSES)
        acceptance_baseline_detail = _text(baseline_data.get("detail"), "acceptance_baselines.detail",
                                           optional=True)
        acceptance_baseline_json = _json_or_none(baseline_data.get("value"), "acceptance_baselines.value")

    prescreen_ap = _handle(data.get("prescreen"), "prescreen", optional=True)
    prescreen_run = _mapping(data.get("prescreen_run"), "prescreen_run")
    prescreen_open_handle = _handle(prescreen_run.get("open_handle"), "prescreen_run.open_handle", optional=True)
    prescreen_base_sha = _text(prescreen_run.get("base"), "prescreen_run.base", optional=True)
    prescreen_head_sha = _text(prescreen_run.get("head"), "prescreen_run.head", optional=True)
    prescreen_paths = _mapping(prescreen_run.get("paths"), "prescreen_run.paths")
    prescreen_artifact_path = _text(prescreen_run.get("artifact_path"), "prescreen_run.artifact_path",
                                    optional=True) or _text(prescreen_paths.get("source_diff"),
                                                            "prescreen_run.paths.source_diff", optional=True)
    prescreen_artifact_sha256 = _text(prescreen_run.get("artifact_sha256"), "prescreen_run.artifact_sha256",
                                      optional=True)
    prescreen_summary_json = _json_or_none(prescreen_run.get("summary"), "prescreen_run.summary")
    prescreen_pending = _mapping(data.get("prescreen_pending_run"), "prescreen_pending_run")
    prescreen_pending_run_id = _text(prescreen_pending.get("run_id"), "prescreen_pending_run.run_id",
                                     optional=True)
    prescreen_pending_at = _epoch(prescreen_pending.get("at"), "prescreen_pending_run.at", optional=True)

    plan_push = _enum(plan_series.get("push"), "plan.series.push", PLAN_PUSHES,
                      default="none") if plan_series.get("push") is not None else "none"
    plan_tests = _mapping(plan_series.get("tests"), "plan.series.tests")
    plan_test_run = _text(plan_tests.get("run"), "plan.series.tests.run", default="")
    plan_allowed_paths_json = _dump(_strings(plan_series.get("allowed_paths"), "plan.series.allowed_paths"),
                                    "plan.series.allowed_paths")
    plan_acceptance_files_json = _dump(_strings(plan_series.get("acceptance_files"),
                                                "plan.series.acceptance_files"),
                                       "plan.series.acceptance_files")
    plan_test_paths_json = _dump(_strings(plan_tests.get("paths"), "plan.series.tests.paths"),
                                 "plan.series.tests.paths")

    leg_cap = _int(options.get("legs"), "options.legs", optional=True, minimum=1) or 16
    stall_minutes = _number(options.get("stall_minutes"), "options.stall_minutes", optional=True,
                            positive=True) or 30.0
    unknown_minutes = _number(options.get("unknown_minutes"), "options.unknown_minutes", optional=True,
                              positive=True) or 10.0
    lump_mode = _enum(options.get("lump"), "options.lump", LUMP_MODES, optional=True)
    overlap_enabled = _flag(options.get("overlap"))
    round_mode = _flag(options.get("round"))
    then_instruction = _text(options.get("then"), "options.then", optional=True)
    audit_dock_ap = _ap(options.get("audit"), "options.audit") if options.get("audit") else None

    cast = _mapping(data.get("cast"), "cast")
    cast_step_down_json = _dump(_strings(cast.get("step_down"), "cast.step_down"), "cast.step_down")
    cast_step_up_json = _dump(_strings(cast.get("step_up"), "cast.step_up"), "cast.step_up")
    cast_piece_check_json = _dump(_strings(cast.get("piece_check"), "cast.piece_check"), "cast.piece_check")
    cast_implementer = _agent(cast.get("implementer"), "cast.implementer")
    cast_finder = _agent(cast.get("finder"), "cast.finder")
    cast_adjudicator = _agent(cast.get("adjudicator"), "cast.adjudicator")

    step_up_unavailable = _mapping(data.get("step_up_unavailable"), "step_up_unavailable")
    step_up_unavailable_detail = _text(step_up_unavailable.get("detail"), "step_up_unavailable.detail",
                                       optional=True)
    step_up_unavailable_agents_json = _json_or_none(step_up_unavailable.get("agents"),
                                                    "step_up_unavailable.agents") \
        if "agents" in step_up_unavailable else None

    piece_check_raw = data.get("piece_check")
    piece_check_armed = 0
    piece_check_ruling_ap = None
    piece_check_config_json = None
    if piece_check_raw is not None:
        piece_check = _mapping(piece_check_raw, "piece_check")
        piece_check_armed = 1
        piece_check_ruling_ap = _ap(piece_check.get("ruling"), "piece_check.ruling") \
            if piece_check.get("ruling") else None
        extras = {key: value for key, value in piece_check.items() if key != "ruling"}
        piece_check_config_json = _json_or_none(extras, "piece_check") if extras else None

    configure = {"worktree", "scratch", "legs", "stall_minutes", "unknown_minutes", "lump", "lump_with",
                 "overlap", "round", "then", "audit", "audit_deferred"}
    config = dict(_mapping(data.get("config"), "config"))
    for key, value in options.items():
        if key not in configure:
            config.setdefault(key, value)
    config_json = _dump(config, "config")

    started_at = _epoch(data.get("started_at"), "started_at", optional=True)
    if started_at is None:
        started_at = _epoch(data.get("started"), "started", optional=True)
    if started_at is None:
        started_at = _epoch(data.get("created"), "created", optional=True)
    finished_at = _epoch(data.get("finished_at"), "finished_at", optional=True)
    if finished_at is None:
        finished_at = _epoch(data.get("ended"), "ended", optional=True)
    updated_at = _epoch(data.get("updated_at"), "updated_at", optional=True)
    if started_at is None:
        started_at = finished_at if finished_at is not None else (updated_at if updated_at is not None else stamp)
    if updated_at is None:
        updated_at = finished_at if finished_at is not None else started_at
    fallback = finished_at if finished_at is not None else updated_at

    report_ap = _handle(data.get("report"), "report", optional=True)
    report_detail_ap = _handle(data.get("report_detail"), "report_detail", optional=True)
    evidence_home_ap = None
    records = _mapping(data.get("records"), "records")
    for candidate in (data.get("evidence_home"), records.get("evidence_home")):
        if candidate:
            evidence_home_ap = _handle(candidate, "evidence_home")
            break

    owner_pid = None
    raw_pid = data.get("ownerPid") if data.get("ownerPid") is not None else data.get("owner_pid")
    if raw_pid is not None:
        try:
            owner_pid = int(raw_pid)
        except (TypeError, ValueError):
            raise RelayInvalidRecord(f"{what}'s ownerPid is a whole number, not {raw_pid!r}") from None
    raw_start = data.get("ownerStart") if data.get("ownerStart") is not None else data.get("owner_start")
    owner_start = None if raw_start is None else str(raw_start)

    row = {
        "series_ap": series_ap,
        "program_ap": program_ap,
        "unit_ap": unit_ap,
        "series_num": series_num,
        "clause_ap": clause_ap,
        "first_header_json": _json_or_none(first_header, "first_header") if first_header else None,
        "standing_prompt_ap": standing_prompt_ap,
        "standing_prompt_sha256": standing_prompt_sha256,
        "worktree_path": worktree_path,
        "scratch_path": scratch_path,
        "branch": branch,
        "base_sha": base_sha,
        "head_sha": head_sha,
        "credited_head_sha": credited_head_sha,
        "lump_with_ap": lump_with_ap,
        "record_format": _record_format(data, what),
        "state": state,
        "stop_reason": _text(data.get("stop_reason"), "stop_reason", optional=True),
        "cancel_requested": _flag(data.get("cancel_requested")),
        "ruling_ap": ruling_ap,
        "clean": _flag(data.get("clean")) if data.get("clean") is not None else 1,
        "series_result": _text(data.get("series_result"), "series_result", optional=True),
        "plan_push": plan_push,
        "plan_test_run": plan_test_run,
        "plan_allowed_paths_json": plan_allowed_paths_json,
        "plan_acceptance_files_json": plan_acceptance_files_json,
        "plan_test_paths_json": plan_test_paths_json,
        "leg_cap": leg_cap,
        "stall_minutes": stall_minutes,
        "unknown_minutes": unknown_minutes,
        "lump_mode": lump_mode,
        "overlap_enabled": overlap_enabled,
        "round_mode": round_mode,
        "then_instruction": then_instruction,
        "cast_step_down_json": cast_step_down_json,
        "cast_step_up_json": cast_step_up_json,
        "cast_piece_check_json": cast_piece_check_json,
        "cast_implementer": cast_implementer,
        "cast_finder": cast_finder,
        "cast_adjudicator": cast_adjudicator,
        "step_up_unavailable_detail": step_up_unavailable_detail,
        "step_up_unavailable_agents_json": step_up_unavailable_agents_json,
        "piece_check_armed": piece_check_armed,
        "piece_check_ruling_ap": piece_check_ruling_ap,
        "piece_check_config_json": piece_check_config_json,
        "closing_code": closing_code,
        "closing_reason": closing_reason,
        "closing_detail": closing_detail,
        "prescreen_ap": prescreen_ap,
        "prescreen_open_handle": prescreen_open_handle,
        "prescreen_pending_run_id": prescreen_pending_run_id,
        "prescreen_pending_at": prescreen_pending_at,
        "prescreen_base_sha": prescreen_base_sha,
        "prescreen_head_sha": prescreen_head_sha,
        "prescreen_artifact_path": prescreen_artifact_path,
        "prescreen_artifact_sha256": prescreen_artifact_sha256,
        "prescreen_summary_json": prescreen_summary_json,
        "audit_dock_ap": audit_dock_ap,
        "audit_finder_socket_ap": _handle(audit_sockets.get("finder"), "audit_sockets.finder", optional=True),
        "audit_adjudicator_socket_ap": _handle(audit_sockets.get("adjudicator"), "audit_sockets.adjudicator",
                                               optional=True),
        "audit_status": audit_status,
        "audit_confidence": audit_confidence,
        "audit_verdict_socket_ap": audit_verdict_socket_ap,
        "audit_work_order_count": audit_work_order_count,
        "audit_deferred_flag": _flag(options.get("audit_deferred") or audit_status == "deferred" or bool(deferred_audit)),
        "audit_deferred_report_ap": audit_deferred_report_ap,
        "audit_superseded_by_ap": audit_superseded_by_ap,
        "audit_covered_by_series_ap": audit_covered_by_series_ap,
        "audit_covered_by_report_ap": audit_covered_by_report_ap,
        "audit_finder_slot_after": finder_slot_after,
        "audit_finder_slot_done": finder_slot_done,
        "audit_adjudicator_slot_after": adjudicator_slot_after,
        "audit_adjudicator_slot_done": adjudicator_slot_done,
        "audit_slots_filled": _flag(audit_progress.get("slots_filled")),
        "audit_partial_role": audit_partial_role,
        "audit_complete": _flag(audit_progress.get("complete")),
        "initial_git_status": initial_git_status,
        "initial_git_detail": initial_git_detail,
        "series_git_diff_stat": series_git_diff_stat,
        "series_git_files_json": series_git_files_json,
        "acceptance_baseline_status": acceptance_baseline_status,
        "acceptance_baseline_detail": acceptance_baseline_detail,
        "acceptance_baseline_json": acceptance_baseline_json,
        "outcome_code": outcome_code,
        "outcome_reason": outcome_reason,
        "outcome_detail": outcome_detail,
        "outcome_landing_stop": outcome_landing_stop,
        "interim_outcome_reason": interim_outcome_reason,
        "interim_report_ap": interim_report_ap,
        "interim_consumed": interim_consumed,
        "owner_pid": owner_pid,
        "owner_start": owner_start,
        "owner_boot_id": None,   # a migrated stopped legacy record never fabricates a live boot witness
        "report_ap": report_ap,
        "report_error": _text(data.get("report_error"), "report_error", optional=True),
        "report_key": _text(data.get("report_key"), "report_key", optional=True),
        "report_artifact_path": _text(data.get("report_artifact_path"), "report_artifact_path", optional=True),
        "report_artifact_sha256": _text(data.get("report_artifact_sha256"), "report_artifact_sha256",
                                        optional=True),
        "report_detail_ap": report_detail_ap,
        "evidence_home_ap": evidence_home_ap,
        "config_json": config_json,
        "started_at": started_at,
        "updated_at": updated_at,
        "finished_at": finished_at,
        "version": _int(data.get("version"), "version", optional=True, minimum=1) or 1,
    }

    addenda_text = {}
    for raw_addendum in _sequence(data.get("addenda"), "addenda"):
        item = _mapping(raw_addendum, "an addendum")
        leg_number = _int(item.get("leg"), "addenda.leg", optional=True, minimum=1)
        text = _text(item.get("text"), "addenda.text", optional=True)
        if leg_number is not None and text is not None:
            addenda_text[leg_number] = text

    reopened = _mapping(data.get("reopened"), "reopened")
    reopen_counts: dict[str, int] = {}
    last_reopen: dict[str, Mapping[str, Any]] = {}
    for raw_order in _sequence(data.get("reopen_orders"), "reopen_orders"):
        order = _mapping(raw_order, "a reopen order")
        piece_id = _text(order.get("piece"), "reopen_orders.piece")
        reopen_counts[piece_id] = reopen_counts.get(piece_id, 0) + 1
        last_reopen[piece_id] = order

    pieces = [_piece(index, item,
                     done=set(_strings(data.get("done"), "done")),
                     reopened=reopened,
                     spills=_mapping(data.get("spills"), "spills"),
                     pending=_mapping(data.get("pending"), "pending"),
                     reopen_counts=reopen_counts,
                     last_reopen=last_reopen)
              for index, item in enumerate(_plan_pieces(data), 1)]

    leg_starts: dict[int, float] = {}
    legs: list[dict] = []
    leg_attempts: list[dict] = []
    handups: list[dict] = []
    refs: list[dict] = []
    evaluations: list[dict] = []
    for index, raw_leg in enumerate(_sequence(data.get("legs"), "legs"), 1):
        leg_row, attempts, leg_handups, leg_refs, leg_evaluations = _leg(
            index, raw_leg, started_fallback=started_at, fallback=fallback,
            reopened_ids=set(reopened), addenda_text=addenda_text)
        legs.append(leg_row)
        leg_starts[leg_row["leg_num"]] = leg_row["started_at"]
        leg_attempts.extend(attempts)
        handups.extend(leg_handups)
        refs.extend(leg_refs)
        evaluations.extend(leg_evaluations)

    unstarted_legs: list[dict] = []
    unstarted_seq = 0
    for key, disposition in (("unstarted_legs", "unstarted"), ("unstarted_step_ups", "step_up_deferred")):
        for raw_leg in _sequence(data.get(key), key):
            unstarted_seq += 1
            unstarted_legs.append(_unstarted_leg(unstarted_seq, disposition, raw_leg, fallback=fallback))

    piece_checks = [_piece_check(index, item, fallback=fallback, leg_starts=leg_starts)
                    for index, item in enumerate(_sequence(data.get("piece_checks"), "piece_checks"), 1)]

    audits: list[dict] = []
    work_order_items: list[dict] = []
    raw_audits = data.get("audits")
    if raw_audits is not None:
        for index, raw_audit in enumerate(_sequence(raw_audits, "audits"), 1):
            audit_row, audit_items = _audit(index, raw_audit, series_started=started_at)
            audits.append(audit_row)
            work_order_items.extend(audit_items)
    else:
        audits = _synthesized_audits(data, series_started=started_at, series_finished=finished_at,
                                     fallback=fallback, audit=audit, audit_progress=audit_progress,
                                     audit_sockets=audit_sockets, slots=slots)
    for index, raw_item in enumerate(_sequence(data.get("work_order_items"), "work_order_items"), 1):
        work_order_items.append(_work_order(index, raw_item))

    acceptance_recordings = [_acceptance(index, item, fallback=fallback)
                             for index, item in enumerate(_sequence(data.get("acceptance_recordings"),
                                                                    "acceptance_recordings"), 1)]
    test_runs = [_test_run(index, item)
                 for index, item in enumerate(_sequence(data.get("test_runs"), "test_runs"), 1)]
    series_orders = _series_orders(data, fallback=fallback, leg_starts=leg_starts)

    standing_lines = [_standing_line(index, item)
                      for index, item in enumerate(_sequence(data.get("standing_lines"), "standing_lines"), 1)]

    return {"series": row,
            "standing_lines": standing_lines,
            "pieces": pieces,
            "legs": legs,
            "leg_attempts": leg_attempts,
            "unstarted_legs": unstarted_legs,
            "handups": handups,
            "leg_refs": refs,
            "evaluations": evaluations,
            "piece_check_phase": piece_check_phase,
            "piece_checks": piece_checks,
            "audits": audits,
            "work_order_items": work_order_items,
            "test_runs": test_runs,
            "acceptance_recordings": acceptance_recordings,
            "series_orders": series_orders,
            "series_ap": series_ap}


def _audit_status(audit: Mapping[str, Any], interim_reason: str | None, what: str) -> str:
    """The series audit disposition: a verdict, a deferral, a running interim, or none."""
    value = audit.get("verdict")
    if value is None or (isinstance(value, str) and not value.strip()) or value == "none":
        return "running" if interim_reason else "none"
    if value == "deferred":
        return "deferred"
    if value == "running":
        return "running"
    return normalize_verdict(value)


def _work_order_count(value: Any, what: str) -> int | None:
    if value is None or value == "unknown":
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RelayInvalidRecord(f"{what}'s audit.work_order_items is a whole number >= 0 or 'unknown', "
                                 f"not {value!r}")
    return value


def _audit_slot(slots: Mapping[str, Any], progress: Mapping[str, Any], role: str) -> tuple[str | None, int]:
    raw = slots.get(role)
    slot = _mapping(raw, f"audit_progress.slots.{role}") if raw is not None else {}
    after = _text(slot.get("after"), f"audit_progress.slots.{role}.after", optional=True)
    if "done" in slot:
        done = _flag(slot.get("done"))
    else:
        role_progress = progress.get(role)
        state = _mapping(role_progress, f"audit_progress.{role}") if role_progress is not None else {}
        done = _flag(state.get("phase") == "done")
    return after, done


def _series_state(data: Mapping[str, Any], *, audit_status: str, piece_check_phase: dict | None,
                  interim_outcome_reason: str | None, closing_code: int | None) -> str:
    """An explicit state, or the deterministic production derivation from outcome, check phase, interim and close."""
    raw = data.get("state", _MISSING)
    if raw is not _MISSING and raw is not None:
        return _enum(raw, "state", SERIES_STATES)
    outcome = _mapping(data.get("outcome"), "outcome")
    reason = outcome.get("reason")
    if reason:
        reason = str(reason)
        if reason == "series_done":
            return "series_done"
        if reason == "cancelled":
            return "cancelled"
        if reason == "step_up_wait":
            return "step_up_wait"
        return "stopped"
    if piece_check_phase is not None and piece_check_phase["active"]:
        return "checking"
    if interim_outcome_reason:
        return "audit_running"
    if closing_code is not None:
        if audit_status == "running":
            return "auditing"
        return "series_done" if closing_code == 0 else "stopped"
    return DEFAULT_STATE


def _piece(index: int, raw: Any, *, done: set[str], reopened: Mapping[str, Any],
           spills: Mapping[str, Any], pending: Mapping[str, Any], reopen_counts: Mapping[str, int],
           last_reopen: Mapping[str, Mapping[str, Any]]) -> dict:
    item = _mapping(raw, "a piece")
    piece_id = _text(item.get("piece_id") or item.get("id"), "piece_id")
    risk, route = validate_piece_risk_route(item.get("risk"), item.get("route"))
    policy = item.get("check_policy") if "check_policy" in item else item.get("check")
    if policy is not None:
        policy = _enum(policy, "check_policy", CHECK_POLICIES)
    size = _mapping(item.get("size"), "piece.size")
    row = {
        "piece_id": piece_id,
        "ordinal": _int(item.get("ordinal"), "piece ordinal", optional=True, minimum=1) or index,
        "risk": risk,
        "route": route,
        "check_policy": policy,
        "depends_on_json": _dump(_strings(item.get("depends_on") if item.get("depends_on") is not None
                                          else item.get("after"), "piece.depends_on"), "piece.depends_on"),
        "touches_json": _dump(_strings(item.get("touches"), "piece.touches"), "piece.touches"),
        "tests_json": _dump(_strings(item.get("tests"), "piece.tests"), "piece.tests"),
        "size_calls": _int(size.get("calls"), "piece.size.calls", optional=True, minimum=0) or 0,
        "size_land_by": _int(size.get("land_by"), "piece.size.land_by", optional=True, minimum=0) or 0,
        "done_when_json": _dump(_done_when(item.get("done_when"), "piece.done_when"), "piece.done_when"),
        "state": _enum(item.get("state") or "open", "piece state", PIECE_STATES),
        "spills": _int(item.get("spills"), "piece.spills", optional=True, minimum=0) or 0,
        "step_up_pending": _flag(item.get("step_up_pending")),
        "step_up_reason": _text(item.get("step_up_reason"), "piece.step_up_reason", optional=True),
        "reopen_count": _int(item.get("reopen_count"), "piece.reopen_count", optional=True, minimum=0) or 0,
        "reopened_ruling_ap": _ap(item["reopened_ruling_ap"], "piece reopened_ruling_ap")
        if item.get("reopened_ruling_ap") is not None else None,
        "reopened_check_ap": _handle(item.get("reopened_check_ap"), "piece reopened_check_ap", optional=True),
        "version": _int(item.get("version"), "piece.version", optional=True, minimum=1) or 1,
    }
    if piece_id in reopened:
        row["state"] = "reopened"
    elif piece_id in done:
        row["state"] = "done"
    elif piece_id in pending:
        row["state"] = "handed_up"
    if piece_id in spills:
        row["spills"] = _int(spills.get(piece_id), "spills entry", minimum=0)
    if piece_id in pending:
        row["step_up_pending"] = 1
        reason = pending.get(piece_id)
        row["step_up_reason"] = None if reason is None else str(reason)
    if reopen_counts.get(piece_id):
        row["reopen_count"] = reopen_counts[piece_id]
    record = reopened.get(piece_id)
    order = last_reopen.get(piece_id) or (record if isinstance(record, Mapping) else None)
    if isinstance(order, Mapping):
        if order.get("ruling"):
            row["reopened_ruling_ap"] = _ap(order.get("ruling"), "reopen.ruling")
        if order.get("check"):
            row["reopened_check_ap"] = _handle(order.get("check"), "reopen.check")
    return row


def _standing_line(index: int, raw: Any) -> dict:
    item = _mapping(raw, "a standing line")
    return {"line_id": _text(item.get("line_id"), "line_id"),
            "ordinal": _int(item.get("ordinal"), "line ordinal", optional=True, minimum=1) or index,
            "binding": _flag(item.get("binding")),
            "text": _text(item.get("text"), "standing line text"),
            "active": 0 if item.get("active") is False else 1}


def _first_input(item: Mapping[str, Any], what: str) -> dict[str, Any]:
    """Preserve native answer objects as JSON text alongside leg and audit first-input witnesses."""
    nested = item.get("first_input")
    data = _mapping(nested, f"{what}.first_input") if nested is not None else item
    answer = data.get("answer") if nested is not None else data.get("first_input_answer")
    answer = (_dump(answer, f"{what}.first_input.answer") if isinstance(answer, (dict, list))
              else _text(answer, f"{what}.first_input.answer", optional=True))
    return {"first_input_session": _text(data.get("session") if nested is not None else data.get("first_input_session"),
                                         f"{what}.first_input.session", optional=True),
            "first_input_answer": answer,
            "first_input_witness_json": _json_or_none(
                data.get("witness") if nested is not None else data.get("first_input_witness"),
                f"{what}.first_input.witness"),
            "first_input_retained": (_flag(data.get("retained") if nested is not None
                                          else data.get("first_input_retained"))
                                    if ("retained" in data or (nested is None and "first_input_retained" in data))
                                    else None),
            "first_input_at": _epoch(data.get("at") if nested is not None else data.get("first_input_at"),
                                     f"{what}.first_input.at", optional=True)}


def _attempts(leg_num: int, raw: Any) -> list[dict]:
    """Each attempt: a live row with agent, status and start, or a canonical minimal session-only import."""
    attempts: list[dict] = []
    for index, entry in enumerate(_sequence(raw, "leg.attempts"), 1):
        item = _mapping(entry, "a leg attempt")
        number = _int(item.get("attempt_num") if item.get("attempt_num") is not None else item.get("num"),
                      "attempt_num", optional=True, minimum=1) or index
        agent = item.get("agent")
        status = item.get("status")
        start = item.get("start") if item.get("start") is not None else item.get("started_at")
        session = _text(item.get("session_id") if item.get("session_id") is not None else item.get("session"),
                        "attempt session", optional=True)
        if not any(key in item for key in ("agent", "status", "start", "started_at")):
            if session is None:
                raise RelayInvalidRecord("a minimal leg attempt carries a non-empty session")
            exit_code = _int(item.get("exit_code"), "attempt exit_code", optional=True)
            ended = _epoch(item.get("ended_at") if item.get("ended_at") is not None else item.get("end"),
                           "attempt end", optional=True)
            attempts.append({"leg_num": leg_num, "attempt_num": number, "agent": None, "session_id": session,
                             "status": "imported", "exit_code": exit_code,
                             "detail": _text(item.get("detail"), "attempt detail", optional=True),
                             "started_at": None, "ended_at": ended})
            continue
        who = _text(agent, "attempt agent")
        live_status = _enum(status, "attempt status", LIVE_ATTEMPT_STATUSES)
        started = _epoch(start, "attempt start")
        exit_code = _int(item.get("exit_code"), "attempt exit_code", optional=True)
        ended = _epoch(item.get("ended_at") if item.get("ended_at") is not None else item.get("end"),
                       "attempt end", optional=True)
        attempts.append({"leg_num": leg_num, "attempt_num": number, "agent": who, "session_id": session,
                         "status": live_status, "exit_code": exit_code,
                         "detail": _text(item.get("detail"), "attempt detail", optional=True),
                         "started_at": started, "ended_at": ended})
    return attempts


def _leg(index: int, raw: Any, *, started_fallback: float, fallback: float, reopened_ids: set[str],
         addenda_text: Mapping[int, str]) -> tuple[dict, list[dict], list[dict], list[dict], list[dict]]:
    item = _mapping(raw, "a leg")
    header = _mapping(item.get("header"), "leg.header")
    leg_num = _int(item.get("leg_num") if item.get("leg_num") is not None else item.get("num", item.get("leg")),
                   "leg_num", optional=True, minimum=1) or index
    role = normalize_role(item.get("role") or header.get("role") or "implementer")
    header_pieces = _strings(header.get("pieces"), "leg.header.pieces")
    assigned_pieces = _strings(item.get("assigned_pieces") if item.get("assigned_pieces") is not None
                               else header_pieces, "assigned_pieces")
    raw_phase = item.get("phase")
    if raw_phase is None:
        phase = "build"
        status = _enum(item.get("status") or "running", "leg status", LEG_STATUSES)
    elif raw_phase in LEG_PHASES:
        phase = str(raw_phase)
        status = _enum(item.get("status") or "running", "leg status", LEG_STATUSES)
    elif raw_phase in RUNTIME_LEG_PHASES:
        status = _enum(raw_phase, "leg phase", LEG_STATUSES)
        if role == "step_up_implementer":
            phase = "step_up"
        elif set(assigned_pieces) & reopened_ids:
            phase = "remediation"
        else:
            phase = "build"
    else:
        raise RelayInvalidRecord(f"a leg's phase is one of {', '.join(LEG_PHASES + RUNTIME_LEG_PHASES)}, "
                                 f"not {raw_phase!r}")
    git = item.get("git")
    git = _mapping(git, "leg.git") if git is not None else {}
    base_sha = _text(item.get("base_sha") if item.get("base_sha") is not None else git.get("base"),
                     "leg base_sha", optional=True) or ""
    head_sha = _text(item.get("head_sha") if item.get("head_sha") is not None else git.get("head"),
                     "leg head_sha", optional=True)
    started_at = _epoch(item.get("started_at") if item.get("started_at") is not None else item.get("start"),
                        "leg started_at", optional=True) or started_fallback
    ended_at = _epoch(item.get("ended_at") if item.get("ended_at") is not None else item.get("end"),
                      "leg ended_at", optional=True)
    attempts = _attempts(leg_num, item.get("attempts"))
    session_id = _text(item.get("session_id") if item.get("session_id") is not None else item.get("session"),
                       "leg session", optional=True)
    own_sessions = _sessions(item, attempts)
    facts = _mapping(item.get("facts"), "leg.facts") if item.get("facts") is not None else {}
    totals = _mapping(facts.get("totals"), "leg.facts.totals")
    last_wait = _mapping(item.get("last_wait"), "leg.last_wait")
    stall = _mapping(item.get("stall"), "leg.stall")
    back = _mapping(item.get("back"), "leg.back")
    destructive = item.get("destructive_ruling")
    destructive_ruling_ap = None
    destructive_findings_json = None
    if destructive is not None:
        ruling = _mapping(destructive, "leg.destructive_ruling")
        if "ruling" not in ruling or "findings" not in ruling or not isinstance(ruling["findings"], (list, tuple)):
            raise RelayInvalidRecord("leg.destructive_ruling carries ruling and a findings list together")
        destructive_ruling_ap = _ap(ruling.get("ruling"), "leg.destructive_ruling.ruling")
        destructive_findings_json = _dump(_strings(ruling.get("findings"),
                                                   "leg.destructive_ruling.findings"),
                                          "leg.destructive_ruling.findings")
    switches = item.get("switches")
    switches_json = "[]" if switches is None else _dump(switches, "leg.switches")
    row = {
        "leg_num": leg_num,
        "phase": phase,
        "role": role,
        "socket_ap": _handle(item.get("socket_ap") if item.get("socket_ap") is not None else item.get("socket"),
                             "leg socket"),
        "session_id": session_id,
        "own_sessions_json": _dump(own_sessions, "own_sessions"),
        "agent": _text(item.get("agent"), "leg agent", default=""),
        "assigned_pieces_json": _dump(assigned_pieces, "assigned_pieces"),
        "status": status,
        "base_sha": base_sha,
        "head_sha": head_sha,
        "header_json": _json_or_none(header, "leg.header") if header else None,
        "agent_list_json": _dump(_strings(item.get("agent_list"), "leg.agent_list"), "leg.agent_list"),
        "agent_index": _int(item.get("agent_index"), "leg.agent_index", optional=True, minimum=0) or 0,
        "start_error": _text(item.get("start_error"), "leg.start_error", optional=True),
        "unknown_since": _epoch(item.get("unknown_since"), "leg.unknown_since", optional=True),
        "last_wait_code": _int(last_wait.get("code"), "leg.last_wait.code", optional=True),
        "last_wait_text": _text(last_wait.get("text"), "leg.last_wait.text", optional=True),
        "stall_status": _enum(stall.get("status"), "leg.stall.status", FACT_STATUSES, optional=True),
        "stall_detail": _text(stall.get("detail"), "leg.stall.detail", optional=True),
        "stall_value_json": _json_or_none(stall.get("value"), "leg.stall.value"),
        "back_check": _text(back.get("check"), "leg.back.check", optional=True),
        "back_reason": _text(back.get("reason"), "leg.back.reason", optional=True),
        "back_message": _text(back.get("message"), "leg.back.message", optional=True),
        "back_phase": _enum(back.get("phase"), "leg.back.phase", BACK_PHASES, optional=True),
        "back_scope_json": _json_or_none(back.get("scope"), "leg.back.scope"),
        "back_counts_json": _dump(_mapping(item.get("back_counts"), "leg.back_counts"), "leg.back_counts"),
        "credited": _flag(item.get("credited")) if "credited" in item else None,
        "landing_override": _text(item.get("landing_override"), "leg.landing_override", optional=True),
        "landing_stop": _enum(item.get("landing_stop"), "leg.landing_stop", LANDING_STOPS,
                              optional=True),
        "has_series_result": _flag(item.get("has_series_result")) if "has_series_result" in item else None,
        "series_result": _text(item.get("series_result"), "leg.series_result", optional=True),
        "destructive_ruling_ap": destructive_ruling_ap,
        "destructive_ruling_findings_json": destructive_findings_json,
        "resumed_after_json": _json_or_none(item.get("resumed_after"), "leg.resumed_after"),
        "raw_addendum": _text(item.get("raw_addendum"), "leg.raw_addendum", optional=True)
        or addenda_text.get(leg_num),
        "checks_json": _dump(_sequence(item.get("checks"), "leg.checks"), "leg.checks"),
        "observation_flags_json": _dump(_sequence(item.get("observation_flags"), "leg.observation_flags"),
                                        "leg.observation_flags"),
        "switches_json": switches_json,
        "git_diff_stat": _text(git.get("diff_stat"), "leg.git.diff_stat", optional=True),
        "git_files_json": _json_or_none(git.get("files"), "leg.git.files") if "files" in git else None,
        "git_acceptance_json": _json_or_none(git.get("acceptance"), "leg.git.acceptance"),
        "facts_refreshed_at": _refreshed_at(facts.get("refreshed_at"), "leg.facts.refreshed_at"),
        "facts_sessions_json": _json_or_none(facts.get("sessions"), "leg.facts.sessions"),
        "facts_calls": _int(totals.get("calls"), "leg.facts.totals.calls", optional=True, minimum=0),
        "facts_tokens_json": _json_or_none(totals.get("tokens"), "leg.facts.totals.tokens"),
        "facts_tests_json": _json_or_none(facts.get("tests"), "leg.facts.tests"),
        "facts_last_errors_json": _json_or_none(facts.get("last_errors"), "leg.facts.last_errors"),
        "started_at": started_at,
        "ended_at": ended_at,
        "version": _int(item.get("version"), "leg.version", optional=True, minimum=1) or 1,
    }
    row.update(_first_input(item, "leg"))

    handups: list[dict] = []
    refs: list[dict] = []
    if item.get("handups") is not None:
        for position, raw_handup in enumerate(_sequence(item.get("handups"), "handups"), 1):
            handup_row, handup_refs = _handup(leg_num, position, raw_handup, recorded_default=ended_at or fallback)
            handups.append(handup_row)
            refs.extend(handup_refs)
    else:
        addendum_raw = item.get("addendum")
        if addendum_raw is not None:
            addendum = _mapping(addendum_raw, "leg.addendum")
            handup_row = _handup_from_addendum(leg_num, row, addendum, fallback=fallback)
            handups.append(handup_row)
            refs.extend(_addendum_refs(addendum, leg_num, handup_row["attempt"]))

    evaluations: list[dict] = []
    for position, raw_evaluation in enumerate(_sequence(item.get("evaluations"), "leg.evaluations"), 1):
        evaluations.append(_evaluation(leg_num, position, raw_evaluation, pending=False,
                                       fallback=ended_at or fallback))
    if item.get("evaluation_pending") is not None:
        evaluations.append(_evaluation(leg_num, len(evaluations) + 1, item.get("evaluation_pending"),
                                       pending=True, fallback=ended_at or fallback))
    return row, attempts, handups, refs, evaluations


def _handup(leg_num: int, index: int, raw: Any, *, recorded_default: float) -> tuple[dict, list[dict]]:
    item = _mapping(raw, "a hand-up")
    attempt = _int(item.get("attempt"), "hand-up attempt", optional=True, minimum=1) or index
    refs = [_ref(attempt, position, ref)
            for position, ref in enumerate(_sequence(item.get("refs"), "refs"), 1)]
    for ref in refs:
        ref["leg_num"] = leg_num
    row = {"leg_num": leg_num,
           "attempt": attempt,
           "landing": _enum(item.get("landing"), "landing", LANDINGS),
           "confidence": normalize_confidence(item.get("confidence")),
           "flag": _enum(item.get("flag") or "none", "flag", FLAGS),
           "head_sha": _text(item.get("head_sha"), "hand-up head_sha", optional=True),
           "base_sha": _text(item.get("base_sha"), "hand-up base_sha", optional=True),
           "leg_status": _enum(item.get("leg_status") or "credited", "leg_status", HANDUP_LEG_STATUSES),
           "pieces_done_json": _dump(_strings(item.get("pieces_done"), "pieces_done"), "pieces_done"),
           "piece_open": _text(item.get("piece_open"), "hand-up piece_open", optional=True),
           "next_step": _text(item.get("next_step"), "hand-up next_step", optional=True),
           "step_up": _text(item.get("step_up"), "hand-up step_up", optional=True)
           if item.get("step_up") != "none" else None,
           "doubts": _path(item.get("doubts"), "hand-up doubts"),
           "flag_detail": _path(item.get("flag_detail"), "hand-up flag_detail"),
           "evidence_path": _text(item.get("evidence_path"), "hand-up evidence_path", optional=True),
           "evidence_sha256": _text(item.get("evidence_sha256"), "hand-up evidence_sha256", optional=True),
           "recorded_at": _epoch(item.get("recorded_at"), "hand-up recorded_at", optional=True)
           or recorded_default}
    return row, refs


def _handup_from_addendum(leg_num: int, leg: Mapping[str, Any], addendum: Mapping[str, Any], *,
                          fallback: float) -> dict:
    """Preserve production authored fields, including the stronger-seat request, without parsing note prose."""
    landing_stop = leg.get("landing_stop")
    if leg.get("credited"):
        leg_status = "credited"
    elif landing_stop in ("back", "held"):
        leg_status = str(landing_stop)
    else:
        leg_status = "stopped"
    return {"leg_num": leg_num,
            "attempt": 1,
            "landing": _enum(addendum.get("landing"), "addendum.landing", LANDINGS),
            "confidence": normalize_confidence(addendum.get("confidence")),
            "flag": _enum(addendum.get("flag") or "none", "addendum.flag", FLAGS),
            "head_sha": leg.get("head_sha"),
            "base_sha": leg.get("base_sha") or None,
            "leg_status": leg_status,
            "pieces_done_json": _dump(_strings(addendum.get("pieces_done"), "addendum.pieces_done"),
                                      "addendum.pieces_done"),
            "piece_open": _text(addendum.get("piece_open"), "addendum.piece_open", optional=True),
            "next_step": _text(addendum.get("next_step"), "addendum.next_step", optional=True),
            "step_up": _text(addendum.get("step_up"), "addendum.step_up", optional=True)
            if addendum.get("step_up") != "none" else None,
            "doubts": _path(addendum.get("doubts"), "addendum.doubts"),
            "flag_detail": _path(addendum.get("flag_detail"), "addendum.flag_detail"),
            "evidence_path": None,
            "evidence_sha256": None,
            "recorded_at": leg.get("ended_at") or leg.get("started_at") or fallback}


def _addendum_refs(addendum: Mapping[str, Any], leg_num: int, attempt: int) -> list[dict]:
    """The addendum's stale lines, departures, unsure done-when items, new facts and dead ends as typed refs."""
    refs: list[dict] = []

    def append(kind: str, detail: str, *, line_id: str | None = None, piece_id: str | None = None) -> None:
        refs.append({"leg_num": leg_num, "attempt": attempt, "seq": len(refs) + 1, "ref_kind": kind,
                     "line_id": line_id, "piece_id": piece_id, "detail": detail})

    for entry in _sequence(addendum.get("stale"), "addendum.stale"):
        if isinstance(entry, Mapping):
            text = _text(entry.get("detail") or entry.get("reason"), "addendum.stale entry")
            line_id = _text(entry.get("line_id") or entry.get("line"), "addendum.stale.line", optional=True)
        else:
            text = _text(entry, "addendum.stale entry")
            line, separator, reason = text.partition(":")
            line_id = line.strip() if separator else None
            text = reason.strip() if separator and reason.strip() else text
        append("stale_line", text, line_id=line_id)
    for entry in _sequence(addendum.get("departures"), "addendum.departures"):
        text = _text(entry, "addendum.departures entry")
        piece, separator, reason = text.partition("\u00b7")
        if not separator:
            piece, separator, reason = text.partition(":")
        append("departure", reason.strip() if separator and reason.strip() else text,
               piece_id=piece.strip() if separator and piece.strip() else None)
    for entry in _sequence(addendum.get("done_when_unsure"), "addendum.done_when_unsure"):
        text = _text(entry, "addendum.done_when_unsure entry")
        piece = text.split(".", 1)[0].strip()
        append("done_when_unsure", text, piece_id=piece if re.fullmatch(r"P\d+", piece) else None)
    for entry in _sequence(addendum.get("new_facts"), "addendum.new_facts"):
        append("new_fact", _text(entry, "addendum.new_facts entry"))
    for entry in _sequence(addendum.get("dead_ends"), "addendum.dead_ends"):
        append("dead_end", _text(entry, "addendum.dead_ends entry"))
    return refs


def _ref(attempt: int, index: int, raw: Any) -> dict:
    item = _mapping(raw, "a hand-up ref")
    return {"attempt": attempt,
            "seq": _int(item.get("seq"), "ref seq", optional=True, minimum=1) or index,
            "ref_kind": _enum(item.get("ref_kind"), "ref_kind", REF_KINDS),
            "line_id": _text(item.get("line_id"), "ref line_id", optional=True),
            "piece_id": _text(item.get("piece_id"), "ref piece_id", optional=True),
            "detail": _text(item.get("detail"), "ref detail")}


def _evaluation(leg_num: int, index: int, raw: Any, *, pending: bool, fallback: float) -> dict:
    item = _mapping(raw, "an evaluation")
    number = _int(item.get("number") if item.get("number") is not None else item.get("evaluation_num"),
                  "evaluation number", optional=True, minimum=1) or index
    abandoned = _flag(item.get("abandoned"))
    if pending:
        status = "pending"
    elif abandoned:
        status = "abandoned"
    elif item.get("result") is not None or item.get("written"):
        status = "completed"
    else:
        status = "pending"
    ledger = _mapping(item.get("ledger"), "evaluation.ledger") if item.get("ledger") is not None else {}
    git = _mapping(item.get("git"), "evaluation.git") if item.get("git") is not None else {}
    git_value_raw = git.get("value")
    git_value = _mapping(git_value_raw, "evaluation.git.value") if git_value_raw is not None else {}
    facts_raw = item.get("facts")
    facts = _mapping(facts_raw, "evaluation.facts") if facts_raw is not None else {}
    if not facts:
        facts = _mapping(item.get("gathered"), "evaluation.gathered")
    totals = _mapping(facts.get("totals"), "evaluation.facts.totals")
    receipts = _mapping(facts.get("receipts"), "evaluation.facts.receipts")
    result = _mapping(item.get("result"), "evaluation.result") if item.get("result") is not None else {}
    evidence = _mapping(item.get("evidence"), "evaluation.evidence") if item.get("evidence") is not None else {}
    integrity = git_value.get("integrity")
    summary = {key: value for key, value in git_value.items() if key != "integrity"}
    created_at = _epoch(item.get("created_at"), "evaluation.created_at", optional=True) or fallback
    updated_at = _epoch(item.get("updated_at"), "evaluation.updated_at", optional=True) or created_at
    result_complete = _flag(result.get("complete")) if "complete" in result else None
    return {"leg_num": leg_num,
            "evaluation_num": number,
            "status": status,
            "running_command": _text(item.get("running_command"), "evaluation.running_command", optional=True),
            "checks_json": _dump(_sequence(item.get("checks"), "evaluation.checks"), "evaluation.checks"),
            "ledger_status": _enum(ledger.get("status"), "evaluation.ledger.status", FACT_STATUSES,
                                   optional=True),
            "ledger_detail": _text(ledger.get("detail"), "evaluation.ledger.detail", optional=True),
            "ledger_path": _text(ledger.get("path"), "evaluation.ledger.path", optional=True)
            or _text(ledger.get("file"), "evaluation.ledger.file", optional=True),
            "ledger_sha256": _text(ledger.get("sha256"), "evaluation.ledger.sha256", optional=True),
            "git_status": _enum(git.get("status"), "evaluation.git.status", FACT_STATUSES, optional=True),
            "git_detail": _text(git.get("detail"), "evaluation.git.detail", optional=True),
            "git_base_sha": _text(git_value.get("base"), "evaluation.git.value.base", optional=True),
            "git_head_sha": _text(git_value.get("head"), "evaluation.git.value.head", optional=True),
            "git_summary_json": _json_or_none(summary, "evaluation.git.value") if git_value else None,
            "git_integrity_json": _json_or_none(integrity, "evaluation.git.value.integrity"),
            "receipts_status": _enum(receipts.get("status"), "evaluation.facts.receipts.status",
                                     FACT_STATUSES, optional=True),
            "receipts_detail": _text(receipts.get("detail"), "evaluation.facts.receipts.detail", optional=True),
            "facts_refreshed_at": _refreshed_at(facts.get("refreshed_at"), "evaluation.facts.refreshed_at"),
            "facts_sessions_json": _json_or_none(facts.get("sessions"), "evaluation.facts.sessions"),
            "facts_calls": _int(totals.get("calls"), "evaluation.facts.totals.calls", optional=True, minimum=0),
            "facts_tokens_json": _json_or_none(totals.get("tokens"), "evaluation.facts.totals.tokens"),
            "facts_tests_json": _json_or_none(facts.get("tests"), "evaluation.facts.tests"),
            "facts_last_errors_json": _json_or_none(facts.get("last_errors"), "evaluation.facts.last_errors"),
            "facts_claims_json": _json_or_none(facts.get("claims"), "evaluation.facts.claims"),
            "facts_done_when_items_json": _json_or_none(facts.get("done_when_items"),
                                                        "evaluation.facts.done_when_items"),
            "result_action": _enum(result.get("action"), "evaluation.result.action", RESULT_ACTIONS,
                                   optional=True),
            "result_reason": _text(result.get("reason"), "evaluation.result.reason", optional=True),
            "result_detail": _text(result.get("detail"), "evaluation.result.detail", optional=True),
            "result_complete": result_complete,
            "result_causes_json": _dump(_sequence(result.get("causes"), "evaluation.result.causes"),
                                        "evaluation.result.causes"),
            "result_flags_json": _dump(_sequence(result.get("flags"), "evaluation.result.flags"),
                                       "evaluation.result.flags"),
            "addendum_json": _json_or_none(item.get("addendum"), "evaluation.addendum"),
            "raw_addendum": _text(item.get("raw_addendum"), "evaluation.raw_addendum", optional=True),
            "pub_key": _text(item.get("pub_key"), "evaluation.pub_key", optional=True)
            or _text(evidence.get("key"), "evaluation.evidence.key", optional=True),
            "evidence_handle": _text(evidence.get("handle"), "evaluation.evidence.handle", optional=True),
            "evidence_file": _text(evidence.get("file"), "evaluation.evidence.file", optional=True),
            "evidence_json_path_json": _json_or_none(evidence.get("json_path"),
                                                     "evaluation.evidence.json_path"),
            "evidence_bytes": _int(evidence.get("bytes"), "evaluation.evidence.bytes", optional=True, minimum=0),
            "evidence_sha256": _text(evidence.get("sha256"), "evaluation.evidence.sha256", optional=True),
            "summary_written": _flag(item.get("written")),
            "credited": _flag(item.get("credited")),
            "abandoned": abandoned,
            "created_at": created_at,
            "updated_at": updated_at}


def _unstarted_leg(seq: int, disposition: str, raw: Any, *, fallback: float) -> dict:
    item = _mapping(raw, "an unstarted leg")
    header = _mapping(item.get("header"), "unstarted leg.header")
    leg_num = _int(item.get("leg_num") if item.get("leg_num") is not None else item.get("leg"),
                   "unstarted leg number", optional=True, minimum=1) or seq
    return {"seq": seq,
            "leg_num": leg_num,
            "disposition": _enum(disposition, "disposition", UNSTARTED_DISPOSITIONS),
            "role": normalize_role(item.get("role") or header.get("role") or "implementer"),
            "socket_ap": _handle(item.get("socket_ap") if item.get("socket_ap") is not None
                                 else item.get("socket"), "unstarted leg socket"),
            "header_json": _json_or_none(header, "unstarted leg.header") if header else None,
            "agent_list_json": _dump(_strings(item.get("agent_list"), "unstarted leg.agent_list"),
                                     "unstarted leg.agent_list"),
            "attempts_json": _dump(_sequence(item.get("attempts"), "unstarted leg.attempts"),
                                   "unstarted leg.attempts"),
            "start_error": _text(item.get("start_error"), "unstarted leg.start_error", optional=True),
            "recorded_at": _epoch(item.get("recorded_at"), "unstarted leg.recorded_at", optional=True)
            or _epoch(item.get("end"), "unstarted leg.end", optional=True)
            or _epoch(item.get("start"), "unstarted leg.start", optional=True) or fallback}


def _piece_check_phase(raw: Any, *, fallback: float) -> dict:
    item = _mapping(raw, "piece_check_phase")
    return {"active": _flag(item.get("active")),
            "leg_num": _int(item.get("leg") if item.get("leg") is not None else item.get("leg_num"),
                            "piece_check_phase.leg", optional=True, minimum=1),
            "evaluation_num": _int(item.get("evaluation") if item.get("evaluation") is not None
                                   else item.get("evaluation_num"),
                                   "piece_check_phase.evaluation", optional=True, minimum=1),
            "queue_json": _dump(_sequence(item.get("queue"), "piece_check_phase.queue"), "piece_check_phase.queue"),
            "reasons_json": _dump(_mapping(item.get("reasons"), "piece_check_phase.reasons"),
                                  "piece_check_phase.reasons"),
            "current_check_id": _text(item.get("current"), "piece_check_phase.current", optional=True),
            "resolved_json": _dump(_sequence(item.get("resolved"), "piece_check_phase.resolved"),
                                   "piece_check_phase.resolved"),
            "cause_detail": _text(item.get("cause_detail"), "piece_check_phase.cause_detail", optional=True),
            "stop_reason": _text(item.get("stop_reason"), "piece_check_phase.stop_reason", optional=True),
            "stop_detail": _text(item.get("stop_detail"), "piece_check_phase.stop_detail", optional=True),
            "stop_landing_stop": _enum(item.get("stop_landing_stop"), "piece_check_phase.stop_landing_stop",
                                       LANDING_STOPS, optional=True),
            "stop_note": _text(item.get("stop_note"), "piece_check_phase.stop_note", optional=True),
            "transitioned": _flag(item.get("transitioned")),
            "note": _text(item.get("note"), "piece_check_phase.note", optional=True),
            "updated_at": _epoch(item.get("updated_at"), "piece_check_phase.updated_at", optional=True)
            or fallback,
            "version": _int(item.get("version"), "piece_check_phase.version", optional=True, minimum=1) or 1}


def _piece_check(index: int, raw: Any, *, fallback: float, leg_starts: Mapping[int, float]) -> dict:
    item = _mapping(raw, "a piece check")
    leg_num = _int(item.get("leg_num") if item.get("leg_num") is not None else item.get("leg"),
                   "check leg_num", minimum=1)
    verdict_raw = item.get("verdict")
    verdict = None
    verdict_reason = _text(item.get("verdict_reason"), "check verdict_reason", optional=True)
    verdict_line = _text(item.get("verdict_line"), "check verdict_line", optional=True)
    if isinstance(verdict_raw, Mapping):
        verdict_data = _mapping(verdict_raw, "check.verdict")
        verdict = _enum(verdict_data.get("verdict"), "check verdict", CHECK_VERDICTS)
        verdict_reason = _text(verdict_data.get("reason"), "check.verdict.reason", optional=True) \
            or verdict_reason
        verdict_line = _text(verdict_data.get("line"), "check.verdict.line", optional=True) or verdict_line
    elif verdict_raw is not None:
        verdict = _enum(verdict_raw, "check verdict", CHECK_VERDICTS)
    verdict_line = verdict_line or _text(item.get("line"), "check line", optional=True)
    landed = _mapping(item.get("landed"), "check.landed")
    observation_raw = item.get("observation")
    observation = _mapping(observation_raw, "check.observation") if observation_raw is not None else {}
    observation_published = _flag(observation.get("published"))
    if observation_published and "value" not in observation:
        raise RelayInvalidRecord("a published piece-check observation carries its value")
    observation_value_json = _dump(observation.get("value"), "check.observation.value") \
        if "value" in observation else None
    pins = _mapping(item.get("pins"), "check.pins")
    last_wait = _mapping(item.get("last_wait"), "check.last_wait")
    opened_at = _epoch(item.get("opened_at"), "check opened_at", optional=True)
    if opened_at is None:
        opened_at = leg_starts.get(leg_num, fallback)
    return {"check_id": _text(item.get("check_id") or item.get("id"), "check_id"),
            "piece_id": _text(item.get("piece_id") or item.get("piece"), "check piece_id"),
            "leg_num": leg_num,
            "check_num": _int(item.get("check_num") if item.get("check_num") is not None else item.get("number"),
                              "check number", optional=True, minimum=1) or 1,
            "evaluation_num": _int(item.get("evaluation_num") if item.get("evaluation_num") is not None
                                   else item.get("evaluation"),
                                   "check evaluation", optional=True, minimum=1),
            "kind": _enum(item.get("kind") or "build", "check kind", CHECK_KINDS),
            "reason": _text(item.get("reason"), "check reason", optional=True),
            "phase": _enum(item.get("phase") or "open", "check phase", CHECK_PHASES),
            "verdict": verdict,
            "verdict_reason": verdict_reason,
            "verdict_line": verdict_line,
            "findings_text": _text(item.get("findings_text"), "check findings_text", optional=True)
            or _text(item.get("findings"), "check findings", optional=True),
            "socket_ap": _handle(item.get("socket_ap") if item.get("socket_ap") is not None
                                 else item.get("socket"), "check socket", optional=True),
            "session_id": _text(item.get("session_id") if item.get("session_id") is not None
                                else item.get("session"), "check session", optional=True),
            "agent": _text(item.get("agent"), "check agent", optional=True),
            "agent_index": _int(item.get("agent_index"), "check agent_index", optional=True, minimum=0) or 0,
            "restarted": _flag(item.get("restarted")),
            "followup_sent": _flag(item.get("followup_sent")),
            "unknown_since": _epoch(item.get("unknown_since"), "check unknown_since", optional=True),
            "last_wait_code": _int(last_wait.get("code"), "check.last_wait.code", optional=True),
            "last_wait_text": _text(last_wait.get("text"), "check.last_wait.text", optional=True),
            "landed_session_id": _text(landed.get("session"), "check.landed.session", optional=True),
            "landed_at": _epoch(landed.get("at"), "check.landed.at", optional=True),
            "application_ap": _handle(item.get("application_ap") if item.get("application_ap") is not None
                                      else item.get("application"), "check application", optional=True),
            "action": _enum(item.get("action"), "check action", CHECK_ACTIONS, optional=True),
            "problem": _text(item.get("problem"), "check problem", optional=True),
            "not_applied_reason": _text(item.get("not_applied_reason"), "check not_applied_reason",
                                        optional=True),
            "observed_at": _epoch(item.get("observed_at"), "check observed_at", optional=True),
            "observation_value_json": observation_value_json,
            "observation_published": observation_published,
            "observation_error": _text(observation.get("error"), "check.observation.error", optional=True),
            "pin_from_sha": _text(pins.get("from_sha") if pins.get("from_sha") is not None else pins.get("from"),
                                  "check pins.from", optional=True),
            "pin_to_sha": _text(pins.get("to_sha") if pins.get("to_sha") is not None else pins.get("to"),
                                "check pins.to", optional=True),
            "pin_prompt_sha256": _text(pins.get("prompt_sha256"), "check pins.prompt_sha256", optional=True),
            "attempts_json": _dump(_sequence(item.get("attempts"), "check.attempts"), "check.attempts"),
            "note": _text(item.get("note"), "check note", optional=True),
            "opened_at": opened_at,
            "applied_at": _epoch(item.get("applied_at"), "check applied_at", optional=True),
            "version": _int(item.get("version"), "check version", optional=True, minimum=1) or 1}


def _work_order(index: int, raw: Any, *, audit_id: str | None = None) -> dict:
    item = _mapping(raw, "a work order item")
    return {"audit_id": _text(item.get("audit_id") or audit_id, "work order audit_id"),
            "item_id": _text(item.get("item_id") or item.get("id"), "work order item_id"),
            "piece_id": _text(item.get("piece_id"), "work order piece_id", optional=True),
            "severity": _enum(item.get("severity"), "severity", SEVERITIES),
            "status": _enum(item.get("status") or "open", "work order status", WORK_ORDER_STATUSES),
            "summary": _text(item.get("summary"), "work order summary")}


def _audit(index: int, raw: Any, *, series_started: float) -> tuple[dict, list[dict]]:
    item = _mapping(raw, "an audit")
    audit_id = _text(item.get("audit_id") or item.get("id"), "audit_id")
    items = [_work_order(position, entry, audit_id=audit_id)
             for position, entry in enumerate(_sequence(item.get("work_order_items"), "audit.work_order_items"), 1)]
    row = {"audit_id": audit_id,
           "role": _enum(item.get("role") or "adjudicator", "audit role", AUDIT_ROLES),
           "socket_ap": _handle(item.get("socket_ap") if item.get("socket_ap") is not None
                                else item.get("socket"), "audit socket"),
           "session_id": _text(item.get("session_id"), "audit session_id", optional=True),
           "agent": _text(item.get("agent"), "audit agent", optional=True),
           "prescreen_run_id": _text(item.get("prescreen_run_id"), "audit prescreen_run_id", optional=True),
           "slot_phase": _enum(item.get("slot_phase") or "prepared", "audit slot_phase", AUDIT_SLOT_PHASES),
           "slot_filled": _flag(item.get("slot_filled")) if "slot_filled" in item else 1,
           "unknown_since": _epoch(item.get("unknown_since"), "audit unknown_since", optional=True),
           "last_wait_code": _int(_mapping(item.get("last_wait"), "audit.last_wait").get("code"),
                                  "audit.last_wait.code", optional=True),
           "last_wait_text": _text(_mapping(item.get("last_wait"), "audit.last_wait").get("text"),
                                   "audit.last_wait.text", optional=True),
           "detail": _text(item.get("detail"), "audit detail", optional=True),
           "finder_state": _enum(item.get("finder_state"), "audit finder_state", FINDER_STATES,
                                 optional=True),
           "verdict": normalize_verdict(item.get("verdict")) if item.get("verdict") else None,
           "confidence": normalize_confidence(item.get("confidence")) if item.get("confidence") else None,
           "verdict_ap": _handle(item.get("verdict_ap"), "audit verdict_ap", optional=True),
           "started_at": _epoch(item.get("started_at"), "audit started_at", optional=True) or series_started,
           "finished_at": _epoch(item.get("finished_at"), "audit finished_at", optional=True),
           "version": _int(item.get("version"), "audit version", optional=True, minimum=1) or 1}
    row.update(_first_input(item, "audit"))
    return row, items


def _synthesized_audits(data: Mapping[str, Any], *, series_started: float, series_finished: float | None,
                        fallback: float, audit: Mapping[str, Any], audit_progress: Mapping[str, Any],
                        audit_sockets: Mapping[str, Any], slots: Mapping[str, Any]) -> list[dict]:
    """Production audit sockets, progress and verdict as the finder and adjudicator audit rows."""
    verdict = None
    raw_verdict = audit.get("verdict")
    if raw_verdict is not None and raw_verdict not in ("none", "deferred", "running"):
        verdict = normalize_verdict(raw_verdict)
    confidence = normalize_confidence(audit.get("confidence")) \
        if verdict and audit.get("confidence") else None
    verdict_ap = _handle(audit.get("socket"), "audit.socket", optional=True)
    rows: list[dict] = []
    if not audit_sockets and not slots and not audit_progress:
        return rows
    for role in ("finder", "adjudicator"):
        socket = _handle(audit_sockets.get(role), f"audit_sockets.{role}", optional=True)
        if socket is None:
            slot_raw = slots.get(role)
            slot = _mapping(slot_raw, f"audit_progress.slots.{role}") if slot_raw is not None else {}
            socket = _handle(slot.get("handle"), f"audit_progress.slots.{role}.handle", optional=True)
        progress_raw = audit_progress.get(role)
        progress = _mapping(progress_raw, f"audit_progress.{role}") if progress_raw is not None else {}
        if socket is None:
            if not progress:
                continue
            raise RelayInvalidRecord(f"the production {role} audit progress names no socket")
        raw_phase = progress.get("phase")
        slot_phase = _enum(raw_phase or "prepared", "audit_progress.phase", AUDIT_SLOT_PHASES)
        started_at = _epoch(progress.get("start"), "audit_progress.start", optional=True) \
            or _epoch(progress.get("started_at"), "audit_progress.started_at", optional=True) or series_started
        finished_at = _epoch(progress.get("end"), "audit_progress.end", optional=True)
        finder_state = None
        if role == "finder":
            finder_state = FINDER_STATE_FROM_SLOT[slot_phase]
            if audit_progress.get("partial") == "finder":
                finder_state = "partial"
        last_wait = _mapping(progress.get("last_wait"), f"audit_progress.{role}.last_wait")
        row = {"audit_id": f"audit-{role}",
               "role": role,
               "socket_ap": socket,
               "session_id": _text(progress.get("session"), "audit_progress.session", optional=True),
               "agent": _text(progress.get("agent"), "audit_progress.agent", optional=True),
               "prescreen_run_id": None,
               "slot_phase": slot_phase,
               "slot_filled": 1,
               "unknown_since": _epoch(progress.get("unknown_since"), "audit_progress.unknown_since",
                                       optional=True),
               "last_wait_code": _int(last_wait.get("code"), "audit_progress.last_wait.code", optional=True),
               "last_wait_text": _text(last_wait.get("text"), "audit_progress.last_wait.text", optional=True),
               "detail": _text(progress.get("detail"), "audit_progress.detail", optional=True),
               "finder_state": finder_state,
               "verdict": verdict if role == "adjudicator" else None,
               "confidence": confidence if role == "adjudicator" else None,
               "verdict_ap": verdict_ap if role == "adjudicator" else None,
               "started_at": started_at,
               "finished_at": (finished_at if slot_phase == "done" else None)
               or (series_finished if slot_phase == "done" else None),
               "version": 1}
        row.update(_first_input(progress, f"audit_progress.{role}"))
        rows.append(row)
    return rows


def _acceptance(index: int, raw: Any, *, fallback: float) -> dict:
    item = _mapping(raw, "an acceptance recording")
    after_landing = item.get("after_landing")
    after_leg_num = _int(item.get("after_leg_num"), "acceptance after_leg_num", optional=True, minimum=1)
    after_evaluation_num = _int(item.get("after_evaluation_num"), "acceptance after_evaluation_num",
                                optional=True, minimum=1)
    if after_landing is not None:
        pair = _sequence(after_landing, "acceptance after_landing")
        if len(pair) != 2:
            raise RelayInvalidRecord(f"an acceptance after_landing is a [leg, evaluation] pair, not {after_landing!r}")
        after_leg_num = _int(pair[0], "acceptance after_landing leg", minimum=1)
        after_evaluation_num = _int(pair[1], "acceptance after_landing evaluation", minimum=1)
    raw_paths = _sequence(item.get("paths"), "acceptance paths")
    paths: list[str] = []
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    if raw_paths and all(isinstance(entry, str) for entry in raw_paths):
        paths = [_text(entry, "acceptance path") for entry in raw_paths]
        before_source = _mapping(item.get("before"), "acceptance before")
        after_source = _mapping(item.get("after"), "acceptance after")
        for path in paths:
            before[path] = _sha_value(before_source.get(path), f"acceptance before.{path}")
            after[path] = _sha_value(after_source.get(path), f"acceptance after.{path}")
    else:
        for entry in raw_paths:
            path_data = _mapping(entry, "an acceptance path")
            path = _text(path_data.get("path"), "acceptance path")
            paths.append(path)
            before[path] = _text(path_data.get("old_sha256"), "acceptance old_sha256", optional=True)
            after[path] = _text(path_data.get("new_sha256"), "acceptance new_sha256", optional=True)
    return {"seq": index,
            "kind": _enum(item.get("kind"), "acceptance kind", ACCEPTANCE_KINDS),
            "head_sha": _text(item.get("head_sha") if item.get("head_sha") is not None else item.get("head"),
                              "acceptance head_sha", optional=True),
            "ruling_ap": _ap(item.get("ruling_ap") if item.get("ruling_ap") is not None else item.get("ruling"),
                             "acceptance ruling") if item.get("ruling_ap") or item.get("ruling") else None,
            "after_leg_num": after_leg_num,
            "after_evaluation_num": after_evaluation_num,
            "paths_json": _dump(paths, "acceptance paths"),
            "before_json": _dump(before, "acceptance before"),
            "after_json": _dump(after, "acceptance after"),
            "recorded_at": _epoch(item.get("recorded_at"), "acceptance recorded_at", optional=True) or fallback}


def _series_orders(data: Mapping[str, Any], *, fallback: float, leg_starts: Mapping[int, float]) -> list[dict]:
    """Reopen, ordered hand-up, stop and flag entries as one chronological journal with its typed payloads."""
    rows: list[dict] = []

    def add(row: dict) -> None:
        row["seq"] = len(rows) + 1
        rows.append(row)

    def base() -> dict:
        return {"order_kind": None, "piece_id": None, "leg_num": None, "ruling_ap": None, "check_ap": None,
                "code": None, "reason": None, "status": None, "flag_id": None, "landing_stop": None,
                "data_json": None, "step_up_json": None, "detail": "", "recorded_at": fallback}

    for raw in _sequence(data.get("reopen_orders"), "reopen_orders"):
        item = _mapping(raw, "a reopen order")
        row = base()
        row.update(order_kind="reopen", piece_id=_text(item.get("piece"), "reopen piece"),
                   ruling_ap=_ap(item.get("ruling"), "reopen ruling") if item.get("ruling") else None,
                   check_ap=_handle(item.get("check"), "reopen check", optional=True),
                   detail=_text(item.get("detail"), "reopen detail", optional=True) or "")
        add(row)
    for raw in _sequence(data.get("ordered_hand_ups"), "ordered_hand_ups"):
        item = _mapping(raw, "an ordered hand-up")
        reason = _text(item.get("reason"), "ordered hand-up reason", optional=True)
        row = base()
        row.update(order_kind="hand_up", piece_id=_text(item.get("piece"), "hand-up piece"),
                   ruling_ap=_ap(item.get("ruling"), "hand-up ruling") if item.get("ruling") else None,
                   reason=reason, detail=reason or "")
        add(row)
    for raw in _sequence(data.get("stops"), "stops"):
        item = _mapping(raw, "a stop")
        row = base()
        row.update(order_kind="stop",
                   code=_int(item.get("code"), "stop code", optional=True),
                   reason=_text(item.get("reason"), "stop reason", optional=True),
                   landing_stop=_enum(item.get("landing_stop"), "stop landing_stop", LANDING_STOPS,
                                      optional=True),
                   detail=_text(item.get("detail"), "stop detail", optional=True) or "",
                   recorded_at=_epoch(item.get("at"), "stop at", optional=True) or fallback)
        add(row)
    for raw in _sequence(data.get("flags"), "flags"):
        item = _mapping(raw, "a flag")
        leg_num = _int(item.get("leg") if item.get("leg") is not None else item.get("leg_num"),
                       "flag leg", optional=True, minimum=1)
        row = base()
        row.update(order_kind="flag",
                   flag_id=_text(item.get("flag_id") if item.get("flag_id") is not None else item.get("id"),
                                 "flag id", optional=True),
                   leg_num=leg_num,
                   status=_text(item.get("status"), "flag status", optional=True),
                   reason=_text(item.get("reason"), "flag reason", optional=True),
                   landing_stop=_enum(item.get("landing_stop"), "flag landing_stop", LANDING_STOPS,
                                      optional=True),
                   data_json=_json_or_none(item.get("data"), "flag data"),
                   step_up_json=_json_or_none(item.get("step_up"), "flag step_up"),
                   detail=_text(item.get("detail"), "flag detail", optional=True) or "",
                   recorded_at=(leg_starts.get(leg_num) if leg_num is not None else None) or fallback)
        add(row)
    return rows


def _test_run(index: int, raw: Any) -> dict:
    item = _mapping(raw, "a test run")
    return {"run_id": _text(item.get("run_id") or item.get("id"), "run_id"),
            "leg_num": _int(item.get("leg_num"), "test run leg_num", optional=True, minimum=1),
            "scope_kind": _enum(item.get("scope_kind"), "scope_kind", TEST_SCOPES),
            "test_selector": _text(item.get("test_selector"), "test_selector"),
            "exit_code": _int(item.get("exit_code"), "test run exit_code", optional=True) or 0,
            "passed": _int(item.get("passed"), "test run passed", optional=True, minimum=0) or 0,
            "failed": _int(item.get("failed"), "test run failed", optional=True, minimum=0) or 0,
            "errors": _int(item.get("errors"), "test run errors", optional=True, minimum=0) or 0,
            "duration_s": _number(item.get("duration_s"), "test run duration_s", optional=True) or 0.0,
            "artifact_path": _text(item.get("artifact_path"), "test run artifact_path", optional=True),
            "artifact_sha256": _text(item.get("artifact_sha256"), "test run artifact_sha256", optional=True),
            "recorded_at": _epoch(item.get("recorded_at"), "test run recorded_at", optional=True) or 0.0}


# ------------------------------------------------------------------ the sixteen tables and their UPSERTs


SERIES_COLUMNS: tuple[str, ...] = (
    "series_ap", "program_ap", "unit_ap", "series_num", "clause_ap", "first_header_json", "standing_prompt_ap",
    "standing_prompt_sha256", "worktree_path", "scratch_path", "branch", "base_sha", "head_sha",
    "credited_head_sha", "lump_with_ap", "record_format", "state", "stop_reason", "cancel_requested", "ruling_ap",
    "clean", "series_result", "plan_push", "plan_test_run", "plan_allowed_paths_json",
    "plan_acceptance_files_json", "plan_test_paths_json", "leg_cap", "stall_minutes", "unknown_minutes",
    "lump_mode", "overlap_enabled", "round_mode", "then_instruction", "cast_step_down_json", "cast_step_up_json",
    "cast_piece_check_json", "cast_implementer", "cast_finder", "cast_adjudicator", "step_up_unavailable_detail",
    "step_up_unavailable_agents_json", "piece_check_armed", "piece_check_ruling_ap", "piece_check_config_json",
    "closing_code", "closing_reason", "closing_detail", "prescreen_ap", "prescreen_open_handle",
    "prescreen_pending_run_id", "prescreen_pending_at", "prescreen_base_sha", "prescreen_head_sha",
    "prescreen_artifact_path", "prescreen_artifact_sha256", "prescreen_summary_json", "audit_dock_ap",
    "audit_finder_socket_ap", "audit_adjudicator_socket_ap", "audit_status", "audit_confidence",
    "audit_verdict_socket_ap", "audit_work_order_count", "audit_deferred_flag", "audit_deferred_report_ap",
    "audit_superseded_by_ap", "audit_covered_by_series_ap", "audit_covered_by_report_ap",
    "audit_finder_slot_after", "audit_finder_slot_done", "audit_adjudicator_slot_after",
    "audit_adjudicator_slot_done", "audit_slots_filled", "audit_partial_role", "audit_complete",
    "initial_git_status", "initial_git_detail", "series_git_diff_stat", "series_git_files_json",
    "acceptance_baseline_status", "acceptance_baseline_detail", "acceptance_baseline_json", "outcome_code",
    "outcome_reason", "outcome_detail", "outcome_landing_stop", "interim_outcome_reason", "interim_report_ap",
    "interim_consumed", "owner_pid", "owner_start", "owner_boot_id", "report_ap", "report_error", "report_key",
    "report_artifact_path", "report_artifact_sha256", "report_detail_ap", "evidence_home_ap", "config_json",
    "started_at", "updated_at", "finished_at", "version")

STANDING_LINE_COLUMNS: tuple[str, ...] = ("series_ap", "line_id", "ordinal", "binding", "text", "active")

PIECE_COLUMNS: tuple[str, ...] = (
    "series_ap", "piece_id", "ordinal", "risk", "route", "check_policy", "depends_on_json", "touches_json",
    "tests_json", "size_calls", "size_land_by", "done_when_json", "state", "spills", "step_up_pending",
    "step_up_reason", "reopen_count", "reopened_ruling_ap", "reopened_check_ap", "version")

LEG_COLUMNS: tuple[str, ...] = (
    "series_ap", "leg_num", "phase", "role", "socket_ap", "session_id", "own_sessions_json", "agent",
    "assigned_pieces_json", "status", "base_sha", "head_sha", "header_json", "agent_list_json", "agent_index",
    "start_error", "unknown_since", "last_wait_code", "last_wait_text", "stall_status", "stall_detail",
    "stall_value_json", "first_input_session", "first_input_answer", "first_input_witness_json",
    "first_input_retained", "first_input_at", "back_check", "back_reason", "back_message", "back_phase",
    "back_scope_json", "back_counts_json", "credited", "landing_override", "landing_stop", "has_series_result",
    "series_result", "destructive_ruling_ap", "destructive_ruling_findings_json", "resumed_after_json",
    "raw_addendum", "checks_json", "observation_flags_json", "switches_json", "git_diff_stat", "git_files_json",
    "git_acceptance_json", "facts_refreshed_at", "facts_sessions_json", "facts_calls", "facts_tokens_json",
    "facts_tests_json", "facts_last_errors_json", "started_at", "ended_at", "version")

ATTEMPT_COLUMNS: tuple[str, ...] = ("series_ap", "leg_num", "attempt_num", "agent", "session_id", "status",
                                    "exit_code", "detail", "started_at", "ended_at")

UNSTARTED_COLUMNS: tuple[str, ...] = ("series_ap", "seq", "leg_num", "disposition", "role", "socket_ap",
                                      "header_json", "agent_list_json", "attempts_json", "start_error",
                                      "recorded_at")

HANDUP_COLUMNS: tuple[str, ...] = ("series_ap", "leg_num", "attempt", "landing", "confidence", "flag", "head_sha",
                                   "base_sha", "leg_status", "pieces_done_json", "piece_open", "next_step",
                                   "step_up", "doubts", "flag_detail", "evidence_path", "evidence_sha256", "recorded_at")

REF_COLUMNS: tuple[str, ...] = ("series_ap", "leg_num", "attempt", "seq", "ref_kind", "line_id", "piece_id",
                                "detail")

EVALUATION_COLUMNS: tuple[str, ...] = (
    "series_ap", "leg_num", "evaluation_num", "status", "running_command", "checks_json", "ledger_status",
    "ledger_detail", "ledger_path", "ledger_sha256", "git_status", "git_detail", "git_base_sha", "git_head_sha",
    "git_summary_json", "git_integrity_json", "receipts_status", "receipts_detail", "facts_refreshed_at",
    "facts_sessions_json", "facts_calls", "facts_tokens_json", "facts_tests_json", "facts_last_errors_json",
    "facts_claims_json", "facts_done_when_items_json", "result_action", "result_reason", "result_detail",
    "result_complete", "result_causes_json", "result_flags_json", "addendum_json", "raw_addendum", "pub_key",
    "evidence_handle", "evidence_file", "evidence_json_path_json", "evidence_bytes", "evidence_sha256",
    "summary_written", "credited", "abandoned", "created_at", "updated_at")

PHASE_COLUMNS: tuple[str, ...] = (
    "series_ap", "active", "leg_num", "evaluation_num", "queue_json", "reasons_json", "current_check_id",
    "resolved_json", "cause_detail", "stop_reason", "stop_detail", "stop_landing_stop", "stop_note",
    "transitioned", "note", "updated_at", "version")

PIECE_CHECK_COLUMNS: tuple[str, ...] = (
    "series_ap", "check_id", "piece_id", "leg_num", "check_num", "evaluation_num", "kind", "reason", "phase",
    "verdict", "verdict_reason", "verdict_line", "findings_text", "socket_ap", "session_id", "agent",
    "agent_index", "restarted", "followup_sent", "unknown_since", "last_wait_code", "last_wait_text",
    "landed_session_id", "landed_at", "application_ap", "action", "problem", "not_applied_reason", "observed_at",
    "observation_value_json", "observation_published", "observation_error", "pin_from_sha", "pin_to_sha",
    "pin_prompt_sha256", "attempts_json", "note", "opened_at", "applied_at", "version")

AUDIT_COLUMNS: tuple[str, ...] = (
    "series_ap", "audit_id", "role", "socket_ap", "session_id", "agent", "prescreen_run_id", "slot_phase",
    "slot_filled", "unknown_since", "last_wait_code", "last_wait_text", "first_input_session",
    "first_input_answer", "first_input_witness_json", "first_input_retained", "first_input_at", "detail",
    "finder_state", "verdict", "confidence", "verdict_ap", "started_at", "finished_at", "version")

WORK_ORDER_COLUMNS: tuple[str, ...] = ("series_ap", "audit_id", "item_id", "piece_id", "severity", "status",
                                       "summary")

TEST_RUN_COLUMNS: tuple[str, ...] = (
    "run_id", "series_ap", "leg_num", "scope_kind", "test_selector", "exit_code", "passed", "failed", "errors",
    "duration_s", "artifact_path", "artifact_sha256", "recorded_at")

ACCEPTANCE_COLUMNS: tuple[str, ...] = ("series_ap", "seq", "kind", "head_sha", "ruling_ap", "after_leg_num",
                                       "after_evaluation_num", "paths_json", "before_json", "after_json",
                                       "recorded_at")

ORDER_COLUMNS: tuple[str, ...] = ("series_ap", "seq", "order_kind", "piece_id", "leg_num", "ruling_ap",
                                  "check_ap", "code", "reason", "status", "flag_id", "landing_stop", "data_json",
                                  "step_up_json", "detail", "recorded_at")

TABLE_PLAN: tuple[tuple[str, tuple[str, ...], tuple[str, ...], str], ...] = (
    ("relay_series", SERIES_COLUMNS, ("series_ap",), "series"),
    ("relay_standing_lines", STANDING_LINE_COLUMNS, ("series_ap", "line_id"), "standing_lines"),
    ("relay_pieces", PIECE_COLUMNS, ("series_ap", "piece_id"), "pieces"),
    ("relay_legs", LEG_COLUMNS, ("series_ap", "leg_num"), "legs"),
    ("relay_leg_attempts", ATTEMPT_COLUMNS, ("series_ap", "leg_num", "attempt_num"), "leg_attempts"),
    ("relay_unstarted_legs", UNSTARTED_COLUMNS, ("series_ap", "seq"), "unstarted_legs"),
    ("relay_leg_handups", HANDUP_COLUMNS, ("series_ap", "leg_num", "attempt"), "handups"),
    ("relay_leg_refs", REF_COLUMNS, ("series_ap", "leg_num", "attempt", "seq"), "leg_refs"),
    ("relay_evaluations", EVALUATION_COLUMNS, ("series_ap", "leg_num", "evaluation_num"), "evaluations"),
    ("relay_piece_check_phases", PHASE_COLUMNS, ("series_ap",), "piece_check_phase"),
    ("relay_piece_checks", PIECE_CHECK_COLUMNS, ("series_ap", "check_id"), "piece_checks"),
    ("relay_audits", AUDIT_COLUMNS, ("series_ap", "audit_id"), "audits"),
    ("relay_work_order_items", WORK_ORDER_COLUMNS, ("series_ap", "audit_id", "item_id"), "work_order_items"),
    ("relay_test_runs", TEST_RUN_COLUMNS, ("run_id",), "test_runs"),
    ("relay_acceptance_recordings", ACCEPTANCE_COLUMNS, ("series_ap", "seq"), "acceptance_recordings"),
    ("relay_series_orders", ORDER_COLUMNS, ("series_ap", "seq"), "series_orders"),
)


def _upsert_sql(table: str, columns: tuple[str, ...], primary_key: tuple[str, ...]) -> str:
    updates = ", ".join(f"{column} = excluded.{column}" for column in columns if column not in primary_key)
    placeholders = ", ".join("?" for _ in columns)
    return (f"INSERT INTO {table}({', '.join(columns)}) VALUES ({placeholders}) "
            f"ON CONFLICT({', '.join(primary_key)}) DO UPDATE SET {updates}")


_UPSERT_SQL = {table: _upsert_sql(table, columns, primary_key)
               for table, columns, primary_key, _ in TABLE_PLAN}


def _rows_for(entry: Mapping[str, Any], key: str) -> tuple:
    value = entry.get(key)
    if key == "series":
        return (value,)
    if key == "piece_check_phase":
        return () if value is None else (value,)
    return tuple(value or ())


def _values(row: Mapping[str, Any], columns: tuple[str, ...]) -> tuple:
    return tuple(row.get(column) for column in columns)


def _with_series(entry: Mapping[str, Any], key: str) -> list[dict]:
    """Each child row with its series key filled in; the series row itself is returned unchanged."""
    rows = _rows_for(entry, key)
    if key == "series":
        return list(rows)
    series_ap = entry["series"]["series_ap"]
    return [{**row, "series_ap": series_ap} for row in rows]


# ------------------------------------------------------------------ in-memory schema validation


def _validate_plan(plan: list[dict[str, Any]], existing: Mapping[str, Mapping[str, Any]],
                   candidate_aps: set[str]) -> None:
    """Replay the complete normalized plan into throwaway SQLite carrying RELAY_SCHEMA, foreign keys on."""
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        for step in RELAY_SCHEMA:
            for statement in ([step] if isinstance(step, str) else step):
                connection.execute(statement)
        # Existing parents can themselves have parents. Defer only this disposable validation database's FK
        # timing, then check the complete final graph explicitly before opening a real Store write.
        connection.execute("PRAGMA defer_foreign_keys = ON")
        for series_ap in sorted(existing):
            if series_ap in candidate_aps:
                continue
            row = existing.get(series_ap)
            if row is None:
                raise RelayInvalidRecord(f"the lump_with parent {series_ap} is absent from the standalone records, "
                                         "the embedded lumped_records and the relay rows")
            connection.execute(_UPSERT_SQL["relay_series"], _values(row, SERIES_COLUMNS))
        for entry in plan:
            for table, columns, primary_key, key in TABLE_PLAN:
                for row in _with_series(entry, key):
                    try:
                        connection.execute(_UPSERT_SQL[table], _values(row, columns))
                    except sqlite3.Error as error:
                        raise RelayInvalidRecord(f"series {entry['series']['series_ap']}, {table} is rejected "
                                                 f"by the relay schema: {error}") from None
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise RelayInvalidRecord("the normalized relay plan has missing foreign-key targets")
    except sqlite3.Error as error:
        raise RelayInvalidRecord(f"the normalized relay plan is rejected by the relay schema: {error}") from None
    finally:
        connection.close()


def _existing_series(store: Store, wanted: set[str]) -> dict[str, dict[str, Any]]:
    if not wanted:
        return {}
    try:
        rows = store.read(
            "WITH RECURSIVE parents(series_ap) AS ("
            f"SELECT series_ap FROM relay_series WHERE series_ap IN ({', '.join('?' for _ in wanted)}) "
            "UNION SELECT s.lump_with_ap FROM relay_series s JOIN parents p ON s.series_ap = p.series_ap "
            "WHERE s.lump_with_ap IS NOT NULL) "
            "SELECT s.* FROM relay_series s JOIN parents p ON s.series_ap = p.series_ap", tuple(sorted(wanted)))
    except sqlite3.OperationalError:
        return {}
    return {row["series_ap"]: dict(row) for row in rows}


# ------------------------------------------------------------------ the import


def _relay_dir(relay_dir: Path | str | None) -> Path:
    if relay_dir is not None:
        return Path(relay_dir)
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    return root / "opencode-companion" / "relay"


def _legacy_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(path for path in directory.glob("*.json") if path.is_file())


def _candidate_records(files: list[Path]) -> dict[str, dict[str, Any]]:
    """Every standalone record plus every embedded lumped copy; a standalone file always wins."""
    standalone: dict[str, dict[str, Any]] = {}
    for path in files:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise RelayInvalidRecord(f"{path.name} is not a readable JSON object ({error})") from None
        data = _mapping(raw, path.name)
        _schema_tag(data, path.name)
        if _legacy_owner_alive(data, path.name):
            raise RelayOwnerAlive(f"{path.name} records an owner whose boot witness is still live: nothing was "
                                  "written")
        series_ap = _ap(data.get("series"), f"{path.name} series")
        if series_ap in standalone:
            raise RelayInvalidRecord(f"{path.name} duplicates series {series_ap} already carried by another "
                                     "standalone legacy record")
        standalone[series_ap] = data
    candidates = dict(standalone)
    pending_records = list(standalone.values())
    while pending_records:
        data = pending_records.pop()
        for position, raw in enumerate(_sequence(data.get("lumped_records"), "lumped_records"), 1):
            embedded = _mapping(raw, "a lumped record")
            # The mandatory standalone-wins rule runs BEFORE any dialect or owner validation: a stale embedded
            # copy of a series a standalone file already carries can never fail the import or override it.
            embedded_ap = None
            raw_series = embedded.get("series")
            if isinstance(raw_series, str) and raw_series.strip():
                try:
                    embedded_ap = _ap(raw_series, f"embedded lumped record {position} series")
                except RelayInvalidRecord:
                    embedded_ap = None
                if embedded_ap is not None and embedded_ap in candidates:
                    # The record itself loses deduplication, but it may be the only container carrying an older
                    # embedded ancestor. Traverse that history without validating this shadowed record's fields.
                    if isinstance(embedded.get("lumped_records"), list):
                        pending_records.append(embedded)
                    continue
            _schema_tag(embedded, "an embedded lumped record")
            if _legacy_owner_alive(embedded, "an embedded lumped record"):
                raise RelayOwnerAlive("an embedded lumped record names a live owner: nothing was written")
            series_ap = embedded_ap or _ap(embedded.get("series"),
                                           f"embedded lumped record {position} series")
            candidates[series_ap] = embedded
            pending_records.append(embedded)
    return candidates


def _order_plans(plans: list[dict[str, Any]], known: set[str], existing=None) -> list[dict[str, Any]]:
    """Strict parent-before-child topological order over the lump_with DAG; a cycle or absent parent fails."""
    by_ap = {entry["series"]["series_ap"]: entry for entry in plans}
    parents = {ap: row["lump_with_ap"] for ap, row in (existing or {}).items()}
    parents.update({ap: entry["series"]["lump_with_ap"] for ap, entry in by_ap.items()})
    for series_ap, parent in parents.items():
        if parent is not None and parent not in known:
            raise RelayInvalidRecord(f"series {series_ap} names a lump_with parent {parent} that no standalone "
                                     "record, embedded lumped record or relay row carries")
    visited: set[str] = set()
    ordered: list[dict[str, Any]] = []
    for series_ap in by_ap:
        chain, active = [], set()
        current = series_ap
        while current is not None and current not in visited:
            if current in active:
                raise RelayInvalidRecord("the lump_with chain is a cycle: " + " -> ".join(chain + [current]))
            active.add(current)
            chain.append(current)
            current = parents.get(current)
        for current in reversed(chain):
            visited.add(current)
            if current in by_ap:
                ordered.append(by_ap[current])
    return ordered


def _apply(store: Store, plan: list[dict[str, Any]], *, stamp: float) -> None:
    """Every normalized row and the gate in ONE ``relay`` transaction; any failure rolls the whole import back."""
    with store.write("relay") as tx:
        for entry in plan:
            for table, columns, primary_key, key in TABLE_PLAN:
                sql = _UPSERT_SQL[table]
                for row in _with_series(entry, key):
                    tx.execute(sql, _values(row, columns))
        tx.execute("INSERT INTO relay_meta(key, value) VALUES (?, ?) "
                   "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                   (MIGRATED_KEY, str(float(stamp))))
        tx.event("relay.series_changed", at=stamp, source="legacy_migrate", series_count=len(plan))


# @beacon[
#   id=engine-relay@migrate,
#   slice_labels=opc-relay-series,opc-engine,
#   kind=ast,
#   comment=Import legacy relay-series/1 and canonical JSON records offline with authored hand-ups and native answers preserved before one atomic UPSERT transaction; _legacy_owner_alive still lazily imports removed proc_witness.witness_matches and apply still calls removed tx.event.,
# ]
def migrate(store: Store, *, relay_dir: Path | str | None = None, apply: bool = False, verify: bool = False,
            now: float | None = None) -> dict:
    """Import legacy rows losslessly, including authored hand-ups and native answer objects, or validate only."""
    stamp = _epoch(now, "now") if now is not None else time.time()
    directory = _relay_dir(relay_dir)
    files = _legacy_files(directory)
    locks = _LegacyLocks()
    try:
        locks.acquire([path.with_suffix(".lock") for path in files], create=bool(apply))
        candidates = _candidate_records(files)
        plans = [_plan_series(data, stamp) for data in candidates.values()]
        needed = {entry["series"]["lump_with_ap"] for entry in plans if entry["series"]["lump_with_ap"]}
        existing = _existing_series(store, needed)
        candidate_aps = {entry["series"]["series_ap"] for entry in plans}
        ordered = _order_plans(plans, candidate_aps | set(existing), existing)
        _validate_plan(ordered, existing, candidate_aps)
        if not apply:
            return {"applied": False,
                    "series_count": len(ordered),
                    "series": [entry["series_ap"] for entry in ordered],
                    "migrated": RelayStore.is_migrated(store)}
        ensure(store)
        _apply(store, ordered, stamp=stamp)
        return {"applied": True,
                "series_count": len(ordered),
                "series": [entry["series_ap"] for entry in ordered],
                "migrated": True,
                "migrated_at": stamp}
    finally:
        locks.release()


__all__ = ["migrate"]
