"""Core single-owner writers, I-3 checks, bounded owes_work, and X11 proofs for `sessions` (Destination 2, 2c)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
import uuid
from typing import Any, Mapping, Sequence

from .. import identity
from ..identity import IdentityRefused, _non_empty_session_vars
from . import (
    CoreExtensions,
    FillerLoadError,
    StateRefused,
    check_tx_modules,
    process,
    require_executable_filler,
    stop_write_modules,
)
from .process import read_process
from .schema import RUNNING_PREDICATE

_AP_ID_RE = re.compile(r"^\[ap:[A-Za-z0-9]{3,}\]$")
_VALID_ENGINES = frozenset({"claude", "opencode", "antigravity"})
_STANDING_SEATS = frozenset({"role:primary", "role:inbox", "role:desk", "role:allocator"})
_RECOVERABLE_STANDING_SEATS = frozenset({"role:inbox", "role:desk", "role:allocator"})
_VALID_STOP_KINDS = frozenset({"done", "partial", "failed", "halted", "waiting", "handoff"})
_STOP_STANCE_KINDS = frozenset({"done", "halted", "waiting"})

_CORE_SESSION_COLUMNS: frozenset[str] = frozenset({
    "id",
    "engine",
    "program",
    "socket",
    "parent",
    "role",
    "model",
    "requested_model",
    "requested_ladder",
    "requested_rung",
    "generation",
    "pid",
    "pid_start",
    "boot_id",
    "binding_sha256",
    "spool",
    "read_offset",
    "seat",
    "seat_number",
    "holds_seat",
    "seat_input",
    "covered_seq",
    "stop_kind",
    "stopped_at",
    "stop_note",
    "context_tokens",
    "context_window",
    "context_at",
    "started_at",
    "started_by_job",
    "live_state",
    "last_activity_at",
    "stop_act_generation",
    "explicit_closed",
    "engine_session_id",
    "program_kind",
    "transcript_path",
    "run_dir",
    "cwd",
    "effort",
    "run_scope",
    "drained_generation",
    "close_on_done",
    "label",
    "excluded_families",
    "prompt_source",
})


def _load_extensions_requiring_all(requirements: Sequence[tuple[str, str]]) -> CoreExtensions:
    req_by_piece = {piece: iface for piece, iface in requirements}
    try:
        exts = identity.load_extension_fillers()
    except FillerLoadError as exc:
        if exc.piece in req_by_piece:
            piece = exc.piece
            iface = req_by_piece[piece]
            raise StateRefused(
                f"required_piece_missing:{piece}",
                f"required filler {piece} failed to load for {iface}: {exc.message}",
                details={"piece": piece, "interface": iface},
            ) from None
        raise
    for piece, iface in requirements:
        require_executable_filler(piece, iface, registry=exts)
    return exts


def _load_extensions_requiring(piece: str, interface: str) -> CoreExtensions:
    return _load_extensions_requiring_all(((piece, interface),))


def _validate_ap_id(value: Any, *, field: str = "id") -> str:
    if not isinstance(value, str) or not _AP_ID_RE.match(value):
        raise StateRefused("invalid_argument", f"{field} must be a bracketed [ap:CORE] handle, got {value!r}")
    return value


def _validate_seat_syntax(seat: Any) -> str:
    if not isinstance(seat, str):
        raise StateRefused("invalid_argument", f"invalid seat: {seat!r}")
    if seat in _STANDING_SEATS:
        return seat
    if seat.startswith("program:") and _AP_ID_RE.match(seat[len("program:") :]):
        return seat
    raise StateRefused("invalid_argument", f"invalid seat address: {seat!r}")


def _parse_stored_exclusions(raw: Any) -> list[str] | None:
    if raw is None:
        return None
    if isinstance(raw, list):
        return list(raw)
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            raise StateRefused("not_proved", f"malformed excluded_families JSON: {raw!r}") from None
        if not isinstance(parsed, list) or not all(isinstance(x, str) and x.strip() for x in parsed):
            raise StateRefused("not_proved", f"invalid excluded_families value: {raw!r}")
        return parsed
    raise StateRefused("not_proved", f"invalid excluded_families value: {raw!r}")


def _sha256_hex(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _parse_int_env(env: Mapping[str, Any], name: str) -> int | None:
    raw = env.get(name)
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return int(raw.strip())
        except ValueError:
            return None
    return None


def _read_effective_exclusions_for_session(tx: Any, row: Mapping[str, Any]) -> list[str] | None:
    if row["program"] is not None:
        prog = tx.execute(
            "SELECT excluded_families FROM programs WHERE id = ?",
            (row["program"],),
        ).fetchone()
        if prog is None:
            raise StateRefused("no_program", f"program {row['program']} has no row")
        if prog["excluded_families"] is None:
            raise StateRefused("not_recorded", f"exclusions for program {row['program']} are not recorded")
        return _parse_stored_exclusions(prog["excluded_families"])
    return _parse_stored_exclusions(row["excluded_families"])


# @beacon[
#   id=engine.state.sessions@check_caller,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=In-transaction caller attestation: resolves session_identity when omitted, checks explicit session_id against a supplied env, requires a recorded sessions row, and verifies Claude and Neon generation and SHA256 binding. A stopped row still attests when those identity checks pass; live_state is not an admission check here.,
# ]
def check_caller(
    tx: Any,
    session_id: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Attest a recorded session inside `tx`, checking Claude/Neon generation and binding independently of live_state."""
    if session_id is None:
        try:
            sid = identity.session_identity(os.environ if env is None else env)
        except IdentityRefused as err:
            raise StateRefused(err.code, err.message) from None
    else:
        sid = session_id
        if env is not None:
            found = _non_empty_session_vars(env)
            if len(found) > 1:
                names = ", ".join(name for name, _ in found)
                raise StateRefused(
                    "several_identities",
                    f"multiple session identity environment variables set: {names}",
                )
            if len(found) == 1 and found[0][1] != session_id:
                raise StateRefused(
                    "identity_mismatch",
                    f"caller {session_id!r} disagrees with {found[0][0]}={found[0][1]!r}",
                )

    row = tx.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {sid!r} has no row")
    check_env = os.environ if env is None else env
    engine = row["engine"]
    if engine == "claude":
        gen = _parse_int_env(check_env, "CC_CONTEXT_GENERATION")
        if gen is None or gen != row["generation"]:
            raise StateRefused(
                "stale_generation",
                f"CC_CONTEXT_GENERATION={check_env.get('CC_CONTEXT_GENERATION')!r} does not match generation {row['generation']}",
            )
        binding = check_env.get("CC_CONTEXT_BINDING")
        if not isinstance(binding, str) or not binding or row["binding_sha256"] != _sha256_hex(binding):
            raise StateRefused("binding_mismatch", f"CC_CONTEXT_BINDING does not match session {sid!r}")
    elif engine == "antigravity":
        gen = _parse_int_env(check_env, "AGY_CONTEXT_GENERATION")
        if gen is None or gen != row["generation"]:
            raise StateRefused(
                "stale_generation",
                f"AGY_CONTEXT_GENERATION={check_env.get('AGY_CONTEXT_GENERATION')!r} does not match generation {row['generation']}",
            )
        binding = check_env.get("AGY_CONTEXT_BINDING")
        if not isinstance(binding, str) or not binding or row["binding_sha256"] != _sha256_hex(binding):
            raise StateRefused("binding_mismatch", f"AGY_CONTEXT_BINDING does not match session {sid!r}")
    return dict(row)


# @beacon[
#   id=engine.state.sessions@holds,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Indexed in-transaction seat-hold predicate over UNIQUE idx_sessions_seat_held (holds_seat = 1).,
# ]
def holds(tx: Any, session_id: str, seat: str) -> bool:
    """Return True iff `session_id` currently holds `seat` (`holds_seat = 1`) in `tx`."""
    row = tx.execute(
        "SELECT id FROM sessions WHERE seat = ? AND holds_seat = 1",
        (seat,),
    ).fetchone()
    return row is not None and row["id"] == session_id


# @beacon[
#   id=engine.state.sessions@ended_by_act,
#   slice_labels=opc-data-map,opc-session-lifecycle,opc-seat-lifecycle,opc-room-api,
#   kind=ast,
#   comment=Sole cause reader across all three engines: stop_act_generation == generation for Claude and Neon and stop_act_generation == 0 for OpenCode, strictly independent of live_state; reconciliation neither manufactures nor clears a stop act.,
# ]
def ended_by_act(row: Mapping[str, Any]) -> bool:
    """Read the stored stop cause across all three engines independently of reconciliation's live_state."""
    if row["engine"] == "opencode":
        return row["stop_act_generation"] == 0
    return row["stop_act_generation"] is not None and row["stop_act_generation"] == row["generation"]


# @beacon[
#   id=engine.state.sessions@displaced_from_seat,
#   slice_labels=opc-data-map,opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=Sole canonical displaced-holder reader: true iff sessions.seat and sessions.seat_number are recorded and holds_seat is 0 (excludes unseated sessions and pre-seating starts).,
# ]
def displaced_from_seat(row: Mapping[str, Any]) -> bool:
    """Return True iff `row` previously held a seat (`seat` and `seat_number` set) and no longer holds it."""
    seat = row["seat"]
    return isinstance(seat, str) and bool(seat) and row["seat_number"] is not None and int(row["holds_seat"]) == 0


# @beacon[
#   id=engine.state.sessions@touch_activity,
#   slice_labels=opc-data-map,opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=Monotonic activity writer for our send and observed OpenCode acts; writes the supplied fact only and never derives a timestamp from a transcript or process.,
# ]
def touch_activity(tx: Any, session: str, activity_at: float) -> None:
    """Record an activity timestamp without moving a newer fact backwards."""
    tx.execute(
        "UPDATE sessions SET last_activity_at = MAX(COALESCE(last_activity_at, 0), ?) WHERE id = ?",
        (float(activity_at), session),
    )


class _SnapshotCursor:
    """Minimal read-only cursor over rows fetched from a Store ReadSnapshot."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[Any]:
        return list(self._rows)


class _SnapshotTx:
    """Single read-only execute adapter over a Store ReadSnapshot carrying .store for Room reads."""

    def __init__(self, snap: Any) -> None:
        self._snap = snap
        self.store = snap.store

    def execute(self, sql: str, args: Sequence[Any] = ()) -> _SnapshotCursor:
        return _SnapshotCursor(list(self._snap.read(sql, args)))


# @beacon[
#   id=engine.state.sessions@active_desk_run,
#   slice_labels=opc-program-core,opc-desk-rulings,opc-seat-lifecycle,
#   kind=ast,
#   comment=Sole core active Desk-run attestation predicate: fast-paths None for non-desk-run/seated/closing callers with zero desk_runs reads, and verifies open non-legacy desk_runs(state='open', legacy_imported=0) via Room.desk_open_run_for_session on tx, failing closed with StateRefused(unknown_coverage) when desk_runs is absent.,
# ]
def active_desk_run(tx: Any, caller_row: Mapping[str, Any]) -> str | None:
    """Return attested open non-legacy desk_runs.run_id for caller_row, else None (fails closed on missing desk_runs)."""
    if (
        caller_row.get("role") != "desk-run"
        or caller_row.get("holds_seat") != 0
        or caller_row.get("live_state") != "running"
    ):
        return None
    store = getattr(tx, "store", None)
    if store is None:
        raise StateRefused("unknown_coverage", "cannot attest desk_runs without Store handle")
    from ..room import Room

    res = Room.over(store).desk_open_run_for_session(str(caller_row["id"]), tx=tx)
    if not isinstance(res, Mapping) or not res.get("ok"):
        err = res.get("error") if isinstance(res, Mapping) and isinstance(res.get("error"), Mapping) else {}
        code = str((res.get("code") if isinstance(res, Mapping) else None) or err.get("code") or "unknown_coverage")
        msg = str(
            (res.get("message") if isinstance(res, Mapping) else None)
            or err.get("message")
            or "cannot verify open desk_runs row"
        )
        raise StateRefused(code, msg)
    run = res.get("data")
    if (
        isinstance(run, Mapping)
        and run.get("state") == "open"
        and run.get("legacy_imported") == 0
        and run.get("desk_session") == caller_row["id"]
        and isinstance(run.get("run_id"), str)
        and bool(run["run_id"])
    ):
        return str(run["run_id"])
    return None


# @beacon[
#   id=engine.state.sessions@holds_program_authority,
#   slice_labels=opc-program-core,opc-desk-rulings,opc-seat-lifecycle,
#   kind=ast,
#   comment=Sole core program-authority predicate shared across sessions.seat, oc_launch, oc_optimizer (_require_holder and resume_seat), engine.optimizer.store.record_pass_event, and CardsStore: admits program:<P> holder, role:primary holder, optional role:desk, and optional attested open non-legacy desk-run via active_desk_run.,
# ]
def holds_program_authority(
    tx: Any,
    caller_row: Mapping[str, Any],
    program: str,
    *,
    allow_desk_run: bool = False,
    allow_role_desk: bool = False,
) -> bool:
    """Return True iff caller_row holds authority over `program` inside `tx`."""
    cid = str(caller_row["id"])
    if holds(tx, cid, f"program:{program}"):
        return True
    if holds(tx, cid, "role:primary"):
        return True
    if allow_role_desk and holds(tx, cid, "role:desk"):
        return True
    if allow_desk_run and active_desk_run(tx, caller_row) is not None:
        return True
    return False


def check_program_authority_snapshot(
    store: Any,
    program: str,
    *,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    allow_desk_run: bool = False,
    allow_role_desk: bool = False,
) -> dict[str, Any]:
    """Read-snapshot preflight: check_caller + holds_program_authority; returns caller_row or raises StateRefused."""
    with store.read_snapshot() as snap:
        tx = _SnapshotTx(snap)
        caller_row = check_caller(tx, caller, env)
        if not holds_program_authority(
            tx,
            caller_row,
            program,
            allow_desk_run=allow_desk_run,
            allow_role_desk=allow_role_desk,
        ):
            suffix = " (nor an active open desk-run)" if allow_desk_run else ""
            raise StateRefused(
                "no_authority",
                f"caller {caller_row['id']} holds neither program:{program} nor role:primary{suffix}",
            )
        return caller_row


def caller_can_seat_program_case2(
    tx: Any,
    caller_row: Mapping[str, Any],
    program: str,
    *,
    current_holder: Mapping[str, Any] | None,
    expect_holder_generation: int | None = None,
) -> bool:
    """Shared predicate for program:[ap:P] Case 2 seating: role:primary, role:desk (Option 3A), active desk-run, or role:allocator over a gone/closing holder."""
    if holds_program_authority(
        tx,
        caller_row,
        program,
        allow_desk_run=True,
        allow_role_desk=True,
    ):
        return True
    return holds(tx, str(caller_row["id"]), "role:allocator") and _holder_cannot_act(
        tx,
        current_holder,
        expect_holder_generation,
    )


# @beacon[
#   id=engine.state.sessions@waiter_address_for,
#   slice_labels=opc-program-core,opc-seat-lifecycle,opc-return-loop,
#   kind=ast,
#   comment=Sole canonical completion-wake destination for an attested caller across oc_ring, oc_seat (dispatch_two_tx and _run_opencode_self_fork), and oc_optimizer.resume_seat: returns the caller's held seat when holds_seat == 1 and seat is non-empty, else raw session id.,
# ]
def waiter_address_for(caller_row: Mapping[str, Any]) -> str:
    """Canonical wake destination for an attested caller: held seat when seated, else raw session id."""
    if caller_row.get("holds_seat") == 1 and caller_row.get("seat"):
        return str(caller_row["seat"])
    return str(caller_row["id"])


def _owed_messages(
    tx: Any,
    session_id: str,
    *,
    after_seq: int,
    limit: int | None = None,
    exclude_to: str | None = None,
    exclude_id: int | None = None,
) -> list[Any]:
    """Single-source indexed query for non-warm `passing` or uncovered `passed` rows owed by `session_id`."""
    if limit is not None and limit <= 0:
        return []
    sql_passing = (
        'SELECT id, kind, "to", state, passed_seq FROM messages '
        "WHERE passed_to = ? AND state = 'passing' "
        "  AND (sender IS NULL OR sender != 'job:oc-base-warm') "
        "ORDER BY id ASC"
    )
    sql_passed = (
        'SELECT id, kind, "to", state, passed_seq FROM messages '
        "WHERE passed_to = ? AND state = 'passed' "
        "  AND (sender IS NULL OR sender != 'job:oc-base-warm') "
        "  AND passed_seq > ? "
    )
    passed_params: list[Any] = [session_id, after_seq]
    if exclude_to is not None:
        sql_passed += '  AND "to" != ? '
        passed_params.append(exclude_to)
    if exclude_id is not None:
        sql_passed += "  AND id != ? "
        passed_params.append(exclude_id)
    sql_passed += "ORDER BY passed_seq ASC"
    if limit is not None:
        passing_rows = tx.execute(f"{sql_passing} LIMIT ?", (session_id, limit)).fetchall()
        rem = limit - len(passing_rows)
        if rem <= 0:
            return list(passing_rows)
        passed_rows = tx.execute(f"{sql_passed} LIMIT ?", (*passed_params, rem)).fetchall()
        return [*passing_rows, *passed_rows]
    return [
        *tx.execute(sql_passing, (session_id,)).fetchall(),
        *tx.execute(sql_passed, tuple(passed_params)).fetchall(),
    ]


# @beacon[
#   id=engine.state.sessions@owes_work,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Single-source two-probe bounded owes_work predicate shared with Room.session_owes_work and Neon sessions.stop via _owed_messages(limit=1): probes the passing UNIQUE index and idx_messages_owes_work partial index excluding job:oc-base-warm while keeping null-sender carries. Excludes carried-away seat mail ("to" = seat) and relinquished seat_input on displaced_from_seat rows over idx_messages_owes_work.,
# ]
def owes_work(tx: Any, session_id: str) -> bool:
    """Return True iff `session_id` has a non-warm `passing` or uncovered `passed` message."""
    sess = tx.execute(
        "SELECT covered_seq, seat, seat_number, holds_seat, seat_input FROM sessions WHERE id = ?",
        (session_id,),
    ).fetchone()
    if sess is None:
        raise StateRefused("no_session_row", f"session {session_id!r} has no row")
    exclude_to: str | None = None
    exclude_id: int | None = None
    if displaced_from_seat(sess):
        exclude_to = str(sess["seat"])
        exclude_id = int(sess["seat_input"]) if sess["seat_input"] is not None else None
    return bool(
        _owed_messages(
            tx,
            session_id,
            after_seq=int(sess["covered_seq"]),
            limit=1,
            exclude_to=exclude_to,
            exclude_id=exclude_id,
        )
    )


def _expand_exclusions(
    exclusions: Sequence[str] | None,
    catalog: Mapping[str, Any] | None,
) -> tuple[frozenset[str] | None, dict[str, Any] | None]:
    if exclusions is None:
        return None, {"proved": False, "code": "not_recorded", "reason": "exclusions are not recorded"}
    if not isinstance(exclusions, (list, tuple)):
        return None, {"proved": False, "code": "not_proved", "reason": "exclusions must be a sequence"}
    if len(exclusions) == 0:
        return frozenset(), None
    if not isinstance(catalog, Mapping):
        return None, {"proved": False, "code": "not_proved", "reason": "model catalog is absent"}
    rules = catalog.get("rules")
    expanded: set[str] = set()
    for entry in exclusions:
        if not isinstance(entry, str) or not entry.strip():
            return None, {"proved": False, "code": "not_proved", "reason": f"invalid exclusion entry {entry!r}"}
        if entry.startswith("rule:"):
            rule_name = entry[len("rule:") :]
            if not isinstance(rules, Mapping) or rule_name not in rules:
                return None, {"proved": False, "code": "not_proved", "reason": f"unknown exclusion rule {entry!r}"}
            members = rules[rule_name]
            if not isinstance(members, (list, tuple, set, frozenset)) or not members:
                return None, {"proved": False, "code": "not_proved", "reason": f"empty or invalid rule {entry!r}"}
            for fam in members:
                if not isinstance(fam, str) or not fam.strip():
                    return None, {"proved": False, "code": "not_proved", "reason": f"invalid family in {entry!r}"}
                expanded.add(fam)
        else:
            expanded.add(entry)
    return frozenset(expanded), None


def _check_catalog_model(
    model_id: Any,
    expanded_exclusions: frozenset[str],
    catalog: Mapping[str, Any] | None,
) -> dict[str, Any]:
    if not isinstance(model_id, str) or not model_id.strip():
        return {"proved": False, "code": "not_proved", "reason": "model is absent"}
    if not isinstance(catalog, Mapping):
        return {"proved": False, "code": "not_proved", "reason": "model catalog is absent"}
    models = catalog.get("models")
    if not isinstance(models, Mapping) or model_id not in models:
        return {"proved": False, "code": "not_proved", "reason": f"model {model_id!r} not in catalog"}
    entry = models[model_id]
    if not isinstance(entry, Mapping):
        return {"proved": False, "code": "not_proved", "reason": f"malformed catalog entry for {model_id!r}"}
    family = entry.get("family")
    if not isinstance(family, str) or not family.strip():
        return {"proved": False, "code": "not_proved", "reason": f"model {model_id!r} lacks catalog family"}
    if family in expanded_exclusions:
        return {
            "proved": False,
            "code": "not_proved",
            "reason": f"model {model_id!r} family {family!r} is excluded",
        }
    return {"proved": True, "code": None, "reason": None}


# @beacon[
#   id=engine.state.sessions@x11_admit_request,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Core X11 request admission proof against program family exclusions (D-2): exact catalog models lookup for requested_model only (retaining requested_ladder signature for compatibility); fails closed not_proved on missing catalog, null/unknown requested_model, or excluded rule with zero ladder-only or substring fallback.,
# ]
def x11_admit_request(
    exclusions: Sequence[str] | None,
    *,
    requested_model: str | None,
    requested_ladder: str | None = None,
    catalog: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Pure core X11 admission check over exact catalog model entries (D-2); fails closed on any absence."""
    _ = requested_ladder
    expanded, err = _expand_exclusions(exclusions, catalog)
    if err is not None:
        return err
    assert expanded is not None
    if len(expanded) == 0:
        return {"proved": True, "code": None, "reason": None}
    if requested_model is not None:
        return _check_catalog_model(requested_model, expanded, catalog)
    return {
        "proved": False,
        "code": "not_proved",
        "reason": "requested_model is not recorded",
    }


