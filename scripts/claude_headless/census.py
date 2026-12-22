"""Generation-bound process census, immediate zombie reaping, and cgroup v2 scope-emptied rule.

Pure OS reads over /proc and /sys/fs/cgroup: signals nothing and never reads host records.
Call ``by_binding`` off the event loop (``asyncio.to_thread``).
"""
from __future__ import annotations

from collections.abc import Collection
import errno
import os
from pathlib import Path
import sys
from typing import Literal

_SCRIPTS = str(Path(__file__).resolve().parents[1])
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from engine.state.process import BOOT_ID_PATH, PROC, _parse_stat, _read_boot_id

NEON_LOGIN_PATH = Path.home() / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
_CGROUP_ROOT = Path("/sys/fs/cgroup")


def neon_login_path(login_path: str | os.PathLike[str] | None = None) -> Path:
    """Fixed native Antigravity login path (explicit ``login_path`` argument for tests only)."""
    if login_path is not None:
        return Path(login_path).expanduser()
    return NEON_LOGIN_PATH


def _parse_stat_with_ppid(text: str) -> tuple[str, int, int] | None:
    """Parse ``(state, ppid, start_ticks)`` from ``/proc/<pid>/stat`` after the final ``') '``."""
    end = text.rfind(")")
    if end < 0 or text[end + 1 : end + 2] != " ":
        return None
    fields = text[end + 2 :].split()
    if len(fields) < 20:
        return None
    try:
        ppid = int(fields[1])
        start_ticks = int(fields[19])
    except ValueError:
        return None
    return fields[0], ppid, start_ticks


def _environ_matches_generation(
    raw: bytes,
    session_bytes: bytes,
    gen_bytes: bytes,
    *,
    env_prefix: str = "CC_CONTEXT",
) -> bool:
    """True iff NUL-separated environ carries exact <env_prefix>_EXECUTION_ID and <env_prefix>_GENERATION."""
    prefix = env_prefix.encode("ascii")
    sid_prefix = prefix + b"_EXECUTION_ID="
    gen_prefix = prefix + b"_GENERATION="
    sid_values: list[bytes] = []
    gen_values: list[bytes] = []
    for part in raw.split(b"\0"):
        if part.startswith(sid_prefix):
            sid_values.append(part[len(sid_prefix) :])
        elif part.startswith(gen_prefix):
            gen_values.append(part[len(gen_prefix) :])
    return sid_values == [session_bytes] and gen_values == [gen_bytes]


def _is_non_own_uid_or_gone(entry: Path, uid: int) -> bool:
    """True iff /proc/<pid> vanished, is no longer owned by uid, or holds any non-uid real/effective/saved/fs UID."""
    try:
        re_st = entry.lstat()
    except (FileNotFoundError, ProcessLookupError):
        return True
    except OSError:
        return False
    if re_st.st_uid != uid:
        return True
    try:
        status_text = (entry / "status").read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, ProcessLookupError):
        try:
            entry.lstat()
        except (FileNotFoundError, ProcessLookupError):
            return True
        except OSError:
            return False
        return False
    except OSError:
        return False
    for line in status_text.splitlines():
        if line.startswith("Uid:"):
            parts = line.split()[1:]
            if len(parts) >= 4 and all(p.isdigit() for p in parts[:4]):
                return any(int(p) != uid for p in parts[:4])
            return False
    return False


