"""Targeted tests for Unit 10 checkpoint 10d: C7 rollback manifest writer and rollback script.

Every test operates strictly on copies and recording stubs under pytest tmp_path;
zero live repositories, stores, systemd units, sudoers files, sockets, or daemons are touched.
"""
from __future__ import annotations

import ast
import gzip
import hashlib
import json
import os
from pathlib import Path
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

EXPECTED_STATED_LOSS = (
    "What a rollback loses: whatever the new store has taken in since C7 step 6 "
    "(messages, decisions, rulings)."
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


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


def _make_systemctl_stub(tmp_path: Path, enabled_map: dict[tuple[str, str], str]) -> Path:
    stub = tmp_path / "stub_systemctl.py"
    map_file = tmp_path / "systemctl_enabled_map.json"
    serialized = {f"{mgr}:{unit}": state for (mgr, unit), state in enabled_map.items()}
    map_file.write_text(json.dumps(serialized), encoding="utf-8")
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"data = json.loads(open({str(map_file)!r}, encoding='utf-8').read())\n"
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
    return stub


def _build_c1_fixture(tmp_path: Path) -> dict:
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

    # Step 4 SQLite backups and Step 3 gzipped archives
    backups_dir = tmp_path / "step4-backups"
    engine_backup = backups_dir / "engine.sqlite3"
    host_backup = backups_dir / "host.sqlite3"
    _make_sqlite_db(engine_backup, "meta_program_truth", [(1, "pre-c7-engine")])
    _make_sqlite_db(host_backup, "sessions", [(1, "pre-c7-host")])

    raw_v2 = tmp_path / "raw_v2.sqlite3"
    raw_switch = tmp_path / "raw_switch.sqlite3"
    _make_sqlite_db(raw_v2, "v2_items", [(1, "pre-c7-v2")])
    _make_sqlite_db(raw_switch, "switch_state", [(1, "pre-c7-switch")])
    v2_archive = tmp_path / "retired/manager-v2/v2.sqlite3.20261215.gz"
    chatgpt_archive = tmp_path / "retired/chatgpt-switch/chatgpt-switch.sqlite3.20261215.gz"
    _gzip_file(raw_v2, v2_archive)
    _gzip_file(raw_switch, chatgpt_archive)

    # Home files and state directories
    home_dir = tmp_path / "home"
    (home_dir / ".config/opencode").mkdir(parents=True)
    (home_dir / ".config/opencode/opencode.json").write_text('{"model":"pre-c7"}\n', encoding="utf-8")
    (home_dir / "AGENTS.md").write_text("pre-C7 home AGENTS\n", encoding="utf-8")
    qw_managed = home_dir / ".local/share/opencode-companion/quick-worker/AGENTS.md"
    qw_managed.parent.mkdir(parents=True)
    qw_managed.write_text("pre-C7 managed quick-worker AGENTS\n", encoding="utf-8")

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

    # Systemd units, drop-ins, journald dir, commit-pinned root installs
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

    memory_cap_dir = tmp_path / "usr/local/lib/oc-memory-cap"
    memory_cap_commit = "b" * 40
    (memory_cap_dir / "commits" / memory_cap_commit).mkdir(parents=True)
    (memory_cap_dir / "commits" / memory_cap_commit / "memory_cap_exec.py").write_text("# pre-c7\n", encoding="utf-8")
    os.symlink(
        f"commits/{memory_cap_commit}/memory_cap_exec.py",
        memory_cap_dir / "memory_cap_exec.py",
    )

    (sys_dir / "oc-engine.service").write_text("[Unit]\nDescription=pre-c7 engine\n", encoding="utf-8")
    (sys_dir / "oc-mail-claude.service").write_text("[Unit]\nDescription=pre-c7 mail claude\n", encoding="utf-8")
    (sys_dir / "oc-desk-sweep.timer").write_text("[Unit]\nDescription=pre-c7 desk sweep\n", encoding="utf-8")
    (sys_dir / "oc-tripwire.service").write_text(
        "[Unit]\nDescription=tripwire\n[Service]\n"
        f"ExecStart=/usr/bin/python3 -I {tripwire_dir}/commits/{tripwire_commit}/oc_tripwire.py "
        "--config /etc/oc-tripwire/sentinels.toml watch\n",
        encoding="utf-8",
    )
    (sys_dir / "engine-room-tools.slice").write_text("[Slice]\nMemoryHigh=8G\n", encoding="utf-8")
    dropin = sys_dir / "engine-room-tools-.slice.d/50-session-memory.conf"
    dropin.parent.mkdir(parents=True)
    dropin.write_text("[Slice]\nMemoryMax=4G\n", encoding="utf-8")

    (user_dir / "oc-strands.timer").write_text("[Timer]\nOnBootSec=1m\n", encoding="utf-8")
    (user_dir / "oc-base-warm.timer").write_text("[Timer]\nOnBootSec=2m\n", encoding="utf-8")
    (user_dir / "oc-phone-links.service").write_text("[Service]\nExecStart=/bin/true\n", encoding="utf-8")

    systemctl_stub = _make_systemctl_stub(
        tmp_path,
        {
            ("system", "oc-engine.service"): "enabled",
            ("system", "oc-mail-claude.service"): "static",
            ("system", "oc-desk-sweep.timer"): "enabled",
            ("system", "oc-tripwire.service"): "enabled",
            ("system", "engine-room-tools.slice"): "static",
            ("user", "oc-strands.timer"): "enabled",
            ("user", "oc-base-warm.timer"): "disabled",
            ("user", "oc-phone-links.service"): "enabled",
        },
    )

    dummy_rollback = tmp_path / "source_c7_rollback.sh"
    dummy_rollback.write_text("#!/usr/bin/env bash\necho staged-rollback-payload\n", encoding="utf-8")
    dummy_rollback.chmod(0o755)

    out_dir = tmp_path / "backups/c7-rollback-c7-test-001"
    runtime_root = tmp_path / "runtime"
    manifest_10c = tmp_path / "10c/10c_manifest.json"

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
        "v2_archive": v2_archive,
        "chatgpt_archive": chatgpt_archive,
        "home_dir": home_dir,
        "sudoers_file": sudoers_file,
        "sys_dir": sys_dir,
        "journald_dir": journald_dir,
        "user_dir": user_dir,
        "tripwire_dir": tripwire_dir,
        "tripwire_commit": tripwire_commit,
        "memory_cap_dir": memory_cap_dir,
        "memory_cap_commit": memory_cap_commit,
        "systemctl_stub": systemctl_stub,
        "dummy_rollback": dummy_rollback,
        "out_dir": out_dir,
        "runtime_root": runtime_root,
        "manifest_10c": manifest_10c,
    }


