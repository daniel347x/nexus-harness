"""Core single-owner writers, I-3 checks, bounded owes_work, and X11 proofs for `sessions` (Destination 2, 2c)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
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
from .schema import ACTIVE_PREDICATE, LOGICAL_OPEN_PREDICATE

_AP_ID_RE = re.compile(r"^\[ap:[A-Za-z0-9]{3,}\]$")
_VALID_ENGINES = frozenset({"claude", "opencode", "antigravity"})
_STANDING_SEATS = frozenset({"role:primary", "role:inbox", "role:desk", "role:allocator"})
_RECOVERABLE_STANDING_SEATS = frozenset({"role:inbox", "role:desk", "role:allocator"})
_VALID_STOP_KINDS = frozenset({"done", "partial", "failed", "halted", "waiting", "handoff"})
_STOP_STANCE_KINDS = frozenset({"done", "halted", "waiting"})
_PARK_REASONS = frozenset({"idle", "everyday"})
# The exact engine turn answers that admit an idle park (spec [ap:8A9S5O] rev 14); every other answer refuses.
_IDLE_TURN: Mapping[str, str] = {"claude": "idle", "antigravity": "no prompt open"}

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
    "close_requested_at",
    "close_requested_by",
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
#   comment=In-transaction caller attestation: resolves session_identity when omitted, checks explicit session_id against env when provided, enforces an open sessions row plus Claude and Neon generation and SHA256 binding verification. Refuses a parked caller (idle or everyday) as caller_parked, like the close flag: a parked session cannot act.,
# ]
def check_caller(
    tx: Any,
    session_id: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Attest a session caller inside `tx`, enforcing open status and Claude/Neon generation+binding."""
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
    if row["close_requested_at"] is not None:
        raise StateRefused("close_requested", f"session {sid!r} has close requested")
    if row["parked_reason"] is not None:
        raise StateRefused("caller_parked", f"session {sid!r} is parked ({row['parked_reason']}); a parked session cannot act")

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
#   id=engine.state.sessions@row_is_closed,
#   slice_labels=opc-data-map,opc-session-lifecycle,opc-seat-lifecycle,opc-room-api,
#   kind=ast,
#   comment=The one stored-row close-semantics helper (spec [ap:8A9S5O] rev 14): closed iff close_requested_at is set or parked_reason = 'everyday'; idle alone is not a close. Room.session_is_closed delegates here, and Core writer guards (seat new_row, OpenCode model switch, messages.drop_body) and routing reads use it.,
# ]
def row_is_closed(row: Mapping[str, Any]) -> bool:
    """True iff the stored row is closed: the close flag is set or it is everyday-parked (idle is still open)."""
    return row["close_requested_at"] is not None or row["parked_reason"] == "everyday"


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
        or caller_row.get("close_requested_at") is not None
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
        "ORDER BY passed_seq ASC"
    )
    if limit is not None:
        passing_rows = tx.execute(f"{sql_passing} LIMIT ?", (session_id, limit)).fetchall()
        rem = limit - len(passing_rows)
        if rem <= 0:
            return list(passing_rows)
        passed_rows = tx.execute(f"{sql_passed} LIMIT ?", (session_id, after_seq, rem)).fetchall()
        return [*passing_rows, *passed_rows]
    return [
        *tx.execute(sql_passing, (session_id,)).fetchall(),
        *tx.execute(sql_passed, (session_id, after_seq)).fetchall(),
    ]


# @beacon[
#   id=engine.state.sessions@owes_work,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Single-source two-probe bounded owes_work predicate shared with Room.session_owes_work and Neon sessions.stop via _owed_messages(limit=1): probes the passing UNIQUE index and idx_messages_owes_work partial index excluding job:oc-base-warm while keeping null-sender carries.,
# ]
def owes_work(tx: Any, session_id: str) -> bool:
    """Return True iff `session_id` has a non-warm `passing` or uncovered `passed` message."""
    sess = tx.execute("SELECT covered_seq FROM sessions WHERE id = ?", (session_id,)).fetchone()
    if sess is None:
        raise StateRefused("no_session_row", f"session {session_id!r} has no row")
    return bool(_owed_messages(tx, session_id, after_seq=int(sess["covered_seq"]), limit=1))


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
        """SELECT engine, generation, model, requested_model, close_requested_at
           FROM sessions WHERE id = ?""",
        (session_id,),
    ).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session_id!r} has no row")
    if row["close_requested_at"] is not None:
        raise StateRefused("close_requested", f"session {session_id!r} has close requested")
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
#   comment=OpenCode pre-effect transaction before native load or fork: verifies X1/X12 tx.modules, requires executable F1 X1 on manager_fork, and runs bound X12 pre_effect before X1 hooks.,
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
    "SELECT id, engine, pid, pid_start, boot_id, close_requested_at, parked_reason "
    "FROM sessions INDEXED BY idx_sessions_daily_counted "
    "WHERE started_by_job = 'job:oc-engine-daily' "
    f"AND (({ACTIVE_PREDICATE}) "
    "OR (engine IN ('claude', 'antigravity') "
    "AND (drained_generation IS NULL OR generation IS NULL OR drained_generation < generation))) "
    "ORDER BY id"
)


