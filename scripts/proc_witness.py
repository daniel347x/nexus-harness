"""One stdlib witness of a Linux process's identity, safe against zombies and PID reuse.

The host callers that watch a launched process each used to parse ``/proc/<pid>/stat`` themselves, and one of
them could not tell a zombie from a live process. This module is the single reading: a witness is comparable
only on the boot that recorded it, so a witness carries ``boot_id`` beside the kernel's start tick.
"""
from __future__ import annotations

from pathlib import Path


PROC = Path("/proc")
BOOT_ID_PATH = PROC / "sys" / "kernel" / "random" / "boot_id"
DEAD_STATES = frozenset({"Z", "X"})


def boot_id() -> str | None:
    """This boot's id, or None where the kernel exposes none (non-Linux, unreadable)."""
    try:
        value = BOOT_ID_PATH.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return value or None


def _read_stat(pid: int) -> str | None:
    try:
        return (PROC / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _parse_stat(text: str) -> dict | None:
    """Fields 3 onward of one ``/proc/<pid>/stat`` line; ``comm`` may hold spaces and parentheses."""
    end = text.rfind(")")
    if end < 0:
        return None
    fields = text[end + 2:].split()
    if len(fields) < 20:
        return None
    try:
        start_ticks = int(fields[19])
    except ValueError:
        return None
    return {"state": fields[0], "start_ticks": start_ticks}


# @beacon[
#   id=proc-witness@proc_witness,
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=Read one Linux process witness from /proc/<pid>/stat after the final ')' (comm may contain spaces and parentheses), returning None for a zombie, dead, absent or invalid pid, with the boot id that keeps a recorded start tick comparable across reboots.,
# ]
def proc_witness(pid: int, *, include_boot_id: bool = True) -> dict | None:
    """One live process's identity witness, or None when it is not a live process now."""
    if type(pid) is not int or pid <= 0:
        return None
    text = _read_stat(pid)
    if text is None:
        return None
    parsed = _parse_stat(text)
    if parsed is None or parsed["state"] in DEAD_STATES:
        return None
    return {"pid": pid, "start_ticks": parsed["start_ticks"], "state": parsed["state"],
            "boot_id": boot_id() if include_boot_id else None}


def _start_ticks(value) -> int | None:
    """A start tick as this module writes it (int) or as a legacy host witness wrote it (decimal str)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


# @beacon[
#   id=proc-witness@witness_matches,
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=Compare live PID and start ticks without rereading the boot inside proc_witness; honor an explicit current boot and reject an unverified or mismatched recorded boot while retaining legacy witnesses without boot IDs.,
# ]
def witness_matches(recorded: dict | None, *, current_boot_id: str | None = None) -> bool | None:
    """Whether a recorded witness still names the same live process; None when the record is unusable.

    False is the fail-closed answer for a gone, zombie, reused or cross-boot PID, or an unverified recorded boot.
    An explicit current boot is authoritative; legacy witnesses without a boot ID still compare PID and ticks.
    """
    if not isinstance(recorded, dict):
        return None
    pid = recorded.get("pid")
    start_ticks = _start_ticks(recorded.get("start_ticks"))
    if type(pid) is not int or pid <= 0 or start_ticks is None:
        return None
    boot = recorded.get("boot_id")
    current = current_boot_id if current_boot_id is not None else boot_id()
    if boot is not None and (current is None or boot != current):
        return False
    live = proc_witness(pid, include_boot_id=False)
    if live is None or live["start_ticks"] != start_ticks:
        return False
    return True
