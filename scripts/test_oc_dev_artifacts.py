"""Only private listed roots and the seal fake: no live paths, Workflowy or Library."""
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_dev_artifacts as dev
import oc_seal
from test_oc_seal import CORE, env, index, reply, root_note  # shared isolated seal daemon/runner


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


def test_rows_preserve_missing_releases_and_do_not_classify_empty_list_prose():
    rows = dev.listed_roots("# List\n- `/tmp/opencode/a` · receipt · at seal\n"
                            "/tmp/opencode/b · another program · handed on to [ap:OTHER1]\n"
                            "/tmp/opencode/c · audit · after Dan's review\n"
                            "/tmp/opencode/d\nnone created\n")
    assert [dev.release_status(row)[0] for row in rows] == ["due", "handed_on", "kept", "kept", "kept"]
    assert rows[-2] == {"path": "/tmp/opencode/d", "need": "", "release": ""}
    assert rows[-1] == {"path": "none created", "need": "", "release": ""}
    assert dev.listed_roots("# No roots\n\n```\n") == []


def test_path_spellings_and_relative_root():
    assert dev.local_path("C:\\tmp\\program\\lab") == Path("/mnt/c/tmp/program/lab")
    assert dev.remove_root("relative/path")[0] == "failed"


@pytest.mark.parametrize("release,status", [
    ("at seal", "due"),
    ("keep", "kept"),
    ("handed on to [ap:OTHER1]", "handed_on"),
])
def test_fixed_release_values(release, status):
    outcome, detail = dev.release_status({"need": "receipt", "release": release})
    assert outcome == status and release in detail


@pytest.mark.parametrize("release,status", [
    ("2026-12-04", "due"), ("2026-12-05", "due"), ("2026-12-06", "kept"),
])
def test_calendar_release_date_boundary(monkeypatch, release, status):
    class FixedDate(dev.date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 5)

    monkeypatch.setattr(dev, "date", FixedDate)
    assert dev.release_status({"need": "receipt", "release": release}) == (
        status, ("release date not reached: " if status == "kept" else "") + release)


@pytest.mark.parametrize("release", [
    "", "seal", "now", "released", "after seal", "when the owning program is sealed",
    "upon program seal", "until sealing", "at the program's seal", "at seal.", "At seal",
    " at seal", "at seal ", "KEEP", "after 2000-01-01", "on 2000-01-01",
    "20000101", "2000-W01-1", "2000-1-01", "2000-02-30", "0000-01-01",
    "handed on", "handed-on to [ap:OTHER1]", "handed on to another program",
    "handed on to [ap:]", "handed on to [ap:other1]", "handed on to [ap:OTHER-1]",
    "handed on to [ap:OTHER1] after review", "after Dan's review",
])
def test_unreadable_release_is_kept_without_phrase_matching(release):
    assert dev.release_status({"need": "receipt", "release": release}) == (
        "kept", "release not readable: " + release)


def test_missing_release_key_is_kept():
    assert dev.release_status({"need": "receipt"}) == ("kept", "release not readable: ")


def test_need_prose_never_decides_release_or_handoff():
    assert dev.release_status({"need": "handed on to [ap:OTHER1]", "release": "at seal"}) == (
        "due", "at seal")
    assert dev.release_status({"need": "at seal or now", "release": ""}) == (
        "kept", "release not readable: ")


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


@pytest.mark.parametrize("suffix,release", [
    ("", ""), (" · receipt", ""), (" · receipt · ", ""), (" · receipt · after seal", "after seal"),
])
def test_seal_keeps_and_reports_missing_empty_and_unreadable_releases(
        env, tmp_path, capsys, monkeypatch, suffix, release):
    root = lab(tmp_path)
    register(env, str(root) + suffix)
    monkeypatch.setattr(dev, "remove_root", lambda *a, **k: pytest.fail("A kept root reached deletion"))
    assert env.run() == 0
    result = reply(capsys)
    row, = result["development_artifacts"]["paths"]
    detail = "release not readable: " + release
    assert row["status"] == "kept" and row["release"] == release and row["detail"] == detail
    assert root.exists() and result["development_artifacts"]["status"] == "accounted"
    assert any(f"{root} · kept · {detail}" in line for line in result["notes"])
    assert f"`{root}` · kept · {detail}" in env.wf.nodes[result["seal"]]["note"]
    assert result["ok"] and result["refusal"] is None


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


