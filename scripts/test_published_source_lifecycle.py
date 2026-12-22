"""Lifecycle tests for scripts/published_source.py and scripts/source_entry.sh (U5-P10, U5-P13).

Every fixture lives under tmp_path: a temporary runtime store, temporary Git repositories, and
constructor-injected I-9 collaborator doubles. No live store, runtime root, HOME or Workflowy is reached.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import published_source  # noqa: E402
from engine.state import process as real_process  # noqa: E402

PUBLISHED_SOURCE_PATH = SCRIPTS_DIR / "published_source.py"
PROCESS_MODULE_PATH = SCRIPTS_DIR / "engine" / "state" / "process.py"
SOURCE_ENTRY_PATH = SCRIPTS_DIR / "source_entry.sh"


def _published_source_text() -> str:
    return PUBLISHED_SOURCE_PATH.read_text(encoding="utf-8")


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Published Source Lifecycle Test",
        "GIT_AUTHOR_EMAIL": "published-source-lifecycle@example.invalid",
        "GIT_COMMITTER_NAME": "Published Source Lifecycle Test",
        "GIT_COMMITTER_EMAIL": "published-source-lifecycle@example.invalid",
    }
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def _write_files(root: Path, files: dict[str, str | bytes]) -> None:
    for rel, content in files.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            dest.write_bytes(content)
        else:
            dest.write_text(content, encoding="utf-8")


def _init_repo(repo: Path, files: dict[str, str | bytes] | None = None) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "--initial-branch=main")
    _write_files(repo, files if files is not None else {"README.txt": "fixture\n"})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "fixture commit")
    return _git(repo, "rev-parse", "HEAD")


def _commit_files(repo: Path, files: dict[str, str | bytes], message: str) -> str:
    _write_files(repo, files)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


class _StagingOracle:
    """Named collaborator double for the I-9 read_process oracle."""

    def __init__(self, states: dict[int, str] | None = None, on_read=None) -> None:
        self.states = dict(states or {})
        self.on_read = on_read
        self.calls: list[tuple[int, int, str]] = []

    def read_process(self, pid: int, pid_start: int, boot_id: str) -> str:
        self.calls.append((pid, pid_start, boot_id))
        if self.on_read is not None:
            self.on_read(pid)
        return self.states.get(pid, "not known")


class _CaptureOracle:
    """Named collaborator double for the I-9 capture_witness oracle."""

    def __init__(self, witness: dict[str, object] | None) -> None:
        self.witness = witness
        self.calls: list[int] = []

    def capture_witness(self, pid: int) -> dict[str, object] | None:
        self.calls.append(pid)
        return self.witness


def _staging_folder(repo_dir: Path, commit: str, pid: int, pid_start: int, boot_id: str, token: str) -> Path:
    folder = repo_dir / f".staging-{commit}-{pid}-{pid_start}-{boot_id}-{token}"
    folder.mkdir(parents=True)
    (folder / "payload.txt").write_text("staging\n", encoding="utf-8")
    return folder


def _materialize_recording_staging(monkeypatch, store, repo_name: str, commit: str):
    recorded: list[Path] = []
    real_rename = os.rename

    def capture_rename(src, dst):
        recorded.append(Path(src))
        return real_rename(src, dst)

    monkeypatch.setattr(published_source.os, "rename", capture_rename)
    try:
        published = store.materialize(repo_name, commit)
    finally:
        monkeypatch.setattr(published_source.os, "rename", real_rename)
    assert recorded, "materialize did not rename its staging folder"
    return published, recorded[0].name


def _write_manifest(
    snapshot: Path,
    *,
    mode: str | None = "published",
    commit: str | None = None,
    tree: str | None = None,
    repository: str = "opencode-companion",
    checkout: Path | None = None,
) -> dict[str, object]:
    resolved = snapshot.resolve()
    manifest: dict[str, object] = {
        "schema": 1,
        "repository": repository,
        "remote": "origin",
        "branch": "main",
        "commit": commit or "1" * 40,
        "tree": tree or "2" * 40,
        "root": str(resolved),
        "checkout": str((checkout or snapshot).resolve()),
    }
    if mode is not None:
        manifest["mode"] = mode
    snapshot.mkdir(parents=True, exist_ok=True)
    (snapshot / ".published-source.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def _install_snapshot_script(snapshot: Path) -> Path:
    dest = snapshot / "scripts" / "published_source.py"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(PUBLISHED_SOURCE_PATH, dest)
    return dest


def _run_status(script: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/usr/bin/python3", "-I", str(script), "status", *args],
        capture_output=True,
        text=True,
        check=False,
        cwd=str(cwd),
        timeout=30,
    )


def test_no_worktree_prune_code_or_flags():
    source = _published_source_text()
    removed_tokens = (
        "prune_worktrees",
        "_WORKTREE_AP_PREFIX_RE",
        "_worktree_status_clean",
        "_dir_allocated_bytes",
        "_default_worktrees_root",
        "_default_seal_ledger_reader",
        "WORKTREE_SEAL_MIN_AGE_SECONDS",
        "DEFAULT_E_WORKTREES_ROOT",
        "_ALLOWED_WORKTREE_IGNORED_DIRS",
        "oc_seal_ledger",
        "--worktrees",
        "--e-worktrees",
        "--worktrees-only",
        "--worktree-root",
        "--worktree-roots",
    )
    for token in removed_tokens:
        assert token not in source, f"removed worktree code or flag still present: {token}"
    assert not hasattr(published_source.SourceStore, "prune_worktrees")
    parser_source = source.split("def _cli(", 1)[1]
    for flag in ("--worktrees", "--e-worktrees", "--worktrees-only", "--worktree-root"):
        with pytest.raises(SystemExit) as excinfo:
            published_source._cli(["prune", flag])
        assert excinfo.value.code == 2
    assert "--process-module-fd" in parser_source
    assert "--apply" in parser_source
    entry_source = SOURCE_ENTRY_PATH.read_text(encoding="utf-8")
    assert "--process-module-fd 3" in entry_source
    assert '3< <(git -C "$_CANONICAL" show "$_COMMIT:scripts/engine/state/process.py")' in entry_source


def test_staging_removed_only_when_witness_gone(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    repo_dir = runtime / "opencode-companion"
    repo_dir.mkdir(parents=True)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    commit = "a" * 40
    boot = "11111111-2222-3333-4444-555555555555"

    gone = _staging_folder(repo_dir, commit, 101, 202, boot, "a" * 12)
    alive = _staging_folder(repo_dir, commit, 303, 404, boot, "b" * 12)
    not_known = _staging_folder(repo_dir, commit, 505, 606, boot, "c" * 12)
    oracle = _StagingOracle({101: "gone", 303: "alive", 505: "not known"})
    store = published_source.SourceStore(
        repositories={"opencode-companion": checkout},
        root=runtime,
        process_module=oracle,
    )

    preview = store.prune()
    assert preview["applied"] is False
    assert preview["removed"] == 0
    assert preview["would_remove"] == 1
    assert gone.exists() and alive.exists() and not_known.exists()
    preview_by_path = {entry["path"]: entry for entry in preview["folders"]}
    assert preview_by_path[str(gone)]["fact"] == "gone"
    assert preview_by_path[str(gone)]["action"] == "would remove"
    assert preview_by_path[str(alive)]["fact"] == "alive"
    assert preview_by_path[str(alive)]["action"] == "kept"
    assert preview_by_path[str(not_known)]["fact"] == "not known"
    assert preview_by_path[str(not_known)]["action"] == "kept"

    oracle.calls.clear()
    result = store.prune(apply=True)
    assert result["removed"] == 1
    assert result["already_gone"] == 0
    assert not gone.exists()
    assert alive.exists() and not_known.exists()
    assert oracle.calls == [(101, 202, boot), (303, 404, boot), (505, 606, boot)]
    by_path = {entry["path"]: entry for entry in result["folders"]}
    assert by_path[str(gone)] == {
        "path": str(gone),
        "kind": "staging",
        "fact": "gone",
        "action": "removed",
    }
    assert by_path[str(alive)]["action"] == "kept"
    assert by_path[str(alive)]["fact"] == "alive"
    assert by_path[str(not_known)]["action"] == "kept"
    assert by_path[str(not_known)]["fact"] == "not known"

    already = _staging_folder(repo_dir, commit, 707, 808, boot, "d" * 12)

    def _vanish(pid: int) -> None:
        if pid == 707 and already.exists():
            shutil.rmtree(already)

    oracle2 = _StagingOracle({303: "alive", 505: "not known", 707: "gone"}, on_read=_vanish)
    store2 = published_source.SourceStore(
        repositories={"opencode-companion": checkout},
        root=runtime,
        process_module=oracle2,
    )
    result2 = store2.prune(apply=True)
    assert result2["already_gone"] == 1
    assert result2["removed"] == 0
    by_path2 = {entry["path"]: entry for entry in result2["folders"]}
    assert by_path2[str(already)] == {
        "path": str(already),
        "kind": "staging",
        "fact": "gone",
        "action": "already gone",
    }
    assert not already.exists()

    failing = _staging_folder(repo_dir, commit, 909, 1010, boot, "e" * 12)
    real_rmtree = shutil.rmtree

    def _refuse(path, *args, **kwargs):
        if Path(path) == failing:
            raise PermissionError(13, "Permission denied", str(path))
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(published_source.shutil, "rmtree", _refuse)
    oracle3 = _StagingOracle({303: "alive", 505: "not known", 909: "gone"})
    store3 = published_source.SourceStore(
        repositories={"opencode-companion": checkout},
        root=runtime,
        process_module=oracle3,
    )
    with pytest.raises(published_source.SourceError) as excinfo:
        store3.prune(apply=True)
    assert excinfo.value.code == "prune_failed"
    assert str(failing) in str(excinfo.value)
    assert failing.exists()


def test_nowitness_and_bare_pid_staging_kept_and_listed(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    repo_dir = runtime / "opencode-companion"
    repo_dir.mkdir(parents=True)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    commit = "b" * 40

    nowitness = repo_dir / f".staging-{commit}-nowitness-{'1' * 12}"
    bare_pid = repo_dir / f".staging-{commit}-4321-{'2' * 12}"
    pruning = repo_dir / f".pruning-{commit}-4321"
    for folder in (nowitness, bare_pid, pruning):
        folder.mkdir(parents=True)

    class _NeverReadOracle:
        def read_process(self, *args):
            raise AssertionError("non-witness staging names must never be passed to read_process")

    store = published_source.SourceStore(
        repositories={"opencode-companion": checkout},
        root=runtime,
        process_module=_NeverReadOracle(),
    )
    result = store.prune(apply=True)
    by_path = {entry["path"]: entry for entry in result["folders"]}
    assert nowitness.exists() and bare_pid.exists() and pruning.exists()
    for folder in (nowitness, bare_pid, pruning):
        assert by_path[str(folder)]["action"] == "kept"
        assert by_path[str(folder)]["fact"] == "no witness"
    assert by_path[str(pruning)]["kind"] == "pruning"
    assert result["kept"] == 3
    assert result["removed"] == 0

    repo = tmp_path / "gitrepo"
    commit1 = _init_repo(repo, {"one.txt": "one\n"})
    runtime_materialize = tmp_path / "runtime-materialize"
    no_oracle_store = published_source.SourceStore(
        repositories={"fixture-repo": repo},
        root=runtime_materialize,
        process_module=None,
    )
    _, nowitness_name = _materialize_recording_staging(monkeypatch, no_oracle_store, "fixture-repo", commit1)
    assert re.fullmatch(rf"\.staging-{commit1}-nowitness-[0-9a-f]{{12}}", nowitness_name)

    commit2 = _commit_files(repo, {"two.txt": "two\n"}, "second")
    witness_oracle = _CaptureOracle({"pid": 4242, "pid_start": 777, "boot_id": "boot-xyz"})
    witness_store = published_source.SourceStore(
        repositories={"fixture-repo": repo},
        root=runtime_materialize,
        process_module=witness_oracle,
    )
    _, witness_name = _materialize_recording_staging(monkeypatch, witness_store, "fixture-repo", commit2)
    assert witness_oracle.calls == [os.getpid()]
    assert re.fullmatch(rf"\.staging-{commit2}-4242-777-boot-xyz-[0-9a-f]{{12}}", witness_name)

    commit3 = _commit_files(repo, {"three.txt": "three\n"}, "third")
    none_oracle = _CaptureOracle(None)
    none_store = published_source.SourceStore(
        repositories={"fixture-repo": repo},
        root=runtime_materialize,
        process_module=none_oracle,
    )
    _, none_name = _materialize_recording_staging(monkeypatch, none_store, "fixture-repo", commit3)
    assert none_oracle.calls == [os.getpid()]
    assert re.fullmatch(rf"\.staging-{commit3}-nowitness-[0-9a-f]{{12}}", none_name)


def test_cold_route_loads_i9_by_source_from_fd(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "gitrepo"
    commit = _init_repo(
        repo,
        {
            "scripts/published_source.py": _published_source_text(),
            "scripts/engine/state/process.py": PROCESS_MODULE_PATH.read_text(encoding="utf-8"),
            "payload.txt": "cold\n",
        },
    )
    runtime = tmp_path / "runtime-inproc"
    read_fd, write_fd = os.pipe()
    os.write(write_fd, PROCESS_MODULE_PATH.read_bytes())
    os.close(write_fd)
    recorded: list[Path] = []
    real_rename = os.rename

    def capture_rename(src, dst):
        recorded.append(Path(src))
        return real_rename(src, dst)

    monkeypatch.setattr(published_source.os, "rename", capture_rename)
    try:
        rc = published_source._cli(
            [
                "materialize",
                "--repo",
                str(repo),
                "--name",
                "fixture-repo",
                "--commit",
                commit,
                "--root",
                str(runtime),
                "--process-module-fd",
                str(read_fd),
            ]
        )
    finally:
        monkeypatch.setattr(published_source.os, "rename", real_rename)
    assert rc == 0
    assert recorded, "materialize did not create and rename a staging folder"
    witness = real_process.capture_witness(os.getpid())
    assert witness is not None
    expected = re.compile(
        rf"\.staging-{re.escape(commit)}-{witness['pid']}-{witness['pid_start']}-"
        rf"{re.escape(str(witness['boot_id']))}-[0-9a-f]{{12}}"
    )
    assert expected.fullmatch(recorded[0].name), recorded[0].name
    output = capsys.readouterr().out.strip().splitlines()
    identity = json.loads(output[-1])
    assert identity["commit"] == commit
    assert identity["repository"] == "fixture-repo"
    assert (runtime / "fixture-repo" / commit / ".published-source.json").is_file()

    runtime_sub = tmp_path / "runtime-subprocess"
    quote = shlex.quote
    script = (
        "set -euo pipefail\n"
        f"git -C {quote(str(repo))} show {quote(commit + ':scripts/published_source.py')} | \\\n"
        "  /usr/bin/python3 -I - materialize \\\n"
        f"    --repo {quote(str(repo))} \\\n"
        "    --name fixture-repo \\\n"
        f"    --commit {commit} \\\n"
        f"    --root {quote(str(runtime_sub))} \\\n"
        "    --process-module-fd 3 \\\n"
        f"    3< <(git -C {quote(str(repo))} show {quote(commit + ':scripts/engine/state/process.py')}) >/dev/null\n"
    )
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "i9_module_not_loaded" not in proc.stderr
    assert (runtime_sub / "fixture-repo" / commit / ".published-source.json").is_file()


def test_cold_route_without_fd_still_materializes(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "gitrepo"
    # Deliberately no scripts/engine package in the commit: a stdin run must not try a normal engine import.
    commit = _init_repo(
        repo,
        {
            "scripts/published_source.py": _published_source_text(),
            "payload.txt": "no engine here\n",
        },
    )
    quote = shlex.quote
    runtime_no_fd = tmp_path / "runtime-no-fd"
    script = (
        "set -euo pipefail\n"
        f"git -C {quote(str(repo))} show {quote(commit + ':scripts/published_source.py')} | \\\n"
        "  /usr/bin/python3 -I - materialize \\\n"
        f"    --repo {quote(str(repo))} \\\n"
        "    --name fixture-repo \\\n"
        f"    --commit {commit} \\\n"
        f"    --root {quote(str(runtime_no_fd))} >/dev/null\n"
    )
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "i9_module_not_loaded" not in proc.stderr
    assert (runtime_no_fd / "fixture-repo" / commit / ".published-source.json").is_file()

    runtime_missing_fd = tmp_path / "runtime-missing-i9"
    missing_script = (
        "set -euo pipefail\n"
        f"git -C {quote(str(repo))} show {quote(commit + ':scripts/published_source.py')} | \\\n"
        "  /usr/bin/python3 -I - materialize \\\n"
        f"    --repo {quote(str(repo))} \\\n"
        "    --name fixture-repo \\\n"
        f"    --commit {commit} \\\n"
        f"    --root {quote(str(runtime_missing_fd))} \\\n"
        "    --process-module-fd 3 \\\n"
        f"    3< <(git -C {quote(str(repo))} show {quote(commit + ':scripts/engine/state/process.py')}) >/dev/null\n"
    )
    proc_missing = subprocess.run(
        ["bash", "-c", missing_script], capture_output=True, text=True, check=False, timeout=60
    )
    assert proc_missing.returncode == 0, proc_missing.stderr
    assert "i9_module_not_loaded" in proc_missing.stderr
    assert "empty process module source" in proc_missing.stderr
    assert (runtime_missing_fd / "fixture-repo" / commit / ".published-source.json").is_file()

    runtime_broken = tmp_path / "runtime-broken-source"
    read_fd, write_fd = os.pipe()
    os.write(write_fd, b"def broken(:\n")
    os.close(write_fd)
    recorded: list[Path] = []
    real_rename = os.rename

    def capture_rename(src, dst):
        recorded.append(Path(src))
        return real_rename(src, dst)

    monkeypatch.setattr(published_source.os, "rename", capture_rename)
    try:
        rc = published_source._cli(
            [
                "materialize",
                "--repo",
                str(repo),
                "--name",
                "fixture-repo",
                "--commit",
                commit,
                "--root",
                str(runtime_broken),
                "--process-module-fd",
                str(read_fd),
            ]
        )
    finally:
        monkeypatch.setattr(published_source.os, "rename", real_rename)
    assert rc == 0
    captured = capsys.readouterr()
    assert "i9_module_not_loaded" in captured.err
    assert "SyntaxError" in captured.err
    assert recorded and re.fullmatch(
        rf"\.staging-{commit}-nowitness-[0-9a-f]{{12}}", recorded[0].name
    )
    assert (runtime_broken / "fixture-repo" / commit / ".published-source.json").is_file()


def test_prune_removes_no_snapshot_or_blob_before_n1(tmp_path, capsys):
    runtime = tmp_path / "runtime"
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    repo_dir = runtime / "opencode-companion"
    snapshot = repo_dir / ("c" * 40)
    _write_manifest(snapshot, commit="c" * 40, tree="d" * 40, checkout=checkout)
    payload = snapshot / "payload.txt"
    payload.write_text("snapshot content\n", encoding="utf-8")
    old_time = 946684800.0
    for path in (snapshot / ".published-source.json", payload):
        os.utime(path, (old_time, old_time))

    blob_oid = "ab" + "e" * 38
    blob_bucket = runtime / "blobs" / "ab"
    blob_bucket.mkdir(parents=True)
    blob_file = blob_bucket / f"{blob_oid}.0644"
    blob_file.write_bytes(b"blob content\n")
    os.utime(blob_file, (old_time, old_time))
    temporary_blob = blob_bucket / ".tmp-unfinished-blob"
    temporary_blob.write_bytes(b"Unfinished blob bytes\n")

    before_entries = sorted(str(path.relative_to(runtime)) for path in runtime.rglob("*"))
    store = published_source.SourceStore(
        repositories={"opencode-companion": checkout},
        root=runtime,
        process_module=None,
    )
    result = store.prune(apply=True)
    assert result["removed"] == 0
    assert result["already_gone"] == 0
    assert snapshot.is_dir() and payload.is_file() and blob_file.is_file()
    by_path = {entry["path"]: entry for entry in result["folders"]}
    assert by_path[str(snapshot)] == {
        "path": str(snapshot),
        "kind": "snapshot",
        "fact": "kept · no use record",
        "action": "kept",
    }
    assert by_path[str(blob_file)] == {
        "path": str(blob_file),
        "kind": "blob",
        "fact": "kept · no use record",
        "action": "kept",
    }
    assert by_path[str(temporary_blob)]["fact"] == "kept · no use record"
    assert temporary_blob.read_bytes() == b"Unfinished blob bytes\n"
    assert result["kept"] == 3

    rc = published_source._cli(["prune", "--apply", "--root", str(runtime), "--json"])
    assert rc == 0
    cli_result = json.loads(capsys.readouterr().out)
    assert cli_result["ok"] is True
    cli_by_path = {entry["path"]: entry for entry in cli_result["folders"]}
    assert cli_by_path[str(snapshot)]["fact"] == "kept · no use record"
    assert cli_by_path[str(blob_file)]["fact"] == "kept · no use record"
    after_entries = sorted(str(path.relative_to(runtime)) for path in runtime.rglob("*"))
    assert after_entries == before_entries
    assert snapshot.is_dir() and blob_file.is_file()


def test_no_status_file_lock_or_time_window(tmp_path, monkeypatch):
    source = _published_source_text()
    removed_tokens = (
        "_touch_manifest",
        "PRUNE_LOCK_NAME",
        ".prune.lock",
        "fcntl",
        "flock",
        "PRUNE_STATUS_NAME",
        "status.json",
        "runtime-prune",
        "_write_json_atomic",
        "_read_json_dict",
        "_default_prune_state_dir",
        "PRUNE_MAX_AGE_SECONDS",
        "ORPHAN_STAGING_AGE_SECONDS",
        "WORKTREE_SEAL_MIN_AGE_SECONDS",
        "time.time",
        "before_rename_hook",
        "after_rename_hook",
        "ignore_errors=True",
        "_default_opencode_config",
    )
    for token in removed_tokens:
        assert token not in source, f"removed prune mechanism still present: {token}"

    repo = tmp_path / "gitrepo"
    commit = _init_repo(repo, {"payload.txt": "manifest touch test\n"})
    runtime_materialize = tmp_path / "runtime-materialize"
    store = published_source.SourceStore(
        repositories={"fixture-repo": repo},
        root=runtime_materialize,
        process_module=None,
    )
    store.materialize("fixture-repo", commit)
    manifest_path = runtime_materialize / "fixture-repo" / commit / ".published-source.json"
    fixed_mtime = 1_000_000_000_000_000_000
    os.utime(manifest_path, ns=(fixed_mtime, fixed_mtime))
    assert store.materialized_root("fixture-repo", commit) is not None
    assert manifest_path.stat().st_mtime_ns == fixed_mtime
    store.materialize("fixture-repo", commit)
    assert manifest_path.stat().st_mtime_ns == fixed_mtime

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    runtime = tmp_path / "runtime"
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    repo_dir = runtime / "opencode-companion"
    snapshot = repo_dir / ("f" * 40)
    snapshot.mkdir(parents=True)
    old_time = 946684800.0
    os.utime(snapshot, (old_time, old_time))
    boot = "99999999-8888-7777-6666-555555555555"
    gone = _staging_folder(repo_dir, "f" * 40, 123, 456, boot, "f" * 12)
    before_entries = sorted(str(path.relative_to(runtime)) for path in runtime.rglob("*"))
    oracle = _StagingOracle({123: "gone"})
    prune_store = published_source.SourceStore(
        repositories={"opencode-companion": checkout},
        root=runtime,
        process_module=oracle,
    )
    result = prune_store.prune(apply=True)
    assert result["removed"] == 1
    assert not gone.exists()
    assert snapshot.is_dir()
    assert not (runtime / ".prune.lock").exists()
    assert not (fake_home / ".local").exists()
    assert list(fake_home.iterdir()) == []
    after_entries = sorted(str(path.relative_to(runtime)) for path in runtime.rglob("*"))
    assert after_entries == [entry for entry in before_entries if not entry.startswith(str(gone.relative_to(runtime)))]
    by_path = {entry["path"]: entry for entry in result["folders"]}
    assert by_path[str(snapshot)]["fact"] == "kept · no use record"


def test_no_host_or_app_probe_or_env_socket(tmp_path, monkeypatch):
    source = _published_source_text()
    removed_tokens = (
        "_default_host_health_probe",
        "_default_app_status_probe",
        "OC_CLAUDE_HOST_SOCKET",
        "127.0.0.1:9911",
        "127.0.0.1:8505",
        "urlopen",
        "urllib.request",
        "claude_headless",
        "_check_partner_gate",
        "PRUNE_LATCH_NAME",
        "partners-latched.json",
        "S11_3_HOST_CAPABILITY",
        "S11_4_APP_COMMIT",
        "_commit_contains_ancestor",
        "_default_seal_ledger_reader",
        "oc_seal_ledger",
        "host_health_probe",
        "app_status_probe",
        "app_commit_check",
    )
    for token in removed_tokens:
        assert token not in source, f"removed host/app probe or gate still present: {token}"

    sentinel = tmp_path / "claude-host-socket-sentinel"
    sentinel.write_text("untouched\n", encoding="utf-8")
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(sentinel))
    fake_home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(fake_home))
    runtime = tmp_path / "runtime"
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    repo_dir = runtime / "opencode-companion"
    repo_dir.mkdir(parents=True)
    boot = "not-the-current-boot-id"
    staging = _staging_folder(repo_dir, "e" * 40, 999999, 1, boot, "e" * 12)
    store = published_source.SourceStore(
        repositories={"opencode-companion": checkout},
        root=runtime,
    )
    result = store.prune(apply=True)
    assert result["removed"] == 1
    assert not staging.exists()
    assert sentinel.read_text(encoding="utf-8") == "untouched\n"
    assert not fake_home.exists()


def test_status_reads_bound_commit_or_refuses(tmp_path):
    commit = "0123456789abcdef0123456789abcdef01234567"
    tree = "89abcdef0123456789abcdef0123456789abcdef"
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    snapshot = tmp_path / "snapshot"
    script = _install_snapshot_script(snapshot)
    manifest = _write_manifest(
        snapshot,
        mode="published",
        commit=commit,
        tree=tree,
        checkout=checkout,
    )

    json_proc = _run_status(script, "--json", cwd=tmp_path)
    assert json_proc.returncode == 0, json_proc.stderr
    assert json.loads(json_proc.stdout) == {
        "ok": True,
        "mode": "published",
        "repository": "opencode-companion",
        "commit": commit,
        "tree": tree,
        "root": str(snapshot.resolve()),
        "checkout": str(checkout.resolve()),
    }
    assert manifest["commit"] == commit

    plain_proc = _run_status(script, cwd=tmp_path)
    assert plain_proc.returncode == 0, plain_proc.stderr
    assert plain_proc.stdout.strip() == commit
    assert re.fullmatch(r"[0-9a-f]{40}", plain_proc.stdout.strip())

    absent = tmp_path / "unbound"
    absent_script = _install_snapshot_script(absent)
    absent_proc = _run_status(absent_script, "--json", cwd=tmp_path)
    assert absent_proc.returncode == 1
    assert "manifest_invalid" in absent_proc.stderr
    assert "No published-source manifest" in absent_proc.stderr

    malformed = tmp_path / "malformed"
    malformed_script = _install_snapshot_script(malformed)
    malformed.mkdir(parents=True, exist_ok=True)
    (malformed / ".published-source.json").write_text("{not json\n", encoding="utf-8")
    malformed_proc = _run_status(malformed_script, "--json", cwd=tmp_path)
    assert malformed_proc.returncode == 1
    assert "manifest_invalid" in malformed_proc.stderr

    wrong_schema = tmp_path / "wrong-schema"
    wrong_schema_script = _install_snapshot_script(wrong_schema)
    wrong_schema.mkdir(parents=True, exist_ok=True)
    (wrong_schema / ".published-source.json").write_text(
        json.dumps({"schema": 2, "repository": "opencode-companion"}) + "\n",
        encoding="utf-8",
    )
    wrong_schema_proc = _run_status(wrong_schema_script, "--json", cwd=tmp_path)
    assert wrong_schema_proc.returncode == 1
    assert "manifest_invalid" in wrong_schema_proc.stderr

    local = tmp_path / "checkout-local"
    local_script = _install_snapshot_script(local)
    _write_manifest(local, mode="checkout_local", commit=commit, tree=tree, checkout=checkout)
    local_proc = _run_status(local_script, "--json", cwd=tmp_path)
    assert local_proc.returncode == 1
    assert "manifest_invalid" in local_proc.stderr
    assert "not published" in local_proc.stderr


def test_write_checkout_local_manifest_null_pair_and_latest_published_root(tmp_path: Path) -> None:
    """Published-source owner writes null-pair checkout_local manifests only outside .git, keeps published strict, and guards latest_published_root."""
    # 1. Refuses any directory containing .git (both primary checkout .git dir and linked worktree .git file).
    git_dir_root = tmp_path / "primary-checkout"
    (git_dir_root / ".git").mkdir(parents=True)
    with pytest.raises(published_source.SourceError) as dir_exc:
        published_source.write_checkout_local_manifest(git_dir_root, checkout=git_dir_root)
    assert dir_exc.value.code == "manifest_invalid"
    assert not (git_dir_root / ".published-source.json").exists()

    git_file_root = tmp_path / "linked-worktree"
    git_file_root.mkdir(parents=True)
    (git_file_root / ".git").write_text("gitdir: /tmp/fake-gitdir\n", encoding="utf-8")
    with pytest.raises(published_source.SourceError) as file_exc:
        published_source.write_checkout_local_manifest(git_file_root, checkout=git_dir_root)
    assert file_exc.value.code == "manifest_invalid"
    assert not (git_file_root / ".published-source.json").exists()

    # 2. Writes schema-1 checkout_local manifest with paired null commit/tree into an isolated non-.git dir.
    stage = tmp_path / "isolated-candidate"
    written = published_source.write_checkout_local_manifest(stage, checkout=git_dir_root)
    assert written == {
        "schema": 1,
        "repository": "opencode-companion",
        "remote": "origin",
        "branch": "main",
        "commit": None,
        "tree": None,
        "root": str(stage.resolve()),
        "checkout": str(git_dir_root.resolve()),
        "mode": "checkout_local",
    }
    (stage / "plugins").mkdir(parents=True)
    (stage / "plugins" / "source-context.ts").write_text("// stub\n", encoding="utf-8")
    assert published_source.identity_from_file(stage / "plugins" / "source-context.ts") == written

    # 3. source_entry.sh --read-mode prints checkout_local (exit 0) for null-pair checkout_local, and fails closed (exit 2) for published with null commit/tree.
    stage_scripts = stage / "scripts"
    stage_scripts.mkdir(parents=True)
    shutil.copy2(PUBLISHED_SOURCE_PATH, stage_scripts / "published_source.py")
    shutil.copy2(SOURCE_ENTRY_PATH, stage_scripts / "source_entry.sh")
    mode_proc = subprocess.run(
        ["/bin/bash", str(stage_scripts / "source_entry.sh"), "--read-mode"],
        capture_output=True, text=True, check=False, timeout=20,
    )
    assert mode_proc.returncode == 0, mode_proc.stderr
    assert mode_proc.stdout.strip() == "checkout_local"

    # 4. published_source.py status still refuses the null-pair checkout_local manifest.
    status_proc = _run_status(stage_scripts / "published_source.py", "--json", cwd=tmp_path)
    assert status_proc.returncode == 1
    assert "manifest_invalid" in status_proc.stderr

    # 5. latest_published_root ignores mode="checkout_local" and falls through to the local checkout root walk (never deriving a runtime store root).
    (stage_scripts / "oc.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    assert published_source.latest_published_root(stage_scripts / "published_source.py") == stage.resolve()

    # 6. Validation keeps mode="published" strict (40-hex required) and rejects mixed null/hash on checkout_local.
    pub_null = {**written, "mode": "published"}
    assert published_source._validate_manifest_dict(pub_null, stage) is None
    assert published_source._validate_manifest_dict({**written, "commit": "a" * 40, "tree": None}, stage) is None
    assert published_source._validate_manifest_dict({**written, "commit": None, "tree": "b" * 40}, stage) is None

    bad_pub = tmp_path / "bad-published-null"
    bad_pub_scripts = bad_pub / "scripts"
    bad_pub_scripts.mkdir(parents=True)
    shutil.copy2(PUBLISHED_SOURCE_PATH, bad_pub_scripts / "published_source.py")
    shutil.copy2(SOURCE_ENTRY_PATH, bad_pub_scripts / "source_entry.sh")
    (bad_pub / ".published-source.json").write_text(
        json.dumps({**pub_null, "root": str(bad_pub.resolve())}), encoding="utf-8",
    )
    bad_mode_proc = subprocess.run(
        ["/bin/bash", str(bad_pub_scripts / "source_entry.sh"), "--read-mode"],
        capture_output=True, text=True, check=False, timeout=20,
    )
    assert bad_mode_proc.returncode == 2
