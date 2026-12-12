"""The one-time relay cutover: legacy ``relay/*.json`` (+ their ``.lock`` files) → typed ``relay_*`` rows, atomically.

What a caller learns:

- ``migrate(store, *, relay_dir=None, apply=False, verify=False, now=None)``: the one fail-closed importer.
  ``relay_dir`` defaults to ``$XDG_STATE_HOME/opencode-companion/relay`` (``~/.local/state`` when the variable is
  unset), the legacy ``SeriesStore``'s own folder.
- **No live owner, ever.** Every ``<series>.lock`` the legacy folder carries is taken non-blocking exclusive
  (``fcntl.flock``, no ``O_CREAT`` on a dry run) and held until the one database transaction commits; a held lock, or
  a legacy record whose ``ownerBootId`` is still that live process, raises ``RelayOwnerAlive``
  (``code='relay_owner_alive'``) with **zero writes**.
- **Everything is parsed and validated in memory first.** A malformed handle, enum, timestamp or piece route raises
  ``RelayInvalidRecord`` before SQLite is touched, so a bad legacy folder leaves the store byte-identical.
- ``apply=False`` (the default; ``verify=True`` reads the same way) writes nothing and returns
  ``{"applied": False, "series_count", "series", "migrated"}``.
- ``apply=True`` inserts every series, standing line, piece, leg, hand-up, ref, piece check, audit, Work Order item and
  test run (``INSERT OR REPLACE``, so a re-run is idempotent per primary key), stamps ``relay_meta['migrated_at']``
  and emits one ``relay.series_changed`` — all in ONE ``Store.write("relay")`` transaction. Any failure rolls the
  whole import back with zero rows.
- The legacy enums are normalized exactly as the live code spelled them: ``'step-down implementer'`` →
  ``'step_down_implementer'``, ``'med'`` → ``'medium'``, ``'NO_GO'`` → ``'NO-GO'``, and a low-risk piece keeps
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
import time
from typing import Any, Iterator, Mapping

from ..store import Store
from .schema import (
    AUDIT_ROLES,
    CHECK_PHASES,
    CHECK_POLICIES,
    CHECK_VERDICTS,
    CONFIDENCES,
    FINDER_STATES,
    FLAGS,
    HANDUP_LEG_STATUSES,
    LANDINGS,
    LEG_PHASES,
    LEG_STATUSES,
    OUTCOME_CODES,
    OUTCOME_LANDING_STOPS,
    PIECE_STATES,
    RECORD_FORMATS,
    REF_KINDS,
    SERIES_STATES,
    SEVERITIES,
    TEST_SCOPES,
    WORK_ORDER_STATUSES,
    canon_ap,
    ensure,
    normalize_confidence,
    normalize_role,
    normalize_verdict,
    validate_piece_risk_route,
)
from .store import MIGRATED_KEY, RelayInvalidRecord, RelayOwnerAlive, RelayStore

DEFAULT_STATE = "stopped"


# ------------------------------------------------------------------ small typed readers


def _epoch(value: Any, what: str, *, optional: bool = False) -> float | None:
    """Epoch seconds from a finite number or an ISO-8601 string (``…Z`` or an explicit offset; a naive one is UTC)."""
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


def _ap(value: Any, what: str) -> str:
    return canon_ap(value)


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


def _enum(value: Any, what: str, allowed: tuple, *, default: Any = None) -> Any:
    if value is None and default is not None:
        return default
    if value not in allowed:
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


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _sessions(leg: Mapping[str, Any]) -> list[str]:
    """Every session a legacy leg ever opened: its current one, its own list and each attempt's session."""
    ordered: list[str] = []
    candidates: list[Any] = [leg.get("session_id") or leg.get("session")]
    candidates += list(leg.get("own_sessions") or [])
    for attempt in leg.get("attempts") or []:
        if isinstance(attempt, Mapping):
            candidates.append(attempt.get("session"))
    for candidate in candidates:
        if isinstance(candidate, str) and candidate and candidate not in ordered:
            ordered.append(candidate)
    return ordered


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


# ------------------------------------------------------------------ the in-memory plan


