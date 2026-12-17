"""The snapshot's advisory 🌳 Git worktrees section, against a throwaway repository: offline, nothing removed."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_sessions as S


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def commit(cwd, name, text):
    (Path(cwd) / name).write_text(text)
    git(cwd, "add", name)
    git(cwd, "commit", "-q", "-m", f"add {name}")


@pytest.fixture
def repos(tmp_path, monkeypatch):
    """root/proj (main) with five linked worktrees: landed+clean, landed+dirty, unique work, rebased, detached."""
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@t")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@t")
    p = tmp_path / "proj"
    p.mkdir()
    git(p, "init", "-q", "-b", "main")
    commit(p, "a.txt", "a\n")
    wt = {k: tmp_path / f"proj-wt-{k}" for k in ("landed", "dirty", "unique", "rebased", "detached")}
    git(p, "worktree", "add", "-q", "-b", "landed", str(wt["landed"]))
    git(p, "worktree", "add", "-q", "-b", "dirty", str(wt["dirty"]))
    (wt["dirty"] / "scratch.txt").write_text("x\n")
    git(p, "worktree", "add", "-q", "-b", "unique", str(wt["unique"]))
    commit(wt["unique"], "u.txt", "u\n")
    git(p, "worktree", "add", "-q", "-b", "rebased", str(wt["rebased"]))
    commit(wt["rebased"], "r.txt", "r\n")
    commit(p, "m.txt", "m\n")                                      # main moves on, then takes r.txt by cherry-pick
    rsha = subprocess.run(["git", "-C", str(wt["rebased"]), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    git(p, "cherry-pick", rsha)
    git(p, "worktree", "add", "-q", "--detach", str(wt["detached"]), "main")
    return tmp_path, wt


def by_branch(rows):
    return {r["branch"].split()[0] if r["branch"].startswith("detached") else r["branch"]: r for r in rows}


def test_rows_classify_each_worktree(repos):
    root, wt = repos
    recorded = str(wt["dirty"])
    rows = S.worktree_rows(
        repos=("proj",),
        root=str(root),
        dev_roots={recorded: {"program": "[ap:PROG01]", "session_id": "ses_owner1"}},
    )
    assert len(rows) == 5                                          # the primary checkout is never a row
    r = by_branch(rows)
    assert r["landed"]["landed"] == "in main" and r["landed"]["dirty"] == "clean"
    assert r["landed"]["command"] == f'git -C "{root}/proj" worktree remove "{wt["landed"]}"'
    assert r["landed"]["owner"] == "not recorded"                  # unrecorded owner is never guessed
    assert r["dirty"]["in_main"] and r["dirty"]["dirty"] == "1 untracked path(s)" and r["dirty"]["command"] is None
    assert r["dirty"]["owner"] == "[ap:PROG01] · session `ses_owner1`"
    assert r["unique"]["landed"] == "not in main: 1 unique commit(s)" and r["unique"]["command"] is None
    assert r["rebased"]["landed"].startswith("in main by patch") and r["rebased"]["command"]
    assert r["detached"]["in_main"] and r["detached"]["command"]


def test_advisory_only_nothing_removed(repos):
    root, wt = repos
    rows = S.worktree_rows(repos=("proj",), root=str(root))
    tree = S.worktrees_tree(rows)
    assert all(p.is_dir() for p in wt.values())                     # shown, never removed
    assert tree["name"] == "🌳 Git worktrees · 5 linked · 3 landed and clean"
    assert "never removed by this script" in tree["note"]
    assert tree["note"].count("worktree remove") == 3               # the three removal commands
    assert set(S.etchable(tree)) == {"name", "note"}
    assert S.worktrees_tree([]) is None


def test_prunable_checkout_gets_no_command(repos):
    root, wt = repos
    (wt["landed"] / ".git").unlink()                                # a half-removed checkout: git calls it prunable
    r = by_branch(S.worktree_rows(repos=("proj",), root=str(root)))
    assert r["landed"]["dirty"].startswith("prunable") and r["landed"]["command"] is None


def test_missing_repo_is_reported_not_fatal(tmp_path):
    with pytest.raises(S.GitCommandError, match="nope: git worktree list failed"):
        S.worktree_rows(repos=("nope",), root=str(tmp_path))


def test_parse_worktree_list():
    text = ("worktree /r/p\nHEAD aaa\nbranch refs/heads/main\n\n"
            "worktree /r/p-wt\nHEAD bbb\ndetached\nlocked busy\n\n"
            "worktree /r/p-x\nHEAD ccc\nbranch refs/heads/exp/x\nprunable gitdir file points to non-existent location\n")
    ws = S.parse_worktree_list(text)
    assert [w["worktree"] for w in ws] == ["/r/p", "/r/p-wt", "/r/p-x"]
    assert ws[1]["branch"] is None and "detached" in ws[1] and ws[1]["locked"] == "busy"
    assert ws[2]["branch"] == "exp/x" and "prunable" in ws[2]


def test_worktree_rows_reads_room_dev_roots(repos, tmp_path):
    import os
    from engine.dev_roots import schema as dev_roots_schema
    from engine.room import Room
    from engine.state import schema as state_schema
    from engine.store import Store

    root, wt = repos
    store = Store.open(tmp_path / "wt-room.sqlite3", create=True)
    try:
        state_schema.ensure(store)
        dev_roots_schema.ensure(store)
        with store.write("dev_roots") as tx:
            tx.execute(
                "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at) "
                "VALUES (?, '[ap:PROG01]', 'worktree', ?, 'active', 'ses_owner', '2026-12-15T00:00:00Z')",
                (os.path.realpath(wt["dirty"]), os.path.realpath(root / "proj")),
            )
            tx.execute(
                "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at, removed_at, removed_by) "
                "VALUES (?, '[ap:PROG02]', 'worktree', ?, 'removed', 'ses_old', '2026-12-15T00:00:00Z', '2026-12-15T01:00:00Z', 'ses_old')",
                (os.path.realpath(wt["landed"]), os.path.realpath(root / "proj")),
            )

        rows = S.worktree_rows(repos=("proj",), root=str(root), room=Room.over(store))
        r = by_branch(rows)
        assert r["dirty"]["owner"] == "[ap:PROG01] · by ses_owner"
        assert r["landed"]["owner"] == "not recorded"  # removed row is not active ownership
        assert r["unique"]["owner"] == "not recorded"

        class _FailRoom:
            def dev_roots(self, **_kwargs):
                return {"ok": False, "code": "unknown_coverage", "error": {"message": "missing table"}}

        with pytest.raises(S.SessionsReadError, match="Room.dev_roots"):
            S.worktree_rows(repos=("proj",), root=str(root), room=_FailRoom())
    finally:
        store.close()
