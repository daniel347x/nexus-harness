"""Only private listed roots and the seal fake: no live paths, Workflowy or Library."""
import subprocess
from pathlib import Path

import pytest

import oc_dev_artifacts as dev
import oc_seal
from test_oc_seal import CORE, env, index, reply  # shared isolated seal daemon/runner


def lab(tmp_path, name="lab"):
    path = tmp_path / name
    path.mkdir()
    (path / "receipt.txt").write_text("private evidence")
    return path


def register(env, *lines):
    return env.wf.add("[ap:DEVEL1]", dev.LIST_NAME, "\n".join(lines), parent=env.root)


def test_removal_absent_and_literal_not_globbed(tmp_path):
    path = lab(tmp_path)
    assert dev.remove_root(str(path))[0] == "removed"
    assert not path.exists()
    assert dev.remove_root(str(path))[0] == "already_gone"
    other = lab(tmp_path, "other")
    assert dev.remove_root(str(tmp_path / "oth*"))[0] == "already_gone"
    assert other.exists()


def test_dry_run_and_symlinks_never_followed(tmp_path):
    outside = lab(tmp_path, "outside")
    root = lab(tmp_path)
    (root / "link").symlink_to(outside, target_is_directory=True)
    assert dev.remove_root(str(root), dry_run=True)[0] == "would_remove" and root.exists()
    assert dev.remove_root(str(root))[0] == "removed" and outside.exists()
    alias = tmp_path / "alias"
    alias.symlink_to(outside, target_is_directory=True)
    assert dev.remove_root(str(alias / "receipt.txt"))[0] == "failed"
    assert dev.remove_root(str(alias))[0] == "removed" and outside.exists()


@pytest.mark.parametrize("path", ["/", "/home", "/root", str(Path.home()), "/mnt/c", "/tmp", "/tmp/opencode",
                                "/mnt/c/tmp", "C:\\tmp", "C:\\TMP", "C:\\Users\\danie", "/home/someone",
                                "/var/tmp", "/var/cache", "C:\\Windows\\Temp", "C:\\Users\\userx\\AppData\\Local\\Temp",
                                str(Path.home() / ".cache"), str(Path.home() / ".cache/wnmt-tests"),
                                "/mnt/e/__daniel347x/__Dan_Root/__repos"])
def test_protected_roots_refused(path):
    status, detail = dev.remove_root(path)
    assert status == "failed" and "protected root" in detail


def test_rows_handoff_later_date_and_default_release():
    rows = dev.listed_roots("# List\n- `/tmp/opencode/a` · receipt · at seal\n"
                            "/tmp/opencode/b · another program · handed on to [ap:OTHER1]\n"
                            "/tmp/opencode/c · audit · after Dan's review\n"
                            "/tmp/opencode/d\nnone created\n")
    assert [dev.release_status(row)[0] for row in rows] == ["due", "handed_on", "kept", "due"]
    assert dev.release_status({"need": "receipt", "release": "2000-01-01"})[0] == "due"
    assert dev.release_status({"need": "receipt", "release": "2999-01-01"})[0] == "kept"
    assert dev.local_path("C:\\tmp\\program\\lab") == Path("/mnt/c/tmp/program/lab")
    assert dev.remove_root("relative/path")[0] == "failed"
    for release in ("after seal", "when the owning program is sealed", "upon program seal", "until sealing"):
        assert dev.release_status({"need": "receipt", "release": release})[0] == "due"


def test_non_directory_root_not_limited_to_regular_files(tmp_path, monkeypatch):
    path = tmp_path / "pipe"
    path.write_text("a non-directory root")
    # DrvFs cannot create FIFOs; model their is_file=False without another temp home.
    monkeypatch.setattr(Path, "is_file", lambda self: False)
    assert dev.remove_root(str(path))[0] == "removed" and not path.exists()


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True,
                          timeout=30).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    primary = tmp_path / "primary"
    primary.mkdir()
    git(primary, "init", "-b", "main")
    git(primary, "config", "user.email", "test@example.invalid")
    git(primary, "config", "user.name", "Test")
    (primary / "source").write_text("base\n")
    git(primary, "add", "source")
    git(primary, "commit", "-m", "base")
    return primary