def x11_prove_claim(
    exclusions: Sequence[str] | None,
    *,
    engine: str,
    model: str | None,
    requested_model: str | None,
    requested_ladder: str | None = None,
    catalog: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Pure core X11 claim proof per engine (D-2: Claude confirmed model; Neon requested_model == receipt; OpenCode requested_model)."""
    expanded, err = _expand_exclusions(exclusions, catalog)
    if err is not None:
        return err
    assert expanded is not None
    if len(expanded) == 0:
        return {"proved": True, "code": None, "reason": None}

    if engine == "claude":
        return _check_catalog_model(model, expanded, catalog)
    if engine == "antigravity":
        req_res = x11_admit_request(
            exclusions,
            requested_model=requested_model,
            requested_ladder=requested_ladder,
            catalog=catalog,
        )
        if not req_res["proved"]:
            return req_res
        if not isinstance(model, str) or not model.strip():
            return {"proved": False, "code": "not_proved", "reason": "Neon setup receipt model is not recorded"}
        if model != requested_model:
            return {
                "proved": False,
                "code": "not_proved",
                "reason": f"Neon setup receipt {model!r} does not match requested_model {requested_model!r}",
            }
        return {"proved": True, "code": None, "reason": None}
    if engine == "opencode":
        return x11_admit_request(
            exclusions,
            requested_model=requested_model,
            requested_ladder=requested_ladder,
            catalog=catalog,
        )
    return {"proved": False, "code": "not_proved", "reason": f"unknown engine {engine!r}"}


def x11_prove_protected_seating(
    tx: Any,
    *,
    session_id: str,
    exclusions: Sequence[str] | None,
    proof_facts: Mapping[str, Any] | None,
    catalog: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Per-engine CAS proof at protected program seating (Design §10.2 step 4, D-2); raises StateRefused on failure."""
    expanded, err = _expand_exclusions(exclusions, catalog)
    if err is not None:
        raise StateRefused(err["code"], err["reason"])
    assert expanded is not None
    if len(expanded) == 0:
        return {"proved": True, "code": None, "reason": None}

    row = tx.execute(
        """SELECT engine, generation, model, requested_model
           FROM sessions WHERE id = ?""",
        (session_id,),
    ).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session_id!r} has no row")
    if not isinstance(proof_facts, Mapping):
        raise StateRefused("not_proved", "protected seating proof_facts are absent")

    engine = row["engine"]
    if engine == "claude":
        pf_gen = proof_facts.get("generation")
        pf_model = proof_facts.get("model")
        if proof_facts.get("route_supported") is not True:
            raise StateRefused("not_proved", "Claude protected seating requires route_supported=True")
        if pf_gen is None or isinstance(pf_gen, bool) or row["generation"] != pf_gen:
            raise StateRefused("not_proved", "Claude generation moved since step 3 confirmation")
        if not isinstance(pf_model, str) or row["model"] != pf_model:
            raise StateRefused("not_proved", "Claude confirmed model changed or is null since step 3")
        res = _check_catalog_model(pf_model, expanded, catalog)
        if not res["proved"]:
            raise StateRefused(res["code"], res["reason"])
        return res

    if engine == "antigravity":
        pf_gen = proof_facts.get("generation")
        pf_model = proof_facts.get("model")
        if pf_gen is None or isinstance(pf_gen, bool) or row["generation"] != pf_gen:
            raise StateRefused("not_proved", "Neon generation moved since step 3 confirmation")
        if not isinstance(pf_model, str) or row["model"] != pf_model:
            raise StateRefused("not_proved", "Neon setup receipt model changed or is null since step 3")
        if row["requested_model"] is None:
            raise StateRefused("not_proved", "Neon requested_model is not recorded")
        if row["requested_model"] != pf_model:
            raise StateRefused("not_proved", "Neon requested_model does not equal confirmed setup receipt")
        res = _check_catalog_model(pf_model, expanded, catalog)
        if not res["proved"]:
            raise StateRefused(res["code"], res["reason"])
        return res

    if engine == "opencode":
        pf_req_model = proof_facts.get("requested_model")
        if not isinstance(pf_req_model, str) or row["requested_model"] != pf_req_model:
            raise StateRefused("not_proved", "OpenCode requested_model missing or changed since step 3")
        res = _check_catalog_model(pf_req_model, expanded, catalog)
        if not res["proved"]:
            raise StateRefused(res["code"], res["reason"])
        return res

    raise StateRefused("not_proved", f"unknown engine {engine!r}")


