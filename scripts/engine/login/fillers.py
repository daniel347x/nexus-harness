"""F1 extension fillers for Destination 2 Core (`X1`, `X3`, `X4`, `X13`, `X15`; Design §3.7 & §3.8).

Registered statically under `[[extension_fillers]]` in `config/field_ownership.toml` with
`store_modules = []` (writes only F1's locked columns on `sessions` inside the enclosing `"state"`
transaction and keyed notices into `messages` on `X13`).
"""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import seat_roles
from ..room import Room, _SnapshotTx
from ..state import BoundFillerContext, StateRefused
from ..state import messages as state_messages

HELD_TO_SUBSCRIPTION_ROOM_ROWS: frozenset[str] = frozenset({"RESEARCH.explain"})
DEFAULT_OC_CONFIG_PATH: Path = Path(__file__).resolve().parents[2] / ".oc_config.json"


def email_identity(email: str) -> str:
    """§3.7 email comparator: lowercase hex SHA-256 of UTF-8 bytes after `str.casefold()`."""
    if not isinstance(email, str) or not email.strip():
        raise StateRefused("invalid_argument", "email must be a non-empty string")
    return hashlib.sha256(email.casefold().encode("utf-8")).hexdigest()


def _counted_claude_roles() -> tuple[str, ...]:
    """Counted Claude seat roles exactly as config/seat_roles.toml declares them."""
    return seat_roles.concurrency_capped_roles()