# @beacon[
#   id=opc@by_binding,
#   slice_labels=opc-session-lifecycle,opc-claude-host-sessions,opc-neon-host,
#   kind=ast,
#   comment=Own-UID /proc scan for the exact <env_prefix>_EXECUTION_ID and <env_prefix>_GENERATION pair (default CC_CONTEXT; AGY_CONTEXT for Neon); parsed start_ticks strictly older than the passed same-boot integer pid_start are not candidates or unknown entries, before any environ read. On environ PermissionError re-checks /proc/<pid> lstat and status Uid fields to skip vanished or non-own-UID/setuid processes (same own-UID domain as line 139); remaining own-UID non-dumpable or unreadable entries stay honest unknown_proc_entries. No cgroup test.,
# ]
def by_binding(
    session_id: str,
    generation: int,
    *,
    proc: Path = PROC,
    host_uid: int | None = None,
    exclude_pids: Collection[int] = (),
    pid_start: int | None = None,
    boot_id: str | None = None,
    boot_id_path: Path = BOOT_ID_PATH,
    env_prefix: str = "CC_CONTEXT",
) -> dict:
    """Discover own-UID live processes matching exact ``<env_prefix>_EXECUTION_ID`` + ``<env_prefix>_GENERATION``.

    Returns ``{"processes": [{"pid": int, "pid_start": int}, ...], "unknown_proc_entries": [...]}``.
    Vanished entries (``FileNotFoundError`` / ``ProcessLookupError``) are skipped. On ``PermissionError``
    reading ``environ``, re-checking ``/proc/<pid>`` ownership and ``status`` ``Uid:`` skips vanished or
    non-own-UID/setuid processes; every remaining unreadable own-UID ``stat`` or ``environ`` (including
    plain own-UID non-dumpable processes) is recorded in ``unknown_proc_entries``.
    A parsed start_ticks strictly below an integer ``pid_start`` on the current kernel boot excludes
    that process before reading environ. Missing or unusable floors exclude nothing. No cgroup test.
    """
    if not isinstance(session_id, str) or not session_id:
        raise ValueError("session_id must be a non-empty string")
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
        raise ValueError("generation must be a positive integer")
    if not isinstance(env_prefix, str) or not env_prefix or not env_prefix.isascii():
        raise ValueError("env_prefix must be a non-empty ASCII string")

    floor = (
        pid_start
        if isinstance(pid_start, int) and not isinstance(pid_start, bool)
        and isinstance(boot_id, str) and boot_id == _read_boot_id(Path(boot_id_path))
        else None
    )
    uid = os.getuid() if host_uid is None else int(host_uid)
    excluded = {os.getpid()}
    for candidate in exclude_pids:
        if isinstance(candidate, int) and not isinstance(candidate, bool):
            excluded.add(candidate)

    proc_root = Path(proc)
    try:
        entries = list(proc_root.iterdir())
    except OSError as exc:
        return {
            "processes": [],
            "unknown_proc_entries": [{"pid": None, "step": "iterdir", "error": f"{type(exc).__name__}: {exc}"}],
        }

    session_bytes = session_id.encode("utf-8")
    gen_bytes = str(generation).encode("ascii")
    processes: list[dict[str, int]] = []
    unknown: list[dict] = []

    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            st = entry.lstat()
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError as exc:
            unknown.append({"pid": pid, "step": "lstat", "error": f"{type(exc).__name__}: {exc}"})
            continue
        if st.st_uid != uid:
            continue
        if pid in excluded:
            continue

        try:
            stat_text = (entry / "stat").read_text(encoding="utf-8", errors="replace")
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError as exc:
            unknown.append({"pid": pid, "step": "stat", "error": f"{type(exc).__name__}: {exc}"})
            continue
        parsed = _parse_stat(stat_text)
        if parsed is None:
            unknown.append({"pid": pid, "step": "stat_parse", "error": "unparseable /proc/<pid>/stat"})
            continue
        state, start_ticks = parsed
        if state in ("Z", "X"):
            continue
        if floor is not None and start_ticks < floor:
            continue

        try:
            raw_env = (entry / "environ").read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError as exc:
            if _is_non_own_uid_or_gone(entry, uid):
                continue
            unknown.append({"pid": pid, "step": "environ", "error": f"{type(exc).__name__}: {exc}"})
            continue
        except OSError as exc:
            unknown.append({"pid": pid, "step": "environ", "error": f"{type(exc).__name__}: {exc}"})
            continue
        if not _environ_matches_generation(raw_env, session_bytes, gen_bytes, env_prefix=env_prefix):
            continue

        try:
            confirm_text = (entry / "stat").read_text(encoding="utf-8", errors="replace")
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError as exc:
            unknown.append({"pid": pid, "step": "stat", "error": f"{type(exc).__name__}: {exc}"})
            continue
        confirm = _parse_stat(confirm_text)
        if confirm is None:
            unknown.append({"pid": pid, "step": "stat_parse", "error": "unparseable /proc/<pid>/stat"})
            continue
        confirm_state, actual_start = confirm
        if actual_start == start_ticks and confirm_state not in ("Z", "X"):
            processes.append({"pid": pid, "pid_start": start_ticks})

    processes.sort(key=lambda row: row["pid"])
    return {"processes": processes, "unknown_proc_entries": unknown}


