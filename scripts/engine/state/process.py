"""Single OS process-liveness oracle and whole-or-none witness capture (I-9, Design §3.2)."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

PROC = Path("/proc")
BOOT_ID_PATH = PROC / "sys" / "kernel" / "random" / "boot_id"
_DEFAULT_PROC = PROC
_DEFAULT_BOOT_ID_PATH = BOOT_ID_PATH

ProcessState = Literal["alive", "gone", "not known"]


def _read_boot_id(boot_id_path: Path) -> str | None:
    try:
        value = boot_id_path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return value or None


def _parse_pid_start(pid_start: Any) -> int | None:
    """Accept int (excluding bool) or stripped decimal str (for SQLite TEXT columns); else None."""
    if isinstance(pid_start, bool):
        return None
    if isinstance(pid_start, int):
        return pid_start
    if isinstance(pid_start, str):
        stripped = pid_start.strip()
        if not stripped:
            return None
        try:
            return int(stripped)
        except ValueError:
            return None
    return None


def _parse_stat(text: str) -> tuple[str, int] | None:
    """Parse (state, start_ticks) from /proc/<pid>/stat after the final ') '."""
    end = text.rfind(")")
    if end < 0 or text[end + 1 : end + 2] != " ":
        return None
    fields = text[end + 2 :].split()
    if len(fields) < 20:
        return None
    try:
        start_ticks = int(fields[19])
    except ValueError:
        return None
    return fields[0], start_ticks


# @beacon[
#   id=engine.state.process@read_process,
#   slice_labels=opc-data-map,opc-seat-lifecycle,
#   kind=ast,
#   comment=Single OS process-liveness oracle (I-9, Design §3.2): answers alive, gone, or not known from /proc/<pid>/stat and kernel boot_id, accepting int or stripped decimal str pid_start and never collapsing not known into gone or a boolean.,
# ]
def read_process(
    pid: Any,
    pid_start: Any,
    boot_id: Any,
    *,
    proc: Path = PROC,
    boot_id_path: Path = BOOT_ID_PATH,
) -> ProcessState:
    """Judge one recorded process witness strictly per I-9 and Design §3.2."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return "not known"
    expected_start = _parse_pid_start(pid_start)
    if expected_start is None:
        return "not known"
    if not isinstance(boot_id, str) or not boot_id.strip():
        return "not known"

    proc_root = PROC if proc is _DEFAULT_PROC else Path(proc)
    boot_path = BOOT_ID_PATH if boot_id_path is _DEFAULT_BOOT_ID_PATH else Path(boot_id_path)

    current_boot = _read_boot_id(boot_path)
    if current_boot is None:
        return "not known"
    if boot_id.strip() != current_boot:
        return "gone"

    try:
        stat_text = (proc_root / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return "gone"
    except OSError:
        return "not known"

    parsed = _parse_stat(stat_text)
    if parsed is None:
        return "not known"
    state, actual_start = parsed
    if actual_start != expected_start or state in ("Z", "X"):
        return "gone"
    return "alive"


def capture_witness(
    pid: Any,
    *,
    proc: Path = PROC,
    boot_id_path: Path = BOOT_ID_PATH,
) -> dict[str, Any] | None:
    """Capture a complete {pid, pid_start, boot_id} witness for a live non-Z/non-X process, or None."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None

    proc_root = PROC if proc is _DEFAULT_PROC else Path(proc)
    boot_path = BOOT_ID_PATH if boot_id_path is _DEFAULT_BOOT_ID_PATH else Path(boot_id_path)

    current_boot = _read_boot_id(boot_path)
    if current_boot is None:
        return None

    try:
        stat_text = (proc_root / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    parsed = _parse_stat(stat_text)
    if parsed is None:
        return None
    state, start_ticks = parsed
    if state in ("Z", "X"):
        return None
    return {"pid": pid, "pid_start": start_ticks, "boot_id": current_boot}