@pytest.mark.parametrize("release,status", [
    ("handed on to [ap:OTHER1]", "handed_on"), ("", "kept"), ("after seal", "kept"),
    ("keep", "kept"), ("2999-01-01", "kept"),
])
def test_parent_release_never_overrides_retained_child(env, tmp_path, capsys, release, status):
    root = lab(tmp_path)
    child = lab(root, "shared")
    register(env, f"{root} · lab · at seal", f"{child} · live job · {release}")
    assert env.run() == 0
    result = reply(capsys)
    assert [p["status"] for p in result["development_artifacts"]["paths"]] == ["kept", status]
    assert child.exists()


@pytest.fixture
def clone(repo, tmp_path, request):
    # Only the Windows-spelling cases need DrvFs; keep seal/socket fixtures on
    # pytest's short base. A symlink back to an ext4 clone would not exercise it.
    form = getattr(request.node, 'callspec', None)
    if form is not None and form.params.get('form') in ('windows', 'windows_upper'):
        temporary = tempfile.TemporaryDirectory(prefix='oc-dev-artifacts-',
            dir=os.environ.get('OC_TEST_DRIVE_ROOT', '/mnt/c/tmp'))
        request.addfinalizer(temporary.cleanup)
        tmp_path = Path(temporary.name)
        assert re.fullmatch(r'/mnt/[a-z]/.+', str(tmp_path.resolve()))
    root = lab(tmp_path)
    path = root / "clone"
    git(root, "clone", str(repo), str(path))
    git(path, "config", "user.email", "test@example.invalid")
    git(path, "config", "user.name", "Test")
    return path


def evidence(path, **changes):
    return {"roots": [dev.path_key(path.parent)], "shared": [], "live": [], "mapped": set(),
            "checked": {dev.path_key(path)}, **changes}


@pytest.mark.parametrize("container", [False, True])
def test_qualifying_clone_removed_or_previewed_without_requiring_upstream(clone, container):
    git(clone, "branch", "--unset-upstream")
    git(clone, "branch", "another-local-branch")
    target = clone.parent if container else clone
    before = (clone / ".git/index").read_bytes(), (clone / ".git/index").stat().st_mtime_ns
    clones = []
    assert dev.remove_root(str(target), dry_run=True, evidence=evidence(clone), clones=clones)[0] == "would_remove"
    assert clones[0]["status"] == "would_remove"
    assert ((clone / ".git/index").read_bytes(), (clone / ".git/index").stat().st_mtime_ns) == before
    clones = []
    result = dev.remove_root(str(target), evidence=evidence(clone), clones=clones)
    assert result[0] == "removed", result
    assert clones[0]["status"] == "removed" and not target.exists()


@pytest.mark.parametrize("condition,reason", [
    ("unlisted", "outside this program"), ("no_evidence", "not established"),
    ("unknown", "not established"), ("shared", "shared with unsealed"),
    ("shared_parent", "shared with unsealed"), ("live", "live session"),
    ("live_child", "live session"), ("primary_container", "directly under __repos"),
    ("map", "named by a Project Map"), ("worktrees", "registered worktrees"),
    ("modified", "dirty clone"), ("staged", "dirty clone"), ("untracked", "dirty clone"),
    ("stash", "has a stash"), ("branch", "not on any remote"),
    ("detached", "not on any remote"), ("reflog", "not on any remote"),
    ("new_clone", "appeared after"),
])
def test_each_failed_clone_condition_keeps_entire_root(clone, tmp_path, monkeypatch, condition, reason):
    proof = evidence(clone)
    if condition == "unlisted":
        proof["roots"] = [dev.path_key(tmp_path / "other")]
    elif condition == "no_evidence":
        proof = None
    elif condition == "unknown":
        proof["error"] = "program lists unavailable"
    elif condition in ("shared", "shared_parent"):
        proof["shared"] = [(dev.path_key(clone if condition == "shared" else clone.parent), "[ap:OTHER1]")]
    elif condition in ("live", "live_child"):
        proof["live"] = [(dev.path_key(clone if condition == "live" else clone / "src"), "ses_live")]
    elif condition == "primary_container":
        monkeypatch.setattr(dev, "REPOS_ROOT", clone.parent)
    elif condition == "map":
        proof["mapped"] = {dev.path_key(clone)}
    elif condition == "worktrees":
        git(clone, "worktree", "add", "--detach", str(tmp_path / "linked"))
    elif condition in ("modified", "staged", "untracked"):
        (clone / ("new-file" if condition == "untracked" else "source")).write_text("unfinished")
        if condition == "staged":
            git(clone, "add", "source")
    elif condition == "stash":
        # Private fixture ref/reflog, not git stash: workers never touch the shared stash stack.
        git(clone, "update-ref", "--create-reflog", "-m", "fixture stash", "refs/stash", "HEAD")
    elif condition in ("branch", "detached", "reflog"):
        git(clone, "checkout", "--detach" if condition == "detached" else "-b", *([] if condition == "detached" else ["unpublished"]))
        git(clone, "commit", "--allow-empty", "-m", "local-only")
        if condition == "branch":
            git(clone, "checkout", "main")
        elif condition == "reflog":
            git(clone, "reset", "--hard", "origin/main")
    elif condition == "new_clone":
        proof["checked"] = set()
    clones = []
    status, detail = dev.remove_root(str(clone.parent), evidence=proof, clones=clones)
    assert status == "failed" and reason in detail
    assert clone.exists() and (clone.parent / "receipt.txt").exists()
    assert clones[0]["path"] == str(clone) and clones[0]["status"] == "kept"
    assert reason in clones[0]["detail"]


