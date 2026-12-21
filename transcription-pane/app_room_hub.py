"""The Manager App's one stateless adapter onto the engine Room and the operating system.

There is no follower, publication, cache or process singleton here. Every caller opens one short
read-only Room for its request and closes it. Its SQLite operations use the existing serialized
connection; native/file/provider work holds no App-wide SQL lock. A failed
open or read is a named ``RoomUnavailableError`` carrying the core's own error. The unit's status is
asked of the operating system directly at the request and is never stored.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import subprocess

import pane_room
from engine.room import Room
from engine.store import StaleBuildError, Store

ENGINE_UNIT = "oc-engine"
ENGINE_PROPERTIES = ("ActiveState", "SubState", "Result", "NRestarts", "InvocationID")


class RoomUnavailableError(RuntimeError):
    """The engine room could not be opened or read; a route answers this by name, never with empty data."""

    code = "room_unavailable"


class EngineStatusError(RuntimeError):
    """``oc-engine``'s own unit status could not be read; there is no substitute answer."""

    code = "engine_status_unavailable"


# @beacon[
#   id=opc-pane@open_room,
#   slice_labels=opc-pane,opc-room-api,
#   kind=ast,
#   comment=Open and close one read-only Room through Store.reader with pane_room.SerializedConnection. Serialize only execute/fetch/iteration through the existing cursor adapter, never the request yield; preserve stale-floor propagation and named RoomUnavailableError causes without a retained connection or cache.,
# ]
@contextmanager
def open_room(path=None) -> Iterator[Room]:
    """Yield one short-lived Room; only SQLite operations, not native or file work, hold the SQL lock."""
    try:
        store = Store.reader(path, raise_on_stale=True, factory=pane_room.SerializedConnection)
    except StaleBuildError:
        raise
    except pane_room.ROOM_READ_ERRORS as error:
        raise RoomUnavailableError(f"the engine room could not be opened: {error}") from error
    try:
        yield Room(store)
    except StaleBuildError:
        raise
    except pane_room.ROOM_READ_ERRORS as error:
        raise RoomUnavailableError(f"the engine room could not be read: {error}") from error
    finally:
        store.close()


# @beacon[
#   id=opc-pane@engine_status,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=The engine loop's own systemd status read live at the request (ActiveState, SubState, Result, NRestarts, InvocationID for oc-engine), display only and never stored; a failed or incomplete systemctl show raises EngineStatusError by name instead of an inferred state.,
# ]
def engine_status(unit: str = ENGINE_UNIT) -> dict[str, str]:
    """Read ``oc-engine``'s own unit status from systemctl at the request; a failure is named."""
    command = ["systemctl", "show", "--property=" + ",".join(ENGINE_PROPERTIES), unit]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError as error:
        raise EngineStatusError(f"systemctl show could not run for {unit}: {error}") from error
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip() or f"exit {completed.returncode}"
        raise EngineStatusError(f"systemctl show failed for {unit}: {detail}")
    status = {}
    for line in completed.stdout.splitlines():
        key, separator, value = line.partition("=")
        if separator and key in ENGINE_PROPERTIES:
            status[key] = value
    missing = [key for key in ENGINE_PROPERTIES if key not in status]
    if missing:
        raise EngineStatusError(f"systemctl show for {unit} did not report {', '.join(missing)}")
    return status