def _plan_series(data: Mapping[str, Any], stamp: float) -> dict[str, Any]:
    """One legacy series JSON as exactly the rows it becomes; every field validated, nothing written."""
    what = "a legacy relay record"
    options = _mapping(data.get("options"), "options")
    outcome = data.get("outcome")
    outcome = _mapping(outcome, "outcome") if outcome is not None else {}
    interim = data.get("interim_return")
    interim = _mapping(interim, "interim_return") if interim is not None else {}
    interim_outcome = _mapping(interim.get("outcome"), "interim_return.outcome") if interim else {}

    series_ap = _ap(data.get("series"), "series")
    program_ap = _ap(data.get("program"), "program")
    unit_ap = _ap(data.get("unit"), "unit") if data.get("unit") else None
    standing_prompt_ap = _ap(data.get("standing_prompt"), "standing_prompt")
    report_ap = _ap(data.get("report"), "report") if data.get("report") else None
    evidence_home_ap = _ap(data.get("evidence_home"), "evidence_home") if data.get("evidence_home") else None
    lump_with_ap = _ap(data.get("lump_with"), "lump_with") if data.get("lump_with") else None

    code = outcome.get("code")
    if code is not None:
        if isinstance(code, bool) or code not in OUTCOME_CODES:
            raise RelayInvalidRecord(f"{what}'s outcome.code is one of {', '.join(map(str, OUTCOME_CODES))}, "
                                     f"not {code!r}")
        code = int(code)
    reason = outcome.get("reason")
    if (code is None) != (reason is None):
        raise RelayInvalidRecord(f"{what} carries an outcome code and reason together, never one of them alone")
    landing = outcome.get("landing_stop")
    if landing is not None:
        _enum(landing, "outcome.landing_stop", OUTCOME_LANDING_STOPS)

    interim_reason = interim_outcome.get("reason") or interim.get("reason")
    interim_report = _ap(interim.get("report"), "interim_return.report") if interim.get("report") else None

    started_at = (_epoch(data.get("started_at"), "started_at", optional=True)
                  if data.get("started_at") is not None else _epoch(data.get("started"), "started", optional=True))
    finished_at = (_epoch(data.get("finished_at"), "finished_at", optional=True)
                   if data.get("finished_at") is not None else _epoch(data.get("ended"), "ended", optional=True))
    updated_at = _epoch(data.get("updated_at"), "updated_at", optional=True)
    if updated_at is None:
        updated_at = finished_at if finished_at is not None else started_at
    if started_at is None:
        started_at = finished_at if finished_at is not None else (updated_at if updated_at is not None else stamp)
    if updated_at is None:
        updated_at = started_at

    worktree_path = options.get("worktree") or data.get("worktree") or ""
    if not isinstance(worktree_path, str):
        raise RelayInvalidRecord(f"{what}'s worktree is a string, not {worktree_path!r}")
    if "scratch" in options:
        scratch_path = options.get("scratch")
    else:
        scratch_path = data.get("scratch")
    if scratch_path is not None and not isinstance(scratch_path, str):
        raise RelayInvalidRecord(f"{what}'s scratch is a string or null, not {scratch_path!r}")

    row = {
        "series_ap": series_ap,
        "program_ap": program_ap,
        "unit_ap": unit_ap,
        "standing_prompt_ap": standing_prompt_ap,
        "standing_prompt_sha256": _text(data.get("standing_prompt_sha256"), "standing_prompt_sha256",
                                        default=""),
        "worktree_path": worktree_path,
        "scratch_path": scratch_path,
        "branch": _text(data.get("branch"), "branch", default=""),
        "base_sha": _text(data.get("base_sha"), "base_sha", default=""),
        "head_sha": _text(data.get("head_sha"), "head_sha", default=""),
        "lump_with_ap": lump_with_ap,
        "record_format": _enum(data.get("record_format", 3), "record_format", RECORD_FORMATS),
        "state": _enum(data.get("state") or DEFAULT_STATE, "state", SERIES_STATES),
        "stop_reason": None if data.get("stop_reason") is None else str(data.get("stop_reason")),
        "outcome_code": code,
        "outcome_reason": None if reason is None else str(reason),
        "outcome_detail": None if outcome.get("detail") is None else str(outcome.get("detail")),
        "outcome_landing_stop": landing,
        "interim_outcome_reason": None if interim_reason is None else str(interim_reason),
        "interim_report_ap": interim_report,
        "interim_consumed": _flag(interim.get("consumed")),
        "owner_pid": None,
        "owner_start": None,
        "owner_boot_id": None,   # a migrated stopped legacy record never fabricates a live boot witness
        "report_ap": report_ap,
        "report_error": None if data.get("report_error") is None else str(data.get("report_error")),
        "evidence_home_ap": evidence_home_ap,
        "config_json": _dump(dict(_mapping(data.get("config"), "config"))),
        "started_at": started_at,
        "updated_at": updated_at,
        "finished_at": finished_at,
        "version": int(data.get("version") or 1),
    }
    raw_owner = data.get("ownerPid") if data.get("ownerPid") is not None else data.get("owner_pid")
    if raw_owner is not None:
        try:
            row["owner_pid"] = int(raw_owner)
        except (TypeError, ValueError):
            raise RelayInvalidRecord(f"{what}'s ownerPid is a whole number, not {raw_owner!r}") from None
    raw_start = data.get("ownerStart") if data.get("ownerStart") is not None else data.get("owner_start")
    if raw_start is not None:
        row["owner_start"] = str(raw_start)

    lines = [_standing_line(index, line) for index, line in
             enumerate(_sequence(data.get("standing_lines"), "standing_lines"), 1)]
    pieces = [_piece(index, piece) for index, piece in enumerate(_sequence(data.get("pieces"), "pieces"), 1)]
    legs = [_leg(index, leg) for index, leg in enumerate(_sequence(data.get("legs"), "legs"), 1)]
    piece_checks = [_piece_check(index, check)
                    for index, check in enumerate(_sequence(data.get("piece_checks"), "piece_checks"), 1)]
    audits = [_audit(index, audit) for index, audit in enumerate(_sequence(data.get("audits"), "audits"), 1)]
    work_order_items = [_work_order(index, item)
                        for index, item in enumerate(_sequence(data.get("work_order_items"), "work_order_items"), 1)]
    for audit in audits:
        work_order_items += [_work_order(index, item, audit=audit["audit_id"]) for index, item in
                             enumerate(audit.pop("_work_order_items"), 1)]
    test_runs = [_test_run(index, run) for index, run in enumerate(_sequence(data.get("test_runs"), "test_runs"), 1)]
    return {"series": row, "standing_lines": lines, "pieces": pieces, "legs": legs,
            "piece_checks": piece_checks, "audits": audits, "work_order_items": work_order_items,
            "test_runs": test_runs, "series_ap": series_ap}