def _run_manifest_writer(fx: dict, *, rollback_script: Path | None = None, extra_args: list[str] | None = None):
    cmd = [
        "bash",
        str(MANIFEST_SCRIPT),
        "--activation-id",
        "c7-test-001",
        "--engine-backup",
        str(fx["engine_backup"]),
        "--host-backup",
        str(fx["host_backup"]),
        "--v2-archive",
        str(fx["v2_archive"]),
        "--chatgpt-switch-archive",
        str(fx["chatgpt_archive"]),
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
        "--tripwire-dir",
        str(fx["tripwire_dir"]),
        "--memory-cap-dir",
        str(fx["memory_cap_dir"]),
        "--manifest-10c",
        str(fx["manifest_10c"]),
        "--rollback-script",
        str(rollback_script or fx["dummy_rollback"]),
        "--systemctl-bin",
        str(fx["systemctl_stub"]),
    ]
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
    assert data["activation_id"] == "c7-test-001"
    assert data["stated_loss"] == EXPECTED_STATED_LOSS
    assert data["staged_rollback_script"]["path"] == str(staged_script.resolve())
    assert data["staged_rollback_script"]["sha256"] == _sha256(staged_script)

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

    # SQLite stores
    stores = data["sqlite_stores"]
    assert stores["engine_sqlite"]["sha256"] == _sha256(fx["engine_backup"])
    assert stores["engine_sqlite"]["format"] == "sqlite"
    assert stores["host_sqlite"]["sha256"] == _sha256(fx["host_backup"])
    assert stores["host_sqlite"]["format"] == "sqlite"
    assert stores["v2_sqlite"]["sha256"] == _sha256(fx["v2_archive"])
    assert stores["v2_sqlite"]["format"] == "sqlite_gz"
    assert stores["chatgpt_switch_sqlite"]["sha256"] == _sha256(fx["chatgpt_archive"])
    assert stores["chatgpt_switch_sqlite"]["format"] == "sqlite_gz"

    # Config, packages, sudoers, OpenCode files
    assert data["oc_config"]["present"] is True
    assert data["oc_config"]["sha256"] == _sha256(Path(data["oc_config"]["backup_path"]))
    assert data["packages_dir"]["present"] is True
    assert data["packages_dir"]["sha256"] == _sha256(Path(data["packages_dir"]["backup_path"]))
    with tarfile.open(data["packages_dir"]["backup_path"], "r:gz") as tf:
        assert "seatbases.json" in tf.getnames()
    assert data["sudoers_mail_workers"]["mode"] == "0440"
    assert data["sudoers_mail_workers"]["owner"] == "root:root"
    assert data["sudoers_mail_workers"]["sha256"] == _sha256(fx["sudoers_file"])

    oc_files = {row["name"]: row for row in data["opencode_files"]}
    assert set(oc_files) == {"opencode_json", "home_agents_md", "quick_worker_agents_md"}
    for row in oc_files.values():
        assert row["present"] is True
        assert row["sha256"] == _sha256(Path(row["backup_path"]))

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

    # Units: pre-C7 system/user units + absent journald-oc-oom.conf + 37 NEW D2 system units with 0 overlap
    sys_units = {row["unit"]: row for row in data["pre_c7_system_units"]}
    assert sys_units["oc-engine.service"]["present"] is True
    assert sys_units["oc-engine.service"]["enabled_state"] == "enabled"
    assert sys_units["oc-engine.service"]["sha256"] == _sha256(fx["sys_dir"] / "oc-engine.service")
    assert sys_units["oc-mail-claude.service"]["enabled_state"] == "static"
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
    assert len(new_d2_names) == 43
    assert len(set(new_d2_names)) == 43
    assert set(new_d2_names).isdisjoint(set(sys_units))
    for expected_new in (
        "oc-manager-app.service",
        "oc-boom.timer",
        "engine-room.slice",
        "oc-access-heal.service",
        "oc-access-heal.timer",
        "oc-opencode-restart.service",
        "oc-opencode-restart.timer",
        "oc-windows-watch.service",
        "oc-windows-watch.timer",
        "oc-workflowy-tab.service",
        "oc-workflowy-tab.timer",
        "oc-seat-cutoff.timer",
        "oc-login-watch.timer",
        "oc-session-recover.timer",
        "oc-engine-retention.timer",
        "oc-phone-links.service",
        "usage-db-sample.timer",
        "usage-db-backup.timer",
    ):
        assert expected_new in new_d2_names

    # Root installs
    assert data["root_installs"]["oc_tripwire"]["present"] is True
    assert data["root_installs"]["oc_tripwire"]["commit"] == fx["tripwire_commit"]
    assert data["root_installs"]["oc_memory_cap"]["present"] is True
    assert data["root_installs"]["oc_memory_cap"]["commit"] == fx["memory_cap_commit"]
    assert data["root_installs"]["oc_memory_cap"]["link_target"] == (
        f"commits/{fx['memory_cap_commit']}/memory_cap_exec.py"
    )
    assert data["workflowy_10c_manifest_path"] == str(fx["manifest_10c"].resolve())


