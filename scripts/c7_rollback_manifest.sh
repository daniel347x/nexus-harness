#!/usr/bin/env bash
# c7_rollback_manifest.sh — Standalone pre-merge C7 rollback manifest writer (Unit 10 checkpoint 10d).
#
# Two-phase capture into ONE manifest.json (packet-c7tail G3):
#   1. --record-enablement at the start of C7 §5.6 step 3 (before first stop/disable):
#      records each statically listed pre-C7 system/user unit's presence and native
#      `systemctl is-enabled` value into `unit_enablement` and stages c7_rollback.sh.
#      Requires no SQLite backup arguments and produces a partial (non-runnable) manifest.
#   2. Normal step-4 finalization (after step 4's verified SQLite backups and before step 6's merge):
#      completes that SAME manifest.json while preserving step 3's `unit_enablement` verbatim
#      (never synthesizing originals from post-stop enablement) and recording every item C7 changes
#      from explicit static lists (zero scans, zero inference, zero timeouts, zero polling loops,
#      zero runtime imports, zero Workflowy/NEXUS calls).
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"

exec /usr/bin/python3 -I - "$SCRIPT_DIR" "$@" <<'PY'
import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile

SCRIPT_DIR = Path(sys.argv[1]).resolve()
ARGV = sys.argv[2:]

SCHEMA_VERSION = 1
STATED_LOSS = (
    "What a rollback loses: whatever the new store has taken in since C7 step 6 "
    "(messages, decisions, rulings)."
)
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
ACTIVATION_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
SQLITE_HEADER = b"SQLite format 3\x00"

PRE_C7_STATE_DIRS = (
    "allocator",
    "base-warm",
    "desk-wakes",
    "billing-identity",
    "neon-close",
)
DISPLAY_CACHE_ONLY_NOT_ARCHIVED = (
    "stream-native",
    "telemetry-cache",
)

PRE_C7_SYSTEM_UNITS = (
    ("oc-engine.service", "unit"),
    ("oc-mail-claude.service", "unit"),
    ("oc-mail-opencode.service", "unit"),
    ("oc-mail-antigravity.service", "unit"),
    ("oc-engine-check.service", "unit"),
    ("oc-engine-check.timer", "unit"),
    ("oc-engine-daily.service", "unit"),
    ("oc-engine-daily.timer", "unit"),
    ("oc-archive-daily.service", "unit"),
    ("oc-archive-daily.timer", "unit"),
    ("oc-history-capture.service", "unit"),
    ("oc-history-capture.timer", "unit"),
    ("oc-history-sweep.service", "unit"),
    ("oc-history-sweep.timer", "unit"),
    ("oc-history-sweep-first-trim.timer", "unit"),
    ("oc-desk-sweep.service", "unit"),
    ("oc-desk-sweep.timer", "unit"),
    ("oc-memory-cap-watch.service", "unit"),
    ("oc-tripwire.service", "unit"),
    ("oc-census.service", "unit"),
    ("oc-census.timer", "unit"),
    ("oc-export.service", "unit"),
    ("oc-export.timer", "unit"),
    ("oc-mem-ingest.service", "unit"),
    ("oc-mem-ingest.timer", "unit"),
    ("oc-mem-claims.service", "unit"),
    ("oc-mem-claims.timer", "unit"),
    ("oc-vitals.service", "unit"),
    ("oc-vitals.timer", "unit"),
    ("oc-optimizer.service", "unit"),
    ("oc-optimizer.timer", "unit"),
    ("oc-park.service", "unit"),
    ("oc-park.timer", "unit"),
    ("wsl-backup-15m.service", "unit"),
    ("wsl-backup-15m.timer", "unit"),
    ("wsl-backup-1h.service", "unit"),
    ("wsl-backup-1h.timer", "unit"),
    ("wsl-backup-6h.service", "unit"),
    ("wsl-backup-6h.timer", "unit"),
    ("wsl-backup-daily.service", "unit"),
    ("wsl-backup-daily.timer", "unit"),
    ("wsl-backup-library.service", "unit"),
    ("wsl-backup-library.timer", "unit"),
    ("wsl-backup-weekly.service", "unit"),
    ("wsl-backup-weekly.timer", "unit"),
    ("engine-room-tools.slice", "unit"),
    ("engine-room-tools-.slice.d/50-session-memory.conf", "dropin"),
)

PRE_C7_USER_UNITS = (
    "oc-strands.service",
    "oc-strands.timer",
    "oc-base-warm.service",
    "oc-base-warm.timer",
    "oc-upgrade-watch.service",
    "oc-upgrade-watch.timer",
    "oc-phone-links.service",
    "usage-db-sample.service",
    "usage-db-sample.timer",
    "usage-db-build.service",
    "usage-db-build.timer",
    "usage-db-backup.service",
    "usage-db-backup.timer",
    "desk-wake-FYTPUR-20261209.service",
    "desk-wake-FYTPUR-20261209.timer",
    "desk-wake-X0TAAY-neonclose-20261207T1700.service",
    "desk-wake-X0TAAY-neonclose-20261207T1700.timer",
)

NEW_D2_SYSTEM_UNITS = (
    # Locked §17:265 (22)
    "oc-manager-app.service",
    "oc-allocator-loop.service",
    "oc-allocator-loop.timer",
    "oc-boom.service",
    "oc-boom.timer",
    "oc-standing-recover.service",
    "oc-standing-recover.timer",
    "oc-check-in.service",
    "oc-check-in.timer",
    "oc-allocator-check-in.service",
    "oc-allocator-check-in.timer",
    "oc-base-warm.service",
    "oc-base-warm.timer",
    "oc-upgrade-watch.service",
    "oc-upgrade-watch.timer",
    "oc-payload-proxy.service",
    "usage-db-build.service",
    "usage-db-build.timer",
    "oc-engine-alert.service",
    "oc-infra-watch.service",
    "oc-infra-watch.timer",
    "oc-wfsize.service",
    "oc-wfsize.timer",
    "engine-room.slice",
    # Locked post-r13 Step-8 & merged config/field_ownership.toml system units (21)
    "oc-access-heal.service",
    "oc-access-heal.timer",
    "oc-opencode-restart.service",
    "oc-opencode-restart.timer",
    "oc-windows-watch.service",
    "oc-windows-watch.timer",
    "oc-workflowy-tab.service",
    "oc-workflowy-tab.timer",
    "oc-seat-cutoff.service",
    "oc-seat-cutoff.timer",
    "oc-login-watch.service",
    "oc-login-watch.timer",
    "oc-session-recover.service",
    "oc-session-recover.timer",
    "oc-engine-retention.service",
    "oc-engine-retention.timer",
    "oc-phone-links.service",
    "usage-db-sample.service",
    "usage-db-sample.timer",
    "usage-db-backup.service",
    "usage-db-backup.timer",
)