def _standing_line(index: int, line: Any) -> dict:
    data = _mapping(line, "a standing line")
    return {"line_id": _text(data.get("line_id"), "line_id"),
            "ordinal": int(data.get("ordinal") or index),
            "binding": _flag(data.get("binding")),
            "text": _text(data.get("text"), "standing line text"),
            "active": 0 if data.get("active") is False else 1}


def _piece(index: int, piece: Any) -> dict:
    data = _mapping(piece, "a piece")
    risk, route = validate_piece_risk_route(data.get("risk"), data.get("route"))
    policy = data.get("check_policy")
    if policy is not None:
        policy = _enum(policy, "check_policy", CHECK_POLICIES)
    return {"piece_id": _text(data.get("piece_id") or data.get("id"), "piece_id"),
            "ordinal": int(data.get("ordinal") or index),
            "risk": risk,
            "route": route,
            "check_policy": policy,
            "depends_on_json": _dump(_strings(data.get("depends_on"), "depends_on")),
            "done_when_json": _dump(_strings(data.get("done_when"), "done_when")),
            "state": _enum(data.get("state") or "open", "piece state", PIECE_STATES),
            "spills": int(data.get("spills") or 0),
            "step_up_pending": _flag(data.get("step_up_pending")),
            "step_up_reason": None if data.get("step_up_reason") is None else str(data.get("step_up_reason")),
            "reopen_count": int(data.get("reopen_count") or 0),
            "version": int(data.get("version") or 1)}


