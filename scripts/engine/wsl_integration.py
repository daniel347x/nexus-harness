"""Direct WSL boundary observations and bounded evidence, owned only by windows_watch.

Revision 1 [ap:X2LJEU]. Files here are diagnostic evidence, never live status or a fault latch.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from typing import Any
import uuid

HTTP_SECONDS = 20
C_FILE = "/mnt/c/Windows/win.ini"
E_FILE = "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/README.md"
CAPTURE_LIMIT = (
    "Windows evidence is unavailable if the Windows executable cannot launch through WSL. "
    "Linux evidence and the Room notice remain independent. No native Windows watcher is installed."
)


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _command(argv: list[str], seconds: int = 20) -> dict[str, Any]:
    started = _utc()
    tick = time.monotonic()
    env = dict(os.environ)
    env.pop("WSL_INTEROP", None)
    try:
        done = subprocess.run(
            argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            errors="replace", timeout=seconds, env=env,
        )
        result = {
            "ok": done.returncode == 0, "returncode": done.returncode,
            "stdout": done.stdout, "stderr": done.stderr,
            "error": None if done.returncode == 0 else done.stderr or done.stdout,
        }
    except (OSError, subprocess.SubprocessError) as exc:
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return {**result, "started_utc": started, "finished_utc": _utc(), "elapsed_s": time.monotonic() - tick}


def windows_probe(mode: str) -> dict[str, Any]:
    """Launch the read-only native probe, without a Windows file or private interop socket."""
    from .windows_duties import WINDOWS_POWERSHELL, _resolve_windows_executable

    script = (Path(__file__).parents[1] / "windows" / "wsl_integration_probe.ps1").read_text(encoding="utf-8")
    encoded = base64.b64encode(
        ("& {\n" + script + "\n} -Mode " + mode).encode("utf-16-le")
    ).decode("ascii")
    result = _command(
        [_resolve_windows_executable(WINDOWS_POWERSHELL), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        25 if mode == "sample" else 60,
    )
    if result["ok"]:
        try:
            result["data"] = json.loads(result["stdout"].lstrip("\ufeff"))
            if not isinstance(result["data"], dict):
                raise ValueError("Windows probe did not return an object")
        except ValueError as exc:
            result.update(ok=False, error=f"Invalid Windows probe response: {exc}")
    return result


def _http() -> dict[str, Any]:
    result = _command([
        "curl", "--silent", "--show-error", "--noproxy", "*", "--max-time", str(HTTP_SECONDS),
        "--output", "/dev/null", "--write-out", "%{json}", "http://127.0.0.1:9911/",
    ], HTTP_SECONDS + 5)
    if result["ok"] or result.get("returncode") is not None:
        try:
            native = json.loads(result.get("stdout", ""))
            status = int(native["http_code"])
            outcome = "success" if result["ok"] and 200 <= status < 300 else (
                "timeout" if result.get("returncode") == 28 else "failed"
            )
            return {**result, "outcome": outcome, "status": status, "elapsed_s": native["time_total"]}
        except (ValueError, KeyError, TypeError):
            pass
    return {**result, "outcome": "unavailable", "status": None}


def _read_file(path: str) -> dict[str, Any]:
    """Require both metadata and a byte; retain the OS errno rather than guessing mount health."""
    try:
        with open(path, "rb") as handle:
            stat = os.fstat(handle.fileno())
            byte = handle.read(1)
        return {"outcome": "success", "path": path, "device": stat.st_dev, "inode": stat.st_ino, "bytes_read": len(byte)}
    except OSError as exc:
        return {
            "outcome": "EIO" if exc.errno == errno.EIO else "unavailable",
            "path": path, "errno": exc.errno, "error": f"{type(exc).__name__}: {exc}",
        }


def _text(path: str) -> dict[str, Any]:
    try:
        return {"ok": True, "text": Path(path).read_text(encoding="utf-8", errors="replace")}
    except OSError as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _witness(pid: int) -> dict[str, Any]:
    # comm may contain spaces or parentheses. Field 22 follows the final closing parenthesis.
    stat = Path(f"/proc/{pid}/stat").read_text()
    return {
        "pid": pid, "start_ticks": stat.rsplit(")", 1)[1].split()[19],
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "mount_namespace": os.readlink(f"/proc/{pid}/ns/mnt"),
    }


def _mounts() -> dict[str, Any]:
    started = _utc()
    result: dict[str, Any] = {
        "fresh_c": _read_file(C_FILE), "fresh_e": _read_file(E_FILE), "started_utc": started,
    }
    unit = _command(["systemctl", "show", "oc-engine.service", "-p", "MainPID", "-p", "ExecMainStartTimestamp"])
    result["keeper_unit"] = unit
    try:
        if not unit["ok"]:
            raise ValueError(unit["error"])
        props = dict(line.split("=", 1) for line in unit["stdout"].splitlines() if "=" in line)
        pid = int(props["MainPID"])
        if pid <= 0:
            raise ValueError("oc-engine.service has no MainPID")
        before = _witness(pid)
        keeper_c = _read_file(f"/proc/{pid}/root{C_FILE}")
        keeper_e = _read_file(f"/proc/{pid}/root{E_FILE}")
        after = _witness(pid)
        unit_after = _command(["systemctl", "show", "oc-engine.service", "-p", "MainPID", "-p", "ExecMainStartTimestamp"])
        result.update(keeper_before=before, keeper_after=after, keeper_unit_after=unit_after)
        if before != after or not unit_after["ok"] or unit_after["stdout"] != unit["stdout"]:
            raise ValueError("Keeper process or mount namespace changed during observation")
        result.update(keeper_c=keeper_c, keeper_e=keeper_e)
    except (OSError, ValueError, KeyError) as exc:
        unavailable = {"outcome": "unavailable", "error": f"{type(exc).__name__}: {exc}"}
        result.update(keeper_c=unavailable, keeper_e=unavailable)
    result["finished_utc"] = _utc()
    return result


# @beacon[
#   id=engine.wsl_integration@sample,
#   slice_labels=opc-engine-check,
#   kind=ast,
#   comment=Direct parallel 20-second App GETs from WSL and Windows plus Windows 4096 control and byte/metadata reads through fresh and witnessed keeper mount views; no cached status and no repair.,
# ]
def sample() -> dict[str, Any]:
    """Collect independent observations before any Windows-dependent infrastructure checks."""
    with ThreadPoolExecutor(max_workers=3) as pool:
        linux = pool.submit(_http)
        windows = pool.submit(windows_probe, "sample")
        mounts = pool.submit(_mounts)
        win = windows.result()
        missing = {"outcome": "unavailable", "error": win.get("error")}
        data = win.get("data", {}) if win["ok"] else {}
        return {
            "collected_utc": _utc(), "wsl_app": linux.result(),
            "windows_app": data.get("app", missing),
            "windows_control": data.get("control", missing),
            "windows_probe": win, "mounts": mounts.result(),
        }


def categories(observation: dict[str, Any]) -> dict[str, str]:
    """Only directly observed stable outcomes belong in the core fault identity."""
    return {
        **{name: observation[name]["outcome"] for name in ("wsl_app", "windows_app", "windows_control")},
        **{name: observation["mounts"][name]["outcome"] for name in ("fresh_c", "fresh_e", "keeper_c", "keeper_e")},
    }


def evidence_folder() -> Path:
    from .capture import default_folder

    return default_folder() / "wsl-integration"


def retain(folder: Path, now: float) -> None:
    """The existing duty owns 30-day diagnostic cleanup; never use file age as health."""
    for path in folder.glob("wsl-*.json"):
        if path.stat().st_mtime < now - 30 * 86400:
            path.unlink()


def remember_success(folder: Path, observation: dict[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / "latest-success.tmp"
    temp.write_text(json.dumps(observation, sort_keys=True), encoding="utf-8")
    temp.replace(folder / "latest-success.json")


# @beacon[
#   id=engine.wsl_integration@capture,
#   slice_labels=opc-engine-check,
#   kind=ast,
#   comment=One bounded first-fault diagnostic bundle under engine captures with prior successful sample, native Windows sockets/events, Linux sockets/journals and mount namespaces; returns path and SHA-256, never decides live health.,
# ]
def capture(folder: Path, observation: dict[str, Any]) -> dict[str, str]:
    """Capture available evidence independently; a failed section never prevents the other side."""
    commands = {
        "listeners": ["ss", "-ltnp"], "connections": ["ss", "-tnp"],
        "units": ["systemctl", "show", "oc-manager-app.service", "cloudflared.service",
                  "-p", "Id", "-p", "MainPID", "-p", "ExecMainStartTimestamp", "-p", "ActiveState", "-p", "SubState"],
        "app_journal": ["journalctl", "-u", "oc-manager-app.service", "--since", "1 hour ago", "--no-pager", "-o", "short-iso-precise"],
        "kernel_errors": ["journalctl", "-k", "-p", "err", "--since", "1 hour ago", "--no-pager", "-o", "short-iso-precise"],
        "kernel_version": ["uname", "-a"],
    }
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {name: pool.submit(_command, argv) for name, argv in commands.items()}
        windows = pool.submit(windows_probe, "evidence")
        linux = {name: future.result() for name, future in futures.items()}
        native = windows.result()
    linux["mounts"] = _text("/proc/mounts")
    linux["fresh_mountinfo"] = _text("/proc/self/mountinfo")
    try:
        linux["fresh_mount_namespace"] = {"ok": True, "value": os.readlink("/proc/self/ns/mnt")}
    except OSError as exc:
        linux["fresh_mount_namespace"] = {"ok": False, "error": str(exc)}
    witness = observation["mounts"].get("keeper_after")
    if witness:
        pid = witness["pid"]
        try:
            before = _witness(pid)
            info = _text(f"/proc/{pid}/mountinfo")
            after = _witness(pid)
            linux["keeper_mountinfo"] = info if witness == before == after else {
                "ok": False, "error": "Keeper witness changed before mountinfo capture",
            }
        except OSError as exc:
            linux["keeper_mountinfo"] = {"ok": False, "error": str(exc)}
    else:
        linux["keeper_mountinfo"] = {"ok": False, "error": "Keeper witness unavailable"}
    bundle = {
        "collection_finished_utc": _utc(), "observation": observation,
        "preceding_success": _text(str(folder / "latest-success.json")),
        "linux": linux, "windows": native, "capture_limit": CAPTURE_LIMIT,
    }
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"wsl-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}-{uuid.uuid4().hex[:8]}.json"
    raw = (json.dumps(bundle, sort_keys=True, indent=2) + "\n").encode()
    path.write_bytes(raw)
    return {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest()}
