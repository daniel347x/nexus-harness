#!/usr/bin/env python3
"""oc_promote.py — promote a quick program to full in engine.sqlite3 (Unit 5 U5-P5, I-11)."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from typing import Any

from engine import identity
from engine.identity import IdentityRefused
from engine.state import StateRefused, programs
from engine.store import Store, StoreError

_BRACKETED_AP_RE = re.compile(r"^\[ap:[A-Z0-9]{3,16}\]$")


def validate_program_handle(raw: Any) -> str:
    """Require exactly one bracketed [ap:CORE] handle with zero bare-core coercion."""
    if not isinstance(raw, str) or _BRACKETED_AP_RE.fullmatch(raw) is None:
        raise StateRefused(
            "invalid_argument",
            f"program must be one bracketed [ap:CORE] handle, got {raw!r}",
        )
    return raw


def promote(
    program: str,
    *,
    title: str | None = None,
    store: Any = None,
    db_path: str | os.PathLike[str] | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """CAS programs.kind from quick to full as the held program:<id> caller; zero Workflowy I/O."""
    prog_id = validate_program_handle(program)
    caller = identity.session_identity(env)
    owned = store is None
    active_store = Store.open(db_path) if owned else store
    try:
        with active_store.write("state") as tx:
            result = programs.promote(
                tx,
                id=prog_id,
                title=title,
                caller=caller,
                env=env,
            )
    finally:
        if owned:
            active_store.close()
    return {
        "ok": True,
        "program": prog_id,
        "promoted": bool(result["promoted"]),
    }


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="oc.sh promote",
        description="Promote a quick program to full in engine.sqlite3 as its current lead.",
    )
    ap.add_argument("program", help='program handle, bracketed "[ap:CORE]"')
    ap.add_argument("--title", help="optional program title written in the same transaction")
    ap.add_argument("--db", help="explicit engine store path")
    ap.add_argument("--json", action="store_true", help="print one JSON object on stdout")
    return ap


# @beacon[
#   id=oc-promote@main,
#   slice_labels=opc-program-core,opc-basic,
#   kind=ast,
#   comment=CLI entry for oc.sh promote "[ap:P]" [--title "..."] [--json]: validates one bracketed [ap:CORE], attests caller via I-3, runs programs.promote inside Store.write("state"), surfaces locked core refusal codes verbatim, and performs zero Workflowy reads or writes.,
# ]
def main(
    argv: Sequence[str] | None = None,
    *,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
) -> int:
    args = parser().parse_args(argv)
    try:
        answer = promote(
            args.program,
            title=args.title,
            store=store,
            db_path=args.db,
            env=env,
        )
    except (IdentityRefused, StateRefused) as err:
        if args.json:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "program": args.program,
                        "error": {"code": err.code, "message": err.message},
                    },
                    ensure_ascii=False,
                )
            )
        else:
            print(f"promote: {err.code}: {err.message}", file=sys.stderr)
        return 1
    except StoreError as err:
        if args.json:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "program": args.program,
                        "error": {"code": "store_error", "message": str(err)},
                    },
                    ensure_ascii=False,
                )
            )
        else:
            print(f"promote: store_error: {err}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(answer, ensure_ascii=False))
    else:
        verb = "Promoted to full" if answer["promoted"] else "Already full (no change)"
        print(f"{verb} · {answer['program']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
