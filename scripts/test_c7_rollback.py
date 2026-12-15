"""Targeted tests for Unit 10 checkpoint 10d: C7 rollback manifest writer and rollback script.

Every test operates strictly on copies and recording stubs under pytest tmp_path;
zero live repositories, stores, systemd units, sudoers files, sockets, or daemons are touched.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tarfile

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
    assert len(new_d2_names) == 37
    assert len(set(new_d2_names)) == 37
    assert set(new_d2_names).isdisjoint(set(sys_units))
    for expected_new in (
        "oc-manager-app.service",
        "oc-boom.timer",
        "engine-room.slice",
        "oc-context-line.timer",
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