def _leg(index: int, leg: Any) -> dict:
    data = _mapping(leg, "a leg")
    leg_num = int(data.get("leg_num") or data.get("num") or index)
    handups = [_handup(leg_num, position, handup) for position, handup in
               enumerate(_sequence(data.get("handups"), "handups"), 1)]
    refs = []
    for handup in handups:
        refs.extend(handup.pop("_refs"))
    return {"leg_num": leg_num,
            "phase": _enum(data.get("phase") or "build", "leg phase", LEG_PHASES),
            "role": normalize_role(data.get("role") or "implementer"),
            "socket_ap": _ap(data.get("socket_ap") or data.get("socket"), "leg socket"),
            "session_id": None if not (data.get("session_id") or data.get("session"))
            else str(data.get("session_id") or data.get("session")),
            "own_sessions_json": _dump(_sessions(data)),
            "agent": _text(data.get("agent"), "leg agent", default=""),
            "assigned_pieces_json": _dump(_strings(data.get("assigned_pieces"), "assigned_pieces")),
            "status": _enum(data.get("status") or "running", "leg status", LEG_STATUSES),
            "base_sha": _text(data.get("base_sha"), "leg base_sha", default=""),
            "head_sha": None if data.get("head_sha") is None else str(data.get("head_sha")),
            "started_at": _epoch(data.get("started_at"), "leg started_at", optional=True) or 0.0,
            "ended_at": _epoch(data.get("ended_at"), "leg ended_at", optional=True),
            "version": int(data.get("version") or 1),
            "_handups": handups,
            "_refs": refs}


def _handup(leg_num: int, index: int, handup: Any) -> dict:
    data = _mapping(handup, "a hand-up")
    attempt = int(data.get("attempt") or index)
    refs = []
    for position, ref in enumerate(_sequence(data.get("refs"), "refs"), 1):
        refs.append(_ref(attempt, position, ref))
    return {"leg_num": leg_num,
            "attempt": attempt,
            "landing": _enum(data.get("landing"), "landing", LANDINGS),
            "confidence": normalize_confidence(data.get("confidence")),
            "flag": _enum(data.get("flag") or "none", "flag", FLAGS),
            "head_sha": _text(data.get("head_sha"), "hand-up head_sha", default=""),
            "base_sha": _text(data.get("base_sha"), "hand-up base_sha", default=""),
            "leg_status": _enum(data.get("leg_status") or "credited", "leg_status", HANDUP_LEG_STATUSES),
            "pieces_done_json": _dump(_strings(data.get("pieces_done"), "pieces_done")),
            "piece_open": None if data.get("piece_open") is None else str(data.get("piece_open")),
            "next_step": None if data.get("next_step") is None else str(data.get("next_step")),
            "evidence_path": None if data.get("evidence_path") is None else str(data.get("evidence_path")),
            "evidence_sha256": None if data.get("evidence_sha256") is None else str(data.get("evidence_sha256")),
            "recorded_at": _epoch(data.get("recorded_at"), "hand-up recorded_at", optional=True) or 0.0,
            "_refs": refs}


def _ref(attempt: int, index: int, ref: Any) -> dict:
    data = _mapping(ref, "a hand-up ref")
    return {"attempt": attempt,
            "seq": int(data.get("seq") or index),
            "ref_kind": _enum(data.get("ref_kind"), "ref_kind", REF_KINDS),
            "line_id": None if data.get("line_id") is None else str(data.get("line_id")),
            "piece_id": None if data.get("piece_id") is None else str(data.get("piece_id")),
            "detail": _text(data.get("detail"), "ref detail")}