def test_every_clone_is_accounted_even_when_one_prevents_parent_removal(clone):
    second = clone.parent / "second"
    git(clone.parent, "clone", str(clone), str(second))
    (clone / "unfinished").write_text("not committed")
    proof = evidence(clone, checked={dev.path_key(clone), dev.path_key(second)})
    clones = []
    assert dev.remove_root(str(clone.parent), evidence=proof, clones=clones)[0] == "failed"
    assert {r["path"] for r in clones} == {str(clone), str(second)}
    assert all(r["status"] == "kept" and "enclosing root kept" in r["detail"] for r in clones)


def room_now(env):
    """A real Room over this fake daemon as it is NOW: Room's inventory carries ``env.state['known']``, its records read
    the current nodes and seal index, and a fresh program read answers for every AP-cored node."""
    from engine.meta import Meta
    from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
    from engine.room import Room
    import oc_common
    import oc_seal_ledger
    from fixtures.w1_fixtures import T0, make_meta_store
    records = MemoryRecords()
    for handle, node in env.wf.nodes.items():
        core = oc_common.ap_core(node.get("name") or "") or oc_common.ap_core(handle)
        if not core:
            continue
        records.roots[f"[ap:{core}]"] = {"id": handle, "name": node["name"], "note": node["note"],
                                         "registry": [], "children": []}
    records.seals = {f"[ap:{core}]": entry for core, entry in oc_seal_ledger.read().items()}
    store = make_meta_store(programs=[
        {"handle": f"[ap:{core}]", "kind": "quick", "status": "running", "records": {}}
        for core in sorted(env.state.get("known", []))])
    meta = Meta(store, None, feeds={"records": records, "claude": MemoryClaude(),
                                    "opencode": MemoryOpenCode(), "journal": MemoryJournal()},
                clock=lambda: T0)
    return Room.over(store, meta=meta, clock=lambda: T0)


@pytest.fixture
def clone_env(env, monkeypatch):
    """Exercise actual evidence loading against the seal fake; never real Workflowy/hosts/Library."""
    from engine.room import Room
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: room_now(env)))
    monkeypatch.setattr(dev, "live_directories", lambda: env.state.get("live", []))
    original = env.wf.call
    calls = []

    async def call(family, verb, params):
        calls.append((family, verb, params))
        if (family, verb) == ("anchor", "dock.list"):
            assert params == {"detail": "full", "favorites_only": False, "include_local": True, "include_archives": True}
            return json.dumps({"success": True, "docks": [
                {"name": h + " " + n["name"], "description": n["note"]} for h, n in env.wf.nodes.items()
                if n["parent"] is None and not n["archived"]]})
        if (family, verb) == ("system", "config.get"):
            if env.state.get("evidence_error"):
                raise RuntimeError(env.state["evidence_error"])
            return json.dumps({"project_maps_location": "[ap:MAPS00]"})
        if (family, verb) == ("node", "search"):
            assert params["root_handle"] == "[ap:MAPS00]" and params["include_completed"]
            count = int(bool(re.search(params["query"], env.state.get("map_text", ""),
                                       0 if params["case_sensitive"] else re.I)))
            return f"Pagination: offset=0; returned_matches={count}; has_more=false; next_offset=null."
        return await original(family, verb, params)

    monkeypatch.setattr(env.wf, "call", call)
    return SimpleNamespace(**vars(env), calls=calls)


