#!/usr/bin/env bash
# c7_rollback.sh — Standalone C7 rollback script (Unit 10 checkpoint 10d).
#
# Runs from its staged copy beside manifest.json on persistent E:\ with no Manager,
# Manager App, or engine running. Reads and decides zero program or session state;
# zero timeouts, zero polling loops, zero scans, zero companion runtime imports,
# zero Workflowy/NEXUS calls, zero interactive confirmation prompts.
set -euo pipefail

exec /usr/bin/python3 -I - "$@" <<'PY'
import argparse
import errno
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import tarfile
import tempfile
import tomllib

ARGV = sys.argv[1:]

SCHEMA_VERSION = 1
IPC_LIMIT = 64 * 1024 * 1024
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
SQLITE_HEADER = b"SQLite format 3\x00"
STATED_LOSS = (
    "What a rollback loses: whatever the new store has taken in since C7 step 6 "
    "(messages, decisions, rulings)."
)
BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")
PROC_ROOT = Path("/proc")


def powershell_sudoers_cmd(
    sudoers_backup: str,
    sudoers_target: str = "/etc/sudoers.d/92-oc-mail-workers",
) -> str:
    """Build a runnable Windows PowerShell command installing sudoers from the verified staged backup."""
    src_q = shlex.quote(str(sudoers_backup))
    dst_q = shlex.quote(str(sudoers_target))
    inner = f"visudo -cf {src_q} && install -o root -g root -m 0440 {src_q} {dst_q}"
    ps_inner = inner.replace("`", "``").replace('"', '`"').replace("$", "`$")
    return f'wsl.exe -d Ubuntu -u root -- bash -c "{ps_inner}"'


def die(msg: str) -> None:
    print(f"c7_rollback: ERROR: {msg}", file=sys.stderr, flush=True)
    raise SystemExit(1)


def log(msg: str) -> None:
    print(f"c7_rollback: {msg}", flush=True)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_bytes_atomic(dest: Path, data: bytes, mode: int | None = None) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".{dest.name}.tmp.{os.getpid()}"
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, dest)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return sha256_bytes(data)


def copy_file_atomic(src: Path, dest: Path, mode: int | None = None) -> str:
    try:
        data = src.read_bytes()
    except OSError as exc:
        die(f"cannot read {src}: {exc}")
    return write_bytes_atomic(dest, data, mode=mode)