def die(msg: str) -> None:
    print(f"c7_rollback_manifest: ERROR: {msg}", file=sys.stderr)
    raise SystemExit(1)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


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


def archive_dir_atomic(src_dir: Path, dest_tgz: Path) -> str:
    dest_tgz.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest_tgz.parent / f".{dest_tgz.name}.tmp.{os.getpid()}"
    try:
        with tarfile.open(tmp, mode="w:gz") as tf:
            for root, dirs, files in os.walk(src_dir, followlinks=False):
                dirs.sort()
                files.sort()
                root_path = Path(root)
                rel_root = root_path.relative_to(src_dir)
                if rel_root != Path("."):
                    tf.add(root_path, arcname=str(rel_root), recursive=False)
                for name in files:
                    full = root_path / name
                    rel = full.relative_to(src_dir)
                    tf.add(full, arcname=str(rel), recursive=False)
                for dname in list(dirs):
                    dfull = root_path / dname
                    if dfull.is_symlink():
                        tf.add(dfull, arcname=str(dfull.relative_to(src_dir)), recursive=False)
                        dirs.remove(dname)
        digest = sha256_file(tmp)
        os.replace(tmp, dest_tgz)
        return digest
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def run_git(repo: Path, args: list[str]) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        die(f"git -C {repo} {' '.join(args)} failed (exit {proc.returncode}): {detail}")
    return proc.stdout


def verify_repo(repo: Path, *, name: str, branch: str, remote_ref: str, ignore_untracked: bool) -> str:
    if not repo.is_dir():
        die(f"{name} repository directory missing: {repo}")
    head_branch = run_git(repo, ["symbolic-ref", "--quiet", "--short", "HEAD"]).strip()
    if head_branch != branch:
        die(f"{name} at {repo} is on branch {head_branch!r}, expected {branch!r}")
    status_args = ["status", "--porcelain"]
    if ignore_untracked:
        status_args.append("--untracked-files=no")
    dirty = run_git(repo, status_args).strip()
    if dirty:
        die(f"{name} at {repo} has uncommitted changes:\n{dirty}")
    local_sha = run_git(repo, ["rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}"]).strip()
    remote_sha = run_git(repo, ["rev-parse", "--verify", f"{remote_ref}^{{commit}}"]).strip()
    if not HEX40_RE.match(local_sha) or not HEX40_RE.match(remote_sha):
        die(f"{name} at {repo} returned non-40-hex commit (local={local_sha!r}, remote={remote_sha!r})")
    if local_sha != remote_sha:
        die(f"{name} at {repo} has refs/heads/{branch} ({local_sha}) != {remote_ref} ({remote_sha})")
    return local_sha


def verify_sqlite_file(path: Path, label: str) -> str:
    if not path.is_file():
        die(f"{label} backup missing or not a file: {path}")
    try:
        with path.open("rb") as fh:
            header = fh.read(16)
    except OSError as exc:
        die(f"cannot read {label} backup {path}: {exc}")
    if header != SQLITE_HEADER:
        die(f"{label} backup is not a valid SQLite 3 database file: {path}")
    uri = f"{path.resolve().as_uri()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        try:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        die(f"{label} backup failed PRAGMA integrity_check ({path}): {exc}")
    if rows != [("ok",)]:
        die(f"{label} backup PRAGMA integrity_check returned {rows!r}: {path}")
    return sha256_file(path)


def verify_sqlite_gz_file(path: Path, label: str) -> str:
    if not path.is_file():
        die(f"{label} archive missing or not a file: {path}")
    digest = sha256_file(path)
    with tempfile.TemporaryDirectory(prefix="c7-rb-sqlite-check-") as td:
        extracted = Path(td) / "store.sqlite3"
        try:
            with gzip.open(path, "rb") as src, extracted.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=65536)
        except (OSError, EOFError, gzip.BadGzipFile) as exc:
            die(f"{label} gzip archive corrupt ({path}): {exc}")
        verify_sqlite_file(extracted, f"{label} (extracted from {path})")
    return digest


def verify_tar_gz_file(path: Path, label: str) -> str:
    if not path.is_file():
        die(f"{label} tarball missing or not a file: {path}")
    try:
        with tarfile.open(path, mode="r:gz") as tf:
            for member in tf.getmembers():
                if member.name.startswith("/") or ".." in Path(member.name).parts:
                    die(f"unsafe path in {label} tarball {path}: {member.name!r}")
    except (OSError, tarfile.TarError, EOFError) as exc:
        die(f"{label} tarball invalid ({path}): {exc}")
    return sha256_file(path)


def expand_home(raw: str, home_dir: Path) -> Path:
    if raw == "~":
        return home_dir
    if raw.startswith("~/"):
        return home_dir / raw[2:]
    return Path(raw)


