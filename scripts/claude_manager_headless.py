#!/usr/bin/env python3
"""Thin operator launcher for case-4 cold bootstrap of the native Manager seat (U3-P10).

Composes the body-only Manager prompt (:mod:`claude_headless.manager`) and supports strictly:

  launch   --model M --effort E [--number N] [--first-input TEXT | --first-input-file FILE]
           [--uuid U] [--cwd DIR] [--agent A] [--program P] [--socket-handle S]
           [--parent P] [--workflowy-url URL] [--store-path PATH] [--strict]
           checks ``Room.seat("role:primary")`` before any host call (refusing
           ``primary_already_seated`` when a live holder exists), requests one fresh host
           ``launch`` with role ``manager`` and zero label stamps, and binds ``role:primary``
           through ``engine.state.sessions.seat`` (case 4: ``caller=None, env={}``) with
           ``--number`` and ``seat_input``.
  prepare  [--out FILE] [--strict]
           composes/checks the prompt, publishes the stable readable preview and prints hashes
           and warnings; no host call, no process, no store read.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import uuid as uuid_module

from claude_headless.manager import (
    MANAGER_CWD,
    compose_manager_prompt,
    manager_launch_spec,
    publish_manager_prompt,
)

MANAGER_ROLE = "manager"
"""The only host role this launcher starts: the native Manager seat."""

PRIMARY_SEAT = "role:primary"
"""The standing Manager seat bound by case-4 cold bootstrap."""

DEFAULT_FIRST_INPUT = "Cold bootstrap of role:primary via case 4; await Dan's first instruction."
"""Default first instructions recorded as ``seat_input`` when neither flag is supplied."""


class PrimaryAlreadySeatedError(RuntimeError):
    """Refusal raised before any host call when ``role:primary`` already has a live holder."""

    code = "primary_already_seated"


def exact_uuid(value: str) -> str:
    """A caller-supplied exact canonical UUID (or ``cc-UUID``); anything else is refused."""
    text = value[3:] if value.startswith("cc-") else value
    try:
        canonical = str(uuid_module.UUID(text))
    except (ValueError, AttributeError, TypeError) as error:
        raise ValueError(f"--uuid must be an exact canonical UUID or cc-UUID: {value!r}") from error
    if canonical != text:
        raise ValueError(
            f"--uuid must be exact and canonical, not a prefix or another spelling: {value!r}"
        )
    return canonical


def _resolve_prompt_source() -> str | None:
    """Return the bound published-source commit when available, else None (never fabricated)."""
    import published_source

    ident = published_source.identity_from_file(__file__)
    commit = ident.get("commit") if isinstance(ident, dict) else None
    return commit if isinstance(commit, str) and commit.strip() else None


def _prompt_facts(prompt: dict, *, prompt_source: str | None = None) -> dict:
    return {
        "source_path": prompt["source_path"],
        "source_sha256": prompt["source_sha256"],
        "prompt_sha256": prompt["prompt_sha256"],
        "prompt_source": prompt_source,
        "bytes": prompt["bytes"],
        "warnings": prompt["warnings"],
        "drifted": prompt.get("drifted") or [],
    }


def prepared_prompt(args: argparse.Namespace) -> tuple[dict, str]:
    """Compose, check, and publish the Manager prompt before launching."""
    prompt = compose_manager_prompt(strict=getattr(args, "strict", False))
    for warning in prompt["warnings"]:
        print(f"WARNING: {warning}", file=sys.stderr)
    return prompt, publish_manager_prompt(prompt["text"])


def _resolve_first_input(args: argparse.Namespace) -> str:
    """Resolve explicit ``--first-input`` / ``--first-input-file`` or ``DEFAULT_FIRST_INPUT``."""
    first_input = getattr(args, "first_input", None)
    first_input_file = getattr(args, "first_input_file", None)
    if first_input is not None and first_input_file is not None:
        raise ValueError("pass at most one of --first-input and --first-input-file")
    if first_input_file is not None:
        text = Path(first_input_file).read_text(encoding="utf-8")
        if not text.strip():
            raise ValueError("--first-input-file must contain non-empty text")
        return text
    if first_input is not None:
        if not isinstance(first_input, str) or not first_input.strip():
            raise ValueError("--first-input must be non-empty text")
        return first_input
    return DEFAULT_FIRST_INPUT


def build_launch_params(
    prompt_text: str,
    *,
    native_uuid: str,
    cwd: str,
    model: str,
    effort: str,
    agent: str | None = None,
    program: str | None = None,
    socket_handle: str | None = None,
    parent: str | None = None,
    workflowy_url: str | None = None,
    prompt_source: str | None = None,
) -> dict:
    """The exact one host ``launch`` request for cold bootstrap of ``role:primary``; zero labels."""
    import oc_backend

    canonical_model = oc_backend.canonical_model_id("claude", model)
    return {
        "native_uuid": native_uuid,
        "cwd": str(cwd),
        "model": canonical_model,
        "effort": effort,
        "system_prompt": prompt_text,
        "resume": False,
        "role": MANAGER_ROLE,
        "seat": PRIMARY_SEAT,
        "agent": agent,
        "program": program,
        "socket_handle": socket_handle,
        "parent": parent,
        "workflowy_url": workflowy_url,
        "prompt_source": prompt_source,
    }


def host_client(args: argparse.Namespace):
    """Open the local host client lazily so this module imports cleanly on any platform."""
    from claude_headless.client import Client

    return Client(args.socket_path) if args.socket_path else Client()


# @beacon[
#   id=opc@claude_manager_headless.run_launch,
#   slice_labels=opc-basic,opc-host-core,
#   kind=ast,
#   comment=Case-4 cold bootstrap of role:primary only: normalizes --model via oc_backend.canonical_model_id, checks Room.seat('role:primary') refusing primary_already_seated before any host call, launches with role='manager', seat='role:primary', zero labels and honest prompt_source from published_source, and binds role:primary via I-6 sessions.seat(caller=None, env={}) under engine_state.seat_write_modules() with --number and seat_input.,
# ]
def run_launch(client, args: argparse.Namespace, *, store=None) -> dict:
    """Bootstrap ``role:primary`` via case 4 only when no live holder exists."""
    import oc_backend

    canonical_model = oc_backend.canonical_model_id("claude", args.model)
    first_input_text = _resolve_first_input(args)
    native_uuid = exact_uuid(args.uuid) if args.uuid else str(uuid_module.uuid4())
    expected_sid = "cc-" + native_uuid

    from engine import state as engine_state
    from engine.room import Room
    from engine.state import sessions as state_sessions
    from engine.store import Store as EngineStore

    owned_store = store is None
    active_store = EngineStore.open(getattr(args, "store_path", None)) if owned_store else store
    try:
        seat_ans = Room.over(active_store).seat(PRIMARY_SEAT)
        if not seat_ans.get("ok"):
            raise RuntimeError(
                f"Room.seat({PRIMARY_SEAT!r}) failed: {seat_ans.get('code')}: {seat_ans.get('message')}"
            )
        seat_data = seat_ans["data"]
        if seat_data["status"] == "no_holder":
            expect_holder = None
        elif seat_data["status"] == "held":
            if seat_data.get("close_requested_at") is None:
                raise PrimaryAlreadySeatedError(
                    f"primary_already_seated: {PRIMARY_SEAT} is already held by {seat_data['holder']}"
                )
            expect_holder = seat_data["holder"]
        else:
            raise RuntimeError(
                f"Room.seat({PRIMARY_SEAT!r}) returned unexpected status: {seat_data.get('status')!r}"
            )

        spec = manager_launch_spec(
            "claude", model=canonical_model, effort=args.effort, cwd=args.cwd,
            strict=getattr(args, "strict", False),
        )
        prompt, latest = spec["prompt"], spec["latest_prompt_path"]
        for warning in prompt["warnings"]:
            print(f"WARNING: {warning}", file=sys.stderr)
        prompt_source = _resolve_prompt_source()
        record = client.call(
            "launch",
            **build_launch_params(
                spec["system_prompt"],
                native_uuid=native_uuid,
                cwd=spec["cwd"],
                model=canonical_model,
                effort=args.effort,
                agent=args.agent,
                program=args.program,
                socket_handle=args.socket_handle,
                parent=args.parent,
                workflowy_url=args.workflowy_url,
                prompt_source=prompt_source,
            ),
        )
        if isinstance(record, dict) and record.get("execution_id") is not None:
            if record["execution_id"] != expected_sid:
                raise ValueError(
                    f"host launch returned execution_id {record['execution_id']!r}, expected {expected_sid!r}"
                )

        with active_store.write(engine_state.seat_write_modules()) as tx:
            seating = state_sessions.seat(
                tx,
                seat=PRIMARY_SEAT,
                session=expected_sid,
                expect_holder=expect_holder,
                first_input={
                    "key": f"seat:{PRIMARY_SEAT}:{expected_sid}",
                    "kind": "steer",
                    "sender": "engine",
                    "body": first_input_text,
                    "delivery": "steer",
                },
                caller=None,
                env={},
                number=getattr(args, "number", None),
            )
    finally:
        if owned_store:
            active_store.close()

    return {
        "status": "launch_requested",
        "sent": False,
        "session": expected_sid,
        "seat": PRIMARY_SEAT,
        "seat_number": seating["seat_number"],
        "seat_input": seating["seat_input"],
        "previous_holder": seating["previous"],
        **_prompt_facts(prompt, prompt_source=prompt_source),
        "latest_prompt_path": latest,
        "record": record,
    }


def run_prepare(args: argparse.Namespace) -> dict:
    prompt, latest = prepared_prompt(args)
    prompt_source = _resolve_prompt_source()
    data = prompt["text"].encode("utf-8")
    out = args.out
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        if os.name == "posix":
            out.chmod(0o600)
    return {
        "status": "prepared",
        **_prompt_facts(prompt, prompt_source=prompt_source),
        "out": str(out) if out else None,
        "latest_prompt_path": latest,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--socket-path",
        type=Path,
        default=None,
        help="operator override for the host socket; default is the host's own",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    launch = commands.add_parser(
        "launch",
        help="case-4 cold bootstrap of role:primary: compose prompt, launch with zero labels, and seat",
    )
    launch.add_argument(
        "--model",
        required=True,
        help="explicit native model (requested, not proof of what is effective)",
    )
    launch.add_argument("--effort", required=True, help="explicit native effort level")
    launch.add_argument("--strict", action="store_true", help="refuse residual OpenCode-only text")
    launch.add_argument(
        "--uuid",
        default=None,
        help="exact canonical session UUID (or cc-UUID); default allocates a fresh one",
    )
    launch.add_argument(
        "--cwd",
        default=None,
        help=f"absolute working directory; default {MANAGER_CWD}",
    )
    launch.add_argument("--agent", default=None, help="optional provenance: the launching agent/seat")
    launch.add_argument("--program", default=None, help="optional provenance: the program AP-ID")
    launch.add_argument(
        "--socket-handle",
        default=None,
        help="optional provenance: the seat socket handle",
    )
    launch.add_argument("--parent", default=None, help="optional provenance: the parent seat")
    launch.add_argument(
        "--workflowy-url",
        default=None,
        help="operator Workflowy MCP endpoint override",
    )
    launch.add_argument(
        "--number",
        type=int,
        default=None,
        help="explicit positive seat_number required on first bind of role:primary",
    )
    first_input_group = launch.add_mutually_exclusive_group()
    first_input_group.add_argument(
        "--first-input",
        default=None,
        help="explicit first instructions recorded as seat_input",
    )
    first_input_group.add_argument(
        "--first-input-file",
        type=Path,
        default=None,
        help="UTF-8 file holding explicit first instructions recorded as seat_input",
    )
    launch.add_argument(
        "--store-path",
        type=Path,
        default=None,
        help="optional engine.sqlite3 path; default opens the engine store",
    )

    prepare = commands.add_parser(
        "prepare",
        help="compose/check/publish the prompt and print hashes/warnings; no host call",
    )
    prepare.add_argument(
        "--out",
        type=Path,
        default=None,
        help="optional path to write the composed prompt",
    )
    prepare.add_argument("--strict", action="store_true", help="refuse residual OpenCode-only text")
    return parser


# @beacon[
#   id=opc@claude_manager_headless_main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Thin CLI entry for prepare and case-4 cold-bootstrap launch of role:primary; resume, case-1 succession, and label stamps are removed.,
# ]
def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "prepare":
            payload = run_prepare(args)
        else:
            payload = run_launch(host_client(args), args)
    except KeyboardInterrupt:
        return 130
    except OSError as error:
        print(
            f"{type(error).__name__}: host transport failed; is the host running and its socket "
            f"reachable? ({error})",
            file=sys.stderr,
        )
        return 1
    except Exception as error:  # the operator wants the exact reason, then a plain exit 1
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