def gunzip_file_atomic(src_gz: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".{dest.name}.tmp.{os.getpid()}"
    try:
        with gzip.open(src_gz, "rb") as fin, tmp.open("wb") as fout:
            shutil.copyfileobj(fin, fout, length=65536)
            fout.flush()
            os.fsync(fout.fileno())
        os.replace(tmp, dest)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def verify_sqlite_integrity(path: Path, label: str) -> None:
    if not path.is_file():
        die(f"restored {label} missing: {path}")
    try:
        with path.open("rb") as fh:
            header = fh.read(16)
    except OSError as exc:
        die(f"cannot read restored {label} ({path}): {exc}")
    if header != SQLITE_HEADER:
        die(f"restored {label} is not a valid SQLite 3 database: {path}")
    uri = f"{path.resolve().as_uri()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        try:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        die(f"restored {label} PRAGMA integrity_check failed ({path}): {exc}")
    if rows != [("ok",)]:
        die(f"restored {label} PRAGMA integrity_check returned {rows!r}: {path}")


def restore_tar_dir(archive_path: Path, target_dir: Path) -> None:
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    stage_parent = Path(tempfile.mkdtemp(prefix=f".c7-rb-{target_dir.name}-", dir=str(target_dir.parent)))
    stage_dir = stage_parent / "tree"
    stage_dir.mkdir()
    try:
        with tarfile.open(archive_path, mode="r:gz") as tf:
            members = tf.getmembers()
            for member in members:
                if member.name.startswith("/") or ".." in Path(member.name).parts:
                    die(f"unsafe path in archive {archive_path}: {member.name!r}")
            extract_kwargs = {"filter": "tar"} if hasattr(tarfile, "tar_filter") else {}
            tf.extractall(path=stage_dir, members=members, **extract_kwargs)
        if os.path.lexists(target_dir):
            if target_dir.is_symlink() or target_dir.is_file():
                target_dir.unlink()
            else:
                shutil.rmtree(target_dir)
        os.replace(stage_dir, target_dir)
    finally:
        if stage_parent.exists():
            shutil.rmtree(stage_parent, ignore_errors=True)


def run_cmd(cmd: list[str], *, input_text: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        die(f"cannot execute {cmd[0]}: {exc}")
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        die(f"command failed (exit {proc.returncode}): {' '.join(cmd)}: {detail}")
    return proc


class Tracer:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.records: list[dict] = []

    @property
    def active(self) -> bool:
        return self.path is not None

    def record(self, step: str, cmd: list[str], *, stdin_text: str | None = None, note: str | None = None) -> None:
        entry: dict = {"step": step, "cmd": cmd}
        if stdin_text is not None:
            entry["stdin"] = stdin_text
        if note is not None:
            entry["note"] = note
        self.records.append(entry)

    def flush(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in self.records).encode("utf-8")
        write_bytes_atomic(self.path, payload, mode=0o644)


def verify_recorded_file(path_str: object, expected_sha: object, label: str) -> Path:
    if not isinstance(path_str, str) or not path_str:
        die(f"manifest entry {label} missing path")
    if not isinstance(expected_sha, str) or not HEX64_RE.match(expected_sha):
        die(f"manifest entry {label} has invalid sha256: {expected_sha!r}")
    p = Path(path_str)
    if not p.is_file():
        die(f"manifest backup file missing for {label}: {p}")
    actual = sha256_file(p)
    if actual != expected_sha:
        die(f"SHA-256 mismatch for {label} ({p}): expected {expected_sha}, got {actual}")
    return p


def validate_manifest(manifest_path: Path) -> dict:
    if not manifest_path.is_file():
        die(f"manifest not present: {manifest_path}")
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        die(f"cannot parse manifest {manifest_path}: {exc}")
    if not isinstance(data, dict):
        die("manifest root must be a JSON object")
    if data.get("schema_version") != SCHEMA_VERSION:
        die(f"unsupported manifest schema_version: {data.get('schema_version')!r}")
    if data.get("manifest_complete") is not True:
        die(
            f"manifest {manifest_path} is not a complete runnable manifest "
            f"(manifest_complete={data.get('manifest_complete')!r}; finalize after step 4 first)"
        )

    required_keys = (
        "activation_id",
        "manifest_complete",
        "stated_loss",
        "paths",
        "staged_rollback_script",
        "unit_enablement",
        "repositories",
        "sqlite_stores",
        "memory_vectors",
        "oc_config",
        "packages_dir",
        "sudoers_mail_workers",
        "sentinel_config",
        "opencode_files",
        "state_dirs",
        "pre_c7_system_units",
        "pre_c7_user_units",
        "new_d2_system_units",
        "root_installs",
        "windows_tasks",
        "workflowy_10c_manifest_path",
    )
    for key in required_keys:
        if key not in data:
            die(f"manifest missing required top-level key: {key}")

    paths = data["paths"]
    if not isinstance(paths, dict):
        die("manifest.paths must be an object")
    for pkey in (
        "out_dir",
        "home_dir",
        "runtime_root",
        "systemd_system_dir",
        "systemd_user_dir",
        "journald_dir",
        "tripwire_dir",
        "memory_cap_dir",
    ):
        if not isinstance(paths.get(pkey), str) or not paths[pkey]:
            die(f"manifest.paths.{pkey} missing")

    # Validate repositories
    repos = data["repositories"]
    if not isinstance(repos, dict):
        die("manifest.repositories must be an object")
    comp = repos.get("opencode_companion")
    qw = repos.get("quick_worker")
    nexus = repos.get("nexus")
    if not isinstance(comp, dict) or not isinstance(qw, dict) or not isinstance(nexus, dict):
        die("manifest.repositories missing required repo records")
    if comp.get("branch") != "main" or comp.get("remote_ref") != "refs/remotes/origin/main":
        die(f"invalid opencode_companion ref config: {comp!r}")
    if not isinstance(comp.get("commit"), str) or not HEX40_RE.match(comp["commit"]):
        die(f"invalid opencode_companion commit: {comp.get('commit')!r}")
    if not isinstance(comp.get("path"), str) or not Path(comp["path"]).is_dir():
        die(f"opencode_companion checkout missing: {comp.get('path')!r}")
    if not isinstance(comp.get("published_snapshot_path"), str) or not comp["published_snapshot_path"]:
        die("manifest missing opencode_companion.published_snapshot_path")

    if qw.get("branch") != "master" or qw.get("remote_ref") != "refs/remotes/origin/master":
        die(f"invalid quick_worker ref config: {qw!r}")
    if not isinstance(qw.get("commit"), str) or not HEX40_RE.match(qw["commit"]):
        die(f"invalid quick_worker commit: {qw.get('commit')!r}")
    if not isinstance(qw.get("path"), str) or not Path(qw["path"]).is_dir():
        die(f"quick_worker checkout missing: {qw.get('path')!r}")

    if nexus.get("changed_by_c7") is not False:
        die(
            f"manifest records nexus.changed_by_c7={nexus.get('changed_by_c7')!r}; "
            "an explicit NEXUS restore amendment is required before rolling back NEXUS"
        )

    # Verify staged rollback script SHA-256
    staged = data["staged_rollback_script"]
    if not isinstance(staged, dict):
        die("manifest.staged_rollback_script must be an object")
    verify_recorded_file(staged.get("path"), staged.get("sha256"), "staged_rollback_script")

    # Verify all 8 SQLite store backups/archives (core 4 required present + G5 4 present or explicitly absent)
    stores = data["sqlite_stores"]
    if not isinstance(stores, dict):
        die("manifest.sqlite_stores must be an object")
    for store_key, expected_fmt, must_be_present in (
        ("engine_sqlite", "sqlite", True),
        ("host_sqlite", "sqlite", True),
        ("v2_sqlite", "sqlite_gz", True),
        ("chatgpt_switch_sqlite", "sqlite_gz", True),
        ("usage_sqlite", "sqlite", False),
        ("memory_index_sqlite", "sqlite", False),
        ("memory_claims_sqlite", "sqlite", False),
        ("history_archive_sqlite", "sqlite", False),
    ):
        entry = stores.get(store_key)
        if not isinstance(entry, dict) or entry.get("format") != expected_fmt:
            die(f"manifest.sqlite_stores.{store_key} malformed")
        if not isinstance(entry.get("target_path"), str) or not entry["target_path"]:
            die(f"manifest.sqlite_stores.{store_key} missing target_path")
        present = entry.get("present")
        if not isinstance(present, bool):
            die(f"manifest.sqlite_stores.{store_key} missing boolean present")
        if must_be_present and not present:
            die(f"manifest.sqlite_stores.{store_key} must be present")
        if present:
            if entry.get("integrity_check") != "ok":
                die(
                    f"manifest.sqlite_stores.{store_key} missing integrity_check=='ok': "
                    f"{entry.get('integrity_check')!r}"
                )
            verify_recorded_file(entry.get("source_path"), entry.get("sha256"), f"sqlite_stores.{store_key}")
        else:
            if entry.get("source_path") is not None or entry.get("sha256") is not None:
                die(f"manifest.sqlite_stores.{store_key} marked absent but carries source_path/sha256")

    # Verify memory_vectors tarball record (packet-c7tail G5)
    mv = data["memory_vectors"]
    if not isinstance(mv, dict) or mv.get("format") != "tar_gz":
        die("manifest.memory_vectors malformed")
    if not isinstance(mv.get("target_path"), str) or not mv["target_path"]:
        die("manifest.memory_vectors missing target_path")
    if not isinstance(mv.get("present"), bool):
        die("manifest.memory_vectors missing boolean present")
    if mv["present"]:
        verify_recorded_file(mv.get("source_path"), mv.get("sha256"), "memory_vectors")
    elif mv.get("source_path") is not None or mv.get("sha256") is not None:
        die("manifest.memory_vectors marked absent but carries source_path/sha256")

    # Verify oc_config, packages_dir, sudoers_mail_workers, sentinel_config
    for key in ("oc_config", "packages_dir", "sentinel_config"):
        entry = data[key]
        if not isinstance(entry, dict) or not isinstance(entry.get("target_path"), str) or not entry["target_path"]:
            die(f"manifest.{key} malformed")
        if not isinstance(entry.get("present"), bool):
            die(f"manifest.{key} missing boolean present")
        if entry["present"]:
            verify_recorded_file(entry.get("backup_path"), entry.get("sha256"), key)

    sudoers = data["sudoers_mail_workers"]
    if not isinstance(sudoers, dict) or sudoers.get("present") is not True:
        die("manifest.sudoers_mail_workers must be present")
    if not isinstance(sudoers.get("target_path"), str) or not sudoers["target_path"]:
        die("manifest.sudoers_mail_workers missing target_path")
    verify_recorded_file(sudoers.get("backup_path"), sudoers.get("sha256"), "sudoers_mail_workers")

    # Verify windows_tasks section (packet-c7tail G4)
    wtasks = data["windows_tasks"]
    if not isinstance(wtasks, dict):
        die("manifest.windows_tasks must be an object")
    wd = wtasks.get("wsl_backup_watchdog")
    tw = wtasks.get("oc_tripwire_e")
    if not isinstance(wd, dict) or not isinstance(tw, dict):
        die("manifest.windows_tasks missing wsl_backup_watchdog or oc_tripwire_e")
    for field in ("task_name", "script_rel_path", "backup_root", "distro", "expected_execution_time_limit", "powershell_bin"):
        if not isinstance(wd.get(field), str) or not wd[field]:
            die(f"manifest.windows_tasks.wsl_backup_watchdog.{field} missing")
    if wd.get("wsl_user") is not None and (not isinstance(wd["wsl_user"], str) or not wd["wsl_user"]):
        die("manifest.windows_tasks.wsl_backup_watchdog.wsl_user must be null or non-empty string")
    for field in ("task_name", "deployed_script_windows_path", "expected_execution_time_limit"):
        if not isinstance(tw.get(field), str) or not tw[field]:
            die(f"manifest.windows_tasks.oc_tripwire_e.{field} missing")

    # Verify opencode_files, state_dirs, pre-C7 units
    for list_key in ("opencode_files", "state_dirs", "pre_c7_system_units", "pre_c7_user_units"):
        entries = data[list_key]
        if not isinstance(entries, list):
            die(f"manifest.{list_key} must be a list")
        for idx, entry in enumerate(entries):
            if not isinstance(entry, dict) or not isinstance(entry.get("target_path"), str):
                die(f"manifest.{list_key}[{idx}] malformed")
            if entry.get("present") is True:
                label = entry.get("unit") or entry.get("name") or f"{list_key}[{idx}]"
                verify_recorded_file(entry.get("backup_path"), entry.get("sha256"), f"{list_key}.{label}")

    # Validate unit_enablement matches pre-C7 unit entries (packet-c7tail G3)
    ue = data["unit_enablement"]
    if not isinstance(ue, dict) or not isinstance(ue.get("system"), list) or not isinstance(ue.get("user"), list):
        die("manifest.unit_enablement malformed")
    ue_by_mgr = {}
    for mgr in ("system", "user"):
        mgr_map = {}
        for idx, row in enumerate(ue[mgr]):
            if not isinstance(row, dict) or not isinstance(row.get("unit"), str):
                die(f"manifest.unit_enablement.{mgr}[{idx}] malformed")
            mgr_map[row["unit"]] = row
        ue_by_mgr[mgr] = mgr_map

    for list_key, mgr in (("pre_c7_system_units", "system"), ("pre_c7_user_units", "user")):
        for entry in data[list_key]:
            unit = entry.get("unit")
            orig = ue_by_mgr[mgr].get(unit)
            if orig is None:
                die(f"manifest.{list_key}.{unit} missing from unit_enablement.{mgr}")
            if entry.get("enabled_state") != orig.get("enabled_state"):
                die(
                    f"manifest.{list_key}.{unit} enabled_state ({entry.get('enabled_state')!r}) "
                    f"disagrees with unit_enablement.{mgr} ({orig.get('enabled_state')!r})"
                )

    if not isinstance(data["new_d2_system_units"], list):
        die("manifest.new_d2_system_units must be a list")
    for idx, entry in enumerate(data["new_d2_system_units"]):
        if not isinstance(entry, dict) or not isinstance(entry.get("unit"), str) or not isinstance(entry.get("target_path"), str):
            die(f"manifest.new_d2_system_units[{idx}] malformed")

    return data


def preflight_root_and_sudoers(manifest: dict) -> None:
    systemd_system_dir = manifest["paths"]["systemd_system_dir"]
    sudoers = manifest["sudoers_mail_workers"]
    sudoers_backup = sudoers["backup_path"]
    sudoers_target = Path(sudoers["target_path"])
    sudoers_dir = str(sudoers_target.parent)

    # Check sudoers write capability and visudo syntax FIRST so any sudo -n failure prints the exact
    # PowerShell recovery command pointing at the verified staged sudoers_backup BEFORE mutating any live store.
    ps_cmd = powershell_sudoers_cmd(sudoers_backup)
    sudoers_write_check = run_cmd(["sudo", "-n", "test", "-w", sudoers_dir], check=False)
    if sudoers_write_check.returncode != 0:
        detail = (sudoers_write_check.stderr or sudoers_write_check.stdout).strip()
        print(
            "c7_rollback: ERROR: non-interactive root (sudo -n) cannot write "
            f"{sudoers_target} ({detail}); stopping BEFORE mutating any live store.\n"
            "Restore /etc/sudoers.d/92-oc-mail-workers first from Windows PowerShell:\n"
            f"  {ps_cmd}\n"
            f"Staged pre-C7 backup copy: {sudoers_backup}",
            file=sys.stderr,
            flush=True,
        )
        raise SystemExit(1)

    visudo_check = run_cmd(["sudo", "-n", "visudo", "-cf", sudoers_backup], check=False)
    if visudo_check.returncode != 0:
        detail = (visudo_check.stderr or visudo_check.stdout).strip()
        print(
            f"c7_rollback: ERROR: sudo -n visudo -cf {sudoers_backup} failed "
            f"(exit {visudo_check.returncode}: {detail}); stopping BEFORE mutating any live store.\n"
            "If sudo -n cannot install /etc/sudoers.d/92-oc-mail-workers, run from Windows PowerShell:\n"
            f"  {ps_cmd}\n"
            f"Staged pre-C7 backup copy: {sudoers_backup}",
            file=sys.stderr,
            flush=True,
        )
        raise SystemExit(1)

    sys_check = run_cmd(["sudo", "-n", "test", "-w", systemd_system_dir], check=False)
    if sys_check.returncode != 0:
        detail = (sys_check.stderr or sys_check.stdout).strip()
        die(
            f"non-interactive root (sudo -n) cannot write {systemd_system_dir} "
            f"(exit {sys_check.returncode}: {detail}); no live state was mutated"
        )


def _parse_stat_text(text: str) -> tuple[str, int] | None:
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


def _read_boot_id() -> str | None:
    try:
        val = BOOT_ID_PATH.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return val or None


def _parse_start_ticks(raw: object) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped.isdigit():
            return int(stripped)
    return None


def _recv_exact(sock: socket.socket, length: int) -> bytes:
    buf = bytearray()
    while len(buf) < length:
        chunk = sock.recv(min(65536, length - len(buf)))
        if not chunk:
            die("Claude host IPC connection closed before complete packet was read")
        buf.extend(chunk)
    return bytes(buf)


def _query_host_health_ipc(host_socket: Path) -> dict | None:
    """Query host `health` once over 8-byte !Q length-prefixed AF_UNIX IPC (zero companion imports)."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        try:
            sock.connect(str(host_socket))
        except FileNotFoundError:
            return None
        except ConnectionRefusedError:
            return None
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ECONNREFUSED):
                return None
            die(f"cannot connect to Claude host socket {host_socket}: {exc}")

        payload = json.dumps(
            {"method": "health", "params": {}, "caller": "c7_rollback"},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(payload) > IPC_LIMIT:
            die("Claude host health request exceeds IPC limit")
        sock.sendall(struct.pack("!Q", len(payload)) + payload)

        raw_len = _recv_exact(sock, 8)
        resp_len = struct.unpack("!Q", raw_len)[0]
        if resp_len > IPC_LIMIT:
            die(f"Claude host health response length {resp_len} exceeds 64 MiB limit")
        raw_body = _recv_exact(sock, resp_len)
        try:
            envelope = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            die(f"Claude host health returned invalid JSON: {exc}")
        if not isinstance(envelope, dict) or envelope.get("ok") is not True or not isinstance(envelope.get("result"), dict):
            die(f"Claude host health returned non-ok envelope: {envelope!r}")
        return envelope["result"]
    finally:
        sock.close()


def _verify_pid_gone(pid: int, expected_start: int, expected_boot: str, label: str = "Claude host") -> None:
    current_boot = _read_boot_id()
    if current_boot is None:
        die("I-9 post-stop check failed (not_known): cannot read kernel boot_id")
    if current_boot != expected_boot:
        return
    stat_path = PROC_ROOT / str(pid) / "stat"
    try:
        stat_text = stat_path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return
    except OSError as exc:
        die(f"I-9 post-stop check failed (not_known): cannot read {stat_path}: {exc}")
    parsed = _parse_stat_text(stat_text)
    if parsed is None:
        die(f"I-9 post-stop check failed (not_known): malformed {stat_path}")
    state, actual_start = parsed
    if state in ("Z", "X") or actual_start != expected_start:
        return
    die(f"I-9 post-stop check failed: {label} pid {pid} is still alive (state={state})")


def stop_claude_host_pidfd(host_socket: Path, tracer: Tracer) -> None:
    if tracer.active:
        tracer.record("a", ["pidfd-stop-claude-host", str(host_socket)])
        return

    health = _query_host_health_ipc(host_socket)
    if health is None:
        log(f"Claude host already stopped (socket unavailable: {host_socket})")
        return

    host_pid = health.get("host_pid")
    if isinstance(host_pid, bool) or not isinstance(host_pid, int) or host_pid <= 0:
        die(f"Claude host health returned invalid host_pid: {host_pid!r}")

    pw = health.get("process_witness")
    if not isinstance(pw, dict):
        die(f"Claude host health missing process_witness: {pw!r}")
    if pw.get("pid") != host_pid:
        die(f"Claude host process_witness pid ({pw.get('pid')!r}) != host_pid ({host_pid})")

    # Accept BOTH Destination 2 (`pid_start`) and pre-C7 (`start_ticks`) witness spellings.
    raw_ticks = pw.get("pid_start") if "pid_start" in pw else pw.get("start_ticks")
    expected_start = _parse_start_ticks(raw_ticks)
    if expected_start is None:
        die(f"Claude host process_witness missing valid pid_start/start_ticks: {pw!r}")

    expected_boot = pw.get("boot_id")
    if not isinstance(expected_boot, str) or not expected_boot.strip():
        die(f"Claude host process_witness missing boot_id: {pw!r}")
    expected_boot = expected_boot.strip()

    current_boot = _read_boot_id()
    if current_boot is None:
        die("cannot read /proc/sys/kernel/random/boot_id (not_known); refusing to signal Claude host")
    if current_boot != expected_boot:
        log(f"Claude host pid {host_pid} belongs to an earlier boot ({expected_boot}); already gone")
        return

    try:
        fd = os.pidfd_open(host_pid)
    except ProcessLookupError:
        log(f"Claude host pid {host_pid} already exited before pidfd_open")
        return
    except OSError as exc:
        die(f"os.pidfd_open({host_pid}) failed (not_known): {exc}")

    try:
        confirm_boot = _read_boot_id()
        if confirm_boot is None:
            die("cannot re-read /proc/sys/kernel/random/boot_id while holding pidfd (not_known)")
        if confirm_boot != expected_boot:
            log(f"Claude host pid {host_pid} boot_id changed; already gone")
            return

        stat_path = PROC_ROOT / str(host_pid) / "stat"
        try:
            stat_text = stat_path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            log(f"Claude host pid {host_pid} exited before stat verification")
            return
        except OSError as exc:
            die(f"cannot read {stat_path} while holding pidfd (not_known): {exc}")

        parsed = _parse_stat_text(stat_text)
        if parsed is None:
            die(f"malformed {stat_path} while holding pidfd (not_known)")
        state, actual_start = parsed
        if state in ("Z", "X"):
            log(f"Claude host pid {host_pid} already zombie/dead (state={state})")
            return
        if actual_start != expected_start:
            die(
                f"Claude host witness mismatch for pid {host_pid}: "
                f"expected start_ticks={expected_start}, observed {actual_start}; refusing to signal wrong PID"
            )

        log(f"Sending verified SIGTERM via pidfd to Claude host pid {host_pid}")
        try:
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        except ProcessLookupError:
            log(f"Claude host pid {host_pid} exited before SIGTERM delivery")
        else:
            poller = select.poll()
            poller.register(fd, select.POLLIN)
            poller.poll()
    finally:
        try:
            os.close(fd)
        except OSError:
            pass

    _verify_pid_gone(host_pid, expected_start, expected_boot)
    log(f"Verified Claude host pid {host_pid} gone (I-9)")


def _unit_stop_order_key(entry: dict) -> tuple[int, str]:
    unit = entry["unit"]
    if unit.endswith(".timer"):
        return (0, unit)
    if unit.endswith(".service"):
        return (1, unit)
    return (2, unit)


def _systemctl_stop_ignore_not_loaded(cmd: list[str]) -> None:
    proc = run_cmd(cmd, check=False)
    if proc.returncode == 0:
        return
    combined = f"{proc.stdout}\n{proc.stderr}".lower()
    if proc.returncode == 5 or "not loaded" in combined or "not found" in combined or "could not be found" in combined:
        return
    die(f"command failed (exit {proc.returncode}): {' '.join(cmd)}: {(proc.stderr or proc.stdout).strip()}")


def _read_pid_list(path: Path) -> list[int]:
    if not path.is_file():
        return []
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        die(f"cannot read static PID file {path}: {exc}")
    pids: list[int] = []
    for line in raw.splitlines():
        token = line.strip()
        if not token:
            continue
        if token.isdigit():
            val = int(token)
            if val > 0:
                pids.append(val)
        else:
            log(f"Ignoring non-numeric PID entry {token!r} in {path}")
    return pids


def _stop_standalone_registration_pidfd(label: str, reg_path: Path) -> int | None:
    if not reg_path.is_file():
        return None
    try:
        data = json.loads(reg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log(f"Ignoring unreadable/malformed {label} registration {reg_path}: {exc}")
        return None
    if not isinstance(data, dict):
        return None
    pid = data.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    raw_ticks = data.get("pid_start") if "pid_start" in data else data.get("start_ticks")
    expected_start = _parse_start_ticks(raw_ticks)
    expected_boot = data.get("boot_id")
    if expected_start is None or not isinstance(expected_boot, str) or not expected_boot.strip():
        return None
    expected_boot = expected_boot.strip()

    current_boot = _read_boot_id()
    if current_boot is None:
        die(f"cannot read /proc/sys/kernel/random/boot_id (not_known); refusing to signal {label}")
    if current_boot != expected_boot:
        log(f"{label} pid {pid} belongs to an earlier boot ({expected_boot}); already gone")
        return pid

    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        log(f"{label} pid {pid} already exited before pidfd_open")
        return pid
    except OSError as exc:
        die(f"os.pidfd_open({pid}) failed for {label} (not_known): {exc}")

    try:
        confirm_boot = _read_boot_id()
        if confirm_boot is None:
            die(f"cannot re-read /proc/sys/kernel/random/boot_id while holding pidfd for {label} (not_known)")
        if confirm_boot != expected_boot:
            log(f"{label} pid {pid} boot_id changed; already gone")
            return pid

        stat_path = PROC_ROOT / str(pid) / "stat"
        try:
            stat_text = stat_path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            log(f"{label} pid {pid} exited before stat verification")
            return pid
        except OSError as exc:
            die(f"cannot read {stat_path} while holding pidfd for {label} (not_known): {exc}")

        parsed = _parse_stat_text(stat_text)
        if parsed is None:
            die(f"malformed {stat_path} while holding pidfd for {label} (not_known)")
        state, actual_start = parsed
        if state in ("Z", "X") or actual_start != expected_start:
            log(f"{label} pid {pid} already gone (state={state}, start_ticks={actual_start} != {expected_start})")
            return pid

        log(f"Sending verified SIGTERM via pidfd to {label} pid {pid}")
        try:
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        except ProcessLookupError:
            log(f"{label} pid {pid} exited before SIGTERM delivery")
        else:
            poller = select.poll()
            poller.register(fd, select.POLLIN)
            poller.poll()
    finally:
        try:
            os.close(fd)
        except OSError:
            pass

    _verify_pid_gone(pid, expected_start, expected_boot, label=label)
    log(f"Verified {label} pid {pid} gone (I-9)")
    return pid


def _stop_standalone_pid_if_argv_suffix(label: str, pid: int, required_argv_suffix: str) -> None:
    current_boot = _read_boot_id()
    if current_boot is None:
        die(f"cannot read /proc/sys/kernel/random/boot_id (not_known); refusing to signal {label}")

    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        log(f"{label} pid {pid} already exited before pidfd_open")
        return
    except OSError as exc:
        die(f"os.pidfd_open({pid}) failed for {label} (not_known): {exc}")

    actual_start: int | None = None
    signalled = False
    try:
        stat_path = PROC_ROOT / str(pid) / "stat"
        try:
            stat_text = stat_path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            log(f"{label} pid {pid} exited before stat verification")
            return
        except OSError as exc:
            die(f"cannot read {stat_path} while holding pidfd for {label} (not_known): {exc}")

        parsed = _parse_stat_text(stat_text)
        if parsed is None:
            die(f"malformed {stat_path} while holding pidfd for {label} (not_known)")
        state, actual_start = parsed
        if state in ("Z", "X"):
            log(f"{label} pid {pid} already zombie/dead (state={state})")
            return

        cmdline_path = PROC_ROOT / str(pid) / "cmdline"
        try:
            raw_cmdline = cmdline_path.read_bytes()
        except FileNotFoundError:
            log(f"{label} pid {pid} exited before cmdline verification")
            return
        except PermissionError:
            log(f"Skipping stale {label} pid {pid}: cmdline unreadable (different owner)")
            return
        except OSError as exc:
            die(f"cannot read {cmdline_path} while holding pidfd for {label} (not_known): {exc}")

        argv = [part.decode("utf-8", errors="replace") for part in raw_cmdline.split(b"\x00") if part]
        matches = any(arg == required_argv_suffix or arg.endswith("/" + required_argv_suffix) for arg in argv)
        if not matches:
            log(f"Skipping stale {label} pid {pid}: cmdline does not match {required_argv_suffix}")
            return

        log(f"Sending verified SIGTERM via pidfd to {label} pid {pid}")
        try:
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        except ProcessLookupError:
            log(f"{label} pid {pid} exited before SIGTERM delivery")
        else:
            signalled = True
            poller = select.poll()
            poller.register(fd, select.POLLIN)
            poller.poll()
    finally:
        try:
            os.close(fd)
        except OSError:
            pass

    if signalled and actual_start is not None:
        _verify_pid_gone(pid, actual_start, current_boot, label=label)
        log(f"Verified {label} pid {pid} gone (I-9)")


def stop_pre_c7_standalone_daemons(manifest: dict, tracer: Tracer) -> None:
    """Stop any live pre-C7 standalone proxy/App/manager-v2 processes using exact static PID/registration files.

    Never invokes post-merge systemd wrappers (proxy/oc_payload_proxy.sh stop, transcription-pane/start.sh stop),
    which call unprivileged systemctl stop against absent or already-removed Destination 2 units before step (b).
    """
    home_dir = Path(manifest["paths"]["home_dir"])
    proxy_state = home_dir / ".local/state/opencode-payload-proxy"
    comp_state = home_dir / ".local/state/opencode-companion"
    specs = (
        (
            "payload-proxy",
            "proxy/oc_payload_proxy.py",
            proxy_state / "proxy.registration.json",
            (proxy_state / "proxy.pid", proxy_state / "proxy.draining.pid"),
        ),
        (
            "transcription-pane",
            "transcription-pane/server.py",
            comp_state / "pane.registration.json",
            (comp_state / "transcription-pane.pid",),
        ),
        (
            "manager-v2",
            "manager-v2/server.py",
            None,
            (comp_state / "manager-v2.pid",),
        ),
    )

    if tracer.active:
        for name, _suffix, reg_path, pid_paths in specs:
            paths = ([str(reg_path)] if reg_path is not None else []) + [str(p) for p in pid_paths]
            tracer.record("a", ["pidfd-stop-pre-c7-standalone", name, *paths])
        return

    for name, argv_suffix, reg_path, pid_paths in specs:
        label = f"pre-C7 {name}"
        handled_pids: set[int] = set()
        if reg_path is not None:
            reg_pid = _stop_standalone_registration_pidfd(label, reg_path)
            if reg_pid is not None:
                handled_pids.add(reg_pid)
        for pid_file in pid_paths:
            for pid in _read_pid_list(pid_file):
                if pid in handled_pids:
                    continue
                _stop_standalone_pid_if_argv_suffix(label, pid, argv_suffix)
                handled_pids.add(pid)
        for stale_file in (([reg_path] if reg_path is not None else []) + list(pid_paths)):
            try:
                stale_file.unlink()
            except FileNotFoundError:
                pass


def step_a_stop_services(manifest: dict, host_socket: Path, tracer: Tracer) -> None:
    log("Step (a): stopping NEW D2 services, pre-C7 services, OpenCode, Claude host, and standalone daemons")

    # 1. Disable/stop and remove every listed NEW Destination 2 system unit present on disk.
    for entry in manifest["new_d2_system_units"]:
        unit = entry["unit"]
        target = Path(entry["target_path"])
        if not os.path.lexists(target):
            continue
        if tracer.active:
            tracer.record("a", ["sudo", "-n", "systemctl", "disable", "--now", unit])
            tracer.record("a", ["sudo", "-n", "rm", "-f", str(target)])
            target.unlink()
        else:
            proc = run_cmd(["sudo", "-n", "systemctl", "disable", "--now", unit], check=False)
            if proc.returncode != 0:
                _systemctl_stop_ignore_not_loaded(["sudo", "-n", "systemctl", "stop", unit])
            run_cmd(["sudo", "-n", "rm", "-f", str(target)])

    # 2. Stop every listed present pre-C7 system unit (timers before services).
    pre_sys = [e for e in manifest["pre_c7_system_units"] if e.get("present") is True and e.get("kind") == "unit"]
    for entry in sorted(pre_sys, key=_unit_stop_order_key):
        cmd = ["sudo", "-n", "systemctl", "stop", entry["unit"]]
        if tracer.active:
            tracer.record("a", cmd)
        else:
            _systemctl_stop_ignore_not_loaded(cmd)

    # 3. Stop every listed present pre-C7 user unit (timers before services).
    pre_usr = [e for e in manifest["pre_c7_user_units"] if e.get("present") is True and e.get("kind") == "unit"]
    for entry in sorted(pre_usr, key=_unit_stop_order_key):
        cmd = ["systemctl", "--user", "stop", entry["unit"]]
        if tracer.active:
            tracer.record("a", cmd)
        else:
            _systemctl_stop_ignore_not_loaded(cmd)

    # 4. Stop OpenCode service if binary exists.
    if tracer.active:
        tracer.record("a", ["opencode", "service", "stop"])
    elif shutil.which("opencode") is not None:
        run_cmd(["opencode", "service", "stop"])

    # 5. Stop Claude host via verified kernel pidfd SIGTERM + synchronous wait.
    stop_claude_host_pidfd(host_socket, tracer)

    # 6. Stop any live pre-C7 standalone daemons directly via static PID/registration files + pidfd
    #    (never invoking post-merge systemd wrapper scripts before step (b) resets the repo).
    stop_pre_c7_standalone_daemons(manifest, tracer)

    # 7. Reload both systemd managers.
    for cmd in (["sudo", "-n", "systemctl", "daemon-reload"], ["systemctl", "--user", "daemon-reload"]):
        if tracer.active:
            tracer.record("a", cmd)
        else:
            run_cmd(cmd)


def step_b_restore_repos(manifest: dict, offline: bool, tracer: Tracer) -> None:
    log("Step (b): restoring opencode-companion, published snapshot, and sibling quick-worker")
    comp = manifest["repositories"]["opencode_companion"]
    comp_repo = Path(comp["path"])
    comp_sha = comp["commit"]

    run_cmd(["git", "-C", str(comp_repo), "checkout", "main"])
    run_cmd(["git", "-C", str(comp_repo), "reset", "--hard", comp_sha])
    if offline:
        print(
            f"c7_rollback: WARNING: --offline mode active; skipping remote push and updating "
            f"local refs/remotes/origin/main to {comp_sha} only.",
            file=sys.stderr,
            flush=True,
        )
        run_cmd(["git", "-C", str(comp_repo), "update-ref", "refs/remotes/origin/main", comp_sha])
    else:
        run_cmd(["git", "-C", str(comp_repo), "push", "--force-with-lease", "origin", "main"])

    head_sha = run_cmd(["git", "-C", str(comp_repo), "rev-parse", "--verify", "HEAD^{commit}"]).stdout.strip()
    origin_sha = run_cmd(
        ["git", "-C", str(comp_repo), "rev-parse", "--verify", "refs/remotes/origin/main^{commit}"]
    ).stdout.strip()
    if head_sha != comp_sha or origin_sha != comp_sha:
        die(f"opencode-companion restore mismatch: HEAD={head_sha}, origin/main={origin_sha}, expected={comp_sha}")

    # Published snapshot refresh & readback (Conductor -044 ruling D3: pre-C7 source_entry.sh --read-mode
    # + refs/remotes/origin/main + .published-source.json verification; source status --json is absent on pre-C7).
    source_cmd = ["bash", str(comp_repo / "scripts/source_entry.sh")]
    if not offline:
        source_cmd.append("--refresh")
    source_cmd.extend(["scripts/source_entry.sh", "--", "--read-mode"])
    snapshot_manifest = Path(comp["published_snapshot_path"]) / ".published-source.json"
    if tracer.active:
        tracer.record("b", source_cmd, note=f"verify {snapshot_manifest} commit=={comp_sha} mode==published")
    else:
        mode_out = run_cmd(source_cmd).stdout.strip()
        if mode_out != "published":
            die(f"published snapshot readback returned mode {mode_out!r}, expected 'published'")
        origin_after = run_cmd(
            ["git", "-C", str(comp_repo), "rev-parse", "--verify", "refs/remotes/origin/main^{commit}"]
        ).stdout.strip()
        if origin_after != comp_sha:
            die(f"refs/remotes/origin/main moved to {origin_after}, expected {comp_sha}")
        if not snapshot_manifest.is_file():
            die(f"published snapshot manifest missing after refresh: {snapshot_manifest}")
        try:
            snap_data = json.loads(snapshot_manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            die(f"cannot parse {snapshot_manifest}: {exc}")
        if snap_data.get("commit") != comp_sha or snap_data.get("mode") != "published":
            die(
                f"published snapshot manifest mismatch at {snapshot_manifest}: "
                f"commit={snap_data.get('commit')!r} mode={snap_data.get('mode')!r} (expected {comp_sha}, 'published')"
            )

    # Restore sibling quick-worker on master / origin/master.
    qw = manifest["repositories"]["quick_worker"]
    qw_repo = Path(qw["path"])
    qw_sha = qw["commit"]
    run_cmd(["git", "-C", str(qw_repo), "checkout", "master"])
    run_cmd(["git", "-C", str(qw_repo), "reset", "--hard", qw_sha])
    if offline:
        print(
            f"c7_rollback: WARNING: --offline mode active; skipping remote push and updating "
            f"local refs/remotes/origin/master to {qw_sha} only.",
            file=sys.stderr,
            flush=True,
        )
        run_cmd(["git", "-C", str(qw_repo), "update-ref", "refs/remotes/origin/master", qw_sha])
    else:
        run_cmd(["git", "-C", str(qw_repo), "push", "--force-with-lease", "origin", "master"])

    qw_head = run_cmd(["git", "-C", str(qw_repo), "rev-parse", "--verify", "HEAD^{commit}"]).stdout.strip()
    qw_origin = run_cmd(
        ["git", "-C", str(qw_repo), "rev-parse", "--verify", "refs/remotes/origin/master^{commit}"]
    ).stdout.strip()
    if qw_head != qw_sha or qw_origin != qw_sha:
        die(f"quick-worker restore mismatch: HEAD={qw_head}, origin/master={qw_origin}, expected={qw_sha}")


def _remove_sqlite_sidecars(target: Path) -> None:
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(target) + suffix)
        if os.path.lexists(sidecar):
            sidecar.unlink()


def step_c_restore_stores_and_files(manifest: dict, tracer: Tracer) -> None:
    log("Step (c): restoring SQLite stores, vectors, sentinel config, config, sudoers, OpenCode files, state dirs, and pre-C7 units")

    # 1. All 8 SQLite stores (core 4 + G5 auxiliary 4); strip stale WAL/SHM, restore originals or recorded absence.
    stores = manifest["sqlite_stores"]
    for key in (
        "engine_sqlite",
        "host_sqlite",
        "v2_sqlite",
        "chatgpt_switch_sqlite",
        "usage_sqlite",
        "memory_index_sqlite",
        "memory_claims_sqlite",
        "history_archive_sqlite",
    ):
        entry = stores[key]
        target = Path(entry["target_path"])
        _remove_sqlite_sidecars(target)
        if entry["present"] is True:
            src = Path(entry["source_path"])
            if entry["format"] == "sqlite":
                digest = copy_file_atomic(src, target)
                if digest != entry["sha256"]:
                    die(f"restored {key} SHA-256 mismatch: {digest} != {entry['sha256']}")
            else:
                gunzip_file_atomic(src, target)
            verify_sqlite_integrity(target, key)
        elif os.path.lexists(target):
            target.unlink()

    # 1b. Matching memory vector directory tarball or recorded absence (before any pre-C7 memory reader starts).
    mv = manifest["memory_vectors"]
    mv_target = Path(mv["target_path"])
    if mv["present"] is True:
        restore_tar_dir(Path(mv["source_path"]), mv_target)
    elif os.path.lexists(mv_target):
        if mv_target.is_symlink() or mv_target.is_file():
            mv_target.unlink()
        else:
            shutil.rmtree(mv_target)

    # 2. Untracked scripts/.oc_config.json and packages/
    oc_cfg = manifest["oc_config"]
    oc_cfg_target = Path(oc_cfg["target_path"])
    if oc_cfg.get("present") is True:
        digest = copy_file_atomic(Path(oc_cfg["backup_path"]), oc_cfg_target)
        if digest != oc_cfg["sha256"]:
            die(f"restored oc_config SHA-256 mismatch: {digest} != {oc_cfg['sha256']}")
    elif os.path.lexists(oc_cfg_target):
        oc_cfg_target.unlink()

    pkg = manifest["packages_dir"]
    pkg_target = Path(pkg["target_path"])
    if pkg.get("present") is True:
        restore_tar_dir(Path(pkg["backup_path"]), pkg_target)
    elif os.path.lexists(pkg_target):
        if pkg_target.is_symlink() or pkg_target.is_file():
            pkg_target.unlink()
        else:
            shutil.rmtree(pkg_target)

    # 3. /etc/sudoers.d/92-oc-mail-workers (root:root 0440 + visudo -cf)
    sudoers = manifest["sudoers_mail_workers"]
    sudoers_src = Path(sudoers["backup_path"])
    sudoers_target = Path(sudoers["target_path"])
    sudoers_sha = sudoers["sha256"]
    if tracer.active:
        digest = copy_file_atomic(sudoers_src, sudoers_target, mode=0o440)
        if digest != sudoers_sha:
            die(f"restored sudoers SHA-256 mismatch: {digest} != {sudoers_sha}")
        tracer.record("c", ["sudo", "-n", "install", "-o", "root", "-g", "root", "-m", "0440", str(sudoers_src), str(sudoers_target)])
        tracer.record("c", ["sudo", "-n", "visudo", "-cf", str(sudoers_target)])
    else:
        run_cmd(["sudo", "-n", "install", "-o", "root", "-g", "root", "-m", "0440", str(sudoers_src), str(sudoers_target)])
        try:
            restored_bytes = sudoers_target.read_bytes()
        except PermissionError:
            proc = subprocess.run(["sudo", "-n", "cat", str(sudoers_target)], capture_output=True, check=False)
            if proc.returncode != 0:
                die(f"cannot read back restored {sudoers_target} via sudo -n cat")
            restored_bytes = proc.stdout
        if sha256_bytes(restored_bytes) != sudoers_sha:
            die(f"restored {sudoers_target} SHA-256 mismatch")
        run_cmd(["sudo", "-n", "visudo", "-cf", str(sudoers_target)])

    # 3b. Pre-C7 /etc/oc-tripwire/sentinels.toml restored BEFORE step (d) runs pre-C7 tripwire install (G4).
    sentinel = manifest["sentinel_config"]
    sentinel_target = Path(sentinel["target_path"])
    if sentinel["present"] is True:
        sentinel_src = Path(sentinel["backup_path"])
        sentinel_sha = sentinel["sha256"]
        if tracer.active:
            digest = copy_file_atomic(sentinel_src, sentinel_target, mode=0o644)
            if digest != sentinel_sha:
                die(f"restored sentinel_config SHA-256 mismatch: {digest} != {sentinel_sha}")
            tracer.record("c", ["sudo", "-n", "install", "-d", "-m", "0755", str(sentinel_target.parent)])
            tracer.record(
                "c",
                ["sudo", "-n", "install", "-o", "root", "-g", "root", "-m", "0644", str(sentinel_src), str(sentinel_target)],
            )
        else:
            run_cmd(["sudo", "-n", "install", "-d", "-m", "0755", str(sentinel_target.parent)])
            run_cmd(
                ["sudo", "-n", "install", "-o", "root", "-g", "root", "-m", "0644", str(sentinel_src), str(sentinel_target)]
            )
            if sha256_file(sentinel_target) != sentinel_sha:
                die(f"restored {sentinel_target} SHA-256 mismatch")
    elif os.path.lexists(sentinel_target):
        if tracer.active:
            sentinel_target.unlink()
            tracer.record("c", ["sudo", "-n", "rm", "-f", str(sentinel_target)])
        else:
            run_cmd(["sudo", "-n", "rm", "-f", str(sentinel_target)])

    # 4. Pre-C7 OpenCode files (where present: true)
    for entry in manifest["opencode_files"]:
        if entry.get("present") is True:
            digest = copy_file_atomic(Path(entry["backup_path"]), Path(entry["target_path"]))
            if digest != entry["sha256"]:
                die(f"restored {entry['name']} SHA-256 mismatch")

    # 5. Pre-C7 static 5 state dirs
    for entry in manifest["state_dirs"]:
        target = Path(entry["target_path"])
        if entry.get("present") is True:
            restore_tar_dir(Path(entry["backup_path"]), target)
        elif os.path.lexists(target):
            if target.is_symlink() or target.is_file():
                target.unlink()
            else:
                shutil.rmtree(target)

    # 6. Pre-C7 system units & drop-ins (unlink absent ones like Step-8-created journald-oc-oom.conf)
    for entry in manifest["pre_c7_system_units"]:
        target = Path(entry["target_path"])
        if entry.get("present") is True:
            src = Path(entry["backup_path"])
            if tracer.active:
                digest = copy_file_atomic(src, target, mode=0o644)
                if digest != entry["sha256"]:
                    die(f"restored system unit {entry['unit']} SHA-256 mismatch")
            else:
                run_cmd(["sudo", "-n", "install", "-d", "-m", "0755", str(target.parent)])
                run_cmd(["sudo", "-n", "install", "-o", "root", "-g", "root", "-m", "0644", str(src), str(target)])
                if sha256_file(target) != entry["sha256"]:
                    die(f"restored system unit {entry['unit']} SHA-256 mismatch")
        elif os.path.lexists(target):
            if tracer.active:
                target.unlink()
                tracer.record("c", ["sudo", "-n", "rm", "-f", str(target)])
            else:
                run_cmd(["sudo", "-n", "rm", "-f", str(target)])

    # 7. Pre-C7 user units
    for entry in manifest["pre_c7_user_units"]:
        if entry.get("present") is True:
            digest = copy_file_atomic(Path(entry["backup_path"]), Path(entry["target_path"]))
            if digest != entry["sha256"]:
                die(f"restored user unit {entry['unit']} SHA-256 mismatch")

    # 8. Reload both systemd managers
    for cmd in (["sudo", "-n", "systemctl", "daemon-reload"], ["systemctl", "--user", "daemon-reload"]):
        if tracer.active:
            tracer.record("c", cmd)
        else:
            run_cmd(cmd)


def _query_unit_enabled_state(manager: str, unit: str) -> str:
    cmd = ["systemctl"]
    if manager == "user":
        cmd.append("--user")
    cmd.extend(["is-enabled", unit])
    proc = run_cmd(cmd, check=False)
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        detail = (proc.stderr or proc.stdout).strip()
        die(f"{' '.join(cmd)} returned empty enabled state (exit {proc.returncode}): {detail}")
    return lines[0]


def _to_windows_path(path: str) -> str:
    match = re.match(r"^/mnt/([a-zA-Z])(/.*)?$", path)
    if not match:
        return path
    return match.group(1).upper() + ":" + (match.group(2) or "/").replace("/", "\\")


def _build_scheduled_task_query_ps(task_name: str) -> str:
    safe = task_name.replace("'", "''")
    return (
        f"$t = Get-ScheduledTask -TaskName '{safe}' -ErrorAction Stop; "
        "$a = $t.Actions | Select-Object -First 1; "
        "$s = $t.Settings; "
        "[ordered]@{"
        "task_name=$t.TaskName;"
        "state=\"$($t.State)\";"
        "execute=\"$($a.Execute)\";"
        "arguments=\"$($a.Arguments)\";"
        "hidden=[bool]$s.Hidden;"
        "start_when_available=[bool]$s.StartWhenAvailable;"
        "disallow_start_if_on_batteries=[bool]$s.DisallowStartIfOnBatteries;"
        "stop_if_going_on_batteries=[bool]$s.StopIfGoingOnBatteries;"
        "execution_time_limit=\"$($s.ExecutionTimeLimit)\";"
        "multiple_instances=\"$($s.MultipleInstances)\""
        "} | ConvertTo-Json -Compress"
    )


def _verify_windows_task_readback(
    powershell_bin: str,
    *,
    task_name: str,
    expected_script_path: str,
    expected_time_limit: str,
    tracer: Tracer,
) -> None:
    cmd = [
        powershell_bin,
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        _build_scheduled_task_query_ps(task_name),
    ]
    if tracer.active:
        tracer.record(
            "d",
            cmd,
            note=f"verify Windows Task Scheduler {task_name} script={expected_script_path} limit={expected_time_limit}",
        )
        return
    out = run_cmd(cmd).stdout.strip()
    try:
        data = json.loads(out)
    except ValueError as exc:
        die(f"Windows Task Scheduler readback for {task_name} returned invalid JSON: {exc}: {out[:300]!r}")
    if not isinstance(data, dict):
        die(f"Windows Task Scheduler readback for {task_name} was not a JSON object")
    if data.get("task_name") != task_name:
        die(f"Windows task readback name mismatch: expected {task_name!r}, got {data.get('task_name')!r}")
    execute = str(data.get("execute") or "")
    if not execute.lower().endswith("conhost.exe"):
        die(f"Windows task {task_name} Execute mismatch: expected conhost.exe, got {execute!r}")
    arguments = str(data.get("arguments") or "")
    arg_lower = arguments.lower()
    if (
        "--headless" not in arg_lower
        or "-file" not in arg_lower
        or expected_script_path.lower() not in arg_lower
        or "-run" not in arg_lower
    ):
        die(
            f"Windows task {task_name} Arguments mismatch: expected --headless, -File {expected_script_path!r}, "
            f"-Run; got {arguments!r}"
        )
    expected_settings = {
        "hidden": True,
        "start_when_available": True,
        "disallow_start_if_on_batteries": False,
        "stop_if_going_on_batteries": False,
        "multiple_instances": "IgnoreNew",
        "execution_time_limit": expected_time_limit,
    }
    for key, expected_val in expected_settings.items():
        if data.get(key) != expected_val:
            die(
                f"Windows task {task_name} setting {key} mismatch: "
                f"expected {expected_val!r}, got {data.get(key)!r}"
            )
    log(f"Verified Windows task {task_name} action and settings via native Task Scheduler")


def _read_text_or_sudo_cat(path: Path, label: str) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except PermissionError:
        proc = subprocess.run(["sudo", "-n", "cat", str(path)], capture_output=True, check=False)
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            die(f"cannot read {label} ({path}) directly or via sudo -n cat: {err}")
        return proc.stdout.decode("utf-8")
    except OSError as exc:
        die(f"cannot read {label} ({path}): {exc}")


def _verify_linux_root_installs_readback(manifest: dict, repo: Path, pre_c7_sha: str, tracer: Tracer) -> None:
    # 1. oc-memory-cap closure & alias symlinks against restored published commit (not historical root_installs)
    memory_cap_dir = Path(manifest["paths"]["memory_cap_dir"])
    expected_link_target = f"commits/{pre_c7_sha}/memory_cap_exec.py"
    expected_shim = memory_cap_dir / expected_link_target
    cap_cfg_path = repo / "config/command_memory_cap.json"
    alias_names: list[str] = []
    if cap_cfg_path.is_file():
        try:
            cap_cfg = json.loads(cap_cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            die(f"cannot parse restored {cap_cfg_path}: {exc}")
        raw_names = cap_cfg.get("native_names") if isinstance(cap_cfg, dict) else None
        if not isinstance(raw_names, list) or not all(isinstance(x, str) and x for x in raw_names):
            die(f"restored {cap_cfg_path} missing valid native_names list")
        alias_names = list(raw_names)
    link_names = list(dict.fromkeys([*alias_names, "memory_cap_exec.py"]))

    if tracer.active:
        tracer.record(
            "d",
            ["readback-linux-closure", "oc-memory-cap", str(memory_cap_dir), pre_c7_sha],
            note=f"expect {link_names} -> {expected_link_target}",
        )
    else:
        if not expected_shim.is_file():
            die(f"oc-memory-cap restored commit shim missing after install: {expected_shim}")
        for name in link_names:
            link = memory_cap_dir / name
            if not link.is_symlink():
                die(f"oc-memory-cap alias is not a symlink after install: {link}")
            actual_target = os.readlink(link)
            if actual_target != expected_link_target:
                die(
                    f"oc-memory-cap alias {link} points to {actual_target!r}, "
                    f"expected {expected_link_target!r}"
                )
        log(f"Verified oc-memory-cap closure and {len(link_names)} symlink(s) at restored commit {pre_c7_sha}")

    # 2. oc-tripwire commit script, unit ExecStart=, and sentinels.toml trip_script against restored commit
    tripwire_dir = Path(manifest["paths"]["tripwire_dir"])
    systemd_system_dir = Path(manifest["paths"]["systemd_system_dir"])
    expected_trip_script = str(tripwire_dir / "commits" / pre_c7_sha / "oc_tripwire.py")
    if tracer.active:
        tracer.record(
            "d",
            ["readback-linux-closure", "oc-tripwire", str(tripwire_dir), pre_c7_sha],
            note=f"expect trip_script={expected_trip_script}",
        )
    else:
        if not Path(expected_trip_script).is_file():
            die(f"oc-tripwire restored commit script missing after install: {expected_trip_script}")
        unit_path = systemd_system_dir / "oc-tripwire.service"
        unit_text = _read_text_or_sudo_cat(unit_path, "oc-tripwire.service")
        exec_lines = [line.strip() for line in unit_text.splitlines() if line.strip().startswith("ExecStart=")]
        if len(exec_lines) != 1 or expected_trip_script not in exec_lines[0]:
            die(
                f"{unit_path} ExecStart= does not reference restored commit script {expected_trip_script!r}: "
                f"{exec_lines!r}"
            )
        sentinel = manifest["sentinel_config"]
        if sentinel.get("present") is True:
            sentinel_path = Path(sentinel["target_path"])
            sentinel_text = _read_text_or_sudo_cat(sentinel_path, "sentinel_config")
            try:
                parsed_toml = tomllib.loads(sentinel_text)
            except ValueError as exc:
                die(f"restored {sentinel_path} invalid TOML after tripwire install: {exc}")
            actual_trip = parsed_toml.get("trip_script")
            if actual_trip != expected_trip_script:
                die(
                    f"{sentinel_path} trip_script={actual_trip!r} after tripwire install, "
                    f"expected {expected_trip_script!r}"
                )
        log(f"Verified oc-tripwire closure, unit ExecStart=, and sentinel config at restored commit {pre_c7_sha}")


def _verify_opencode_service_readback(tracer: Tracer) -> None:
    if tracer.active:
        tracer.record(
            "d",
            ["opencode", "service", "get"],
            note="verify native hostname and port without logging credentials or env",
        )
        return
    if shutil.which("opencode") is None:
        return
    proc = run_cmd(["opencode", "service", "get"])
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        # Never print raw stdout: service settings may carry sensitive env values.
        die("opencode service get returned invalid JSON")
    if not isinstance(data, dict):
        die("opencode service get did not return a JSON object")
    hostname = data.get("hostname")
    port = data.get("port")
    if not isinstance(hostname, str) or not hostname.strip():
        die("opencode service get missing valid hostname")
    if isinstance(port, bool) or not isinstance(port, int) or port <= 0:
        die("opencode service get missing valid port")
    log(f"Verified OpenCode native service binding: hostname={hostname} port={port}")


def step_d_reinstall_and_restart(
    manifest: dict,
    offline: bool,
    powershell_bin_override: str | None,
    tracer: Tracer,
) -> None:
    log("Step (d): reinstalling and restarting today's pre-C7 services from restored snapshot")
    repo = Path(manifest["repositories"]["opencode_companion"]["path"])
    pre_c7_sha = manifest["repositories"]["opencode_companion"]["commit"]

    def _exec_or_trace(cmd: list[str]) -> None:
        if tracer.active:
            tracer.record("d", cmd)
        else:
            run_cmd(cmd)

    _exec_or_trace(["bash", str(repo / "scripts/oc.sh"), "tripwire", "install"])
    _exec_or_trace(["bash", str(repo / "scripts/oc.sh"), "memory_cap", "--install"])
    _exec_or_trace(["bash", str(repo / "scripts/oc.sh"), "engine", "install"])

    # Packet-c7tail G4: reinstall Windows backup watchdog from restored source with explicit arguments.
    wd = manifest["windows_tasks"]["wsl_backup_watchdog"]
    tw = manifest["windows_tasks"]["oc_tripwire_e"]
    powershell_bin = powershell_bin_override or wd["powershell_bin"]
    watchdog_script = repo / wd["script_rel_path"]
    if not tracer.active and not watchdog_script.is_file():
        die(f"restored Windows backup watchdog script missing: {watchdog_script}")
    win_watchdog_script = _to_windows_path(str(watchdog_script))
    watchdog_cmd = [
        powershell_bin,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        win_watchdog_script,
        "-Install",
        "-Root",
        wd["backup_root"],
        "-Distro",
        wd["distro"],
    ]
    if wd.get("wsl_user"):
        watchdog_cmd.extend(["-WslUser", wd["wsl_user"]])
    _exec_or_trace(watchdog_cmd)

    # Restore captured enabled/disabled conditions under each unit's declared manager (packet-c7tail G3).
    # Never convert static or other native non-enabled states into enabled; keep disabled timers disabled
    # even if C7 enabled a replacement before rollback.
    oc_engine_should_start = False
    for entry in manifest["pre_c7_system_units"]:
        if entry.get("present") is not True or entry.get("kind") != "unit":
            continue
        unit = entry["unit"]
        expected = entry.get("enabled_state")
        if unit == "oc-engine.service":
            if expected == "enabled":
                oc_engine_should_start = True
            elif expected == "disabled":
                _exec_or_trace(["sudo", "-n", "systemctl", "disable", "--now", unit])
            continue
        if expected == "enabled":
            _exec_or_trace(["sudo", "-n", "systemctl", "enable", "--now", unit])
        elif expected == "disabled":
            _exec_or_trace(["sudo", "-n", "systemctl", "disable", "--now", unit])

    for entry in manifest["pre_c7_user_units"]:
        if entry.get("present") is not True or entry.get("kind") != "unit":
            continue
        unit = entry["unit"]
        expected = entry.get("enabled_state")
        if expected == "enabled":
            _exec_or_trace(["systemctl", "--user", "enable", "--now", unit])
        elif expected == "disabled":
            _exec_or_trace(["systemctl", "--user", "disable", "--now", unit])

    if oc_engine_should_start:
        _exec_or_trace(["sudo", "-n", "systemctl", "start", "oc-engine.service"])

    # Native systemd readback of restored enablement states under each unit's declared manager.
    for list_key, manager in (("pre_c7_system_units", "system"), ("pre_c7_user_units", "user")):
        for entry in manifest[list_key]:
            if entry.get("present") is not True or entry.get("kind") != "unit":
                continue
            unit = entry["unit"]
            expected = entry.get("enabled_state")
            readback_cmd = ["systemctl", *(["--user"] if manager == "user" else []), "is-enabled", unit]
            if tracer.active:
                tracer.record("d", readback_cmd, note=f"expect enabled_state={expected}")
            else:
                observed = _query_unit_enabled_state(manager, unit)
                if expected in ("enabled", "disabled"):
                    if observed != expected:
                        die(
                            f"{manager} unit {unit} native is-enabled mismatch after rollback: "
                            f"expected {expected!r}, observed {observed!r}"
                        )
                elif observed == "enabled" or observed != expected:
                    die(
                        f"{manager} unit {unit} non-enabled state changed after rollback: "
                        f"expected {expected!r}, observed {observed!r}"
                    )

    # Native Linux closure/alias readback & Windows Task Scheduler readback (packet-c7tail G4).
    _verify_linux_root_installs_readback(manifest, repo, pre_c7_sha, tracer)
    _verify_windows_task_readback(
        powershell_bin,
        task_name=wd["task_name"],
        expected_script_path=win_watchdog_script,
        expected_time_limit=wd["expected_execution_time_limit"],
        tracer=tracer,
    )
    _verify_windows_task_readback(
        powershell_bin,
        task_name=tw["task_name"],
        expected_script_path=tw["deployed_script_windows_path"],
        expected_time_limit=tw["expected_execution_time_limit"],
        tracer=tracer,
    )

    # In --offline mode (Conductor -044 ruling D3), enter restart_oc_server.sh through source_entry.sh
    # without --refresh so pre-C7 restart_oc_server.sh:36's default _roc_refresh=1 does not fetch.
    if offline:
        _exec_or_trace(["bash", str(repo / "scripts/source_entry.sh"), "scripts/restart_oc_server.sh"])
    else:
        _exec_or_trace(["bash", str(repo / "scripts/restart_oc_server.sh")])

    # Packet-c7tail G6: native OpenCode hostname/port binding readback without printing credentials/env.
    _verify_opencode_service_readback(tracer)

    _exec_or_trace(["bash", str(repo / "scripts/claude_host.sh"), "start"])
    _exec_or_trace(["bash", str(repo / "transcription-pane/start.sh"), "start"])
    _exec_or_trace(["bash", str(repo / "manager-v2/start.sh"), "start"])


def _verify_pid_alive_live(pid: int) -> None:
    stat_path = PROC_ROOT / str(pid) / "stat"
    try:
        stat_text = stat_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        die(f"fresh Manager pid {pid} is not live ({stat_path}: {exc})")
    parsed = _parse_stat_text(stat_text)
    if parsed is None:
        die(f"fresh Manager pid {pid} stat unreadable: {stat_path}")
    state, _ = parsed
    if state in ("Z", "X"):
        die(f"fresh Manager pid {pid} is not live (state={state})")


def step_e_readback(manifest: dict, pane_url: str, tracer: Tracer) -> str | None:
    log("Step (e): direct readback that today's pre-C7 Manager launches and responds")
    repo = Path(manifest["repositories"]["opencode_companion"]["path"])
    pre_c7_sha = manifest["repositories"]["opencode_companion"]["commit"]

    # Veto [ap:NLQ0K4] build note: launch BEFORE call health so pre-C7 launch's connect_wait=True
    # avoids any host startup race with zero sleep or polling loop.
    launch_cmd = [
        "bash",
        str(repo / "scripts/claude_manager_headless.sh"),
        "launch",
        "--model",
        "claude-opus-5-5",
        "--effort",
        "high",
    ]
    state_cmd = ["bash", str(repo / "scripts/claude_host.sh"), "call", "state"]
    health_cmd = ["bash", str(repo / "scripts/claude_host.sh"), "call", "health"]
    pane_cmd = ["curl", "-sf", pane_url]

    if tracer.active:
        tracer.record("e", launch_cmd)
        tracer.record("e", state_cmd, stdin_text='{"execution_id":"<EXEC_ID>"}')
        tracer.record("e", health_cmd, stdin_text="{}")
        tracer.record("e", pane_cmd)
        return None

    # 1. Launch fresh pre-C7 Manager
    launch_out = run_cmd(launch_cmd).stdout
    try:
        launch_data = json.loads(launch_out)
    except ValueError as exc:
        die(f"claude_manager_headless.sh launch returned invalid JSON: {exc}: {launch_out[:300]!r}")
    if not isinstance(launch_data, dict) or launch_data.get("status") != "launch_requested":
        die(f"unexpected Manager launch payload: {launch_data!r}")
    rec = launch_data.get("record")
    exec_id = rec.get("execution_id") if isinstance(rec, dict) else None
    if not isinstance(exec_id, str) or not exec_id:
        die(f"Manager launch record missing execution_id: {launch_data!r}")

    # 2. Exact single-session state readback on that freshly launched Manager
    state_stdin = json.dumps({"execution_id": exec_id}, separators=(",", ":"))
    state_out = run_cmd(state_cmd, input_text=state_stdin).stdout
    try:
        state_data = json.loads(state_out)
    except ValueError as exc:
        die(f"claude_host.sh call state returned invalid JSON: {exc}: {state_out[:300]!r}")
    if not isinstance(state_data, dict) or state_data.get("role") != "Manager":
        die(f"Manager state readback did not confirm role=='Manager': {state_data!r}")
    mgr_pid = state_data.get("pid")
    if isinstance(mgr_pid, bool) or not isinstance(mgr_pid, int) or mgr_pid <= 0:
        die(f"Manager state readback did not confirm positive OS pid: {state_data!r}")
    _verify_pid_alive_live(mgr_pid)

    # 3. Claude host health readback
    health_out = run_cmd(health_cmd, input_text="{}").stdout
    try:
        health_data = json.loads(health_out)
    except ValueError as exc:
        die(f"claude_host.sh call health returned invalid JSON: {exc}: {health_out[:300]!r}")
    host_pid = health_data.get("host_pid") if isinstance(health_data, dict) else None
    if isinstance(host_pid, bool) or not isinstance(host_pid, int) or host_pid <= 0:
        die(f"Claude host health readback missing positive host_pid: {health_data!r}")
    host_source = health_data.get("source")
    if isinstance(host_source, dict) and "commit" in host_source:
        if host_source["commit"] != pre_c7_sha:
            die(
                f"Claude host running commit {host_source['commit']!r} != expected pre-C7 commit {pre_c7_sha}"
            )

    # 4. Manager App /api/pane-quiet commit readback
    pane_out = run_cmd(pane_cmd).stdout
    try:
        pane_data = json.loads(pane_out)
    except ValueError as exc:
        die(f"pane-quiet returned invalid JSON: {exc}: {pane_out[:300]!r}")
    comp_src = pane_data.get("companion_source") if isinstance(pane_data, dict) else None
    pane_commit = comp_src.get("commit") if isinstance(comp_src, dict) else None
    if pane_commit != pre_c7_sha:
        die(f"Manager App companion_source.commit={pane_commit!r} != expected pre-C7 commit {pre_c7_sha}")

    return exec_id


def build_parser() -> argparse.ArgumentParser:
    default_host_socket = f"/tmp/opencode/cc-{os.getuid()}/host.sock"
    p = argparse.ArgumentParser(
        prog="c7_rollback.sh",
        description="Standalone C7 rollback from a pre-merge manifest.json.",
    )
    p.add_argument("--manifest", required=True, help="Path to pre-merge manifest.json")
    p.add_argument(
        "--offline",
        action="store_true",
        help="Skip remote git pushes and --refresh; update local refs/remotes/origin/* with a loud warning",
    )
    p.add_argument(
        "--dry-run-trace",
        default=None,
        help="Perform copy-root restores while tracing live root/daemon/readback commands to FILE",
    )
    p.add_argument(
        "--host-socket",
        default=default_host_socket,
        help="Claude host Unix socket path (default /tmp/opencode/cc-<uid>/host.sock)",
    )
    p.add_argument(
        "--pane-url",
        default="http://127.0.0.1:9911/api/pane-quiet",
        help="Manager App /api/pane-quiet URL",
    )
    p.add_argument(
        "--powershell-bin",
        default=None,
        help="Override PowerShell binary path for Windows watchdog install and Task Scheduler readback",
    )
    return p


def main() -> int:
    # Always print the stated-loss line first, before any mutation or preflight failure.
    print(STATED_LOSS, flush=True)

    args = build_parser().parse_args(ARGV)
    manifest_path = Path(args.manifest).resolve()
    tracer = Tracer(Path(args.dry_run_trace).resolve() if args.dry_run_trace else None)
    host_socket = Path(args.host_socket)

    manifest = validate_manifest(manifest_path)
    if not tracer.active:
        preflight_root_and_sudoers(manifest)

    step_a_stop_services(manifest, host_socket, tracer)
    step_b_restore_repos(manifest, args.offline, tracer)
    step_c_restore_stores_and_files(manifest, tracer)
    step_d_reinstall_and_restart(manifest, args.offline, args.powershell_bin, tracer)
    exec_id = step_e_readback(manifest, args.pane_url, tracer)

    tracer.flush()

    pre_c7_sha = manifest["repositories"]["opencode_companion"]["commit"]
    if tracer.active:
        print(f"Dry-run rollback completed to pre-C7 commit {pre_c7_sha} (trace: {tracer.path})", flush=True)
    else:
        print(f"Rolled back to pre-C7 commit {pre_c7_sha}; fresh pre-C7 Manager execution_id={exec_id}", flush=True)

    manifest_10c = Path(manifest["workflowy_10c_manifest_path"])
    if manifest_10c.is_file():
        print(
            f"Note: 10c_manifest.json exists on disk at {manifest_10c} "
            "(zero remote calls made; restore any 10c-edited pages from each saved pre_edit_note_path via the restored Manager if desired).",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
PY