# @beacon[
#   id=engine.state.sessions@start,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Core sessions.start writer (44 core cols incl. D-3 cwd/effort and stop_note, which must be None and is inserted NULL; rejects 7 F1/F3 piece cols incl. row in core_row and forwards start_args to bound X1 gate/record hooks across all 3 engines): validates Claude/Neon absolute cwd + required canonical effort and OpenCode optional canonical effort (null when unrecorded/variantless; generation/boot_id/binding_sha256/run_dir/cwd null on OpenCode), attests caller_check (with optional atomic require_seat hold) or started_by_job via attested_job_start / attested_peer, checks X1/X12/X6 tx.modules, requires F1 X1 via Rule 7 on Claude/manager_fork, runs D-2 X11, bounded I-16 daily_session_counted concurrency admission via partial index idx_sessions_daily_counted (open rows on any engine refuse without /proc; close-requested undrained Claude/Neon rows honor Design §3.1:38 boot-change proof for pid/pid_start IS NULL via process._read_boot_id and otherwise require I-9 process.read_process == gone), and bound X12(generation)/X1(start_key) gates, and handles OpenCode post_create_refusal_mode closed row + X6 + X12(start_key). Label uniqueness is logical-open (idle keeps its label); the daily-counted open arm is the active predicate, and a parked undrained Claude/Neon daily row takes the process-gone proof.,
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
    """Insert a new core `sessions` row inside `tx`.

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
        "close_requested_at",
        "close_requested_by",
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
        ):
            raise StateRefused(
                "act_not_listed",
                f"{attested_peer} does not list 'scheduled_start' or 'standing_recover'",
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
        ):
            raise StateRefused(
                "act_not_listed",
                f"job:{bare_unit} does not list 'scheduled_start' or 'standing_recover'",
            )
        if core_row.get("parent") is not None:
            raise StateRefused("invalid_argument", "listed-job start requires parent to be None")
        started_by_job = f"job:{bare_unit}"

    # Rule 7: F1 X1 for Claude/manager_fork.
    start_reqs: list[tuple[str, str]] = []
    if engine == "claude" or role == "manager_fork":
        start_reqs.append(("F1", "X1"))
    exts = _load_extensions_requiring_all(start_reqs)
    check_tx_modules(tx, exts, ("X1", "X12", "X6"))

    label = core_row.get("label")
    if label is not None:
        if not isinstance(label, str) or not label.strip():
            raise StateRefused("invalid_argument", "label must be a non-empty string when given")
        if (
            tx.execute(
                f"SELECT 1 FROM sessions WHERE label = ? AND {LOGICAL_OPEN_PREDICATE} LIMIT 1",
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
                if drow["close_requested_at"] is None and drow["parked_reason"] is None:
                    raise StateRefused(
                        "daily_session_counted",
                        f"daily session {drow['id']} is open",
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
                            f"daily session {drow['id']} is closed or parked but {proc_state}",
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
                    started_at, started_by_job, close_requested_at, close_requested_by,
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
                    close_at,
                    close_by,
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
            for _piece, hook in exts.hooks_for("X6"):
                hook(tx, session=sid, closer=closer, door=None, now=ts)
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
                "close_requested_at": ts,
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
#   comment=Records canonical requested Claude effort after a successful native reply through Store.write('state'); the current generation and unclosed Claude row must match the CAS or requested_effort_conflict is raised.,
# ]
def record_requested_effort(store: Any, session_id: str, generation: int, effort: str) -> None:
    """Record the current requested effort, not proof of execution or a history of earlier calls."""
    import model_catalog

    efforts = model_catalog.canonical_efforts()
    if not isinstance(effort, str) or effort not in efforts:
        raise StateRefused("invalid_argument", f"Claude effort must be in {efforts}, got {effort!r}")
    with store.write("state") as tx:
        cur = tx.execute(
            """UPDATE sessions SET effort = ?
               WHERE id = ? AND generation = ? AND engine = 'claude' AND close_requested_at IS NULL""",
            (effort, session_id, generation),
        )
        if cur.rowcount == 0:
            raise StateRefused(
                "requested_effort_conflict",
                f"requested effort not recorded: session {session_id!r} generation {generation!r} "
                "is no longer an unclosed Claude generation",
            )


# @beacon[
#   id=engine.state.sessions@begin_opencode_model_switch,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=OpenCode two-tx model switch Tx1: validates OpenCode and unclosed row, checks core X11 admission, and clears requested_* and effort to NULL before HTTP with zero witness or journal. Refuses a closed row through sessions.row_is_closed (flag or everyday); an idle row stays eligible, and the clear CAS matches the logical-open predicate.,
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
    if row_is_closed(row):
        raise StateRefused("close_requested", f"session {session!r} is closed")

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
           WHERE id = ? AND engine = 'opencode' AND {LOGICAL_OPEN_PREDICATE}""",
        (session,),
    )
    return {"cleared": cur.rowcount == 1}


