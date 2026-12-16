#!/usr/bin/env python3
"""oc_claude_restart.py — synchronous Claude host warm restart, account switch, offline compaction, operation status, and --close-covered.

  oc.sh claude_restart                                          # synchronous warm restart (answers from ready line)
  oc.sh claude_restart --account <LABEL> [--expected-active <LABEL>] [--operation-id <ID>]
  oc.sh claude_restart --compact-store [--warm] [--host-already-stopped]
  oc.sh claude_restart --status <ID> | --operations [--all] [--json]
  oc.sh claude_restart --close-covered [--socket-path PATH] [--json]
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import contextlib
import json
from pathlib import Path
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from claude_headless import restart  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.store import Store  # noqa: E402
import oc_backend  # noqa: E402
import oc_seat  # noqa: E402

_CLAUDE_HOST_ENGINES: tuple[str, ...] = ("claude", "antigravity")


def _build_close_covered_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oc_claude_restart.py",
        description=(
            "Close open Claude-host sessions (claude, antigravity) whose core "
            "sessions.owes_work reads false, through Unit 2's I-8 oc_seat.cmd_close."
        ),
    )
    parser.add_argument(
        "--close-covered",
        action="store_true",
        required=True,
        help="standalone pass closing open Claude-host sessions with owes_work == False via oc_seat.cmd_close",
    )
    parser.add_argument(
        "--socket-path",
        type=Path,
        default=None,
        help="operator/test override for the host Unix socket path",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit JSON summary of closed and kept sessions",
    )
    return parser


def _room_error(label: str, answer: Any) -> oc_backend.SeatError:
    err = (answer or {}).get("error") if isinstance(answer, dict) else {}
    code = (err or {}).get("code") or "room_unreadable"
    msg = (err or {}).get("message") or f"{label} failed"
    return oc_backend.SeatError(f"❌ {code}: {msg}", oc_backend.EXIT_ERROR, code=code)


# @beacon[
#   id=opc@close_covered,
#   slice_labels=opc-basic,opc-claude-restart,opc-seat-lifecycle,
#   kind=ast,
#   comment=One standalone pass over Room.open_sessions(engine='claude'|'antigravity', live=False) closing via real Unit 2 I-8 oc_seat.cmd_close each session whose core sessions.owes_work reads false; nothing else decides.,
# ]
def close_covered(
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    socket_path: Path | str | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, list[str]]:
    """Close each open Claude-host session whose core ``sessions.owes_work`` reads False via ``oc_seat.cmd_close``."""
    owned = False
    if room is not None:
        target_store, target_room = room.store, room
    elif store is not None:
        target_store, target_room = store, Room.over(store)
    else:
        target_store = Store.open()
        target_room = Room.over(target_store)
        owned = True

    try:
        open_rows: list[dict[str, Any]] = []
        for engine in _CLAUDE_HOST_ENGINES:
            ans = target_room.open_sessions(engine=engine, live=False)
            if not isinstance(ans, dict) or ans.get("ok") is not True:
                raise _room_error(f"Room.open_sessions(engine={engine!r})", ans)
            open_rows.extend(ans.get("items") or [])
        open_rows.sort(key=lambda row: str(row["id"]))

        closed: list[str] = []
        kept: list[str] = []
        conn = host
        for row in open_rows:
            sid = str(row["id"])
            owes_ans = target_room.session_owes_work(sid)
            if not isinstance(owes_ans, dict) or owes_ans.get("ok") is not True:
                raise _room_error(f"Room.session_owes_work({sid!r})", owes_ans)
            if bool(owes_ans["data"]["owes_work"]):
                kept.append(sid)
                continue
            if conn is None and socket_path is not None:
                conn = oc_backend.connect(socket_path=socket_path, require_seats=False, wait=True)
            oc_seat.cmd_close(
                argparse.Namespace(sid=sid),
                store=target_store,
                room=target_room,
                host=conn,
                env=env,
            )
            closed.append(sid)
        return {"closed": closed, "kept": kept}
    finally:
        if owned:
            target_store.close()


# @beacon[
#   id=opc@oc_claude_restart_main,
#   slice_labels=opc-basic,opc-claude-restart,opc-runtime-code,opc-runtime-compat,
#   kind=ast,
#   comment=Synchronous CLI entry for oc.sh claude_restart: standalone --close-covered over Room.open_sessions(engine='claude'|'antigravity') + sessions.owes_work + real oc_seat.cmd_close, or direct delegation to claude_headless.restart.main (warm restart, --account LABEL [--expected-active LABEL], --compact-store [--warm] [--host-already-stopped], --status ID, --operations) with zero detached subprocesses, popups, or settlement loops.,
# ]
def main(
    argv: Sequence[str] | None = None,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    env: Mapping[str, Any] | None = None,
) -> int:
    """Run standalone ``--close-covered`` or delegate to the synchronous restart CLI."""
    argv_list = list(sys.argv[1:] if argv is None else argv)
    if any(arg == "--close-covered" or arg.startswith("--close-covered=") for arg in argv_list):
        args = _build_close_covered_parser().parse_args(argv_list)
        try:
            if args.json:
                with contextlib.redirect_stdout(sys.stderr):
                    result = close_covered(
                        store=store,
                        room=room,
                        host=host,
                        socket_path=args.socket_path,
                        env=env,
                    )
                print(json.dumps(result, ensure_ascii=False))
            else:
                result = close_covered(
                    store=store,
                    room=room,
                    host=host,
                    socket_path=args.socket_path,
                    env=env,
                )
                print(f"close-covered: closed {len(result['closed'])}, kept {len(result['kept'])}")
            return 0
        except oc_backend.SeatError as exc:
            return oc_backend.report(exc)
        except Exception as exc:
            print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
            return restart.ERROR_EXIT
    return restart.main(argv_list)


if __name__ == "__main__":
    raise SystemExit(main())