def _piece_check(index: int, check: Any) -> dict:
    data = _mapping(check, "a piece check")
    verdict = data.get("verdict")
    return {"check_id": _text(data.get("check_id") or data.get("id"), "check_id"),
            "piece_id": _text(data.get("piece_id"), "piece_id"),
            "leg_num": int(data.get("leg_num") or 1),
            "phase": _enum(data.get("phase") or "open", "check phase", CHECK_PHASES),
            "verdict": None if verdict is None else _enum(verdict, "check verdict", CHECK_VERDICTS),
            "socket_ap": _ap(data.get("socket_ap") or data.get("socket"), "check socket")
            if (data.get("socket_ap") or data.get("socket")) else None,
            "session_id": None if data.get("session_id") is None else str(data.get("session_id")),
            "agent": None if data.get("agent") is None else str(data.get("agent")),
            "note": None if data.get("note") is None else str(data.get("note")),
            "opened_at": _epoch(data.get("opened_at"), "check opened_at", optional=True) or 0.0,
            "applied_at": _epoch(data.get("applied_at"), "check applied_at", optional=True),
            "version": int(data.get("version") or 1)}


def _audit(index: int, audit: Any) -> dict:
    data = _mapping(audit, "an audit")
    verdict = data.get("verdict")
    confidence = data.get("confidence")
    return {"audit_id": _text(data.get("audit_id") or data.get("id"), "audit_id"),
            "role": _enum(data.get("role") or "adjudicator", "audit role", AUDIT_ROLES),
            "socket_ap": _ap(data.get("socket_ap") or data.get("socket"), "audit socket"),
            "session_id": None if data.get("session_id") is None else str(data.get("session_id")),
            "prescreen_run_id": None if data.get("prescreen_run_id") is None else str(data.get("prescreen_run_id")),
            "finder_state": None if data.get("finder_state") is None
            else _enum(data.get("finder_state"), "finder_state", FINDER_STATES),
            "verdict": None if verdict is None else normalize_verdict(verdict),
            "confidence": None if confidence is None else normalize_confidence(confidence),
            "verdict_ap": _ap(data.get("verdict_ap"), "verdict_ap") if data.get("verdict_ap") else None,
            "started_at": _epoch(data.get("started_at"), "audit started_at", optional=True) or 0.0,
            "finished_at": _epoch(data.get("finished_at"), "audit finished_at", optional=True),
            "version": int(data.get("version") or 1),
            "_work_order_items": _sequence(data.get("work_order_items"), "work_order_items")}


def _work_order(index: int, item: Any, *, audit: str | None = None) -> dict:
    data = _mapping(item, "a work order item")
    return {"audit_id": _text(data.get("audit_id") or audit, "work order audit_id"),
            "item_id": _text(data.get("item_id") or data.get("id"), "work order item_id"),
            "piece_id": None if data.get("piece_id") is None else str(data.get("piece_id")),
            "severity": _enum(data.get("severity"), "severity", SEVERITIES),
            "status": _enum(data.get("status") or "open", "work order status", WORK_ORDER_STATUSES),
            "summary": _text(data.get("summary"), "work order summary")}


def _test_run(index: int, run: Any) -> dict:
    data = _mapping(run, "a test run")
    return {"run_id": _text(data.get("run_id") or data.get("id"), "run_id"),
            "leg_num": None if data.get("leg_num") is None else int(data.get("leg_num")),
            "scope_kind": _enum(data.get("scope_kind"), "scope_kind", TEST_SCOPES),
            "test_selector": _text(data.get("test_selector"), "test_selector"),
            "exit_code": int(data.get("exit_code") or 0),
            "passed": int(data.get("passed") or 0),
            "failed": int(data.get("failed") or 0),
            "errors": int(data.get("errors") or 0),
            "duration_s": float(data.get("duration_s") or 0.0),
            "artifact_path": None if data.get("artifact_path") is None else str(data.get("artifact_path")),
            "artifact_sha256": None if data.get("artifact_sha256") is None else str(data.get("artifact_sha256")),
            "recorded_at": _epoch(data.get("recorded_at"), "test run recorded_at", optional=True) or 0.0}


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


