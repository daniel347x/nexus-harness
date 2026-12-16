"""Request-local telemetry for the program views' session rows.

    GET /api/telemetry?program=CORE          every session of one program ([ap:CORE])
    GET /api/telemetry?sid=ID[&sid=ID ...]   sessions outside any program (freestanding quick workers and helpers)

The numbers are the CLI's own (`oc.sh telemetry`'s pane computation in scripts/oc_telemetry.py, over usage.sqlite and
the engines' transcripts), reused as that one reader's functions and computed at the request. Nothing is kept between
requests: no child, no worker thread, no memo, no cross-request clock. A failed ledger read answers 503 by name; the
reader is imported at the first request, so a missing reader is that same typed refusal rather than a crashed App.

The answer carries the reader's recorded entries exactly as it built them: the App does not reclassify a session's
state from timestamps and its own clock, so no live marker is added or changed here.
"""
from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path

_SCRIPTS = str(Path(__file__).resolve().parent.parent / "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from claude_headless.lexical import ReaderError  # noqa: E402  (the App routes' typed error)

SCHEMA = 1
MAX_SIDS = 40
LEDGER_ERRORS = (sqlite3.Error, OSError, RuntimeError)


def _unavailable(error):
    return ReaderError(503, "telemetry_unavailable", f"the telemetry ledger read failed: {type(error).__name__}: {error}")


def _telemetry():
    """The CLI's own pane computations (scripts/oc_telemetry.py), imported at the first request."""
    try:
        import oc_telemetry
    except ImportError as error:
        raise ReaderError(503, "telemetry_unavailable",
                          f"the telemetry ledger reader is unavailable (scripts/oc_telemetry.py: {error})") from None
    return oc_telemetry


# @beacon[
#   id=opc-pane@program,
#   slice_labels=opc-pane,opc-host-callers,
#   kind=ast,
#   comment=GET /api/telemetry?program=CORE computed at the request through oc_telemetry's own pane computation over usage.sqlite and the engines' transcripts: one inventory, the program's sessions, rollup and problems exactly as that reader recorded them, with no live marker reclassified from timestamps. No child, worker, memo or cross-request state; a failed read answers 503 by name.,
# ]
def program(core: str, *, clock=time.time) -> dict:
    """Every session of one program, read and computed for this request."""
    prog = f"[ap:{core}]"
    telemetry = _telemetry()
    try:
        inventory = telemetry.Inventory()
    except LEDGER_ERRORS as error:
        raise _unavailable(error) from None
    try:
        result = telemetry.pane_program(inventory, prog, True, {})
    except LEDGER_ERRORS as error:
        raise _unavailable(error) from None
    finally:
        if inventory.con is not None:
            inventory.con.close()
    return {"schemaVersion": SCHEMA, "backend": "telemetry", "program": prog, "asOf": clock(), "computedAt": clock(),
            "status": "complete", "rollup": result["rollup"], "problems": result["problems"],
            "sessions": result["sessions"]}


# @beacon[
#   id=opc-pane@sessions,
#   slice_labels=opc-pane,opc-host-callers,
#   kind=ast,
#   comment=GET /api/telemetry?sid=… computed at the request through oc_telemetry's own per-session pane computation: each session's entry exactly as that reader recorded it, and one problems row per session the ledger could not answer (when every requested session fails, the ledger refusal answers 503 by name). No live marker reclassified from timestamps. One unreadable session never loses its group; a failed inventory answers 503 by name.,
# ]
def sessions(sids: list[str], *, clock=time.time) -> dict:
    """Sessions outside any program, read and computed for this request."""
    telemetry = _telemetry()
    try:
        inventory = telemetry.Inventory()
    except LEDGER_ERRORS as error:
        raise _unavailable(error) from None
    entries, problems, failures = {}, [], []
    try:
        for sid in sids:
            try:
                entry = telemetry.pane_session(inventory, sid)
            except (sqlite3.Error, OSError, RuntimeError) as error:
                problems.append({"sid": sid, "error": (str(error) or type(error).__name__)[:200]})
                failures.append(error)
                continue
            if entry is not None:
                entries[sid] = entry
    finally:
        if inventory.con is not None:
            inventory.con.close()
    if failures and not entries:
        raise _unavailable(failures[-1]) from None
    return {"schemaVersion": SCHEMA, "backend": "telemetry", "program": None, "asOf": clock(), "computedAt": clock(),
            "status": "complete", "problems": problems, "sessions": entries}
