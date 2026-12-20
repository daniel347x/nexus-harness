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
from collections.abc import Callable, Mapping, Sequence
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
            "sessions.owes_work reads false, through the everyday-close door oc_seat.park_session."
        ),
    )
    parser.add_argument(
        "--close-covered",
        action="store_true",
        required=True,
        help="standalone pass everyday-closing active Claude-host sessions with owes_work == False via oc_seat.park_session",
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
#   comment=Read ACTIVE Claude/Neon sessions (Room.active_sessions(engine, live=False): idle- and everyday-parked rows are never read, so an idle-parked kept-open seat is never upgraded to everyday) and owes_work through Room; everyday-close each covered row through oc_seat.park_session (spec [ap:8A9S5O] rev 14), reporting refusals or stop failures in failed rather than closed.,
# ]
def close_covered(
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    socket_path: Path | str | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, list[str]]:
    """Everyday-close covered active sessions through park_session and distinguish closed, failed, and kept sessions."""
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
            ans = target_room.active_sessions(engine=engine, live=False)
            if not isinstance(ans, dict) or ans.get("ok") is not True:
                raise _room_error(f"Room.active_sessions(engine={engine!r})", ans)
            open_rows.extend(ans.get("items") or [])
        open_rows.sort(key=lambda row: str(row["id"]))

        closed: list[str] = []
        kept: list[str] = []
        failed: list[str] = []
        conn = host
        for row in open_rows:
            sid = str(row["id"])
            owes_ans = target_room.session_owes_work(sid)
            if not isinstance(owes_ans, dict) or owes_ans.get("ok") is not True:
                raise _room_error(f"Room.session_owes_work({sid!r})", owes_ans)
            if bool(owes_ans["data"]["owes_work"]):
                kept.append(sid)
                continue
            try:
                if conn is None and socket_path is not None:
                    conn = oc_backend.connect(socket_path=socket_path, require_seats=False, wait=True)
                oc_seat.park_session(
                    sid,
                    store=target_store,
                    room=target_room,
                    host=conn,
                    env=env,
                )
            except Exception as exc:
                failed.append(sid)
                print(f"close-covered: {sid}: {type(exc).__name__}: {exc}", file=sys.stderr)
                continue
            closed.append(sid)
        return {"closed": closed, "kept": kept, "failed": failed}
    finally:
        if owned:
            target_store.close()


# @beacon[
#   id=opc@oc_claude_restart_main,
#   slice_labels=opc-basic,opc-claude-restart,opc-runtime-code,opc-runtime-compat,
#   kind=ast,
#   comment=Synchronous restart CLI: --close-covered reports closed/kept/failed from real Room and cmd_close with zero pop-up and exits nonzero on any failed close; all other verbs delegate to the single restart owner (which fires one non-blocking terminal topmost Windows pop-up on restart outcomes) with no new worker or wait loop.,
# ]
def main(
    argv: Sequence[str] | None = None,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    env: Mapping[str, Any] | None = None,
    notifier: Callable[[str, str], Any] | None = None,
) -> int:
    """Run close-covered with a nonzero exit on failed closes, or delegate to the synchronous restart CLI."""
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
                print(f"close-covered: closed {len(result['closed'])}, kept {len(result['kept'])}, failed {len(result['failed'])}")
            return restart.ERROR_EXIT if result["failed"] else 0
        except oc_backend.SeatError as exc:
            return oc_backend.report(exc)
        except Exception as exc:
            print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
            return restart.ERROR_EXIT
    delegate_kw: dict[str, Any] = {}
    if notifier is not None:
        delegate_kw["notifier"] = notifier
    if env is not None:
        delegate_kw["env"] = env
    return restart.main(argv_list, **delegate_kw)


if __name__ == "__main__":
    raise SystemExit(main())