def _apply(store: Store, plan: list[dict[str, Any]], *, stamp: float) -> None:
    """Every parsed row and the gate in ONE ``relay`` transaction; any failure rolls the whole import back."""
    with store.write("relay") as tx:
        for entry in plan:
            row = entry["series"]
            tx.execute(
                "INSERT OR REPLACE INTO relay_series(series_ap, program_ap, unit_ap, standing_prompt_ap, "
                "standing_prompt_sha256, worktree_path, scratch_path, branch, base_sha, head_sha, lump_with_ap, "
                "record_format, state, stop_reason, outcome_code, outcome_reason, outcome_detail, "
                "outcome_landing_stop, interim_outcome_reason, interim_report_ap, interim_consumed, owner_pid, "
                "owner_start, owner_boot_id, report_ap, report_error, evidence_home_ap, config_json, started_at, "
                "updated_at, finished_at, version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,"
                "?,?)",
                (row["series_ap"], row["program_ap"], row["unit_ap"], row["standing_prompt_ap"],
                 row["standing_prompt_sha256"], row["worktree_path"], row["scratch_path"], row["branch"],
                 row["base_sha"], row["head_sha"], row["lump_with_ap"], row["record_format"], row["state"],
                 row["stop_reason"], row["outcome_code"], row["outcome_reason"], row["outcome_detail"],
                 row["outcome_landing_stop"], row["interim_outcome_reason"], row["interim_report_ap"],
                 row["interim_consumed"], row["owner_pid"], row["owner_start"], row["owner_boot_id"],
                 row["report_ap"], row["report_error"], row["evidence_home_ap"], row["config_json"],
                 row["started_at"], row["updated_at"], row["finished_at"], row["version"]))
            for line in entry["standing_lines"]:
                tx.execute(
                    "INSERT OR REPLACE INTO relay_standing_lines(series_ap, line_id, ordinal, binding, text, active) "
                    "VALUES (?,?,?,?,?,?)",
                    (row["series_ap"], line["line_id"], line["ordinal"], line["binding"], line["text"],
                     line["active"]))
            for piece in entry["pieces"]:
                tx.execute(
                    "INSERT OR REPLACE INTO relay_pieces(series_ap, piece_id, ordinal, risk, route, check_policy, "
                    "depends_on_json, done_when_json, state, spills, step_up_pending, step_up_reason, reopen_count, "
                    "version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (row["series_ap"], piece["piece_id"], piece["ordinal"], piece["risk"], piece["route"],
                     piece["check_policy"], piece["depends_on_json"], piece["done_when_json"], piece["state"],
                     piece["spills"], piece["step_up_pending"], piece["step_up_reason"], piece["reopen_count"],
                     piece["version"]))
            for leg in entry["legs"]:
                tx.execute(
                    "INSERT OR REPLACE INTO relay_legs(series_ap, leg_num, phase, role, socket_ap, session_id, "
                    "own_sessions_json, agent, assigned_pieces_json, status, base_sha, head_sha, started_at, "
                    "ended_at, version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (row["series_ap"], leg["leg_num"], leg["phase"], leg["role"], leg["socket_ap"],
                     leg["session_id"], leg["own_sessions_json"], leg["agent"], leg["assigned_pieces_json"],
                     leg["status"], leg["base_sha"], leg["head_sha"], leg["started_at"], leg["ended_at"],
                     leg["version"]))
                for handup in leg["_handups"]:
                    tx.execute(
                        "INSERT OR REPLACE INTO relay_leg_handups(series_ap, leg_num, attempt, landing, confidence, "
                        "flag, head_sha, base_sha, leg_status, pieces_done_json, piece_open, next_step, "
                        "evidence_path, evidence_sha256, recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (row["series_ap"], leg["leg_num"], handup["attempt"], handup["landing"],
                         handup["confidence"], handup["flag"], handup["head_sha"], handup["base_sha"],
                         handup["leg_status"], handup["pieces_done_json"], handup["piece_open"],
                         handup["next_step"], handup["evidence_path"], handup["evidence_sha256"],
                         handup["recorded_at"]))
                for ref in leg["_refs"]:
                    tx.execute(
                        "INSERT OR REPLACE INTO relay_leg_refs(series_ap, leg_num, attempt, seq, ref_kind, line_id, "
                        "piece_id, detail) VALUES (?,?,?,?,?,?,?,?)",
                        (row["series_ap"], leg["leg_num"], ref["attempt"], ref["seq"], ref["ref_kind"],
                         ref["line_id"], ref["piece_id"], ref["detail"]))
            for check in entry["piece_checks"]:
                tx.execute(
                    "INSERT OR REPLACE INTO relay_piece_checks(series_ap, check_id, piece_id, leg_num, phase, "
                    "verdict, socket_ap, session_id, agent, note, opened_at, applied_at, version) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (row["series_ap"], check["check_id"], check["piece_id"], check["leg_num"], check["phase"],
                     check["verdict"], check["socket_ap"], check["session_id"], check["agent"], check["note"],
                     check["opened_at"], check["applied_at"], check["version"]))
            for audit in entry["audits"]:
                tx.execute(
                    "INSERT OR REPLACE INTO relay_audits(series_ap, audit_id, role, socket_ap, session_id, "
                    "prescreen_run_id, finder_state, verdict, confidence, verdict_ap, started_at, finished_at, "
                    "version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (row["series_ap"], audit["audit_id"], audit["role"], audit["socket_ap"], audit["session_id"],
                     audit["prescreen_run_id"], audit["finder_state"], audit["verdict"], audit["confidence"],
                     audit["verdict_ap"], audit["started_at"], audit["finished_at"], audit["version"]))
            for item in entry["work_order_items"]:
                tx.execute(
                    "INSERT OR REPLACE INTO relay_work_order_items(series_ap, audit_id, item_id, piece_id, severity, "
                    "status, summary) VALUES (?,?,?,?,?,?,?)",
                    (row["series_ap"], item["audit_id"], item["item_id"], item["piece_id"], item["severity"],
                     item["status"], item["summary"]))
            for run in entry["test_runs"]:
                tx.execute(
                    "INSERT OR REPLACE INTO relay_test_runs(run_id, series_ap, leg_num, scope_kind, test_selector, "
                    "exit_code, passed, failed, errors, duration_s, artifact_path, artifact_sha256, recorded_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (run["run_id"], row["series_ap"], run["leg_num"], run["scope_kind"], run["test_selector"],
                     run["exit_code"], run["passed"], run["failed"], run["errors"], run["duration_s"],
                     run["artifact_path"], run["artifact_sha256"], run["recorded_at"]))
        tx.execute("INSERT OR REPLACE INTO relay_meta(key, value) VALUES (?, ?)", (MIGRATED_KEY, str(float(stamp))))
        tx.event("relay.series_changed", at=stamp, source="legacy_migrate", series_count=len(plan))