# @beacon[
#   id=engine.state.sessions@pre_effect_start,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=OpenCode pre-effect transaction before native load or fork: verifies X1/X12 tx.modules, requires executable F1 X1 on manager_fork and F8 X1 when start_args.halt_recovery is true, and runs bound X12 pre_effect before X1 hooks.,
# ]
def pre_effect_start(
    tx: Any,
    *,
    start_key: str,
    engine: str,
    native_source: str,
    start_args: Mapping[str, Any] | None = None,
    preflight: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Commit pre-effect X12 fence (and X1 pre_effect hooks) before OpenCode load/fork."""
    if engine != "opencode":
        raise StateRefused("invalid_argument", f"pre_effect_start is OpenCode-only, got engine={engine!r}")
    if not isinstance(start_key, str) or not start_key.strip():
        raise StateRefused("invalid_argument", "start_key must be a non-empty string")
    if not isinstance(native_source, str) or not native_source.strip():
        raise StateRefused("invalid_argument", "native_source must be a non-empty string")

    args_map = dict(start_args) if isinstance(start_args, Mapping) else {}
    role = args_map.get("role")
    reqs: list[tuple[str, str]] = []
    if role == "manager_fork":
        reqs.append(("F1", "X1"))
    if args_map.get("halt_recovery"):
        reqs.append(("F8", "X1"))
    exts = _load_extensions_requiring_all(reqs)
    check_tx_modules(tx, exts, ("X1", "X12"))

    ts = time.time() if now is None else float(now)

    for _piece, hook in exts.hooks_for("X12"):
        hook(
            tx,
            phase="pre_effect",
            session=None,
            program=args_map.get("program"),
            source=native_source,
            start_key=start_key,
            engine=engine,
            outcome=None,
            now=ts,
        )

    for phase in ("gate", "record"):
        for _piece, hook in exts.hooks_for("X1"):
            hook(
                tx,
                phase=phase,
                mode="pre_effect",
                engine=engine,
                role=role,
                session=None,
                generation=None,
                model=None,
                requested_model=args_map.get("requested_model"),
                requested_ladder=args_map.get("requested_ladder"),
                requested_rung=args_map.get("requested_rung"),
                parent=args_map.get("parent"),
                program=args_map.get("program"),
                seat=args_map.get("seat"),
                caller=args_map.get("caller"),
                start_args=start_args,
                native_source=native_source,
                preflight=preflight,
                start_key=start_key,
                now=ts,
            )

    return {"start_key": start_key, "engine": engine, "native_source": native_source}


_DAILY_COUNTED_SESSIONS_SQL: str = (
    "SELECT id, engine, pid, pid_start, boot_id, live_state "
    "FROM sessions INDEXED BY idx_sessions_daily_counted "
    "WHERE started_by_job = 'job:oc-engine-daily' "
    f"AND (({RUNNING_PREDICATE}) "
    "OR (engine IN ('claude', 'antigravity') "
    "AND (drained_generation IS NULL OR generation IS NULL OR drained_generation < generation))) "
    "ORDER BY id"
)


# @beacon[
#   id=engine.state.sessions@start,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Core birth writer preserves identity, cwd/effort, X11, caps and X1/X12 admission (requiring F1 X1 on Claude/manager_fork and F8 X1 whenever start_args.halt_recovery is true). Listed jobs retain their existing attestation routes. Daily concurrency diagnostics distinguish a running row from a stopped row's native-process evidence. Birth requires explicit_closed NULL and never authors administrative closure; successful birth records running/activity and failed OpenCode admission records stopped with no X6.,
# ]
def start(
    tx: Any,
    *,
    core_row: Mapping[str, Any],
    caller_check: Mapping[str, Any] | None = None,
    require_seat: str | None = None,
    preflight: Mapping[str, Any] | None = None,
    start_args: Mapping[str, Any] | None = None,
    native_source: str | None = None,
    start_key: str | None = None,
    post_create_refusal_mode: bool = False,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    attested_job_start: bool = False,
    attested_peer: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Insert a new core `sessions` row inside `tx`, requiring a NULL explicit close fact.

    Daily admission reports running or stopped state separately from native-process evidence.

    Accepted limit (Dan [ap:JN7YK8], 2026-12-14 16:07:02 EST): on OpenCode and Neon,
    requested_model (plus Neon's immutable setup receipt) is our recorded primary-session
    fact; external midway model switches outside our acts and models called by a session's
    own tools or sub-agents are accepted limits, never held here.
    """
    if not isinstance(core_row, Mapping):
        raise StateRefused("invalid_argument", "core_row must be a mapping")
    unknown_keys = sorted(set(core_row.keys()) - _CORE_SESSION_COLUMNS)
    if unknown_keys:
        raise StateRefused("invalid_argument", f"non-core or unknown columns in core_row: {unknown_keys}")
    if core_row.get("started_by_job") is not None:
        raise StateRefused(
            "invalid_argument",
            "started_by_job may not be supplied in core_row; use attested_job_start or attested_peer",
        )

    sid = core_row.get("id")
    if not isinstance(sid, str) or not sid.strip():
        raise StateRefused("invalid_argument", "core_row.id must be a non-empty string")
    engine = core_row.get("engine")
    if engine not in _VALID_ENGINES:
        raise StateRefused("invalid_argument", f"invalid engine: {engine!r}")
    role = core_row.get("role")
    if not isinstance(role, str) or not role.strip():
        raise StateRefused("invalid_argument", "core_row.role must be a non-empty string")

    close_on_done = core_row.get("close_on_done")
    if isinstance(close_on_done, bool) or close_on_done not in (0, 1):
        raise StateRefused("invalid_argument", f"close_on_done must be explicitly 0 or 1, got {close_on_done!r}")

    program = core_row.get("program")
    program_kind = core_row.get("program_kind")
    if program is not None:
        _validate_ap_id(program, field="program")
        if program_kind != "program":
            raise StateRefused("invalid_argument", "program_kind must be 'program' when program is non-null")
        if core_row.get("excluded_families") is not None:
            raise StateRefused("invalid_argument", "sessions.excluded_families must be None when program is non-null")
    else:
        if program_kind != "freestanding":
            raise StateRefused("invalid_argument", "program_kind must be 'freestanding' when program is None")

    # Core birth invariants on columns owned by later acts.
    if core_row.get("model") is not None:
        raise StateRefused("invalid_argument", "sessions.model must be None at start")
    if core_row.get("holds_seat", 0) != 0 or isinstance(core_row.get("holds_seat", 0), bool):
        raise StateRefused("invalid_argument", "sessions.holds_seat must be 0 at start")
    if core_row.get("covered_seq", 0) != 0 or isinstance(core_row.get("covered_seq", 0), bool):
        raise StateRefused("invalid_argument", "sessions.covered_seq must be 0 at start")
    for must_be_none in (
        "seat_number",
        "seat_input",
        "spool",
        "read_offset",
        "stop_kind",
        "stopped_at",
        "stop_note",
        "context_tokens",
        "context_window",
        "context_at",
        "live_state",
        "last_activity_at",
        "stop_act_generation",
        "explicit_closed",
        "engine_session_id",
        "transcript_path",
        "run_scope",
        "drained_generation",
    ):
        if core_row.get(must_be_none) is not None:
            raise StateRefused("invalid_argument", f"sessions.{must_be_none} must be None at start")

    generation = core_row.get("generation")
    boot_id = core_row.get("boot_id")
    binding_sha256 = core_row.get("binding_sha256")
    run_dir = core_row.get("run_dir")
    cwd = core_row.get("cwd")
    effort = core_row.get("effort")
    if core_row.get("pid") is not None or core_row.get("pid_start") is not None:
        raise StateRefused("invalid_argument", "pid and pid_start must be None at start")
    if engine in ("claude", "antigravity"):
        if isinstance(generation, bool) or generation != 1:
            raise StateRefused("invalid_argument", f"{engine} start requires generation == 1, got {generation!r}")
        for req_name, req_val in (("boot_id", boot_id), ("binding_sha256", binding_sha256), ("run_dir", run_dir)):
            if not isinstance(req_val, str) or not req_val.strip():
                raise StateRefused("invalid_argument", f"{engine} start requires non-empty {req_name}")
        if not isinstance(cwd, str) or not cwd.strip() or cwd != cwd.strip() or not os.path.isabs(cwd):
            raise StateRefused("invalid_argument", f"{engine} start requires non-empty absolute cwd, got {cwd!r}")
        import model_catalog

        efforts = model_catalog.canonical_efforts()
        if not isinstance(effort, str) or effort not in efforts:
            raise StateRefused(
                "invalid_argument",
                f"{engine} start requires canonical effort in {efforts}, got {effort!r}",
            )
    else:
        if any(v is not None for v in (generation, boot_id, binding_sha256, run_dir, cwd)):
            raise StateRefused(
                "invalid_argument",
                "OpenCode start requires generation, boot_id, binding_sha256, run_dir, and cwd to be None",
            )
        if effort is not None:
            import model_catalog

            efforts = model_catalog.canonical_efforts()
            if not isinstance(effort, str) or effort not in efforts:
                raise StateRefused(
                    "invalid_argument",
                    f"opencode start requires effort to be None or canonical effort in {efforts}, got {effort!r}",
                )

    seat_val = core_row.get("seat")
    if seat_val is not None:
        _validate_seat_syntax(seat_val)
    socket_val = core_row.get("socket")
    if socket_val is not None:
        _validate_ap_id(socket_val, field="socket")

    if program is not None:
        prog_row = tx.execute(
            "SELECT lifecycle, excluded_families FROM programs WHERE id = ?",
            (program,),
        ).fetchone()
        if prog_row is None:
            raise StateRefused("no_program", f"program {program} has no row")
        if prog_row["lifecycle"] != "open":
            raise StateRefused("program_not_open", f"program {program} lifecycle is {prog_row['lifecycle']!r}, not 'open'")
        if prog_row["excluded_families"] is None:
            raise StateRefused("not_recorded", f"exclusions for program {program} are not recorded")
        effective_exclusions = _parse_stored_exclusions(prog_row["excluded_families"])
        stored_exclusions_json: str | None = None
    else:
        raw_ex = core_row.get("excluded_families")
        if raw_ex is None:
            effective_exclusions = None
            stored_exclusions_json = None
        elif isinstance(raw_ex, list):
            if not all(isinstance(x, str) and x.strip() and x == x.strip() for x in raw_ex):
                raise StateRefused("invalid_argument", "excluded_families list entries must be non-empty strings")
            effective_exclusions = list(raw_ex)
            stored_exclusions_json = json.dumps(effective_exclusions)
        elif isinstance(raw_ex, str):
            effective_exclusions = _parse_stored_exclusions(raw_ex)
            stored_exclusions_json = json.dumps(effective_exclusions)
        else:
            raise StateRefused("invalid_argument", f"invalid excluded_families: {raw_ex!r}")

    if require_seat is not None:
        if caller_check is None:
            raise StateRefused("invalid_argument", "require_seat requires caller_check")
        if not isinstance(require_seat, str) or not require_seat.strip() or require_seat != require_seat.strip():
            raise StateRefused("invalid_argument", f"invalid require_seat: {require_seat!r}")

    caller_row: dict[str, Any] | None = None
    if caller_check is not None:
        if not isinstance(caller_check, Mapping):
            raise StateRefused("invalid_argument", "caller_check must be a mapping")
        caller_row = check_caller(tx, caller_check.get("caller"), caller_check.get("env"))
        if require_seat is not None and not holds(tx, caller_row["id"], require_seat):
            raise StateRefused(
                "not_holder",
                f"caller {caller_row['id']!r} does not hold {require_seat!r}",
            )
        if role == "manager_fork" and caller_row["role"] not in ("manager", "manager_sub"):
            raise StateRefused(
                "not_a_forking_role",
                f"manager_fork requires caller role 'manager' or 'manager_sub', got {caller_row['role']!r}",
            )
        if role == "conductor_fork" and caller_row["role"] != "conductor":
            raise StateRefused(
                "not_a_forking_role",
                f"conductor_fork requires caller role 'conductor', got {caller_row['role']!r}",
            )

    started_by_job: str | None = None
    if attested_peer is not None:
        if attested_job_start or caller_check is not None:
            raise StateRefused(
                "invalid_argument",
                "attested_peer is mutually exclusive with attested_job_start and caller_check",
            )
        if (
            not isinstance(attested_peer, str)
            or not attested_peer.startswith("job:")
            or len(attested_peer) <= 4
            or attested_peer != attested_peer.strip()
        ):
            raise StateRefused(
                "invalid_argument",
                f"unsupported attested_peer for start: {attested_peer!r}",
            )
        bare_unit = attested_peer[len("job:") :]
        try:
            actors = identity.load_non_session_actors()
        except IdentityRefused as err:
            raise StateRefused(err.code, err.message) from None
        actor_row = actors.get(f"{bare_unit}.service")
        if actor_row is None or actor_row["kind"] != "job":
            raise StateRefused(
                "no_authority",
                f"attested_peer {attested_peer!r} is not a listed job actor",
            )
        if not (
            "scheduled_start" in actor_row["acts"] or "standing_recover" in actor_row["acts"]
            or "seat_cutoff_replace" in actor_row["acts"]
        ):
            raise StateRefused(
                "act_not_listed",
                f"{attested_peer} does not list 'scheduled_start', 'standing_recover' or 'seat_cutoff_replace'",
            )
        if core_row.get("parent") is not None:
            raise StateRefused("invalid_argument", "listed-job start requires parent to be None")
        started_by_job = attested_peer
    elif attested_job_start:
        try:
            unit_kind, bare_unit = identity.attested_unit(environ=env)
            actors = identity.load_non_session_actors()
        except IdentityRefused as err:
            raise StateRefused(err.code, err.message) from None
        if unit_kind != "job":
            raise StateRefused("no_authority", f"attested_job_start requires a job unit, got {unit_kind}:{bare_unit}")
        actor_row = actors.get(f"{bare_unit}.service")
        if actor_row is None or not (
            "scheduled_start" in actor_row["acts"] or "standing_recover" in actor_row["acts"]
            or "seat_cutoff_replace" in actor_row["acts"]
        ):
            raise StateRefused(
                "act_not_listed",
                f"job:{bare_unit} does not list 'scheduled_start', 'standing_recover' or 'seat_cutoff_replace'",
            )
        if core_row.get("parent") is not None:
            raise StateRefused("invalid_argument", "listed-job start requires parent to be None")
        started_by_job = f"job:{bare_unit}"

    # Rule 7: F1 X1 for Claude/manager_fork; F8 X1 whenever start_args.halt_recovery is requested.
    start_reqs: list[tuple[str, str]] = []
    if engine == "claude" or role == "manager_fork":
        start_reqs.append(("F1", "X1"))
    if isinstance(start_args, Mapping) and start_args.get("halt_recovery"):
        start_reqs.append(("F8", "X1"))
    exts = _load_extensions_requiring_all(start_reqs)
    check_tx_modules(tx, exts, ("X1", "X12"))

    label = core_row.get("label")
    if label is not None:
        if not isinstance(label, str) or not label.strip():
            raise StateRefused("invalid_argument", "label must be a non-empty string when given")
        if (
            tx.execute(
                f"SELECT 1 FROM sessions WHERE label = ? AND {RUNNING_PREDICATE} LIMIT 1",
                (label,),
            ).fetchone()
            is not None
        ):
            raise StateRefused("label_in_use", f"open session label {label!r} is already in use")

    ts = time.time() if now is None else float(now)
    started_at = ts if core_row.get("started_at") is None else float(core_row["started_at"])
    req_model = core_row.get("requested_model")
    req_ladder = core_row.get("requested_ladder")
    req_rung = core_row.get("requested_rung")
    parent_val = core_row.get("parent")
    prompt_source = core_row.get("prompt_source")
    caller_id = caller_row["id"] if caller_row is not None else started_by_job

    def _run_gates() -> None:
        if effective_exclusions is not None and len(effective_exclusions) > 0:
            admit = x11_admit_request(
                effective_exclusions,
                requested_model=req_model,
                requested_ladder=req_ladder,
                catalog=catalog,
            )
            if not admit["proved"]:
                raise StateRefused(admit["code"], admit["reason"])

        if started_by_job == "job:oc-engine-daily":
            daily_rows = tx.execute(_DAILY_COUNTED_SESSIONS_SQL).fetchall()
            current_boot_loaded = False
            current_boot: str | None = None
            for drow in daily_rows:
                if drow["id"] == sid:
                    continue
                if drow["live_state"] == "running":
                    raise StateRefused(
                        "daily_session_counted",
                        f"daily session {drow['id']} is running",
                    )
                if drow["engine"] in ("claude", "antigravity"):
                    if drow["pid"] is None or drow["pid_start"] is None:
                        row_boot = drow["boot_id"]
                        if isinstance(row_boot, str) and row_boot.strip():
                            if not current_boot_loaded:
                                current_boot = process._read_boot_id(process.BOOT_ID_PATH)
                                current_boot_loaded = True
                            if current_boot is not None and row_boot.strip() != current_boot:
                                continue
                    proc_state = process.read_process(
                        drow["pid"], drow["pid_start"], drow["boot_id"]
                    )
                    if proc_state != "gone":
                        raise StateRefused(
                            "daily_session_counted",
                            f"daily session {drow['id']} is stopped but {proc_state}",
                        )

        if native_source is not None and engine in ("claude", "antigravity"):
            for _piece, hook in exts.hooks_for("X12"):
                hook(
                    tx,
                    phase="start",
                    session=sid,
                    generation=generation,
                    program=program,
                    source=native_source,
                    start_key=start_key,
                    engine=engine,
                    outcome=None,
                    now=ts,
                )

        for _piece, hook in exts.hooks_for("X1"):
            hook(
                tx,
                phase="gate",
                mode="start",
                engine=engine,
                role=role,
                session=sid,
                generation=generation,
                model=None,
                requested_model=req_model,
                requested_ladder=req_ladder,
                requested_rung=req_rung,
                parent=parent_val,
                program=program,
                seat=seat_val,
                caller=caller_id,
                start_args=start_args,
                native_source=native_source,
                preflight=preflight,
                start_key=start_key,
                now=ts,
            )

    def _insert_row(*, close_at: float | None, close_by: str | None) -> None:
        try:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, program, socket, parent, role,
                    model, requested_model, requested_ladder, requested_rung,
                    generation, pid, pid_start, boot_id, binding_sha256,
                    spool, read_offset, seat, seat_number, holds_seat, seat_input,
                    covered_seq, stop_kind, stopped_at, stop_note,
                    context_tokens, context_window, context_at,
                    started_at, started_by_job, live_state, last_activity_at,
                    engine_session_id, program_kind, transcript_path, run_dir, cwd, effort, run_scope,
                    drained_generation, close_on_done, label, excluded_families, prompt_source
                ) VALUES (
                    ?, ?, ?, ?, ?, ?,
                    NULL, ?, ?, ?,
                    ?, NULL, NULL, ?, ?,
                    NULL, NULL, ?, NULL, 0, NULL,
                    0, NULL, NULL, NULL,
                    NULL, NULL, NULL,
                    ?, ?, ?, ?,
                    NULL, ?, NULL, ?, ?, ?, NULL,
                    NULL, ?, ?, ?, ?
                )""",
                (
                    sid,
                    engine,
                    program,
                    socket_val,
                    parent_val,
                    role,
                    req_model,
                    req_ladder,
                    req_rung,
                    generation,
                    boot_id,
                    binding_sha256,
                    seat_val,
                    started_at,
                    started_by_job,
                    "stopped" if close_at is not None else "running",
                    ts,
                    program_kind,
                    run_dir,
                    cwd,
                    effort,
                    close_on_done,
                    label,
                    stored_exclusions_json,
                    prompt_source,
                ),
            )
        except sqlite3.IntegrityError as err:
            msg = str(err)
            if "label" in msg:
                raise StateRefused("label_in_use", f"open session label {label!r} is already in use") from None
            raise

    if post_create_refusal_mode:
        try:
            _run_gates()
        except StateRefused as exc:
            closer = (
                caller_row["id"]
                if caller_row is not None
                else started_by_job
                if started_by_job is not None
                else parent_val or "engine"
            )
            _insert_row(close_at=ts, close_by=closer)
            if native_source is not None:
                for _piece, hook in exts.hooks_for("X12"):
                    hook(
                        tx,
                        phase="outcome",
                        session=sid,
                        program=program,
                        source=native_source,
                        start_key=start_key,
                        engine=engine,
                        outcome=f"refused:{exc.code}",
                        now=ts,
                    )
            return {
                "session": sid,
                "generation": generation,
                "refused": True,
                "code": exc.code,
                "message": exc.message,
                "live_state": "stopped",
            }
    else:
        _run_gates()

    _insert_row(close_at=None, close_by=None)

    for _piece, hook in exts.hooks_for("X1"):
        hook(
            tx,
            phase="record",
            mode="start",
            engine=engine,
            role=role,
            session=sid,
            generation=generation,
            model=None,
            requested_model=req_model,
            requested_ladder=req_ladder,
            requested_rung=req_rung,
            parent=parent_val,
            program=program,
            seat=seat_val,
            caller=caller_id,
            start_args=start_args,
            native_source=native_source,
            preflight=preflight,
            start_key=start_key,
            now=ts,
        )

    if native_source is not None and engine == "opencode":
        for _piece, hook in exts.hooks_for("X12"):
            hook(
                tx,
                phase="outcome",
                session=sid,
                program=program,
                source=native_source,
                start_key=start_key,
                engine=engine,
                outcome="created",
                now=ts,
            )

    return {"session": sid, "generation": generation, "refused": False}


# @beacon[
#   id=engine-state-sessions@record_requested_effort,
#   slice_labels=opc-claude-host-sessions,opc-engine,
#   kind=ast,
#   comment=Records canonical requested Claude effort after a successful native reply through Store.write('state'); Room.purge owns deletion and coverage refusals while the exact Claude generation CAS raises requested_effort_conflict on mismatch. Stopped non-purged generations remain eligible.,
# ]
def record_requested_effort(store: Any, session_id: str, generation: int, effort: str) -> None:
    """Record an accepted effort for the exact non-purged generation, including a stopped one."""
    import model_catalog
    from ..room import Room

    efforts = model_catalog.canonical_efforts()
    if not isinstance(effort, str) or effort not in efforts:
        raise StateRefused("invalid_argument", f"Claude effort must be in {efforts}, got {effort!r}")
    with store.write("state") as tx:
        purge_ans = Room.over(tx.store).purge(session_id, tx=tx)
        if not purge_ans["ok"] and purge_ans["code"] != "not_found":
            raise StateRefused(purge_ans["code"], purge_ans["message"])
        if purge_ans["ok"] and purge_ans["data"]["state"] == "purged":
            raise StateRefused("session_deleted", f"session {session_id!r} is deleted")
        cur = tx.execute(
            """UPDATE sessions SET effort = ?
               WHERE id = ? AND generation = ? AND engine = 'claude'""",
            (effort, session_id, generation),
        )
        if cur.rowcount == 0:
            raise StateRefused(
                "requested_effort_conflict",
                f"requested effort not recorded: session {session_id!r} generation {generation!r} "
                "is no longer the matching Claude generation",
            )


# @beacon[
#   id=engine.state.sessions@begin_opencode_model_switch,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=OpenCode model switch Tx1 preserves engine and X11 admission and clears requested facts before HTTP. Read deletion through Room.purge, including its coverage refusal; a stopped session remains eligible. No switch witness or journal is added.,
# ]
def begin_opencode_model_switch(
    tx: Any,
    *,
    session: str,
    requested_model: str | None,
    requested_ladder: str | None = None,
    requested_rung: str | None = None,
    catalog: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Tx1 of OpenCode model switch: validate X11 and clear `requested_*` and `effort` to NULL before HTTP.

    Accepted limits (Design §3.1 & §6.5; Dan [ap:H72OHQ] simplicity ruling): no switch
    witness, lock file, clock, or crash-repair journal; concurrent own-act switches both
    passed X11, and an interrupted/lost-reply switch or external switch outside our acts
    is an accepted limit.
    """
    row = tx.execute("SELECT * FROM sessions WHERE id = ?", (session,)).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session!r} has no row")
    if row["engine"] != "opencode":
        raise StateRefused("invalid_argument", f"model switch is OpenCode-only, got engine={row['engine']!r}")
    from ..room import Room

    purge_ans = Room.over(tx.store).purge(session, tx=tx)
    if not purge_ans["ok"] and purge_ans["code"] != "not_found":
        raise StateRefused(purge_ans["code"], purge_ans["message"])
    if purge_ans["ok"] and purge_ans["data"]["state"] == "purged":
        raise StateRefused("session_deleted", f"session {session!r} is deleted")

    exclusions = _read_effective_exclusions_for_session(tx, row)
    if exclusions is not None and len(exclusions) > 0:
        admit = x11_admit_request(
            exclusions,
            requested_model=requested_model,
            requested_ladder=requested_ladder,
            catalog=catalog,
        )
        if not admit["proved"]:
            raise StateRefused(admit["code"], admit["reason"])

    cur = tx.execute(
        f"""UPDATE sessions
           SET requested_model = NULL, requested_ladder = NULL, requested_rung = NULL, effort = NULL
           WHERE id = ? AND engine = 'opencode'""",
        (session,),
    )
    return {"cleared": cur.rowcount == 1}


# @beacon[
#   id=engine.state.sessions@complete_opencode_model_switch,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=OpenCode model switch Tx2: when succeeded is true, validate optional canonical effort and update requested_* and effort for the exact OpenCode row. The predicate checks id and engine only, so stopped rows remain eligible. A false succeeded value returns updated=False without writing.,
# ]
def complete_opencode_model_switch(
    tx: Any,
    *,
    session: str,
    succeeded: bool,
    requested_model: str | None = None,
    requested_ladder: str | None = None,
    requested_rung: str | None = None,
    effort: str | None = None,
) -> dict[str, Any]:
    """Tx2: record `requested_*` and canonical `effort` when succeeded is true; otherwise write nothing."""
    if not succeeded:
        return {"updated": False}
    if effort is not None:
        import model_catalog

        efforts = model_catalog.canonical_efforts()
        if not isinstance(effort, str) or effort not in efforts:
            raise StateRefused(
                "invalid_argument",
                f"opencode model switch requires effort to be None or canonical effort in {efforts}, got {effort!r}",
            )
    cur = tx.execute(
        f"""UPDATE sessions
           SET requested_model = ?, requested_ladder = ?, requested_rung = ?, effort = ?
           WHERE id = ? AND engine = 'opencode'""",
        (requested_model, requested_ladder, requested_rung, effort, session),
    )
    return {"updated": cur.rowcount == 1}


def _stop_source_commit() -> str | None:
    """Read this loaded source identity, with no diagnostic caller override."""
    import published_source
    try:
        source = published_source.identity_from_file(__file__)
    except published_source.SourceError:
        return None
    return source["commit"] if source is not None else None


