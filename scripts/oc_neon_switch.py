#!/usr/bin/env python3
"""The Neon account switch's one command: quiet, check, drain and the start gate (P2 §4.8.2).

Stdlib plus local host modules only; runs even when the host, venvs or Workflowy are down.
Never executes ``agy`` directly (N10): every ``agy`` process is owned by the host's spawn section.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from claude_headless import antigravity, census, client as host_client, errors as host_errors  # noqa: E402
from claude_headless.host import SOCKET_PATH  # noqa: E402
from session_card import decider as make_decider  # noqa: E402

HOST_QUIET_TIMEOUT_S = 10.0
HOST_HEALTH_TIMEOUT_S = 2.0


def _socket_path(explicit: str | None) -> str:
    return explicit or os.environ.get("OC_CLAUDE_HOST_SOCKET") or str(SOCKET_PATH)


def _caller_binding(env=None) -> tuple[str | None, str | None]:
    """Return ``(caller_id, private_binding)`` when invoked from a live Neon or Claude session."""
    env = os.environ if env is None else env
    agy = env.get("AGY_CONTEXT_EXECUTION_ID")
    cc = env.get("CC_CONTEXT_EXECUTION_ID")
    oc = env.get("OPENCODE_SESSION_ID")
    if agy and not cc and not oc:
        return agy, env.get("AGY_CONTEXT_BINDING") or None
    if cc and not agy and not oc:
        return cc, env.get("CC_CONTEXT_BINDING") or None
    if agy and (cc or oc):
        try:
            import oc_doorbell
            nearest = oc_doorbell.nearest_runtime(env)
        except Exception:  # noqa: BLE001
            nearest = "antigravity"
        if nearest == "antigravity":
            return agy, env.get("AGY_CONTEXT_BINDING") or None
        if nearest == "opencode" and oc:
            return oc, None
        if cc:
            return cc, env.get("CC_CONTEXT_BINDING") or None
    if oc:
        return oc, None
    return None, None


def _resolve_decider_args(args, env=None) -> tuple[dict | None, str | None]:
    """Build ``(decider, binding)`` for operator switch verbs (drain, gate close, gate open)."""
    kind = getattr(args, "decider_kind", None)
    ref = getattr(args, "decider_ref", None)
    if kind is not None:
        return make_decider(kind, ref), None
    caller_id, binding = _caller_binding(env)
    if binding:
        return None, binding
    if caller_id:
        return make_decider("session", ref or caller_id), None
    return make_decider("dan", ref or os.environ.get("USER") or "operator"), None


def _emit(payload: dict, *, as_json: bool, render) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render(payload))


# @beacon[
#   id=opc@oc_neon_switch._format_quiet,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=Prints the machine quiet reading including every explicitly exempted host-user manager or sd-pam PID.,
# ]
def _format_quiet(result: dict) -> str:
    """Show quiet evidence and name every login-holder fd exemption."""
    verdict = result.get("verdict")
    source = result.get("source", "local")
    lines = [f"quiet: {verdict} (source: {source})"]
    if result.get("reason"):
        lines.append(f"reason: {result['reason']}")
    procs = result.get("processes") or []
    holders = result.get("token_holders") or []
    lines.append(f"agy_processes: {len(procs)} · token_holders: {len(holders)} · fd_unread: {result.get('fd_unread', 0)}")
    for proc in procs:
        parent = proc.get("parent") or {}
        parent_str = f"{parent.get('pid')}:{parent.get('comm')}" if parent.get("pid") is not None else "unknown"
        acct = (proc.get("account") or {}).get("label") if isinstance(proc.get("account"), dict) else None
        lines.append(
            f"  pid={proc.get('pid')} user={proc.get('user')} owner={proc.get('owner')} "
            f"known={proc.get('known')} session={proc.get('session')} gen={proc.get('generation')} "
            f"account={acct} parent={parent_str}"
        )
    for holder in holders:
        lines.append(f"  holder pid={holder.get('pid')} comm={holder.get('comm')} user={holder.get('user')}")
    for exempt in result.get("login_fd_exemptions") or []:
        lines.append(
            f"  login fd exemption: pid={exempt.get('pid')} comm={exempt.get('comm')} "
            f"user={exempt.get('user')} parent={exempt.get('parent_pid')} reason={exempt.get('reason')}"
        )
    not_inspected = result.get("not_inspected") or {}
    if not_inspected:
        summary = ", ".join(f"{user}={count}" for user, count in sorted(not_inspected.items()))
        lines.append(f"not_inspected (other users' fd tables): {summary}")
    login_file = result.get("login_file") or {}
    if login_file.get("exists") is False:
        lines.append(f"login_file: missing ({login_file.get('path')})")
    elif login_file.get("changed_during_scan"):
        lines.append(f"login_file: changed during scan ({login_file.get('path')})")
    gate = result.get("gate")
    if isinstance(gate, dict):
        g_acct = (gate.get("account") or {}).get("label") if isinstance(gate.get("account"), dict) else None
        lines.append(
            f"gate: {gate.get('state')} (epoch={gate.get('epoch')}, account={g_acct}, reason={gate.get('reason')})"
        )
    login_acct = result.get("login_account")
    if isinstance(login_acct, dict):
        lines.append(f"login_account: {login_acct.get('label')} ({login_acct.get('identity') or 'unknown'})")
    stale = result.get("stale")
    if isinstance(stale, list) and stale:
        ids = ", ".join(str(row.get("execution_id")) for row in stale[:8])
        more = f" (+{len(stale) - 8} more)" if len(stale) > 8 else ""
        lines.append(f"stale_host_records: {len(stale)} ({ids}{more})")
    return "\n".join(lines)


def _cmd_quiet(args) -> int:
    socket_path = _socket_path(args.socket)
    timeout = float(args.timeout)
    result = None
    if timeout > 0:
        try:
            cli = host_client.Client(socket_path)
            deadline = time.monotonic() + timeout
            health = cli.request("health", connect_wait=False, deadline=deadline, neon_quiet=True)
            if isinstance(health, dict) and isinstance(health.get("neon_quiet"), dict):
                result = dict(health["neon_quiet"])
                result["source"] = "host"
        except (host_client.HostNotSent, host_client.HostError, OSError, TimeoutError):
            result = None
    if result is None:
        result = census.agy_processes()
        result["source"] = "local"
        # Read login account AFTER process scan so it is never part of the yes claim (§4.8.2 (a)).
        acct = antigravity.login_account()
        result["login_account"] = {"identity": acct.get("identity"), "label": acct.get("label", "neon:unknown")}
    _emit(result, as_json=args.json, render=_format_quiet)
    if result.get("verdict") == "yes" and result.get("quiet") is True:
        return 0
    if result.get("verdict") == "no":
        return 1
    return 2


def _format_check(result: dict) -> str:
    status = "ok" if result.get("ok") else "failed"
    acct = result.get("account") or {}
    binary = result.get("binary") or {}
    lines = [
        f"neon_switch check: {status}",
        f"account: {acct.get('label', 'neon:unknown')} ({acct.get('identity') or 'unknown'})",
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
    return "\n".join(lines)


def _cmd_check(args) -> int:
    agy_version = args.agy_version
    if not agy_version:
        try:
            cli = host_client.Client(_socket_path(args.socket))
            health = cli.request("health", connect_wait=False, deadline=time.monotonic() + HOST_HEALTH_TIMEOUT_S)
            lc = ((health.get("lifecycle") or {}).get("neon") or {}).get("login_check") if isinstance(health, dict) else None
            if isinstance(lc, dict) and isinstance(lc.get("agy_version"), str):
                agy_version = lc["agy_version"]
        except (host_client.HostNotSent, host_client.HostError, OSError, TimeoutError):
            agy_version = None
    result = antigravity.check_login_structure(agy_version=agy_version, binary_path=args.binary_path)
    _emit(result, as_json=args.json, render=_format_check)
    return 0 if result.get("ok") else 1


def _error_payload(code: str, message: str, extra: dict | None = None) -> dict:
    return {"ok": False, "error": {"code": code, "message": message, "extra": extra or {}}}


def _format_error(payload: dict) -> str:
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
    elif code == host_errors.NOT_QUIET:
        quiet = extra.get("quiet") if isinstance(extra.get("quiet"), dict) else {}
        procs = quiet.get("processes") or []
        holders = quiet.get("token_holders") or []
        if procs or holders or quiet.get("reason"):
            lines.append(f"quiet: verdict={quiet.get('verdict')} reason={quiet.get('reason')} "
                         f"processes={len(procs)} token_holders={len(holders)}")
    elif code == host_errors.ACCOUNT_NOT_EXPECTED:
        exp = (extra.get("expected") or {}).get("label") if isinstance(extra.get("expected"), dict) else None
        act = (extra.get("actual") or {}).get("label") if isinstance(extra.get("actual"), dict) else None
        lines.append(f"expected={exp} actual={act}")
    return "\n".join(lines)


def _check_advertised(cli: host_client.Client, capability: str) -> dict | None:
    """Verify the running host advertises ``capability``; return a ``not_advertised`` payload if not."""
    health = cli.request("health", connect_wait=False, deadline=time.monotonic() + HOST_QUIET_TIMEOUT_S)
    ops = set((health.get("antigravity_operations") or ())) if isinstance(health, dict) else set()
    impl = set((health.get("implemented") or ())) if isinstance(health, dict) else set()
    if capability not in ops and capability not in impl:
        return _error_payload(
            "not_advertised",
            f"the running host does not advertise {capability!r}; activate the current host first",
            {"capability": capability},
        )
    return None


def _format_drain(result: dict) -> str:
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
            f"done={row.get('closed')} timed_out={row.get('timed_out')}"
        )
    for row in not_settled:
        lines.append(
            f"  kept   {row.get('execution_id')} gen={row.get('generation')} reason={row.get('reason')}"
        )
    return "\n".join(lines)


def _cmd_drain(args) -> int:
    cli = host_client.Client(_socket_path(args.socket))
    try:
        unadv = _check_advertised(cli, "drain")
        if unadv is not None:
            _emit(unadv, as_json=args.json, render=_format_error)
            return 1
        decider_obj, binding = _resolve_decider_args(args)
        params = {"runtime": "neon", "timeout": float(args.timeout)}
        if decider_obj is not None:
            params["decider"] = decider_obj
        if binding is not None:
            params["binding"] = binding
        result = cli.request("drain", connect_wait=False, **params)
    except host_client.HostNotSent as exc:
        _emit(_error_payload("host_unavailable", f"host unavailable: {exc}"), as_json=args.json, render=_format_error)
        return 2
    except host_client.HostError as exc:
        _emit(_error_payload(exc.code, exc.error.get("message") or str(exc), exc.extra),
              as_json=args.json, render=_format_error)
        return 1
    except (ValueError, OSError) as exc:
        _emit(_error_payload("invalid_request", str(exc)), as_json=args.json, render=_format_error)
        return 1
    _emit(result, as_json=args.json, render=_format_drain)
    return 0


def _format_gate(result: dict) -> str:
    gate = result.get("gate") or {}
    acct = gate.get("account") if isinstance(gate.get("account"), dict) else {}
    login = result.get("login_account") if isinstance(result.get("login_account"), dict) else {}
    dec = gate.get("decider") if isinstance(gate.get("decider"), dict) else {}
    lines = [
        f"gate: {gate.get('state')} (epoch={gate.get('epoch')})",
        f"gate_account: {acct.get('label') or 'none'} ({acct.get('identity') or 'none'})",
        f"reason: {gate.get('reason')} · decider: {dec.get('kind')}:{dec.get('ref')}",
        f"login_account: {login.get('label') or 'unknown'} ({login.get('identity') or 'unknown'})",
    ]
    quota = result.get("quota")
    if isinstance(quota, dict):
        wins = ", ".join(
            f"{w.get('id')}={w.get('remaining'):.1f}% rem"
            for w in (quota.get("windows") or ())
            if isinstance(w, dict) and isinstance(w.get("remaining"), (int, float))
        )
        lines.append(f"quota_verified: {wins or 'ok'}")
    return "\n".join(lines)


def _cmd_gate(args) -> int:
    cli = host_client.Client(_socket_path(args.socket))
    action = args.gate_action
    try:
        unadv = _check_advertised(cli, "neon_gate")
        if unadv is not None:
            _emit(unadv, as_json=args.json, render=_format_error)
            return 1
        params = {"operation": "neon_gate", "action": action}
        if action in ("close", "open"):
            decider_obj, binding = _resolve_decider_args(args)
            if decider_obj is not None:
                params["decider"] = decider_obj
            if binding is not None:
                params["binding"] = binding
        if action == "open":
            params["account"] = args.account
        result = cli.request("antigravity", connect_wait=False, **params)
    except host_client.HostNotSent as exc:
        _emit(_error_payload("host_unavailable", f"host unavailable: {exc}"), as_json=args.json, render=_format_error)
        return 2
    except host_client.HostError as exc:
        _emit(_error_payload(exc.code, exc.error.get("message") or str(exc), exc.extra),
              as_json=args.json, render=_format_error)
        return 1
    except (ValueError, OSError) as exc:
        _emit(_error_payload("invalid_request", str(exc)), as_json=args.json, render=_format_error)
        return 1
    _emit(result, as_json=args.json, render=_format_gate)
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oc.sh neon_switch",
        description="Neon account switch control: quiet reading, login/binary check, drain and start gate.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_quiet = sub.add_parser("quiet", help="Answer yes or no whether every Neon process and login holder is gone.")
    p_quiet.add_argument("--json", action="store_true", help="Emit structured JSON.")
    p_quiet.add_argument("--socket", default=None, help="Host socket path override.")
    p_quiet.add_argument("--timeout", type=float, default=HOST_QUIET_TIMEOUT_S,
                         help="Seconds to wait for host health before local /proc fallback (default 10).")
    p_quiet.set_defaults(func=_cmd_quiet)

    p_check = sub.add_parser("check", help="Check login JSON structure, enrollment and agy binary program name.")
    p_check.add_argument("--json", action="store_true", help="Emit structured JSON.")
    p_check.add_argument("--agy-version", default=None, help="Record the agy version being checked.")
    p_check.add_argument("--binary-path", default=None, help="Override agy binary path to inspect (tests).")
    p_check.add_argument("--socket", default=None, help="Host socket path override.")
    p_check.set_defaults(func=_cmd_check)

    p_drain = sub.add_parser("drain", help="Close start gate, save outgoing quota, close settled Neon sessions.")
    p_drain.add_argument("--decider-kind", default=None, help="Typed decider kind (default: live binding or dan).")
    p_drain.add_argument("--decider-ref", default=None, help="Typed decider reference.")
    p_drain.add_argument("--timeout", type=float, default=30.0, help="Per-session close wait bound in seconds.")
    p_drain.add_argument("--socket", default=None, help="Host socket path override.")
    p_drain.add_argument("--json", action="store_true", help="Emit structured JSON.")
    p_drain.set_defaults(func=_cmd_drain)

    p_gate = sub.add_parser("gate", help="Inspect or change the durable Neon start gate.")
    gate_sub = p_gate.add_subparsers(dest="gate_action", required=True)

    p_gstatus = gate_sub.add_parser("status", help="Show the start gate record and last-read login account.")
    p_gstatus.add_argument("--socket", default=None, help="Host socket path override.")
    p_gstatus.add_argument("--json", action="store_true", help="Emit structured JSON.")
    p_gstatus.set_defaults(func=_cmd_gate)

    p_gclose = gate_sub.add_parser("close", help="Close the Neon start gate durably.")
    p_gclose.add_argument("--decider-kind", default=None, help="Typed decider kind.")
    p_gclose.add_argument("--decider-ref", default=None, help="Typed decider reference.")
    p_gclose.add_argument("--socket", default=None, help="Host socket path override.")
    p_gclose.add_argument("--json", action="store_true", help="Emit structured JSON.")
    p_gclose.set_defaults(func=_cmd_gate)

    p_gopen = gate_sub.add_parser("open", help="Open the Neon start gate for the named enrolled account.")
    p_gopen.add_argument("--account", required=True, help="Enrolled Neon account label (neon:<label>).")
    p_gopen.add_argument("--decider-kind", default=None, help="Typed decider kind.")
    p_gopen.add_argument("--decider-ref", default=None, help="Typed decider reference.")
    p_gopen.add_argument("--socket", default=None, help="Host socket path override.")
    p_gopen.add_argument("--json", action="store_true", help="Emit structured JSON.")
    p_gopen.set_defaults(func=_cmd_gate)

    return parser


# @beacon[
#   id=opc@oc_neon_switch.main,
#   slice_labels=opc-session-lifecycle,opc-runtime-compat,
#   kind=ast,
#   comment=The Neon account switch's one command: quiet (yes or no, from the machine), check (the login file's key names, the enrolled account and the agy binary's program name: the one look taken after an Antigravity update), drain, and the start gate.,
# ]
def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