def migrate(store: Store, *, relay_dir: Path | str | None = None, apply: bool = False, verify: bool = False,
            now: float | None = None) -> dict:
    """Import the legacy relay folder into the ``relay_*`` rows — or, without ``apply``, report what would happen."""
    stamp = float(now) if now is not None else time.time()
    directory = _relay_dir(relay_dir)
    files = _legacy_files(directory)
    locks = _LegacyLocks()
    try:
        locks.acquire([path.with_suffix(".lock") for path in files], create=bool(apply))
        plan: list[dict[str, Any]] = []
        for path in files:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise RelayInvalidRecord(f"{path.name} is not a readable JSON object ({error})") from None
            data = _mapping(raw, path.name)
            if _legacy_owner_alive(data, path.name):
                raise RelayOwnerAlive(f"{path.name} records an owner whose boot witness is still live: nothing was "
                                      "written")
            plan.append(_plan_series(data, stamp))
        if not apply:
            return {"applied": False,
                    "series_count": len(plan),
                    "series": [entry["series_ap"] for entry in plan],
                    "migrated": RelayStore.is_migrated(store)}
        ensure(store)
        _apply(store, plan, stamp=stamp)
        return {"applied": True,
                "series_count": len(plan),
                "series": [entry["series_ap"] for entry in plan],
                "migrated": True,
                "migrated_at": stamp}
    finally:
        locks.release()


__all__ = ["migrate"]