# @beacon[
#   id=engine.state.sessions@complete_opencode_model_switch,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=OpenCode two-tx model switch Tx2: writes requested_* and validated canonical effort (or NULL) strictly on 2xx succeeded=True for an unclosed OpenCode session, leaving NULL on any failure. The CAS matches the logical-open predicate, so a closed (flag or everyday) row is never updated; idle stays eligible.,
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
    """Tx2 of OpenCode model switch: record `requested_*` and validated canonical `effort` on 2xx, else keep NULL."""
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
           WHERE id = ? AND engine = 'opencode' AND {LOGICAL_OPEN_PREDICATE}""",
        (requested_model, requested_ladder, requested_rung, effort, session),
    )
    return {"updated": cur.rowcount == 1}


def _close_session_attested(
    tx: Any,
    *,
    session: str,
    actor: str,
    door: str | None = None,
    now: float | None = None,
    exts: CoreExtensions | None = None,
    require_started_by_job: str | None = None,
) -> dict[str, Any]:
    loaded_exts = identity.load_extension_fillers() if exts is None else exts
    check_tx_modules(tx, loaded_exts, ("X6",))

    row = tx.execute(
        "SELECT close_requested_at FROM sessions WHERE id = ?",
        (session,),
    ).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session!r} has no row")

    ts = time.time() if now is None else float(now)
    if require_started_by_job is not None:
        cur = tx.execute(
            """UPDATE sessions
               SET close_requested_at = ?, close_requested_by = ?
               WHERE id = ? AND close_requested_at IS NULL AND started_by_job = ?""",
            (ts, actor, session, require_started_by_job),
        )
    else:
        cur = tx.execute(
            """UPDATE sessions
               SET close_requested_at = ?, close_requested_by = ?
               WHERE id = ? AND close_requested_at IS NULL""",
            (ts, actor, session),
        )

    if cur.rowcount == 0:
        existing = tx.execute(
            "SELECT close_requested_at FROM sessions WHERE id = ?",
            (session,),
        ).fetchone()
        return {"close_requested_at": existing["close_requested_at"], "changed": False}

    app_door = door if actor.startswith("app:") else None
    for _piece, hook in loaded_exts.hooks_for("X6"):
        hook(tx, session=session, closer=actor, door=app_door, now=ts)
    return {"close_requested_at": ts, "changed": True}


# @beacon[
#   id=engine.state.sessions@close_failed_start,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Claude-host close of its own failed new start (U1): fail-closed before_process_ran=False writes close_requested_by='claude-host' once + bound X6 with zero X12 release (never inspecting pid IS NULL); only explicit before_process_ran=True checks X6/X12 tx.modules and emits X12(outcome='failed_start') when changed.,
# ]
def close_failed_start(
    tx: Any,
    *,
    session: str,
    before_process_ran: bool = False,
    now: float | None = None,
) -> float:
    """Close a failed new start as `'claude-host'` once; emit X12 `failed_start` ONLY when `before_process_ran is True`."""
    if not isinstance(before_process_ran, bool):
        raise StateRefused(
            "invalid_argument",
            f"before_process_ran must be a bool, got {before_process_ran!r}",
        )
    if not before_process_ran:
        res = _close_session_attested(tx, session=session, actor="claude-host", door=None, now=now)
        return float(res["close_requested_at"])
    exts = identity.load_extension_fillers()
    check_tx_modules(tx, exts, ("X6", "X12"))
    res = _close_session_attested(tx, session=session, actor="claude-host", door=None, now=now, exts=exts)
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
                now=res["close_requested_at"],
            )
    return float(res["close_requested_at"])


def _holder_cannot_act(
    holder: Mapping[str, Any] | None,
    expect_holder_generation: int | None,
) -> bool:
    if holder is None:
        return True
    if row_is_closed(holder):
        return True
    if holder["parked_reason"] == "idle":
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
#   comment=Core seating CAS: checks all 6 authority cases in tx (case 2 on program:P uses unified caller_can_seat_program_case2 admitting role:primary, role:desk Option 3A, attested open non-legacy desk-run via active_desk_run, or role:allocator on gone/closing holder while standing role:* seats stay unchanged; case 3 requires attested caller via check_caller so caller_actor is None strictly in case 4; case 6 is the attested App's new_manager act binding role:primary over any holder the CAS names, caller app:oc-manager-app), program_mismatch, close_requested, core X11, X2/X12/X6 tx.modules, and X12 session_fence; bounded O(log N) seat_number; inserts first_input; carries uncovered seat-addressed passed messages; emits gone: ring or OpenCode superseded return; optional handoff_close_outgoing -> X6 (admitting attested active desk-run and role:desk on program:* only); and bound X2 receiving caller=caller_actor. The Claude/Neon program-seat ring it emits (key gone:<seat>:<session>, wake gone:<session>, to role:inbox) is returned by programs._seal_attested, not by everyday park. The new_row guard refuses a closed row through sessions.row_is_closed (flag or everyday); _holder_cannot_act treats everyday as closed and never treats an idle-parked holder as gone.,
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
    now: float | None = None,
) -> dict[str, Any]:
    """Seat `session` into `seat` in one atomic CAS transaction (Design §3.5)."""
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
    if row_is_closed(new_row):
        raise StateRefused("close_requested", f"new holder session {session!r} is closed")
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
                if _holder_cannot_act(current_holder, expect_holder_generation):
                    case_num = 5
                    caller_actor = "job:oc-standing-recover"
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
            current_holder, expect_holder_generation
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
    check_tx_modules(tx, exts, ("X2", "X12", "X6"))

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

    if handoff_close_outgoing:
        assert expect_holder is not None and caller_actor is not None
        _close_session_attested(
            tx,
            session=expect_holder,
            actor=caller_actor,
            door=None,
            now=ts,
            exts=exts,
        )

    for _piece, hook in exts.hooks_for("X2"):
        hook(tx, seat=seat, session=session, previous=expect_holder, case=case_num, caller=caller_actor, now=ts)

    return {
        "seat_number": seat_number,
        "previous": expect_holder,
        "carries": carry_rows,
        "seat_input": first_msg["id"],
        "gone_ring_id": gone_ring_id,
    }


# @beacon[
#   id=engine.state.sessions@stop,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Core stop returns covered_seq/changed/closes/seal after the no-timeout Room passing wait. Inside the existing covering CAS, atomically persist normalized optional stance_note as current sessions.stop_note for every session, clearing on omission; already-covered retries remain total no-ops. Preserve caller/generation fencing, Neon waiting_mail_pending full rollback, lead stance, next-pause notice, quick auto-seal, close_on_done and ordered X5/X6/X7 hooks (X5 carrying pre-CAS previous_covered_seq). A held lead's kind=done writes programs.stance=done and inserts stop-done to role:inbox; F6 X14 paces that notice to the next role:inbox tick because it is not a ring. A closing stop (--close, or --done with close_on_done=1) is an everyday park through the sole park writer (X22, flag unset), skipped when the quick-lead seal already sealed; closes lists the caller only when that park changed. After park and before X5, a closing kind=done held lead that did not seal returns its waiting program-seat gone ring as session_closed in this same transaction; X22 does not return that ring, and quick seal keeps programs._seal_attested's sealed return.,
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
    """Record coverage and outcome atomically, discharging a closing lead's done ring after park.

    Preserve the current last-stop note, quick seal's ring return, and total no-op covered retries.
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
        previous_covered_seq = int(caller_row["covered_seq"])
        if previous_covered_seq >= msg["passed_seq"]:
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
                   WHERE id = ? AND close_requested_at IS NULL AND covered_seq < ? AND generation = ?""",
                (msg["passed_seq"], kind, ts, eff_stop_note, caller, msg["passed_seq"], caller_row["generation"]),
            )
        else:
            cur = tx.execute(
                """UPDATE sessions
                   SET covered_seq = ?, stop_kind = ?, stopped_at = ?, stop_note = ?
                   WHERE id = ? AND close_requested_at IS NULL AND covered_seq < ?""",
                (msg["passed_seq"], kind, ts, eff_stop_note, caller, msg["passed_seq"]),
            )
        if cur.rowcount == 0:
            latest = tx.execute("SELECT covered_seq FROM sessions WHERE id = ?", (caller,)).fetchone()
            return {
                "covered_seq": latest["covered_seq"],
                "changed": False,
                "closes": [],
                "seal": None,
            }

        exts = identity.load_extension_fillers()
        closing_self = bool(close or (kind == "done" and caller_row["close_on_done"] == 1))
        stop_ifaces = ("X5", "X6", "X7", "X22") if kind == "done" else (("X5", "X22") if closing_self else ("X5",))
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
                owed = _owed_messages(tx, caller, after_seq=int(msg["passed_seq"]))
                addresses = [caller]
                if caller_row["holds_seat"] == 1 and isinstance(caller_seat, str) and caller_seat:
                    addresses.append(caller_seat)
                pending = messages.due_waiting_messages(
                    tx,
                    addresses,
                    now=ts,
                    kinds=("steer", "ask", "answer", "carry"),
                    exclude_warm=True,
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
            )

        # 4. Own close (--close or close_on_done=1 at --done) is an everyday park, committed before the engine stop;
        # skipped when Step 3 sealed (the seal wrote the flag, and park refuses a flagged row).
        own_park: dict[str, Any] | None = None
        sealed_in_step_3 = seal_answer is not None and bool(seal_answer["sealed"])
        if closing_self and not sealed_in_step_3:
            own_park = _park_attested(tx, session=caller, reason="everyday", actor=caller, exts=exts, now=ts)

        # This done notice replaces the program-seat gone notice; other close doors still need their ring.
        if kind == "done" and closing_self and held_program is not None and not sealed_in_step_3:
            tx.execute(
                "UPDATE messages SET state = 'returned', returned_why = 'session_closed' "
                "WHERE key = ? AND state = 'waiting'",
                (f"gone:{caller_seat}:{caller}",),
            )

        # 5. X5 last so F5 R35b-2 sees close_requested_at and F8 CH-W sees holds_seat == 0 on sealing stops.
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
        }


# @beacon[
#   id=engine.state.sessions@request_close,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Core close writer: enforces failed_start_by_host 'claude-host', attested app:* or listed job:* (started_by_job match for 'close'), CH-CUT sole cutoff evaluator (seat_cutoff=True for attested job:oc-seat-cutoff act 'seat_cutoff_close' with seat_roles.seat_cutoff_seconds() >= 3600, Cohort A requiring F5 X19 + idx_messages_owes_work, Cohort B desk-run), or check_caller session + optional expect_seat CAS, once-only close_requested_at/by, and X6. purge_sweep=True explicitly admits attested job:oc-history-sweep listing act purge_sweep for a target whose stored parked_reason is 'everyday', read in this transaction, without generic act close or started_by_job equality.,
# ]
def request_close(
    tx: Any,
    *,
    session: str,
    by: str | None = None,
    expect_seat: str | None = None,
    door: str | None = None,
    env: Mapping[str, Any] | None = None,
    failed_start_by_host: bool = False,
    attested_actor: bool = False,
    seat_cutoff: bool = False,
    purge_sweep: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """Request close on `session` under core close actors, CH-CUT (`seat_cutoff=True`), or the History sweep's explicit
    `purge_sweep` admission of an everyday-parked target, plus optional `expect_seat`."""
    if purge_sweep and (not attested_actor or seat_cutoff or failed_start_by_host or expect_seat is not None):
        raise StateRefused(
            "invalid_argument",
            "purge_sweep=True requires attested_actor=True and combines with no other close form",
        )
    if seat_cutoff:
        if not attested_actor:
            raise StateRefused("invalid_argument", "seat_cutoff=True requires attested_actor=True")
        if failed_start_by_host:
            raise StateRefused("invalid_argument", "seat_cutoff=True cannot combine with failed_start_by_host=True")
        if expect_seat is not None:
            raise StateRefused("invalid_argument", "seat_cutoff=True cannot combine with expect_seat")

        try:
            unit_kind, bare_unit = identity.attested_unit(environ=env)
            actors = identity.load_non_session_actors()
        except IdentityRefused as err:
            raise StateRefused(err.code, err.message) from None
        if (unit_kind, bare_unit) != ("job", "oc-seat-cutoff"):
            raise StateRefused(
                "no_authority",
                f"only job:oc-seat-cutoff may invoke seat_cutoff close, got {unit_kind}:{bare_unit}",
            )
        actor_row = actors.get("oc-seat-cutoff.service")
        if actor_row is None or "seat_cutoff_close" not in actor_row["acts"]:
            raise StateRefused(
                "act_not_listed",
                "job:oc-seat-cutoff does not list act 'seat_cutoff_close' in config/field_ownership.toml",
            )

        import seat_roles

        try:
            cutoff_s = seat_roles.seat_cutoff_seconds()
        except seat_roles.InvalidSeatRolesConfig as err:
            raise StateRefused("seat_cutoff_unconfigured", str(err)) from None

        target = tx.execute(
            """SELECT id, role, seat, holds_seat, covered_seq, started_at, stopped_at, close_requested_at
               FROM sessions WHERE id = ?""",
            (session,),
        ).fetchone()
        if target is None:
            raise StateRefused("no_session_row", f"session {session!r} has no row")
        if target["close_requested_at"] is not None:
            raise StateRefused("already_closed", f"session {session!r} already has close requested")

        passing = tx.execute(
            """SELECT 1 FROM messages
               WHERE passed_to = ? AND state = 'passing'
                 AND (sender IS NULL OR sender != 'job:oc-base-warm')
               LIMIT 1""",
            (session,),
        ).fetchone()
        if passing is not None:
            raise StateRefused("passing_claim_in_flight", f"session {session!r} has a passing claim in flight")

        ts = time.time() if now is None else float(now)
        if target["holds_seat"] == 1 and target["seat"] in _RECOVERABLE_STANDING_SEATS:
            exts = _load_extensions_requiring("F5", "X19")
            check_tx_modules(tx, exts, ("X6", "X19"))
            oldest = tx.execute(
                """SELECT id, passed_at FROM messages
                   WHERE passed_to = ? AND state = 'passed'
                     AND (sender IS NULL OR sender != 'job:oc-base-warm')
                     AND passed_seq > ?
                   ORDER BY passed_seq ASC
                   LIMIT 1""",
                (session, target["covered_seq"]),
            ).fetchone()
            if oldest is None:
                raise StateRefused("no_uncovered_work", f"session {session!r} has no uncovered passed work")
            stamps = [float(v) for v in (oldest["passed_at"], target["stopped_at"]) if v is not None]
            if not stamps:
                raise StateRefused("cutoff_not_elapsed", f"session {session!r} has no recorded activity timestamp")
            latest = max(stamps)
            if (ts - latest) < cutoff_s:
                raise StateRefused(
                    "cutoff_not_elapsed",
                    f"session {session!r} latest activity {latest} is within {cutoff_s}s of {ts}",
                )
            for _piece, hook in exts.hooks_for("X19"):
                hook(tx, session_id=session, seat=target["seat"], now=ts, cutoff_s=cutoff_s)
        elif target["role"] == "desk-run" and target["holds_seat"] == 0:
            exts = identity.load_extension_fillers()
            check_tx_modules(tx, exts, ("X6",))
            if target["started_at"] is None or (ts - float(target["started_at"])) < cutoff_s:
                raise StateRefused(
                    "cutoff_not_elapsed",
                    f"desk-run {session!r} started_at={target['started_at']!r} is within {cutoff_s}s of {ts}",
                )
        else:
            raise StateRefused(
                "not_in_cutoff_cohort",
                f"session {session!r} (role={target['role']!r}, seat={target['seat']!r}, "
                f"holds_seat={target['holds_seat']}) is not in CH-CUT Cohort A or B",
            )

        return _close_session_attested(
            tx,
            session=session,
            actor="job:oc-seat-cutoff",
            door=None,
            now=ts,
            exts=exts,
        )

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
        if purge_sweep:
            if (unit_kind, bare_unit) != ("job", "oc-history-sweep"):
                raise StateRefused(
                    "no_authority",
                    f"only job:oc-history-sweep may close under purge_sweep, got {unit_kind}:{bare_unit}",
                )
            if actor_row is None or "purge_sweep" not in actor_row["acts"]:
                raise StateRefused(
                    "act_not_listed",
                    "job:oc-history-sweep does not list act 'purge_sweep' in config/field_ownership.toml",
                )
            # The target's stored reason, read in this transaction, is the admission (never the sweep's pre-selection).
            swept = tx.execute("SELECT parked_reason FROM sessions WHERE id = ?", (session,)).fetchone()
            if swept is None:
                raise StateRefused("no_session_row", f"session {session!r} has no row")
            if swept["parked_reason"] != "everyday":
                raise StateRefused(
                    "not_parked_everyday",
                    f"purge_sweep admits only an everyday-parked target; {session!r} has parked_reason={swept['parked_reason']!r}",
                )
            return _close_session_attested(
                tx, session=session, actor="job:oc-history-sweep", door=None, now=now
            )
        if actor_row is None or "close" not in actor_row["acts"]:
            raise StateRefused(
                "act_not_listed",
                f"{unit_kind}:{bare_unit} does not list act 'close' in config/field_ownership.toml",
            )
        actor = f"{unit_kind}:{bare_unit}"
        if unit_kind == "app":
            actor_door = door
        elif unit_kind == "job":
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
        else:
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

    return _close_session_attested(
        tx,
        session=session,
        actor=actor,
        door=actor_door,
        now=now,
        require_started_by_job=require_started_by_job,
    )


# @beacon[
#   id=engine.state.sessions@park_stop_owed,
#   slice_labels=opc-data-map,opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=The committed-park progress trigger on stored facts only: a parked Claude/Neon row owes a stop retry until drained_generation reaches parked_generation; a parked OpenCode row always offers its interrupt, whose own answer says whether a turn was live. Never a timer, liveness guess or park rewrite.,
# ]
def park_stop_owed(row: Mapping[str, Any]) -> bool:
    """True iff a parked row's stop is not yet proved finished, so the same attested door retries the existing stop."""
    if row["parked_reason"] is None:
        return False
    if row["engine"] == "opencode":
        return True
    drained = row["drained_generation"]
    return drained is None or drained < row["parked_generation"]


