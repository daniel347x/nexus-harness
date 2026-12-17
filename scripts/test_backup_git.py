"""Git-native Group K capture, concurrent Git activity, and self-contained restore proofs."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backup import engine, vault
from test_backup_engine import _make_engine_fixture, _ports


def test_git_read_runs_without_per_command_timeout(tmp_path, monkeypatch):
    """WO-4: _git_read delegates to _run_capture without any independent command_timeout budget."""
    cat, *_ = _make_engine_fixture(tmp_path, with_git=True)
    calls = []

    def capture(argv, env, cwd):
        calls.append((list(argv), Path(cwd)))
        return 0, b"captured\n", b""

    monkeypatch.setattr(engine, "_run_capture", capture)
    assert engine._git_read(cat, {}, tmp_path, "pack-objects", "--all", "pack") == b"captured\n"
    assert engine._git_read(cat, {}, tmp_path, "status") == b"captured\n"
    assert [argv[-1] for argv, _ in calls] == ["pack", "status"]


def _git(repo: Path, *args: str, gitdir: Path | None = None) -> str:
    options = [f"--git-dir={gitdir}"] if gitdir else []
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.hooksPath=/dev/null", *options, "-C", str(repo), *args],
        capture_output=True, text=True, check=True, timeout=30,
    )
    return result.stdout.rstrip("\n")


def _snapshot(cat, tmp_path, *, config=None, earlier=None):
    folder = tmp_path / "snapshot"
    folder.mkdir()
    raw = dict(cat.groups["K"].raw, **(config or {}))
    entry = engine.pack_git_group(cat, "K", raw, folder, vault.zones(cat), earlier or {})
    assert not entry.get("missed_repositories"), entry
    assert len(entry["repositories"]) == 1
    packed = entry["packed"][0]
    engine._check_git_archive(cat, raw, folder / packed["file"], vault.zones(cat)["git-check"], packed)
    return folder, entry


def test_git_commit_fetch_and_index_replacement_do_not_race_object_capture(tmp_path, monkeypatch):
    cat, *_ = _make_engine_fixture(tmp_path, with_git=True)
    repo = tmp_path / "repos/demo"
    _git(repo, "pack-refs", "--all")
    transient = ["FETCH_HEAD", "COMMIT_EDITMSG", "MERGE_MSG", "ORIG_HEAD"]
    for name in transient:
        (repo / ".git" / name).write_text("before\n")
    original_members = engine._git_admin_members
    original_read = engine._git_read
    seen = {}

    def replace_metadata(source, **kwargs):
        members = original_members(source, **kwargs)
        if not kwargs.get("objects") and not seen.get("metadata"):
            seen["metadata"] = True
            (repo / "during.txt").write_text("committed during metadata capture\n")
            _git(repo, "add", "during.txt")
            _git(repo, "commit", "-qm", "During metadata capture")
            for name in transient:
                (repo / ".git" / name).write_text("changed before staging\n")
        return members

    def move_ref_after_read(cat, raw, cwd, *args, **kwargs):
        result = original_read(cat, raw, cwd, *args, **kwargs)
        if cwd == repo and args[0] == "for-each-ref" and not seen.get("refs"):
            seen["refs"] = _git(repo, "rev-parse", "HEAD")
            (repo / "after.txt").write_text("committed after the pinned ref read\n")
            _git(repo, "add", "after.txt")
            _git(repo, "commit", "-qm", "After the pinned ref read")
            for name in transient:
                (repo / ".git" / name).write_text("changed after the ref read\n")
        return result

    monkeypatch.setattr(engine, "_git_admin_members", replace_metadata)
    monkeypatch.setattr(engine, "_git_read", move_ref_after_read)
    folder, entry = _snapshot(cat, tmp_path)
    assert seen["metadata"] and seen["refs"]
    assert entry["repositories"][str(repo)]["attempts"] == 1
    dest = tmp_path / "restored"
    vault.restore_git_group(folder, entry, dest, "demo")
    assert _git(dest, "rev-parse", "refs/heads/main", gitdir=dest / "git") == seen["refs"]
    assert seen["refs"] != _git(repo, "rev-parse", "HEAD")
    assert _git(dest, "show", "refs/heads/main:during.txt", gitdir=dest / "git") == "committed during metadata capture"
    with tarfile.open(folder / entry["packed"][0]["file"], "r:gz") as tar:
        assert not any(Path(name).name in transient for name in tar.getnames())
        assert any(name.endswith(".pack") for name in tar.getnames())
    assert _git(dest, "fsck", "--full", "--no-dangling", gitdir=dest / "git") == ""


@pytest.mark.parametrize("library", [False, True])
def test_git_restore_preserves_reflogs_stash_indexes_detached_worktree_and_overlays(tmp_path, library):
    cat, *_ = _make_engine_fixture(tmp_path, with_git=True)
    repo = tmp_path / "repos/demo"
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "reflog.txt").write_text("reflog-only history\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "Reflog-only commit")
    reflog_commit = _git(repo, "rev-parse", "HEAD")
    _git(repo, "reset", "--hard", base)
    (repo / "README.md").write_text("stashed main\n")
    _git(repo, "stash", "push", "-qm", "Recovery stash")
    stash = _git(repo, "rev-parse", "refs/stash")
    _git(repo, "tag", "-am", "Recovery tag", "recovery-tag")
    _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/main")
    _git(repo, "pack-refs", "--all")

    linked = tmp_path / "repos/linked"
    _git(repo, "worktree", "add", "-q", "--detach", str(linked), base)
    (linked / "detached.txt").write_text("detached history\n")
    _git(linked, "add", ".")
    _git(linked, "commit", "-qm", "Detached worktree commit")
    detached = _git(linked, "rev-parse", "HEAD")
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    private_commit = _git(repo, "commit-tree", tree, "-p", base, "-m", "Private worktree ref only")
    pseudo_commit = _git(repo, "commit-tree", tree, "-p", base, "-m", "Pseudoref only")
    _git(linked, "update-ref", "refs/worktree/kept", private_commit)
    for checkout, label in [(repo, "main"), (linked, "linked")]:
        (checkout / "README.md").write_text(f"staged {label}\n")
        _git(checkout, "add", "README.md")
        _git(checkout, "update-index", "--split-index")
        (checkout / "README.md").write_text(f"working {label}\n")
        (checkout / "untracked.bin").write_bytes(b"\0untracked " + label.encode())
        (checkout / ".gitignore").write_text("ignored.txt\n")
        (checkout / "ignored.txt").write_text(f"ignored {label}\n")
    (repo / ".git/MERGE_HEAD").write_text(pseudo_commit + "\n")
    (repo / ".git/worktrees/linked/COMMIT_EDITMSG").write_text("transient linked message\n")
    hook = repo / ".git/hooks/ORIG_HEAD"
    hook.write_text("#!/bin/sh\nexit 0\n")
    hook.chmod(0o755)
    (repo / ".git/config").chmod(0o600)
    before = {str(p.relative_to(repo)): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in (repo / ".git").rglob("*") if p.is_file()}

    folder, entry = _snapshot(cat, tmp_path, config={
        "include_ignored": library, "capture_witness": library,
    })
    after = {str(p.relative_to(repo)): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in (repo / ".git").rglob("*") if p.is_file()}
    assert before == after, "The capture must not write source Git data"
    if library:
        assert entry["repositories"][str(repo)]["capture"]["source_changed"] is False
    # The source no longer supplies any object, even accidentally through an alternate.
    shutil.rmtree(repo)
    shutil.rmtree(linked)
    dest = tmp_path / "restored"
    restored = vault.restore_git_group(folder, entry, dest, "demo")
    assert restored[str(repo)]["worktrees"] == 2
    gd = dest / "git"
    assert not (gd / "objects/info/alternates").exists()
    assert not any((gd / "refs").glob("backup-capture-*"))
    assert (gd / "hooks/ORIG_HEAD").read_text() == "#!/bin/sh\nexit 0\n"
    assert (gd / "hooks/ORIG_HEAD").stat().st_mode & 0o777 == 0o755
    assert (gd / "config").stat().st_mode & 0o777 == 0o600
    assert _git(dest, "fsck", "--full", "--no-dangling", gitdir=gd) == ""
    assert _git(dest, "rev-parse", "refs/stash", gitdir=gd) == stash
    assert _git(dest, "symbolic-ref", "refs/remotes/origin/HEAD", gitdir=gd) == "refs/heads/main"
    assert _git(dest, "show", f"{reflog_commit}:reflog.txt", gitdir=gd) == "reflog-only history"
    assert _git(dest, "cat-file", "-t", pseudo_commit, gitdir=gd) == "commit"
    assert _git(dest, "show", ":README.md", gitdir=gd) == "staged main"
    linked_admin = gd / "worktrees/linked"
    assert _git(dest, "rev-parse", "HEAD", gitdir=linked_admin) == detached
    assert _git(dest, "rev-parse", "refs/worktree/kept", gitdir=linked_admin) == private_commit
    assert _git(dest, "show", ":README.md", gitdir=linked_admin) == "staged linked"
    manifest = json.loads((dest / "index.json").read_text())
    for record, label in zip(manifest["worktrees"], ["main", "linked"]):
        overlay = dest / record["overlay"]
        assert (overlay / "README.md").read_text() == f"working {label}\n"
        assert (overlay / "untracked.bin").read_bytes() == b"\0untracked " + label.encode()
        assert (overlay / "ignored.txt").exists() is library
    assert not (linked_admin / "COMMIT_EDITMSG").exists()


def test_git_native_pack_materializes_borrowed_objects(tmp_path):
    cat, *_ = _make_engine_fixture(tmp_path, with_git=True)
    repo = tmp_path / "repos/demo"
    pool = tmp_path / "object-pool"
    shutil.copytree(repo / ".git/objects", pool)
    shutil.rmtree(repo / ".git/objects")
    (repo / ".git/objects/info").mkdir(parents=True)
    (repo / ".git/objects/info/alternates").write_text(str(pool) + "\n")
    head = _git(repo, "rev-parse", "HEAD")
    folder, entry = _snapshot(cat, tmp_path)
    shutil.rmtree(pool)
    shutil.rmtree(repo)
    dest = tmp_path / "restored"
    vault.restore_git_group(folder, entry, dest, "demo")
    assert _git(dest, "show", f"{head}:README.md", gitdir=dest / "git") == "hello"
    assert _git(dest, "fsck", "--full", "--no-dangling", gitdir=dest / "git") == ""


def test_git_unborn_repository_and_public_restore_keep_verification(tmp_path):
    cat, *_ = _make_engine_fixture(tmp_path, with_git=True)
    repo = tmp_path / "repos/demo"
    # A separate ordinary clone with no commits must not turn Group K red.
    unborn = tmp_path / "repos/unborn"
    unborn.mkdir()
    _git(unborn, "init", "-q", "-b", "main")
    (unborn / "untracked.txt").write_text("unborn working file\n")
    t0 = datetime(2026, 12, 12, 16, 0, tzinfo=timezone.utc)
    code, receipt = engine.run_tier(cat, "daily", _ports(t0))
    assert code == 0, receipt
    snapshot = next(name for name in receipt["snapshots"] if name.endswith("-git"))
    dest = tmp_path / "public-restore"
    restored = vault.restore_side(cat, "K", snapshot, dest, repository="demo")
    assert restored
    assert _git(dest, "show", "main:README.md", gitdir=dest / "git") == "hello"
    folder = cat.local_root / "snapshots" / snapshot
    entry = json.loads((folder / "receipt.json").read_text())["groups"]["K"]
    unborn_dest = tmp_path / "unborn-restore"
    vault.restore_git_group(folder, entry, unborn_dest, "unborn")
    manifest = json.loads((unborn_dest / "index.json").read_text())
    assert (unborn_dest / manifest["worktrees"][0]["overlay"] / "untracked.txt").read_text() == "unborn working file\n"
    archive = folder / entry["repositories"][str(repo)]["file"]
    archive.write_bytes(archive.read_bytes() + b"corruption")
    with pytest.raises(vault.SnapshotError, match="checksum|SHA|sha256"):
        vault.restore_git_group(folder, entry, tmp_path / "bad-restore", "demo")


def test_git_single_attempt_keeps_two_consecutive_miss_alarm_and_last_good_pin(tmp_path, monkeypatch):
    cat, *_ = _make_engine_fixture(tmp_path, with_git=True)
    t0 = datetime(2026, 12, 12, 16, 0, tzinfo=timezone.utc)
    code, first = engine.run_tier(cat, "daily", _ports(t0))
    assert code == 0, first
    last_good = next(name for name in first["snapshots"] if name.endswith("-git"))
    calls = []

    def fail_once(*args, **kwargs):
        calls.append(args[2])
        raise vault.SnapshotError("Injected missing Git object")

    monkeypatch.setattr(engine, "_pack_git_repository", fail_once)
    code_one, miss_one = engine.run_tier(cat, "daily", _ports(t0 + timedelta(days=1)))
    assert code_one == 0, miss_one
    assert len(calls) == 1
    assert (cat.local_root / "snapshots" / last_good).is_dir()
    code_two, miss_two = engine.run_tier(cat, "daily", _ports(t0 + timedelta(days=2)))
    assert code_two == 1, miss_two
    assert len(calls) == 2
    assert "2 consecutive" in json.dumps(miss_two)
    assert (cat.local_root / "snapshots" / last_good).is_dir()
