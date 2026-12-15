"""First-class development-root registration and cleanup verbs (U7-P11, design §3.9.10).

All legacy Workflowy-prose, title-matching, calendar-date, and clone-scraping bodies
are deleted. Until the `purge` store module (`dev_roots` table) lands post-2c-hooks under
Design F2, `add` and `clean` refuse loudly with `dev_roots_pending_design_rev` and remove
nothing.
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any, NoReturn, Sequence


PENDING_CODE = "dev_roots_pending_design_rev"
PENDING_MESSAGE = (
    "dev_roots_pending_design_rev: first-class development-root storage (`dev_roots` in "
    "the `purge` engine store module, Design F2 §3.9.10) is not yet available; nothing "
    "was registered or removed."
)


class DevRootsPendingError(RuntimeError):
    """Raised whenever `add` or `clean` is called before the `purge` `dev_roots` table lands."""

    code = PENDING_CODE

    def __init__(self, verb: str, detail: str = PENDING_MESSAGE) -> None:
        self.verb = verb
        self.detail = detail
        super().__init__(f"{self.code}: {verb}: {detail}")


# @beacon[
#   id=oc_dev_artifacts@add,
#   slice_labels=opc-archive,
#   kind=ast,
#   comment=Register one development root (scratch folder or clone) for a program under Design §3.9.10; refuses dev_roots_pending_design_rev until the purge store module lands post-2c-hooks.,
# ]
def add(
    program: str,
    path: str,
    *,
    kind: str = "scratch",
    apply: bool = False,
    **kwargs: Any,
) -> NoReturn:
    """Refuse registration until Design F2's `purge.dev_roots` table is wired."""
    del program, path, kind, apply, kwargs
    raise DevRootsPendingError("add")


# @beacon[
#   id=oc_dev_artifacts@clean,
#   slice_labels=opc-archive,
#   kind=ast,
#   comment=Clean development roots owned by a program or named by --path under Design §3.9.10; refuses dev_roots_pending_design_rev until the purge store module lands post-2c-hooks and removes nothing.,
# ]
def clean(
    target: str | None = None,
    *,
    path: str | None = None,
    apply: bool = False,
    **kwargs: Any,
) -> NoReturn:
    """Refuse cleanup until Design F2's `purge.dev_roots` table is wired."""
    del target, path, apply, kwargs
    raise DevRootsPendingError("clean")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oc.sh dev_artifacts",
        description="Register or clean first-class development roots (pending Design F2 dev_roots).",
    )
    sub = parser.add_subparsers(dest="verb", required=True)

    p_add = sub.add_parser("add", help="Register a scratch folder or clone for a program.")
    p_add.add_argument("program", help="Program handle ([ap:CORE]).")
    p_add.add_argument("path", help="Absolute disk path of the development root.")
    p_add.add_argument("--kind", default="scratch", choices=("scratch", "clone", "worktree"))
    p_add.add_argument("--apply", action="store_true", help="Apply the registration.")

    p_clean = sub.add_parser("clean", help="Clean development roots for a program or explicit path.")
    p_clean.add_argument("target", nargs="?", default=None, help="Program handle ([ap:CORE]).")
    p_clean.add_argument("--path", default=None, help="Explicit registered development-root path.")
    p_clean.add_argument("--apply", action="store_true", help="Remove eligible registered roots.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for `oc.sh dev_artifacts add|clean`."""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.verb == "add":
            add(args.program, args.path, kind=args.kind, apply=bool(args.apply))
        else:
            clean(args.target, path=args.path, apply=bool(args.apply))
    except DevRootsPendingError as error:
        payload = {
            "ok": False,
            "code": error.code,
            "verb": error.verb,
            "error": error.detail,
        }
        print(json.dumps(payload, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
