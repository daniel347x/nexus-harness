"""``oc.sh boom`` — Boom's Destination 2 service step and confined disk reclaim CLI.

``scripts/oc.sh`` auto-dispatches ``oc.sh boom …`` to this file by name, so no ``oc.sh`` edit is needed.
``step`` drives one synchronous ``oc-boom.service`` pass (``Boom.drive_step``: I-9 dead-owner
reconciliation, non-detached awaited ``oc.sh view_run --run`` worker children, detail retention from
``config/boom.json``, I-9 waiter/blob retention, and inline reclaim); ``reclaim`` runs
``Boom.reclaim_step`` directly.  Exit codes: ``0`` success, ``1`` error (including post-COMMIT
``BoomWakeSignalError``), ``75`` stale build (``StaleBuildError``).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Callable

from engine.prog.boom import (
    DEFAULT_BOOM_CONFIG,
    Boom,
    BoomConfigError,
    BoomError,
    BoomWakeSignalError,
)
from engine.store import StaleBuildError, Store, StoreError


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oc.sh boom",
        description="Boom's synchronous service step and confined disk reclaim.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    step = commands.add_parser(
        "step",
        help="reconcile dead owners via I-9, run awaited workers, and run detail/blob/reclaim retention",
    )
    step.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_BOOM_CONFIG,
        help="path to boom.json (default: config/boom.json; no code default for retention)",
    )
    step.add_argument("--root", type=Path, default=None, help="the confined view-summaries/v2 root")
    step.add_argument("--scratch", type=Path, default=None, help="the confined boom-research root")
    step.add_argument("--json", action="store_true", help="print one JSON object")

    reclaim = commands.add_parser(
        "reclaim",
        help="fsync permanent questions first, then reclaim confined idle Boom blobs",
    )
    reclaim.add_argument("--limit", type=int, default=32, help="how many queued paths to examine (default 32)")
    reclaim.add_argument("--root", type=Path, default=None, help="the confined view-summaries/v2 root")
    reclaim.add_argument("--scratch", type=Path, default=None, help="the confined boom-research root")
    reclaim.add_argument("--json", action="store_true", help="print one JSON object")
    return parser


def _emit(args: argparse.Namespace, payload: dict[str, Any], text: str) -> None:
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(text)


def _fail(args: argparse.Namespace, error: BaseException, code: str, *, exit_code: int = 1) -> int:
    if args.json:
        print(json.dumps({"ok": False, "code": code, "error": str(error)}, ensure_ascii=False, sort_keys=True))
    else:
        print(f"oc.sh boom: {code}: {error}", file=sys.stderr)
    return exit_code


# @beacon[
#   id=oc-boom@cmd_step,
#   slice_labels=opc-boom,opc-basic,
#   kind=ast,
#   comment=Run one synchronous oc-boom.service step via Boom.drive_step (config/boom.json retention horizon with zero code default, I-9 dead-owner reconciliation, awaited non-detached view_run workers, inline reclaim); logs BoomWakeSignalError visibly to stderr and exits 1 (75 on StaleBuildError).,
# ]
def cmd_step(
    args: argparse.Namespace,
    *,
    store_factory: Callable[[], Store] = Store.open,
    worker_runner: Callable[[list[str]], Any] | None = None,
    process_reader: Callable[..., str] | None = None,
) -> int:
    """Execute ``oc.sh boom step`` against the store and return its process exit code."""
    try:
        with store_factory() as store:
            result = Boom(store).drive_step(
                config_path=args.config,
                worker_runner=worker_runner,
                process_reader=process_reader,
                root=args.root,
                scratch=args.scratch,
            )
    except StaleBuildError as error:
        return _fail(args, error, "stale_build", exit_code=75)
    except BoomWakeSignalError as error:
        print(f"boom_wake_signal_failed: {error}", file=sys.stderr)
        if args.json:
            print(
                json.dumps(
                    {"ok": False, "code": "boom_wake_signal_failed", "error": str(error)},
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
        return 1
    except (BoomConfigError, BoomError, StoreError, OSError, ValueError) as error:
        code = getattr(error, "code", None) or "boom_step_failed"
        return _fail(args, error, str(code), exit_code=1)
    dead = len(result.get("failed_dead_owners") or [])
    workers = len(result.get("workers") or [])
    dropped = (result.get("detail_retention") or {}).get("dropped", 0)
    reclaimed = (result.get("reclaim") or {}).get("reclaimed", 0)
    errors = result.get("errors") or []
    _emit(
        args,
        result,
        f"boom step: {dead} dead owner(s) failed, {workers} worker(s) awaited, "
        f"{dropped} detail(s) dropped, {reclaimed} reclaimed, {len(errors)} error(s)",
    )
    return 0 if result.get("ok") else 1


def _reclaim(
    args: argparse.Namespace,
    *,
    store_factory: Callable[[], Store] = Store.open,
) -> int:
    try:
        with store_factory() as store:
            result = Boom(store).reclaim_step(limit=args.limit, root=args.root, scratch=args.scratch)
    except StaleBuildError as error:
        return _fail(args, error, "stale_build", exit_code=75)
    except (BoomError, StoreError, OSError, ValueError) as error:
        code = getattr(error, "code", None) or "boom_reclaim_failed"
        return _fail(args, error, str(code), exit_code=1)
    _emit(
        args,
        result,
        f"boom reclaim: {result.get('reclaimed', 0)} reclaimed, {result.get('refused', 0)} refused, "
        f"{len(result.get('errors') or [])} error(s)",
    )
    return 0 if result.get("ok") else 1


# @beacon[
#   id=oc-boom@main,
#   slice_labels=opc-boom,opc-basic,
#   kind=ast,
#   comment=The oc.sh boom entry point (auto-dispatched by filename): step runs synchronous Boom.drive_step under oc-boom.service, and reclaim runs Boom.reclaim_step; exits 0 on success, 1 on error or BoomWakeSignalError, and 75 on StaleBuildError.,
# ]
def main(
    argv: list[str] | None = None,
    *,
    store_factory: Callable[[], Store] = Store.open,
    worker_runner: Callable[[list[str]], Any] | None = None,
    process_reader: Callable[..., str] | None = None,
) -> int:
    args = _parser().parse_args(argv)
    if args.command == "step":
        return cmd_step(
            args,
            store_factory=store_factory,
            worker_runner=worker_runner,
            process_reader=process_reader,
        )
    return _reclaim(args, store_factory=store_factory)


if __name__ == "__main__":
    sys.exit(main())