def test_primary_checkout_and_parent_refused(repo):
    assert dev.remove_root(str(repo))[0] == "failed"
    assert dev.remove_root(str(repo.parent))[0] == "failed"
    assert dev.remove_root(str(repo / ".git"))[0] == "failed"
    assert (repo / "source").exists()


def test_git_worktree_clean_merged_removed_dirty_and_unmerged_kept(repo, tmp_path):
    worktree = tmp_path / "wt"
    git(repo, "worktree", "add", "-b", "job", str(worktree))
    (worktree / "source").write_text("unfinished\n")
    status, detail = dev.remove_root(str(worktree))
    assert status == "failed" and "dirty worktree kept" in detail
    git(worktree, "add", "source")
    git(worktree, "commit", "-m", "job")
    status, detail = dev.remove_root(str(worktree))
    assert status == "failed" and "unmerged worktree kept" in detail
    git(repo, "merge", "--ff-only", "job")
    (worktree / "source").touch()  # clean bytes, stale stat cache: status must not rewrite the index
    index_path = Path(git(worktree, "rev-parse", "--git-path", "index"))
    before = index_path.read_bytes(), index_path.stat().st_mtime_ns
    assert dev.remove_root(str(worktree), dry_run=True)[0] == "would_remove" and worktree.exists()
    assert (index_path.read_bytes(), index_path.stat().st_mtime_ns) == before
    assert dev.remove_root(str(worktree))[0] == "removed" and not worktree.exists()
    assert str(worktree) not in git(repo, "worktree", "list", "--porcelain")


def test_container_cannot_rmtree_a_dirty_worktree(repo, tmp_path):
    root = lab(tmp_path)
    worktree = root / "wt"
    git(repo, "worktree", "add", "-b", "job", str(worktree))
    (worktree / "source").write_text("unfinished\n")
    assert dev.remove_root(str(root))[0] == "failed" and (root / "receipt.txt").exists()


def test_container_removes_merged_worktree_through_git(repo, tmp_path):
    root = lab(tmp_path)
    worktree = root / "wt"
    git(repo, "worktree", "add", "-b", "job", str(worktree))
    assert dev.remove_root(str(root))[0] == "removed" and not root.exists()
    assert str(worktree) not in git(repo, "worktree", "list", "--porcelain")


@pytest.mark.parametrize("via", ["manager", "app:phone", "app:desktop"])
def test_seal_routes_remove_and_record_every_outcome(env, tmp_path, capsys, via):
    root = lab(tmp_path)
    absent = tmp_path / "absent"
    handed = lab(tmp_path, "handed")
    later = lab(tmp_path, "later")
    register(env, f"{root} · audit receipt · at seal", f"{absent} · obsolete receipt · at seal",
             f"{handed} · continuing test · handed on to [ap:OTHER1]", f"{later} · audit · after Dan's review")
    args = oc_seal.parser().parse_args([CORE, "--via", via, "--authority", "Dan: seal it", "--json"])
    assert env.guarded(args) == 0
    result = reply(capsys)
    report = result["development_artifacts"]
    assert report["status"] == "accounted"
    assert [r["status"] for r in report["paths"]] == ["removed", "already_gone", "handed_on", "kept"]
    assert not root.exists() and handed.exists() and later.exists()
    note = env.wf.nodes[result["seal"]]["note"]
    assert f"`{root}` · removed" in note and f"`{handed}` · handed on" in note
    if via.startswith("app:"):
        assert "Unlisted worktrees were not assessed" in note
    assert result["writes"][-1] == "development_artifacts_account"
    assert index()["seal"] == result["seal"] and "state: sealed" in note