def _park_answer(row: Mapping[str, Any], *, changed: bool, previous: str | None) -> dict[str, Any]:
    return {
        "session": row["id"],
        "reason": row["parked_reason"],
        "previous_reason": previous,
        "changed": changed,
        "parked_at": row["parked_at"],
        "parked_generation": row["parked_generation"],
        "stop_owed": park_stop_owed(row),
    }


def _require_idle_park_proof(tx: Any, row: Mapping[str, Any], idle_reader: Any, now: float) -> None:
    """In-transaction idle eligibility: no owed work, waiting ring, warm retention, stand-down, message or live turn."""
    sid = row["id"]
    if idle_reader is None:
        raise StateRefused("invalid_argument", "an idle park requires the bound idle reader (Room.idle_park_reader)")
    if owes_work(tx, sid):
        raise StateRefused("owes_work", f"session {sid!r} owes work; an idle park is refused")
    addresses = [sid]
    if row["holds_seat"] == 1 and isinstance(row["seat"], str) and row["seat"]:
        addresses.append(row["seat"])
    marks = ", ".join("?" for _ in addresses)
    ring = tx.execute(
        f'SELECT id FROM messages WHERE "to" IN ({marks}) AND state = \'waiting\' AND kind = \'ring\' ORDER BY id LIMIT 1',
        addresses,
    ).fetchone()
    if ring is not None:
        raise StateRefused("waiting_ring", f"session {sid!r} has waiting ring M-{ring['id']}; an idle park is refused")
    if idle_reader.warm_retained(tx, sid, now):
        raise StateRefused("warm_base_retained", f"session {sid!r} is a retained warm base; an idle park is refused")
    if idle_reader.stood_down(tx, row):
        raise StateRefused("stood_down", f"session {sid!r} is being stood down; an idle park is refused")
    want = _IDLE_TURN.get(row["engine"])
    proc_state = read_process(row["pid"], row["pid_start"], row["boot_id"]) if want is not None else "not known"
    if want is None or proc_state != "alive":
        raise StateRefused(
            "idle_turn_not_proved",
            f"session {sid!r} ({row['engine']}, process {proc_state}) has no exact idle-turn proof",
        )
    in_flight = tx.execute(
        "SELECT id FROM messages WHERE passed_to = ? AND generation = ? AND state IN ('passing', 'not known') LIMIT 1",
        (sid, row["generation"]),
    ).fetchone()
    turn = idle_reader.turn(tx, row, proc_state) if in_flight is None else "not known"
    if turn != want:
        raise StateRefused(
            "idle_turn_not_proved",
            f"session {sid!r} turn is {turn!r}, not exactly {want!r}; an idle park is refused",
        )