def _load_oc_config(config_path: str | Path | None = None) -> tuple[Path, dict[str, Any]]:
    path = DEFAULT_OC_CONFIG_PATH if config_path is None else Path(config_path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise StateRefused(
            "config_file_missing",
            f"F1 configuration file {path} does not exist; no code default is permitted",
        ) from None
    except (OSError, ValueError) as exc:
        raise StateRefused(
            "config_file_unreadable",
            f"F1 configuration file {path} could not be read: {exc}",
        ) from None
    if not isinstance(raw, dict):
        raise StateRefused("config_file_invalid", f"F1 configuration file {path} must hold a JSON object")
    return path, raw


def read_config_int(key: str, *, config_path: str | Path | None = None) -> int:
    """Read one positive integer F1 key from scripts/.oc_config.json (fail-closed, zero default)."""
    path, data = _load_oc_config(config_path)
    if key not in data:
        raise StateRefused("config_key_missing", f"F1 config key {key!r} is missing from {path}")
    val = data[key]
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        raise StateRefused("config_key_invalid", f"F1 config key {key!r} in {path} must be a positive integer, got {val!r}")
    return val


def read_config_fraction(key: str, *, config_path: str | Path | None = None) -> float:
    """Read one (0, 1] fraction F1 key from scripts/.oc_config.json (fail-closed, zero default)."""
    path, data = _load_oc_config(config_path)
    if key not in data:
        raise StateRefused("config_key_missing", f"F1 config key {key!r} is missing from {path}")
    val = data[key]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise StateRefused("config_key_invalid", f"F1 config key {key!r} in {path} must be in (0, 1], got {val!r}")
    fval = float(val)
    if not math.isfinite(fval) or fval <= 0.0 or fval > 1.0:
        raise StateRefused("config_key_invalid", f"F1 config key {key!r} in {path} must be in (0, 1], got {val!r}")
    return fval


def _validate_context_target(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StateRefused("invalid_argument", f"context_target must be a finite number in (0, 1], got {value!r}")
    fval = float(value)
    if not math.isfinite(fval) or fval <= 0.0 or fval > 1.0:
        raise StateRefused("invalid_argument", f"context_target must be in (0, 1], got {value!r}")
    return fval


def _validate_scope(scope: Any) -> tuple[str, str]:
    if not isinstance(scope, str) or "/" not in scope:
        raise StateRefused("initialize_scope_invalid", f"login_scope must be '<account_uuid>/<org_uuid>', got {scope!r}")
    acct_uuid, sep, org_uuid = scope.partition("/")
    if not sep or not acct_uuid or not org_uuid or "/" in org_uuid:
        raise StateRefused("initialize_scope_invalid", f"login_scope must be '<account_uuid>/<org_uuid>', got {scope!r}")
    return acct_uuid, org_uuid


def _require_nonempty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise StateRefused("invalid_argument", f"{field} must be a trimmed non-empty string, got {value!r}")
    return value


def _room_for_tx(tx: Any) -> tuple[Room, Any]:
    """Bind existing `Room` to an active `Tx`, `_SnapshotTx`, `_ReadOnlyTxView`, or `ReadSnapshot`."""
    store = getattr(tx, "store", None)
    if store is not None:
        reader_tx = tx if hasattr(tx, "execute") else _SnapshotTx(tx)
        return Room.over(store), reader_tx
    snap = getattr(tx, "_snap", None)
    store = getattr(snap, "store", None) if snap is not None else None
    if store is not None:
        reader_tx = tx if hasattr(tx, "execute") else _SnapshotTx(snap)
        return Room.over(store), reader_tx
    raise StateRefused(
        "unknown_coverage",
        "F1 cannot resolve Store from transaction or read snapshot",
    )


def _check_held_generation_one_input(
    tx: Any,
    *,
    session_id: str,
    generation: int | None,
    exclude_message_id: int | None = None,
) -> None:
    """Enforce §3.7 one-input-per-generation hold via Room inside the active tx/snapshot."""
    room, reader_tx = _room_for_tx(tx)
    sess_ans = room.session(session_id, tx=reader_tx, live=False)
    if not sess_ans["ok"]:
        if sess_ans["code"] == "not_found":
            return
        raise StateRefused(str(sess_ans["code"]), str(sess_ans["message"]))
    sess_row = sess_ans["data"]
    if sess_row["id"] != session_id or sess_row["engine"] != "claude":
        return
    held_row = sess_row["row"]
    if held_row not in HELD_TO_SUBSCRIPTION_ROOM_ROWS:
        return
    eff_gen = sess_row["generation"] if generation is None else generation
    if eff_gen is None:
        return
    prior: dict[str, Any] | None = None
    msg_limit = 2 if exclude_message_id is not None else 1
    for msg_state in ("passed", "not known"):
        msg_ans = room.messages(
            passed_to=session_id,
            state=msg_state,
            generation=eff_gen,
            limit=msg_limit,
            tx=reader_tx,
        )
        if not msg_ans["ok"]:
            raise StateRefused(str(msg_ans["code"]), str(msg_ans["message"]))
        for item in msg_ans["items"]:
            if exclude_message_id is not None and int(item["id"]) == int(exclude_message_id):
                continue
            prior = item
            break
        if prior is not None:
            break
    if prior is not None:
        raise StateRefused(
            "generation_held_to_subscription_room",
            f"Claude session {session_id} generation {eff_gen} (row {held_row}) already took "
            f"its one admitted input (M-{prior['id']} {prior['state']}); resume to re-admit",
            details={"session": session_id, "generation": eff_gen, "row": held_row, "prior_message": prior["id"]},
        )


def _active_session_ids(tx: Any, *, role_in: tuple[str, ...] | None = None, **filters: Any) -> list[str]:
    """Ids of Room.active_sessions rows (held slots) for the cap counts; F1 keeps no second open-row reader."""
    room, reader_tx = _room_for_tx(tx)
    ans = room.active_sessions(tx=reader_tx, live=False, **filters)
    if not ans["ok"]:
        raise StateRefused(str(ans["code"]), str(ans["message"]))
    return sorted(str(r["id"]) for r in ans["items"] if role_in is None or r["role"] in role_in)


def _stored_session(tx: Any, session: str) -> dict[str, Any]:
    room, reader_tx = _room_for_tx(tx)
    sess_ans = room.session(session, tx=reader_tx, live=False)
    if not sess_ans["ok"]:
        if sess_ans["code"] == "not_found":
            raise StateRefused("not_found", f"session {session!r} not found")
        raise StateRefused(str(sess_ans["code"]), str(sess_ans["message"]))
    if sess_ans["data"]["id"] != session:
        raise StateRefused("not_found", f"session {session!r} not found")
    return sess_ans["data"]


def _check_manager_fork_limit(tx: Any, *, parent: str | None, config_path: str | Path | None) -> None:
    """max_live_manager_forks over the parent's active manager_fork rows (a parked fork holds no slot)."""
    limit = read_config_int("max_live_manager_forks", config_path=config_path)
    ids = _active_session_ids(tx, parent=parent, role="manager_fork")
    if len(ids) >= limit:
        raise StateRefused(
            "manager_fork_limit_reached",
            f"Manager {parent} already has {len(ids)} open manager_fork sessions (limit {limit}): {', '.join(ids)}",
            details={"parent": parent, "count": len(ids), "limit": limit, "sessions": ids},
        )


def _check_fork_gate(
    tx: Any,
    *,
    engine: str,
    role: str,
    parent: str | None,
    args: Mapping[str, Any],
    pre: Mapping[str, Any],
    config_path: str | Path | None,
) -> None:
    """Enforce §3.7 item 3 self-fork caller re-read, Manager fork limit (12), and fork context limit."""
    if role not in ("manager_fork", "conductor_fork"):
        return
    if not parent:
        raise StateRefused("caller_not_found", f"{role} requires a parent session id")
    prow = tx.execute(
        """SELECT id, role, generation, binding_sha256, close_requested_at, context_tokens, context_window
           FROM sessions WHERE id = ?""",
        (parent,),
    ).fetchone()
    if prow is None:
        raise StateRefused("caller_not_found", f"fork parent session {parent!r} does not exist")
    if prow["close_requested_at"] is not None:
        raise StateRefused("caller_closed", f"fork parent session {parent!r} has close requested")
    expected_parent_roles = ("manager", "manager_sub") if role == "manager_fork" else ("conductor",)
    if prow["role"] not in expected_parent_roles:
        want_txt = " or ".join(repr(r) for r in expected_parent_roles)
        raise StateRefused(
            "caller_role_invalid",
            f"{role} requires parent role {want_txt}, got {prow['role']!r}",
        )
    if "caller_generation" in args and args["caller_generation"] is not None:
        if prow["generation"] != args["caller_generation"]:
            raise StateRefused(
                "caller_generation_moved",
                f"fork parent {parent!r} moved from generation {args['caller_generation']} to {prow['generation']}",
            )
    if "caller_binding_sha256" in args and args["caller_binding_sha256"] is not None:
        if prow["binding_sha256"] != args["caller_binding_sha256"]:
            raise StateRefused(
                "caller_binding_mismatch",
                f"fork parent {parent!r} binding does not match active generation",
            )

    if role == "manager_fork":
        _check_manager_fork_limit(tx, parent=parent, config_path=config_path)

    if not bool(args.get("override_context", False)):
        ctx_limit = read_config_fraction("fork_context_limit", config_path=config_path)
        if engine == "opencode":
            fc = pre.get("fork_context")
            tokens = fc.get("tokens") if isinstance(fc, Mapping) else None
            window = fc.get("window") if isinstance(fc, Mapping) else None
        else:
            tokens = prow["context_tokens"]
            window = prow["context_window"]
        if (
            isinstance(tokens, bool)
            or not isinstance(tokens, (int, float))
            or isinstance(window, bool)
            or not isinstance(window, (int, float))
            or window <= 0
            or tokens < 0
        ):
            raise StateRefused(
                "fork_context_not_known",
                f"fork parent {parent} context fill is not known (pass --override-context to fork anyway)",
                details={"parent": parent, "limit": ctx_limit},
            )
        fill = float(tokens) / float(window)
        if fill >= ctx_limit:
            raise StateRefused(
                "fork_context_limit_reached",
                f"fork parent {parent} context fill {fill:.1%} ({int(tokens)}/{int(window)}) "
                f"meets or exceeds fork_context_limit {ctx_limit:.0%} (pass --override-context to override)",
                details={"parent": parent, "tokens": int(tokens), "window": int(window), "fill": fill, "limit": ctx_limit},
            )


def _check_claude_gate(
    tx: Any,
    *,
    mode: str,
    role: str,
    session: str,
    args: Mapping[str, Any],
    pre: Mapping[str, Any],
    config_path: str | Path | None,
) -> None:
    """Enforce cap and login CAS, then the one subscription policy on explicit role and immutable app act."""
    from claude_headless import accounts

    existing: dict[str, Any] | None = None
    if mode == "resume":
        existing = _stored_session(tx, session)
        expect_login = args.get("expect_login")
        if expect_login is not None and existing["login"] != expect_login:
            raise StateRefused(
                "login_moved",
                f"session {session} login is {existing['login']!r}, expected {expect_login!r}",
                details={"session": session, "expected_login": expect_login, "actual_login": existing["login"]},
            )

    if pre.get("annual") is True or args.get("annual") is True:
        raise StateRefused("annual_login_refused", "an annual credential admits no Claude start")

    # Preserve Manager identity refusal names, but no longer bypass subscription admission.
    if role in ("manager", "Manager", "manager_sub"):
        if pre.get("account_mismatch"):
            raise StateRefused("account_mismatch", str(pre.get("account_mismatch")))
        if pre.get("scope_mismatch"):
            raise StateRefused("scope_mismatch", str(pre.get("scope_mismatch")))

    # 1. Claude seat cap over active rows: new starts and resume-from-parked of counted roles (the parked target is
    # not active, so it never counts against itself); an ordinary resume of an unparked row already holds its seat.
    resume_from_parked = existing is not None and existing["parked_reason"] is not None
    if (mode == "start" or resume_from_parked) and role in _counted_claude_roles():
        cap = read_config_int("claude_max_seats", config_path=config_path)
        ids = _active_session_ids(tx, engine="claude", role_in=tuple(_counted_claude_roles()))
        if len(ids) >= cap:
            raise StateRefused(
                "claude_seat_cap_reached",
                f"Claude seat cap reached: {len(ids)} open counted sessions >= cap {cap} ({', '.join(ids)})",
                details={"count": len(ids), "cap": cap, "sessions": ids},
            )

    # 2. D5 bound-profile and quota admission (read outside SQLite in preflight, evaluated here).
    if not pre:
        raise StateRefused(
            "login_not_admitted",
            "Claude start/resume requires F1 bound login and quota preflight",
        )
    seven_day_limit = read_config_fraction("claude_quota_seven_day", config_path=config_path)
    eff_row = existing["row"] if mode == "resume" else args.get("row")
    held_row = eff_row in HELD_TO_SUBSCRIPTION_ROOM_ROWS
    follow_up = bool(args.get("follow_up", False)) and mode == "resume"

    decision = accounts.evaluate_admission_result(
        pre,
        seven_day_limit=seven_day_limit,
        follow_up=follow_up,
        held_row=held_row,
        role=existing["role"] if existing is not None else role,
        app_act=existing["app_act"] if existing is not None else pre.get("app_act"),
    )
    if not decision["admitted"]:
        raise StateRefused(
            decision["code"],
            decision["reason"],
            details=decision.get("details"),
        )


# @beacon[
#   id=engine-login@_record_f1_session_columns,
#   slice_labels=opc-data-map,opc-program-core,opc-claude-seats,
#   kind=ast,
#   comment=Writes F1 session facts in the enclosing state transaction: row/context_target at birth across engines, explicit host-attested app_act once at Claude birth, and Claude login/login_dir/login_scope on start/resume; absent acts remain NULL without backfill.,
# ]
def _record_f1_session_columns(
    tx: Any,
    *,
    mode: str,
    engine: str,
    session: str,
    args: Mapping[str, Any],
    pre: Mapping[str, Any],
) -> None:
    """Write login facts and birth-immutable row, target and explicit app act in the enclosing state transaction."""
    updates: list[str] = []
    params: list[Any] = []

    if mode == "start" and "context_target" in args and args["context_target"] is not None:
        ct = _validate_context_target(args["context_target"])
        updates.append("context_target = ?")
        params.append(ct)

    if mode == "start" and "row" in args and args["row"] is not None:
        updates.append("row = ?")
        params.append(_require_nonempty_str(args["row"], "row"))

    if engine == "claude":
        if mode == "start" and pre.get("app_act") is not None:
            updates.append("app_act = ?")
            params.append(_require_nonempty_str(pre["app_act"], "app_act"))
        login_id = pre.get("login") if pre.get("login") is not None else pre.get("identity")
        login_dir = pre.get("login_dir") if pre.get("login_dir") is not None else pre.get("config_dir")
        login_scope = pre.get("login_scope") if pre.get("login_scope") is not None else pre.get("scope")
        if any(v is not None for v in (login_id, login_dir, login_scope)):
            login_id_s = _require_nonempty_str(login_id, "login")
            login_dir_s = _require_nonempty_str(login_dir, "login_dir")
            login_scope_s = _require_nonempty_str(login_scope, "login_scope")
            _validate_scope(login_scope_s)
            updates.extend(["login = ?", "login_dir = ?", "login_scope = ?"])
            params.extend([login_id_s, login_dir_s, login_scope_s])

    if updates:
        params.append(session)
        tx.execute(f"UPDATE sessions SET {', '.join(updates)} WHERE id = ?", params)


# @beacon[
#   id=engine-login@build_fillers,
#   slice_labels=opc-claude-seats,opc-program-core,opc-seat-lifecycle,opc-data-map,
#   kind=ast,
#   comment=Builds F1 bound fillers for seat/fork caps, the shared role/act subscription admission policy, birth-immutable row/context_target/app_act and login facts; resumes read stored identity through Room, X3/X4/X15 preserve held-generation inputs, X4 verifies initialize account/scope, and X13 delegates refusal notices to messages.emit_turn_failure_notice (same-tx committed-close fence, claude-refusal:<sid>:<gen>:<offset>:<target>, wake=None). Seat cap and Manager fork limit count Room.active_sessions (no raw open-row SQL) and apply to start OR resume-from-parked, decided by the stored parked_reason; the parked target never counts against itself.,
# ]
def build_fillers(ctx: BoundFillerContext) -> dict[str, Any]:
    """Build F1's bound fillers, including close-fenced X13 refusal notices via `messages.emit_turn_failure_notice`."""
    _ = ctx

    def x1_hook(
        tx: Any,
        *,
        phase: str,
        mode: str,
        engine: str,
        role: str,
        session: str,
        generation: int | None = None,
        model: str | None = None,
        requested_model: str | None = None,
        requested_ladder: str | None = None,
        requested_rung: str | None = None,
        parent: str | None = None,
        program: str | None = None,
        seat: str | None = None,
        caller: str | None = None,
        start_args: Mapping[str, Any] | None = None,
        native_source: str | None = None,
        preflight: Mapping[str, Any] | None = None,
        start_key: str | None = None,
        now: float | None = None,
    ) -> None:
        _ = (generation, model, requested_model, requested_ladder, requested_rung, program, seat, caller, native_source, start_key, now)
        args = dict(start_args) if isinstance(start_args, Mapping) else {}
        pre = dict(preflight) if isinstance(preflight, Mapping) else {}
        config_path = pre.get("config_path") or args.get("config_path")

        if phase == "gate":
            if mode == "start" and "context_target" in args:
                _validate_context_target(args["context_target"])
            if mode == "start" and "row" in args and args["row"] is not None:
                _require_nonempty_str(args["row"], "row")
            if mode == "start":
                _check_fork_gate(
                    tx,
                    engine=engine,
                    role=role,
                    parent=parent,
                    args=args,
                    pre=pre,
                    config_path=config_path,
                )
            elif mode == "resume" and role == "manager_fork":
                # Resume-from-parked re-checks the fork limit (start OR resume-from-parked, spec [ap:8A9S5O] rev 14).
                if _stored_session(tx, session)["parked_reason"] is not None:
                    _check_manager_fork_limit(tx, parent=parent, config_path=config_path)
            if engine == "claude":
                _check_claude_gate(
                    tx,
                    mode=mode,
                    role=role,
                    session=session,
                    args=args,
                    pre=pre,
                    config_path=config_path,
                )
            return

        if phase == "record":
            _record_f1_session_columns(
                tx,
                mode=mode,
                engine=engine,
                session=session,
                args=args,
                pre=pre,
            )
            return

        raise StateRefused("invalid_argument", f"unknown F1 X1 phase {phase!r}")

    def x3_hook(
        tx: Any,
        *,
        message: Mapping[str, Any],
        root: Mapping[str, Any] | None = None,
        session: Mapping[str, Any],
        generation: int | None = None,
        program: str | None = None,
        now: float | None = None,
    ) -> None:
        _ = (root, program, now)
        if session.get("engine") != "claude":
            return
        _check_held_generation_one_input(
            tx,
            session_id=str(session["id"]),
            generation=generation,
            exclude_message_id=int(message["id"]) if "id" in message and message["id"] is not None else None,
        )

    def x4_hook(
        tx: Any = None,
        *,
        phase: str = "initialize",
        session: str | None = None,
        generation: int | None = None,
        expected_identity: str | None = None,
        expected_scope: str | None = None,
        reply: Mapping[str, Any] | None = None,
        exclude_message_id: int | None = None,
    ) -> dict[str, Any]:
        if phase == "initialize":
            if not isinstance(reply, Mapping):
                raise StateRefused("initialize_identity_missing", "Claude initialize reply must be an object")
            acct = reply.get("account")
            email = acct.get("email") if isinstance(acct, Mapping) else None
            org_uuid = reply.get("stored_login_organization_uuid")
            if not isinstance(email, str) or not email.strip():
                raise StateRefused(
                    "initialize_identity_missing",
                    "Claude initialize reply omitted account.email; refusing generation before any input",
                )
            if not isinstance(org_uuid, str) or not org_uuid.strip():
                raise StateRefused(
                    "initialize_identity_missing",
                    "Claude initialize reply omitted stored_login_organization_uuid; refusing generation before any input",
                )
            if not isinstance(expected_identity, str) or not expected_identity:
                raise StateRefused("initialize_scope_invalid", "admitted login identity is required for X4 initialize check")
            _, expected_org = _validate_scope(expected_scope)
            actual_identity = email_identity(email)
            if actual_identity != expected_identity:
                raise StateRefused(
                    "initialize_account_mismatch",
                    f"Claude initialize account identity {actual_identity} != admitted {expected_identity}",
                    details={"actual_identity": actual_identity, "admitted_identity": expected_identity},
                )
            if org_uuid != expected_org:
                raise StateRefused(
                    "initialize_org_mismatch",
                    f"Claude initialize stored_login_organization_uuid {org_uuid!r} != admitted {expected_org!r}",
                    details={"actual_org": org_uuid, "admitted_org": expected_org},
                )
            return {"ok": True, "identity": actual_identity, "organization_uuid": org_uuid}

        if phase == "send":
            if tx is None or not session:
                raise StateRefused("invalid_argument", "X4 send gate requires tx and session")
            _check_held_generation_one_input(
                tx,
                session_id=session,
                generation=generation,
                exclude_message_id=exclude_message_id,
            )
            return {"ok": True}

        raise StateRefused("invalid_argument", f"unknown F1 X4 phase {phase!r}")

    def x13_hook(
        tx: Any,
        *,
        session: str,
        role: str | None = None,
        generation: int,
        read_offset: int | None = None,
        context_tokens: int | None = None,
        context_window: int | None = None,
        context_at: float | None = None,
        neon_replies: tuple[Any, ...] = (),
        wire_refusal: Mapping[str, Any] | None = None,
        owes_work: bool = False,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Emit a close-fenced, target-suffixed refusal notice via `messages.emit_turn_failure_notice`."""
        _ = (role, context_tokens, context_window, context_at, neon_replies, owes_work)
        if not isinstance(wire_refusal, Mapping) or not wire_refusal:
            return None
        offset = read_offset if read_offset is not None else wire_refusal.get("offset")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise StateRefused("invalid_argument", "wire refusal requires a real non-negative integer spool offset")
        summary = str(wire_refusal.get("summary") or wire_refusal.get("reason") or "Claude wire refusal").strip()
        rate_limit_info = wire_refusal.get("rate_limit_info")
        if isinstance(rate_limit_info, Mapping) and rate_limit_info:
            summary += "; rate_limit_info: " + json.dumps(dict(rate_limit_info), ensure_ascii=False)
        emitted = state_messages.emit_turn_failure_notice(
            tx,
            session_id=session,
            sender="claude-host",
            event_key_prefix=f"claude-refusal:{session}:{generation}:{offset}",
            body=f"Claude wire refusal on {session} generation {generation} (offset {offset}): {summary}",
            message_id=None,
            now=now,
        )
        return {
            "emitted": emitted,
            "sent": any(row["created"] for row in emitted),
            "duplicate": bool(emitted) and all(not row["created"] for row in emitted),
            "keys": [row["key"] for row in emitted],
            "key": emitted[0]["key"] if len(emitted) == 1 else None,
            "id": emitted[0]["id"] if len(emitted) == 1 else None,
        }

    def x15_hook(
        tx: Any,
        *,
        message: Mapping[str, Any],
        session: Mapping[str, Any],
        action: str,
        caller: str,
        now: float | None = None,
    ) -> None:
        _ = (action, caller, now)
        if session.get("engine") != "claude":
            return
        sid = str(session["id"])
        room, reader_tx = _room_for_tx(tx)
        sess_ans = room.session(sid, tx=reader_tx, live=False)
        if not sess_ans["ok"]:
            if sess_ans["code"] == "not_found":
                return
            raise StateRefused(str(sess_ans["code"]), str(sess_ans["message"]))
        if sess_ans["data"]["id"] != sid:
            return
        held_row = sess_ans["data"]["row"]
        if held_row not in HELD_TO_SUBSCRIPTION_ROOM_ROWS:
            return
        if message.get("generation") is not None and message["generation"] == session.get("generation"):
            raise StateRefused(
                "generation_held_to_subscription_room",
                f"Claude session {session['id']} generation {session['generation']} (row {held_row}) "
                f"holds not known M-{message.get('id')} until resumed",
                details={"session": session["id"], "generation": session["generation"], "row": held_row},
            )

    return {
        "X1": x1_hook,
        "X3": x3_hook,
        "X4": x4_hook,
        "X13": x13_hook,
        "X15": x15_hook,
    }