@pytest.mark.parametrize("via", ["manager", "app:phone", "app:desktop"])
def test_seal_removes_qualifying_clone_and_accounts_for_it(clone_env, clone, capsys, via):
    register(clone_env, f"{clone.parent} · clone lab · at seal")
    args = oc_seal.parser().parse_args([CORE, "--via", via, "--authority", "Dan: seal it", "--json"])
    assert clone_env.guarded(args) == 0
    result = reply(capsys)
    row = result["development_artifacts"]["paths"][0]
    assert row["status"] == "removed" and row["clones"][0]["status"] == "removed"
    assert not clone.exists()
    assert f"Clone `{clone}` · removed" in clone_env.wf.nodes[result["seal"]]["note"]


@pytest.mark.parametrize("claim", ["exact", "parent", "alias"])
@pytest.mark.parametrize("sealed", [False, True])
def test_other_program_claims_are_read_not_inferred_from_release(clone_env, clone, tmp_path, capsys, claim, sealed):
    import oc_seal_ledger
    other = clone_env.wf.add("[ap:OTHER1]", "Other program", root_note())
    path = clone if claim != "parent" else clone.parent
    if claim == "alias":
        path = tmp_path / "alias"
        path.symlink_to(clone, target_is_directory=True)
    clone_env.wf.add("[ap:OTHDEV]", dev.LIST_NAME, f"{path} · another lab · released", parent=other)
    if sealed:
        oc_seal_ledger.append("OTHER1", 1, "[ap:OTHSEA]", "oc_seal")
    register(clone_env, f"{clone.parent} · lab · at seal")
    assert clone_env.run() == 0
    result = reply(capsys)
    row = result["development_artifacts"]["paths"][0]
    assert row["status"] == ("removed" if sealed else "failed")
    assert clone.exists() is not sealed
    if not sealed:
        assert "OTHER1" in row["clones"][0]["detail"]
        assert "state: sealed" in clone_env.wf.nodes[result["seal"]]["note"]


def test_archived_unsealed_claim_found_through_library(clone_env, clone, capsys):
    other = clone_env.wf.add("[ap:OTHER1]", "Archived program", root_note(), archived=True)
    clone_env.wf.add("[ap:OTHDEV]", dev.LIST_NAME, str(clone), parent=other, archived=True)
    clone_env.state["known"] = {"OTHER1"}
    register(clone_env, f"{clone.parent} · lab · at seal")
    assert clone_env.run() == 0
    row = reply(capsys)["development_artifacts"]["paths"][0]
    assert row["status"] == "failed" and "OTHER1" in row["clones"][0]["detail"] and clone.exists()


@pytest.mark.parametrize("condition", ["live", "map", "unavailable"])
def test_external_clone_condition_keeps_then_repeat_seal_retries(clone_env, clone, capsys, condition):
    register(clone_env, f"{clone.parent} · lab · at seal")
    if condition == "live":
        clone_env.state["live"] = [(dev.path_key(clone / "src"), "cc-live")]
    elif condition == "map":
        clone_env.state["map_text"] = f"Repository: `{clone}`"
    else:
        clone_env.state["evidence_error"] = "Project Maps unreadable"
    assert clone_env.run() == 0
    first = reply(capsys)
    row = first["development_artifacts"]["paths"][0]
    assert row["status"] == "failed" and row["clones"][0]["status"] == "kept" and clone.exists()
    assert f"Clone `{clone}` · kept" in clone_env.wf.nodes[first["seal"]]["note"]
    clone_env.state.update(live=[], map_text="", evidence_error=None)
    assert clone_env.run() == 0
    second = reply(capsys)
    assert second["result"] == "already_sealed" and second["seal"] == first["seal"]
    assert second["development_artifacts"]["paths"][0]["clones"][0]["status"] == "removed"
    assert not clone.exists() and "capture" not in second["writes"]


def test_clone_dry_run_and_retained_clone_accounts(clone_env, clone, capsys):
    listed = register(clone_env, f"{clone.parent} · lab · at seal")
    assert clone_env.manager("--dry-run") == 0
    assert "would remove" in capsys.readouterr().out
    assert not clone_env.wf.writes and clone.exists()
    clone_env.wf.nodes[listed]["note"] = f"{clone.parent} · lab · after review"
    assert clone_env.run() == 0
    result = reply(capsys)
    assert result["development_artifacts"]["paths"][0]["clones"][0]["status"] == "kept"
    assert f"Clone `{clone}` · kept" in clone_env.wf.nodes[result["seal"]]["note"]