def _park_attested(
    tx: Any,
    *,
    session: str,
    reason: str,
    actor: str,
    idle_reader: Any = None,
    exts: CoreExtensions | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Sole writer of the park columns, after the caller's admission (sessions.park, or sessions.stop's own close)."""
    if reason not in _PARK_REASONS:
        raise StateRefused("invalid_argument", f"park reason must be 'idle' or 'everyday', got {reason!r}")
    row = tx.execute("SELECT * FROM sessions WHERE id = ?", (session,)).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session!r} has no row")
    if row["close_requested_at"] is not None:
        raise StateRefused("close_requested", f"session {session!r} has close requested; park never touches the flag")
    previous = row["parked_reason"]
    if previous == reason:
        return _park_answer(row, changed=False, previous=previous)
    if previous == "everyday":
        raise StateRefused("park_reason_downgrade", f"session {session!r} is everyday-parked; it cannot become idle")
    ts = time.time() if now is None else float(now)
    loaded_exts: CoreExtensions | None = None
    if reason == "idle":
        _require_idle_park_proof(tx, row, idle_reader, ts)
    else:
        loaded_exts = identity.load_extension_fillers() if exts is None else exts
        check_tx_modules(tx, loaded_exts, ("X22",))
    parked_generation = None if row["engine"] == "opencode" else row["generation"]
    cur = tx.execute(
        """UPDATE sessions SET parked_reason = ?, parked_generation = ?, parked_at = ?
           WHERE id = ? AND close_requested_at IS NULL AND parked_reason IS ?""",
        (reason, parked_generation, ts, session, previous),
    )
    if cur.rowcount != 1:
        raise StateRefused("park_moved", f"session {session!r} changed under the park transaction")
    if loaded_exts is not None:
        for _piece, hook in loaded_exts.hooks_for("X22"):
            hook(tx, session=session, parker=actor, now=ts)
    fresh = tx.execute("SELECT * FROM sessions WHERE id = ?", (session,)).fetchone()
    return _park_answer(fresh, changed=True, previous=previous)


# @beacon[
#   id=engine.state.sessions@park,
#   slice_labels=opc-data-map,opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=Sole park writer (spec [ap:8A9S5O] rev 14), committed at the act before any wait or engine stop. Everyday admits a session caller (I-3) or an attested unit listing 'close': app units through their existing Dan door, job units only for matching started_by_job, other kinds refused, as in request_close. Idle admits an attested unit listing 'idle_park'; refuses a set close flag and never clears it. Same reason is idempotent with no rewrite; idle -> everyday overwrites reason and parked_at; everyday -> idle is refused. Idle re-checks owed work, waiting rings to the session or held seat, warm retention, stand-down, in-flight messages and the exact bound idle-turn proof (Claude 'idle', Neon 'no prompt open'). Everyday then calls the F5-only X22 routing-close hook. Returns stop_owed from park_stop_owed so the door retries the existing stop.,
# ]
def park(
    tx: Any,
    *,
    session: str,
    reason: str,
    by: str | None = None,
    env: Mapping[str, Any] | None = None,
    attested_actor: bool = False,
    idle_reader: Any = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Park idle under idle_park, or everyday under request_close's actor kinds and job ownership.

    The everyday App caller keeps its existing Dan-door admission in oc_seat.park_session, as in close_session.
    """
    if reason not in _PARK_REASONS:
        raise StateRefused("invalid_argument", f"park reason must be 'idle' or 'everyday', got {reason!r}")
    if attested_actor:
        try:
            unit_kind, bare_unit = identity.attested_unit(environ=env)
            actors = identity.load_non_session_actors()
        except IdentityRefused as err:
            raise StateRefused(err.code, err.message) from None
        act = "idle_park" if reason == "idle" else "close"
        actor_row = actors.get(f"{bare_unit}.service")
        if actor_row is None or act not in actor_row["acts"]:
            raise StateRefused(
                "act_not_listed",
                f"{unit_kind}:{bare_unit} does not list act {act!r} in config/field_ownership.toml",
            )
        actor = f"{unit_kind}:{bare_unit}"
        if reason == "everyday":
            if unit_kind == "app":
                pass  # The existing App close door admits Dan door 1 or 2 before calling Core.
            elif unit_kind == "job":
                target_row = tx.execute("SELECT started_by_job FROM sessions WHERE id = ?", (session,)).fetchone()
                if target_row is None:
                    raise StateRefused("no_session_row", f"session {session!r} has no row")
                if target_row["started_by_job"] != actor:
                    raise StateRefused(
                        "no_authority",
                        f"{actor} may close only sessions with started_by_job={actor!r}, got {target_row['started_by_job']!r}",
                    )
            else:
                raise StateRefused("no_authority", f"unsupported attested actor kind {unit_kind!r}")
    else:
        if reason == "idle":
            raise StateRefused("no_authority", "an idle park is admitted only for an attested unit listing 'idle_park'")
        actor = check_caller(tx, by, env)["id"]
    return _park_attested(tx, session=session, reason=reason, actor=actor, idle_reader=idle_reader, now=now)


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
#   id=engine.state.sessions@unpark,
#   slice_labels=opc-data-map,opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=Sole park clear (spec [ap:8A9S5O] rev 14): refuses a set close flag and never clears it; while the row is still parked runs bound X1(phase='gate', mode='resume') with the stored role/parent/program/seat, start_key=None and generation None (OpenCode, Store.write(resume_write_modules())) or the advancing generation (Claude/Neon, only inside sessions.next_generation), so F1/F3 active counts exclude the target; only then clears the three park columns. No X12 birth gate, no generation or birth-column write; a refusal rolls back the clear.,
# ]
def unpark(
    tx: Any,
    *,
    session: str,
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
    """Clear the park on `session` after the resume-from-parked cap gates admit it; a no-op when not parked."""
    row = tx.execute("SELECT * FROM sessions WHERE id = ?", (session,)).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session!r} has no row")
    if row["close_requested_at"] is not None:
        raise StateRefused("close_requested", f"session {session!r} has close requested; unpark never clears the flag")
    previous = row["parked_reason"]
    if previous is None:
        return {"session": session, "changed": False, "previous_reason": None}
    if row["engine"] == "opencode":
        if generation is not None:
            raise StateRefused("invalid_argument", "OpenCode unpark is not a generation advance; pass generation=None")
    elif isinstance(generation, bool) or not isinstance(generation, int):
        raise StateRefused(
            "invalid_argument",
            "Claude/Neon unpark runs inside sessions.next_generation with the advancing generation",
        )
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
    cur = tx.execute(
        """UPDATE sessions SET parked_reason = NULL, parked_generation = NULL, parked_at = NULL
           WHERE id = ? AND close_requested_at IS NULL AND parked_reason IS ?""",
        (session, previous),
    )
    if cur.rowcount != 1:
        raise StateRefused("park_moved", f"session {session!r} changed under the unpark transaction")
    return {"session": session, "changed": True, "previous_reason": previous}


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
#   comment=Single-source recovery work evaluator (CH-R; shared with Room.recovery_work and sessions.next_generation): checks owes_work first ('owed'), then messages.due_waiting_messages(..., limit=1) over [session_id] plus held non-standing seat (program:[ap:P] or role:primary, excluding job:oc-base-warm while keeping NULL sender) returning {'status': 'owed'|'due'|'none', 'message_id': int|None}. An idle-parked holder of a recoverable standing seat also adds its held seat address (CH-R crash recovery unchanged for unparked rows).,
# ]
def recovery_work(
    tx: Any,
    session_id: str,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Evaluate whether `session_id` has owed or due recovery work on core facts only."""
    from . import messages

    row = tx.execute("SELECT id, seat, holds_seat, parked_reason FROM sessions WHERE id = ?", (session_id,)).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session_id!r} has no row")
    if owes_work(tx, session_id):
        return {"status": "owed", "message_id": None}
    addresses = [session_id]
    seat_val = row["seat"]
    if row["holds_seat"] == 1 and seat_val is not None and (
        seat_val not in _RECOVERABLE_STANDING_SEATS or row["parked_reason"] == "idle"
    ):
        addresses.append(seat_val)
    ts = time.time() if now is None else float(now)
    due = messages.due_waiting_messages(tx, addresses, now=ts, exclude_warm=True, limit=1)
    if due:
        return {"status": "due", "message_id": int(due[0]["id"])}
    return {"status": "none", "message_id": None}


# @beacon[
#   id=engine.state.sessions@next_generation,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Core host generation-advance CAS (D-2 & D-3): enforces X1/X20 tx.modules, drain/boot proof, sessions.model default, D-2 requested_model-only X11, non-null absolute cwd (cwd_not_recorded) and effective canonical effort (effort_not_recorded; forbids model/effort overrides on job:oc-session-recover) before UPDATE sessions, updates effort only when explicitly supplied, passes start_args to X1(mode='resume') without mutating row in Core or F1, and returns {session, generation, carries, requested_model, cwd, effort, run_dir}. Recovery refuses an everyday-parked row (parked_everyday) and admits an idle-parked held standing seat; a parked row's X1 resume gate runs through sessions.unpark while still parked, which clears the park in this same transaction before the generation CAS. The crash-recovery peer (X20 gate, X1-record recovered_generations) is passed only for an unparked row: an idle wake is not a crash recovery.,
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
    current_boot_id: str | None = None,
    preflight: Mapping[str, Any] | None = None,
    start_args: Mapping[str, Any] | None = None,
    catalog: Mapping[str, Any] | None = None,
    attested_peer: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Advance a Claude or Neon session to `expected_generation + 1` inside `tx`."""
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
    if row["close_requested_at"] is not None:
        raise StateRefused("close_requested", f"session {session!r} has close requested")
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
    if is_recovery:
        if any(v is not None for v in (requested_model, requested_ladder, requested_rung, effort)):
            raise StateRefused(
                "invalid_argument",
                "recovery next_generation forbids requested_model, requested_ladder, requested_rung, and effort overrides",
            )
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
        if not is_drained and not ended_on_later_boot:
            raise StateRefused(
                "generation_end_not_known",
                f"generation {expected_generation} of {session!r} is neither drained nor proved ended on a later boot",
            )
        if row["parked_reason"] == "everyday":
            raise StateRefused(
                "parked_everyday",
                f"session {session!r} is everyday-parked; automatic recovery wakes only idle parks",
            )
        if row["seat"] in _RECOVERABLE_STANDING_SEATS and row["parked_reason"] != "idle":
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
        if recovery_work(tx, session, now=ts)["status"] == "none":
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

    # Crash-recovery mechanics (the X20 gate and X1-record recovered_generations) apply to unparked rows only: the
    # recovery job waking an idle park is the non-crash wake, not a crash recovery (spec [ap:8A9S5O] rev 14).
    crash_peer = attested_peer if (is_recovery and row["parked_reason"] is None) else None

    # Resume-from-parked gates while the row is still parked, then clears the park in this same transaction;
    # an ordinary resume of an unparked row keeps its existing X1 resume gate.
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
    if row["parked_reason"] is not None:
        unpark(tx, session=session, exts=exts, **gate_args)
    else:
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
    ]
    params: list[Any] = [
        new_gen,
        eff_req_model,
        eff_req_ladder,
        eff_req_rung,
        boot_id,
        binding_sha256,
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

    cur = tx.execute(
        f"UPDATE sessions SET {', '.join(set_clauses)} WHERE id = ? AND generation = ? AND close_requested_at IS NULL",
        params,
    )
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
#   comment=Neon post-drain pre-spawn run_scope clear CAS: requires generation=g, pid IS NULL, drained_generation=g-1, and close_requested_at IS NULL.,
# ]
def clear_run_scope_after_drain(tx: Any, *, session: str, generation: int) -> bool:
    """Clear Neon `run_scope` after `g - 1` drained and before `g` spawns, iff still unclosed."""
    cur = tx.execute(
        """UPDATE sessions
           SET run_scope = NULL
           WHERE id = ? AND generation = ? AND pid IS NULL
             AND drained_generation = ? AND close_requested_at IS NULL""",
        (session, generation, generation - 1),
    )
    return cur.rowcount == 1


# @beacon[
#   id=engine.state.sessions@record_process,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Core host spawn CAS and one of the two idle_at writers (spec [ap:8A9S5O] rev 14): never writes boot_id; atomically writes pid, pid_start, spool, read_offset=0, idle_at=now (a spawned or resumed generation starts its idle clock) and optional engine_session_id or run_scope under generation + pid IS NULL (+ run_scope IS NULL on Neon). Its close_requested answer treats any park like the flag, so the host stops a process spawned onto a row parked in the gap.,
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
    """Record a spawned generation's process witness, new `spool`, `read_offset = 0` and `idle_at`; never writes `boot_id`.

    `close_requested` is True when the flag is set or the row is parked (any reason): either way the host ends the
    process it just recorded.
    """
    row = tx.execute(
        "SELECT engine, close_requested_at FROM sessions WHERE id = ?",
        (session,),
    ).fetchone()
    if row is None:
        raise StateRefused("no_session_row", f"session {session!r} has no row")

    set_clauses = [
        "pid = ?",
        "pid_start = ?",
        "spool = ?",
        "read_offset = 0",
        "idle_at = ?",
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
        "SELECT close_requested_at, parked_reason FROM sessions WHERE id = ?",
        (session,),
    ).fetchone()
    return {
        "updated": cur.rowcount == 1,
        "close_requested": latest is not None
        and (latest["close_requested_at"] is not None or latest["parked_reason"] is not None),
    }


# @beacon[
#   id=engine.state.sessions@record_output,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Core host output-commit CAS and one of the two idle_at writers (spec [ap:8A9S5O] rev 14), enforcing the symmetrical two-case generation fence (active k vs pre-spawn-drain k=g-1): 0-row match writes nothing; matched commit updates read_offset, context_tokens, context_window, context_at, Claude model, idle_at=now only when the host reports turn_ended (the native turn-completion frame: Claude result, Neon session/prompt reply), and coupled Neon replies pinned by passed_to+generation (when the committed row is closed or parked, any reason, and reply_error is not None, updates only state != 'passed' rows to preserve passing/not-known reply evidence and emits zero notices; open unparked Neon error replies delegate strictly to messages.emit_turn_failure_notice). context_window stays the host-supplied engine size, never a profile cap. Forward exact spool read_offset and wire_refusal to every bound X13 hook.,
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
    now: float | None = None,
) -> dict[str, Any]:
    """Commit spool progress, raw engine usage and Neon replies under R32-1, delegating error notices to `messages.emit_turn_failure_notice` and forwarding the exact offset to X13.

    `turn_ended` is the host's native turn-completion fact for this frame; only then does the commit write `idle_at`.
    A closed or parked row (any reason) gets the committed-close reply fence and no turn-failure notice.
    """
    from . import messages

    ts = time.time() if now is None else float(now)
    set_clauses = ["read_offset = ?"]
    params: list[Any] = [read_offset]
    if turn_ended:
        set_clauses.append("idle_at = ?")
        params.append(ts)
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
        return {"updated": False, "neon_replies_updated": 0}

    exts = identity.load_extension_fillers()
    sess_row = tx.execute(
        "SELECT role, close_requested_at, parked_reason FROM sessions WHERE id = ?",
        (session,),
    ).fetchone()
    # Any park is treated like the flag here: a parked generation's error reply is its stop, not a turn failure.
    close_requested = sess_row["close_requested_at"] is not None or sess_row["parked_reason"] is not None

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
#   comment=Sole writer of sessions.transcript_path, one value per session (Design §3.1:25): records the first reported path while NULL; at the row's current generation accepts a later report that is the same string or, on a mismatch, the same file by os.path.samefile (a login move reports the shared projects store through the new folder's link), never rewriting the stored spelling; returns False for a different or unreadable file or a moved generation.,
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


# @beacon[
#   id=engine.state.sessions@declare_label,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Declares sessions.label once for role='manager_sub' via CAS WHERE label IS NULL AND close_requested_at IS NULL after check_caller by self only; enforces open-label uniqueness (label_in_use via idx_sessions_open_label) and invokes no extension hook. Label uniqueness uses the logical-open predicate: an idle row keeps its label, an everyday-closed label is free.,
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
            f"SELECT 1 FROM sessions WHERE label = ? AND {LOGICAL_OPEN_PREDICATE} AND id != ? LIMIT 1",
            (clean_label, session),
        ).fetchone()
        is not None
    ):
        raise StateRefused("label_in_use", f"open session label {clean_label!r} is already in use")
    try:
        cur = tx.execute(
            f"UPDATE sessions SET label = ? WHERE id = ? AND label IS NULL AND {LOGICAL_OPEN_PREDICATE}",
            (clean_label, session),
        )
    except sqlite3.IntegrityError as err:
        if "label" in str(err):
            raise StateRefused("label_in_use", f"open session label {clean_label!r} is already in use") from None
        raise
    return cur.rowcount == 1