# @beacon[
#   id=engine.state.sessions@_record_stop,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,opc-data-map,
#   kind=ast,
#   comment=Insert immutable stop provenance inside the existing admitted transaction, preserving the independent explicit_closed NULL-to-1 owner and first activity touch. Exact self-close is after_turn; Neon arms its conservative message-ID set atomically. No coverage or native liveness is inferred.,
# ]
def _record_stop(
    tx: Any, session: str, now: float, *, actor: str, entry_point: str,
    row: Any = None, explicit_close: bool = False, door: str | None = None,
    intent_kind: str = "core_act", engine: str | None = None,
    generation: int | None = None, target_witness: Mapping[str, Any] | None = None,
    requester: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Own stop admission and the independent administrative marker, never coverage."""
    if intent_kind == "core_act":
        row = row if row is not None else tx.execute("SELECT * FROM sessions WHERE id = ?", (session,)).fetchone()
        engine = row["engine"]
        generation = row["generation"]
        if engine != "opencode":
            merged = {
                key: row[key] for key in ("pid", "pid_start", "boot_id", "run_scope", "spool")
            }
            if target_witness is not None:
                for key in ("pid", "pid_start", "boot_id", "run_scope", "spool"):
                    if merged[key] is None and target_witness.get(key) is not None:
                        merged[key] = target_witness[key]
            target_witness = merged
    generation = None if engine == "opencode" else generation
    changed = False
    if explicit_close:
        changed = tx.execute(
            "UPDATE sessions SET explicit_closed = 1 WHERE id = ? AND explicit_closed IS NULL",
            (session,),
        ).rowcount == 1
        if changed:
            touch_activity(tx, session, now)
    finish_mode = "after_turn" if intent_kind == "core_act" and actor == session else "immediate"
    stop_id = str(uuid.uuid4())
    tx.execute(
        """INSERT INTO session_stop_receipts
           (stop_id, session_id, engine, generation, target_witness_json, intent_kind,
            actor, entry_point, door, recorded_at, source_commit, requester_json, finish_mode)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            stop_id, session, engine, generation,
            json.dumps(dict(target_witness), sort_keys=True) if target_witness is not None else None,
            intent_kind, actor, entry_point, door, now, _stop_source_commit(),
            json.dumps(dict(requester), sort_keys=True) if requester is not None else None, finish_mode,
        ),
    )
    if finish_mode == "after_turn" and engine == "antigravity":
        candidates = tx.execute(
            """SELECT DISTINCT native_id FROM messages
               WHERE passed_to = ? AND generation IS ?
                 AND state IN ('passing', 'passed', 'not known')
                 AND native_id IS NOT NULL AND replied_at IS NULL ORDER BY native_id""",
            (session, generation),
        ).fetchall()
        ids = [item["native_id"] for item in candidates]
        record_stop_actuation(
            tx, stop_id, boundary={
                "kind": "neon", "state": "armed" if ids else "unproved",
                "generation": generation, "native_ids": ids,
            }, now=now,
        )
    from ..room import Room
    receipt = Room.over(tx.store).stop_receipt(stop_id, tx=tx)["data"]
    return {
        "stop_id": stop_id, "finish_mode": finish_mode, "stop_receipt": receipt,
        "explicit_closed": 1 if changed else (row["explicit_closed"] if row is not None else None),
        "explicit_close_recorded": changed,
    }