# @beacon[
#   id=opc@reap_defunct,
#   slice_labels=opc-session-lifecycle,opc-claude-host-sessions,
#   kind=ast,
#   comment=Immediately reap this host's exited zombie children (state == 'Z', ppid == host_pid) via os.waitpid(pid, os.WNOHANG) with zero age timer and zero /proc.iterdir() swallows.,
# ]
def reap_defunct(*, proc: Path = PROC, host_pid: int | None = None, waitpid=os.waitpid) -> list[int]:
    """Reap this host's own exited zombie children immediately (no age timer)."""
    target_ppid = os.getpid() if host_pid is None else int(host_pid)
    proc_root = Path(proc)
    reaped: list[int] = []
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            stat_text = (entry / "stat").read_text(encoding="utf-8", errors="replace")
        except (FileNotFoundError, ProcessLookupError):
            continue
        parsed = _parse_stat_with_ppid(stat_text)
        if parsed is None:
            continue
        state, ppid, _start_ticks = parsed
        if state != "Z" or ppid != target_ppid:
            continue
        try:
            result_pid, _status = waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            continue
        if result_pid != 0:
            reaped.append(pid)
    reaped.sort()
    return reaped


def _resolve_scope_dir(run_scope: str | None, cgroup_root: Path) -> Path | None:
    """Validate an absolute cgroup v2 path (rejecting '/', '//', '.', '..') under ``cgroup_root``."""
    if not isinstance(run_scope, str) or not run_scope.startswith("/"):
        return None
    rel = run_scope[1:]
    if not rel:
        return None
    segments = rel.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        return None
    return Path(cgroup_root) / rel


# @beacon[
#   id=opc@scope_emptied,
#   slice_labels=opc-session-lifecycle,opc-claude-host-sessions,opc-neon-host,
#   kind=ast,
#   comment=ONE scope-emptied rule: boot-id change, cgroup.events populated 0, or ENOENT/ENODEV with the immediate parent directory present is emptied; parent missing or is_dir OSError, invalid path, malformed data or any other errno (EACCES, EPERM, EIO, EAGAIN, EBUSY) is not_known.,
# ]
def scope_emptied(
    run_scope: str | None,
    *,
    recorded_boot_id: str | None,
    boot_id_path: Path = BOOT_ID_PATH,
    cgroup_root: Path = _CGROUP_ROOT,
) -> Literal["emptied", "populated", "not_known"]:
    """ONE scope-emptied rule: boot-id change, ``cgroup.events`` ``populated 0``, or
    ``ENOENT``/``ENODEV`` under a present immediate parent directory (reads ``cgroup.events`` only;
    any other ``errno`` is ``not_known``).
    """
    current_boot = _read_boot_id(Path(boot_id_path))
    if current_boot is None or not isinstance(recorded_boot_id, str) or not recorded_boot_id.strip():
        return "not_known"
    if current_boot != recorded_boot_id.strip():
        return "emptied"

    scope_dir = _resolve_scope_dir(run_scope, cgroup_root)
    if scope_dir is None:
        return "not_known"
    events = scope_dir / "cgroup.events"
    try:
        text = events.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        if exc.errno not in (errno.ENOENT, errno.ENODEV):
            return "not_known"
        try:
            return "emptied" if scope_dir.parent.is_dir() else "not_known"
        except OSError:
            return "not_known"

    populated_value: str | None = None
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == "populated":
            if populated_value is not None:
                return "not_known"
            populated_value = parts[1]
    if populated_value == "0":
        return "emptied"
    if populated_value == "1":
        return "populated"
    return "not_known"
