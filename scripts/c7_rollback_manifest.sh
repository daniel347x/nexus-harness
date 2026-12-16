#!/usr/bin/env bash
# c7_rollback_manifest.sh — Standalone pre-merge C7 rollback manifest writer (Unit 10 checkpoint 10d).
#
# Runs after C7 §5.6 step 4's verified SQLite backups and before step 6's merge.
# Builds manifest.json strictly from C7's explicit static lists (zero scans, zero inference,
# zero timeouts, zero polling loops, zero runtime imports, zero Workflowy/NEXUS calls)
# and stages a verbatim executable copy of c7_rollback.sh beside manifest.json.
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
    p.add_argument("--engine-backup", required=True, help="Step 4 verified engine.sqlite3 backup path")
    p.add_argument("--host-backup", required=True, help="Step 4 verified host.sqlite3 backup path")
    p.add_argument("--v2-archive", required=True, help="Step 3 v2.sqlite3.<date>.gz archive path")
    p.add_argument(
        "--chatgpt-switch-archive",
        required=True,
        help="Step 3 chatgpt-switch.sqlite3.<date>.gz archive path",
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

    # Phase 1: upfront read-only validations before creating/writing out_dir.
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

    # Phase 2: stage files and archives into out_dir.
    out_dir.mkdir(parents=True, exist_ok=True)
    staged_rollback_path = out_dir / "c7_rollback.sh"
    staged_rollback_sha = copy_file_atomic(rollback_script_src, staged_rollback_path, mode=0o755)

    sudoers_backup_path = out_dir / "files/92-oc-mail-workers"
    sudoers_sha = write_bytes_atomic(sudoers_backup_path, sudoers_bytes, mode=0o640)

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

    state_root = home_dir / ".local/state/opencode-companion"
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
        if target_path.is_file():
            backup_path = out_dir / "units/system" / rel_unit
            digest = copy_file_atomic(target_path, backup_path)
            enabled_state = (
                query_unit_enabled_state(args.systemctl_bin, "system", rel_unit)
                if kind == "unit"
                else None
            )
            pre_c7_system_units.append(
                {
                    "unit": rel_unit,
                    "target_path": str(target_path),
                    "backup_path": str(backup_path),
                    "manager": "system",
                    "kind": kind,
                    "present": True,
                    "sha256": digest,
                    "enabled_state": enabled_state,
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
        if target_path.is_file():
            backup_path = out_dir / "units/user" / unit_name
            digest = copy_file_atomic(target_path, backup_path)
            enabled_state = query_unit_enabled_state(args.systemctl_bin, "user", unit_name)
            pre_c7_user_units.append(
                {
                    "unit": unit_name,
                    "target_path": str(target_path),
                    "backup_path": str(backup_path),
                    "manager": "user",
                    "kind": "unit",
                    "present": True,
                    "sha256": digest,
                    "enabled_state": enabled_state,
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
        "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stated_loss": STATED_LOSS,
        "paths": {
            "out_dir": str(out_dir),
            "home_dir": str(home_dir),
            "runtime_root": str(runtime_root),
            "systemd_system_dir": str(systemd_system_dir),
            "systemd_user_dir": str(systemd_user_dir),
            "journald_dir": str(journald_dir),
        },
        "staged_rollback_script": {
            "source_path": str(rollback_script_src),
            "path": str(staged_rollback_path),
            "sha256": staged_rollback_sha,
        },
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
            },
            "host_sqlite": {
                "source_path": str(host_backup),
                "sha256": host_sha,
                "target_path": str(state_root / "claude-headless/host.sqlite3"),
                "format": "sqlite",
            },
            "v2_sqlite": {
                "source_path": str(v2_archive),
                "sha256": v2_sha,
                "target_path": str(state_root / "manager-v2/v2.sqlite3"),
                "format": "sqlite_gz",
            },
            "chatgpt_switch_sqlite": {
                "source_path": str(chatgpt_archive),
                "sha256": chatgpt_sha,
                "target_path": str(state_root / "transcription-pane/chatgpt-switch.sqlite3"),
                "format": "sqlite_gz",
            },
        },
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
        "workflowy_10c_manifest_path": manifest_10c,
    }

    manifest_path = out_dir / "manifest.json"
    manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    manifest_sha = write_bytes_atomic(manifest_path, manifest_bytes, mode=0o644)

    print(f"Wrote C7 rollback manifest: {manifest_path} (sha256={manifest_sha})")
    print(f"Staged rollback script:     {staged_rollback_path} (sha256={staged_rollback_sha})")
    print(f"Rollback invocation:        bash {staged_rollback_path} --manifest {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
PY