def test_live_directories_reads_current_runners_and_all_claude_pages(monkeypatch, tmp_path):
    import oc_client
    import oc_claude
    monkeypatch.setattr(oc_client, "oc_sessions", lambda: [
        {"id": "ses_live", "directory": str(tmp_path / "oc")},
        {"id": "ses_idle", "directory": str(tmp_path / "historical")}])
    monkeypatch.setattr(oc_client, "oc_status", lambda: (True, {"ses_live": "busy"}))
    calls = []

    def call(method, **params):
        calls.append(params)
        assert method == "list" and not params.get("all") and params.get("paged") is True  # never every record
        assert params.get("live") is True and params["summary"] and params["wait"] is False
        if params["cursor"] is None:
            return {"records": [{"execution_id": "cc-gone", "owner": "gone", "state": "exited"}],
                    "has_more": True, "cursor": "next"}
        return {"records": [{"execution_id": "cc-live", "owner": "host", "state": "ready",
                             "cwd": str(tmp_path / "claude")},
                            {"execution_id": "cc-recovery", "owner": "gone", "state": "exited",
                             "pending_recovery": {"scheduled": True}, "cwd": str(tmp_path / "recovery")}],
                "has_more": False, "cursor": None}

    monkeypatch.setattr(oc_claude, "connect", lambda **kw: SimpleNamespace(call=call))
    assert dev.live_directories() == [(dev.path_key(tmp_path / "oc"), "ses_live"),
                                      (dev.path_key(tmp_path / "claude"), "cc-live"),
                                      (dev.path_key(tmp_path / "recovery"), "cc-recovery")]
    assert len(calls) == 2


def test_live_directory_inventory_failure_is_not_empty(monkeypatch):
    import oc_client
    monkeypatch.setattr(oc_client, "oc_sessions", lambda: [])
    monkeypatch.setattr(oc_client, "oc_status", lambda: (False, {}))
    with pytest.raises(ValueError, match="unavailable"):
        dev.live_directories()


@pytest.mark.parametrize("form", ["windows", "windows_upper", "trailing_slash", "subpath", "similar_name"])
def test_project_map_paths_are_exact_and_accept_windows_spellings(clone_env, clone, capsys, form):
    value = str(clone)
    if form.startswith("windows"):
        physical = clone.resolve()
        drive = re.fullmatch(r'/mnt/([a-z])/(.+)', str(physical))
        assert drive is not None, 'Windows spelling needs a physical drive-backed clone'
        value = drive[1].upper() + ":\\" + drive[2].replace("/", "\\")
        if form == "windows_upper":
            value = value.upper()
        assert dev.disk_path(value).samefile(physical)
        assert dev.path_key(value) == dev.path_key(physical)
    elif form == "trailing_slash":
        value += "/"
    elif form == "subpath":
        value += "/source"
    else:
        value += "-another"
    clone_env.state["map_text"] = f"Repository: `{value}`"
    register(clone_env, f"{clone.parent} · lab · at seal")
    assert clone_env.run() == 0
    row = reply(capsys)["development_artifacts"]["paths"][0]
    protected = form not in ("subpath", "similar_name")
    assert row["clones"][0]["status"] == ("kept" if protected else "removed")
    assert clone.exists() is protected
    if form.startswith("windows"):
        # An unrelated removal error must not masquerade as a Project Map match.
        assert "named by a Project Map" in row["clones"][0]["detail"]


def test_completed_other_program_artifact_list_still_claims_clone(clone_env, clone, capsys):
    other = clone_env.wf.add("[ap:OTHER1]", "Other program", root_note())
    child = clone_env.wf.add("[ap:OTHDEV]", dev.LIST_NAME, str(clone), parent=other)
    clone_env.wf.nodes[child]["completed"] = True  # same witness in either scry transport
    register(clone_env, f"{clone.parent} · lab · at seal")
    assert clone_env.run() == 0
    row = reply(capsys)["development_artifacts"]["paths"][0]
    assert row["clones"][0]["status"] == "kept" and "OTHER1" in row["clones"][0]["detail"]


def test_clone_evidence_reads_room_programs_and_never_needs_known_cores(clone_env):
    """W1-F2 residual: the deleted oc_seal_status.known_cores() is not revived; the evidence's program inventory is
    Room's paginated read, and the clone tests in this file read it through no known_cores patch at all."""
    import asyncio
    import oc_seal_status
    assert hasattr(oc_seal_status, 'known_cores') is False
    assert asyncio.run(oc_seal_status.program_cores()) == set(clone_env.state.get('known', []))
