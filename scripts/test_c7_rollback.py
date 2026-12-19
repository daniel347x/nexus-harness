"""Targeted tests for Unit 10 checkpoint 10d & packet-c7tail: C7 rollback manifest writer, rollback script, and recovery guide.

Every test operates strictly on copies and recording stubs under pytest tmp_path;
zero live repositories, stores, systemd units, sudoers files, Windows tasks, sockets, or daemons are touched.
"""
from __future__ import annotations

import ast
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import tarfile
import threading
import tomllib

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_SCRIPT = REPO_ROOT / "scripts/c7_rollback_manifest.sh"
ROLLBACK_SCRIPT = REPO_ROOT / "scripts/c7_rollback.sh"
RECOVERY_GUIDE = REPO_ROOT / "docs/c7-recovery-doors.md"

EXPECTED_STATED_LOSS = (
    "What a rollback loses: whatever the new store has taken in since C7 step 6 "
    "(messages, decisions, rulings)."
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_manifest_unit_lists() -> tuple[list[tuple[str, str]], list[str], list[str]]:
    mf_text = MANIFEST_SCRIPT.read_text(encoding="utf-8")
    py_src = mf_text.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    consts: dict[str, object] = {}
    for node in ast.parse(py_src).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in ("PRE_C7_SYSTEM_UNITS", "PRE_C7_USER_UNITS", "NEW_D2_SYSTEM_UNITS"):
                consts[name] = ast.literal_eval(node.value)
    return (
        list(consts["PRE_C7_SYSTEM_UNITS"]),
        list(consts["PRE_C7_USER_UNITS"]),
        list(consts["NEW_D2_SYSTEM_UNITS"]),
    )


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo_with_origin(
    root: Path,
    name: str,
    branch: str,
    files: dict[str, str],
) -> tuple[Path, Path, str]:
    bare = root / f"{name}.origin.git"
    work = root / name
    subprocess.run(["git", "init", "--bare", "-b", branch, str(bare)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-b", branch, str(work)], check=True, capture_output=True)
    _git(work, "config", "user.email", "test@example.invalid")
    _git(work, "config", "user.name", "C7 Rollback Test")
    _git(work, "remote", "add", "origin", str(bare))
    for rel, content in files.items():
        dest = work / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-m", f"initial {name} pre-C7 commit")
    _git(work, "push", "-u", "origin", branch)
    sha = _git(work, "rev-parse", "HEAD")
    return work, bare, sha


def _make_sqlite_db(path: Path, table: str, rows: list[tuple[int, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, val TEXT NOT NULL)")
        conn.executemany(f"INSERT INTO {table} (id, val) VALUES (?, ?)", rows)
        conn.commit()
    finally:
        conn.close()


def _gzip_file(src: Path, dest_gz: Path) -> None:
    dest_gz.parent.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as fin, gzip.open(dest_gz, "wb") as fout:
        fout.write(fin.read())


def _tar_gz_dir(src_dir: Path, dest_tgz: Path) -> None:
    dest_tgz.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(dest_tgz, mode="w:gz") as tf:
        for root, dirs, files in os.walk(src_dir, followlinks=False):
            dirs.sort()
            files.sort()
            root_path = Path(root)
            rel_root = root_path.relative_to(src_dir)
            if rel_root != Path("."):
                tf.add(root_path, arcname=str(rel_root), recursive=False)
            for name in files:
                full = root_path / name
                tf.add(full, arcname=str(full.relative_to(src_dir)), recursive=False)


def _write_systemctl_map(map_file: Path, enabled_map: dict[tuple[str, str], str]) -> None:
    serialized = {f"{mgr}:{unit}": state for (mgr, unit), state in enabled_map.items()}
    map_file.parent.mkdir(parents=True, exist_ok=True)
    map_file.write_text(json.dumps(serialized, indent=2) + "\n", encoding="utf-8")


def _make_systemctl_stub(
    tmp_path: Path,
    enabled_map: dict[tuple[str, str], str],
    *,
    call_log: Path | None = None,
) -> tuple[Path, Path]:
    stub = tmp_path / "stub_systemctl.py"
    map_file = tmp_path / "systemctl_enabled_map.json"
    _write_systemctl_map(map_file, enabled_map)
    log_snippet = (
        f"open({str(call_log)!r}, 'a', encoding='utf-8').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        if call_log is not None
        else ""
    )
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        + log_snippet
        + f"data = json.loads(open({str(map_file)!r}, encoding='utf-8').read())\n"
        "args = sys.argv[1:]\n"
        "mgr = 'system'\n"
        "if args and args[0] == '--user':\n"
        "    mgr = 'user'\n"
        "    args = args[1:]\n"
        "if len(args) == 2 and args[0] == 'is-enabled':\n"
        "    state = data.get(f'{mgr}:{args[1]}', 'disabled')\n"
        "    print(state)\n"
        "    raise SystemExit(0 if state in ('enabled', 'static', 'indirect') else 1)\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return stub, map_file


def _build_c1_fixture(tmp_path: Path, *, all_units: bool = False) -> dict:
    repos_root = tmp_path / "repos"
    repos_root.mkdir(parents=True, exist_ok=True)
    companion_repo, companion_origin, companion_sha = _init_repo_with_origin(
        repos_root,
        "opencode-companion",
        "main",
        {
            ".gitignore": "scripts/.oc_config.json\npackages/\n",
            "README.md": "pre-C7 companion\n",
            "scripts/placeholder.txt": "pre-C7\n",
            "config/memory.json": json.dumps(
                {
                    "index_path": "~/.cache/opencode-companion/memory/index.sqlite3",
                    "cache_dir": "~/.cache/opencode-companion/memory",
                    "claims_db_path": "~/.local/state/opencode-companion/memory/claims.sqlite3",
                },
                indent=2,
            )
            + "\n",
            "config/session-history.json": json.dumps(
                {
                    "archive_path": "~/.local/state/opencode-companion/history/archive.sqlite3",
                },
                indent=2,
            )
            + "\n",
            "config/command_memory_cap.json": json.dumps(
                {
                    "schema": "command-memory-cap/1",
                    "install_path": "/usr/local/lib/oc-memory-cap",
                    "native_names": ["bash", "zsh", "sh", "pwsh", "powershell", "cmd"],
                },
                indent=2,
            )
            + "\n",
            "scripts/windows/wsl_backup_watchdog.ps1": (
                "# pre-C7 watchdog\n"
                "param([switch]$Install, [string]$Root = 'E:\\WSL-Backup', [string]$Distro = 'Ubuntu')\n"
            ),
        },
    )
    quick_worker_repo, quick_worker_origin, quick_worker_sha = _init_repo_with_origin(
        repos_root,
        "quick-worker",
        "master",
        {
            "AGENTS.md": "pre-C7 quick-worker AGENTS\n",
        },
    )
    # Real live quick-worker holds Dan's unrelated untracked .txt notes: must be tolerated.
    (quick_worker_repo / "dan-notes.txt").write_text("unrelated untracked note\n", encoding="utf-8")

    nexus_repo, nexus_origin, nexus_sha = _init_repo_with_origin(
        repos_root,
        "workflowy-nexus-mcp-tools",
        "main",
        {"README.md": "nexus baseline\n"},
    )

    # Untracked live-data files inside opencode-companion
    oc_config = companion_repo / "scripts/.oc_config.json"
    oc_config.write_text(json.dumps({"claude_max_seats": 50}, indent=2) + "\n", encoding="utf-8")
    packages_dir = companion_repo / "packages"
    packages_dir.mkdir()
    (packages_dir / "seatbases.json").write_text('{"base":"pre-c7"}\n', encoding="utf-8")

    # Step 4 SQLite backups (core + G5 auxiliary 4) and Step 3 gzipped archives
    backups_dir = tmp_path / "step4-backups"
    engine_backup = backups_dir / "engine.sqlite3"
    host_backup = backups_dir / "host.sqlite3"
    usage_backup = backups_dir / "usage.sqlite"
    memory_index_backup = backups_dir / "memory_index.sqlite3"
    memory_claims_backup = backups_dir / "memory_claims.sqlite3"
    history_archive_backup = backups_dir / "history_archive.sqlite3"
    _make_sqlite_db(engine_backup, "meta_program_truth", [(1, "pre-c7-engine")])
    _make_sqlite_db(host_backup, "sessions", [(1, "pre-c7-host")])
    _make_sqlite_db(usage_backup, "usage_samples", [(1, "pre-c7-usage")])
    _make_sqlite_db(memory_index_backup, "mem_docs", [(1, "pre-c7-mem-index")])
    _make_sqlite_db(memory_claims_backup, "mem_claims", [(1, "pre-c7-mem-claims")])
    _make_sqlite_db(history_archive_backup, "history_rows", [(1, "pre-c7-history")])

    raw_v2 = tmp_path / "raw_v2.sqlite3"
    raw_switch = tmp_path / "raw_switch.sqlite3"
    _make_sqlite_db(raw_v2, "v2_items", [(1, "pre-c7-v2")])
    _make_sqlite_db(raw_switch, "switch_state", [(1, "pre-c7-switch")])
    v2_archive = tmp_path / "retired/manager-v2/v2.sqlite3.20261215.gz"
    chatgpt_archive = tmp_path / "retired/chatgpt-switch/chatgpt-switch.sqlite3.20261215.gz"
    _gzip_file(raw_v2, v2_archive)
    _gzip_file(raw_switch, chatgpt_archive)

    # Matching pre-C7 memory vectors directory + tarball snapshot
    vectors_src_dir = tmp_path / "step4-vectors-src"
    (vectors_src_dir / "pplx-ctx-2048-L1").mkdir(parents=True)
    (vectors_src_dir / "pplx-ctx-2048-L1/matrix.bin").write_bytes(b"pre-c7-vector-matrix-bytes")
    (vectors_src_dir / "pplx-ctx-2048-L1/meta.json").write_text('{"generation":7}\n', encoding="utf-8")
    vectors_tarball = backups_dir / "memory_vectors.tar.gz"
    _tar_gz_dir(vectors_src_dir, vectors_tarball)

    # Home files and state directories
    home_dir = tmp_path / "home"
    (home_dir / ".config/opencode/agents").mkdir(parents=True)
    (home_dir / ".config/opencode/plugins").mkdir(parents=True)
    (home_dir / ".config/opencode/opencode.json").write_text('{"model":"pre-c7"}\n', encoding="utf-8")
    (home_dir / ".config/opencode/agents/foreign-custom.md").write_text("foreign custom agent\n", encoding="utf-8")
    (home_dir / ".config/opencode/agents/oc-managed.md").write_text("pre-c7 managed agent\n", encoding="utf-8")
    (home_dir / ".config/opencode/plugins/foreign-plugin.ts").write_text("// foreign plugin\n", encoding="utf-8")
    (home_dir / ".config/opencode/service.json").write_text(
        '{"password":"SERVICE-JSON-SECRET-DO-NOT-ARCHIVE"}\n', encoding="utf-8"
    )
    (home_dir / "AGENTS.md").write_text("pre-C7 home AGENTS\n", encoding="utf-8")
    qw_managed = home_dir / ".local/share/opencode-companion/quick-worker/AGENTS.md"
    qw_managed.parent.mkdir(parents=True)
    qw_managed.write_text("pre-C7 managed quick-worker AGENTS\n", encoding="utf-8")

    vectors_target = home_dir / ".cache/opencode-companion/memory/vectors"

    state_root = home_dir / ".local/state/opencode-companion"
    for present_dir in ("allocator", "base-warm", "billing-identity"):
        d = state_root / present_dir
        d.mkdir(parents=True)
        (d / "marker.txt").write_text(f"pre-c7-{present_dir}\n", encoding="utf-8")
    # Leave desk-wakes and neon-close absent to test present: False handling.

    # Sudoers file
    sudoers_file = tmp_path / "etc/sudoers.d/92-oc-mail-workers"
    sudoers_file.parent.mkdir(parents=True)
    sudoers_file.write_text(
        "daniel347x ALL=(root) NOPASSWD: /usr/bin/systemctl start --no-block oc-mail-claude.service\n",
        encoding="utf-8",
    )

    # Systemd units, drop-ins, journald dir, commit-pinned root installs, sentinel config
    sys_dir = tmp_path / "etc/systemd/system"
    sys_dir.mkdir(parents=True)
    journald_dir = tmp_path / "etc/systemd/journald.conf.d"
    journald_dir.mkdir(parents=True)
    user_dir = home_dir / ".config/systemd/user"
    user_dir.mkdir(parents=True)

    tripwire_dir = tmp_path / "usr/local/lib/oc-tripwire"
    tripwire_commit = "a" * 40
    (tripwire_dir / "commits" / tripwire_commit).mkdir(parents=True)
    (tripwire_dir / "commits" / tripwire_commit / "oc_tripwire.py").write_text("# pre-c7\n", encoding="utf-8")
    # No symlink in tripwire_dir — matches live disk!

    sentinel_config = tmp_path / "etc/oc-tripwire/sentinels.toml"
    sentinel_config.parent.mkdir(parents=True)
    sentinel_config.write_text(
        'mode = "halt"\n'
        'user = "daniel347x"\n'
        f'trip_script = "{tripwire_dir}/commits/{tripwire_commit}/oc_tripwire.py"\n'
        'folders = ["/mnt/e/custom-sentinel-a", "/mnt/e/custom-sentinel-b"]\n'
        'windows_folders = ["E:\\\\CustomSentinel"]\n',
        encoding="utf-8",
    )

    memory_cap_dir = tmp_path / "usr/local/lib/oc-memory-cap"
    memory_cap_commit = "b" * 40
    (memory_cap_dir / "commits" / memory_cap_commit).mkdir(parents=True)
    (memory_cap_dir / "commits" / memory_cap_commit / "memory_cap_exec.py").write_text("# pre-c7\n", encoding="utf-8")
    os.symlink(
        f"commits/{memory_cap_commit}/memory_cap_exec.py",
        memory_cap_dir / "memory_cap_exec.py",
    )

    enabled_map: dict[tuple[str, str], str] = {}
    if all_units:
        pre_sys_defs, pre_usr_defs, _ = _load_manifest_unit_lists()
        disabled_sys_timers = {"oc-export.timer", "oc-history-sweep-first-trim.timer"}
        enabled_sys_services = {"oc-engine.service", "oc-tripwire.service", "oc-memory-cap-watch.service"}
        for rel_unit, kind in pre_sys_defs:
            p = sys_dir / rel_unit
            p.parent.mkdir(parents=True, exist_ok=True)
            if rel_unit == "oc-tripwire.service":
                p.write_text(
                    "[Unit]\nDescription=tripwire\n[Service]\n"
                    f"ExecStart=/usr/bin/python3 -I {tripwire_dir}/commits/{tripwire_commit}/oc_tripwire.py "
                    f"--config {sentinel_config} watch\n",
                    encoding="utf-8",
                )
            elif kind == "dropin":
                p.write_text("[Slice]\nMemoryMax=4G\n", encoding="utf-8")
            else:
                p.write_text(f"[Unit]\nDescription=pre-c7 {rel_unit}\n", encoding="utf-8")
            if kind == "unit":
                if rel_unit in disabled_sys_timers:
                    enabled_map[("system", rel_unit)] = "disabled"
                elif rel_unit.endswith(".timer") or rel_unit in enabled_sys_services:
                    enabled_map[("system", rel_unit)] = "enabled"
                else:
                    enabled_map[("system", rel_unit)] = "static"
        disabled_usr_timers = {"oc-base-warm.timer", "usage-db-backup.timer"}
        for unit_name in pre_usr_defs:
            p = user_dir / unit_name
            p.write_text(f"[Unit]\nDescription=pre-c7 user {unit_name}\n", encoding="utf-8")
            if unit_name in disabled_usr_timers:
                enabled_map[("user", unit_name)] = "disabled"
            elif unit_name.endswith(".timer") or unit_name == "oc-phone-links.service":
                enabled_map[("user", unit_name)] = "enabled"
            else:
                enabled_map[("user", unit_name)] = "static"
    else:
        (sys_dir / "oc-engine.service").write_text("[Unit]\nDescription=pre-c7 engine\n", encoding="utf-8")
        (sys_dir / "oc-mail-claude.service").write_text("[Unit]\nDescription=pre-c7 mail claude\n", encoding="utf-8")
        (sys_dir / "oc-desk-sweep.timer").write_text("[Unit]\nDescription=pre-c7 desk sweep\n", encoding="utf-8")
        (sys_dir / "oc-export.timer").write_text("[Unit]\nDescription=pre-c7 export disabled\n", encoding="utf-8")
        (sys_dir / "oc-tripwire.service").write_text(
            "[Unit]\nDescription=tripwire\n[Service]\n"
            f"ExecStart=/usr/bin/python3 -I {tripwire_dir}/commits/{tripwire_commit}/oc_tripwire.py "
            f"--config {sentinel_config} watch\n",
            encoding="utf-8",
        )
        (sys_dir / "engine-room-tools.slice").write_text("[Slice]\nMemoryHigh=8G\n", encoding="utf-8")
        dropin = sys_dir / "engine-room-tools-.slice.d/50-session-memory.conf"
        dropin.parent.mkdir(parents=True)
        dropin.write_text("[Slice]\nMemoryMax=4G\n", encoding="utf-8")

        (user_dir / "oc-strands.timer").write_text("[Timer]\nOnBootSec=1m\n", encoding="utf-8")
        (user_dir / "oc-base-warm.timer").write_text("[Timer]\nOnBootSec=2m\n", encoding="utf-8")
        (user_dir / "oc-phone-links.service").write_text("[Service]\nExecStart=/bin/true\n", encoding="utf-8")

        enabled_map = {
            ("system", "oc-engine.service"): "enabled",
            ("system", "oc-mail-claude.service"): "static",
            ("system", "oc-desk-sweep.timer"): "enabled",
            ("system", "oc-export.timer"): "disabled",
            ("system", "oc-tripwire.service"): "enabled",
            ("system", "engine-room-tools.slice"): "static",
            ("user", "oc-strands.timer"): "enabled",
            ("user", "oc-base-warm.timer"): "disabled",
            ("user", "oc-phone-links.service"): "enabled",
        }

    systemctl_call_log = tmp_path / "systemctl_manifest_calls.jsonl"
    systemctl_stub, systemctl_map_file = _make_systemctl_stub(
        tmp_path, enabled_map, call_log=systemctl_call_log
    )

    dummy_rollback = tmp_path / "source_c7_rollback.sh"
    dummy_rollback.write_text("#!/usr/bin/env bash\necho staged-rollback-payload\n", encoding="utf-8")
    dummy_rollback.chmod(0o755)

    out_dir = tmp_path / "backups/c7-rollback-c7-test-001"
    runtime_root = tmp_path / "runtime"
    manifest_10c = tmp_path / "10c/10c_manifest.json"
    windows_tasks_file = tmp_path / "fake_windows_tasks.json"
    windows_tasks_file.write_text("{}\n", encoding="utf-8")

    return {
        "companion_repo": companion_repo,
        "companion_origin": companion_origin,
        "companion_sha": companion_sha,
        "quick_worker_repo": quick_worker_repo,
        "quick_worker_origin": quick_worker_origin,
        "quick_worker_sha": quick_worker_sha,
        "nexus_repo": nexus_repo,
        "nexus_origin": nexus_origin,
        "nexus_sha": nexus_sha,
        "engine_backup": engine_backup,
        "host_backup": host_backup,
        "usage_backup": usage_backup,
        "memory_index_backup": memory_index_backup,
        "memory_claims_backup": memory_claims_backup,
        "history_archive_backup": history_archive_backup,
        "vectors_src_dir": vectors_src_dir,
        "vectors_tarball": vectors_tarball,
        "vectors_target": vectors_target,
        "v2_archive": v2_archive,
        "chatgpt_archive": chatgpt_archive,
        "home_dir": home_dir,
        "sudoers_file": sudoers_file,
        "sentinel_config": sentinel_config,
        "sys_dir": sys_dir,
        "journald_dir": journald_dir,
        "user_dir": user_dir,
        "tripwire_dir": tripwire_dir,
        "tripwire_commit": tripwire_commit,
        "memory_cap_dir": memory_cap_dir,
        "memory_cap_commit": memory_cap_commit,
        "enabled_map": enabled_map,
        "systemctl_stub": systemctl_stub,
        "systemctl_map_file": systemctl_map_file,
        "systemctl_call_log": systemctl_call_log,
        "dummy_rollback": dummy_rollback,
        "out_dir": out_dir,
        "runtime_root": runtime_root,
        "manifest_10c": manifest_10c,
        "windows_tasks_file": windows_tasks_file,
    }


def _run_record_enablement(
    fx: dict,
    *,
    rollback_script: Path | None = None,
    activation_id: str = "c7-test-001",
    out_dir: Path | None = None,
    systemctl_bin: Path | None = None,
    extra_args: list[str] | None = None,
):
    cmd = [
        "bash",
        str(MANIFEST_SCRIPT),
        "--record-enablement",
        "--activation-id",
        activation_id,
        "--out-dir",
        str(out_dir or fx["out_dir"]),
        "--runtime-root",
        str(fx["runtime_root"]),
        "--home-dir",
        str(fx["home_dir"]),
        "--systemd-system-dir",
        str(fx["sys_dir"]),
        "--journald-dir",
        str(fx["journald_dir"]),
        "--tripwire-dir",
        str(fx["tripwire_dir"]),
        "--memory-cap-dir",
        str(fx["memory_cap_dir"]),
        "--rollback-script",
        str(rollback_script or fx["dummy_rollback"]),
        "--systemctl-bin",
        str(systemctl_bin or fx["systemctl_stub"]),
    ]
    if extra_args:
        cmd.extend(extra_args)
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _run_manifest_writer(
    fx: dict,
    *,
    rollback_script: Path | None = None,
    activation_id: str = "c7-test-001",
    out_dir: Path | None = None,
    record_enablement_first: bool = True,
    systemctl_bin: Path | None = None,
    powershell_bin: str = "powershell.exe",
    skip_flags: set[str] | None = None,
    extra_args: list[str] | None = None,
):
    skip = skip_flags or set()
    target_out = out_dir or fx["out_dir"]
    if record_enablement_first:
        pre = _run_record_enablement(
            fx,
            rollback_script=rollback_script,
            activation_id=activation_id,
            out_dir=target_out,
            systemctl_bin=systemctl_bin,
        )
        assert pre.returncode == 0, pre.stderr

    cmd = [
        "bash",
        str(MANIFEST_SCRIPT),
        "--activation-id",
        activation_id,
        "--engine-backup",
        str(fx["engine_backup"]),
        "--host-backup",
        str(fx["host_backup"]),
        "--v2-archive",
        str(fx["v2_archive"]),
        "--chatgpt-switch-archive",
        str(fx["chatgpt_archive"]),
        "--out-dir",
        str(target_out),
        "--companion-repo",
        str(fx["companion_repo"]),
        "--quick-worker-repo",
        str(fx["quick_worker_repo"]),
        "--nexus-repo",
        str(fx["nexus_repo"]),
        "--runtime-root",
        str(fx["runtime_root"]),
        "--home-dir",
        str(fx["home_dir"]),
        "--systemd-system-dir",
        str(fx["sys_dir"]),
        "--journald-dir",
        str(fx["journald_dir"]),
        "--sudoers-file",
        str(fx["sudoers_file"]),
        "--sentinel-config",
        str(fx["sentinel_config"]),
        "--tripwire-dir",
        str(fx["tripwire_dir"]),
        "--memory-cap-dir",
        str(fx["memory_cap_dir"]),
        "--manifest-10c",
        str(fx["manifest_10c"]),
        "--rollback-script",
        str(rollback_script or fx["dummy_rollback"]),
        "--systemctl-bin",
        str(systemctl_bin or fx["systemctl_stub"]),
        "--windows-backup-root",
        r"E:\WSL-Backup",
        "--windows-distro",
        "Ubuntu",
        "--powershell-bin",
        powershell_bin,
    ]
    optional_pairs = (
        ("--usage-backup", str(fx["usage_backup"])),
        ("--memory-index-backup", str(fx["memory_index_backup"])),
        ("--memory-claims-backup", str(fx["memory_claims_backup"])),
        ("--history-archive-backup", str(fx["history_archive_backup"])),
        ("--memory-vectors-target", str(fx["vectors_target"])),
        ("--memory-vectors-tarball", str(fx["vectors_tarball"])),
    )
    for flag, val in optional_pairs:
        if flag not in skip:
            cmd.extend([flag, val])
    if extra_args:
        cmd.extend(extra_args)
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def test_c1_manifest_writer_generates_complete_verified_manifest_and_stages_script(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    proc = _run_manifest_writer(fx)
    assert proc.returncode == 0, proc.stderr

    manifest_path = fx["out_dir"] / "manifest.json"
    staged_script = fx["out_dir"] / "c7_rollback.sh"
    assert manifest_path.is_file()
    assert staged_script.is_file()
    assert staged_script.read_bytes() == fx["dummy_rollback"].read_bytes()
    assert stat.S_IMODE(staged_script.stat().st_mode) & 0o111 == 0o111

    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["manifest_complete"] is True
    assert data["activation_id"] == "c7-test-001"
    assert data["stated_loss"] == EXPECTED_STATED_LOSS
    assert data["staged_rollback_script"]["path"] == str(staged_script.resolve())
    assert data["staged_rollback_script"]["sha256"] == _sha256(staged_script)
    assert "unit_enablement" in data

    # Repositories
    repos = data["repositories"]
    assert repos["opencode_companion"]["commit"] == fx["companion_sha"]
    assert repos["opencode_companion"]["branch"] == "main"
    assert repos["opencode_companion"]["remote_ref"] == "refs/remotes/origin/main"
    assert repos["opencode_companion"]["published_snapshot_path"] == str(
        fx["runtime_root"] / "opencode-companion" / fx["companion_sha"]
    )
    assert repos["quick_worker"]["commit"] == fx["quick_worker_sha"]
    assert repos["quick_worker"]["branch"] == "master"
    assert repos["quick_worker"]["remote_ref"] == "refs/remotes/origin/master"
    assert repos["nexus"]["commit"] == fx["nexus_sha"]
    assert repos["nexus"]["changed_by_c7"] is False

    # All 8 SQLite stores (core 4 + G5 auxiliary 4) and matching vectors
    stores = data["sqlite_stores"]
    assert stores["engine_sqlite"]["sha256"] == _sha256(fx["engine_backup"])
    assert stores["engine_sqlite"]["format"] == "sqlite"
    assert stores["engine_sqlite"]["integrity_check"] == "ok"
    assert stores["host_sqlite"]["sha256"] == _sha256(fx["host_backup"])
    assert stores["host_sqlite"]["format"] == "sqlite"
    assert stores["v2_sqlite"]["sha256"] == _sha256(fx["v2_archive"])
    assert stores["v2_sqlite"]["format"] == "sqlite_gz"
    assert stores["chatgpt_switch_sqlite"]["sha256"] == _sha256(fx["chatgpt_archive"])
    assert stores["chatgpt_switch_sqlite"]["format"] == "sqlite_gz"
    assert stores["usage_sqlite"]["sha256"] == _sha256(fx["usage_backup"])
    assert stores["usage_sqlite"]["target_path"] == str(fx["home_dir"] / ".local/state/opencode-companion/usage.sqlite")
    assert stores["memory_index_sqlite"]["sha256"] == _sha256(fx["memory_index_backup"])
    assert stores["memory_index_sqlite"]["target_path"] == str(
        fx["home_dir"] / ".cache/opencode-companion/memory/index.sqlite3"
    )
    assert stores["memory_claims_sqlite"]["sha256"] == _sha256(fx["memory_claims_backup"])
    assert stores["memory_claims_sqlite"]["target_path"] == str(
        fx["home_dir"] / ".local/state/opencode-companion/memory/claims.sqlite3"
    )
    assert stores["history_archive_sqlite"]["sha256"] == _sha256(fx["history_archive_backup"])
    assert stores["history_archive_sqlite"]["target_path"] == str(
        fx["home_dir"] / ".local/state/opencode-companion/history/archive.sqlite3"
    )
    assert data["memory_vectors"]["present"] is True
    assert data["memory_vectors"]["sha256"] == _sha256(fx["vectors_tarball"])
    assert data["memory_vectors"]["target_path"] == str(fx["vectors_target"])

    # Config, packages, sudoers, sentinel config, OpenCode files (never service.json!)
    assert data["oc_config"]["present"] is True
    assert data["oc_config"]["sha256"] == _sha256(Path(data["oc_config"]["backup_path"]))
    assert data["packages_dir"]["present"] is True
    assert data["packages_dir"]["sha256"] == _sha256(Path(data["packages_dir"]["backup_path"]))
    with tarfile.open(data["packages_dir"]["backup_path"], "r:gz") as tf:
        assert "seatbases.json" in tf.getnames()
    assert data["sudoers_mail_workers"]["mode"] == "0440"
    assert data["sudoers_mail_workers"]["owner"] == "root:root"
    assert data["sudoers_mail_workers"]["sha256"] == _sha256(fx["sudoers_file"])
    assert data["sentinel_config"]["present"] is True
    assert data["sentinel_config"]["sha256"] == _sha256(fx["sentinel_config"])
    assert data["sentinel_config"]["target_path"] == str(fx["sentinel_config"])

    oc_files = {row["name"]: row for row in data["opencode_files"]}
    assert set(oc_files) == {"opencode_json", "home_agents_md", "quick_worker_agents_md"}
    for row in oc_files.values():
        assert row["present"] is True
        assert row["sha256"] == _sha256(Path(row["backup_path"]))
    assert "SERVICE-JSON-SECRET" not in manifest_path.read_text(encoding="utf-8")

    # State dirs: 3 present, 2 absent, explicit display-cache note
    sdirs = {row["name"]: row for row in data["state_dirs"]}
    assert set(sdirs) == {"allocator", "base-warm", "desk-wakes", "billing-identity", "neon-close"}
    for present_name in ("allocator", "base-warm", "billing-identity"):
        assert sdirs[present_name]["present"] is True
        assert sdirs[present_name]["sha256"] == _sha256(Path(sdirs[present_name]["backup_path"]))
    for absent_name in ("desk-wakes", "neon-close"):
        assert sdirs[absent_name]["present"] is False
        assert sdirs[absent_name]["backup_path"] is None
    assert data["display_cache_only_not_archived"] == ["stream-native", "telemetry-cache"]

    # Units: pre-C7 system/user units + absent journald-oc-oom.conf + 43 NEW D2 system units with 0 overlap
    sys_units = {row["unit"]: row for row in data["pre_c7_system_units"]}
    assert sys_units["oc-engine.service"]["present"] is True
    assert sys_units["oc-engine.service"]["enabled_state"] == "enabled"
    assert sys_units["oc-engine.service"]["sha256"] == _sha256(fx["sys_dir"] / "oc-engine.service")
    assert sys_units["oc-mail-claude.service"]["enabled_state"] == "static"
    assert sys_units["oc-export.timer"]["enabled_state"] == "disabled"
    assert sys_units["engine-room-tools-.slice.d/50-session-memory.conf"]["kind"] == "dropin"
    assert sys_units["engine-room-tools-.slice.d/50-session-memory.conf"]["present"] is True
    assert sys_units["journald-oc-oom.conf"]["present"] is False
    assert sys_units["journald-oc-oom.conf"]["kind"] == "dropin"

    user_units = {row["unit"]: row for row in data["pre_c7_user_units"]}
    assert len(user_units) == 17
    assert user_units["oc-strands.timer"]["enabled_state"] == "enabled"
    assert user_units["oc-base-warm.timer"]["enabled_state"] == "disabled"
    assert user_units["usage-db-build.timer"]["present"] is False

    new_d2_names = [row["unit"] for row in data["new_d2_system_units"]]
    assert len(new_d2_names) == 45
    assert len(set(new_d2_names)) == 45
    assert set(new_d2_names).isdisjoint(set(sys_units))

    # Root installs (historical evidence) and explicit windows_tasks
    assert data["root_installs"]["oc_tripwire"]["present"] is True
    assert data["root_installs"]["oc_tripwire"]["commit"] == fx["tripwire_commit"]
    assert data["root_installs"]["oc_memory_cap"]["present"] is True
    assert data["root_installs"]["oc_memory_cap"]["commit"] == fx["memory_cap_commit"]
    assert data["windows_tasks"]["wsl_backup_watchdog"]["backup_root"] == r"E:\WSL-Backup"
    assert data["windows_tasks"]["wsl_backup_watchdog"]["distro"] == "Ubuntu"
    assert data["windows_tasks"]["wsl_backup_watchdog"]["wsl_user"] is None
    assert data["workflowy_10c_manifest_path"] == str(fx["manifest_10c"].resolve())


def test_c1_record_enablement_partial_manifest_refused_and_preserved_across_disables(tmp_path: Path):
    """Packet-c7tail G3: --record-enablement captures step-3 originals into ONE manifest, refuses partial rollback, and preserves originals on reruns."""
    fx = _build_c1_fixture(tmp_path)

    # 1. Finalizing without prior --record-enablement refuses loudly (never synthesizes post-stop state).
    proc_no_pre = _run_manifest_writer(fx, rollback_script=ROLLBACK_SCRIPT, record_enablement_first=False)
    assert proc_no_pre.returncode != 0
    assert "unit_enablement" in proc_no_pre.stderr
    assert not (fx["out_dir"] / "manifest.json").exists()

    # 2. Step-3 --record-enablement needs NO SQLite args, stages c7_rollback.sh, writes partial manifest.json,
    #    and only calls `systemctl is-enabled` (never stop/start/enable/disable).
    proc_rec = _run_record_enablement(fx, rollback_script=ROLLBACK_SCRIPT)
    assert proc_rec.returncode == 0, proc_rec.stderr
    manifest_path = fx["out_dir"] / "manifest.json"
    staged_script = fx["out_dir"] / "c7_rollback.sh"
    assert manifest_path.is_file()
    assert staged_script.is_file()
    partial = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert partial["manifest_complete"] is False
    assert "unit_enablement" in partial
    assert "sqlite_stores" not in partial
    calls = [json.loads(line) for line in fx["systemctl_call_log"].read_text(encoding="utf-8").splitlines() if line.strip()]
    assert calls and all("is-enabled" in c for c in calls)
    assert not any(verb in c for c in calls for verb in ("stop", "start", "enable", "disable"))

    # 3. Rollback script refuses partial early manifest loudly without mutating anything.
    trace_path = tmp_path / "partial-trace.jsonl"
    proc_rb = subprocess.run(
        ["bash", str(staged_script), "--manifest", str(manifest_path), "--dry-run-trace", str(trace_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_rb.returncode != 0
    assert proc_rb.stdout.splitlines()[0] == EXPECTED_STATED_LOSS
    assert "not a complete runnable manifest" in proc_rb.stderr
    assert not trace_path.exists()

    # 4. Simulate C7 step 3 disabling EVERY unit in systemctl.
    disabled_all = {k: "disabled" for k in fx["enabled_map"]}
    _write_systemctl_map(fx["systemctl_map_file"], disabled_all)

    # 5. Attended rerun of --record-enablement with SAME activation_id preserves original step-3 values
    #    and does NOT re-query systemctl.
    poison_systemctl = tmp_path / "poison_systemctl.py"
    poison_systemctl.write_text(
        f"#!{sys.executable}\nimport sys; print('MUST NOT CALL SYSTEMCTL', file=sys.stderr); raise SystemExit(99)\n",
        encoding="utf-8",
    )
    poison_systemctl.chmod(0o755)
    proc_rec2 = _run_record_enablement(fx, rollback_script=ROLLBACK_SCRIPT, systemctl_bin=poison_systemctl)
    assert proc_rec2.returncode == 0, proc_rec2.stderr
    partial2 = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert partial2["unit_enablement"] == partial["unit_enablement"]

    # 6. Different activation_id against same out_dir refuses loudly.
    proc_wrong_id = _run_record_enablement(fx, activation_id="c7-other-999", rollback_script=ROLLBACK_SCRIPT)
    assert proc_wrong_id.returncode != 0
    assert "belongs to activation_id" in proc_wrong_id.stderr

    # 7. Step-4 finalization succeeds with POISONED systemctl (proving it never queries current enablement)
    #    and assigns original step-3 values into pre_c7_system_units / pre_c7_user_units.
    proc_fin = _run_manifest_writer(
        fx,
        rollback_script=ROLLBACK_SCRIPT,
        record_enablement_first=False,
        systemctl_bin=poison_systemctl,
    )
    assert proc_fin.returncode == 0, proc_fin.stderr
    final_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert final_data["manifest_complete"] is True
    assert final_data["unit_enablement"] == partial["unit_enablement"]
    sys_u = {r["unit"]: r for r in final_data["pre_c7_system_units"]}
    usr_u = {r["unit"]: r for r in final_data["pre_c7_user_units"]}
    assert sys_u["oc-desk-sweep.timer"]["enabled_state"] == "enabled"
    assert sys_u["oc-export.timer"]["enabled_state"] == "disabled"
    assert sys_u["oc-mail-claude.service"]["enabled_state"] == "static"
    assert usr_u["oc-strands.timer"]["enabled_state"] == "enabled"
    assert usr_u["oc-base-warm.timer"]["enabled_state"] == "disabled"

    # 8. Attended rerun of step-4 finalization (and --record-enablement) preserves originals and complete manifest.
    proc_fin2 = _run_manifest_writer(
        fx,
        rollback_script=ROLLBACK_SCRIPT,
        record_enablement_first=False,
        systemctl_bin=poison_systemctl,
    )
    assert proc_fin2.returncode == 0, proc_fin2.stderr
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["unit_enablement"] == partial["unit_enablement"]
    proc_rec_after = _run_record_enablement(fx, rollback_script=ROLLBACK_SCRIPT, systemctl_bin=poison_systemctl)
    assert proc_rec_after.returncode == 0, proc_rec_after.stderr
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["manifest_complete"] is True

    # 9. A genuinely new activation_id in a fresh out_dir captures its own fresh originals.
    new_out = tmp_path / "backups/c7-rollback-c7-new-002"
    proc_new = _run_record_enablement(
        fx, activation_id="c7-new-002", out_dir=new_out, rollback_script=ROLLBACK_SCRIPT
    )
    assert proc_new.returncode == 0, proc_new.stderr
    new_partial = json.loads((new_out / "manifest.json").read_text(encoding="utf-8"))
    new_sys = {r["unit"]: r for r in new_partial["unit_enablement"]["system"]}
    assert new_sys["oc-desk-sweep.timer"]["enabled_state"] == "disabled"


def test_c1_refuses_dirty_opencode_companion_tracked_and_untracked(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    pre = _run_record_enablement(fx)
    assert pre.returncode == 0, pre.stderr
    partial_sha = _sha256(fx["out_dir"] / "manifest.json")

    (fx["companion_repo"] / "README.md").write_text("dirty tracked edit\n", encoding="utf-8")
    proc = _run_manifest_writer(fx, record_enablement_first=False)
    assert proc.returncode != 0
    assert "uncommitted changes" in proc.stderr
    # Partial step-3 manifest must stay untouched on Phase-1 refusal.
    assert _sha256(fx["out_dir"] / "manifest.json") == partial_sha

    _git(fx["companion_repo"], "checkout", "--", "README.md")
    (fx["companion_repo"] / "stray_untracked.txt").write_text("untracked\n", encoding="utf-8")
    proc2 = _run_manifest_writer(fx, record_enablement_first=False)
    assert proc2.returncode != 0
    assert "uncommitted changes" in proc2.stderr
    assert _sha256(fx["out_dir"] / "manifest.json") == partial_sha


def test_c1_refuses_companion_main_ahead_of_origin_main(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    pre = _run_record_enablement(fx)
    assert pre.returncode == 0, pre.stderr
    partial_sha = _sha256(fx["out_dir"] / "manifest.json")

    (fx["companion_repo"] / "README.md").write_text("unpushed commit\n", encoding="utf-8")
    _git(fx["companion_repo"], "add", "README.md")
    _git(fx["companion_repo"], "commit", "-m", "local unpushed")
    proc = _run_manifest_writer(fx, record_enablement_first=False)
    assert proc.returncode != 0
    assert "refs/remotes/origin/main" in proc.stderr
    assert _sha256(fx["out_dir"] / "manifest.json") == partial_sha


def test_c1_refuses_quick_worker_tracked_dirty_and_unpushed_master(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    pre = _run_record_enablement(fx)
    assert pre.returncode == 0, pre.stderr

    (fx["quick_worker_repo"] / "AGENTS.md").write_text("dirty tracked edit\n", encoding="utf-8")
    proc = _run_manifest_writer(fx, record_enablement_first=False)
    assert proc.returncode != 0
    assert "quick-worker" in proc.stderr and "uncommitted changes" in proc.stderr

    _git(fx["quick_worker_repo"], "add", "AGENTS.md")
    _git(fx["quick_worker_repo"], "commit", "-m", "unpushed qw")
    proc2 = _run_manifest_writer(fx, record_enablement_first=False)
    assert proc2.returncode != 0
    assert "refs/remotes/origin/master" in proc2.stderr


def test_c1_refuses_corrupt_or_empty_sqlite_backups_and_archives(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    fx["engine_backup"].write_bytes(b"not a sqlite file at all")
    proc = _run_manifest_writer(fx)
    assert proc.returncode != 0
    assert "engine.sqlite3" in proc.stderr

    fx2 = _build_c1_fixture(tmp_path / "case2")
    fx2["host_backup"].write_bytes(b"")
    proc2 = _run_manifest_writer(fx2)
    assert proc2.returncode != 0
    assert "host.sqlite3" in proc2.stderr

    fx3 = _build_c1_fixture(tmp_path / "case3")
    fx3["v2_archive"].write_bytes(b"not-gzip-bytes")
    proc3 = _run_manifest_writer(fx3)
    assert proc3.returncode != 0
    assert "v2.sqlite3" in proc3.stderr

    fx4 = _build_c1_fixture(tmp_path / "case4")
    fx4["usage_backup"].write_bytes(b"corrupt-usage-sqlite")
    proc4 = _run_manifest_writer(fx4)
    assert proc4.returncode != 0
    assert "usage.sqlite" in proc4.stderr


def test_c1_tripwire_refuses_malformed_execstart_without_readlink_fallback(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    os.symlink(
        f"commits/{fx['tripwire_commit']}/oc_tripwire.py",
        fx["tripwire_dir"] / "oc_tripwire.py",
    )
    (fx["sys_dir"] / "oc-tripwire.service").write_text(
        "[Unit]\nDescription=bad\n[Service]\nExecStart=/usr/bin/python3 -I /usr/local/lib/oc-tripwire/oc_tripwire.py watch\n",
        encoding="utf-8",
    )
    proc = _run_manifest_writer(fx)
    assert proc.returncode != 0
    assert "ExecStart=" in proc.stderr


def test_c1_refuses_malformed_memory_cap_symlink_and_missing_sudoers(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    (fx["memory_cap_dir"] / "memory_cap_exec.py").unlink()
    os.symlink("commits/not-a-sha/memory_cap_exec.py", fx["memory_cap_dir"] / "memory_cap_exec.py")
    proc = _run_manifest_writer(fx)
    assert proc.returncode != 0
    assert "oc-memory-cap" in proc.stderr

    fx2 = _build_c1_fixture(tmp_path / "no-sudoers")
    fx2["sudoers_file"].unlink()
    proc2 = _run_manifest_writer(fx2)
    assert proc2.returncode != 0
    assert "sudoers" in proc2.stderr


# ---------------------------------------------------------------------------
# C2 helpers and tests (scripts/c7_rollback.sh)
# ---------------------------------------------------------------------------

def _expected_powershell_sudoers_cmd(sudoers_backup: Path) -> str:
    src_q = shlex.quote(str(sudoers_backup.resolve()))
    dst_q = shlex.quote("/etc/sudoers.d/92-oc-mail-workers")
    inner = f"visudo -cf {src_q} && install -o root -g root -m 0440 {src_q} {dst_q}"
    ps_inner = inner.replace("`", "``").replace('"', '`"').replace("$", "`$")
    return f'wsl.exe -d Ubuntu -u root -- bash -c "{ps_inner}"'


def _proc_start_ticks(pid: int) -> int:
    text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    end = text.rfind(")")
    return int(text[end + 2 :].split()[19])


def _kernel_boot_id() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()


def _start_mock_host_ipc_server(sock_path: Path, health_payload: dict) -> tuple[socket.socket, list[dict], threading.Thread]:
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    if sock_path.exists():
        sock_path.unlink()
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(4)
    seen: list[dict] = []

    def _serve() -> None:
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        with conn:
            hdr = bytearray()
            while len(hdr) < 8:
                chunk = conn.recv(8 - len(hdr))
                if not chunk:
                    return
                hdr.extend(chunk)
            length = struct.unpack("!Q", bytes(hdr))[0]
            body = bytearray()
            while len(body) < length:
                chunk = conn.recv(length - len(body))
                if not chunk:
                    return
                body.extend(chunk)
            seen.append(json.loads(body.decode("utf-8")))
            reply = json.dumps({"ok": True, "result": health_payload}, separators=(",", ":")).encode("utf-8")
            conn.sendall(struct.pack("!Q", len(reply)) + reply)

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    return srv, seen, thread


def _install_recording_pre_c7_repo_scripts(
    fx: dict,
    log_path: Path,
    mgr_pid: int,
    *,
    exec_id: str = "cc-11111111-2222-3333-4444-555555555555",
    tripwire_windows_script: str = r"C:\ProgramData\oc-tripwire\oc_tripwire_watch.ps1",
    corrupt_memory_cap_alias: bool = False,
) -> str:
    """Commit recording stub pre-C7 scripts into the temp companion repo and push origin/main.

    Each stub performs realistic temp-dir owner effects (sentinel trip_script rebind preserving custom
    folders, Linux root closure/aliases at restored commit, fake Task Scheduler oc-tripwire-e entry,
    and OpenCode managed-file generation preserving foreign agents/plugins) with zero live touches.
    """
    companion_repo: Path = fx["companion_repo"]
    runtime_root: Path = fx["runtime_root"]

    def _write_script(rel: str, body: str) -> None:
        dest = companion_repo / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(body, encoding="utf-8")
        dest.chmod(0o755)

    recorder_py = (
        f"import json, sys; open({str(log_path)!r}, 'a', encoding='utf-8').write("
        "json.dumps({'script': sys.argv[1], 'args': sys.argv[2:], 'stdin': sys.stdin.read()}) + '\\n')"
    )

    _write_script(
        "scripts/source_entry.sh",
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        f'{sys.executable} -c {recorder_py!r} "source_entry.sh" "$@" </dev/null\n'
        'commit="$(git -C "$(cd -- "$(dirname -- "$0")/.." && pwd)" rev-parse --verify refs/remotes/origin/main^{commit})"\n'
        f'snap="{runtime_root}/opencode-companion/$commit"\n'
        'mkdir -p "$snap"\n'
        f'{sys.executable} -c \'import json, sys; open(sys.argv[1], "w").write(json.dumps({{"schema":1,"repository":"opencode-companion","commit":sys.argv[2],"mode":"published"}}))\' "$snap/.published-source.json" "$commit"\n'
        'if [ "${@: -1}" = "--read-mode" ]; then echo published; exit 0; fi\n'
        'if [ "${1:-}" = "scripts/restart_oc_server.sh" ]; then\n'
        '  exec bash "$(cd -- "$(dirname -- "$0")/.." && pwd)/scripts/restart_oc_server.sh"\n'
        'fi\n'
        'exit 0\n',
    )

    # Recording pre-C7 oc.sh performing copy-root tripwire/memory_cap/engine install effects
    _write_script(
        "scripts/_stub_oc.py",
        "import json, os, pathlib, re, subprocess, sys\n"
        "args = sys.argv[1:]\n"
        f"log_path = pathlib.Path({str(log_path)!r})\n"
        "with log_path.open('a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'script': 'oc.sh', 'args': args, 'stdin': ''}) + '\\n')\n"
        "repo = pathlib.Path(__file__).resolve().parent.parent\n"
        "commit = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()\n"
        f"tripwire_dir = pathlib.Path({str(fx['tripwire_dir'])!r})\n"
        f"memory_cap_dir = pathlib.Path({str(fx['memory_cap_dir'])!r})\n"
        f"sys_dir = pathlib.Path({str(fx['sys_dir'])!r})\n"
        f"sentinel_cfg = pathlib.Path({str(fx['sentinel_config'])!r})\n"
        f"tasks_file = pathlib.Path({str(fx['windows_tasks_file'])!r})\n"
        f"sctl_map = pathlib.Path({str(fx['systemctl_map_file'])!r})\n"
        f"tw_win_script = {tripwire_windows_script!r}\n"
        f"corrupt_alias = {corrupt_memory_cap_alias!r}\n"
        "def _set_sctl(key, val):\n"
        "    if sctl_map.is_file():\n"
        "        m = json.loads(sctl_map.read_text(encoding='utf-8'))\n"
        "        m[key] = val\n"
        "        sctl_map.write_text(json.dumps(m, indent=2) + '\\n', encoding='utf-8')\n"
        "if args == ['tripwire', 'install']:\n"
        "    script_dst = tripwire_dir / 'commits' / commit / 'oc_tripwire.py'\n"
        "    script_dst.parent.mkdir(parents=True, exist_ok=True)\n"
        "    script_dst.write_text(f'# installed pre-c7 tripwire {commit}\\n', encoding='utf-8')\n"
        "    if sentinel_cfg.is_file():\n"
        "        txt = sentinel_cfg.read_text(encoding='utf-8')\n"
        "        line = f'trip_script = \"{script_dst}\"'\n"
        "        new_txt, n = re.subn(r'(?m)^trip_script\\s*=\\s*\"[^\"]*\"\\s*$', line, txt, count=1)\n"
        "        if n == 0:\n"
        "            new_txt = line + '\\n' + txt\n"
        "        sentinel_cfg.write_text(new_txt, encoding='utf-8')\n"
        "    (sys_dir / 'oc-tripwire.service').write_text(\n"
        "        f'[Unit]\\nDescription=tripwire\\n[Service]\\nExecStart=/usr/bin/python3 -I {script_dst} --config {sentinel_cfg} watch\\n',\n"
        "        encoding='utf-8',\n"
        "    )\n"
        "    tasks = json.loads(tasks_file.read_text(encoding='utf-8')) if tasks_file.is_file() else {}\n"
        "    tasks['oc-tripwire-e'] = {\n"
        "        'task_name': 'oc-tripwire-e',\n"
        "        'state': 'Ready',\n"
        "        'execute': r'C:\\Windows\\System32\\conhost.exe',\n"
        "        'arguments': (\n"
        "            '--headless \"C:\\\\Windows\\\\System32\\\\WindowsPowerShell\\\\v1.0\\\\powershell.exe\" '\n"
        "            f'-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"{tw_win_script}\" -Run'\n"
        "        ),\n"
        "        'hidden': True,\n"
        "        'start_when_available': True,\n"
        "        'disallow_start_if_on_batteries': False,\n"
        "        'stop_if_going_on_batteries': False,\n"
        "        'execution_time_limit': 'PT0S',\n"
        "        'multiple_instances': 'IgnoreNew',\n"
        "    }\n"
        "    tasks_file.write_text(json.dumps(tasks, indent=2) + '\\n', encoding='utf-8')\n"
        "    _set_sctl('system:oc-tripwire.service', 'enabled')\n"
        "elif args == ['memory_cap', '--install']:\n"
        "    shim_dst = memory_cap_dir / 'commits' / commit / 'memory_cap_exec.py'\n"
        "    shim_dst.parent.mkdir(parents=True, exist_ok=True)\n"
        "    shim_dst.write_text(f'# installed pre-c7 memory_cap {commit}\\n', encoding='utf-8')\n"
        "    cap_cfg = json.loads((repo / 'config/command_memory_cap.json').read_text(encoding='utf-8'))\n"
        "    target = f'commits/{commit}/memory_cap_exec.py'\n"
        "    for name in (*cap_cfg['native_names'], 'memory_cap_exec.py'):\n"
        "        link = memory_cap_dir / name\n"
        "        if os.path.lexists(link):\n"
        "            link.unlink()\n"
        "        link_target = 'commits/deadbeef/memory_cap_exec.py' if (corrupt_alias and name == 'bash') else target\n"
        "        os.symlink(link_target, link)\n"
        "    _set_sctl('system:oc-memory-cap-watch.service', 'enabled')\n"
        "elif args == ['engine', 'install']:\n"
        "    _set_sctl('system:oc-engine.service', 'enabled')\n",
    )
    _write_script(
        "scripts/oc.sh",
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'HERE="$(cd -- "$(dirname -- "$0")" && pwd)"\n'
        f'exec {sys.executable} "$HERE/_stub_oc.py" "$@"\n',
    )

    # Recording pre-C7 restart_oc_server.sh simulating install_files + ensure_service_settings (G6)
    _write_script(
        "scripts/_stub_restart_oc.py",
        "import json, pathlib, subprocess, sys\n"
        f"log_path = pathlib.Path({str(log_path)!r})\n"
        "with log_path.open('a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'script': 'restart_oc_server.sh', 'args': sys.argv[1:], 'stdin': ''}) + '\\n')\n"
        "repo = pathlib.Path(__file__).resolve().parent.parent\n"
        "commit = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()\n"
        f"cfg_home = pathlib.Path({str(fx['home_dir'])!r}) / '.config/opencode'\n"
        "cfg_home.mkdir(parents=True, exist_ok=True)\n"
        "dest = cfg_home / 'opencode.json'\n"
        "rendered = json.dumps({'model': 'pre-c7-reinstalled', 'commit': commit}).encode('utf-8') + b'\\n'\n"
        "if not dest.is_file() or dest.read_bytes() != rendered:\n"
        "    if dest.is_file():\n"
        "        (cfg_home / 'opencode.json.bak-prev-sync').write_bytes(dest.read_bytes())\n"
        "    dest.write_bytes(rendered)\n"
        "stale = cfg_home / 'AGENTS.md'\n"
        "if stale.is_file():\n"
        "    stale.unlink()\n"
        "legacy_plugin = cfg_home / 'plugins/legacy-companion-plugin.ts'\n"
        "if legacy_plugin.is_file():\n"
        "    legacy_plugin.unlink()\n"
        "agents_dir = cfg_home / 'agents'\n"
        "agents_dir.mkdir(parents=True, exist_ok=True)\n"
        "(agents_dir / 'oc-managed.md').write_text(f'reinstalled-agent-{commit}\\n', encoding='utf-8')\n",
    )
    _write_script(
        "scripts/restart_oc_server.sh",
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'HERE="$(cd -- "$(dirname -- "$0")" && pwd)"\n'
        f'exec {sys.executable} "$HERE/_stub_restart_oc.py" "$@"\n',
    )

    _write_script(
        "scripts/_stub_claude_host.py",
        "import json, os, sys\n"
        "cmd, sub, commit = sys.argv[1], sys.argv[2], sys.argv[3]\n"
        "stdin_data = sys.stdin.read() if cmd == 'call' else ''\n"
        f"with open({str(log_path)!r}, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'script': 'claude_host.sh', 'args': [a for a in (cmd, sub) if a], 'stdin': stdin_data}) + '\\n')\n"
        "if cmd == 'start':\n"
        "    print(json.dumps({'status': 'start_requested', 'host_pid': os.getpid()}))\n"
        "elif cmd == 'call' and sub == 'state':\n"
        "    req = json.loads(stdin_data)\n"
        f"    print(json.dumps({{'execution_id': req['execution_id'], 'role': 'Manager', 'pid': {mgr_pid}}}))\n"
        "elif cmd == 'call' and sub == 'health':\n"
        "    print(json.dumps({'host_pid': os.getpid(), 'source': {'commit': commit, 'mode': 'published'}}))\n",
    )
    _write_script(
        "scripts/claude_host.sh",
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'HERE="$(cd -- "$(dirname -- "$0")" && pwd)"\n'
        'COMMIT="$(git -C "$HERE/.." rev-parse HEAD)"\n'
        f'exec {sys.executable} "$HERE/_stub_claude_host.py" "$1" "${{2:-}}" "$COMMIT"\n',
    )
    _write_script(
        "scripts/claude_manager_headless.sh",
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        f'{sys.executable} -c {recorder_py!r} "claude_manager_headless.sh" "$@" </dev/null\n'
        f'printf \'{{"status":"launch_requested","record":{{"execution_id":"{exec_id}","role":"Manager"}}}}\\n\'\n',
    )
    for rel in (
        "proxy/oc_payload_proxy.sh",
        "transcription-pane/start.sh",
        "manager-v2/start.sh",
    ):
        _write_script(
            rel,
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            f'{sys.executable} -c {recorder_py!r} {rel!r} "$@" </dev/null\n',
        )

    _git(companion_repo, "add", ".")
    _git(companion_repo, "commit", "-m", "add pre-C7 recording stub launchers")
    _git(companion_repo, "push", "origin", "main")
    return _git(companion_repo, "rev-parse", "HEAD")


def _make_path_stubs(
    stub_dir: Path,
    log_path: Path,
    *,
    pane_commit: str,
    systemctl_map_file: Path,
    windows_tasks_file: Path,
    watchdog_time_limit: str = "PT5M",
    opencode_secret: str = "OPENCODE-SECRET-TOKEN-NEVER-LOG",
    fail_sudo_mode: str | None = None,
) -> tuple[dict[str, str], Path]:
    """Create isolated PATH stubs for sudo, stateful systemctl, opencode, curl, and powershell.exe."""
    stub_dir.mkdir(parents=True, exist_ok=True)

    sudo_stub = stub_dir / "sudo"
    sudo_stub.write_text(
        f"#!{sys.executable}\n"
        "import json, os, shutil, subprocess, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        f"with open({str(log_path)!r}, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'script': 'sudo', 'args': args}) + '\\n')\n"
        "if args and args[0] == '-n':\n"
        "    args = args[1:]\n"
        f"fail_mode = {fail_sudo_mode!r}\n"
        "if fail_mode == 'all':\n"
        "    print('sudo: a password is required', file=sys.stderr)\n"
        "    raise SystemExit(1)\n"
        "if fail_mode == 'sudoers' and any('sudoers' in a or a == 'visudo' for a in args):\n"
        "    print('sudo: sorry, not allowed to write sudoers', file=sys.stderr)\n"
        "    raise SystemExit(1)\n"
        "cmd = args[0]\n"
        "if cmd == 'test':\n"
        "    flag, target = args[1], Path(args[2])\n"
        "    ok = target.is_dir() if flag == '-d' else os.access(target, os.W_OK)\n"
        "    raise SystemExit(0 if ok else 1)\n"
        "if cmd == 'visudo':\n"
        "    p = Path(args[2])\n"
        "    if not p.is_file() or 'SYNTAX_ERROR' in p.read_text(encoding='utf-8'):\n"
        "        print('visudo: syntax error', file=sys.stderr)\n"
        "        raise SystemExit(1)\n"
        "    print(f'{p}: parsed OK')\n"
        "    raise SystemExit(0)\n"
        "if cmd == 'install':\n"
        "    if '-d' in args:\n"
        "        Path(args[-1]).mkdir(parents=True, exist_ok=True)\n"
        "        raise SystemExit(0)\n"
        "    src, dst = Path(args[-2]), Path(args[-1])\n"
        "    dst.parent.mkdir(parents=True, exist_ok=True)\n"
        "    if dst.exists() or dst.is_symlink():\n"
        "        dst.unlink()\n"
        "    shutil.copyfile(src, dst)\n"
        "    if '-m' in args:\n"
        "        mode = int(args[args.index('-m') + 1], 8)\n"
        "        os.chmod(dst, mode)\n"
        "    raise SystemExit(0)\n"
        "if cmd == 'rm':\n"
        "    target = Path(args[-1])\n"
        "    if target.exists() or target.is_symlink():\n"
        "        target.unlink()\n"
        "    raise SystemExit(0)\n"
        "if cmd == 'cat':\n"
        "    sys.stdout.buffer.write(Path(args[1]).read_bytes())\n"
        "    raise SystemExit(0)\n"
        "if cmd == 'systemctl':\n"
        "    raise SystemExit(subprocess.call(['systemctl', *args[1:]]))\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )
    sudo_stub.chmod(0o755)

    systemctl_stub = stub_dir / "systemctl"
    systemctl_stub.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        f"with open({str(log_path)!r}, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'script': 'systemctl', 'args': args}) + '\\n')\n"
        f"map_file = pathlib.Path({str(systemctl_map_file)!r})\n"
        "data = json.loads(map_file.read_text(encoding='utf-8')) if map_file.is_file() else {}\n"
        "mgr = 'system'\n"
        "rest = list(args)\n"
        "if rest and rest[0] == '--user':\n"
        "    mgr = 'user'\n"
        "    rest = rest[1:]\n"
        "if rest and rest[0] == 'enable':\n"
        "    unit = rest[-1]\n"
        "    data[f'{mgr}:{unit}'] = 'enabled'\n"
        "    map_file.write_text(json.dumps(data, indent=2) + '\\n', encoding='utf-8')\n"
        "    raise SystemExit(0)\n"
        "if rest and rest[0] == 'disable':\n"
        "    unit = rest[-1]\n"
        "    data[f'{mgr}:{unit}'] = 'disabled'\n"
        "    map_file.write_text(json.dumps(data, indent=2) + '\\n', encoding='utf-8')\n"
        "    raise SystemExit(0)\n"
        "if len(rest) == 2 and rest[0] == 'is-enabled':\n"
        "    state = data.get(f'{mgr}:{rest[1]}', 'disabled')\n"
        "    print(state)\n"
        "    raise SystemExit(0 if state in ('enabled', 'static', 'indirect') else 1)\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )
    systemctl_stub.chmod(0o755)

    opencode_stub = stub_dir / "opencode"
    opencode_stub.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "args = sys.argv[1:]\n"
        f"with open({str(log_path)!r}, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'script': 'opencode', 'args': args}) + '\\n')\n"
        "if args == ['service', 'get']:\n"
        f"    print(json.dumps({{'hostname': '127.0.0.1', 'port': 4096, 'env': {{'OPENCODE_SERVER_PASSWORD': {opencode_secret!r}}}}}))\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )
    opencode_stub.chmod(0o755)

    curl_stub = stub_dir / "curl"
    curl_stub.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"with open({str(log_path)!r}, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'script': 'curl', 'args': sys.argv[1:]}) + '\\n')\n"
        f"print(json.dumps({{'quiet': True, 'companion_source': {{'commit': {pane_commit!r}}}}}))\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )
    curl_stub.chmod(0o755)

    ps_stub = stub_dir / "powershell.exe"
    ps_stub.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, re, sys\n"
        "args = sys.argv[1:]\n"
        f"with open({str(log_path)!r}, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'script': 'powershell.exe', 'args': args}) + '\\n')\n"
        f"tasks_file = pathlib.Path({str(windows_tasks_file)!r})\n"
        "tasks = json.loads(tasks_file.read_text(encoding='utf-8')) if tasks_file.is_file() else {}\n"
        "if '-File' in args and '-Install' in args:\n"
        "    script_path = args[args.index('-File') + 1]\n"
        "    tasks['wsl-backup-watchdog'] = {\n"
        "        'task_name': 'wsl-backup-watchdog',\n"
        "        'state': 'Ready',\n"
        "        'execute': r'C:\\Windows\\System32\\conhost.exe',\n"
        "        'arguments': (\n"
        "            '--headless \"C:\\\\Windows\\\\System32\\\\WindowsPowerShell\\\\v1.0\\\\powershell.exe\" '\n"
        "            f'-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"{script_path}\" -Run'\n"
        "        ),\n"
        "        'hidden': True,\n"
        "        'start_when_available': True,\n"
        "        'disallow_start_if_on_batteries': False,\n"
        "        'stop_if_going_on_batteries': False,\n"
        f"        'execution_time_limit': {watchdog_time_limit!r},\n"
        "        'multiple_instances': 'IgnoreNew',\n"
        "    }\n"
        "    tasks_file.write_text(json.dumps(tasks, indent=2) + '\\n', encoding='utf-8')\n"
        "    print('wsl-backup-watchdog : Ready')\n"
        "    raise SystemExit(0)\n"
        "if '-Command' in args:\n"
        "    cmd_text = args[args.index('-Command') + 1]\n"
        "    m = re.search(r\"Get-ScheduledTask -TaskName '([^']+)'\", cmd_text)\n"
        "    if not m:\n"
        "        print('unsupported powershell command', file=sys.stderr)\n"
        "        raise SystemExit(1)\n"
        "    tname = m.group(1)\n"
        "    if tname not in tasks:\n"
        "        print(f'task not registered: {tname}', file=sys.stderr)\n"
        "        raise SystemExit(1)\n"
        "    print(json.dumps(tasks[tname]))\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )
    ps_stub.chmod(0o755)

    env = dict(os.environ)
    env["PATH"] = f"{stub_dir}:{env.get('PATH', '')}"
    return env, ps_stub


def _apply_simulated_c7_mutations(fx: dict, *, all_new_units: bool = False) -> dict:
    """Apply simulated C7 mutations across temp copy repos, SQLite stores, vectors, sentinel config, units, and state dirs."""
    _git(fx["companion_repo"], "branch", "d2/part2", fx["companion_sha"])
    (fx["companion_repo"] / "README.md").write_text("post-C7 D2 companion\n", encoding="utf-8")
    _git(fx["companion_repo"], "add", "README.md")
    _git(fx["companion_repo"], "commit", "-m", "simulated C7 step 6 merge into main")
    _git(fx["companion_repo"], "push", "origin", "main")
    post_comp_sha = _git(fx["companion_repo"], "rev-parse", "HEAD")

    (fx["quick_worker_repo"] / "AGENTS.md").write_text("post-C7 quick-worker AGENTS\n", encoding="utf-8")
    _git(fx["quick_worker_repo"], "add", "AGENTS.md")
    _git(fx["quick_worker_repo"], "commit", "-m", "simulated C7 step 6 quick-worker update")
    _git(fx["quick_worker_repo"], "push", "origin", "master")
    post_qw_sha = _git(fx["quick_worker_repo"], "rev-parse", "HEAD")

    # Mutate all live SQLite targets + plant post-C7 -wal and -shm sidecars
    state_root = fx["home_dir"] / ".local/state/opencode-companion"
    cache_root = fx["home_dir"] / ".cache/opencode-companion"
    for target, table in (
        (state_root / "engine/engine.sqlite3", "d2_new_table"),
        (state_root / "claude-headless/host.sqlite3", "restart_operations"),
        (state_root / "usage.sqlite", "d2_usage"),
        (cache_root / "memory/index.sqlite3", "d2_mem_index"),
        (state_root / "memory/claims.sqlite3", "d2_mem_claims"),
        (state_root / "history/archive.sqlite3", "d2_history"),
    ):
        _make_sqlite_db(target, table, [(99, "post-c7")])
        Path(str(target) + "-wal").write_bytes(b"post-c7-wal")
        Path(str(target) + "-shm").write_bytes(b"post-c7-shm")

    for removed in (
        state_root / "manager-v2/v2.sqlite3",
        state_root / "transcription-pane/chatgpt-switch.sqlite3",
    ):
        if removed.exists():
            removed.unlink()

    # Mutate memory vectors dir
    vec_target: Path = fx["vectors_target"]
    (vec_target / "pplx-ctx-2048-L1").mkdir(parents=True, exist_ok=True)
    (vec_target / "pplx-ctx-2048-L1/matrix.bin").write_bytes(b"post-c7-corrupted-vectors")
    (vec_target / "post-c7-extra.bin").write_bytes(b"post-c7-extra")

    # Mutate .oc_config.json, packages/, sudoers, sentinel config, OpenCode files, state dirs
    (fx["companion_repo"] / "scripts/.oc_config.json").write_text('{"claude_max_seats": 999}\n', encoding="utf-8")
    (fx["companion_repo"] / "packages/seatbases.json").write_text('{"base":"post-c7"}\n', encoding="utf-8")
    (fx["companion_repo"] / "packages/extra-d2.txt").write_text("d2 extra\n", encoding="utf-8")
    fx["sudoers_file"].unlink()
    fx["sentinel_config"].write_text('mode = "halt"\ntrip_script = "/post-c7/bad.py"\nfolders = []\n', encoding="utf-8")
    (fx["home_dir"] / ".config/opencode/opencode.json").write_text('{"model":"post-c7"}\n', encoding="utf-8")
    (fx["home_dir"] / ".config/opencode/AGENTS.md").write_text("stale global AGENTS\n", encoding="utf-8")
    (fx["home_dir"] / ".config/opencode/plugins/legacy-companion-plugin.ts").write_text("// legacy\n", encoding="utf-8")
    (fx["home_dir"] / "AGENTS.md").write_text("post-C7 home AGENTS\n", encoding="utf-8")
    (fx["home_dir"] / ".local/share/opencode-companion/quick-worker/AGENTS.md").write_text(
        "post-C7 managed AGENTS\n", encoding="utf-8"
    )
    (state_root / "allocator/marker.txt").write_text("post-c7-mutated\n", encoding="utf-8")
    (state_root / "allocator/d2-extra.txt").write_text("should-be-removed\n", encoding="utf-8")
    (state_root / "neon-close").mkdir(parents=True, exist_ok=True)
    (state_root / "neon-close/post-c7.txt").write_text("created-after-c7\n", encoding="utf-8")

    # Mutate pre-C7 units, delete retired pre-C7 units, add NEW D2 units + journald-oc-oom.conf
    (fx["sys_dir"] / "oc-engine.service").write_text("[Unit]\nDescription=post-c7 D2 engine\n", encoding="utf-8")
    (fx["sys_dir"] / "oc-mail-claude.service").unlink()
    (fx["sys_dir"] / "oc-desk-sweep.timer").unlink()
    (fx["user_dir"] / "oc-strands.timer").unlink()
    (fx["journald_dir"] / "journald-oc-oom.conf").write_text("[Journal]\nRateLimitBurst=0\n", encoding="utf-8")
    if all_new_units:
        _, _, new_d2_units = _load_manifest_unit_lists()
    else:
        new_d2_units = [
            "oc-manager-app.service",
            "oc-boom.timer",
            "oc-access-heal.timer",
            "oc-opencode-restart.timer",
            "oc-seat-cutoff.timer",
            "engine-room.slice",
            "usage-db-sample.timer",
        ]
    for new_unit in new_d2_units:
        (fx["sys_dir"] / new_unit).write_text(f"[Unit]\nDescription=D2 {new_unit}\n", encoding="utf-8")

    # Simulate post-C7 step 8 enabling timers that were disabled pre-C7 (and disabling retired ones)
    smap = json.loads(fx["systemctl_map_file"].read_text(encoding="utf-8"))
    smap["system:oc-export.timer"] = "enabled"
    smap["user:oc-base-warm.timer"] = "enabled"
    smap["system:oc-desk-sweep.timer"] = "disabled"
    smap["user:oc-strands.timer"] = "disabled"
    fx["systemctl_map_file"].write_text(json.dumps(smap, indent=2) + "\n", encoding="utf-8")

    # Simulate post-C7 Windows watchdog task with PT1H timeout
    fx["windows_tasks_file"].write_text(
        json.dumps(
            {
                "wsl-backup-watchdog": {
                    "task_name": "wsl-backup-watchdog",
                    "state": "Ready",
                    "execute": r"C:\Windows\System32\conhost.exe",
                    "arguments": "--headless -File post-c7 -Run",
                    "hidden": True,
                    "start_when_available": True,
                    "disallow_start_if_on_batteries": False,
                    "stop_if_going_on_batteries": False,
                    "execution_time_limit": "PT1H",
                    "multiple_instances": "IgnoreNew",
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    return {"post_comp_sha": post_comp_sha, "post_qw_sha": post_qw_sha}


def test_c2_upfront_sha256_mismatch_refuses_without_mutating_targets(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    proc_m = _run_manifest_writer(fx, rollback_script=ROLLBACK_SCRIPT)
    assert proc_m.returncode == 0, proc_m.stderr
    mut = _apply_simulated_c7_mutations(fx)

    manifest_path = fx["out_dir"] / "manifest.json"
    staged_script = fx["out_dir"] / "c7_rollback.sh"
    (fx["out_dir"] / "files/oc_config.json").write_text('{"tampered": true}\n', encoding="utf-8")

    trace_path = tmp_path / "trace.jsonl"
    proc = subprocess.run(
        ["bash", str(staged_script), "--manifest", str(manifest_path), "--dry-run-trace", str(trace_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert proc.stdout.splitlines()[0] == EXPECTED_STATED_LOSS
    assert "SHA-256 mismatch" in proc.stderr
    assert _git(fx["companion_repo"], "rev-parse", "HEAD") == mut["post_comp_sha"]
    assert _git(fx["quick_worker_repo"], "rev-parse", "HEAD") == mut["post_qw_sha"]
    assert (fx["sys_dir"] / "oc-manager-app.service").is_file()
    assert not fx["sudoers_file"].exists()


def test_c2_upfront_sudo_preflight_failure_prints_exact_powershell_command_without_mutating(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    proc_m = _run_manifest_writer(fx, rollback_script=ROLLBACK_SCRIPT)
    assert proc_m.returncode == 0, proc_m.stderr
    mut = _apply_simulated_c7_mutations(fx)

    log_path = tmp_path / "stub.jsonl"
    env, ps_stub = _make_path_stubs(
        tmp_path / "bin",
        log_path,
        pane_commit=fx["companion_sha"],
        systemctl_map_file=fx["systemctl_map_file"],
        windows_tasks_file=fx["windows_tasks_file"],
        fail_sudo_mode="sudoers",
    )
    staged_script = fx["out_dir"] / "c7_rollback.sh"
    manifest_path = fx["out_dir"] / "manifest.json"
    proc = subprocess.run(
        [
            "bash",
            str(staged_script),
            "--manifest",
            str(manifest_path),
            "--host-socket",
            str(tmp_path / "absent.sock"),
            "--powershell-bin",
            str(ps_stub),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode != 0
    assert proc.stdout.splitlines()[0] == EXPECTED_STATED_LOSS
    staged_sudoers = (fx["out_dir"] / "files/92-oc-mail-workers").resolve()
    assert staged_sudoers.is_file()
    assert _expected_powershell_sudoers_cmd(staged_sudoers) in proc.stderr
    assert str(staged_sudoers) in proc.stderr
    assert "scripts/sudoers/92-oc-mail-workers" not in proc.stderr
    assert _git(fx["companion_repo"], "rev-parse", "HEAD") == mut["post_comp_sha"]
    assert (fx["sys_dir"] / "oc-manager-app.service").is_file()
    assert not fx["sudoers_file"].exists()


@pytest.mark.parametrize("post_step8", [False, True])
def test_c2_post_step6_rollback_handles_d2_wrappers_and_stops_pre_c7_standalone_daemons(
    tmp_path: Path, post_step8: bool
):
    """WO-11: post-step-6 rollback succeeds both before step 8 (interlude) and after step 8 without invoking failing D2 stop wrappers."""
    fx = _build_c1_fixture(tmp_path)
    log_path = tmp_path / "post6.jsonl"
    mgr_proc = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
    pane_proc = None
    v2_proc = None
    unrelated_proc = None
    try:
        fx["companion_sha"] = _install_recording_pre_c7_repo_scripts(fx, log_path, mgr_proc.pid)
        proc_m = _run_manifest_writer(fx, rollback_script=ROLLBACK_SCRIPT)
        assert proc_m.returncode == 0, proc_m.stderr
        _apply_simulated_c7_mutations(fx)

        for rel in ("proxy/oc_payload_proxy.sh", "transcription-pane/start.sh"):
            p = fx["companion_repo"] / rel
            p.write_text(
                "#!/usr/bin/env bash\n"
                'if [ "${1:-}" = "stop" ]; then\n'
                '  echo "Failed to stop unit: Interactive authentication required." >&2\n'
                "  exit 1\n"
                "fi\n"
                "exit 0\n",
                encoding="utf-8",
            )
            p.chmod(0o755)
        (fx["companion_repo"] / "manager-v2/start.sh").unlink()
        _git(fx["companion_repo"], "add", "-A")
        _git(fx["companion_repo"], "commit", "-m", "simulated post-step-6 D2 systemd wrappers")
        _git(fx["companion_repo"], "push", "origin", "main")

        comp_state = fx["home_dir"] / ".local/state/opencode-companion"
        proxy_state = fx["home_dir"] / ".local/state/opencode-payload-proxy"
        comp_state.mkdir(parents=True, exist_ok=True)
        proxy_state.mkdir(parents=True, exist_ok=True)

        if post_step8:
            (fx["sys_dir"] / "oc-manager-app.service").write_text("[Unit]\nDescription=D2 app\n", encoding="utf-8")
            (fx["sys_dir"] / "oc-payload-proxy.service").write_text("[Unit]\nDescription=D2 proxy\n", encoding="utf-8")
        else:
            for unit_name in ("oc-manager-app.service", "oc-payload-proxy.service"):
                u = fx["sys_dir"] / unit_name
                if u.exists():
                    u.unlink()

            pane_proc = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
            (comp_state / "pane.registration.json").write_text(
                json.dumps(
                    {
                        "schema": "service-runtime/1",
                        "service": "manager-app",
                        "pid": pane_proc.pid,
                        "start_ticks": _proc_start_ticks(pane_proc.pid),
                        "boot_id": _kernel_boot_id(),
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            (comp_state / "transcription-pane.pid").write_text(f"{pane_proc.pid}\n", encoding="utf-8")

            fake_v2_script = tmp_path / "fake_tree/manager-v2/server.py"
            fake_v2_script.parent.mkdir(parents=True, exist_ok=True)
            fake_v2_script.write_text("import signal\nsignal.pause()\n", encoding="utf-8")
            v2_proc = subprocess.Popen([sys.executable, str(fake_v2_script)])
            (comp_state / "manager-v2.pid").write_text(f"{v2_proc.pid}\n", encoding="utf-8")

            unrelated_proc = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
            (proxy_state / "proxy.pid").write_text(f"{unrelated_proc.pid}\n", encoding="utf-8")

        env, ps_stub = _make_path_stubs(
            tmp_path / "bin",
            log_path,
            pane_commit=fx["companion_sha"],
            systemctl_map_file=fx["systemctl_map_file"],
            windows_tasks_file=fx["windows_tasks_file"],
        )
        proc = subprocess.run(
            [
                "bash",
                str(fx["out_dir"] / "c7_rollback.sh"),
                "--manifest",
                str(fx["out_dir"] / "manifest.json"),
                "--host-socket",
                str(tmp_path / "absent.sock"),
                "--powershell-bin",
                str(ps_stub),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert _git(fx["companion_repo"], "rev-parse", "HEAD") == fx["companion_sha"]
        assert _git(fx["companion_origin"], "rev-parse", "refs/heads/main") == fx["companion_sha"]

        if post_step8:
            assert not (fx["sys_dir"] / "oc-manager-app.service").exists()
            assert not (fx["sys_dir"] / "oc-payload-proxy.service").exists()
            events = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            disabled_units = [
                e["args"][2]
                for e in events
                if e["script"] == "systemctl" and e["args"][:2] == ["disable", "--now"]
            ]
            assert "oc-manager-app.service" in disabled_units
            assert "oc-payload-proxy.service" in disabled_units
        else:
            assert pane_proc is not None and pane_proc.wait(timeout=5) == -signal.SIGTERM
            assert v2_proc is not None and v2_proc.wait(timeout=5) == -signal.SIGTERM
            assert not (comp_state / "pane.registration.json").exists()
            assert not (comp_state / "transcription-pane.pid").exists()
            assert not (comp_state / "manager-v2.pid").exists()
            assert not (proxy_state / "proxy.pid").exists()
            assert unrelated_proc is not None and unrelated_proc.poll() is None
    finally:
        for p in (pane_proc, v2_proc, unrelated_proc, mgr_proc):
            if p is not None and p.poll() is None:
                p.terminate()
                p.wait(timeout=5)


@pytest.mark.parametrize("witness_key", ["pid_start", "start_ticks"])
def test_c2_real_pidfd_stop_accepts_d2_and_pre_c7_witness_shapes(tmp_path: Path, witness_key: str):
    fx = _build_c1_fixture(tmp_path)
    log_path = tmp_path / "live.jsonl"
    mgr_proc = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
    host_proc = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
    srv = None
    try:
        fx["companion_sha"] = _install_recording_pre_c7_repo_scripts(fx, log_path, mgr_proc.pid)
        proc_m = _run_manifest_writer(fx, rollback_script=ROLLBACK_SCRIPT)
        assert proc_m.returncode == 0, proc_m.stderr
        _apply_simulated_c7_mutations(fx)

        ticks = _proc_start_ticks(host_proc.pid)
        witness_val = ticks if witness_key == "pid_start" else str(ticks)
        health_payload = {
            "host_pid": host_proc.pid,
            "process_witness": {
                "pid": host_proc.pid,
                witness_key: witness_val,
                "boot_id": _kernel_boot_id(),
            },
        }
        sock_path = tmp_path / "host.sock"
        srv, seen, thread = _start_mock_host_ipc_server(sock_path, health_payload)
        env, ps_stub = _make_path_stubs(
            tmp_path / "bin",
            log_path,
            pane_commit=fx["companion_sha"],
            systemctl_map_file=fx["systemctl_map_file"],
            windows_tasks_file=fx["windows_tasks_file"],
        )

        proc = subprocess.run(
            [
                "bash",
                str(fx["out_dir"] / "c7_rollback.sh"),
                "--manifest",
                str(fx["out_dir"] / "manifest.json"),
                "--host-socket",
                str(sock_path),
                "--powershell-bin",
                str(ps_stub),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        thread.join(timeout=5)
        assert seen == [{"method": "health", "params": {}, "caller": "c7_rollback"}]
        rc = host_proc.wait(timeout=5)
        assert rc == -signal.SIGTERM
    finally:
        if srv is not None:
            srv.close()
        for p in (host_proc, mgr_proc):
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=5)


def test_c2_pidfd_stop_refuses_mismatched_ticks_without_signalling_process(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    log_path = tmp_path / "live.jsonl"
    victim = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
    srv = None
    try:
        fx["companion_sha"] = _install_recording_pre_c7_repo_scripts(fx, log_path, victim.pid)
        proc_m = _run_manifest_writer(fx, rollback_script=ROLLBACK_SCRIPT)
        assert proc_m.returncode == 0, proc_m.stderr
        _apply_simulated_c7_mutations(fx)

        real_ticks = _proc_start_ticks(victim.pid)
        health_payload = {
            "host_pid": victim.pid,
            "process_witness": {
                "pid": victim.pid,
                "pid_start": real_ticks + 999999,
                "boot_id": _kernel_boot_id(),
            },
        }
        sock_path = tmp_path / "host.sock"
        srv, _, thread = _start_mock_host_ipc_server(sock_path, health_payload)
        env, ps_stub = _make_path_stubs(
            tmp_path / "bin",
            log_path,
            pane_commit=fx["companion_sha"],
            systemctl_map_file=fx["systemctl_map_file"],
            windows_tasks_file=fx["windows_tasks_file"],
        )

        proc = subprocess.run(
            [
                "bash",
                str(fx["out_dir"] / "c7_rollback.sh"),
                "--manifest",
                str(fx["out_dir"] / "manifest.json"),
                "--host-socket",
                str(sock_path),
                "--powershell-bin",
                str(ps_stub),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        thread.join(timeout=5)
        assert proc.returncode != 0
        assert "witness mismatch" in proc.stderr
        assert victim.poll() is None
    finally:
        if srv is not None:
            srv.close()
        if victim.poll() is None:
            victim.terminate()
            victim.wait(timeout=5)


def test_c2_offline_mode_updates_local_refs_omits_refresh_and_uses_source_entry_restart(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    log_path = tmp_path / "offline.jsonl"
    mgr_proc = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
    try:
        fx["companion_sha"] = _install_recording_pre_c7_repo_scripts(fx, log_path, mgr_proc.pid)
        proc_m = _run_manifest_writer(fx, rollback_script=ROLLBACK_SCRIPT)
        assert proc_m.returncode == 0, proc_m.stderr
        mut = _apply_simulated_c7_mutations(fx)
        env, ps_stub = _make_path_stubs(
            tmp_path / "bin",
            log_path,
            pane_commit=fx["companion_sha"],
            systemctl_map_file=fx["systemctl_map_file"],
            windows_tasks_file=fx["windows_tasks_file"],
        )

        proc = subprocess.run(
            [
                "bash",
                str(fx["out_dir"] / "c7_rollback.sh"),
                "--manifest",
                str(fx["out_dir"] / "manifest.json"),
                "--offline",
                "--host-socket",
                str(tmp_path / "absent.sock"),
                "--powershell-bin",
                str(ps_stub),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert "--offline mode active" in proc.stderr
        assert _git(fx["companion_repo"], "rev-parse", "HEAD") == fx["companion_sha"]
        assert _git(fx["companion_repo"], "rev-parse", "refs/remotes/origin/main") == fx["companion_sha"]
        assert _git(fx["companion_origin"], "rev-parse", "refs/heads/main") == mut["post_comp_sha"]
        assert _git(fx["quick_worker_repo"], "rev-parse", "HEAD") == fx["quick_worker_sha"]
        assert _git(fx["quick_worker_repo"], "rev-parse", "refs/remotes/origin/master") == fx["quick_worker_sha"]
        assert _git(fx["quick_worker_origin"], "rev-parse", "refs/heads/master") == mut["post_qw_sha"]

        events = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        se_calls = [e["args"] for e in events if e["script"] == "source_entry.sh"]
        assert ["scripts/source_entry.sh", "--", "--read-mode"] in se_calls
        assert all("--refresh" not in args for args in se_calls)
        assert ["scripts/restart_oc_server.sh"] in se_calls
    finally:
        if mgr_proc.poll() is None:
            mgr_proc.terminate()
            mgr_proc.wait(timeout=5)


def test_c2_live_orchestration_order_launch_before_health_10c_notice_and_rerun(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    log_path = tmp_path / "orch.jsonl"
    mgr_proc = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
    try:
        fx["companion_sha"] = _install_recording_pre_c7_repo_scripts(fx, log_path, mgr_proc.pid)
        proc_m = _run_manifest_writer(fx, rollback_script=ROLLBACK_SCRIPT)
        assert proc_m.returncode == 0, proc_m.stderr
        _apply_simulated_c7_mutations(fx)

        fx["manifest_10c"].parent.mkdir(parents=True, exist_ok=True)
        fx["manifest_10c"].write_text('{"entries": []}\n', encoding="utf-8")

        env, ps_stub = _make_path_stubs(
            tmp_path / "bin",
            log_path,
            pane_commit=fx["companion_sha"],
            systemctl_map_file=fx["systemctl_map_file"],
            windows_tasks_file=fx["windows_tasks_file"],
        )
        cmd = [
            "bash",
            str(fx["out_dir"] / "c7_rollback.sh"),
            "--manifest",
            str(fx["out_dir"] / "manifest.json"),
            "--host-socket",
            str(tmp_path / "absent.sock"),
            "--powershell-bin",
            str(ps_stub),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.splitlines()[0] == EXPECTED_STATED_LOSS
        assert (
            f"Rolled back to pre-C7 commit {fx['companion_sha']}; "
            "fresh pre-C7 Manager execution_id=cc-11111111-2222-3333-4444-555555555555"
        ) in proc.stdout
        assert str(fx["manifest_10c"].resolve()) in proc.stdout

        events = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        keys = [(e["script"], tuple(e["args"])) for e in events]

        assert ("source_entry.sh", ("--refresh", "scripts/source_entry.sh", "--", "--read-mode")) in keys
        assert _git(fx["companion_origin"], "rev-parse", "refs/heads/main") == fx["companion_sha"]
        assert _git(fx["quick_worker_origin"], "rev-parse", "refs/heads/master") == fx["quick_worker_sha"]

        # Step (d) enabled ONLY enabled_state == "enabled", explicitly disabled "disabled" timers, skipped static
        sys_enabled = [
            e["args"][2]
            for e in events
            if e["script"] == "systemctl" and len(e["args"]) == 3 and e["args"][:2] == ["enable", "--now"]
        ]
        sys_disabled = [
            e["args"][2]
            for e in events
            if e["script"] == "systemctl" and len(e["args"]) == 3 and e["args"][:2] == ["disable", "--now"]
        ]
        assert "oc-desk-sweep.timer" in sys_enabled
        assert "oc-tripwire.service" in sys_enabled
        assert "oc-export.timer" in sys_disabled
        assert "oc-export.timer" not in sys_enabled
        assert "oc-mail-claude.service" not in sys_enabled
        assert "oc-engine.service" not in sys_enabled

        user_enabled = [
            e["args"][3]
            for e in events
            if e["script"] == "systemctl" and len(e["args"]) == 4 and e["args"][:3] == ["--user", "enable", "--now"]
        ]
        user_disabled = [
            e["args"][3]
            for e in events
            if e["script"] == "systemctl" and len(e["args"]) == 4 and e["args"][:3] == ["--user", "disable", "--now"]
        ]
        assert "oc-strands.timer" in user_enabled
        assert "oc-phone-links.service" in user_enabled
        assert "oc-base-warm.timer" in user_disabled
        assert "oc-base-warm.timer" not in user_enabled

        # Verify final native systemctl state agrees with step-3 originals
        final_smap = json.loads(fx["systemctl_map_file"].read_text(encoding="utf-8"))
        assert final_smap["system:oc-export.timer"] == "disabled"
        assert final_smap["user:oc-base-warm.timer"] == "disabled"
        assert final_smap["system:oc-desk-sweep.timer"] == "enabled"
        assert final_smap["user:oc-strands.timer"] == "enabled"
        assert final_smap["system:oc-mail-claude.service"] == "static"

        # Step (e) exact readback order: launch BEFORE state BEFORE health BEFORE pane-quiet
        idx_launch = keys.index(("claude_manager_headless.sh", ("launch", "--model", "claude-opus-5-5", "--effort", "high")))
        idx_state = keys.index(("claude_host.sh", ("call", "state")))
        idx_health = keys.index(("claude_host.sh", ("call", "health")))
        idx_curl = keys.index(("curl", ("-sf", "http://127.0.0.1:9911/api/pane-quiet")))
        assert idx_launch < idx_state < idx_health < idx_curl
        assert json.loads(events[idx_state]["stdin"]) == {"execution_id": "cc-11111111-2222-3333-4444-555555555555"}

        # Clean re-runnability when already on pre-C7 commit
        proc2 = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
        assert proc2.returncode == 0, proc2.stderr
    finally:
        if mgr_proc.poll() is None:
            mgr_proc.terminate()
            mgr_proc.wait(timeout=5)


def test_c2_g4_sentinel_config_watchdog_reinstall_and_native_readbacks(tmp_path: Path):
    """Packet-c7tail G4: sentinel preimage restored before tripwire install, watchdog reinstalled with explicit args, native Linux & Windows readbacks catch drift."""
    fx = _build_c1_fixture(tmp_path)
    log_path = tmp_path / "g4.jsonl"
    mgr_proc = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
    try:
        fx["companion_sha"] = _install_recording_pre_c7_repo_scripts(fx, log_path, mgr_proc.pid)
        proc_m = _run_manifest_writer(
            fx,
            rollback_script=ROLLBACK_SCRIPT,
            extra_args=["--windows-wsl-user", "daniel347x"],
        )
        assert proc_m.returncode == 0, proc_m.stderr
        _apply_simulated_c7_mutations(fx)

        env, ps_stub = _make_path_stubs(
            tmp_path / "bin",
            log_path,
            pane_commit=fx["companion_sha"],
            systemctl_map_file=fx["systemctl_map_file"],
            windows_tasks_file=fx["windows_tasks_file"],
        )
        proc = subprocess.run(
            [
                "bash",
                str(fx["out_dir"] / "c7_rollback.sh"),
                "--manifest",
                str(fx["out_dir"] / "manifest.json"),
                "--host-socket",
                str(tmp_path / "absent.sock"),
                "--powershell-bin",
                str(ps_stub),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr

        # Sentinel config preserved custom folders AND had trip_script rebound to restored commit (not historical a*40)
        parsed_sentinel = tomllib.loads(fx["sentinel_config"].read_text(encoding="utf-8"))
        assert parsed_sentinel["folders"] == ["/mnt/e/custom-sentinel-a", "/mnt/e/custom-sentinel-b"]
        assert parsed_sentinel["windows_folders"] == ["E:\\CustomSentinel"]
        assert parsed_sentinel["trip_script"] == str(
            fx["tripwire_dir"] / "commits" / fx["companion_sha"] / "oc_tripwire.py"
        )
        # Historical commit directories remain harmlessly untouched
        assert (fx["tripwire_dir"] / "commits" / fx["tripwire_commit"] / "oc_tripwire.py").is_file()
        assert (fx["memory_cap_dir"] / "commits" / fx["memory_cap_commit"] / "memory_cap_exec.py").is_file()

        # Restored memory_cap aliases point to restored commit
        expected_target = f"commits/{fx['companion_sha']}/memory_cap_exec.py"
        for name in ("bash", "zsh", "sh", "pwsh", "powershell", "cmd", "memory_cap_exec.py"):
            assert os.readlink(fx["memory_cap_dir"] / name) == expected_target

        # Watchdog -Install received explicit -Root, -Distro, -WslUser and native Task Scheduler readback ran
        events = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        ps_calls = [e["args"] for e in events if e["script"] == "powershell.exe"]
        install_calls = [a for a in ps_calls if "-Install" in a]
        assert len(install_calls) == 1
        assert "-Root" in install_calls[0] and r"E:\WSL-Backup" in install_calls[0]
        assert "-Distro" in install_calls[0] and "Ubuntu" in install_calls[0]
        assert "-WslUser" in install_calls[0] and "daniel347x" in install_calls[0]
        query_calls = [a[a.index("-Command") + 1] for a in ps_calls if "-Command" in a]
        assert any("wsl-backup-watchdog" in q for q in query_calls)
        assert any("oc-tripwire-e" in q for q in query_calls)

        # Negative test 1: stale PT1H watchdog task setting fails native Windows Task Scheduler readback loudly
        env_bad_ps, ps_bad = _make_path_stubs(
            tmp_path / "bin_bad_ps",
            tmp_path / "bad_ps.jsonl",
            pane_commit=fx["companion_sha"],
            systemctl_map_file=fx["systemctl_map_file"],
            windows_tasks_file=fx["windows_tasks_file"],
            watchdog_time_limit="PT1H",
        )
        proc_bad_ps = subprocess.run(
            [
                "bash",
                str(fx["out_dir"] / "c7_rollback.sh"),
                "--manifest",
                str(fx["out_dir"] / "manifest.json"),
                "--host-socket",
                str(tmp_path / "absent.sock"),
                "--powershell-bin",
                str(ps_bad),
            ],
            capture_output=True,
            text=True,
            env=env_bad_ps,
            check=False,
        )
        assert proc_bad_ps.returncode != 0
        assert "execution_time_limit mismatch" in proc_bad_ps.stderr

        # Negative test 2: mismatched Linux memory_cap alias fails closure readback loudly
        fx2 = _build_c1_fixture(tmp_path / "bad_alias")
        fx2["companion_sha"] = _install_recording_pre_c7_repo_scripts(
            fx2, tmp_path / "bad_alias.jsonl", mgr_proc.pid, corrupt_memory_cap_alias=True
        )
        assert _run_manifest_writer(fx2, rollback_script=ROLLBACK_SCRIPT).returncode == 0
        _apply_simulated_c7_mutations(fx2)
        env2, ps2 = _make_path_stubs(
            tmp_path / "bin_bad_alias",
            tmp_path / "bad_alias.jsonl",
            pane_commit=fx2["companion_sha"],
            systemctl_map_file=fx2["systemctl_map_file"],
            windows_tasks_file=fx2["windows_tasks_file"],
        )
        proc_bad_alias = subprocess.run(
            [
                "bash",
                str(fx2["out_dir"] / "c7_rollback.sh"),
                "--manifest",
                str(fx2["out_dir"] / "manifest.json"),
                "--host-socket",
                str(tmp_path / "absent.sock"),
                "--powershell-bin",
                str(ps2),
            ],
            capture_output=True,
            text=True,
            env=env2,
            check=False,
        )
        assert proc_bad_alias.returncode != 0
        assert "oc-memory-cap alias" in proc_bad_alias.stderr
    finally:
        if mgr_proc.poll() is None:
            mgr_proc.terminate()
            mgr_proc.wait(timeout=5)


def test_c2_g5_auxiliary_stores_vectors_and_recorded_absence_cleanup(tmp_path: Path):
    """Packet-c7tail G5: auxiliary stores & vectors restore byte-exact or remove C7-created instances when recorded absent; supports --memory-vectors-dir."""
    fx = _build_c1_fixture(tmp_path)
    log_path = tmp_path / "g5.jsonl"
    mgr_proc = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
    try:
        fx["companion_sha"] = _install_recording_pre_c7_repo_scripts(fx, log_path, mgr_proc.pid)
        # Record memory_claims and memory_vectors explicitly ABSENT before C7, while usage/memory_index/history are PRESENT
        proc_m = _run_manifest_writer(
            fx,
            rollback_script=ROLLBACK_SCRIPT,
            skip_flags={"--memory-claims-backup", "--memory-vectors-tarball"},
            extra_args=["--memory-claims-absent", "--memory-vectors-absent"],
        )
        assert proc_m.returncode == 0, proc_m.stderr
        data = json.loads((fx["out_dir"] / "manifest.json").read_text(encoding="utf-8"))
        assert data["sqlite_stores"]["memory_claims_sqlite"]["present"] is False
        assert data["sqlite_stores"]["memory_claims_sqlite"]["source_path"] is None
        assert data["memory_vectors"]["present"] is False
        assert data["memory_vectors"]["source_path"] is None

        _apply_simulated_c7_mutations(fx)
        state_root = fx["home_dir"] / ".local/state/opencode-companion"
        cache_root = fx["home_dir"] / ".cache/opencode-companion"
        assert (state_root / "memory/claims.sqlite3").is_file()
        assert (state_root / "memory/claims.sqlite3-wal").is_file()
        assert fx["vectors_target"].is_dir()

        env, ps_stub = _make_path_stubs(
            tmp_path / "bin",
            log_path,
            pane_commit=fx["companion_sha"],
            systemctl_map_file=fx["systemctl_map_file"],
            windows_tasks_file=fx["windows_tasks_file"],
        )
        proc = subprocess.run(
            [
                "bash",
                str(fx["out_dir"] / "c7_rollback.sh"),
                "--manifest",
                str(fx["out_dir"] / "manifest.json"),
                "--host-socket",
                str(tmp_path / "absent.sock"),
                "--powershell-bin",
                str(ps_stub),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr

        # Present auxiliary stores restored byte-identically with WAL/SHM stripped
        assert _sha256(state_root / "usage.sqlite") == _sha256(fx["usage_backup"])
        assert _sha256(cache_root / "memory/index.sqlite3") == _sha256(fx["memory_index_backup"])
        assert _sha256(state_root / "history/archive.sqlite3") == _sha256(fx["history_archive_backup"])
        for p in (
            state_root / "usage.sqlite",
            cache_root / "memory/index.sqlite3",
            state_root / "history/archive.sqlite3",
        ):
            assert not Path(str(p) + "-wal").exists()
            assert not Path(str(p) + "-shm").exists()

        # Recorded-absent store and vector dir removed cleanly (along with sidecars)
        assert not (state_root / "memory/claims.sqlite3").exists()
        assert not (state_root / "memory/claims.sqlite3-wal").exists()
        assert not (state_root / "memory/claims.sqlite3-shm").exists()
        assert not fx["vectors_target"].exists()

        # Also test --memory-vectors-dir archiving directly into out_dir/state/memory-vectors.tar.gz
        fx_dir = _build_c1_fixture(tmp_path / "vecdir")
        proc_vd = _run_manifest_writer(
            fx_dir,
            rollback_script=ROLLBACK_SCRIPT,
            skip_flags={"--memory-vectors-tarball"},
            extra_args=["--memory-vectors-dir", str(fx_dir["vectors_src_dir"])],
        )
        assert proc_vd.returncode == 0, proc_vd.stderr
        vd_manifest = json.loads((fx_dir["out_dir"] / "manifest.json").read_text(encoding="utf-8"))
        assert vd_manifest["memory_vectors"]["present"] is True
        staged_vec_tgz = Path(vd_manifest["memory_vectors"]["source_path"])
        assert staged_vec_tgz == (fx_dir["out_dir"] / "state/memory-vectors.tar.gz").resolve()
        assert staged_vec_tgz.is_file()
        assert _sha256(staged_vec_tgz) == vd_manifest["memory_vectors"]["sha256"]

        # No raw Neon archive created anywhere under out_dir
        assert not any("antigravity-agy-" in p.name for p in fx["out_dir"].rglob("*"))
    finally:
        if mgr_proc.poll() is None:
            mgr_proc.terminate()
            mgr_proc.wait(timeout=5)


def test_c2_g6_opencode_generated_files_foreign_preservation_and_no_secret_leak(tmp_path: Path):
    """Packet-c7tail G6: restored OpenCode restart owns managed files/stale global AGENTS/diagnostic bak-prev-sync, preserves foreign agent & plugin, never leaks/archives credentials."""
    fx = _build_c1_fixture(tmp_path)
    log_path = tmp_path / "g6.jsonl"
    mgr_proc = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
    secret_env_token = "ULTRA-SECRET-OPENCODE-ENV-TOKEN-42"
    try:
        fx["companion_sha"] = _install_recording_pre_c7_repo_scripts(fx, log_path, mgr_proc.pid)
        proc_m = _run_manifest_writer(fx, rollback_script=ROLLBACK_SCRIPT)
        assert proc_m.returncode == 0, proc_m.stderr
        _apply_simulated_c7_mutations(fx)

        env, ps_stub = _make_path_stubs(
            tmp_path / "bin",
            log_path,
            pane_commit=fx["companion_sha"],
            systemctl_map_file=fx["systemctl_map_file"],
            windows_tasks_file=fx["windows_tasks_file"],
            opencode_secret=secret_env_token,
        )
        proc = subprocess.run(
            [
                "bash",
                str(fx["out_dir"] / "c7_rollback.sh"),
                "--manifest",
                str(fx["out_dir"] / "manifest.json"),
                "--host-socket",
                str(tmp_path / "absent.sock"),
                "--powershell-bin",
                str(ps_stub),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr

        cfg_home = fx["home_dir"] / ".config/opencode"
        assert (cfg_home / "opencode.json.bak-prev-sync").is_file()
        assert not (cfg_home / "AGENTS.md").exists()
        assert not (cfg_home / "plugins/legacy-companion-plugin.ts").exists()
        assert (cfg_home / "agents/oc-managed.md").read_text(encoding="utf-8") == f"reinstalled-agent-{fx['companion_sha']}\n"
        assert (cfg_home / "agents/foreign-custom.md").read_text(encoding="utf-8") == "foreign custom agent\n"
        assert (cfg_home / "plugins/foreign-plugin.ts").read_text(encoding="utf-8") == "// foreign plugin\n"

        # Native OpenCode binding readback ran and logged ONLY hostname/port — ZERO secrets!
        assert "hostname=127.0.0.1 port=4096" in proc.stdout
        assert secret_env_token not in proc.stdout
        assert secret_env_token not in proc.stderr
        assert "SERVICE-JSON-SECRET" not in proc.stdout
        assert "SERVICE-JSON-SECRET" not in proc.stderr
        assert not any(p.name == "service.json" for p in fx["out_dir"].rglob("*"))
    finally:
        if mgr_proc.poll() is None:
            mgr_proc.terminate()
            mgr_proc.wait(timeout=5)


def test_c2_dry_run_trace_mode_records_ordered_steps(tmp_path: Path):
    """--dry-run-trace performs copy-root restores while tracing steps (a)-(e) in exact order without invoking real root/Windows commands."""
    fx = _build_c1_fixture(tmp_path)
    assert _run_manifest_writer(fx, rollback_script=ROLLBACK_SCRIPT).returncode == 0
    _apply_simulated_c7_mutations(fx)

    trace_path = tmp_path / "trace.jsonl"
    proc = subprocess.run(
        [
            "bash",
            str(fx["out_dir"] / "c7_rollback.sh"),
            "--manifest",
            str(fx["out_dir"] / "manifest.json"),
            "--dry-run-trace",
            str(trace_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines()[0] == EXPECTED_STATED_LOSS
    trace = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    steps_seen = [row["step"] for row in trace]
    assert steps_seen == sorted(steps_seen)
    assert set(steps_seen) == {"a", "b", "c", "d", "e"}
    d_cmds = [row["cmd"] for row in trace if row["step"] == "d"]
    assert any("-Install" in c and any("wsl_backup_watchdog.ps1" in a for a in c) for c in d_cmds)
    assert any("is-enabled" in c for c in d_cmds)
    assert any(c == ["opencode", "service", "get"] for c in d_cmds)


def test_c3_g9_recovery_doors_guide_and_interval_contracts(tmp_path: Path):
    """Packet-c7tail G9: guide documents explicit-abort stage-specific doors and manifest timing; both interval command blocks pass on fake owners."""
    guide_text = RECOVERY_GUIDE.read_text(encoding="utf-8")

    # Structural & policy assertions on docs/c7-recovery-doors.md
    assert "explicitly ABORTS this C7 attempt" in guide_text
    assert "recorded activation step" in guide_text
    assert "--record-enablement" in guide_text
    assert "--usage-backup" in guide_text
    assert "--memory-vectors-target" in guide_text
    assert "--sentinel-config" in guide_text
    assert "new `<activation_id>`" in guide_text

    # Extract fenced text blocks by section
    door_1a_section = guide_text.split("## Door 1A", 1)[1].split("## Door 1B", 1)[0]
    door_1b_section = guide_text.split("## Door 1B", 1)[1].split("## Post-Step-8 Reference", 1)[0]

    # Door 1A (steps 3-5 before step 6): ordinary pre-C7 launch & readbacks, ZERO post-C7 flags/Room commands
    door_1a_block = re.search(r"```text\n(.*?)```", door_1a_section, re.DOTALL)
    assert door_1a_block is not None
    block_1a = door_1a_block.group(1)
    assert "claude_host.sh start" in block_1a
    assert "claude_manager_headless.sh launch --model claude-opus-5-5 --effort high" in block_1a
    assert "claude_host.sh call health" in block_1a
    assert "claude_host.sh call state" in block_1a
    assert "--number <N>" not in block_1a
    assert "oc.sh room" not in block_1a
    assert "anthropic/claude-opus-5-5" not in block_1a

    # Door 1B / Door 2 (steps 6-8 and rollback): exact stated-loss line precedes rollback command
    door_1b_block = re.search(r"```text\n(.*?)```", door_1b_section, re.DOTALL)
    assert door_1b_block is not None
    block_1b = door_1b_block.group(1)
    idx_loss = block_1b.index(EXPECTED_STATED_LOSS)
    idx_cmd = block_1b.index("c7_rollback.sh --manifest")
    assert idx_loss < idx_cmd

    # Execute Interval A (before step 6, even BEFORE manifest finalization) on fake pre-C7 owners
    fx = _build_c1_fixture(tmp_path)
    log_path = tmp_path / "g9.jsonl"
    mgr_proc = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
    try:
        fx["companion_sha"] = _install_recording_pre_c7_repo_scripts(fx, log_path, mgr_proc.pid)
        assert not (fx["out_dir"] / "manifest.json").exists()

        repo = fx["companion_repo"]
        r_start = subprocess.run(["bash", str(repo / "scripts/claude_host.sh"), "start"], capture_output=True, text=True, check=True)
        assert json.loads(r_start.stdout)["status"] == "start_requested"

        r_launch = subprocess.run(
            ["bash", str(repo / "scripts/claude_manager_headless.sh"), "launch", "--model", "claude-opus-5-5", "--effort", "high"],
            capture_output=True,
            text=True,
            check=True,
        )
        launch_json = json.loads(r_launch.stdout)
        assert launch_json["status"] == "launch_requested"
        exec_id = launch_json["record"]["execution_id"]

        r_health = subprocess.run(
            ["bash", str(repo / "scripts/claude_host.sh"), "call", "health"],
            input="{}",
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(r_health.stdout)["host_pid"] > 0

        r_state = subprocess.run(
            ["bash", str(repo / "scripts/claude_host.sh"), "call", "state"],
            input=json.dumps({"execution_id": exec_id}),
            capture_output=True,
            text=True,
            check=True,
        )
        state_json = json.loads(r_state.stdout)
        assert state_json["role"] == "Manager" and state_json["pid"] == mgr_proc.pid

        # Execute Interval B (from step 6 onward) via staged c7_rollback.sh on fake owners
        assert _run_manifest_writer(fx, rollback_script=ROLLBACK_SCRIPT).returncode == 0
        _apply_simulated_c7_mutations(fx)
        env, ps_stub = _make_path_stubs(
            tmp_path / "bin",
            log_path,
            pane_commit=fx["companion_sha"],
            systemctl_map_file=fx["systemctl_map_file"],
            windows_tasks_file=fx["windows_tasks_file"],
        )
        r_rb = subprocess.run(
            [
                "bash",
                str(fx["out_dir"] / "c7_rollback.sh"),
                "--manifest",
                str(fx["out_dir"] / "manifest.json"),
                "--host-socket",
                str(tmp_path / "absent.sock"),
                "--powershell-bin",
                str(ps_stub),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert r_rb.returncode == 0, r_rb.stderr
        assert r_rb.stdout.splitlines()[0] == EXPECTED_STATED_LOSS
        assert f"fresh pre-C7 Manager execution_id={exec_id}" in r_rb.stdout
    finally:
        if mgr_proc.poll() is None:
            mgr_proc.terminate()
            mgr_proc.wait(timeout=5)


# ---------------------------------------------------------------------------
# C3 · ONE extended full end-to-end pre-C7 rehearsal on temporary copies (§17:221, §17:272, packet-c7tail)
# ---------------------------------------------------------------------------

def test_c7_rollback_full_dry_run_on_copies(tmp_path: Path):
    """Full §17:221 + packet-c7tail readiness rehearsal on temp copies covering every settled physical list row."""
    pre_sys_defs, pre_usr_defs, new_d2_defs = _load_manifest_unit_lists()
    fx = _build_c1_fixture(tmp_path, all_units=True)
    log_path = tmp_path / "rehearsal-events.jsonl"
    secret_env_token = "REHEARSAL-SECRET-NEVER-LEAK"
    mgr_proc = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
    try:
        fx["companion_sha"] = _install_recording_pre_c7_repo_scripts(fx, log_path, mgr_proc.pid)

        # Record pre-C7 digests across all stores, files, and generated unit lists
        raw_v2_sha = _sha256(tmp_path / "raw_v2.sqlite3")
        raw_switch_sha = _sha256(tmp_path / "raw_switch.sqlite3")
        pre_oc_cfg_sha = _sha256(fx["companion_repo"] / "scripts/.oc_config.json")
        pre_pkg_sha = _sha256(fx["companion_repo"] / "packages/seatbases.json")
        pre_sudoers_sha = _sha256(fx["sudoers_file"])
        pre_home_agents_sha = _sha256(fx["home_dir"] / "AGENTS.md")
        pre_qw_agents_sha = _sha256(fx["home_dir"] / ".local/share/opencode-companion/quick-worker/AGENTS.md")
        pre_sys_shas = {rel: _sha256(fx["sys_dir"] / rel) for rel, _ in pre_sys_defs}
        pre_usr_shas = {u: _sha256(fx["user_dir"] / u) for u in pre_usr_defs}

        # Step 3a: record original enablement BEFORE C7 step 3 disables anything (sibling scripts/c7_rollback.sh staged)
        proc_rec = subprocess.run(
            [
                "bash",
                str(MANIFEST_SCRIPT),
                "--record-enablement",
                "--activation-id",
                "c7-rehearsal-001",
                "--out-dir",
                str(fx["out_dir"]),
                "--runtime-root",
                str(fx["runtime_root"]),
                "--home-dir",
                str(fx["home_dir"]),
                "--systemd-system-dir",
                str(fx["sys_dir"]),
                "--journald-dir",
                str(fx["journald_dir"]),
                "--tripwire-dir",
                str(fx["tripwire_dir"]),
                "--memory-cap-dir",
                str(fx["memory_cap_dir"]),
                "--systemctl-bin",
                str(fx["systemctl_stub"]),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_rec.returncode == 0, proc_rec.stderr
        staged_script = fx["out_dir"] / "c7_rollback.sh"
        manifest_path = fx["out_dir"] / "manifest.json"
        assert staged_script.read_bytes() == ROLLBACK_SCRIPT.read_bytes()

        # Step 3b: simulate C7 step 3 disabling ALL units before step 4 runs
        _write_systemctl_map(fx["systemctl_map_file"], {k: "disabled" for k in fx["enabled_map"]})

        # Step 4: finalize the SAME manifest.json (omitting --rollback-script to test default sibling staging)
        env, ps_stub = _make_path_stubs(
            tmp_path / "bin",
            log_path,
            pane_commit=fx["companion_sha"],
            systemctl_map_file=fx["systemctl_map_file"],
            windows_tasks_file=fx["windows_tasks_file"],
            opencode_secret=secret_env_token,
        )
        proc_m = subprocess.run(
            [
                "bash",
                str(MANIFEST_SCRIPT),
                "--activation-id",
                "c7-rehearsal-001",
                "--engine-backup",
                str(fx["engine_backup"]),
                "--host-backup",
                str(fx["host_backup"]),
                "--v2-archive",
                str(fx["v2_archive"]),
                "--chatgpt-switch-archive",
                str(fx["chatgpt_archive"]),
                "--usage-backup",
                str(fx["usage_backup"]),
                "--memory-index-backup",
                str(fx["memory_index_backup"]),
                "--memory-claims-backup",
                str(fx["memory_claims_backup"]),
                "--history-archive-backup",
                str(fx["history_archive_backup"]),
                "--memory-vectors-target",
                str(fx["vectors_target"]),
                "--memory-vectors-tarball",
                str(fx["vectors_tarball"]),
                "--out-dir",
                str(fx["out_dir"]),
                "--companion-repo",
                str(fx["companion_repo"]),
                "--quick-worker-repo",
                str(fx["quick_worker_repo"]),
                "--nexus-repo",
                str(fx["nexus_repo"]),
                "--runtime-root",
                str(fx["runtime_root"]),
                "--home-dir",
                str(fx["home_dir"]),
                "--systemd-system-dir",
                str(fx["sys_dir"]),
                "--journald-dir",
                str(fx["journald_dir"]),
                "--sudoers-file",
                str(fx["sudoers_file"]),
                "--sentinel-config",
                str(fx["sentinel_config"]),
                "--tripwire-dir",
                str(fx["tripwire_dir"]),
                "--memory-cap-dir",
                str(fx["memory_cap_dir"]),
                "--manifest-10c",
                str(fx["manifest_10c"]),
                "--windows-backup-root",
                r"E:\WSL-Backup",
                "--windows-distro",
                "Ubuntu",
                "--powershell-bin",
                str(ps_stub),
                "--systemctl-bin",
                str(fx["systemctl_stub"]),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_m.returncode == 0, proc_m.stderr

        # Give d2/part2 its own distinct commit so we prove rollback leaves d2/part2 completely untouched
        _git(fx["companion_repo"], "checkout", "-b", "d2/part2")
        (fx["companion_repo"] / "d2_marker.txt").write_text("d2 branch stays intact\n", encoding="utf-8")
        _git(fx["companion_repo"], "add", "d2_marker.txt")
        _git(fx["companion_repo"], "commit", "-m", "d2/part2 tip")
        d2_part2_sha = _git(fx["companion_repo"], "rev-parse", "HEAD")
        _git(fx["companion_repo"], "checkout", "main")

        # Apply simulated C7 mutations across ALL physical items & ALL 43 NEW_D2_SYSTEM_UNITS
        (fx["companion_repo"] / "README.md").write_text("post-C7 D2 companion\n", encoding="utf-8")
        _git(fx["companion_repo"], "add", "README.md")
        _git(fx["companion_repo"], "commit", "-m", "simulated C7 step 6 merge")
        _git(fx["companion_repo"], "push", "origin", "main")

        (fx["quick_worker_repo"] / "AGENTS.md").write_text("post-C7 quick-worker\n", encoding="utf-8")
        _git(fx["quick_worker_repo"], "add", "AGENTS.md")
        _git(fx["quick_worker_repo"], "commit", "-m", "simulated C7 step 6 qw")
        _git(fx["quick_worker_repo"], "push", "origin", "master")

        state_root = fx["home_dir"] / ".local/state/opencode-companion"
        cache_root = fx["home_dir"] / ".cache/opencode-companion"
        for target, table in (
            (state_root / "engine/engine.sqlite3", "d2_engine"),
            (state_root / "claude-headless/host.sqlite3", "d2_host"),
            (state_root / "usage.sqlite", "d2_usage"),
            (cache_root / "memory/index.sqlite3", "d2_mem"),
            (state_root / "memory/claims.sqlite3", "d2_claims"),
            (state_root / "history/archive.sqlite3", "d2_hist"),
        ):
            _make_sqlite_db(target, table, [(99, "post-c7")])
            Path(str(target) + "-wal").write_bytes(b"post-c7-wal")
            Path(str(target) + "-shm").write_bytes(b"post-c7-shm")

        (fx["vectors_target"] / "pplx-ctx-2048-L1").mkdir(parents=True, exist_ok=True)
        (fx["vectors_target"] / "pplx-ctx-2048-L1/matrix.bin").write_bytes(b"post-c7-vec")
        (fx["vectors_target"] / "extra-post-c7.bin").write_bytes(b"post-c7-extra")

        (fx["companion_repo"] / "scripts/.oc_config.json").write_text('{"mutated": true}\n', encoding="utf-8")
        (fx["companion_repo"] / "packages/seatbases.json").write_text('{"base": "post-c7"}\n', encoding="utf-8")
        (fx["companion_repo"] / "packages/extra-d2.txt").write_text("extra\n", encoding="utf-8")
        fx["sudoers_file"].unlink()
        fx["sentinel_config"].write_text('mode = "halt"\ntrip_script = "/post-c7/bad.py"\nfolders = []\n', encoding="utf-8")
        (fx["home_dir"] / ".config/opencode/opencode.json").write_text('{"model": "post-c7"}\n', encoding="utf-8")
        (fx["home_dir"] / ".config/opencode/AGENTS.md").write_text("stale global AGENTS\n", encoding="utf-8")
        (fx["home_dir"] / ".config/opencode/plugins/legacy-companion-plugin.ts").write_text("// legacy\n", encoding="utf-8")
        (fx["home_dir"] / "AGENTS.md").write_text("post-c7\n", encoding="utf-8")
        (fx["home_dir"] / ".local/share/opencode-companion/quick-worker/AGENTS.md").write_text("post-c7\n", encoding="utf-8")
        (state_root / "allocator/marker.txt").write_text("post-c7\n", encoding="utf-8")
        (state_root / "allocator/d2-extra.txt").write_text("extra\n", encoding="utf-8")
        (state_root / "neon-close").mkdir(parents=True, exist_ok=True)
        (state_root / "neon-close/post-c7.txt").write_text("post-c7\n", encoding="utf-8")

        # Mutate/delete pre-C7 units, plant ALL 43 NEW_D2_SYSTEM_UNITS + journald-oc-oom.conf
        (fx["sys_dir"] / "oc-engine.service").write_text("[Unit]\nDescription=D2\n", encoding="utf-8")
        (fx["sys_dir"] / "oc-mail-claude.service").unlink()
        (fx["sys_dir"] / "oc-desk-sweep.timer").unlink()
        (fx["sys_dir"] / "engine-room-tools-.slice.d/50-session-memory.conf").write_text("mutated\n", encoding="utf-8")
        (fx["user_dir"] / "oc-strands.timer").unlink()
        (fx["journald_dir"] / "journald-oc-oom.conf").write_text("[Journal]\nRateLimitBurst=0\n", encoding="utf-8")
        for unit_name in new_d2_defs:
            (fx["sys_dir"] / unit_name).write_text(f"[Unit]\nDescription=D2 {unit_name}\n", encoding="utf-8")

        # Simulate C7 step 8 enabling timers that were disabled pre-C7 while keeping static units static
        post_c7_smap = dict(fx["enabled_map"])
        for k in list(post_c7_smap):
            if post_c7_smap[k] == "enabled":
                post_c7_smap[k] = "disabled"
        post_c7_smap[("system", "oc-export.timer")] = "enabled"
        post_c7_smap[("system", "oc-history-sweep-first-trim.timer")] = "enabled"
        post_c7_smap[("user", "oc-base-warm.timer")] = "enabled"
        post_c7_smap[("user", "usage-db-backup.timer")] = "enabled"
        _write_systemctl_map(fx["systemctl_map_file"], post_c7_smap)

        # Simulate post-C7 Windows watchdog task (PT1H)
        fx["windows_tasks_file"].write_text(
            json.dumps(
                {
                    "wsl-backup-watchdog": {
                        "task_name": "wsl-backup-watchdog",
                        "state": "Ready",
                        "execute": r"C:\Windows\System32\conhost.exe",
                        "arguments": "--headless -File post-c7 -Run",
                        "hidden": True,
                        "start_when_available": True,
                        "disallow_start_if_on_batteries": False,
                        "stop_if_going_on_batteries": False,
                        "execution_time_limit": "PT1H",
                        "multiple_instances": "IgnoreNew",
                    }
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        # Run staged c7_rollback.sh directly from out_dir against recording copy-root stubs
        proc_rb = subprocess.run(
            [
                "bash",
                str(staged_script),
                "--manifest",
                str(manifest_path),
                "--host-socket",
                str(tmp_path / "absent.sock"),
                "--powershell-bin",
                str(ps_stub),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc_rb.returncode == 0, proc_rb.stderr
        assert proc_rb.stdout.splitlines()[0] == EXPECTED_STATED_LOSS
        assert f"Rolled back to pre-C7 commit {fx['companion_sha']}; fresh pre-C7 Manager execution_id=" in proc_rb.stdout
        assert staged_script.is_file() and staged_script.read_bytes() == ROLLBACK_SCRIPT.read_bytes()

        # Verify byte-exact repo restoration + untouched d2/part2 and NEXUS
        assert _git(fx["companion_repo"], "rev-parse", "HEAD") == fx["companion_sha"]
        assert _git(fx["companion_repo"], "rev-parse", "refs/remotes/origin/main") == fx["companion_sha"]
        assert _git(fx["companion_origin"], "rev-parse", "refs/heads/main") == fx["companion_sha"]
        assert _git(fx["companion_repo"], "rev-parse", "refs/heads/d2/part2") == d2_part2_sha
        assert _git(fx["quick_worker_repo"], "rev-parse", "HEAD") == fx["quick_worker_sha"]
        assert _git(fx["quick_worker_origin"], "rev-parse", "refs/heads/master") == fx["quick_worker_sha"]
        assert _git(fx["nexus_repo"], "rev-parse", "HEAD") == fx["nexus_sha"]

        # Verify ALL 8 SQLite stores restored byte-identically, sidecars stripped, PRAGMA integrity_check == ok
        restored_stores = (
            (state_root / "engine/engine.sqlite3", _sha256(fx["engine_backup"])),
            (state_root / "claude-headless/host.sqlite3", _sha256(fx["host_backup"])),
            (state_root / "manager-v2/v2.sqlite3", raw_v2_sha),
            (state_root / "transcription-pane/chatgpt-switch.sqlite3", raw_switch_sha),
            (state_root / "usage.sqlite", _sha256(fx["usage_backup"])),
            (cache_root / "memory/index.sqlite3", _sha256(fx["memory_index_backup"])),
            (state_root / "memory/claims.sqlite3", _sha256(fx["memory_claims_backup"])),
            (state_root / "history/archive.sqlite3", _sha256(fx["history_archive_backup"])),
        )
        for db_path, expected_sha in restored_stores:
            assert _sha256(db_path) == expected_sha
            assert not Path(str(db_path) + "-wal").exists()
            assert not Path(str(db_path) + "-shm").exists()
            conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
            try:
                assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            finally:
                conn.close()

        # Verify memory vectors restored byte-identically and post-C7 extra removed
        assert (fx["vectors_target"] / "pplx-ctx-2048-L1/matrix.bin").read_bytes() == b"pre-c7-vector-matrix-bytes"
        assert not (fx["vectors_target"] / "extra-post-c7.bin").exists()

        # Verify config, packages, sudoers, sentinel config (custom folders kept + trip_script rebound), OpenCode files, state dirs
        assert _sha256(fx["companion_repo"] / "scripts/.oc_config.json") == pre_oc_cfg_sha
        assert _sha256(fx["companion_repo"] / "packages/seatbases.json") == pre_pkg_sha
        assert not (fx["companion_repo"] / "packages/extra-d2.txt").exists()
        assert _sha256(fx["sudoers_file"]) == pre_sudoers_sha
        parsed_sentinel = tomllib.loads(fx["sentinel_config"].read_text(encoding="utf-8"))
        assert parsed_sentinel["folders"] == ["/mnt/e/custom-sentinel-a", "/mnt/e/custom-sentinel-b"]
        assert parsed_sentinel["trip_script"] == str(
            fx["tripwire_dir"] / "commits" / fx["companion_sha"] / "oc_tripwire.py"
        )
        assert _sha256(fx["home_dir"] / "AGENTS.md") == pre_home_agents_sha
        assert _sha256(fx["home_dir"] / ".local/share/opencode-companion/quick-worker/AGENTS.md") == pre_qw_agents_sha
        cfg_home = fx["home_dir"] / ".config/opencode"
        assert (cfg_home / "opencode.json.bak-prev-sync").is_file()
        assert not (cfg_home / "AGENTS.md").exists()
        assert not (cfg_home / "plugins/legacy-companion-plugin.ts").exists()
        assert (cfg_home / "agents/oc-managed.md").read_text(encoding="utf-8") == f"reinstalled-agent-{fx['companion_sha']}\n"
        assert (cfg_home / "agents/foreign-custom.md").read_text(encoding="utf-8") == "foreign custom agent\n"
        assert (cfg_home / "plugins/foreign-plugin.ts").read_text(encoding="utf-8") == "// foreign plugin\n"
        assert secret_env_token not in proc_rb.stdout and secret_env_token not in proc_rb.stderr
        assert (state_root / "allocator/marker.txt").read_text(encoding="utf-8") == "pre-c7-allocator\n"
        assert not (state_root / "allocator/d2-extra.txt").exists()
        assert not (state_root / "neon-close").exists()

        # Verify ALL 45 pre-C7 system units & ALL 17 pre-C7 user units restored (oc-tripwire.service rebound to restored commit)
        for rel, _ in pre_sys_defs:
            if rel == "oc-tripwire.service":
                assert fx["companion_sha"] in (fx["sys_dir"] / rel).read_text(encoding="utf-8")
            else:
                assert _sha256(fx["sys_dir"] / rel) == pre_sys_shas[rel], f"mismatch on pre-C7 system unit {rel}"
        for u in pre_usr_defs:
            assert _sha256(fx["user_dir"] / u) == pre_usr_shas[u], f"mismatch on pre-C7 user unit {u}"

        # Verify ALL 43 NEW D2 units and Step-8 journald drop-in removed
        assert not (fx["journald_dir"] / "journald-oc-oom.conf").exists()
        for unit_name in new_d2_defs:
            assert not (fx["sys_dir"] / unit_name).exists(), f"NEW D2 unit left behind: {unit_name}"

        # Verify EVERY original enabled/disabled/static state restored across simulated disables AND C7 re-enables
        final_smap = json.loads(fx["systemctl_map_file"].read_text(encoding="utf-8"))
        for (mgr, unit), orig_state in fx["enabled_map"].items():
            assert final_smap[f"{mgr}:{unit}"] == orig_state, f"enablement mismatch for {mgr}:{unit}"

        # Verify Linux root closure/alias outcomes at restored pre_c7_sha (harmless old commit dirs preserved)
        expected_cap_target = f"commits/{fx['companion_sha']}/memory_cap_exec.py"
        for name in ("bash", "zsh", "sh", "pwsh", "powershell", "cmd", "memory_cap_exec.py"):
            assert os.readlink(fx["memory_cap_dir"] / name) == expected_cap_target
        assert (fx["tripwire_dir"] / "commits" / fx["companion_sha"] / "oc_tripwire.py").is_file()
        assert (fx["tripwire_dir"] / "commits" / fx["tripwire_commit"] / "oc_tripwire.py").is_file()
        assert (fx["memory_cap_dir"] / "commits" / fx["memory_cap_commit"] / "memory_cap_exec.py").is_file()

        # Verify fake Windows tasks reinstalled & verified via native Task Scheduler readback
        final_tasks = json.loads(fx["windows_tasks_file"].read_text(encoding="utf-8"))
        assert final_tasks["wsl-backup-watchdog"]["execution_time_limit"] == "PT5M"
        assert final_tasks["oc-tripwire-e"]["execution_time_limit"] == "PT0S"

        # Verify exact step (e) command order
        events = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        keys = [(e["script"], tuple(e["args"])) for e in events]
        idx_launch = keys.index(("claude_manager_headless.sh", ("launch", "--model", "claude-opus-5-5", "--effort", "high")))
        idx_state = keys.index(("claude_host.sh", ("call", "state")))
        idx_health = keys.index(("claude_host.sh", ("call", "health")))
        idx_curl = keys.index(("curl", ("-sf", "http://127.0.0.1:9911/api/pane-quiet")))
        assert idx_launch < idx_state < idx_health < idx_curl
    finally:
        if mgr_proc.poll() is None:
            mgr_proc.terminate()
            mgr_proc.wait(timeout=5)


def test_c1_manifest_covers_every_field_ownership_unit_and_drops_cut5():
    """Programmatic registry set check (Conductor -058 CQ-1; no count pins).

    Every [[units]] row (service and optional timer) and every [[non_session_actors]]
    unit in config/field_ownership.toml must appear in PRE_C7_SYSTEM_UNITS or
    NEW_D2_SYSTEM_UNITS so any later unit addition fails loudly before C7 step 1.
    """
    registry = tomllib.loads((REPO_ROOT / "config/field_ownership.toml").read_text(encoding="utf-8"))
    registry_units: set[str] = set()
    for row in registry.get("units", []):
        registry_units.add(row["unit"])
        if row.get("timer"):
            registry_units.add(row["timer"])
    for row in registry.get("non_session_actors", []):
        if row.get("unit"):
            registry_units.add(row["unit"])

    pre_sys_defs, _, new_d2_list = _load_manifest_unit_lists()
    pre_sys_list = [unit for unit, _kind in pre_sys_defs]
    pre_sys = set(pre_sys_list)
    new_d2 = set(new_d2_list)

    assert len(pre_sys_list) == len(pre_sys), "duplicate entry in PRE_C7_SYSTEM_UNITS"
    assert len(new_d2_list) == len(new_d2), "duplicate entry in NEW_D2_SYSTEM_UNITS"
    assert pre_sys.isdisjoint(new_d2), f"overlap between pre-C7 and new D2 units: {sorted(pre_sys & new_d2)}"

    covered = pre_sys | new_d2
    missing = registry_units - covered
    assert not missing, f"config/field_ownership.toml units missing from c7_rollback_manifest.sh: {sorted(missing)}"

    extra_new = new_d2 - (registry_units | {"engine-room.slice"})
    assert not extra_new, f"unregistered/cut units present in NEW_D2_SYSTEM_UNITS: {sorted(extra_new)}"