# @beacon[
#   id=engine.state.sessions@record_stop_actuation,
#   slice_labels=opc-session-lifecycle,opc-data-map,opc-neon-host,opc-claude-host-sessions,
#   kind=ast,
#   comment=Sole receipt evidence SQL writer: keep an immutable arm, collect exact raw native ends before semantic suppression, return ready only on positive completion, and append actual attempts/results. It neither decides a stop nor changes admission, coverage or administrative closure.,
# ]
def record_stop_actuation(
    tx: Any, stop_id: str, *, boundary: Mapping[str, Any] | None = None,
    neon_replies: Sequence[tuple[str, float | None, str | None]] = (),
    native_turn_end: Mapping[str, Any] | None = None,
    event: Mapping[str, Any] | None = None, result: Any = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Record observations and return a ready descriptor only on collecting-to-ended."""
    row = tx.execute("SELECT * FROM session_stop_receipts WHERE stop_id = ?", (stop_id,)).fetchone()
    if row is None:
        raise StateRefused("not_found", f"stop receipt {stop_id!r} has no row")
    ts = time.time() if now is None else float(now)
    arm = json.loads(row["boundary_json"]) if row["boundary_json"] is not None else None
    completion = json.loads(row["completion_json"]) if row["completion_json"] is not None else None
    before = completion.get("state") if completion is not None else None
    acts = json.loads(row["actuation_json"]) if row["actuation_json"] is not None else []
    final = json.loads(row["result_json"]) if row["result_json"] is not None else None
    if boundary is not None and arm is None:
        arm = dict(boundary)
        if arm.get("state") == "armed":
            completion = {"state": "collecting", "replies": {}}
    if arm is not None and arm.get("state") == "armed" and before != "ended":
        if arm["kind"] == "neon":
            wanted = set(arm["native_ids"])
            replies = completion["replies"]
            for native_id, at, error in neon_replies:
                if native_id in wanted:
                    replies[native_id] = {"at": at, "error": error}
            if wanted and wanted.issubset(replies):
                completion["state"] = "ended"
        elif arm["kind"] == "claude" and native_turn_end is not None:
            frame = dict(native_turn_end)
            if (
                frame["generation"] == row["generation"]
                and frame["spool"] == arm["spool"]
                and frame["start_offset"] >= arm["byte_offset"]
            ):
                completion = {"state": "ended", "frame": frame}
    if event is not None:
        observed = dict(event)
        observed.setdefault("at", ts)
        observed["actuator"] = {
            "pid": os.getpid(), "witness": process.capture_witness(os.getpid()),
            "source_commit": _stop_source_commit(),
        }
        acts.append(observed)
    if result is not None:
        final = result
        acts.append({
            "kind": "result", "state": "observed", "at": ts, "result": result,
            "actuator": {
                "pid": os.getpid(), "witness": process.capture_witness(os.getpid()),
                "source_commit": _stop_source_commit(),
            },
        })
    tx.execute(
        """UPDATE session_stop_receipts
           SET boundary_json = ?, completion_json = ?, actuation_json = ?, result_json = ?
           WHERE stop_id = ?""",
        (
            json.dumps(arm, sort_keys=True) if arm is not None else None,
            json.dumps(completion, sort_keys=True) if completion is not None else None,
            json.dumps(acts, sort_keys=True) if acts else None,
            json.dumps(final, sort_keys=True) if final is not None else None,
            stop_id,
        ),
    )
    from ..room import Room
    receipt = Room.over(tx.store).stop_receipt(stop_id, tx=tx)["data"]
    return {
        "ready": before != "ended" and completion is not None and completion["state"] == "ended",
        "stop_receipt": receipt,
    }


# @beacon[
#   id=engine.state.sessions@_record_native_stop,
#   slice_labels=opc-session-lifecycle,opc-data-map,
#   kind=ast,
#   comment=Private evidence-only native constructor captures this responsible process and source, never accepts an actor or grants permission, and inserts through the same Core receipt owner. Managed birth is not required and no lifecycle or coverage field is changed.,
# ]
def _record_native_stop(
    store: Any, *, session: str, engine: str, generation: int | None,
    entry_point: str, target_witness: Mapping[str, Any] | None = None,
    requester: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evidence-only native-owner entry: capture this process, never accept an actor."""
    own = process.capture_witness(os.getpid())
    actor = (
        f"process:{own['boot_id']}:{own['pid_start']}:{own['pid']}"
        if own is not None else f"process:{os.getpid()}"
    )
    ts = time.time()
    with store.write("state") as tx:
        admitted = _record_stop(
            tx, session, ts, actor=actor, entry_point=entry_point,
            intent_kind="native_act", engine=engine, generation=generation,
            target_witness=target_witness, requester=requester,
        )
        record_stop_actuation(
            tx, admitted["stop_id"],
            event={"kind": "owner", "state": "observed", "outcome": "recorded", "process": own},
            now=ts,
        )
    return admitted["stop_receipt"]


def _mark_stopped_attested(
    tx: Any,
    *,
    session: str,
    actor: str,
    cause: str = "act",
    explicit_close: bool = False,
    door: str | None = None,
    now: float | None = None,
    exts: CoreExtensions | None = None,
    require_started_by_job: str | None = None,
    entry_point: str = "sessions.mark_stopped",
    requester: Mapping[str, Any] | None = None,
    target_witness: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Record cause='act' stop_act_generation (generation on Claude/Neon, 0 on OpenCode) or cause='gone' without touching it, preserving explicit_closed, step-18 receipts, purge, and X22."""
    if explicit_close and cause != "act":
        raise StateRefused("invalid_argument", "explicit_close requires cause='act'")
    loaded_exts = identity.load_extension_fillers() if exts is None else exts
    if cause == "act":
        check_tx_modules(tx, loaded_exts, ("X22",))
    row = tx.execute("SELECT * FROM sessions WHERE id = ?", (session,)).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session!r} has no row")

    from ..room import Room

    purge_ans = Room.over(tx.store).purge(session, tx=tx)
    if not purge_ans["ok"] and purge_ans["code"] != "not_found":
        raise StateRefused(purge_ans["code"], purge_ans["message"])
    if purge_ans["ok"] and purge_ans["data"]["state"] == "purged":
        return {"session": session, "changed": False, "status": "already_stopped",
                "explicit_closed": row["explicit_closed"], "explicit_close_recorded": False}
    if require_started_by_job is not None and row["started_by_job"] != require_started_by_job:
        raise StateRefused("no_authority", f"{actor} did not start session {session!r}")
    ts = time.time() if now is None else float(now)
    close_receipt = (
        _record_stop(
            tx, session, ts, actor=actor, entry_point=entry_point, row=row,
            explicit_close=explicit_close, door=door, requester=requester,
            target_witness=target_witness,
        )
        if cause == "act" else {
            "explicit_closed": row["explicit_closed"], "explicit_close_recorded": False,
        }
    )
    if row["live_state"] == "stopped" and (cause == "gone" or ended_by_act(row)):
        if cause == "act" and ended_by_act(row):
            for _piece, hook in loaded_exts.hooks_for("X22"):
                hook(tx, session=session, parker=actor, now=ts)
        return {"session": session, "changed": False, "status": "already_stopped", **close_receipt}
    if cause == "act":
        tx.execute(
            "UPDATE sessions SET live_state = 'stopped', stop_act_generation = "
            "CASE WHEN engine IN ('claude', 'antigravity') THEN generation ELSE 0 END WHERE id = ?",
            (session,),
        )
        for _piece, hook in loaded_exts.hooks_for("X22"):
            hook(tx, session=session, parker=actor, now=ts)
    else:
        tx.execute("UPDATE sessions SET live_state = 'stopped' WHERE id = ?", (session,))
    return {"session": session, "changed": True, "status": "stopped", **close_receipt}


# @beacon[
#   id=engine.state.sessions@close_failed_start,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Host stop of its failed new start records an act stop and Core stop receipt (carrying declared entry_point, verified requester and spawned witness) through Core and F5 X22. Preserve the explicit before_process_ran proof for X12 failed_start release; never infer that proof from an absent pid, and never schedule a purge.,
# ]
def close_failed_start(
    tx: Any,
    *,
    session: str,
    before_process_ran: bool = False,
    now: float | None = None,
    entry_point: str = "sessions.close_failed_start",
    requester: Mapping[str, Any] | None = None,
    target_witness: Mapping[str, Any] | None = None,
    receipt_out: dict[str, Any] | None = None,
) -> float:
    """Close a failed new start as `'claude-host'` once; emit X12 `failed_start` ONLY when `before_process_ran is True`."""
    if not isinstance(before_process_ran, bool):
        raise StateRefused(
            "invalid_argument",
            f"before_process_ran must be a bool, got {before_process_ran!r}",
        )
    if not before_process_ran:
        res = _mark_stopped_attested(
            tx, session=session, actor="claude-host", now=now,
            entry_point=entry_point, requester=requester, target_witness=target_witness,
        )
        if receipt_out is not None and "stop_receipt" in res:
            receipt_out["stop_receipt"] = res["stop_receipt"]
        return time.time() if now is None else float(now)
    exts = identity.load_extension_fillers()
    check_tx_modules(tx, exts, ("X22", "X12"))
    res = _mark_stopped_attested(
        tx, session=session, actor="claude-host", now=now, exts=exts,
        entry_point=entry_point, requester=requester, target_witness=target_witness,
    )
    if receipt_out is not None and "stop_receipt" in res:
        receipt_out["stop_receipt"] = res["stop_receipt"]
    if res["changed"]:
        for _piece, hook in exts.hooks_for("X12"):
            hook(
                tx,
                phase="outcome",
                session=session,
                program=None,
                source=None,
                start_key=None,
                engine=None,
                outcome="failed_start",
                now=time.time() if now is None else float(now),
            )
    return time.time() if now is None else float(now)


def _holder_cannot_act(
    tx: Any,
    holder: Mapping[str, Any] | None,
    expect_holder_generation: int | None,
) -> bool:
    if holder is None:
        return True
    from ..room import Room

    purge_ans = Room.over(tx.store).purge(holder["id"], tx=tx)
    if not purge_ans["ok"] and purge_ans["code"] != "not_found":
        raise StateRefused(purge_ans["code"], purge_ans["message"])
    if purge_ans["ok"] and purge_ans["data"]["state"] == "purged":
        return True
    if ended_by_act(holder):
        return False
    if holder["engine"] == "opencode":
        return False
    if expect_holder_generation is None or isinstance(expect_holder_generation, bool):
        return False
    if holder["generation"] != expect_holder_generation:
        return False
    return read_process(holder["pid"], holder["pid_start"], holder["boot_id"]) == "gone"


# @beacon[
#   id=engine.state.sessions@seat,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Core seating CAS preserves tenure, input, carries, X11 and X2/X12/X22 ownership. Existing admitted recovery and handoff authority stay unchanged; an outgoing close returns its original Core stop receipt to the one post-commit consumer, without changing administrative closure or native drain ownership.,
# ]
def seat(
    tx: Any,
    *,
    seat: str,
    session: str,
    expect_holder: str | None,
    first_input: Mapping[str, Any],
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    attested_recovery: bool = False,
    attested_actor: bool = False,
    expect_holder_generation: int | None = None,
    number: int | None = None,
    birth_program: str | None = None,
    handoff_close_outgoing: bool = False,
    protected_proof: Mapping[str, Any] | None = None,
    catalog: Mapping[str, Any] | None = None,
    entry_point: str = "sessions.seat.handoff",
    now: float | None = None,
) -> dict[str, Any]:
    """Seat atomically, preserving recovery and admitting the declared in-transaction lifecycle cutoff act."""
    from . import messages

    _validate_seat_syntax(seat)
    if attested_actor and (attested_recovery or birth_program is not None or caller is not None):
        raise StateRefused(
            "invalid_argument",
            "attested_actor is the App's own act: no caller, birth_program or attested_recovery beside it",
        )
    if not isinstance(first_input, Mapping):
        raise StateRefused("first_input_required", "every seating requires first_input")
    for req_field in ("key", "kind", "sender", "body", "delivery"):
        if req_field not in first_input:
            raise StateRefused("first_input_required", f"first_input missing required field {req_field!r}")

    new_row = tx.execute("SELECT * FROM sessions WHERE id = ?", (session,)).fetchone()
    if new_row is None:
        raise StateRefused("no_session_row", f"new holder session {session!r} has no row")
    from ..room import Room

    purge_ans = Room.over(tx.store).purge(session, tx=tx)
    if not purge_ans["ok"] and purge_ans["code"] != "not_found":
        raise StateRefused(purge_ans["code"], purge_ans["message"])
    if purge_ans["ok"] and purge_ans["data"]["state"] == "purged":
        raise StateRefused("session_deleted", f"new holder session {session!r} is deleted")
    if new_row["seat"] not in (None, seat):
        raise StateRefused(
            "seat_mismatch",
            f"session {session!r} already belongs to seat {new_row['seat']!r}, cannot take {seat!r}",
        )

    is_program_seat = seat.startswith("program:")
    target_program = seat[len("program:") :] if is_program_seat else None
    if is_program_seat and new_row["program"] != target_program:
        raise StateRefused(
            "program_mismatch",
            f"session {session!r} program {new_row['program']!r} does not match seat {seat!r}",
        )

    current_holder = tx.execute(
        "SELECT * FROM sessions WHERE seat = ? AND holds_seat = 1",
        (seat,),
    ).fetchone()
    current_holder_id = current_holder["id"] if current_holder is not None else None
    if current_holder_id != expect_holder:
        raise StateRefused(
            "holder_changed",
            f"seat {seat!r} holder is {current_holder_id!r}, expected {expect_holder!r}",
            details={"seat": seat, "holder": current_holder_id},
        )

    # Evaluate the 6 exact authority cases inside tx (Design §3.5).
    case_num: int | None = None
    caller_actor: str | None = None
    caller_row: dict[str, Any] | None = None

    if birth_program is not None:
        if (
            seat == f"program:{birth_program}"
            and expect_holder is None
            and tx.execute("SELECT 1 FROM programs WHERE id = ?", (birth_program,)).fetchone() is not None
        ):
            has_caller_claim = caller is not None or bool(_non_empty_session_vars(os.environ if env is None else env))
            if not has_caller_claim:
                raise StateRefused(
                    "no_authority",
                    f"birth seating for {seat!r} requires an attested caller",
                )
            caller_actor = check_caller(tx, caller, env)["id"]
            case_num = 3
    elif attested_actor:
        # Case 6: Dan's New Manager press, the attested App act `new_manager`, hands role:primary to the
        # session its launch just made, from whatever holder the compare-and-set names (live or not).
        if seat == "role:primary":
            from .programs import _attested_app

            caller_actor = _attested_app(env, required_act="new_manager")
            case_num = 6
    elif attested_recovery:
        if seat in _RECOVERABLE_STANDING_SEATS:
            try:
                unit_kind, bare_unit = identity.attested_unit(environ=env)
                actors = identity.load_non_session_actors()
            except IdentityRefused as err:
                raise StateRefused(err.code, err.message) from None
            if (unit_kind, bare_unit) == ("job", "oc-standing-recover"):
                actor_row = actors.get("oc-standing-recover.service")
                if actor_row is None or "standing_recover" not in actor_row["acts"]:
                    raise StateRefused("act_not_listed", "job:oc-standing-recover does not list 'standing_recover'")
                if _holder_cannot_act(tx, current_holder, expect_holder_generation):
                    case_num = 5
                    caller_actor = "job:oc-standing-recover"
            elif (unit_kind, bare_unit) == ("job", "oc-lifecycle"):
                actor_row = actors.get("oc-lifecycle.service")
                if actor_row is None or "seat_cutoff_replace" not in actor_row["acts"]:
                    raise StateRefused("act_not_listed", "job:oc-lifecycle does not list 'seat_cutoff_replace'")
                if (
                    expect_holder is not None
                    and handoff_close_outgoing
                    and seat_cutoff_due(tx, expect_holder, time.time() if now is None else float(now))
                ):
                    case_num = 5
                    caller_actor = "job:oc-lifecycle"
    else:
        # Check session caller cases (1 and 2) when caller or session env is present.
        has_caller_claim = caller is not None or bool(_non_empty_session_vars(os.environ if env is None else env))
        if has_caller_claim:
            caller_row = check_caller(tx, caller, env)
            cid = caller_row["id"]
            caller_actor = cid
            if expect_holder == cid and holds(tx, cid, seat):
                case_num = 1
            elif is_program_seat:
                assert target_program is not None
                if caller_can_seat_program_case2(
                    tx,
                    caller_row,
                    target_program,
                    current_holder=current_holder,
                    expect_holder_generation=expect_holder_generation,
                ):
                    case_num = 2
            elif holds(tx, cid, "role:primary"):
                case_num = 2
        if case_num is None and seat == "role:primary" and _holder_cannot_act(
            tx, current_holder, expect_holder_generation
        ):
            case_num = 4

    if case_num is None:
        raise StateRefused(
            "no_authority",
            f"caller is not authorized to seat {seat!r} (current holder: {current_holder_id!r})",
            details={"seat": seat, "holder": current_holder_id},
        )

    if handoff_close_outgoing:
        if expect_holder is None or expect_holder == session:
            raise StateRefused("invalid_argument", "handoff_close_outgoing requires a distinct expect_holder")
        can_close_outgoing = caller_actor is not None and (
            caller_actor == expect_holder
            or holds(tx, caller_actor, "role:primary")
            or (case_num == 5 and caller_actor == "job:oc-lifecycle")
            or (
                is_program_seat
                and target_program is not None
                and caller_row is not None
                and holds_program_authority(
                    tx,
                    caller_row,
                    target_program,
                    allow_desk_run=True,
                    allow_role_desk=True,
                )
            )
        )
        if not can_close_outgoing:
            raise StateRefused(
                "no_authority",
                f"caller {caller_actor!r} may not close outgoing holder {expect_holder!r}",
            )

    # Protected-program X11 CAS check on program:P seats.
    if is_program_seat:
        prog_row = tx.execute(
            "SELECT excluded_families FROM programs WHERE id = ?",
            (target_program,),
        ).fetchone()
        if prog_row is None:
            raise StateRefused("no_program", f"program {target_program} has no row")
        if prog_row["excluded_families"] is None:
            raise StateRefused("not_recorded", f"exclusions for program {target_program} are not recorded")
        prog_exclusions = _parse_stored_exclusions(prog_row["excluded_families"])
        if prog_exclusions:
            x11_prove_protected_seating(
                tx,
                session_id=session,
                exclusions=prog_exclusions,
                proof_facts=protected_proof,
                catalog=catalog,
            )

    ts = time.time() if now is None else float(now)
    exts = identity.load_extension_fillers()
    check_tx_modules(tx, exts, ("X2", "X12", "X22"))

    # X12 purge fence before writes.
    for _piece, hook in exts.hooks_for("X12"):
        hook(
            tx,
            phase="session_fence",
            session=session,
            program=target_program,
            source=None,
            start_key=None,
            engine=new_row["engine"],
            outcome=None,
            now=ts,
        )

    # Bounded O(log N) O10 numbering over covering partial index idx_sessions_seat_seat_number.
    prior_row = tx.execute(
        """SELECT seat_number FROM sessions
           WHERE seat = ? AND seat IS NOT NULL
           ORDER BY seat_number DESC LIMIT 1""",
        (seat,),
    ).fetchone()
    prior_max = prior_row["seat_number"] if prior_row is not None else None

    if case_num == 3:
        if number is not None:
            raise StateRefused("number_refused", f"birth seating for {seat!r} sets seat_number=1; number refused")
        seat_number = 1
    elif prior_max is None:
        if number is None or isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise StateRefused("number_required", f"first bind of {seat!r} requires positive integer number")
        seat_number = number
    else:
        if number is not None:
            raise StateRefused(
                "number_refused",
                f"seat {seat!r} already has seat_number {prior_max}; explicit number refused",
            )
        seat_number = int(prior_max) + 1

    # CAS holder swap.
    if expect_holder is not None:
        swap_cur = tx.execute(
            "UPDATE sessions SET holds_seat = 0 WHERE id = ? AND seat = ? AND holds_seat = 1",
            (expect_holder, seat),
        )
        if swap_cur.rowcount != 1:
            raise StateRefused("holder_changed", f"outgoing holder {expect_holder!r} no longer holds {seat!r}")

    tx.execute(
        "UPDATE sessions SET seat = ?, seat_number = ?, holds_seat = 1 WHERE id = ?",
        (seat, seat_number, session),
    )

    first_msg, _created = messages._insert_message_impl(
        tx,
        key=first_input["key"],
        kind=first_input["kind"],
        sender=first_input["sender"],
        to=session,
        body=first_input["body"],
        delivery=first_input["delivery"],
        record=first_input.get("record"),
        reply_to=first_input.get("reply_to"),
        supersedes=first_input.get("supersedes"),
        carry_of=None,
        wake=first_input.get("wake"),
        door=first_input.get("door"),
        original_text=first_input.get("original_text"),
        reply_segments_json=first_input.get("reply_segments_json"),
        author_kind=first_input.get("author_kind"),
        now=ts,
        exts=exts,
    )
    tx.execute(
        "UPDATE sessions SET seat_input = ? WHERE id = ?",
        (first_msg["id"], session),
    )

    carry_rows: list[dict[str, Any]] = []
    if expect_holder is not None:
        assert current_holder is not None
        uncovered = tx.execute(
            """SELECT id FROM messages
               WHERE passed_to = ? AND state = 'passed' AND "to" = ? AND passed_seq > ?
               ORDER BY id""",
            (expect_holder, seat, current_holder["covered_seq"]),
        ).fetchall()
        for urow in uncovered:
            carried = messages._carry_impl(tx, urow["id"], now=ts, exts=exts)
            if carried is not None:
                carry_rows.append(carried[0])

    # gone: ring for program: seats (Design §5.5:13).
    gone_ring_id: int | None = None
    if is_program_seat:
        prev_gone_key = f"gone:{seat}:{expect_holder}" if expect_holder is not None else None
        if new_row["engine"] in ("claude", "antigravity"):
            ring_sender = caller_actor or first_input.get("sender")
            if not ring_sender:
                raise StateRefused("invalid_argument", "cannot determine sender for gone: ring")
            supersedes_id: int | None = None
            if prev_gone_key is not None:
                prev_ring = tx.execute(
                    "SELECT id FROM messages WHERE key = ?",
                    (prev_gone_key,),
                ).fetchone()
                if prev_ring is not None:
                    supersedes_id = prev_ring["id"]
            gone_msg, _g_created = messages._insert_message_impl(
                tx,
                key=f"gone:{seat}:{session}",
                kind="ring",
                sender=ring_sender,
                to="role:inbox",
                body=f"{session} ({seat}) process gone",
                delivery="steer",
                record=None,
                reply_to=None,
                supersedes=supersedes_id,
                carry_of=None,
                wake=f"gone:{session}",
                door=None,
                now=ts,
                exts=exts,
            )
            gone_ring_id = gone_msg["id"]
        elif new_row["engine"] == "opencode" and prev_gone_key is not None:
            tx.execute(
                "UPDATE messages SET state = 'returned', returned_why = 'superseded' WHERE key = ? AND state = 'waiting'",
                (prev_gone_key,),
            )

    outgoing_stop = None
    if handoff_close_outgoing:
        assert expect_holder is not None and caller_actor is not None
        outgoing_stop = _mark_stopped_attested(
            tx,
            session=expect_holder,
            actor=caller_actor,
            door=None,
            now=ts,
            exts=exts,
            entry_point=entry_point,
        )

    for _piece, hook in exts.hooks_for("X2"):
        hook(tx, seat=seat, session=session, previous=expect_holder, case=case_num, caller=caller_actor, now=ts)

    return {
        "seat_number": seat_number,
        "previous": expect_holder,
        "carries": carry_rows,
        "seat_input": first_msg["id"],
        "gone_ring_id": gone_ring_id,
        **({"stop_receipt": outgoing_stop["stop_receipt"]} if outgoing_stop is not None else {}),
    }


# @beacon[
#   id=engine.state.sessions@stop,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Covering-stop CAS preserves coverage, stop_note, lead stance and stop-done notices, quick auto-seal, generation fencing and X5. A changed card touches monotonic activity; a closing card records an act stop through X22 in the same transaction before X5. Closing done retires a held lead's waiting program-seat gone ring; seal keeps its sealed return. A finishing stop replaces the caller's own waiting stop on the same message; every other already-covered stop writes nothing.,
# ]
def stop(
    store: Any,
    *,
    caller: str,
    covers: int,
    kind: str,
    stance: str | None = None,
    stance_note: str | None = None,
    stance_until: float | None = None,
    close: bool = False,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    poll_interval: float = 0.02,
) -> dict[str, Any]:
    """Record coverage and outcome atomically, retiring a closing done lead's gone ring after its act stop.

    Preserve the current last-stop note, quick seal's ring return, and total no-op covered retries. A finishing stop
    replaces the caller's own waiting stop on the same message.
    """
    from . import messages, programs

    if not isinstance(kind, str) or kind not in _VALID_STOP_KINDS:
        raise StateRefused("invalid_argument", f"invalid stop kind: {kind!r}")
    if stance_note is not None and not isinstance(stance_note, str):
        raise StateRefused("invalid_argument", "stance_note must be text or None")
    eff_stop_note = (stance_note.strip() or None) if stance_note is not None else None
    mapped_stance = kind if kind in _STOP_STANCE_KINDS else None
    if stance is not None and stance != mapped_stance:
        raise StateRefused(
            "invalid_argument",
            f"explicit stance {stance!r} disagrees with stop kind {kind!r} (expected {mapped_stance!r})",
        )

    # No-timeout level wait through Room's armed state watch while covers is passing to caller (Design §3.1:45);
    # legacy `poll_interval` is accepted but never used.
    import selectors

    from ..room import Room

    del poll_interval
    room = Room(store)

    def _covers_is_passing() -> bool:
        answer = room.message(covers)
        if not isinstance(answer, Mapping) or answer.get("ok") is not True:
            err = answer.get("error") if isinstance(answer, Mapping) else None
            err_map = err if isinstance(err, Mapping) else {}
            code = (answer.get("code") if isinstance(answer, Mapping) else None) or err_map.get("code")
            if code == "not_found":
                return False
            msg = (answer.get("message") if isinstance(answer, Mapping) else None) or err_map.get("message")
            raise StateRefused(
                str(code or "room_error"),
                f"Room.message failed: {msg or answer!r}",
            )
        data = answer.get("data")
        return isinstance(data, Mapping) and data.get("state") == "passing" and data.get("passed_to") == caller

    if store.path is None and not _covers_is_passing():
        pass
    else:
        with room.open_state_watch() as watch:
            with selectors.DefaultSelector() as selector:
                selector.register(watch.fileno(), selectors.EVENT_READ)
                while _covers_is_passing():
                    selector.select(timeout=None)
                    watch.drain()

    write_modules = stop_write_modules(kind=kind, close=close)
    ts = time.time() if now is None else float(now)

    with store.write(write_modules) as tx:
        # 1. check_caller and held_program once first, already-covered no-op, then cover CAS.
        caller_row = check_caller(tx, caller, env)
        msg = tx.execute(
            "SELECT id, state, passed_to, passed_seq FROM messages WHERE id = ?",
            (covers,),
        ).fetchone()
        if msg is None:
            raise StateRefused("covers_not_passed", f"message M-{covers} does not exist")
        if msg["state"] != "passed" or msg["passed_to"] != caller or msg["passed_seq"] is None:
            raise StateRefused(
                "covers_not_passed",
                f"message M-{covers} is {msg['state']!r} (passed_to={msg['passed_to']!r}), not passed to {caller!r}",
                details={"message_id": covers, "state": msg["state"], "passed_to": msg["passed_to"]},
            )

        # Already-covered TOTAL NO-OP FIRST (Design §3.1:45, T2BC-3): zero writes, zero hook calls.
        # Waiting is a pause, not an outcome: a background command can wake the session with no new message to cover,
        # so a finishing stop on that same message is still recorded.
        previous_covered_seq = int(caller_row["covered_seq"])
        finishes_waiting = (
            previous_covered_seq == msg["passed_seq"] and caller_row["stop_kind"] == "waiting" and kind != "waiting"
        )
        if previous_covered_seq >= msg["passed_seq"] and not finishes_waiting:
            return {
                "covered_seq": previous_covered_seq,
                "changed": False,
                "closes": [],
                "seal": None,
            }

        caller_seat = caller_row["seat"]
        held_program = (
            caller_seat[len("program:") :]
            if isinstance(caller_seat, str)
            and caller_seat.startswith("program:")
            and holds(tx, caller, caller_seat)
            else None
        )

        if caller_row["engine"] in ("claude", "antigravity"):
            cur = tx.execute(
                """UPDATE sessions
                   SET covered_seq = ?, stop_kind = ?, stopped_at = ?, stop_note = ?
                   WHERE id = ? AND covered_seq = ? AND generation = ?""",
                (msg["passed_seq"], kind, ts, eff_stop_note, caller, previous_covered_seq, caller_row["generation"]),
            )
        else:
            cur = tx.execute(
                """UPDATE sessions
                   SET covered_seq = ?, stop_kind = ?, stopped_at = ?, stop_note = ?
                   WHERE id = ? AND covered_seq = ?""",
                (msg["passed_seq"], kind, ts, eff_stop_note, caller, previous_covered_seq),
            )
        if cur.rowcount == 0:
            latest = tx.execute("SELECT covered_seq FROM sessions WHERE id = ?", (caller,)).fetchone()
            return {
                "covered_seq": latest["covered_seq"],
                "changed": False,
                "closes": [],
                "seal": None,
                "stop_receipts": [],
            }
        touch_activity(tx, caller, ts)

        exts = identity.load_extension_fillers()
        closing_self = bool(close or (kind == "done" and caller_row["close_on_done"] == 1))
        stop_ifaces = ("X5", "X7", "X22") if kind == "done" else (("X5", "X22") if closing_self else ("X5",))
        check_tx_modules(tx, exts, stop_ifaces)

        # Compute quick-lead auto-seal predicate once (preserving loud keep-mark errors) before B2 guard & step 2.
        will_auto_seal_quick = False
        if kind == "done" and held_program is not None:
            prog = tx.execute(
                "SELECT kind, lifecycle, paused_until FROM programs WHERE id = ?",
                (held_program,),
            ).fetchone()
            from ..room import Room, _is_paused

            if (
                prog is not None
                and prog["kind"] == "quick"
                and prog["lifecycle"] == "open"
                and not _is_paused(prog["paused_until"], ts)
            ):
                marks_res = Room(tx.store).marks(kind="keep", subject=f"program:{held_program}", tx=tx)
                if not isinstance(marks_res, Mapping) or not marks_res.get("ok"):
                    code = (
                        marks_res.get("code", "unknown_coverage")
                        if isinstance(marks_res, Mapping)
                        else "unknown_coverage"
                    )
                    message = (
                        marks_res.get("message", "cannot read keep marks")
                        if isinstance(marks_res, Mapping)
                        else "cannot read keep marks"
                    )
                    raise StateRefused(str(code), str(message))
                keep_items = marks_res.get("items")
                if keep_items is None:
                    keep_items = marks_res.get("data") or []
                if not keep_items:
                    will_auto_seal_quick = True

        # Neon turn-boundary stop guard (Items 3 & 4 / B2): before stance, stop-done notice, seal, close, or X5.
        if caller_row["engine"] == "antigravity" and (closing_self or will_auto_seal_quick):
            gen = caller_row["generation"]
            has_not_known = (
                gen is not None
                and tx.execute(
                    "SELECT 1 FROM messages WHERE passed_to = ? AND generation = ? AND state = 'not known' LIMIT 1",
                    (caller, gen),
                ).fetchone()
                is not None
            )
            if not has_not_known:
                exclude_to: str | None = None
                exclude_id: int | None = None
                if displaced_from_seat(caller_row):
                    exclude_to = str(caller_row["seat"])
                    exclude_id = (
                        int(caller_row["seat_input"])
                        if caller_row["seat_input"] is not None
                        else None
                    )
                owed = _owed_messages(
                    tx,
                    caller,
                    after_seq=int(msg["passed_seq"]),
                    exclude_to=exclude_to,
                    exclude_id=exclude_id,
                )
                addresses = [caller]
                if caller_row["holds_seat"] == 1 and isinstance(caller_seat, str) and caller_seat:
                    addresses.append(caller_seat)
                pending = messages.due_waiting_messages(
                    tx,
                    addresses,
                    now=ts,
                    kinds=("steer", "ask", "answer", "carry"),
                    exclude_warm=True,
                    exclude_flood_held=True,
                )
                if owed or pending:
                    combined = [*owed, *pending]
                    owed_ids = [int(r["id"]) for r in owed]
                    wait_ids = [int(r["id"]) for r in pending]
                    passed_owed = [r for r in owed if r["state"] == "passed"]
                    parts: list[str] = []
                    if owed_ids:
                        parts.append(
                            f"{len(owed_ids)} uncovered delivered/in-flight message(s) "
                            f"({', '.join(f'M-{i}' for i in owed_ids)})"
                        )
                    if wait_ids:
                        parts.append(
                            f"{len(wait_ids)} due waiting message(s) "
                            f"({', '.join(f'M-{i}' for i in wait_ids)})"
                        )
                    if passed_owed:
                        newest_passed = int(passed_owed[-1]["id"])
                        remedy = (
                            f"cover the newest delivered message (M-{newest_passed}) or run "
                            f"`oc.sh card --waiting --covers M-{covers}` (without --close) and end this turn before closing"
                        )
                    elif owed_ids:
                        remedy = (
                            f"run `oc.sh card --waiting --covers M-{covers}` (without --close) "
                            "and end this turn before closing"
                        )
                    else:
                        remedy = (
                            f"run `oc.sh card --waiting --covers M-{covers}` (without --close) "
                            "and end this turn to receive them before closing"
                        )
                    raise StateRefused(
                        "waiting_mail_pending",
                        f"Neon session {caller} has {' and '.join(parts)}; {remedy}",
                        details={
                            "message_ids": [int(r["id"]) for r in combined],
                            "uncovered_message_ids": owed_ids,
                            "waiting_message_ids": wait_ids,
                            "kinds": [str(r["kind"]) for r in combined],
                            "addresses": sorted({str(r["to"]) for r in combined}),
                        },
                    )

        # 2. Lead stance + --done finish notice to role:inbox (Design §5.4, Unit 5 B8).
        if held_program is not None:
            programs.set_stance(
                tx,
                id=held_program,
                stance=mapped_stance,
                stance_note=eff_stop_note,
                stance_until=stance_until,
                caller=caller,
                env=env,
                now=ts,
            )
            if kind == "done":
                messages.insert_message(
                    tx,
                    key=f"stop-done:{held_program}:{caller}:{msg['passed_seq']}",
                    kind="notice",
                    sender=caller,
                    to="role:inbox",
                    body=f"Program {held_program} lead {caller} declared --done (covers M-{covers})",
                    delivery="steer",
                    now=ts,
                )

        # 3. Quick-lead --done seal BEFORE own close and X5 (Design §3.1:52, F5 R35b-2, F8 CH-W, Unit 5 B8/D1).
        seal_answer: dict[str, Any] | None = None
        if will_auto_seal_quick and held_program is not None:
            seal_answer = programs._seal_attested(
                tx,
                id=held_program,
                actor=caller,
                door=None,
                now=ts,
                exts=exts,
                entry_point="sessions.stop.auto_seal",
            )

        # 4. Own close (--close or close_on_done=1 at --done) records an act stop and its receipt before engine actuation;
        # skipped when Step 3 sealed, since the seal owns its member stops and receipts.
        own_park: dict[str, Any] | None = None
        sealed_in_step_3 = seal_answer is not None and bool(seal_answer["sealed"])
        if closing_self and not sealed_in_step_3:
            own_park = _mark_stopped_attested(
                tx, session=caller, actor=caller, exts=exts, now=ts,
                entry_point="sessions.stop.card" if close else "sessions.stop.close_on_done",
            )

        # This done notice replaces the program-seat gone notice; other close doors still need their ring.
        if kind == "done" and closing_self and held_program is not None and not sealed_in_step_3:
            tx.execute(
                "UPDATE messages SET state = 'returned', returned_why = 'retired' "
                "WHERE key = ? AND state = 'waiting'",
                (f"gone:{caller_seat}:{caller}",),
            )

        # 5. X5 runs after the own act stop or quick seal, with owes_work read from the resulting transaction state.
        still_owes = owes_work(tx, caller)
        for _piece, hook in exts.hooks_for("X5"):
            hook(
                tx,
                caller=caller,
                kind=kind,
                covers=covers,
                previous_covered_seq=previous_covered_seq,
                owes_work=still_owes,
                close=closing_self,
                now=ts,
            )

        # 6. Single-consumer closed pairs (HNG-U5C-3): closes vs seal["closed"] are strictly disjoint.
        if seal_answer is not None and seal_answer["sealed"]:
            closes: list[tuple[str, int | None]] = []
            seal_out: dict[str, Any] | None = seal_answer
        else:
            seal_out = None
            closes = (
                [(caller, caller_row["generation"])]
                if (closing_self and own_park is not None and own_park["changed"])
                else []
            )

        return {
            "covered_seq": msg["passed_seq"],
            "changed": True,
            "closes": closes,
            "seal": seal_out,
            "stop_receipts": [own_park["stop_receipt"]] if own_park is not None else [],
        }


# @beacon[
#   id=engine.state.sessions@mark_stopped,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Admitted stop fact writer: report the actual required listed actor act; cause='act' records stop_act_generation = generation (Claude/Neon) or 0 (OpenCode), preserves Part C explicit_closed, step-18 session_stop_receipts, I-3/expect_seat/App/job scope, purge and X22; cause='gone' writes live_state='stopped' leaving stop_act_generation untouched and never authoring close or coverage.,
# ]
def mark_stopped(
    tx: Any,
    *,
    session: str,
    cause: str,
    explicit_close: bool = False,
    actor: str | None = None,
    by: str | None = None,
    expect_seat: str | None = None,
    door: str | None = None,
    env: Mapping[str, Any] | None = None,
    failed_start_by_host: bool = False,
    attested_actor: bool = False,
    entry_point: str = "sessions.mark_stopped",
    requester: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Keep stop admission and X22, report the required actor act, and record first explicit close before the stopped return."""
    if cause not in ("act", "gone"):
        raise StateRefused("invalid_argument", f"unknown stop cause {cause!r}")
    if explicit_close and cause != "act":
        raise StateRefused("invalid_argument", "explicit_close requires cause='act'")
    if cause == "gone":
        return _mark_stopped_attested(tx, session=session, actor=actor or "job:oc-lifecycle", cause=cause, now=now)
    if actor is not None:
        by = actor
        if actor.startswith(("job:", "app:")):
            attested_actor = True

    require_started_by_job: str | None = None
    actor_door: str | None = None

    if failed_start_by_host:
        if by not in (None, "claude-host"):
            raise StateRefused("invalid_argument", f"failed_start_by_host requires by=None or 'claude-host', got {by!r}")
        actor = "claude-host"
    elif attested_actor:
        try:
            unit_kind, bare_unit = identity.attested_unit(environ=env)
            actors = identity.load_non_session_actors()
        except IdentityRefused as err:
            raise StateRefused(err.code, err.message) from None
        actor_row = actors.get(f"{bare_unit}.service")
        required_act = "lifecycle_stop" if (unit_kind, bare_unit) == ("job", "oc-lifecycle") else "close"
        if actor_row is None or required_act not in actor_row["acts"]:
            raise StateRefused(
                "act_not_listed",
                f"{unit_kind}:{bare_unit} does not list act {required_act!r} in config/field_ownership.toml",
            )
        actor = f"{unit_kind}:{bare_unit}"
        if unit_kind == "app":
            actor_door = door
        elif unit_kind == "job" and bare_unit != "oc-lifecycle":
            target_row = tx.execute(
                "SELECT started_by_job FROM sessions WHERE id = ?",
                (session,),
            ).fetchone()
            if target_row is None:
                raise StateRefused("no_session_row", f"session {session!r} has no row")
            if target_row["started_by_job"] != actor:
                raise StateRefused(
                    "no_authority",
                    f"{actor} may close only sessions with started_by_job={actor!r}, got {target_row['started_by_job']!r}",
                )
            require_started_by_job = actor
        elif unit_kind != "job":
            raise StateRefused("no_authority", f"unsupported attested actor kind {unit_kind!r}")
    else:
        caller_row = check_caller(tx, by, env)
        actor = caller_row["id"]

    if expect_seat is not None:
        _validate_seat_syntax(expect_seat)
        if failed_start_by_host or attested_actor:
            raise StateRefused("no_authority", "expect_seat requires a session holding role:primary or that seat")
        if not (holds(tx, actor, "role:primary") or holds(tx, actor, expect_seat)):
            raise StateRefused(
                "no_authority",
                f"caller {actor!r} holds neither role:primary nor {expect_seat!r}",
            )
        target = tx.execute(
            "SELECT seat, holds_seat FROM sessions WHERE id = ?",
            (session,),
        ).fetchone()
        if target is None:
            raise StateRefused("no_session_row", f"session {session!r} has no row")
        if target["seat"] != expect_seat or target["holds_seat"] != 1:
            raise StateRefused(
                "holder_changed",
                f"session {session!r} no longer holds {expect_seat!r}",
            )

    return _mark_stopped_attested(
        tx,
        session=session,
        actor=actor,
        door=actor_door,
        explicit_close=explicit_close,
        now=now,
        require_started_by_job=require_started_by_job,
        entry_point=entry_point,
        requester=requester,
    )


# @beacon[
#   id=engine.state.sessions@seat_cutoff_due,
#   slice_labels=opc-data-map,opc-seat-lifecycle,opc-session-lifecycle,
#   kind=ast,
#   comment=The unchanged CH-CUT eligibility read for the lifecycle loop: standing holders need uncovered passed work older than the cutoff and the F5 X19 gate; unseated desk runs use their start time. It writes no session state and never stops an engine.,
# ]
def seat_cutoff_due(tx: Any, session: str, now: float) -> bool:
    """Evaluate the existing cutoff cohorts without performing their domain acts."""
    import seat_roles

    cutoff_s = seat_roles.seat_cutoff_seconds()
    target = tx.execute("SELECT * FROM sessions WHERE id = ?", (session,)).fetchone()
    if target is None:
        raise StateRefused("no_session_row", f"session {session!r} has no row")
    if target["live_state"] != "running":
        return False
    if tx.execute(
        "SELECT 1 FROM messages WHERE passed_to = ? AND state = 'passing' "
        "AND (sender IS NULL OR sender != 'job:oc-base-warm') LIMIT 1", (session,),
    ).fetchone() is not None:
        return False
    if target["holds_seat"] == 1 and target["seat"] in _RECOVERABLE_STANDING_SEATS:
        oldest = tx.execute(
            "SELECT passed_at FROM messages WHERE passed_to = ? AND state = 'passed' "
            "AND (sender IS NULL OR sender != 'job:oc-base-warm') AND passed_seq > ? "
            "ORDER BY passed_seq LIMIT 1", (session, target["covered_seq"]),
        ).fetchone()
        if oldest is None:
            return False
        stamps = [float(v) for v in (oldest["passed_at"], target["stopped_at"]) if v is not None]
        if not stamps or now - max(stamps) < cutoff_s:
            return False
        exts = _load_extensions_requiring("F5", "X19")
        check_tx_modules(tx, exts, ("X19",))
        for _piece, hook in exts.hooks_for("X19"):
            hook(tx, session_id=session, seat=target["seat"], now=now, cutoff_s=cutoff_s)
        return True
    return (
        target["role"] == "desk-run" and target["holds_seat"] == 0
        and target["started_at"] is not None and now - float(target["started_at"]) >= cutoff_s
    )


def _x1_resume_gate(
    tx: Any,
    exts: CoreExtensions,
    row: Mapping[str, Any],
    *,
    generation: int | None,
    caller: str | None,
    requested_model: str | None,
    requested_ladder: str | None,
    requested_rung: str | None,
    start_args: Mapping[str, Any] | None,
    preflight: Mapping[str, Any] | None,
    now: float,
) -> None:
    """Bound X1(phase='gate', mode='resume') with the stored session/role/parent/program/seat; never a start."""
    for _piece, hook in exts.hooks_for("X1"):
        hook(
            tx,
            phase="gate",
            mode="resume",
            engine=row["engine"],
            role=row["role"],
            session=row["id"],
            generation=generation,
            model=None,
            requested_model=requested_model,
            requested_ladder=requested_ladder,
            requested_rung=requested_rung,
            parent=row["parent"],
            program=row["program"],
            seat=row["seat"],
            caller=caller,
            start_args=start_args,
            native_source=None,
            preflight=preflight,
            start_key=None,
            now=now,
        )


# @beacon[
#   id=engine.state.sessions@mark_running,
#   slice_labels=opc-data-map,opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=Reconcile=True writes live_state='running' preserving stop_act_generation with no cap admission; admitting reconcile=False checks Room.purge, runs X1 resume gates, touches activity and clears stop_act_generation = NULL even when live_state == 'running' and ended_by_act(row). Claude and Neon advance through next_generation.,
# ]
def mark_running(
    tx: Any,
    *,
    session: str,
    actor: str = "engine",
    reconcile: bool = False,
    caller: str | None = None,
    generation: int | None = None,
    requested_model: str | None = None,
    requested_ladder: str | None = None,
    requested_rung: str | None = None,
    start_args: Mapping[str, Any] | None = None,
    preflight: Mapping[str, Any] | None = None,
    exts: CoreExtensions | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Reconcile live_state='running' preserving stop_act_generation, or admit OpenCode resume clearing it (including from reconciled-running)."""
    row = tx.execute("SELECT * FROM sessions WHERE id = ?", (session,)).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session!r} has no row")
    if reconcile:
        tx.execute("UPDATE sessions SET live_state = 'running' WHERE id = ?", (session,))
        return {"session": session, "changed": row["live_state"] != "running"}
    from ..room import Room

    purge_ans = Room.over(tx.store).purge(session, tx=tx)
    if not purge_ans["ok"] and purge_ans["code"] != "not_found":
        raise StateRefused(purge_ans["code"], purge_ans["message"])
    if purge_ans["ok"] and purge_ans["data"]["state"] == "purged":
        raise StateRefused("session_deleted", f"session {session!r} is deleted")
    if row["live_state"] == "running" and not ended_by_act(row):
        return {"session": session, "changed": False}
    loaded_exts = identity.load_extension_fillers() if exts is None else exts
    check_tx_modules(tx, loaded_exts, ("X1",))
    _x1_resume_gate(
        tx,
        loaded_exts,
        row,
        generation=generation,
        caller=caller,
        requested_model=requested_model if requested_model is not None else row["requested_model"],
        requested_ladder=requested_ladder,
        requested_rung=requested_rung,
        start_args=start_args,
        preflight=preflight,
        now=time.time() if now is None else float(now),
    )
    try:
        tx.execute(
            "UPDATE sessions SET live_state = 'running', stop_act_generation = NULL, "
            "last_activity_at = MAX(COALESCE(last_activity_at, 0), ?) WHERE id = ?",
            (time.time() if now is None else float(now), session),
        )
    except sqlite3.IntegrityError as err:
        if "label" in str(err):
            raise StateRefused("label_in_use", f"running session label {row['label']!r} is already in use") from None
        raise
    return {"session": session, "changed": True}


# @beacon[
#   id=engine.state.sessions@wait_for_no_passing,
#   slice_labels=opc-room-api,opc-data-map,opc-seat-lifecycle,
#   kind=ast,
#   comment=I-8 no-timeout level wait through Room.messages: arms the file-backed state watch before reading and blocks indefinitely on its selector; an in-memory store returns only when already clear, otherwise RoomWatchError; legacy poll_interval is accepted but unused.,
# ]
def wait_for_no_passing(
    store: Any,
    *,
    session: str,
    poll_interval: float = 0.02,
) -> None:
    """Wait through Room's armed state watch; `poll_interval` is accepted but never used."""
    import selectors

    from ..room import Room

    room = Room(store)

    def passing() -> list[dict[str, Any]]:
        answer = room.messages(passed_to=session, state="passing", limit=1)
        if answer.get("ok") is not True:
            raise StateRefused(answer["code"], f"Room.messages failed: {answer['message']}")
        return answer["items"]

    if store.path is None and not passing():
        return
    with room.open_state_watch() as watch:
        with selectors.DefaultSelector() as selector:
            selector.register(watch.fileno(), selectors.EVENT_READ)
            while passing():
                selector.select(timeout=None)
                watch.drain()


# @beacon[
#   id=engine.state.sessions@recovery_work,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Single recovery-work evaluator: checks owes_work first, then due_waiting_messages with exclude_away_held=True, exclude_flood_held=True and limit=1, so routine held Mail, pending batch aliases, and flood-held rows do not drive due-Mail resume. Existing seat addressing, warm exclusion and idle-standing recovery semantics are unchanged; emergencies and exempt notices remain due-work candidates.,
# ]
def recovery_work(
    tx: Any,
    session_id: str,
    *,
    now: float | None = None,
    due_only: bool = False,
) -> dict[str, Any]:
    """Read owed work first, then due work excluding explicit away and flood holds."""
    from . import messages

    row = tx.execute("SELECT id, seat, seat_number, holds_seat FROM sessions WHERE id = ?", (session_id,)).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session_id!r} has no row")
    if not due_only and owes_work(tx, session_id):
        return {"status": "owed", "message_id": None}
    addresses = [session_id]
    seat_val = row["seat"]
    from ..room import Room

    if row["holds_seat"] == 1 and seat_val is not None and not Room.over(tx.store).stood_down(row, tx=tx):
        addresses.append(seat_val)
    ts = time.time() if now is None else float(now)
    due = messages.due_waiting_messages(
        tx, addresses, now=ts, exclude_warm=True, exclude_away_held=True, exclude_flood_held=True, limit=1,
    )
    if due:
        return {"status": "due", "message_id": int(due[0]["id"])}
    return {"status": "none", "message_id": None}


# @beacon[
#   id=engine.state.sessions@next_generation,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Advance a drained or boot-proved Claude/Neon generation with existing X11, cwd/effort and X1 caps, invoking the X1 resume gate before the generation update. Read deletion and coverage through Room.purge. The stored cause selects ordinary wake versus X20 crash recovery; only crashes get the recovery ledger. deaf_replacement=True (requires the attested recovery peer and host-proved live_replacement=True) is the non-crash branch for a host-proved live deaf generation: no X20, no recovered_generations row, standing seats kept. Preserve carries, spool drain, running state and monotonic activity.,
# ]
def next_generation(
    tx: Any,
    *,
    session: str,
    expected_generation: int,
    boot_id: str,
    binding_sha256: str,
    requested_model: str | None = None,
    requested_ladder: str | None = None,
    requested_rung: str | None = None,
    effort: str | None = None,
    prompt_source: str | None = None,
    live_replacement: bool = False,
    deaf_replacement: bool = False,
    current_boot_id: str | None = None,
    preflight: Mapping[str, Any] | None = None,
    start_args: Mapping[str, Any] | None = None,
    catalog: Mapping[str, Any] | None = None,
    attested_peer: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Advance a Claude or Neon session to `expected_generation + 1` inside `tx` after its existing resume gate."""
    from . import messages

    if attested_peer is not None and attested_peer != "job:oc-session-recover":
        raise StateRefused(
            "invalid_argument",
            f"unsupported attested_peer for next_generation: {attested_peer!r}",
        )

    row = tx.execute("SELECT * FROM sessions WHERE id = ?", (session,)).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session!r} has no row")
    engine = row["engine"]
    if engine not in ("claude", "antigravity"):
        raise StateRefused("invalid_argument", f"next_generation is Claude/Neon-only, got engine={engine!r}")
    from ..room import Room

    purge_ans = Room.over(tx.store).purge(session, tx=tx)
    if not purge_ans["ok"] and purge_ans["code"] != "not_found":
        raise StateRefused(purge_ans["code"], purge_ans["message"])
    if purge_ans["ok"] and purge_ans["data"]["state"] == "purged":
        raise StateRefused("session_deleted", f"session {session!r} is deleted")
    if isinstance(expected_generation, bool) or row["generation"] != expected_generation:
        raise StateRefused(
            "stale_generation",
            f"expected generation {expected_generation!r}, stored generation is {row['generation']!r}",
        )
    if not isinstance(boot_id, str) or not boot_id.strip():
        raise StateRefused("invalid_argument", "boot_id must be a non-empty string")
    if not isinstance(binding_sha256, str) or not binding_sha256.strip():
        raise StateRefused("invalid_argument", "binding_sha256 must be a non-empty string")

    is_recovery = attested_peer == "job:oc-session-recover"
    if deaf_replacement and not (is_recovery and live_replacement):
        raise StateRefused(
            "invalid_argument",
            "deaf_replacement=True requires recovery=True and host-proved live_replacement=True",
        )
    if is_recovery:
        if any(v is not None for v in (requested_model, requested_ladder, requested_rung, effort)):
            raise StateRefused(
                "invalid_argument",
                "recovery next_generation forbids requested_model, requested_ladder, requested_rung, and effort overrides",
            )
        if not deaf_replacement:
            live_replacement = False

    # Drain / unobserved-end kernel boot_id proof (Design §3.1:28, 37).
    effective_boot = boot_id if current_boot_id is None else current_boot_id
    is_drained = row["drained_generation"] == expected_generation
    ended_on_later_boot = False
    if not is_drained:
        if row["boot_id"] is not None:
            ended_on_later_boot = effective_boot != row["boot_id"]
        elif row["drained_generation"] is None:
            cutover_row = tx.execute("SELECT boot_id FROM cutover WHERE id = 1").fetchone()
            if cutover_row is not None and cutover_row["boot_id"]:
                ended_on_later_boot = effective_boot != cutover_row["boot_id"]

    ts = time.time() if now is None else float(now)

    # Rule 7: F1 X1 required for every Claude resume; F5 X20 required for recovery after core CH-R checks.
    if is_recovery:
        if not live_replacement and not is_drained and not ended_on_later_boot:
            raise StateRefused(
                "generation_end_not_known",
                f"generation {expected_generation} of {session!r} is neither drained nor proved ended on a later boot",
            )
        if row["seat"] in _RECOVERABLE_STANDING_SEATS and not ended_by_act(row) and not deaf_replacement:
            raise StateRefused(
                "standing_seat_excluded",
                f"standing seat {row['seat']!r} is excluded from automatic session recovery",
            )
        if row["program"] is not None:
            prog_row = tx.execute("SELECT lifecycle FROM programs WHERE id = ?", (row["program"],)).fetchone()
            if prog_row is None or prog_row["lifecycle"] != "open":
                lc = None if prog_row is None else prog_row["lifecycle"]
                raise StateRefused(
                    "program_not_open",
                    f"program {row['program']} lifecycle is {lc!r}, not 'open'",
                )
        work = recovery_work(tx, session, now=ts, due_only=ended_by_act(row))
        if work["status"] == "none":
            raise StateRefused("no_recovery_work", f"session {session!r} has no owed or due recovery work")
        reqs: list[tuple[str, str]] = [("F5", "X20")]
        if engine == "claude":
            reqs.insert(0, ("F1", "X1"))
        exts = _load_extensions_requiring_all(reqs)
    else:
        if engine == "claude":
            exts = _load_extensions_requiring("F1", "X1")
        else:
            exts = identity.load_extension_fillers()
        if not live_replacement and not is_drained and not ended_on_later_boot:
            raise StateRefused(
                "generation_end_not_known",
                f"generation {expected_generation} of {session!r} is neither drained nor proved ended on a later boot",
            )

    check_tx_modules(tx, exts, ("X1", "X20"))

    # M3 (Design §3.1:10, D-2): resume without --model reads sessions.model (never requested_model).
    eff_req_model = requested_model
    eff_req_ladder = requested_ladder
    eff_req_rung = requested_rung
    if eff_req_model is None:
        if row["model"] is None:
            raise StateRefused(
                "model_not_known",
                f"session {session!r} has null confirmed model; explicit --model is required to resume",
            )
        eff_req_model = row["model"]

    exclusions = _read_effective_exclusions_for_session(tx, row)
    if exclusions is not None and len(exclusions) > 0:
        admit = x11_admit_request(
            exclusions,
            requested_model=eff_req_model,
            requested_ladder=eff_req_ladder,
            catalog=catalog,
        )
        if not admit["proved"]:
            raise StateRefused(admit["code"], admit["reason"])

    # D-3: validate recorded cwd and effective effort BEFORE advancing generation (zero defaults).
    row_cwd = row["cwd"]
    if not isinstance(row_cwd, str) or not row_cwd.strip() or row_cwd != row_cwd.strip() or not os.path.isabs(row_cwd):
        raise StateRefused(
            "cwd_not_recorded",
            f"session {session!r} has no recorded absolute cwd; cannot advance generation",
        )
    if effort is not None:
        import model_catalog

        efforts = model_catalog.canonical_efforts()
        if not isinstance(effort, str) or effort not in efforts:
            raise StateRefused(
                "invalid_argument",
                f"effort override must be in {efforts}, got {effort!r}",
            )
        eff_effort: str | None = effort
    else:
        eff_effort = row["effort"]
    if eff_effort is None:
        raise StateRefused(
            "effort_not_recorded",
            f"session {session!r} has no recorded effort; pass explicit --variant/effort to resume",
        )

    new_gen = expected_generation + 1

    # Only automatic recovery without an act-stop cause or deaf replacement uses the crash caller and X20.
    # Ordinary wakes and manual resumes pass no crash caller to X1.
    crash_peer = attested_peer if (is_recovery and not ended_by_act(row) and not deaf_replacement) else None

    # Invoke the existing X1 resume gate before the generation update; the same transaction then sets running
    # and clears stop_act_generation.
    gate_args = dict(
        generation=new_gen,
        caller=crash_peer,
        requested_model=eff_req_model,
        requested_ladder=eff_req_ladder,
        requested_rung=eff_req_rung,
        start_args=start_args,
        preflight=preflight,
        now=ts,
    )
    _x1_resume_gate(tx, exts, row, **gate_args)

    if crash_peer is not None:
        for _piece, hook in exts.hooks_for("X20"):
            hook(
                tx,
                session=session,
                expected_generation=expected_generation,
                attested_peer=attested_peer,
            )

    # Clear Neon run_scope ONLY when g-1 is already drained or proved ended on a later boot;
    # keep g-1's run_scope intact during live replacement on the same boot so g-1's drain reads it.
    clear_run_scope = engine == "antigravity" and (is_drained or ended_on_later_boot)

    # Leave spool and read_offset untouched as g-1's for R32-1 pre-spawn drain.
    set_clauses = [
        "generation = ?",
        "model = NULL",
        "requested_model = ?",
        "requested_ladder = ?",
        "requested_rung = ?",
        "pid = NULL",
        "pid_start = NULL",
        "boot_id = ?",
        "binding_sha256 = ?",
        "live_state = 'running'",
        "stop_act_generation = NULL",
        "last_activity_at = MAX(COALESCE(last_activity_at, 0), ?)",
    ]
    params: list[Any] = [
        new_gen,
        eff_req_model,
        eff_req_ladder,
        eff_req_rung,
        boot_id,
        binding_sha256,
        ts,
    ]
    if effort is not None:
        set_clauses.append("effort = ?")
        params.append(effort)
    if prompt_source is not None:
        set_clauses.append("prompt_source = ?")
        params.append(prompt_source)
    if clear_run_scope:
        set_clauses.append("run_scope = NULL")
    params.extend([session, expected_generation])

    try:
        cur = tx.execute(
            f"UPDATE sessions SET {', '.join(set_clauses)} WHERE id = ? AND generation = ?",
            params,
        )
    except sqlite3.IntegrityError as err:
        if "label" in str(err):
            raise StateRefused("label_in_use", f"running session label {row['label']!r} is already in use") from None
        raise
    if cur.rowcount != 1:
        raise StateRefused("stale_generation", f"generation CAS failed for {session!r}")

    # §5.6 writer 2: generation carries for uncovered passed messages from earlier generations.
    uncovered = tx.execute(
        """SELECT id FROM messages
           WHERE passed_to = ? AND state = 'passed'
             AND generation < ? AND passed_seq > ?
           ORDER BY id""",
        (session, new_gen, row["covered_seq"]),
    ).fetchall()
    carry_rows: list[dict[str, Any]] = []
    for urow in uncovered:
        carried = messages._carry_impl(tx, urow["id"], now=ts, exts=exts)
        if carried is not None:
            carry_rows.append(carried[0])

    for _piece, hook in exts.hooks_for("X1"):
        hook(
            tx,
            phase="record",
            mode="resume",
            engine=engine,
            role=row["role"],
            session=session,
            generation=new_gen,
            model=None,
            requested_model=eff_req_model,
            requested_ladder=eff_req_ladder,
            requested_rung=eff_req_rung,
            parent=row["parent"],
            program=row["program"],
            seat=row["seat"],
            caller=crash_peer,
            start_args=start_args,
            native_source=None,
            preflight=preflight,
            start_key=None,
            now=ts,
        )

    return {
        "session": session,
        "generation": new_gen,
        "carries": carry_rows,
        "requested_model": eff_req_model,
        "cwd": row_cwd,
        "effort": eff_effort,
        "run_dir": row["run_dir"],
    }


# @beacon[
#   id=engine.state.sessions@clear_run_scope_after_drain,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Clear Neon run_scope only for the exact session and generation with absent pid and drained_generation equal to generation minus one. A stopped mark does not discard that recorded drain proof.,
# ]
def clear_run_scope_after_drain(tx: Any, *, session: str, generation: int) -> bool:
    """Clear Neon `run_scope` for the exact session/generation, absent pid and prior-generation drain, even if stopped."""
    cur = tx.execute(
        """UPDATE sessions
           SET run_scope = NULL
           WHERE id = ? AND generation = ? AND pid IS NULL
             AND drained_generation = ?""",
        (session, generation, generation - 1),
    )
    return cur.rowcount == 1


# @beacon[
#   id=engine.state.sessions@record_process,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Host spawn CAS preserves generation and absent-pid admission, optional native identity and Neon scope, spool and read offset. Touch activity monotonically at spawn. Return stop_requested from the single stored-cause reader, so a process spawned after our stop act is ended rather than treated as a crash.,
# ]
def record_process(
    tx: Any,
    *,
    session: str,
    generation: int,
    pid: int,
    pid_start: int,
    spool: str,
    engine_session_id: str | None = None,
    run_scope: str | None = None,
    now: float | None = None,
) -> dict[str, bool]:
    """Record the spawn witness and activity, returning whether our act already stopped this generation."""
    row = tx.execute(
        "SELECT engine FROM sessions WHERE id = ?",
        (session,),
    ).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session!r} has no row")

    set_clauses = [
        "pid = ?",
        "pid_start = ?",
        "spool = ?",
        "read_offset = 0",
        "last_activity_at = MAX(COALESCE(last_activity_at, 0), ?)",
    ]
    params: list[Any] = [pid, pid_start, spool, time.time() if now is None else float(now)]

    if engine_session_id is not None:
        set_clauses.append("engine_session_id = CASE WHEN engine_session_id IS NULL THEN ? ELSE engine_session_id END")
        params.append(engine_session_id)
    if run_scope is not None:
        set_clauses.append("run_scope = CASE WHEN run_scope IS NULL THEN ? ELSE run_scope END")
        params.append(run_scope)

    where = "WHERE id = ? AND generation = ? AND pid IS NULL"
    params.extend([session, generation])
    if row["engine"] == "antigravity":
        where += " AND run_scope IS NULL"

    cur = tx.execute(f"UPDATE sessions SET {', '.join(set_clauses)} {where}", params)
    latest = tx.execute(
        "SELECT engine, generation, live_state, stop_act_generation FROM sessions WHERE id = ?",
        (session,),
    ).fetchone()
    return {
        "updated": cur.rowcount == 1,
        "stop_requested": latest is not None and ended_by_act(latest),
    }


# @beacon[
#   id=engine.state.sessions@record_output,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Host output CAS preserves generation/spool, context, activity, semantic replies and X13. In the same cursor transaction collect raw exact native ends into armed Core receipts before the existing error suppression fence; return original target descriptors only on positive completion, without deciding or awaiting native effects.,
# ]
def record_output(
    tx: Any,
    *,
    session: str,
    spool_generation: int,
    spool_path: str,
    read_offset: int,
    context_tokens: int | None = None,
    context_window: int | None = None,
    context_at: float | None = None,
    clear_claude_model: bool = False,
    neon_replies: Sequence[tuple[str, float | None, str | None]] = (),
    wire_refusal: Mapping[str, Any] | None = None,
    turn_ended: bool = False,
    native_turn_end: Mapping[str, Any] | None = None,
    activity_at: float | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Commit spool progress, raw engine usage and Neon replies under R32-1, delegating error notices to `messages.emit_turn_failure_notice` and forwarding the exact offset to X13.

    `activity_at` is supplied by the live projector at the specified engine or observation time.
    An act-stopped or purged row keeps the reply fence and emits no turn-failure notice.
    """
    from . import messages

    ts = time.time() if now is None else float(now)
    set_clauses = ["read_offset = ?"]
    params: list[Any] = [read_offset]
    if activity_at is not None:
        set_clauses.append("last_activity_at = MAX(COALESCE(last_activity_at, 0), ?)")
        params.append(float(activity_at))
    if context_tokens is not None:
        set_clauses.append("context_tokens = ?")
        params.append(context_tokens)
    if context_window is not None:
        set_clauses.append("context_window = ?")
        params.append(context_window)
    if context_at is not None:
        set_clauses.append("context_at = ?")
        params.append(context_at)
    if clear_claude_model:
        set_clauses.append("model = CASE WHEN engine = 'claude' THEN NULL ELSE model END")

    params.extend([session, spool_path, spool_generation, spool_generation, spool_generation + 1])
    cur = tx.execute(
        f"""UPDATE sessions
            SET {', '.join(set_clauses)}
            WHERE id = ?
              AND spool = ?
              AND (drained_generation IS NULL OR drained_generation < ?)
              AND (
                  (generation = ? AND pid IS NOT NULL)
                  OR (generation = ? AND pid IS NULL)
              )""",
        params,
    )
    if cur.rowcount == 0:
        return {"updated": False, "neon_replies_updated": 0, "ready_stops": []}

    ready_stops: list[dict[str, Any]] = []
    pending = tx.execute(
        """SELECT stop_id FROM session_stop_receipts
           WHERE session_id = ? AND generation IS ?
             AND engine IN ('claude', 'antigravity')
             AND finish_mode = 'after_turn' AND result_json IS NULL""",
        (session, spool_generation),
    ).fetchall() if neon_replies or native_turn_end is not None else ()
    for stop in pending:
        observed = record_stop_actuation(
            tx, stop["stop_id"], neon_replies=neon_replies,
            native_turn_end=native_turn_end, now=ts,
        )
        if observed["ready"]:
            ready_stops.append(observed["stop_receipt"])

    exts = identity.load_extension_fillers()
    sess_row = tx.execute(
        "SELECT role, engine, generation, live_state, stop_act_generation FROM sessions WHERE id = ?",
        (session,),
    ).fetchone()
    if ended_by_act(sess_row):
        close_requested = True
    else:
        from ..room import Room

        purge_ans = Room.over(tx.store).purge(session, tx=tx)
        if not purge_ans["ok"] and purge_ans["code"] != "not_found":
            raise StateRefused(purge_ans["code"], purge_ans["message"])
        close_requested = purge_ans["ok"] and purge_ans["data"]["state"] == "purged"

    neon_replies_updated = 0
    for native_id, replied_at, reply_error in neon_replies:
        if close_requested and reply_error is not None:
            rcur = tx.execute(
                """UPDATE messages
                   SET replied_at = ?, reply_error = ?
                   WHERE native_id = ? AND generation = ? AND passed_to = ?
                     AND state != 'passed'""",
                (replied_at, reply_error, native_id, spool_generation, session),
            )
        else:
            rcur = tx.execute(
                """UPDATE messages
                   SET replied_at = ?, reply_error = ?
                   WHERE native_id = ? AND generation = ? AND passed_to = ?""",
                (replied_at, reply_error, native_id, spool_generation, session),
            )
        neon_replies_updated += rcur.rowcount
        if rcur.rowcount > 0 and reply_error is not None and not close_requested:
            matched_msgs = tx.execute(
                """SELECT id FROM messages
                   WHERE native_id = ? AND generation = ? AND passed_to = ?
                   ORDER BY id""",
                (native_id, spool_generation, session),
            ).fetchall()
            for msg_row in matched_msgs:
                messages.emit_turn_failure_notice(
                    tx,
                    session_id=session,
                    sender="claude-host",
                    event_key_prefix=f"neon-reply-error:{msg_row['id']}",
                    body=(
                        f"Neon error reply for M-{msg_row['id']} on {session} "
                        f"generation {spool_generation}: {reply_error}"
                    ),
                    message_id=int(msg_row["id"]),
                    now=ts,
                    exts=exts,
                )

    owes = owes_work(tx, session)
    for _piece, hook in exts.hooks_for("X13"):
        hook(
            tx,
            session=session,
            role=sess_row["role"],
            generation=spool_generation,
            read_offset=read_offset,
            context_tokens=context_tokens,
            context_window=context_window,
            context_at=context_at,
            neon_replies=tuple(neon_replies),
            wire_refusal=wire_refusal,
            owes_work=owes,
            now=ts,
        )

    return {
        "updated": True,
        "neon_replies_updated": neon_replies_updated,
        "owes_work": owes,
        "ready_stops": ready_stops,
    }


# @beacon[
#   id=engine.state.sessions@report_native_turn_failure,
#   slice_labels=opc-session-lifecycle,opc-opencode-sessions,opc-mail,
#   kind=ast,
#   comment=Thin I-3 attested OpenCode native turn-failure writer: validates session_id, evt_-prefixed event_id, and non-empty body, re-attests open engine='opencode' caller via check_caller inside Store.write('state'), and delegates in one call to messages.emit_turn_failure_notice with key prefix turn-error:<sid>:<event_id> and zero spool CAS or sessions error cache.,
# ]
def report_native_turn_failure(
    tx: Any,
    *,
    session_id: str,
    event_id: str,
    body: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    exts: CoreExtensions | None = None,
) -> list[dict[str, Any]]:
    """Attest an open OpenCode session caller via I-3 and emit turn-failure notices through `messages.emit_turn_failure_notice`."""
    from . import messages

    if not isinstance(session_id, str) or not session_id.strip():
        raise StateRefused("invalid_argument", "session_id must be a non-empty string")
    sid = session_id.strip()
    if (
        not isinstance(event_id, str)
        or not event_id.startswith("evt_")
        or len(event_id) <= 4
        or any(ch.isspace() for ch in event_id)
    ):
        raise StateRefused(
            "invalid_argument",
            f"event_id must start with 'evt_' and contain no whitespace, got {event_id!r}",
        )
    if not isinstance(body, str) or not body.strip():
        raise StateRefused("invalid_argument", "body must be a non-empty string")

    caller_row = check_caller(tx, caller, env)
    if caller_row["id"] != sid:
        raise StateRefused(
            "identity_mismatch",
            f"attested caller {caller_row['id']!r} does not match session_id {sid!r}",
        )
    if caller_row["engine"] != "opencode":
        raise StateRefused(
            "invalid_argument",
            f"report_native_turn_failure admits only engine='opencode', got {caller_row['engine']!r}",
        )
    ts = time.time() if now is None else float(now)
    return messages.emit_turn_failure_notice(
        tx,
        session_id=sid,
        sender=sid,
        event_key_prefix=f"turn-error:{sid}:{event_id}",
        body=body,
        message_id=None,
        now=ts,
        exts=exts,
    )


_CANONICAL_CLAUDE_MODEL_RE = re.compile(r"anthropic/[A-Za-z0-9][A-Za-z0-9._-]*")


# @beacon[
#   id=engine.state.sessions@confirm_model,
#   slice_labels=opc-claude-host-sessions,opc-claude-seats,
#   kind=ast,
#   comment=The one writer of sessions.model (Claude and Neon, once per generation). A Claude value must already be canonical anthropic/<native> (no short form, #variant or [1m]) because adoption and reconnect read it back through native_model_arg; anything else is refused here, so no caller or hand backfill can store a form the readers reject.,
# ]
def confirm_model(tx: Any, *, session: str, generation: int, model: str) -> bool:
    """Write engine-confirmed `sessions.model` once per generation for Claude or Neon (never OpenCode)."""
    if not isinstance(model, str) or not model.strip():
        raise StateRefused("invalid_argument", "model must be a non-empty string")
    row = tx.execute(
        "SELECT engine FROM sessions WHERE id = ? AND generation = ?",
        (session, generation),
    ).fetchone()
    if row is not None and row["engine"] == "claude" and not _CANONICAL_CLAUDE_MODEL_RE.fullmatch(model):
        raise StateRefused(
            "invalid_argument",
            f"a Claude sessions.model must be canonical 'anthropic/<native>', got {model!r}",
        )
    cur = tx.execute(
        """UPDATE sessions
           SET model = ?
           WHERE id = ? AND generation = ?
             AND engine IN ('claude', 'antigravity')
             AND model IS NULL""",
        (model, session, generation),
    )
    return cur.rowcount == 1


def clear_model(tx: Any, *, session: str, generation: int) -> bool:
    """Clear `sessions.model` to NULL on Claude ONLY.

    On Neon (antigravity), `sessions.model` is the generation's immutable setup receipt
    (Dan [ap:JN7YK8], 2026-12-14 16:07:02 EST; Design §3.1:10) and is never nulled by a
    later config_option_update, so this CAS matches strictly `engine = 'claude'`.
    """
    cur = tx.execute(
        "UPDATE sessions SET model = NULL WHERE id = ? AND generation = ? AND engine = 'claude'",
        (session, generation),
    )
    return cur.rowcount == 1


# @beacon[
#   id=engine.state.sessions@record_transcript_path,
#   slice_labels=opc-data-map,opc-neon-host,opc-claude-host-sessions,
#   kind=ast,
#   comment=Sole writer of sessions.transcript_path, one value per session (Design §3.1:25), called by live Claude/Neon hooks and Manager-only declare_transcript_path: records the first reported path while NULL; at the row's current generation accepts a later report that is the same string or, on a mismatch, the same file by os.path.samefile (a login move reports the shared projects store through the new folder's link), never rewriting the stored spelling; returns False for a different or unreadable file or a moved generation.,
# ]
def record_transcript_path(
    tx: Any,
    *,
    session: str,
    generation: int,
    transcript_path: str,
) -> bool:
    """Record the first per-session spelling; accept the same string or file at this generation without rewriting."""
    if not isinstance(transcript_path, str) or not transcript_path.strip():
        raise StateRefused("invalid_argument", "transcript_path must be a non-empty string")
    cur = tx.execute(
        """UPDATE sessions
           SET transcript_path = ?
           WHERE id = ? AND generation = ?
             AND (transcript_path IS NULL OR transcript_path = ?)""",
        (transcript_path, session, generation, transcript_path),
    )
    if cur.rowcount == 1:
        return True
    row = tx.execute("SELECT transcript_path, generation FROM sessions WHERE id = ?", (session,)).fetchone()
    if row is None or row["generation"] != generation:
        return False
    try:
        return os.path.samefile(row["transcript_path"], transcript_path)
    except OSError:
        return False


# @beacon[
#   id=engine.state.sessions@record_drained,
#   slice_labels=opc-data-map,opc-neon-host,opc-seat-lifecycle,
#   kind=ast,
#   comment=Monotonically advances sessions.drained_generation after verified exit, reader EOF and scope-empty proof and releases bound X12 holds; never cleared by next_generation and closes record_output's generation CAS fence.,
# ]
def record_drained(
    tx: Any,
    *,
    session: str,
    generation: int,
    now: float | None = None,
) -> bool:
    """Monotonically advance `sessions.drained_generation` to `generation` and release bound X12 holds."""
    exts = identity.load_extension_fillers()
    check_tx_modules(tx, exts, ("X12",))
    cur = tx.execute(
        """UPDATE sessions
           SET drained_generation = ?
           WHERE id = ? AND (drained_generation IS NULL OR drained_generation < ?)""",
        (generation, session, generation),
    )
    if cur.rowcount != 1:
        return False
    ts = time.time() if now is None else float(now)
    for _piece, hook in exts.hooks_for("X12"):
        hook(
            tx,
            phase="outcome",
            session=session,
            program=None,
            source=None,
            start_key=None,
            engine=None,
            outcome="drained",
            generation=generation,
            now=ts,
        )
    return True


# @beacon[
#   id=engine.state.sessions@declare_socket,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Declares sessions.socket once via CAS WHERE socket IS NULL after check_caller by self or a role:primary holder; validates the AP-ID and invokes no extension hook.,
# ]
def declare_socket(
    tx: Any,
    *,
    session: str,
    socket: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> bool:
    """Declare `sessions.socket` once via CAS `WHERE socket IS NULL` by self or `role:primary`."""
    caller_row = check_caller(tx, caller, env)
    valid_socket = _validate_ap_id(socket, field="socket")
    if tx.execute("SELECT 1 FROM sessions WHERE id = ?", (session,)).fetchone() is None:
        raise StateRefused("no_session_row", f"session {session!r} has no row")
    if caller_row["id"] != session and not holds(tx, caller_row["id"], "role:primary"):
        raise StateRefused(
            "no_authority",
            f"caller {caller_row['id']} may not declare socket for {session!r}",
        )
    cur = tx.execute(
        "UPDATE sessions SET socket = ? WHERE id = ? AND socket IS NULL",
        (valid_socket, session),
    )
    return cur.rowcount == 1


def _guard_session_not_purging(tx: Any, session: str) -> None:
    """Enforce the canonical Room.purge guard for a session metadata declaring act."""
    from ..room import Room

    purge_ans = Room.over(tx.store).purge(session, tx=tx)
    if not purge_ans["ok"] and purge_ans["code"] != "not_found":
        raise StateRefused(purge_ans["code"], purge_ans["message"])
    if purge_ans["ok"]:
        pstate = purge_ans["data"]["state"]
        if pstate == "purged":
            raise StateRefused("session_deleted", f"session {session!r} is deleted")
        if pstate == "deleting":
            raise StateRefused(
                "conflict",
                f"session {session!r} is currently deleting",
                details={"id": session, "purge_state": pstate},
            )


# @beacon[
#   id=engine.state.sessions@declare_program_kind,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Manager-only declaring act for sessions.program_kind (NULL -> freestanding when program is NULL and seat is not program:*): checks role:primary hold and Room.purge guard in Store.write('state'), idempotent on freestanding, refuses session_deleted on purged and conflict on deleting or program-scoped rows.,
# ]
def declare_program_kind(
    tx: Any,
    *,
    session: str,
    program_kind: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Declare `sessions.program_kind` from NULL to `'freestanding'` by `role:primary`."""
    caller_row = check_caller(tx, caller, env)
    if not holds(tx, caller_row["id"], "role:primary"):
        held = caller_row["seat"] if caller_row["holds_seat"] == 1 else "none"
        raise StateRefused(
            "no_authority",
            f"only the Manager declares a session's program_kind; {caller_row['id']} holds {held}",
        )
    if not isinstance(session, str) or not session.strip() or session != session.strip():
        raise StateRefused("invalid_argument", "session must be a non-empty trimmed string")
    if not isinstance(program_kind, str) or program_kind != "freestanding":
        raise StateRefused(
            "invalid_argument",
            f"program_kind must be 'freestanding', got {program_kind!r}",
        )

    row = tx.execute(
        "SELECT program, program_kind, seat FROM sessions WHERE id = ?",
        (session,),
    ).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session!r} has no row")
    _guard_session_not_purging(tx, session)

    if row["program"] is not None:
        raise StateRefused(
            "conflict",
            f"session {session!r} belongs to program {row['program']!r}: cannot declare freestanding",
            details={"id": session, "program": row["program"], "program_kind": row["program_kind"]},
        )
    if isinstance(row["seat"], str) and row["seat"].startswith("program:"):
        raise StateRefused(
            "conflict",
            f"session {session!r} carries program seat {row['seat']!r}: cannot declare freestanding",
            details={"id": session, "seat": row["seat"], "program_kind": row["program_kind"]},
        )
    if row["program_kind"] is not None and row["program_kind"] != "freestanding":
        raise StateRefused(
            "conflict",
            f"program_kind of {session!r} is already recorded as {row['program_kind']!r}: "
            "the declaring act never changes a recorded program_kind",
            details={
                "id": session,
                "program_kind": row["program_kind"],
                "requested_program_kind": "freestanding",
            },
        )
    if row["program_kind"] == "freestanding":
        return {"id": session, "program_kind": "freestanding", "declared": False}

    cur = tx.execute(
        "UPDATE sessions SET program_kind = 'freestanding' WHERE id = ? AND program IS NULL AND program_kind IS NULL",
        (session,),
    )
    return {"id": session, "program_kind": "freestanding", "declared": cur.rowcount == 1}


# @beacon[
#   id=engine.state.sessions@declare_transcript_path,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Manager-only declaring act for sessions.transcript_path on Claude and Antigravity sessions: checks role:primary hold, Room.purge guard, non-symlink regular file, canonical realpath, and exact engine_session_id path proof, then delegates unconditionally to sole writer record_transcript_path (preserving existing spelling and samefile equality; zero duplicate SQL).,
# ]
def declare_transcript_path(
    tx: Any,
    *,
    session: str,
    transcript_path: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Declare `sessions.transcript_path` from NULL by `role:primary`, delegating to `record_transcript_path`."""
    caller_row = check_caller(tx, caller, env)
    if not holds(tx, caller_row["id"], "role:primary"):
        held = caller_row["seat"] if caller_row["holds_seat"] == 1 else "none"
        raise StateRefused(
            "no_authority",
            f"only the Manager declares a session's transcript_path; {caller_row['id']} holds {held}",
        )
    if not isinstance(session, str) or not session.strip() or session != session.strip():
        raise StateRefused("invalid_argument", "session must be a non-empty trimmed string")
    if (
        not isinstance(transcript_path, str)
        or not transcript_path.strip()
        or transcript_path != transcript_path.strip()
        or any(ch in transcript_path for ch in ("\r", "\n", "\0"))
        or not os.path.isabs(transcript_path)
    ):
        raise StateRefused(
            "invalid_argument",
            "transcript_path must be a non-empty trimmed absolute path without control characters",
        )
    raw_path = Path(transcript_path)
    if ".." in raw_path.parts:
        raise StateRefused("invalid_argument", "transcript_path must not contain parent traversal ('..')")
    try:
        raw_st = os.lstat(transcript_path)
    except OSError as err:
        raise StateRefused("invalid_argument", f"transcript_path is not readable on disk: {err}") from None
    if stat.S_ISLNK(raw_st.st_mode) or not stat.S_ISREG(raw_st.st_mode):
        raise StateRefused(
            "invalid_argument",
            f"transcript_path must be a regular non-symlink file: {transcript_path!r}",
        )
    canonical = os.path.realpath(transcript_path)
    try:
        canon_st = os.lstat(canonical)
    except OSError as err:
        raise StateRefused("invalid_argument", f"canonical transcript_path is not readable on disk: {err}") from None
    if stat.S_ISLNK(canon_st.st_mode) or not stat.S_ISREG(canon_st.st_mode):
        raise StateRefused(
            "invalid_argument",
            f"canonical transcript_path must be a regular non-symlink file: {canonical!r}",
        )

    row = tx.execute(
        "SELECT engine, generation, engine_session_id, transcript_path FROM sessions WHERE id = ?",
        (session,),
    ).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session!r} has no row")
    engine = row["engine"]
    if engine not in ("claude", "antigravity"):
        raise StateRefused(
            "invalid_argument",
            f"declare_transcript_path is Claude/Antigravity-only, got engine={engine!r}",
        )
    if row["generation"] is None:
        raise StateRefused("conflict", f"session {session!r} has no recorded generation")
    _guard_session_not_purging(tx, session)

    esid = row["engine_session_id"]
    if (
        not isinstance(esid, str)
        or not esid.strip()
        or esid != esid.strip()
        or esid in (".", "..")
        or "/" in esid
        or "\\" in esid
    ):
        raise StateRefused("conflict", f"engine_session_id is not recorded for session {session!r}")

    canon_path = Path(canonical)
    if engine == "claude":
        if not session.startswith("cc-") or esid != session.removeprefix("cc-"):
            raise StateRefused(
                "conflict",
                f"Claude session {session!r} engine_session_id {esid!r} does not match session id",
            )
        expected_name = f"{esid}.jsonl"
        if canon_path.name != expected_name:
            raise StateRefused(
                "invalid_argument",
                f"Claude transcript filename {canon_path.name!r} does not match {expected_name!r}",
            )
    else:
        expected_tail = ("brain", esid, ".system_generated", "logs", "transcript_full.jsonl")
        if raw_path.parts[-5:] != expected_tail or canon_path.parts[-5:] != expected_tail:
            raise StateRefused(
                "invalid_argument",
                f"Antigravity transcript path must end with brain/{esid}/.system_generated/logs/transcript_full.jsonl",
            )
        # Match history_trim._path_inside_brain_cid: zero symlink components at or inside brain/<esid>/.
        for ancestor in (raw_path.parent, raw_path.parent.parent, raw_path.parent.parent.parent):
            try:
                if stat.S_ISLNK(os.lstat(ancestor).st_mode):
                    raise StateRefused(
                        "invalid_argument",
                        f"Antigravity transcript path must not traverse symlink {str(ancestor)!r} inside brain/{esid}/",
                    )
            except OSError as err:
                raise StateRefused("invalid_argument", f"transcript_path ancestor unreadable: {err}") from None

    stored = row["transcript_path"]
    was_none = stored is None
    ok = record_transcript_path(
        tx,
        session=session,
        generation=int(row["generation"]),
        transcript_path=canonical,
    )
    if not ok:
        raise StateRefused(
            "conflict",
            f"transcript_path for {session!r} is already recorded as {stored!r}: "
            "the declaring act never changes a recorded transcript_path",
            details={"id": session, "transcript_path": stored, "requested_transcript_path": canonical},
        )
    return {
        "id": session,
        "transcript_path": canonical if was_none else stored,
        "declared": was_none,
    }


# @beacon[
#   id=engine.state.sessions@declare_label,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Declare a Manager sub-session label once after self attestation. The running-label partial index supplies label_in_use, stopped rows release the live label, and no extension hook or retired close predicate is involved.,
# ]
def declare_label(
    tx: Any,
    *,
    session: str,
    label: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> bool:
    """Declare `sessions.label` once for `role='manager_sub'` via CAS by self only."""
    caller_row = check_caller(tx, caller, env)
    if not isinstance(label, str) or not label.strip():
        raise StateRefused("invalid_argument", "label must be a non-empty string")
    clean_label = label.strip()
    row = tx.execute(
        "SELECT id, role, label FROM sessions WHERE id = ?",
        (session,),
    ).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session!r} has no row")
    if caller_row["id"] != session:
        raise StateRefused(
            "no_authority",
            f"caller {caller_row['id']} may not declare label for {session!r}",
        )
    if row["role"] != "manager_sub":
        raise StateRefused(
            "no_authority",
            f"declare_label is only admitted for role 'manager_sub', got {row['role']!r}",
        )
    if row["label"] is None and (
        tx.execute(
            f"SELECT 1 FROM sessions WHERE label = ? AND {RUNNING_PREDICATE} AND id != ? LIMIT 1",
            (clean_label, session),
        ).fetchone()
        is not None
    ):
        raise StateRefused("label_in_use", f"open session label {clean_label!r} is already in use")
    try:
        cur = tx.execute(
            "UPDATE sessions SET label = ? WHERE id = ? AND label IS NULL",
            (clean_label, session),
        )
    except sqlite3.IntegrityError as err:
        if "label" in str(err):
            raise StateRefused("label_in_use", f"open session label {clean_label!r} is already in use") from None
        raise
    return cur.rowcount == 1
