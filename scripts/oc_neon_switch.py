#!/usr/bin/env python3
"""The Neon account switch command: display quiet/check reads via Room and I-3 attested drain/gate.

Rebuilt for Destination 2 Unit 3 checkpoint 3f (U3-P12 / U3-P13):
- Caller identity comes strictly from I-3 `engine.identity.session_identity` (zero fallback).
- `quiet` and `check` read ONLY operator-named `--session S` or explicit `--program-seats`
  (`Room.seat_holders(prefix="program:")`, labelled "program seat holders only"), showing
  `Room.session(S)`'s display `turn` and Antigravity's fixed `NEON_LOGIN_PATH` at the act.
- Decides nothing from display `turn` or prompt-open state, performs zero `/proc` enumeration,
  carries no unapproved client timeouts, and never executes `agy` directly.
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import json
import os
from pathlib import Path
import sys
from typing import Any

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from claude_headless import errors as host_errors  # noqa: E402
from engine import identity  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused  # noqa: E402
from engine.store import Store, StoreError  # noqa: E402


def _socket_path(explicit: str | None) -> str:
    if explicit is not None:
        if not isinstance(explicit, str) or not explicit.strip():
            raise ValueError("socket path must be a non-empty string")
        return explicit.strip()
    from claude_headless.host import SOCKET_PATH

    return str(SOCKET_PATH)


def _caller_binding(env: Mapping[str, Any] | None = None) -> tuple[str, str | None]:
    """Resolve `(caller_id, private_binding)` strictly through I-3 `session_identity`."""
    check_env = os.environ if env is None else env
    sid = identity.session_identity(check_env)
    cc_id = check_env.get("CC_CONTEXT_EXECUTION_ID")
    if isinstance(cc_id, str) and cc_id.strip():
        binding = check_env.get("CC_CONTEXT_BINDING")
        return sid, binding if isinstance(binding, str) and binding else None
    agy_id = check_env.get("AGY_CONTEXT_EXECUTION_ID")
    if isinstance(agy_id, str) and agy_id.strip():
        binding = check_env.get("AGY_CONTEXT_BINDING")
        return sid, binding if isinstance(binding, str) and binding else None
    return sid, None


def _caller_attestation(env: Mapping[str, Any] | None = None) -> tuple[str, dict[str, str]]:
    """Resolve `(caller_id, caller_env)` carrying strictly I-3 session identity env vars."""
    check_env = os.environ if env is None else env
    sid = identity.session_identity(check_env)
    cc_id = check_env.get("CC_CONTEXT_EXECUTION_ID")
    agy_id = check_env.get("AGY_CONTEXT_EXECUTION_ID")
    oc_id = check_env.get("OPENCODE_SESSION_ID")
    if isinstance(cc_id, str) and cc_id.strip():
        keys: tuple[str, ...] = ("CC_CONTEXT_EXECUTION_ID", "CC_CONTEXT_GENERATION", "CC_CONTEXT_BINDING")
    elif isinstance(agy_id, str) and agy_id.strip():
        keys = ("AGY_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_GENERATION", "AGY_CONTEXT_BINDING")
    elif isinstance(oc_id, str) and oc_id.strip():
        keys = ("OPENCODE_SESSION_ID",)
    else:
        keys = ()
    caller_env: dict[str, str] = {}
    for key in keys:
        val = check_env.get(key)
        if isinstance(val, str) and val != "":
            caller_env[key] = val
    return sid, caller_env


def _validate_session_names(sessions: Sequence[str]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in sessions:
        if not isinstance(raw, str) or not raw.strip() or any(ch.isspace() for ch in raw):
            raise ValueError(f"session id must be a non-empty string without whitespace, got {raw!r}")
        if raw not in seen:
            seen.add(raw)
            ordered.append(raw)
    return ordered


def _project_session_display(data: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": data["id"],
        "engine": data["engine"],
        "process": data["process"],
        "turn": data["turn"],
        "shows": data["shows"],
        "seat": data["seat"],
        "program": data["program"],
        "close_requested_at": data["close_requested_at"],
        "error": None,
    }


def _read_sessions(room: Room, *, sessions: Sequence[str], program_seats: bool) -> dict[str, Any]:
    """Read display facts strictly for operator-named sessions and/or `program:` seat holders."""
    named = _validate_session_names(sessions)
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()

    for sid in named:
        seen.add(sid)
        ans = room.session(sid, live=True)
        if ans.get("ok"):
            entries.append(_project_session_display(ans["data"]))
        else:
            err = ans.get("error") or {}
            code = err.get("code") or ans.get("code")
            if code == "not_found":
                entries.append(
                    {
                        "id": sid,
                        "engine": None,
                        "process": "not known",
                        "turn": None,
                        "shows": None,
                        "seat": None,
                        "program": None,
                        "close_requested_at": None,
                        "error": {"code": "not_found", "message": err.get("message") or f"session not found: {sid}"},
                    }
                )
            else:
                raise StateRefused(code or "unknown_coverage", err.get("message") or f"Room.session({sid!r}) failed")

    non_neon_program_seats: int | None = None
    if program_seats:
        holders_ans = room.seat_holders(prefix="program:")
        if not holders_ans.get("ok"):
            err = holders_ans.get("error") or {}
            raise StateRefused(
                err.get("code") or holders_ans.get("code") or "unknown_coverage",
                err.get("message") or "Room.seat_holders(prefix='program:') failed",
            )
        non_neon_count = 0
        for holder in holders_ans["items"]:
            if holder.get("engine") != "antigravity":
                non_neon_count += 1
                continue
            hid = holder["holder"]
            if hid in seen:
                continue
            seen.add(hid)
            ans = room.session(hid, live=True)
            if ans.get("ok"):
                entries.append(_project_session_display(ans["data"]))
            else:
                err = ans.get("error") or {}
                code = err.get("code") or ans.get("code")
                if code == "not_found":
                    entries.append(
                        {
                            "id": hid,
                            "engine": "antigravity",
                            "process": "not known",
                            "turn": None,
                            "shows": None,
                            "seat": holder.get("seat"),
                            "program": holder.get("program"),
                            "close_requested_at": holder.get("close_requested_at"),
                            "error": {"code": "not_found", "message": err.get("message") or f"session not found: {hid}"},
                        }
                    )
                else:
                    raise StateRefused(code or "unknown_coverage", err.get("message") or f"Room.session({hid!r}) failed")
        non_neon_program_seats = non_neon_count

    if program_seats and named:
        scope = "named sessions and program seat holders only"
    elif program_seats:
        scope = "program seat holders only"
    else:
        scope = "named sessions only"

    return {
        "scope": scope,
        "sessions": entries,
        "non_neon_program_seats": non_neon_program_seats,
    }


def _emit(payload: dict[str, Any], *, as_json: bool, render) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render(payload))


def _error_payload(code: str, message: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message, "extra": extra or {}}}


def _format_error(payload: dict[str, Any]) -> str:
    err = payload.get("error") or {}
    code = err.get("code") or "error"
    msg = err.get("message") or ""
    extra = err.get("extra") or {}
    lines = [f"error ({code}): {msg}"]
    if code == host_errors.VALIDATION_REQUIRED:
        error_info = extra.get("error_info") if isinstance(extra.get("error_info"), dict) else {}
        url = error_info.get("validation_url") or extra.get("validation_url")
        if url:
            lines.append(f"validation_url: {url}")
        next_step = extra.get("next_step")
        if next_step and next_step != msg:
            lines.append(f"next_step: {next_step}")
    return "\n".join(lines)


def _format_session_lines(sessions: Sequence[Mapping[str, Any]]) -> list[str]:
    lines: list[str] = []
    for row in sessions:
        err = row.get("error")
        if isinstance(err, dict):
            lines.append(f"  {row.get('id')} · error={err.get('code')}: {err.get('message')}")
            continue
        lines.append(
            f"  {row.get('id')} · engine={row.get('engine')} · process={row.get('process')} · "
            f"turn={row.get('turn') or 'not known'} · shows={row.get('shows') or 'not known'} · "
            f"seat={row.get('seat') or '-'} · program={row.get('program') or '-'}"
        )
    return lines


# @beacon[
#   id=opc@oc_neon_switch._format_quiet,
#   slice_labels=opc-neon-host,opc-session-lifecycle,opc-runtime-compat,
#   kind=ast,
#   comment=Format display-only Room session facts and the real Neon login identity/status/reason; no invented account label or turn-based decision.,
# ]
def _format_quiet(result: dict[str, Any]) -> str:
    """Render Room display facts and the current Neon login identity, status, and reason."""
    sessions = result.get("sessions") or []
    lines = [
        f"scope: {result.get('scope')}",
        f"sessions: {len(sessions)}",
    ]
    non_neon = result.get("non_neon_program_seats")
    if isinstance(non_neon, int):
        lines.append(f"non_neon_program_seats: {non_neon}")
    lines.extend(_format_session_lines(sessions))
    login_acct = result.get("login_account")
    if isinstance(login_acct, dict):
        tail = f" ({login_acct.get('identity') or 'unknown'})"
        if login_acct.get("reason"):
            tail += f" [{login_acct['reason']}]"
        lines.append(f"login_account: {login_acct.get('status')}{tail}")
    return "\n".join(lines)


def _cmd_quiet(args, *, store: Store | None = None, login_path: str | os.PathLike[str] | None = None) -> int:
    sessions = list(args.session or ())
    program_seats = bool(args.program_seats)
    if not sessions and not program_seats:
        _emit(
            _error_payload(
                "invalid_argument",
                "pass --session S or --program-seats; oc.sh neon_switch quiet never enumerates arbitrary sessions",
            ),
            as_json=args.json,
            render=_format_error,
        )
        return 2

    owned = store is None
    active_store: Store | None = None
    try:
        _validate_session_names(sessions)
        active_store = Store.reader() if owned else store
        assert active_store is not None
        room = Room.over(active_store)
        info = _read_sessions(room, sessions=sessions, program_seats=program_seats)
    except ValueError as exc:
        _emit(_error_payload("invalid_argument", str(exc)), as_json=args.json, render=_format_error)
        return 2
    except StateRefused as exc:
        _emit(_error_payload(exc.code, exc.message), as_json=args.json, render=_format_error)
        return 1
    except StoreError as exc:
        _emit(_error_payload("unknown_coverage", str(exc)), as_json=args.json, render=_format_error)
        return 1
    finally:
        if owned and active_store is not None:
            active_store.close()

    from claude_headless import antigravity

    acct = antigravity.login_account(login_path=login_path)
    login_summary: dict[str, Any] = {
        "identity": acct.get("identity"),
        "status": acct.get("status"),
        "reason": acct.get("reason"),
    }

    result: dict[str, Any] = {
        "ok": True,
        "scope": info["scope"],
        "sessions": info["sessions"],
        "non_neon_program_seats": info["non_neon_program_seats"],
        "login_account": login_summary,
        "prompt_refusal": False,
    }
    _emit(result, as_json=args.json, render=_format_quiet)
    return 0


def _format_check(result: dict[str, Any]) -> str:
    """Label the live login through fresh subscription status, independently of binary checks."""
    import oc_subscriptions

    context = oc_subscriptions.Context()
    rows = oc_subscriptions.status(ctx=context)
    login = context.neon_login()
    active = [row for row in rows if row["provider"] == "neon"
              and row["enabled"] is True and row["active"] is True]
    if login.get("status") != "known" or not login.get("identity"):
        account_line = f"account: not known ({login.get('reason')})"
    elif len(active) == 1:
        account_line = f"account: {active[0]['id']} ({login['identity']})"
    else:
        reason = "login_not_enrolled" if not active else "login_ambiguous"
        account_line = f"account: not known ({reason}) · {login['identity']}"
    status = "ok" if result.get("ok") else "failed"
    binary = result.get("binary") or {}
    lines = [
        f"neon_switch check: {status}",
        account_line,
        f"expected_key: {result.get('expected_key')} (present={result.get('has_expected_key')})",
        f"keys: {json.dumps(result.get('structure') or {}, sort_keys=True)}",
        f"binary: name={binary.get('program_name')} expected={binary.get('expected')} "
        f"elf={binary.get('is_elf')} ok={binary.get('ok')}",
    ]
    if result.get("agy_version"):
        lines.append(f"agy_version: {result['agy_version']}")
    if result.get("reason"):
        lines.append(f"reason: {result['reason']}")
    if result.get("fix"):
        lines.append(f"fix: {result['fix']}")
    if "scope" in result:
        sessions = result.get("sessions") or []
        lines.append(f"scope: {result['scope']} · sessions: {len(sessions)}")
        if isinstance(result.get("non_neon_program_seats"), int):
            lines.append(f"non_neon_program_seats: {result['non_neon_program_seats']}")
        lines.extend(_format_session_lines(sessions))
    return "\n".join(lines)


def _cmd_check(args, *, store: Store | None = None, login_path: str | os.PathLike[str] | None = None) -> int:
    sessions = list(args.session or ())
    program_seats = bool(args.program_seats)
    eff_login_path = login_path if login_path is not None else args.login_path
    if eff_login_path is not None and (not isinstance(eff_login_path, (str, os.PathLike)) or not str(eff_login_path).strip()):
        _emit(_error_payload("invalid_argument", "login_path must be a non-empty path"), as_json=args.json, render=_format_error)
        return 2
    if args.binary_path is not None and (not isinstance(args.binary_path, str) or not args.binary_path.strip()):
        _emit(_error_payload("invalid_argument", "binary_path must be a non-empty path"), as_json=args.json, render=_format_error)
        return 2

    session_info: dict[str, Any] | None = None
    if sessions or program_seats:
        owned = store is None
        active_store: Store | None = None
        try:
            _validate_session_names(sessions)
            active_store = Store.reader() if owned else store
            assert active_store is not None
            room = Room.over(active_store)
            session_info = _read_sessions(room, sessions=sessions, program_seats=program_seats)
        except ValueError as exc:
            _emit(_error_payload("invalid_argument", str(exc)), as_json=args.json, render=_format_error)
            return 2
        except StateRefused as exc:
            _emit(_error_payload(exc.code, exc.message), as_json=args.json, render=_format_error)
            return 1
        except StoreError as exc:
            _emit(_error_payload("unknown_coverage", str(exc)), as_json=args.json, render=_format_error)
            return 1
        finally:
            if owned and active_store is not None:
                active_store.close()

    from claude_headless import antigravity

    result = antigravity.check_login_structure(
        login_path=eff_login_path,
        agy_version=args.agy_version,
        binary_path=args.binary_path,
    )
    if session_info is not None:
        result = {
            **result,
            "scope": session_info["scope"],
            "sessions": session_info["sessions"],
            "non_neon_program_seats": session_info["non_neon_program_seats"],
            "prompt_refusal": False,
        }
    _emit(result, as_json=args.json, render=_format_check)
    return 0 if result.get("ok") else 1


def _check_advertised(cli: Any, capability: str) -> dict[str, Any] | None:
    """Verify the running host advertises `capability`; return a `not_advertised` payload if not."""
    health = cli.request("health", connect_wait=False)
    ops = set(health.get("antigravity_operations") or ()) if isinstance(health, dict) else set()
    impl = set(health.get("implemented") or ()) if isinstance(health, dict) else set()
    if capability not in ops and capability not in impl:
        return _error_payload(
            "not_advertised",
            f"the running host does not advertise {capability!r}; activate the current host first",
            {"capability": capability},
        )
    return None


def _format_drain(result: dict[str, Any]) -> str:
    gate = result.get("gate") or {}
    closed = result.get("closed") or []
    not_settled = result.get("not_settled") or []
    lines = [
        f"drain: gate={gate.get('state')} (epoch={gate.get('epoch')}, reason={gate.get('reason')})",
        f"closed: {len(closed)} · not_settled: {len(not_settled)}",
    ]
    for row in closed:
        lines.append(
            f"  closed {row.get('execution_id')} gen={row.get('generation')} "
            f"done={row.get('closed')}"
        )
    for row in not_settled:
        lines.append(
            f"  kept   {row.get('execution_id')} gen={row.get('generation')} reason={row.get('reason')}"
        )
    return "\n".join(lines)


def _cmd_drain(args, *, env: Mapping[str, Any] | None = None) -> int:
    raw_sessions = list(args.session or ())
    if not raw_sessions:
        _emit(
            _error_payload(
                "invalid_argument",
                "pass at least one --session S; oc.sh neon_switch drain closes only explicitly named sessions",
            ),
            as_json=args.json,
            render=_format_error,
        )
        return 2
    try:
        sessions = _validate_session_names(raw_sessions)
        socket_path = _socket_path(args.socket)
    except ValueError as exc:
        _emit(_error_payload("invalid_argument", str(exc)), as_json=args.json, render=_format_error)
        return 2

    try:
        caller_id, binding = _caller_binding(env)
    except identity.IdentityRefused as exc:
        _emit(_error_payload(exc.code, exc.message), as_json=args.json, render=_format_error)
        return 1

    from claude_headless import client as host_client

    cli = host_client.Client(socket_path)
    try:
        unadv = _check_advertised(cli, "drain")
        if unadv is not None:
            _emit(unadv, as_json=args.json, render=_format_error)
            return 1
        params: dict[str, Any] = {
            "runtime": "neon",
            "sessions": sessions,
            "caller": caller_id,
        }
        if binding is not None:
            params["binding"] = binding
        result = cli.request("drain", connect_wait=False, **params)
    except host_client.HostNotSent as exc:
        _emit(_error_payload("host_unavailable", f"host unavailable: {exc}"), as_json=args.json, render=_format_error)
        return 2
    except host_client.HostError as exc:
        _emit(
            _error_payload(exc.code, exc.error.get("message") or str(exc), exc.extra),
            as_json=args.json,
            render=_format_error,
        )
        return 1
    except (ValueError, OSError) as exc:
        _emit(_error_payload("invalid_request", str(exc)), as_json=args.json, render=_format_error)
        return 1
    _emit(result, as_json=args.json, render=_format_drain)
    return 0


def _format_gate(result: dict[str, Any]) -> str:
    gate = result.get("gate")
    if not isinstance(gate, Mapping):
        return "gate: not recorded"
    return "\n".join(
        [
            f"gate: {gate.get('state')} (version={gate.get('version')})",
            f"set_at: {gate.get('set_at') or 'not recorded'} · set_by: {gate.get('set_by') or 'not recorded'}",
        ]
    )


def _cmd_gate(args, *, env: Mapping[str, Any] | None = None) -> int:
    action = args.gate_action
    try:
        socket_path = _socket_path(args.socket)
    except ValueError as exc:
        _emit(_error_payload("invalid_argument", str(exc)), as_json=args.json, render=_format_error)
        return 2

    expected_version = getattr(args, "expected_version", None)
    if expected_version is not None and (
        isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0
    ):
        _emit(
            _error_payload("invalid_argument", f"--expected-version must be a non-negative integer, got {expected_version!r}"),
            as_json=args.json,
            render=_format_error,
        )
        return 2

    params: dict[str, Any] = {"operation": "neon_gate", "action": action}
    if action in ("close", "open"):
        try:
            caller_id, caller_env = _caller_attestation(env)
        except identity.IdentityRefused as exc:
            _emit(_error_payload(exc.code, exc.message), as_json=args.json, render=_format_error)
            return 1
        params["caller"] = caller_id
        params["env"] = caller_env
        if expected_version is not None:
            params["expected_version"] = expected_version

    from claude_headless import client as host_client

    cli = host_client.Client(socket_path)
    try:
        unadv = _check_advertised(cli, "neon_gate")
        if unadv is not None:
            _emit(unadv, as_json=args.json, render=_format_error)
            return 1
        result = cli.request("antigravity", connect_wait=False, **params)
    except host_client.HostNotSent as exc:
        _emit(_error_payload("host_unavailable", f"host unavailable: {exc}"), as_json=args.json, render=_format_error)
        return 2
    except host_client.HostError as exc:
        _emit(
            _error_payload(exc.code, exc.error.get("message") or str(exc), exc.extra),
            as_json=args.json,
            render=_format_error,
        )
        return 1
    except (ValueError, OSError) as exc:
        _emit(_error_payload("invalid_request", str(exc)), as_json=args.json, render=_format_error)
        return 1
    _emit(result, as_json=args.json, render=_format_gate)
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oc.sh neon_switch",
        description="Neon account switch control: Room quiet/check display reads, I-3 attested drain, and start gate.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_quiet = sub.add_parser(
        "quiet",
        help="Show Room display turn and fixed NEON_LOGIN_PATH for named --session S or --program-seats only.",
    )
    p_quiet.add_argument("--session", action="append", default=[], help="Explicit session id to inspect (repeatable).")
    p_quiet.add_argument(
        "--program-seats",
        action="store_true",
        help="Read program: seat holders only via Room.seat_holders(prefix='program:').",
    )
    p_quiet.add_argument("--json", action="store_true", help="Emit structured JSON.")

    p_check = sub.add_parser(
        "check",
        help="Check login JSON structure, enrollment, agy binary name, and optional Room display reads.",
    )
    p_check.add_argument("--json", action="store_true", help="Emit structured JSON.")
    p_check.add_argument("--agy-version", default=None, help="Record the agy version being checked.")
    p_check.add_argument("--binary-path", default=None, help="Override agy binary path to inspect (tests).")
    p_check.add_argument("--login-path", default=None, help="Override Neon login path to inspect (tests).")
    p_check.add_argument("--session", action="append", default=[], help="Optional explicit session id to inspect.")
    p_check.add_argument(
        "--program-seats",
        action="store_true",
        help="Optional read of program: seat holders only via Room.seat_holders(prefix='program:').",
    )

    p_drain = sub.add_parser("drain", help="Drain explicitly named Neon sessions under I-3 caller identity.")
    p_drain.add_argument("--session", action="append", default=[], help="Explicit Neon session id to drain (repeatable).")
    p_drain.add_argument("--socket", default=None, help="Host socket path override.")
    p_drain.add_argument("--json", action="store_true", help="Emit structured JSON.")

    p_gate = sub.add_parser("gate", help="Inspect or change the Neon start gate under I-3 caller identity.")
    gate_sub = p_gate.add_subparsers(dest="gate_action", required=True)

    p_gstatus = gate_sub.add_parser("status", help="Show the Neon start gate state.")
    p_gstatus.add_argument("--socket", default=None, help="Host socket path override.")
    p_gstatus.add_argument("--json", action="store_true", help="Emit structured JSON.")

    p_gclose = gate_sub.add_parser("close", help="Close the Neon start gate under I-3 caller identity.")
    p_gclose.add_argument("--expected-version", type=int, default=None, help="Optional compare-and-set expected version (0 for first row).")
    p_gclose.add_argument("--socket", default=None, help="Host socket path override.")
    p_gclose.add_argument("--json", action="store_true", help="Emit structured JSON.")

    p_gopen = gate_sub.add_parser("open", help="Open the Neon start gate under I-3 caller identity.")
    p_gopen.add_argument("--expected-version", type=int, default=None, help="Optional compare-and-set expected version (0 for first row).")
    p_gopen.add_argument("--socket", default=None, help="Host socket path override.")
    p_gopen.add_argument("--json", action="store_true", help="Emit structured JSON.")

    return parser


# @beacon[
#   id=opc@oc_neon_switch.main,
#   slice_labels=opc-neon-host,opc-session-lifecycle,opc-runtime-compat,
#   kind=ast,
#   comment=Neon account switch CLI on Room + I-3: quiet/check read only operator-named --session S or explicit --program-seats (Room.seat_holders(prefix='program:')) plus fixed NEON_LOGIN_PATH with zero /proc scans or prompt-open refusals; drain attests caller via I-3; gate status/open/close forwards full I-3 attestation env and optional --expected-version CAS to host neon_gate and formats §3.11 {state, version, set_at, set_by}.,
# ]
def main(
    argv: Sequence[str] | None = None,
    *,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    login_path: str | os.PathLike[str] | None = None,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "quiet":
        return _cmd_quiet(args, store=store, login_path=login_path)
    if args.command == "check":
        return _cmd_check(args, store=store, login_path=login_path)
    if args.command == "drain":
        return _cmd_drain(args, env=env)
    if args.command == "gate":
        return _cmd_gate(args, env=env)
    raise ValueError(f"unknown command: {args.command!r}")


if __name__ == "__main__":
    raise SystemExit(main())