def test_failure_stays_sealed_and_repeat_retries_without_capture(env, tmp_path, capsys, monkeypatch):
    root = lab(tmp_path)
    register(env, f"{root} · receipt · at seal")
    real = dev.shutil.rmtree
    monkeypatch.setattr(dev.shutil, "rmtree", lambda p: (_ for _ in ()).throw(OSError("locked")))
    assert env.run() == 0
    first = reply(capsys)
    assert first["development_artifacts"]["paths"][0]["status"] == "failed" and root.exists()
    assert "state: sealed" in env.wf.nodes[first["seal"]]["note"] and index()["seal"] == first["seal"]
    monkeypatch.setattr(dev.shutil, "rmtree", real)
    assert env.run() == 0
    second = reply(capsys)
    assert second["result"] == "already_sealed" and second["seal"] == first["seal"]
    assert second["development_artifacts"]["paths"][0]["status"] == "removed" and not root.exists()
    assert "capture" not in second["writes"] and env.state["archives"] == [CORE]
    assert "· failed · locked" in env.wf.nodes[first["seal"]]["note"]  # preceding account retained


def test_dry_run_new_finish_reseal_and_already_sealed(env, tmp_path, capsys):
    root = lab(tmp_path)
    register(env, f"{root} · receipt · at seal")
    assert env.manager("--dry-run") == 0
    assert "would remove" in capsys.readouterr().out and root.exists() and not env.wf.writes
    env.wf.fail["capture"] = [("lost_after", None)]
    assert env.run() == 1
    capsys.readouterr()
    before = list(env.wf.writes)
    assert env.manager("--dry-run") == 0
    assert "would remove" in capsys.readouterr().out and root.exists() and env.wf.writes == before
    assert env.run() == 0  # Finish reaches the same hook
    result = reply(capsys)
    assert result["result"] == "finished" and not root.exists()
    root = lab(tmp_path)
    before = list(env.wf.writes)
    assert env.manager("--dry-run") == 0
    assert "would remove" in capsys.readouterr().out and root.exists() and env.wf.writes == before
    assert env.run("--reopen") == 0
    capsys.readouterr()
    before = list(env.wf.writes)
    assert env.manager("--dry-run") == 0
    assert "would remove" in capsys.readouterr().out and root.exists() and env.wf.writes == before
    assert env.run() == 0
    assert reply(capsys)["result"] == "resealed" and not root.exists()


def test_quiescence_protects_repeat_and_running_seal(env, tmp_path, capsys):
    assert env.run() == 0
    result = reply(capsys)
    root = lab(tmp_path)
    register(env, f"{root} · live test · at seal")
    env.state["quiet"] = (False, [], ["worker still running"])
    assert env.run() == 0
    again = reply(capsys)
    assert again["result"] == "already_sealed" and root.exists()
    assert again["development_artifacts"]["paths"][0]["status"] == "failed"
    assert "state: sealed" in env.wf.nodes[result["seal"]]["note"]


def test_missing_list_unaccounted_no_guess_and_account_failure_reported(env, tmp_path, capsys):
    unrelated = lab(tmp_path)
    assert env.run() == 0
    result = reply(capsys)
    assert result["development_artifacts"]["status"] == "unaccounted" and unrelated.exists()
    register(env, f"{unrelated} · receipt · at seal")
    env.wf.fail["edit"] = [("error", "account blocked")]
    assert env.run() == 0
    result = reply(capsys)
    assert result["development_artifacts"]["status"] == "failed"
    assert any("cleanup account write failed" in w for w in result["warnings"])
    assert not unrelated.exists() and index()["seal"] == result["seal"]


def test_parent_release_never_overrides_listed_child_handoff(env, tmp_path, capsys):
    root = lab(tmp_path)
    child = lab(root, "shared")
    register(env, f"{root} · lab · at seal", f"{child} · live job · handed on to [ap:OTHER1]")
    assert env.run() == 0
    result = reply(capsys)
    assert [p["status"] for p in result["development_artifacts"]["paths"]] == ["kept", "handed_on"]
    assert child.exists()
