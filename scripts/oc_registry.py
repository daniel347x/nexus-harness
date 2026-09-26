"""Shared notices for disposable package-registry data; no recovery or migration."""
from __future__ import annotations

import json
import sys
from pathlib import Path


def missing_notice(detail: str) -> str:
    return f"⚠️ {detail}. Some costs, sizes and cache information may be missing."


def warn_missing(detail: str) -> None:
    print(missing_notice(detail), file=sys.stderr)


# @beacon[
#   id=package-registry-read,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read disposable package bookkeeping; return notices rather than inventing missing costs or migrating old state.,
# ]
def read_registry(path: Path) -> tuple[dict | None, list[str]]:
    try:
        reg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        reason = "absent" if isinstance(exc, FileNotFoundError) else "unreadable"
        return None, [missing_notice(f"Package registry is {reason}")]
    if not isinstance(reg, dict):
        return None, [missing_notice("Package registry is not an object")]
    notices = []
    for key in ("packages", "seat_bases"):
        values = reg.get(key)
        if values is None:
            reg[key] = {}
        elif not isinstance(values, dict):
            notices.append(missing_notice(f"Package registry's {key} collection is unreadable"))
            reg[key] = {}
        else:
            bad = [k for k, v in values.items() if not isinstance(v, dict)]
            for k in bad:
                notices.append(missing_notice(f"Registry entry {key}/{k} is unreadable"))
                del values[k]
    return reg, notices