def read_config_path_field(config_file: Path, field: str, home_dir: Path, label: str) -> Path:
    if not config_file.is_file():
        die(f"cannot read {label} target path: config file missing: {config_file}")
    try:
        data = json.loads(config_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        die(f"cannot parse {config_file} for {label}: {exc}")
    if not isinstance(data, dict):
        die(f"{config_file} root must be a JSON object")
    raw = data.get(field)
    if not isinstance(raw, str) or not raw.strip():
        die(f"{config_file} missing non-empty string field {field!r} for {label}")
    return expand_home(raw.strip(), home_dir)


def resolve_aux_sqlite_input(
    label: str,
    backup_arg: str | None,
    absent_flag: bool,
) -> tuple[bool, Path | None, str | None]:
    if backup_arg and absent_flag:
        die(f"{label}: cannot specify both a backup path and its --*-absent flag")
    if not backup_arg and not absent_flag:
        die(f"{label}: must specify either an explicit online SQLite backup path or its --*-absent flag")
    if absent_flag:
        return False, None, None
    src = Path(backup_arg).resolve()
    digest = verify_sqlite_file(src, label)
    return True, src, digest


def read_file_or_sudo_cat(path: Path, label: str) -> bytes:
    try:
        return path.read_bytes()
    except PermissionError:
        proc = subprocess.run(
            ["sudo", "-n", "cat", str(path)],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            die(f"cannot read {label} ({path}) directly or via sudo -n cat: {err}")
        return proc.stdout
    except OSError as exc:
        die(f"cannot read {label} ({path}): {exc}")


def read_sudoers_bytes(path: Path) -> bytes:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        die(f"required sudoers file missing: {path}")
    except PermissionError:
        proc = subprocess.run(
            ["sudo", "-n", "cat", str(path)],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            die(f"cannot read {path} directly or via sudo -n cat: {err}")
        data = proc.stdout
    except OSError as exc:
        die(f"cannot read {path}: {exc}")
    if not data:
        die(f"required sudoers file is empty: {path}")
    return data


def query_unit_enabled_state(systemctl_bin: str, manager: str, unit: str) -> str:
    cmd = [systemctl_bin]
    if manager == "user":
        cmd.append("--user")
    cmd.extend(["is-enabled", unit])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError as exc:
        die(f"cannot run {' '.join(cmd)}: {exc}")
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        err = proc.stderr.strip()
        die(f"{' '.join(cmd)} returned empty enabled state (exit {proc.returncode}): {err}")
    return lines[0]


def _expected_enablement_specs(
    systemd_system_dir: Path,
    journald_dir: Path,
    systemd_user_dir: Path,
) -> tuple[list[tuple[str, str, Path]], list[tuple[str, str, Path]]]:
    system_specs = [
        (rel_unit, kind, systemd_system_dir / rel_unit)
        for rel_unit, kind in PRE_C7_SYSTEM_UNITS
    ]
    system_specs.append(("journald-oc-oom.conf", "dropin", journald_dir / "journald-oc-oom.conf"))
    user_specs = [
        (unit_name, "unit", systemd_user_dir / unit_name)
        for unit_name in PRE_C7_USER_UNITS
    ]
    return system_specs, user_specs


def capture_unit_enablement(
    systemctl_bin: str,
    systemd_system_dir: Path,
    journald_dir: Path,
    systemd_user_dir: Path,
) -> dict:
    system_specs, user_specs = _expected_enablement_specs(
        systemd_system_dir, journald_dir, systemd_user_dir
    )
    sys_entries = []
    for rel_unit, kind, target_path in system_specs:
        present = target_path.is_file()
        enabled_state = (
            query_unit_enabled_state(systemctl_bin, "system", rel_unit)
            if (present and kind == "unit")
            else None
        )
        sys_entries.append(
            {
                "unit": rel_unit,
                "target_path": str(target_path),
                "manager": "system",
                "kind": kind,
                "present": present,
                "enabled_state": enabled_state,
            }
        )
    user_entries = []
    for unit_name, kind, target_path in user_specs:
        present = target_path.is_file()
        enabled_state = (
            query_unit_enabled_state(systemctl_bin, "user", unit_name)
            if present
            else None
        )
        user_entries.append(
            {
                "unit": unit_name,
                "target_path": str(target_path),
                "manager": "user",
                "kind": kind,
                "present": present,
                "enabled_state": enabled_state,
            }
        )
    return {
        "recorded_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "system": sys_entries,
        "user": user_entries,
    }


def validate_unit_enablement_section(
    section: object,
    systemd_system_dir: Path,
    journald_dir: Path,
    systemd_user_dir: Path,
) -> tuple[dict[str, dict], dict[str, dict]]:
    if not isinstance(section, dict):
        die("existing manifest.unit_enablement must be an object")
    rec_at = section.get("recorded_at_utc")
    if not isinstance(rec_at, str) or not rec_at.strip():
        die("existing manifest.unit_enablement missing recorded_at_utc")

    system_specs, user_specs = _expected_enablement_specs(
        systemd_system_dir, journald_dir, systemd_user_dir
    )
    expected_sys = {unit: (kind, str(path)) for unit, kind, path in system_specs}
    expected_usr = {unit: (kind, str(path)) for unit, kind, path in user_specs}

    def _validate_mgr(key: str, expected: dict[str, tuple[str, str]]) -> dict[str, dict]:
        rows = section.get(key)
        if not isinstance(rows, list):
            die(f"existing manifest.unit_enablement.{key} must be a list")
        by_unit: dict[str, dict] = {}
        for idx, row in enumerate(rows):
            if not isinstance(row, dict):
                die(f"existing manifest.unit_enablement.{key}[{idx}] must be an object")
            unit = row.get("unit")
            if not isinstance(unit, str) or unit not in expected:
                die(f"existing manifest.unit_enablement.{key}[{idx}] has unexpected unit {unit!r}")
            if unit in by_unit:
                die(f"existing manifest.unit_enablement.{key} has duplicate unit {unit!r}")
            exp_kind, exp_target = expected[unit]
            if row.get("manager") != key:
                die(f"existing manifest.unit_enablement.{key}.{unit} has invalid manager {row.get('manager')!r}")
            if row.get("kind") != exp_kind:
                die(f"existing manifest.unit_enablement.{key}.{unit} has invalid kind {row.get('kind')!r}")
            if not isinstance(row.get("present"), bool):
                die(f"existing manifest.unit_enablement.{key}.{unit} missing boolean present")
            if row.get("target_path") != exp_target:
                die(
                    f"existing manifest.unit_enablement.{key}.{unit} target_path {row.get('target_path')!r} "
                    f"does not match {exp_target!r}"
                )
            estate = row.get("enabled_state")
            if row["present"] and row["kind"] == "unit":
                if not isinstance(estate, str) or not estate.strip():
                    die(f"existing manifest.unit_enablement.{key}.{unit} missing enabled_state for present unit")
            elif estate is not None:
                die(f"existing manifest.unit_enablement.{key}.{unit} must have null enabled_state, got {estate!r}")
            by_unit[unit] = row
        missing = sorted(set(expected) - set(by_unit))
        if missing:
            die(f"existing manifest.unit_enablement.{key} missing static units: {missing}")
        return by_unit

    return _validate_mgr("system", expected_sys), _validate_mgr("user", expected_usr)


def load_existing_manifest(manifest_path: Path, expected_act_id: str) -> dict | None:
    if not os.path.lexists(manifest_path):
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        die(f"cannot read existing manifest {manifest_path}: {exc}")
    if not isinstance(data, dict):
        die(f"existing manifest {manifest_path} root must be a JSON object")
    if data.get("schema_version") != SCHEMA_VERSION:
        die(f"existing manifest {manifest_path} has unsupported schema_version: {data.get('schema_version')!r}")
    existing_id = data.get("activation_id")
    if existing_id != expected_act_id:
        die(
            f"existing manifest {manifest_path} belongs to activation_id {existing_id!r}, "
            f"not {expected_act_id!r} (use a fresh output directory for a new activation id)"
        )
    return data


def read_memory_cap_install(memory_cap_dir: Path) -> dict:
    link_path = memory_cap_dir / "memory_cap_exec.py"
    if not os.path.lexists(link_path):
        return {"present": False, "path": str(link_path), "link_target": None, "commit": None}
    if not os.path.islink(link_path):
        die(f"oc-memory-cap shim path is not a symlink: {link_path}")
    try:
        target = os.readlink(link_path)
    except OSError as exc:
        die(f"cannot readlink {link_path}: {exc}")
    match = re.search(r"(?:^|/)commits/([0-9a-f]{40})/memory_cap_exec\.py$", target)
    if not match:
        die(f"oc-memory-cap symlink {link_path} target {target!r} does not name a 40-hex commit")
    return {
        "present": True,
        "path": str(link_path),
        "link_target": target,
        "commit": match.group(1),
    }


def read_tripwire_install(systemd_system_dir: Path, tripwire_dir: Path) -> dict:
    unit_path = systemd_system_dir / "oc-tripwire.service"
    if not os.path.lexists(unit_path):
        return {"present": False, "unit_path": str(unit_path), "exec_start": None, "commit": None}
    try:
        text = unit_path.read_text(encoding="utf-8")
    except OSError as exc:
        die(f"cannot read {unit_path}: {exc}")
    exec_lines = [line.strip() for line in text.splitlines() if line.strip().startswith("ExecStart=")]
    if len(exec_lines) != 1:
        die(f"{unit_path} must contain exactly one ExecStart= line (saw {len(exec_lines)})")
    exec_line = exec_lines[0]
    pattern = re.escape(str(tripwire_dir).rstrip("/")) + r"/commits/([0-9a-f]{40})/oc_tripwire\.py(?:\s|$)"
    match = re.search(pattern, exec_line)
    if not match:
        die(
            f"{unit_path} ExecStart= line does not name a commit under "
            f"{tripwire_dir}/commits/<40-hex>/oc_tripwire.py: {exec_line!r}"
        )
    return {
        "present": True,
        "unit_path": str(unit_path),
        "exec_start": exec_line,
        "commit": match.group(1),
    }


def build_parser() -> argparse.ArgumentParser:
    home_default = os.environ.get("HOME") or str(Path.home())
    p = argparse.ArgumentParser(
        prog="c7_rollback_manifest.sh",
        description="Write pre-merge C7 rollback manifest.json and stage c7_rollback.sh.",
    )
    p.add_argument("--activation-id", required=True, help="C7 activation id (safe filename token)")
    p.add_argument(
        "--record-enablement",
        action="store_true",
        help="Step-3 pre-stop mode: record original unit enablement into manifest.json and stage c7_rollback.sh",
    )
    p.add_argument("--engine-backup", default=None, help="Step 4 verified engine.sqlite3 backup path")
    p.add_argument("--host-backup", default=None, help="Step 4 verified host.sqlite3 backup path")
    p.add_argument("--v2-archive", default=None, help="Step 3 v2.sqlite3.<date>.gz archive path")
    p.add_argument(
        "--chatgpt-switch-archive",
        default=None,
        help="Step 3 chatgpt-switch.sqlite3.<date>.gz archive path",
    )
    # Packet-c7tail G5: explicit auxiliary SQLite backups/absence and matching memory vectors snapshot
    p.add_argument("--usage-backup", default=None, help="Step 4 verified online SQLite backup of usage.sqlite")
    p.add_argument("--usage-absent", action="store_true", help="Record usage.sqlite explicitly absent before C7")
    p.add_argument("--usage-target", default=None, help="Override live target path for usage.sqlite")
    p.add_argument(
        "--memory-index-backup",
        default=None,
        help="Step 4 verified online SQLite backup of configured memory index",
    )
    p.add_argument(
        "--memory-index-absent",
        action="store_true",
        help="Record configured memory index explicitly absent before C7",
    )
    p.add_argument(
        "--memory-index-target",
        default=None,
        help="Override live target path for memory index (default config/memory.json index_path)",
    )
    p.add_argument(
        "--memory-claims-backup",
        default=None,
        help="Step 4 verified online SQLite backup of memory claims.sqlite3",
    )
    p.add_argument(
        "--memory-claims-absent",
        action="store_true",
        help="Record memory claims.sqlite3 explicitly absent before C7",
    )
    p.add_argument(
        "--memory-claims-target",
        default=None,
        help="Override live target path for memory claims (default config/memory.json claims_db_path)",
    )
    p.add_argument(
        "--history-archive-backup",
        default=None,
        help="Step 4 verified online SQLite backup of History archive_path",
    )
    p.add_argument(
        "--history-archive-absent",
        action="store_true",
        help="Record History archive explicitly absent before C7",
    )
    p.add_argument(
        "--history-archive-target",
        default=None,
        help="Override live target path for History archive (default config/session-history.json archive_path)",
    )
    p.add_argument(
        "--memory-vectors-target",
        default=None,
        help="Explicit live target directory for memory vectors (e.g. ~/.cache/opencode-companion/memory/vectors)",
    )
    p.add_argument(
        "--memory-vectors-tarball",
        default=None,
        help="Step 4 stopped-writer .tar.gz snapshot of memory vectors",
    )
    p.add_argument(
        "--memory-vectors-dir",
        default=None,
        help="Step 4 stopped-writer memory vectors directory to archive into out_dir",
    )
    p.add_argument(
        "--memory-vectors-absent",
        action="store_true",
        help="Record memory vectors directory explicitly absent before C7",
    )
    # Packet-c7tail G4: sentinel config preimage and explicit Windows task arguments
    p.add_argument(
        "--sentinel-config",
        default="/etc/oc-tripwire/sentinels.toml",
        help="Pre-C7 tripwire sentinel configuration file",
    )
    p.add_argument(
        "--windows-backup-root",
        default=r"E:\WSL-Backup",
        help="Explicit backup root passed to wsl_backup_watchdog.ps1 -Install -Root",
    )
    p.add_argument(
        "--windows-distro",
        default="Ubuntu",
        help="Explicit WSL distro passed to wsl_backup_watchdog.ps1 -Install -Distro",
    )
    p.add_argument(
        "--windows-wsl-user",
        default=None,
        help="Optional explicit WSL user passed to wsl_backup_watchdog.ps1 -Install -WslUser where applicable",
    )
    p.add_argument(
        "--windows-tripwire-script",
        default=r"C:\ProgramData\oc-tripwire\oc_tripwire_watch.ps1",
        help="Windows path of deployed oc_tripwire_watch.ps1 for oc-tripwire-e task readback",
    )
    p.add_argument(
        "--windows-watchdog-timeout",
        default="PT5M",
        help="Expected ExecutionTimeLimit ISO-8601 duration of restored pre-C7 wsl-backup-watchdog task",
    )
    p.add_argument(
        "--powershell-bin",
        default="powershell.exe",
        help="PowerShell binary path for Windows watchdog install and Task Scheduler readback",
    )
    p.add_argument("--out-dir", default=None, help="Output rollback folder (default persistent E: backups dir)")
    p.add_argument(
        "--companion-repo",
        default="/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion",
        help="opencode-companion git checkout",
    )
    p.add_argument(
        "--quick-worker-repo",
        default="/mnt/e/__daniel347x/__Dan_Root/__repos/quick-worker",
        help="quick-worker git checkout",
    )
    p.add_argument(
        "--nexus-repo",
        default="/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools",
        help="workflowy-nexus-mcp-tools git checkout (read-only baseline)",
    )
    p.add_argument(
        "--runtime-root",
        default="/var/lib/opencode-companion/runtime",
        help="Published runtime root",
    )
    p.add_argument("--home-dir", default=home_default, help="User home directory")
    p.add_argument("--systemd-system-dir", default="/etc/systemd/system", help="System systemd unit dir")
    p.add_argument("--journald-dir", default="/etc/systemd/journald.conf.d", help="System journald drop-in dir")
    p.add_argument(
        "--sudoers-file",
        default="/etc/sudoers.d/92-oc-mail-workers",
        help="Required pre-C7 mail-workers sudoers file",
    )
    p.add_argument("--tripwire-dir", default="/usr/local/lib/oc-tripwire", help="oc-tripwire install dir")
    p.add_argument("--memory-cap-dir", default="/usr/local/lib/oc-memory-cap", help="oc-memory-cap install dir")
    p.add_argument("--manifest-10c", default=None, help="Planned 10c_manifest.json path")
    p.add_argument(
        "--rollback-script",
        default=str(SCRIPT_DIR / "c7_rollback.sh"),
        help="Source c7_rollback.sh to stage verbatim beside manifest.json",
    )
    p.add_argument("--systemctl-bin", default="systemctl", help="systemctl binary path")
    return p


def main() -> int:
    args = build_parser().parse_args(ARGV)
    act_id = args.activation_id
    if not act_id or act_id in {".", ".."} or not ACTIVATION_ID_RE.match(act_id):
        die(f"invalid --activation-id {act_id!r}; expected [A-Za-z0-9._-]+")

    out_dir = Path(
        args.out_dir
        if args.out_dir is not None
        else f"/mnt/e/__daniel347x/__Files/ManagerLibrary/backups/c7-rollback-{act_id}"
    ).resolve()
    manifest_10c = str(
        Path(args.manifest_10c).resolve()
        if args.manifest_10c is not None
        else (out_dir / "10c_manifest.json")
    )

    companion_repo = Path(args.companion_repo).resolve()
    quick_worker_repo = Path(args.quick_worker_repo).resolve()
    nexus_repo = Path(args.nexus_repo).resolve()
    runtime_root = Path(args.runtime_root)
    home_dir = Path(args.home_dir).resolve()
    systemd_system_dir = Path(args.systemd_system_dir)
    systemd_user_dir = home_dir / ".config/systemd/user"
    journald_dir = Path(args.journald_dir)
    sudoers_file = Path(args.sudoers_file)
    tripwire_dir = Path(args.tripwire_dir)
    memory_cap_dir = Path(args.memory_cap_dir)
    rollback_script_src = Path(args.rollback_script).resolve()

    if not rollback_script_src.is_file():
        die(f"rollback script missing: {rollback_script_src}")

    manifest_path = out_dir / "manifest.json"
    staged_rollback_path = out_dir / "c7_rollback.sh"

    if args.record_enablement:
        existing = load_existing_manifest(manifest_path, act_id)
        if existing is not None:
            if "unit_enablement" not in existing:
                die(f"existing manifest {manifest_path} missing unit_enablement section")
            validate_unit_enablement_section(
                existing["unit_enablement"], systemd_system_dir, journald_dir, systemd_user_dir
            )
            if existing.get("manifest_complete") is True:
                print(
                    f"Preserved existing unit_enablement in completed manifest: {manifest_path} "
                    f"(activation_id={act_id})"
                )
                return 0
            out_dir.mkdir(parents=True, exist_ok=True)
            staged_rollback_sha = copy_file_atomic(rollback_script_src, staged_rollback_path, mode=0o755)
            existing["staged_rollback_script"] = {
                "source_path": str(rollback_script_src),
                "path": str(staged_rollback_path),
                "sha256": staged_rollback_sha,
            }
            manifest_bytes = (json.dumps(existing, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            manifest_sha = write_bytes_atomic(manifest_path, manifest_bytes, mode=0o644)
            print(f"Preserved existing pre-C7 unit enablement: {manifest_path} (sha256={manifest_sha})")
            print(f"Staged rollback script:                    {staged_rollback_path} (sha256={staged_rollback_sha})")
            return 0

        unit_enablement = capture_unit_enablement(
            args.systemctl_bin, systemd_system_dir, journald_dir, systemd_user_dir
        )
        out_dir.mkdir(parents=True, exist_ok=True)
        staged_rollback_sha = copy_file_atomic(rollback_script_src, staged_rollback_path, mode=0o755)
        partial_manifest = {
            "schema_version": SCHEMA_VERSION,
            "activation_id": act_id,
            "manifest_complete": False,
            "recorded_enablement_at_utc": unit_enablement["recorded_at_utc"],
            "stated_loss": STATED_LOSS,
            "paths": {
                "out_dir": str(out_dir),
                "home_dir": str(home_dir),
                "runtime_root": str(runtime_root),
                "systemd_system_dir": str(systemd_system_dir),
                "systemd_user_dir": str(systemd_user_dir),
                "journald_dir": str(journald_dir),
                "tripwire_dir": str(tripwire_dir),
                "memory_cap_dir": str(memory_cap_dir),
            },
            "staged_rollback_script": {
                "source_path": str(rollback_script_src),
                "path": str(staged_rollback_path),
                "sha256": staged_rollback_sha,
            },
            "unit_enablement": unit_enablement,
        }
        manifest_bytes = (json.dumps(partial_manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        manifest_sha = write_bytes_atomic(manifest_path, manifest_bytes, mode=0o644)
        print(f"Recorded pre-C7 unit enablement (partial manifest): {manifest_path} (sha256={manifest_sha})")
        print(f"Staged rollback script:                             {staged_rollback_path} (sha256={staged_rollback_sha})")
        return 0

    # Phase 1: upfront read-only validations before mutating out_dir.
    missing_req = [
        flag
        for flag, val in (
            ("--engine-backup", args.engine_backup),
            ("--host-backup", args.host_backup),
            ("--v2-archive", args.v2_archive),
            ("--chatgpt-switch-archive", args.chatgpt_switch_archive),
        )
        if not val
    ]
    if missing_req:
        die(f"missing required step-4 finalization argument(s): {', '.join(missing_req)}")

    existing = load_existing_manifest(manifest_path, act_id)
    if existing is None or "unit_enablement" not in existing:
        die(
            f"missing required step-3 unit_enablement section in {manifest_path}; "
            "run --record-enablement at the start of C7 step 3 before finalizing "
            "(will not synthesize original enablement from post-stop state)"
        )
    unit_enablement = existing["unit_enablement"]
    orig_sys_enablement, orig_user_enablement = validate_unit_enablement_section(
        unit_enablement, systemd_system_dir, journald_dir, systemd_user_dir
    )

    companion_sha = verify_repo(
        companion_repo,
        name="opencode-companion",
        branch="main",
        remote_ref="refs/remotes/origin/main",
        ignore_untracked=False,
    )
    quick_worker_sha = verify_repo(
        quick_worker_repo,
        name="quick-worker",
        branch="master",
        remote_ref="refs/remotes/origin/master",
        ignore_untracked=True,
    )
    if not nexus_repo.is_dir():
        die(f"nexus repository directory missing: {nexus_repo}")
    nexus_sha = run_git(nexus_repo, ["rev-parse", "--verify", "refs/remotes/origin/main^{commit}"]).strip()
    if not HEX40_RE.match(nexus_sha):
        die(f"nexus refs/remotes/origin/main returned non-40-hex commit: {nexus_sha!r}")

    engine_backup = Path(args.engine_backup).resolve()
    host_backup = Path(args.host_backup).resolve()
    v2_archive = Path(args.v2_archive).resolve()
    chatgpt_archive = Path(args.chatgpt_switch_archive).resolve()

    engine_sha = verify_sqlite_file(engine_backup, "engine.sqlite3")
    host_sha = verify_sqlite_file(host_backup, "host.sqlite3")
    v2_sha = verify_sqlite_gz_file(v2_archive, "v2.sqlite3")
    chatgpt_sha = verify_sqlite_gz_file(chatgpt_archive, "chatgpt-switch.sqlite3")

    sudoers_bytes = read_sudoers_bytes(sudoers_file)
    tripwire_info = read_tripwire_install(systemd_system_dir, tripwire_dir)
    memory_cap_info = read_memory_cap_install(memory_cap_dir)

    # G4: read sentinel config preimage upfront (exact path/presence/bytes)
    sentinel_config_path = Path(args.sentinel_config)
    if os.path.lexists(sentinel_config_path):
        sentinel_config_bytes = read_file_or_sudo_cat(sentinel_config_path, "sentinel_config")
    else:
        sentinel_config_bytes = None

    # G5: validate explicit auxiliary SQLite stores and matching memory vectors upfront
    state_root = home_dir / ".local/state/opencode-companion"
    usage_target = (
        expand_home(args.usage_target, home_dir)
        if args.usage_target
        else (state_root / "usage.sqlite")
    )
    mem_index_target = (
        expand_home(args.memory_index_target, home_dir)
        if args.memory_index_target
        else read_config_path_field(companion_repo / "config/memory.json", "index_path", home_dir, "memory index")
    )
    mem_claims_target = (
        expand_home(args.memory_claims_target, home_dir)
        if args.memory_claims_target
        else read_config_path_field(
            companion_repo / "config/memory.json", "claims_db_path", home_dir, "memory claims"
        )
    )
    history_target = (
        expand_home(args.history_archive_target, home_dir)
        if args.history_archive_target
        else read_config_path_field(
            companion_repo / "config/session-history.json", "archive_path", home_dir, "history archive"
        )
    )

    usage_present, usage_src, usage_sha = resolve_aux_sqlite_input(
        "usage.sqlite", args.usage_backup, args.usage_absent
    )
    mem_index_present, mem_index_src, mem_index_sha = resolve_aux_sqlite_input(
        "memory index", args.memory_index_backup, args.memory_index_absent
    )
    mem_claims_present, mem_claims_src, mem_claims_sha = resolve_aux_sqlite_input(
        "memory claims", args.memory_claims_backup, args.memory_claims_absent
    )
    history_present, history_src, history_sha = resolve_aux_sqlite_input(
        "history archive", args.history_archive_backup, args.history_archive_absent
    )

    if not args.memory_vectors_target or not args.memory_vectors_target.strip():
        die("missing required step-4 finalization argument: --memory-vectors-target")
    vectors_target = expand_home(args.memory_vectors_target.strip(), home_dir)
    vec_modes = sum(
        bool(x)
        for x in (args.memory_vectors_tarball, args.memory_vectors_dir, args.memory_vectors_absent)
    )
    if vec_modes != 1:
        die(
            "memory vectors: specify exactly one of --memory-vectors-tarball, "
            "--memory-vectors-dir, or --memory-vectors-absent"
        )
    vectors_tarball_src: Path | None = None
    vectors_dir_src: Path | None = None
    vectors_sha: str | None = None
    if args.memory_vectors_tarball:
        vectors_tarball_src = Path(args.memory_vectors_tarball).resolve()
        vectors_sha = verify_tar_gz_file(vectors_tarball_src, "memory vectors")
    elif args.memory_vectors_dir:
        vectors_dir_src = Path(args.memory_vectors_dir).resolve()
        if not vectors_dir_src.is_dir():
            die(f"memory vectors directory missing or not a directory: {vectors_dir_src}")

    # Phase 2: stage files and archives into out_dir.
    out_dir.mkdir(parents=True, exist_ok=True)
    staged_rollback_sha = copy_file_atomic(rollback_script_src, staged_rollback_path, mode=0o755)

    sudoers_backup_path = out_dir / "files/92-oc-mail-workers"
    sudoers_sha = write_bytes_atomic(sudoers_backup_path, sudoers_bytes, mode=0o640)

    if sentinel_config_bytes is not None:
        sentinel_backup_path = out_dir / "files/sentinels.toml"
        sentinel_config_entry = {
            "target_path": str(sentinel_config_path),
            "present": True,
            "backup_path": str(sentinel_backup_path),
            "sha256": write_bytes_atomic(sentinel_backup_path, sentinel_config_bytes, mode=0o644),
            "mode": "0644",
            "owner": "root:root",
        }
    else:
        sentinel_config_entry = {
            "target_path": str(sentinel_config_path),
            "present": False,
            "backup_path": None,
            "sha256": None,
            "mode": "0644",
            "owner": "root:root",
        }

    if vectors_tarball_src is not None:
        memory_vectors_entry = {
            "source_path": str(vectors_tarball_src),
            "target_path": str(vectors_target),
            "present": True,
            "sha256": vectors_sha,
            "format": "tar_gz",
        }
    elif vectors_dir_src is not None:
        staged_vectors_tgz = out_dir / "state/memory-vectors.tar.gz"
        staged_vectors_sha = archive_dir_atomic(vectors_dir_src, staged_vectors_tgz)
        memory_vectors_entry = {
            "source_path": str(staged_vectors_tgz),
            "target_path": str(vectors_target),
            "present": True,
            "sha256": staged_vectors_sha,
            "format": "tar_gz",
        }
    else:
        memory_vectors_entry = {
            "source_path": None,
            "target_path": str(vectors_target),
            "present": False,
            "sha256": None,
            "format": "tar_gz",
        }

    oc_config_target = companion_repo / "scripts/.oc_config.json"
    if oc_config_target.is_file():
        oc_config_backup = out_dir / "files/oc_config.json"
        oc_config_entry = {
            "target_path": str(oc_config_target),
            "present": True,
            "backup_path": str(oc_config_backup),
            "sha256": copy_file_atomic(oc_config_target, oc_config_backup),
        }
    else:
        oc_config_entry = {
            "target_path": str(oc_config_target),
            "present": False,
            "backup_path": None,
            "sha256": None,
        }

    packages_target = companion_repo / "packages"
    if packages_target.is_dir():
        packages_backup = out_dir / "files/packages.tar.gz"
        packages_entry = {
            "target_path": str(packages_target),
            "present": True,
            "backup_path": str(packages_backup),
            "sha256": archive_dir_atomic(packages_target, packages_backup),
        }
    else:
        packages_entry = {
            "target_path": str(packages_target),
            "present": False,
            "backup_path": None,
            "sha256": None,
        }

    opencode_file_specs = (
        ("opencode_json", home_dir / ".config/opencode/opencode.json", out_dir / "files/opencode.json"),
        ("home_agents_md", home_dir / "AGENTS.md", out_dir / "files/home-AGENTS.md"),
        (
            "quick_worker_agents_md",
            home_dir / ".local/share/opencode-companion/quick-worker/AGENTS.md",
            out_dir / "files/quick-worker-AGENTS.md",
        ),
    )
    opencode_files = []
    for name, target_path, backup_path in opencode_file_specs:
        if target_path.is_file():
            opencode_files.append(
                {
                    "name": name,
                    "target_path": str(target_path),
                    "present": True,
                    "backup_path": str(backup_path),
                    "sha256": copy_file_atomic(target_path, backup_path),
                }
            )
        else:
            opencode_files.append(
                {
                    "name": name,
                    "target_path": str(target_path),
                    "present": False,
                    "backup_path": None,
                    "sha256": None,
                }
            )

    state_dirs = []
    for name in PRE_C7_STATE_DIRS:
        target_dir = state_root / name
        if target_dir.is_dir():
            backup_tgz = out_dir / "state" / f"{name}.tar.gz"
            state_dirs.append(
                {
                    "name": name,
                    "target_path": str(target_dir),
                    "present": True,
                    "backup_path": str(backup_tgz),
                    "sha256": archive_dir_atomic(target_dir, backup_tgz),
                }
            )
        else:
            state_dirs.append(
                {
                    "name": name,
                    "target_path": str(target_dir),
                    "present": False,
                    "backup_path": None,
                    "sha256": None,
                }
            )

    pre_c7_system_units = []
    for rel_unit, kind in PRE_C7_SYSTEM_UNITS:
        target_path = systemd_system_dir / rel_unit
        orig = orig_sys_enablement[rel_unit]
        if orig["present"] and not target_path.is_file():
            die(
                f"pre-C7 system unit {rel_unit} was recorded present at step 3 but is missing at step 4: "
                f"{target_path}"
            )
        if target_path.is_file():
            backup_path = out_dir / "units/system" / rel_unit
            digest = copy_file_atomic(target_path, backup_path)
            pre_c7_system_units.append(
                {
                    "unit": rel_unit,
                    "target_path": str(target_path),
                    "backup_path": str(backup_path),
                    "manager": "system",
                    "kind": kind,
                    "present": True,
                    "sha256": digest,
                    "enabled_state": orig["enabled_state"],
                }
            )
        else:
            pre_c7_system_units.append(
                {
                    "unit": rel_unit,
                    "target_path": str(target_path),
                    "backup_path": None,
                    "manager": "system",
                    "kind": kind,
                    "present": False,
                    "sha256": None,
                    "enabled_state": None,
                }
            )

    journald_target = journald_dir / "journald-oc-oom.conf"
    orig_journald = orig_sys_enablement["journald-oc-oom.conf"]
    if orig_journald["present"] and not journald_target.is_file():
        die(
            f"pre-C7 journald drop-in was recorded present at step 3 but is missing at step 4: "
            f"{journald_target}"
        )
    if journald_target.is_file():
        journald_backup = out_dir / "units/journald/journald-oc-oom.conf"
        pre_c7_system_units.append(
            {
                "unit": "journald-oc-oom.conf",
                "target_path": str(journald_target),
                "backup_path": str(journald_backup),
                "manager": "system",
                "kind": "dropin",
                "present": True,
                "sha256": copy_file_atomic(journald_target, journald_backup),
                "enabled_state": None,
            }
        )
    else:
        pre_c7_system_units.append(
            {
                "unit": "journald-oc-oom.conf",
                "target_path": str(journald_target),
                "backup_path": None,
                "manager": "system",
                "kind": "dropin",
                "present": False,
                "sha256": None,
                "enabled_state": None,
            }
        )

    pre_c7_user_units = []
    for unit_name in PRE_C7_USER_UNITS:
        target_path = systemd_user_dir / unit_name
        orig = orig_user_enablement[unit_name]
        if orig["present"] and not target_path.is_file():
            die(
                f"pre-C7 user unit {unit_name} was recorded present at step 3 but is missing at step 4: "
                f"{target_path}"
            )
        if target_path.is_file():
            backup_path = out_dir / "units/user" / unit_name
            digest = copy_file_atomic(target_path, backup_path)
            pre_c7_user_units.append(
                {
                    "unit": unit_name,
                    "target_path": str(target_path),
                    "backup_path": str(backup_path),
                    "manager": "user",
                    "kind": "unit",
                    "present": True,
                    "sha256": digest,
                    "enabled_state": orig["enabled_state"],
                }
            )
        else:
            pre_c7_user_units.append(
                {
                    "unit": unit_name,
                    "target_path": str(target_path),
                    "backup_path": None,
                    "manager": "user",
                    "kind": "unit",
                    "present": False,
                    "sha256": None,
                    "enabled_state": None,
                }
            )

    new_d2_system_units = [
        {
            "unit": unit_name,
            "target_path": str(systemd_system_dir / unit_name),
            "manager": "system",
        }
        for unit_name in NEW_D2_SYSTEM_UNITS
    ]

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "activation_id": act_id,
        "manifest_complete": True,
        "recorded_enablement_at_utc": unit_enablement["recorded_at_utc"],
        "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stated_loss": STATED_LOSS,
        "paths": {
            "out_dir": str(out_dir),
            "home_dir": str(home_dir),
            "runtime_root": str(runtime_root),
            "systemd_system_dir": str(systemd_system_dir),
            "systemd_user_dir": str(systemd_user_dir),
            "journald_dir": str(journald_dir),
            "tripwire_dir": str(tripwire_dir),
            "memory_cap_dir": str(memory_cap_dir),
        },
        "staged_rollback_script": {
            "source_path": str(rollback_script_src),
            "path": str(staged_rollback_path),
            "sha256": staged_rollback_sha,
        },
        "unit_enablement": unit_enablement,
        "repositories": {
            "opencode_companion": {
                "path": str(companion_repo),
                "branch": "main",
                "remote_ref": "refs/remotes/origin/main",
                "commit": companion_sha,
                "runtime_root": str(runtime_root),
                "published_snapshot_path": str(runtime_root / "opencode-companion" / companion_sha),
            },
            "quick_worker": {
                "path": str(quick_worker_repo),
                "branch": "master",
                "remote_ref": "refs/remotes/origin/master",
                "commit": quick_worker_sha,
            },
            "nexus": {
                "path": str(nexus_repo),
                "remote_ref": "refs/remotes/origin/main",
                "commit": nexus_sha,
                "changed_by_c7": False,
            },
        },
        "sqlite_stores": {
            "engine_sqlite": {
                "source_path": str(engine_backup),
                "sha256": engine_sha,
                "target_path": str(state_root / "engine/engine.sqlite3"),
                "format": "sqlite",
                "present": True,
                "integrity_check": "ok",
            },
            "host_sqlite": {
                "source_path": str(host_backup),
                "sha256": host_sha,
                "target_path": str(state_root / "claude-headless/host.sqlite3"),
                "format": "sqlite",
                "present": True,
                "integrity_check": "ok",
            },
            "v2_sqlite": {
                "source_path": str(v2_archive),
                "sha256": v2_sha,
                "target_path": str(state_root / "manager-v2/v2.sqlite3"),
                "format": "sqlite_gz",
                "present": True,
                "integrity_check": "ok",
            },
            "chatgpt_switch_sqlite": {
                "source_path": str(chatgpt_archive),
                "sha256": chatgpt_sha,
                "target_path": str(state_root / "transcription-pane/chatgpt-switch.sqlite3"),
                "format": "sqlite_gz",
                "present": True,
                "integrity_check": "ok",
            },
            "usage_sqlite": {
                "source_path": str(usage_src) if usage_present else None,
                "sha256": usage_sha if usage_present else None,
                "target_path": str(usage_target),
                "format": "sqlite",
                "present": usage_present,
                "integrity_check": "ok" if usage_present else None,
            },
            "memory_index_sqlite": {
                "source_path": str(mem_index_src) if mem_index_present else None,
                "sha256": mem_index_sha if mem_index_present else None,
                "target_path": str(mem_index_target),
                "format": "sqlite",
                "present": mem_index_present,
                "integrity_check": "ok" if mem_index_present else None,
            },
            "memory_claims_sqlite": {
                "source_path": str(mem_claims_src) if mem_claims_present else None,
                "sha256": mem_claims_sha if mem_claims_present else None,
                "target_path": str(mem_claims_target),
                "format": "sqlite",
                "present": mem_claims_present,
                "integrity_check": "ok" if mem_claims_present else None,
            },
            "history_archive_sqlite": {
                "source_path": str(history_src) if history_present else None,
                "sha256": history_sha if history_present else None,
                "target_path": str(history_target),
                "format": "sqlite",
                "present": history_present,
                "integrity_check": "ok" if history_present else None,
            },
        },
        "memory_vectors": memory_vectors_entry,
        "oc_config": oc_config_entry,
        "packages_dir": packages_entry,
        "sudoers_mail_workers": {
            "target_path": str(sudoers_file),
            "backup_path": str(sudoers_backup_path),
            "mode": "0440",
            "owner": "root:root",
            "present": True,
            "sha256": sudoers_sha,
        },
        "sentinel_config": sentinel_config_entry,
        "opencode_files": opencode_files,
        "state_dirs": state_dirs,
        "display_cache_only_not_archived": list(DISPLAY_CACHE_ONLY_NOT_ARCHIVED),
        "pre_c7_system_units": pre_c7_system_units,
        "pre_c7_user_units": pre_c7_user_units,
        "new_d2_system_units": new_d2_system_units,
        "root_installs": {
            "oc_memory_cap": memory_cap_info,
            "oc_tripwire": tripwire_info,
        },
        "windows_tasks": {
            "wsl_backup_watchdog": {
                "task_name": "wsl-backup-watchdog",
                "script_rel_path": "scripts/windows/wsl_backup_watchdog.ps1",
                "backup_root": args.windows_backup_root,
                "distro": args.windows_distro,
                "wsl_user": args.windows_wsl_user,
                "expected_execution_time_limit": args.windows_watchdog_timeout,
                "powershell_bin": args.powershell_bin,
            },
            "oc_tripwire_e": {
                "task_name": "oc-tripwire-e",
                "deployed_script_windows_path": args.windows_tripwire_script,
                "expected_execution_time_limit": "PT0S",
            },
        },
        "workflowy_10c_manifest_path": manifest_10c,
    }

    manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    manifest_sha = write_bytes_atomic(manifest_path, manifest_bytes, mode=0o644)

    print(f"Wrote C7 rollback manifest: {manifest_path} (sha256={manifest_sha})")
    print(f"Staged rollback script:     {staged_rollback_path} (sha256={staged_rollback_sha})")
    print(f"Rollback invocation:        bash {staged_rollback_path} --manifest {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
PY
