#!/usr/bin/env python3
"""Standalone Claude host CLI: serve, synchronous plain start, and allowlisted operator call."""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable, Mapping, Sequence
import json
import os
from pathlib import Path
import shutil
import signal
import sys
from typing import Any

from claude_headless import restart
from claude_headless.client import Client
from claude_headless.errors import coded
from claude_headless.host import Host, SOCKET_PATH, STATE_ROOT

# Packet line 103 operator allowlist (includes peer-attested interrupt_all; quota stays absent per F1 §3.7).
ALLOWED_CALL_METHODS: frozenset[str] = frozenset(
    {
        "health",
        "interrupt",
        "interrupt_all",
        "apply_effort",
        "apply_flag_settings",
        "get_settings",
        "get_context_usage",
        "use_account",
        "account_status",
        "neon_gate",
        "drain",
        "quota_read",
    }
)
ALLOWED_NEON_CALL_OPERATIONS: frozenset[str] = frozenset(
    {
        "neon_gate",
        "drain",
        "quota_read",
    }
)


# @beacon[
#   id=opc@cmd_call,
#   slice_labels=opc-host-core,
#   kind=ast,
#   comment=Route-coverage allowlist for claude_host.py call: forwards packet-L103 operator verbs (including peer-attested interrupt_all, excluding cut quota) and refuses launch, resume, send, close_session, sync_switch, and Neon launch/fork/resume/load/send/close by name with direct_route_refused.,
# ]
def cmd_call(
    method: str,
    params: Mapping[str, Any],
    *,
    socket_path: str | os.PathLike[str] = SOCKET_PATH,
    client_factory: Callable[[Any], Any] = Client,
) -> Any:
    """Forward one allowlisted operator verb to the host socket; refuse direct session routes by name."""
    if not isinstance(params, Mapping):
        raise ValueError("call params must be a JSON object")
    if method == "antigravity":
        operation = params.get("operation")
        if operation not in ALLOWED_NEON_CALL_OPERATIONS:
            raise coded(
                ValueError(f"direct_route_refused: antigravity operation {operation!r} is refused on claude_host.py call"),
                "direct_route_refused",
            )
        return client_factory(socket_path).call("antigravity", **dict(params))
    if method not in ALLOWED_CALL_METHODS:
        raise coded(
            ValueError(f"direct_route_refused: method {method!r} is refused on claude_host.py call"),
            "direct_route_refused",
        )
    return client_factory(socket_path).call(method, **dict(params))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket-path", type=Path, default=SOCKET_PATH)
    parser.add_argument("--state-root", type=Path, default=STATE_ROOT)
    parser.add_argument("--operation-id", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--_host-lock-fd", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--_ready-fd", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--env-built", action="store_true", help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="foreground Claude host service (refuses nothing for lack of a driver)")
    commands.add_parser("start", help="plain kind='start' operation through the restart driver, synchronous on ready")
    call = commands.add_parser("call", help="allowlisted operator verb; JSON params from --file or stdin")
    call.add_argument("method")
    call.add_argument("--file", type=Path)
    return parser


# @beacon[
#   id=opc@claude_host_main,
#   slice_labels=opc-basic,opc-claude-restart,opc-runtime-code,opc-runtime-compat,opc-host-core,
#   kind=ast,
#   comment=Host CLI entry (serve, start, call): serve runs Host with optional operation_id and ready_fd without driver-only refusal, receipt writes, or Reader; start runs kind='start' synchronously through restart.start_host; call enforces cmd_call's operator allowlist.,
# ]
def main(argv: Sequence[str] | None = None, *, reexec_env: bool = False) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.command == "serve":
            if reexec_env and not args.env_built:
                import service_env

                built = service_env.service_environment("claude-host")
                python = shutil.which("python3", path=built.env["PATH"])
                if python is None:
                    raise RuntimeError("Claude host: no python3 on the built PATH")
                if args._ready_fd is not None:
                    os.set_inheritable(args._ready_fd, True)
                if args._host_lock_fd is not None:
                    os.set_inheritable(args._host_lock_fd, True)
                os.execve(python, [python, sys.argv[0], "--env-built", *sys.argv[1:]], built.env)
            signal.signal(signal.SIGPIPE, signal.SIG_IGN)
            if args._ready_fd is not None:
                os.set_inheritable(args._ready_fd, False)
            host = Host(
                args.state_root,
                args.socket_path,
                host_lock_fd=args._host_lock_fd,
                operation_id=args.operation_id,
                ready_fd=args._ready_fd,
            )
            asyncio.run(host.serve())
            return 0
        if args.command == "start":
            report = restart.start_host(
                root=args.state_root,
                socket_path=args.socket_path,
                operation_id=args.operation_id,
            )
            print(json.dumps(report, ensure_ascii=False))
            return 0 if report.get("phase") == "completed" else 1
        raw_params = args.file.read_text(encoding="utf-8") if args.file else sys.stdin.read()
        params = json.loads(raw_params) if raw_params.strip() else {}
        answer = cmd_call(args.method, params, socket_path=args.socket_path)
        print(json.dumps(answer, ensure_ascii=False))
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        reason = str(error).strip()
        reason = reason if len(reason) <= 2000 else reason[:2000] + " …"
        print(
            f"{type(error).__name__}: host operation failed: {reason or '(no reason given)'}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main(reexec_env=True))