def test_c1_refuses_dirty_opencode_companion_tracked_and_untracked(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    (fx["companion_repo"] / "README.md").write_text("dirty tracked edit\n", encoding="utf-8")
    proc = _run_manifest_writer(fx)
    assert proc.returncode != 0
    assert "uncommitted changes" in proc.stderr
    assert not (fx["out_dir"] / "manifest.json").exists()

    # Revert tracked file, add untracked non-ignored file — still refused!
    _git(fx["companion_repo"], "checkout", "--", "README.md")
    (fx["companion_repo"] / "stray_untracked.txt").write_text("untracked\n", encoding="utf-8")
    proc2 = _run_manifest_writer(fx)
    assert proc2.returncode != 0
    assert "uncommitted changes" in proc2.stderr
    assert not (fx["out_dir"] / "manifest.json").exists()


def test_c1_refuses_companion_main_ahead_of_origin_main(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    (fx["companion_repo"] / "README.md").write_text("unpushed commit\n", encoding="utf-8")
    _git(fx["companion_repo"], "add", "README.md")
    _git(fx["companion_repo"], "commit", "-m", "local unpushed")
    proc = _run_manifest_writer(fx)
    assert proc.returncode != 0
    assert "refs/remotes/origin/main" in proc.stderr
    assert not (fx["out_dir"] / "manifest.json").exists()


def test_c1_refuses_quick_worker_tracked_dirty_and_unpushed_master(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    (fx["quick_worker_repo"] / "AGENTS.md").write_text("dirty tracked edit\n", encoding="utf-8")
    proc = _run_manifest_writer(fx)
    assert proc.returncode != 0
    assert "quick-worker" in proc.stderr and "uncommitted changes" in proc.stderr

    # Commit locally without pushing -> master != origin/master refusal
    _git(fx["quick_worker_repo"], "add", "AGENTS.md")
    _git(fx["quick_worker_repo"], "commit", "-m", "unpushed qw")
    proc2 = _run_manifest_writer(fx)
    assert proc2.returncode != 0
    assert "refs/remotes/origin/master" in proc2.stderr


def test_c1_refuses_corrupt_or_empty_sqlite_backups_and_archives(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    fx["engine_backup"].write_bytes(b"not a sqlite file at all")
    proc = _run_manifest_writer(fx)
    assert proc.returncode != 0
    assert "engine.sqlite3" in proc.stderr

    # Empty 0-byte file must also be refused (SQLite integrity_check accepts empty files if unchecked)
    fx2 = _build_c1_fixture(tmp_path / "case2")
    fx2["host_backup"].write_bytes(b"")
    proc2 = _run_manifest_writer(fx2)
    assert proc2.returncode != 0
    assert "host.sqlite3" in proc2.stderr

    # Corrupt gzip archive refused
    fx3 = _build_c1_fixture(tmp_path / "case3")
    fx3["v2_archive"].write_bytes(b"not-gzip-bytes")
    proc3 = _run_manifest_writer(fx3)
    assert proc3.returncode != 0
    assert "v2.sqlite3" in proc3.stderr


def test_c1_tripwire_refuses_malformed_execstart_without_readlink_fallback(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    # Plant a decoy symlink in tripwire_dir — must NEVER be consulted as a fallback!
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
    companion_repo: Path,
    runtime_root: Path,
    log_path: Path,
    mgr_pid: int,
    *,
    exec_id: str = "cc-11111111-2222-3333-4444-555555555555",
) -> str:
    """Commit recording stub pre-C7 scripts into the temp companion repo and push origin/main."""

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
        'exit 0\n',
    )
    _write_script(
        "scripts/oc.sh",
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        f'{sys.executable} -c {recorder_py!r} "oc.sh" "$@" </dev/null\n',
    )
    _write_script(
        "scripts/restart_oc_server.sh",
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        f'{sys.executable} -c {recorder_py!r} "restart_oc_server.sh" "$@" </dev/null\n',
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
    fail_sudo_mode: str | None = None,
) -> dict[str, str]:
    """Create isolated PATH stubs for sudo, systemctl, opencode, curl under tmp_path."""
    stub_dir.mkdir(parents=True, exist_ok=True)

    # sudo stub: records call, enforces optional preflight failure, executes safe temp-dir commands
    # (install, rm, test, cat) directly on tmp_path without root, and routes visudo/systemctl to stubs.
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
        "    # args: ['visudo', '-cf', path]\n"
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

    for bin_name in ("systemctl", "opencode"):
        b = stub_dir / bin_name
        b.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            f"with open({str(log_path)!r}, 'a', encoding='utf-8') as fh:\n"
            f"    fh.write(json.dumps({{'script': {bin_name!r}, 'args': sys.argv[1:]}}) + '\\n')\n"
            "raise SystemExit(0)\n",
            encoding="utf-8",
        )
        b.chmod(0o755)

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

    env = dict(os.environ)
    env["PATH"] = f"{stub_dir}:{env.get('PATH', '')}"
    return env


def _apply_simulated_c7_mutations(fx: dict) -> dict:
    """Apply simulated C7 mutations across temp copy repos, SQLite stores, config, sudoers, units, and state dirs."""
    # Create untouched d2/part2 branch on companion_repo to verify rollback leaves it untouched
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

    # Mutate live SQLite targets + plant post-C7 -wal and -shm sidecars
    state_root = fx["home_dir"] / ".local/state/opencode-companion"
    _make_sqlite_db(state_root / "engine/engine.sqlite3", "d2_new_table", [(99, "post-c7-engine")])
    (state_root / "engine/engine.sqlite3-wal").write_bytes(b"post-c7-wal")
    (state_root / "engine/engine.sqlite3-shm").write_bytes(b"post-c7-shm")
    _make_sqlite_db(state_root / "claude-headless/host.sqlite3", "restart_operations", [(99, "post-c7-host")])
    (state_root / "claude-headless/host.sqlite3-wal").write_bytes(b"post-c7-wal")
    # Simulate retired v2 and chatgpt-switch removed at Step 3
    for removed in (
        state_root / "manager-v2/v2.sqlite3",
        state_root / "transcription-pane/chatgpt-switch.sqlite3",
    ):
        if removed.exists():
            removed.unlink()

    # Mutate .oc_config.json, packages/, sudoers, OpenCode files, state dirs
    (fx["companion_repo"] / "scripts/.oc_config.json").write_text('{"claude_max_seats": 999}\n', encoding="utf-8")
    (fx["companion_repo"] / "packages/seatbases.json").write_text('{"base":"post-c7"}\n', encoding="utf-8")
    (fx["companion_repo"] / "packages/extra-d2.txt").write_text("d2 extra\n", encoding="utf-8")
    fx["sudoers_file"].unlink()
    (fx["home_dir"] / ".config/opencode/opencode.json").write_text('{"model":"post-c7"}\n', encoding="utf-8")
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
    for new_unit in (
        "oc-manager-app.service",
        "oc-boom.timer",
        "oc-access-heal.timer",
        "oc-opencode-restart.timer",
        "oc-seat-cutoff.timer",
        "engine-room.slice",
        "usage-db-sample.timer",
    ):
        (fx["sys_dir"] / new_unit).write_text(f"[Unit]\nDescription=D2 {new_unit}\n", encoding="utf-8")

    return {"post_comp_sha": post_comp_sha, "post_qw_sha": post_qw_sha}


def test_c2_upfront_sha256_mismatch_refuses_without_mutating_targets(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    proc_m = _run_manifest_writer(fx, rollback_script=ROLLBACK_SCRIPT)
    assert proc_m.returncode == 0, proc_m.stderr
    mut = _apply_simulated_c7_mutations(fx)

    # Corrupt staged oc_config backup after manifest creation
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
    # Zero copy targets mutated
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
    env = _make_path_stubs(
        tmp_path / "bin",
        log_path,
        pane_commit=fx["companion_sha"],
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
    # Zero targets mutated before preflight stopped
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
        fx["companion_sha"] = _install_recording_pre_c7_repo_scripts(
            fx["companion_repo"], fx["runtime_root"], log_path, mgr_proc.pid
        )
        proc_m = _run_manifest_writer(fx, rollback_script=ROLLBACK_SCRIPT)
        assert proc_m.returncode == 0, proc_m.stderr
        _apply_simulated_c7_mutations(fx)

        # Simulate post-step-6 merged D2 repo wrappers: proxy/App stop wrappers fail fatally
        # (mirroring unprivileged systemctl stop + pane_quiet.py against absent/removed units)
        # and manager-v2/start.sh is deleted whole.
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
            # Post-step-8: both D2 systemd units are installed on disk and removed by step (a)(1).
            (fx["sys_dir"] / "oc-manager-app.service").write_text("[Unit]\nDescription=D2 app\n", encoding="utf-8")
            (fx["sys_dir"] / "oc-payload-proxy.service").write_text("[Unit]\nDescription=D2 proxy\n", encoding="utf-8")
        else:
            # Step 6->8 interlude: D2 units not yet installed; pre-C7 standalone daemons still running.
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

            # Stale proxy.pid pointing at an unrelated process must NOT be signalled.
            unrelated_proc = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
            (proxy_state / "proxy.pid").write_text(f"{unrelated_proc.pid}\n", encoding="utf-8")

        env = _make_path_stubs(tmp_path / "bin", log_path, pane_commit=fx["companion_sha"])
        proc = subprocess.run(
            [
                "bash",
                str(fx["out_dir"] / "c7_rollback.sh"),
                "--manifest",
                str(fx["out_dir"] / "manifest.json"),
                "--host-socket",
                str(tmp_path / "absent.sock"),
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
        fx["companion_sha"] = _install_recording_pre_c7_repo_scripts(
            fx["companion_repo"], fx["runtime_root"], log_path, mgr_proc.pid
        )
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
        env = _make_path_stubs(tmp_path / "bin", log_path, pane_commit=fx["companion_sha"])

        proc = subprocess.run(
            [
                "bash",
                str(fx["out_dir"] / "c7_rollback.sh"),
                "--manifest",
                str(fx["out_dir"] / "manifest.json"),
                "--host-socket",
                str(sock_path),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        thread.join(timeout=5)
        assert seen == [{"method": "health", "params": {}, "caller": "c7_rollback"}]
        # Real throwaway host subprocess terminated by SIGTERM via pidfd!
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
        fx["companion_sha"] = _install_recording_pre_c7_repo_scripts(
            fx["companion_repo"], fx["runtime_root"], log_path, victim.pid
        )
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
        env = _make_path_stubs(tmp_path / "bin", log_path, pane_commit=fx["companion_sha"])

        proc = subprocess.run(
            [
                "bash",
                str(fx["out_dir"] / "c7_rollback.sh"),
                "--manifest",
                str(fx["out_dir"] / "manifest.json"),
                "--host-socket",
                str(sock_path),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        thread.join(timeout=5)
        assert proc.returncode != 0
        assert "witness mismatch" in proc.stderr
        # Victim process MUST still be alive — never signalled on witness mismatch!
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
        fx["companion_sha"] = _install_recording_pre_c7_repo_scripts(
            fx["companion_repo"], fx["runtime_root"], log_path, mgr_proc.pid
        )
        proc_m = _run_manifest_writer(fx, rollback_script=ROLLBACK_SCRIPT)
        assert proc_m.returncode == 0, proc_m.stderr
        mut = _apply_simulated_c7_mutations(fx)
        env = _make_path_stubs(tmp_path / "bin", log_path, pane_commit=fx["companion_sha"])

        proc = subprocess.run(
            [
                "bash",
                str(fx["out_dir"] / "c7_rollback.sh"),
                "--manifest",
                str(fx["out_dir"] / "manifest.json"),
                "--offline",
                "--host-socket",
                str(tmp_path / "absent.sock"),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert "--offline mode active" in proc.stderr
        # Local main and refs/remotes/origin/main updated to pre-C7, while bare remote stayed on post-C7!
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
        # Conductor -044 D3: --offline step (d) enters restart_oc_server.sh via source_entry.sh without --refresh
        assert ["scripts/restart_oc_server.sh"] in se_calls
        assert not any(e["script"] == "restart_oc_server.sh" for e in events)
    finally:
        if mgr_proc.poll() is None:
            mgr_proc.terminate()
            mgr_proc.wait(timeout=5)


def test_c2_live_orchestration_order_launch_before_health_10c_notice_and_rerun(tmp_path: Path):
    fx = _build_c1_fixture(tmp_path)
    log_path = tmp_path / "orch.jsonl"
    mgr_proc = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
    try:
        fx["companion_sha"] = _install_recording_pre_c7_repo_scripts(
            fx["companion_repo"], fx["runtime_root"], log_path, mgr_proc.pid
        )
        proc_m = _run_manifest_writer(fx, rollback_script=ROLLBACK_SCRIPT)
        assert proc_m.returncode == 0, proc_m.stderr
        _apply_simulated_c7_mutations(fx)

        # Simulate 10c_manifest.json existing on disk (rollback after step 9)
        fx["manifest_10c"].parent.mkdir(parents=True, exist_ok=True)
        fx["manifest_10c"].write_text('{"entries": []}\n', encoding="utf-8")

        env = _make_path_stubs(tmp_path / "bin", log_path, pane_commit=fx["companion_sha"])
        cmd = [
            "bash",
            str(fx["out_dir"] / "c7_rollback.sh"),
            "--manifest",
            str(fx["out_dir"] / "manifest.json"),
            "--host-socket",
            str(tmp_path / "absent.sock"),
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

        # Verify step (b) online refresh used --refresh and pushed bare origins back to pre-C7
        assert ("source_entry.sh", ("--refresh", "scripts/source_entry.sh", "--", "--read-mode")) in keys
        assert _git(fx["companion_origin"], "rev-parse", "refs/heads/main") == fx["companion_sha"]
        assert _git(fx["quick_worker_origin"], "rev-parse", "refs/heads/master") == fx["quick_worker_sha"]

        # Verify step (d) enabled ONLY enabled_state == "enabled" units (skipping static/disabled)
        sys_enabled = [
            e["args"][2]
            for e in events
            if e["script"] == "systemctl" and len(e["args"]) == 3 and e["args"][:2] == ["enable", "--now"]
        ]
        assert "oc-desk-sweep.timer" in sys_enabled
        assert "oc-tripwire.service" in sys_enabled
        assert "oc-mail-claude.service" not in sys_enabled  # static
        assert "oc-engine.service" not in sys_enabled  # started explicitly after engine install
        user_enabled = [
            e["args"][3]
            for e in events
            if e["script"] == "systemctl" and len(e["args"]) == 4 and e["args"][:3] == ["--user", "enable", "--now"]
        ]
        assert "oc-strands.timer" in user_enabled
        assert "oc-phone-links.service" in user_enabled
        assert "oc-base-warm.timer" not in user_enabled  # disabled

        # Verify step (e) exact readback order per veto [ap:NLQ0K4]: launch BEFORE state BEFORE health BEFORE pane-quiet
        idx_launch = keys.index(("claude_manager_headless.sh", ("launch", "--model", "claude-opus-5-5", "--effort", "high")))
        idx_state = keys.index(("claude_host.sh", ("call", "state")))
        idx_health = keys.index(("claude_host.sh", ("call", "health")))
        idx_curl = keys.index(("curl", ("-sf", "http://127.0.0.1:9911/api/pane-quiet")))
        assert idx_launch < idx_state < idx_health < idx_curl
        assert json.loads(events[idx_state]["stdin"]) == {"execution_id": "cc-11111111-2222-3333-4444-555555555555"}

        # Verify clean re-runnability when already on pre-C7 commit (no friction/refusal on rerun)
        proc2 = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
        assert proc2.returncode == 0, proc2.stderr
    finally:
        if mgr_proc.poll() is None:
            mgr_proc.terminate()
            mgr_proc.wait(timeout=5)


# ---------------------------------------------------------------------------
# C3 · Full end-to-end pre-C7 dry run on temporary copies (§17:221, §17:272)
# ---------------------------------------------------------------------------

def test_c7_rollback_full_dry_run_on_copies(tmp_path: Path):
    """Full §17:221 readiness dry run on temp copies under tmp_path with zero live touches."""
    fx = _build_c1_fixture(tmp_path)

    # Record raw pre-gzip SQLite bytes for v2 and chatgpt-switch so we can assert byte-exact restore
    raw_v2_sha = _sha256(tmp_path / "raw_v2.sqlite3")
    raw_switch_sha = _sha256(tmp_path / "raw_switch.sqlite3")
    pre_oc_cfg_sha = _sha256(fx["companion_repo"] / "scripts/.oc_config.json")
    pre_pkg_sha = _sha256(fx["companion_repo"] / "packages/seatbases.json")
    pre_sudoers_sha = _sha256(fx["sudoers_file"])
    pre_opencode_json_sha = _sha256(fx["home_dir"] / ".config/opencode/opencode.json")
    pre_home_agents_sha = _sha256(fx["home_dir"] / "AGENTS.md")
    pre_qw_agents_sha = _sha256(fx["home_dir"] / ".local/share/opencode-companion/quick-worker/AGENTS.md")
    pre_engine_unit_sha = _sha256(fx["sys_dir"] / "oc-engine.service")
    pre_mail_unit_sha = _sha256(fx["sys_dir"] / "oc-mail-claude.service")
    pre_desk_unit_sha = _sha256(fx["sys_dir"] / "oc-desk-sweep.timer")
    pre_dropin_sha = _sha256(fx["sys_dir"] / "engine-room-tools-.slice.d/50-session-memory.conf")
    pre_strands_sha = _sha256(fx["user_dir"] / "oc-strands.timer")

    # Run manifest writer using default sibling scripts/c7_rollback.sh (omit --rollback-script)
    cmd_manifest = [
        "bash",
        str(MANIFEST_SCRIPT),
        "--activation-id",
        "c7-dryrun-001",
        "--engine-backup",
        str(fx["engine_backup"]),
        "--host-backup",
        str(fx["host_backup"]),
        "--v2-archive",
        str(fx["v2_archive"]),
        "--chatgpt-switch-archive",
        str(fx["chatgpt_archive"]),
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
        "--tripwire-dir",
        str(fx["tripwire_dir"]),
        "--memory-cap-dir",
        str(fx["memory_cap_dir"]),
        "--manifest-10c",
        str(fx["manifest_10c"]),
        "--systemctl-bin",
        str(fx["systemctl_stub"]),
    ]
    proc_m = subprocess.run(cmd_manifest, capture_output=True, text=True, check=False)
    assert proc_m.returncode == 0, proc_m.stderr

    staged_script = fx["out_dir"] / "c7_rollback.sh"
    manifest_path = fx["out_dir"] / "manifest.json"
    assert staged_script.read_bytes() == ROLLBACK_SCRIPT.read_bytes()

    # Give d2/part2 its own distinct commit so we prove rollback leaves d2/part2 completely untouched
    _git(fx["companion_repo"], "checkout", "-b", "d2/part2")
    (fx["companion_repo"] / "d2_marker.txt").write_text("d2 branch stays intact\n", encoding="utf-8")
    _git(fx["companion_repo"], "add", "d2_marker.txt")
    _git(fx["companion_repo"], "commit", "-m", "d2/part2 tip")
    d2_part2_sha = _git(fx["companion_repo"], "rev-parse", "HEAD")
    _git(fx["companion_repo"], "checkout", "main")

    # Apply simulated C7 mutations across every artifact (skip branch creation since d2/part2 already exists)
    (fx["companion_repo"] / "README.md").write_text("post-C7 D2 companion\n", encoding="utf-8")
    _git(fx["companion_repo"], "add", "README.md")
    _git(fx["companion_repo"], "commit", "-m", "simulated C7 step 6 merge")
    _git(fx["companion_repo"], "push", "origin", "main")

    (fx["quick_worker_repo"] / "AGENTS.md").write_text("post-C7 quick-worker\n", encoding="utf-8")
    _git(fx["quick_worker_repo"], "add", "AGENTS.md")
    _git(fx["quick_worker_repo"], "commit", "-m", "simulated C7 step 6 qw")
    _git(fx["quick_worker_repo"], "push", "origin", "master")

    state_root = fx["home_dir"] / ".local/state/opencode-companion"
    _make_sqlite_db(state_root / "engine/engine.sqlite3", "d2_new_table", [(99, "post-c7")])
    (state_root / "engine/engine.sqlite3-wal").write_bytes(b"post-c7-wal")
    (state_root / "engine/engine.sqlite3-shm").write_bytes(b"post-c7-shm")
    _make_sqlite_db(state_root / "claude-headless/host.sqlite3", "restart_operations", [(99, "post-c7")])
    (state_root / "claude-headless/host.sqlite3-wal").write_bytes(b"post-c7-wal")

    (fx["companion_repo"] / "scripts/.oc_config.json").write_text('{"mutated": true}\n', encoding="utf-8")
    (fx["companion_repo"] / "packages/seatbases.json").write_text('{"base": "post-c7"}\n', encoding="utf-8")
    (fx["companion_repo"] / "packages/extra-d2.txt").write_text("extra\n", encoding="utf-8")
    fx["sudoers_file"].unlink()
    (fx["home_dir"] / ".config/opencode/opencode.json").write_text('{"model": "post-c7"}\n', encoding="utf-8")
    (fx["home_dir"] / "AGENTS.md").write_text("post-c7\n", encoding="utf-8")
    (fx["home_dir"] / ".local/share/opencode-companion/quick-worker/AGENTS.md").write_text("post-c7\n", encoding="utf-8")
    (state_root / "allocator/marker.txt").write_text("post-c7\n", encoding="utf-8")
    (state_root / "allocator/d2-extra.txt").write_text("extra\n", encoding="utf-8")
    (state_root / "neon-close").mkdir(parents=True, exist_ok=True)
    (state_root / "neon-close/post-c7.txt").write_text("post-c7\n", encoding="utf-8")

    (fx["sys_dir"] / "oc-engine.service").write_text("[Unit]\nDescription=D2\n", encoding="utf-8")
    (fx["sys_dir"] / "oc-mail-claude.service").unlink()
    (fx["sys_dir"] / "oc-desk-sweep.timer").unlink()
    (fx["sys_dir"] / "engine-room-tools-.slice.d/50-session-memory.conf").write_text("mutated\n", encoding="utf-8")
    (fx["user_dir"] / "oc-strands.timer").unlink()
    (fx["journald_dir"] / "journald-oc-oom.conf").write_text("[Journal]\nRateLimitBurst=0\n", encoding="utf-8")
    simulated_new_d2_units = (
        "oc-manager-app.service",
        "oc-boom.timer",
        "oc-standing-recover.timer",
        "oc-access-heal.timer",
        "oc-opencode-restart.timer",
        "oc-windows-watch.timer",
        "oc-workflowy-tab.timer",
        "oc-seat-cutoff.timer",
        "oc-login-watch.timer",
        "oc-session-recover.timer",
        "oc-engine-retention.timer",
        "oc-phone-links.service",
        "usage-db-sample.timer",
        "usage-db-backup.timer",
        "engine-room.slice",
    )
    for unit_name in simulated_new_d2_units:
        (fx["sys_dir"] / unit_name).write_text(f"[Unit]\nDescription=D2 {unit_name}\n", encoding="utf-8")

    # Run staged c7_rollback.sh directly from out_dir in --dry-run-trace mode (zero live touches, no stubs needed)
    trace_path = tmp_path / "dry-run-trace.jsonl"
    proc_rb = subprocess.run(
        [
            "bash",
            str(staged_script),
            "--manifest",
            str(manifest_path),
            "--dry-run-trace",
            str(trace_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_rb.returncode == 0, proc_rb.stderr
    assert proc_rb.stdout.splitlines()[0] == EXPECTED_STATED_LOSS

    # Verify byte-exact repo restoration + untouched d2/part2 and NEXUS
    assert _git(fx["companion_repo"], "rev-parse", "HEAD") == fx["companion_sha"]
    assert _git(fx["companion_repo"], "rev-parse", "refs/remotes/origin/main") == fx["companion_sha"]
    assert _git(fx["companion_origin"], "rev-parse", "refs/heads/main") == fx["companion_sha"]
    assert _git(fx["companion_repo"], "rev-parse", "refs/heads/d2/part2") == d2_part2_sha
    assert _git(fx["quick_worker_repo"], "rev-parse", "HEAD") == fx["quick_worker_sha"]
    assert _git(fx["quick_worker_origin"], "rev-parse", "refs/heads/master") == fx["quick_worker_sha"]
    assert _git(fx["nexus_repo"], "rev-parse", "HEAD") == fx["nexus_sha"]

    # Verify all 4 SQLite stores restored byte-identically, sidecars removed, PRAGMA integrity_check == ok
    restored_engine = state_root / "engine/engine.sqlite3"
    restored_host = state_root / "claude-headless/host.sqlite3"
    restored_v2 = state_root / "manager-v2/v2.sqlite3"
    restored_switch = state_root / "transcription-pane/chatgpt-switch.sqlite3"
    assert _sha256(restored_engine) == _sha256(fx["engine_backup"])
    assert _sha256(restored_host) == _sha256(fx["host_backup"])
    assert _sha256(restored_v2) == raw_v2_sha
    assert _sha256(restored_switch) == raw_switch_sha
    assert not (state_root / "engine/engine.sqlite3-wal").exists()
    assert not (state_root / "engine/engine.sqlite3-shm").exists()
    assert not (state_root / "claude-headless/host.sqlite3-wal").exists()
    for db_path in (restored_engine, restored_host, restored_v2, restored_switch):
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        finally:
            conn.close()

    # Verify config, packages, sudoers, OpenCode files, state dirs
    assert _sha256(fx["companion_repo"] / "scripts/.oc_config.json") == pre_oc_cfg_sha
    assert _sha256(fx["companion_repo"] / "packages/seatbases.json") == pre_pkg_sha
    assert not (fx["companion_repo"] / "packages/extra-d2.txt").exists()
    assert _sha256(fx["sudoers_file"]) == pre_sudoers_sha
    assert _sha256(fx["home_dir"] / ".config/opencode/opencode.json") == pre_opencode_json_sha
    assert _sha256(fx["home_dir"] / "AGENTS.md") == pre_home_agents_sha
    assert _sha256(fx["home_dir"] / ".local/share/opencode-companion/quick-worker/AGENTS.md") == pre_qw_agents_sha
    assert (state_root / "allocator/marker.txt").read_text(encoding="utf-8") == "pre-c7-allocator\n"
    assert not (state_root / "allocator/d2-extra.txt").exists()
    assert not (state_root / "neon-close").exists()

    # Verify pre-C7 units restored byte-identically, NEW D2 units and Step-8 journald drop-in removed
    assert _sha256(fx["sys_dir"] / "oc-engine.service") == pre_engine_unit_sha
    assert _sha256(fx["sys_dir"] / "oc-mail-claude.service") == pre_mail_unit_sha
    assert _sha256(fx["sys_dir"] / "oc-desk-sweep.timer") == pre_desk_unit_sha
    assert _sha256(fx["sys_dir"] / "engine-room-tools-.slice.d/50-session-memory.conf") == pre_dropin_sha
    assert _sha256(fx["user_dir"] / "oc-strands.timer") == pre_strands_sha
    assert not (fx["journald_dir"] / "journald-oc-oom.conf").exists()
    for unit_name in simulated_new_d2_units:
        assert not (fx["sys_dir"] / unit_name).exists(), f"NEW D2 unit left behind: {unit_name}"

    # Verify dry-run trace covers steps (a), (b), (c), (d), (e) in exact order
    trace = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    steps_seen = [row["step"] for row in trace]
    assert steps_seen == sorted(steps_seen)
    assert set(steps_seen) == {"a", "b", "c", "d", "e"}
    e_cmds = [row["cmd"] for row in trace if row["step"] == "e"]
    assert any("claude_manager_headless.sh" in " ".join(c) and "launch" in c for c in e_cmds)
    assert e_cmds[0][-4:] == ["--model", "claude-opus-5-5", "--effort", "high"]
    assert e_cmds[1][-2:] == ["call", "state"]
    assert e_cmds[2][-2:] == ["call", "health"]
    assert e_cmds[3][0] == "curl"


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

    mf_text = MANIFEST_SCRIPT.read_text(encoding="utf-8")
    py_src = mf_text.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    consts: dict[str, object] = {}
    for node in ast.parse(py_src).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in ("PRE_C7_SYSTEM_UNITS", "NEW_D2_SYSTEM_UNITS"):
                consts[name] = ast.literal_eval(node.value)

    pre_sys_list = [unit for unit, _kind in consts["PRE_C7_SYSTEM_UNITS"]]
    new_d2_list = list(consts["NEW_D2_SYSTEM_UNITS"])
    pre_sys = set(pre_sys_list)
    new_d2 = set(new_d2_list)

    assert len(pre_sys_list) == len(pre_sys), "duplicate entry in PRE_C7_SYSTEM_UNITS"
    assert len(new_d2_list) == len(new_d2), "duplicate entry in NEW_D2_SYSTEM_UNITS"
    assert pre_sys.isdisjoint(new_d2), f"overlap between pre-C7 and new D2 units: {sorted(pre_sys & new_d2)}"

    covered = pre_sys | new_d2
    missing = registry_units - covered
    assert not missing, f"config/field_ownership.toml units missing from c7_rollback_manifest.sh: {sorted(missing)}"

    # Every NEW_D2_SYSTEM_UNITS entry must be registered in config/field_ownership.toml
    # (or be the dedicated D2 slice engine-room.slice), preventing cut or nonexistent units.
    extra_new = new_d2 - (registry_units | {"engine-room.slice"})
    assert not extra_new, f"unregistered/cut units present in NEW_D2_SYSTEM_UNITS: {sorted(extra_new)}"


