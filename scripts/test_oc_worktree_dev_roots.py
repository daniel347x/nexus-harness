"""Unit 7 checkpoint 7i-c C1 tests for oc_worktree and oc_dev_artifacts over dev_roots (Design §3.9.10).

Every test uses isolated tmp_path stores and temporary git repos/worktrees/clones.
Most use synthetic /proc trees; the wrapper-chain proofs use real /proc with
disposable processes — zero live engine store, zero production git worktrees,
zero live Claude host socket, and zero Workflowy calls.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
from typing import Any

import pytest

from engine.dev_roots import schema as dev_roots_schema
from engine.identity import INIT_CGROUP_NS
from engine.mark import schema as mark_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
import oc_dev_artifacts as DA
import oc_worktree as WT


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )


def _commit(cwd: Path, rel: str, text: str, msg: str = "commit") -> None:
    target = cwd / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    _git(cwd, "add", rel)
    _git(cwd, "commit", "-q", "-m", msg)


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    mark_schema.ensure(store)
    dev_roots_schema.ensure(store)
    return store


def _seed_program(store: Store, pid: str, *, lifecycle: str = "open", sealed_at: float | None = None) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (
                id, kind, title, started_at, started_by, excluded_families,
                paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                notes_ap, skyview, brief, project_map
            ) VALUES (
                ?, 'full', 'Demo', 100.0, 'ses_primary', NULL,
                NULL, NULL, NULL, NULL, NULL, NULL,
                ?, ?, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL
            )""",
            (pid, lifecycle, sealed_at),
        )


def _seed_session(
    store: Store,
    sid: str,
    *,
    program: str | None = None,
    seat: str | None = None,
    holds_seat: int = 0,
    close_requested_at: float | None = None,
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, close_requested_at, close_requested_by,
                engine_session_id, program_kind, transcript_path, run_dir, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, 'opencode', ?, NULL, NULL, 'worker',
                'm', NULL, NULL, NULL,
                NULL, NULL, NULL, NULL, NULL,
                NULL, NULL, ?, NULL, ?, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, ?, NULL,
                NULL, ?, NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (sid, program, seat, holds_seat, close_requested_at, "program" if program else None),
        )


def _make_repo_world(tmp_path: Path) -> dict[str, Path]:
    repos_root = tmp_path / "repos"
    scratch_root = repos_root / "oc-scratch"
    scratch_root.mkdir(parents=True)

    origin = tmp_path / "origin.git"
    origin.mkdir()
    _git(origin, "init", "-q", "--bare", "-b", "main")

    primary = repos_root / "proj"
    primary.mkdir()
    _git(primary, "init", "-q", "-b", "main")
    _commit(primary, "README.md", "hello\n", "init")
    _git(primary, "remote", "add", "origin", str(origin))
    _git(primary, "push", "-q", "-u", "origin", "main")

    proc_root = tmp_path / "fake-proc"
    proc_root.mkdir()
    return {
        "repos_root": repos_root,
        "scratch_root": scratch_root,
        "origin": origin,
        "primary": primary,
        "proc_root": proc_root,
    }


def _add_fake_proc(
    proc_root: Path,
    pid: int,
    *,
    cwd: str | Path | None = None,
    cmdline: bytes = b"sleep\x0060\x00",
    stat_state: str = "S",
    ppid: int = 1,
    comm: str = "proc",
) -> Path:
    pid_dir = proc_root / str(pid)
    pid_dir.mkdir(parents=True, exist_ok=True)
    (pid_dir / "stat").write_text(f"{pid} ({comm}) {stat_state} {ppid} 1 1 0 -1 0\n", encoding="ascii")
    (pid_dir / "cmdline").write_bytes(cmdline)
    if cwd is not None:
        cwd_link = pid_dir / "cwd"
        if cwd_link.is_symlink() or cwd_link.exists():
            cwd_link.unlink()
        os.symlink(str(cwd), cwd_link)
    return pid_dir


def _remove_via_live_wrapper_chain(tmp_path: Path, worktree: Path) -> dict[str, Any]:
    """Keep two path-naming bash ancestors alive while the production owner removes."""
    remover = tmp_path / "remove.py"
    remover.write_text(
        textwrap.dedent(
            """\
            import json
            from pathlib import Path
            import sys
            from engine.store import Store
            import oc_worktree as WT

            store = Store.open(Path(sys.argv[1]))
            try:
                try:
                    result = WT.remove(
                        sys.argv[2],
                        store=store,
                        env={"OPENCODE_SESSION_ID": "ses_creator"},
                    )
                except WT.WorktreeRefused as error:
                    result = {"ok": False, "code": error.code, "message": error.message}
                print(json.dumps(result))
            finally:
                store.close()
            """
        ),
        encoding="utf-8",
    )
    outer = tmp_path / "outer.sh"
    inner = tmp_path / "inner.sh"
    outer.write_text('bash "$@" &\nchild=$!\nwait "$child"\n', encoding="utf-8")
    inner.write_text('"$@" &\nchild=$!\nwait "$child"\n', encoding="utf-8")
    result = subprocess.run(
        [
            "bash", str(outer), str(inner), sys.executable, str(remover),
            str(tmp_path / "engine.sqlite3"), str(worktree),
        ],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent)},
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return json.loads(result.stdout)


@pytest.mark.exclusive
def test_worktree_remove_live_wrapper_chain(tmp_path: Path) -> None:
    world = _make_repo_world(tmp_path)
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:PROG01]")
        _seed_session(store, "ses_creator", program="[ap:PROG01]")
        worktree = world["scratch_root"] / "wrapper-worktree"
        WT.add(
            "[ap:PROG01]", str(world["primary"]), str(worktree),
            git_args=("-b", "wrapper-proof", "origin/main"),
            store=store, env={"OPENCODE_SESSION_ID": "ses_creator"},
        )

        result = _remove_via_live_wrapper_chain(tmp_path, worktree)
        print("Wrapper-chain removal:", result)
        assert result["ok"] is True, result
        assert not worktree.exists()
        row = Room.over(store).dev_roots(root_path=str(worktree))["items"][0]
        assert row["state"] == "removed"
        assert row["removed_by"] == "ses_creator"
    finally:
        store.close()


@pytest.mark.exclusive
def test_worktree_remove_live_other_holder(tmp_path: Path) -> None:
    world = _make_repo_world(tmp_path)
    store = _open_store(tmp_path)
    holder = None
    try:
        _seed_program(store, "[ap:PROG01]")
        _seed_session(store, "ses_creator", program="[ap:PROG01]")
        worktree = world["scratch_root"] / "held-worktree"
        WT.add(
            "[ap:PROG01]", str(world["primary"]), str(worktree),
            git_args=("-b", "holder-proof", "origin/main"),
            store=store, env={"OPENCODE_SESSION_ID": "ses_creator"},
        )

        # This separate bash is not an ancestor of the remover.
        # Its read blocks on our pipe, so readiness proves it remains live.
        holder = subprocess.Popen(
            ["bash", "-c", "printf 'ready\\n'; read -r _", "holder", str(worktree / "README.md")],
            cwd=tmp_path,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert holder.stdout is not None and holder.stdout.readline() == "ready\n"
        result = _remove_via_live_wrapper_chain(tmp_path, worktree)
        print("Other holder removal:", result)
        assert result["ok"] is False, result
        assert result["code"] == "proc_cmdline_in_use"
        assert f"pid {holder.pid}:" in result["message"]
        assert worktree.is_dir()
        row = Room.over(store).dev_roots(root_path=str(worktree))["items"][0]
        assert row["state"] == "active"

        assert holder.stdin is not None
        holder.stdin.write("release\n")
        holder.stdin.close()
        assert holder.wait(timeout=10) == 0
        result = _remove_via_live_wrapper_chain(tmp_path, worktree)
        print("After the exact holder exits:", result)
        assert result["ok"] is True, result
        assert not worktree.exists()
        row = Room.over(store).dev_roots(root_path=str(worktree))["items"][0]
        assert row["state"] == "removed"
    finally:
        if holder is not None:
            if holder.poll() is None:
                holder.terminate()
                holder.wait(timeout=10)
            if holder.stdin is not None:
                holder.stdin.close()
            if holder.stdout is not None:
                holder.stdout.close()
        store.close()


@pytest.mark.parametrize(
    ("holder", "expected_code", "expected_pid"),
    [
        ("none", "", None),
        ("self cwd", "proc_cwd_in_use", 40),
        ("ancestor cwd", "proc_cwd_in_use", 20),
        ("child cmdline", "proc_cmdline_in_use", 50),
        ("sibling cmdline", "proc_cmdline_in_use", 60),
    ],
)
def test_proc_ancestry_exempts_only_cmdline(
    tmp_path: Path, holder: str, expected_code: str, expected_pid: int | None,
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    proc_root = tmp_path / "proc"
    for pid, ppid in ((40, 30), (30, 20), (20, 0)):
        _add_fake_proc(
            proc_root, pid, ppid=ppid, cwd=tmp_path,
            cmdline=f"bash\x00{root}\x00".encode(),
            comm="wrapper ) with (spaces)",
        )
    if holder in ("self cwd", "ancestor cwd"):
        assert expected_pid is not None
        _add_fake_proc(proc_root, expected_pid, cwd=root, ppid=30 if expected_pid == 40 else 0)
    elif holder in ("child cmdline", "sibling cmdline"):
        assert expected_pid is not None
        _add_fake_proc(
            proc_root, expected_pid, ppid=40 if holder == "child cmdline" else 30,
            cwd=tmp_path, cmdline=f"bash\x00{root}/file\x00".encode(),
        )

    ok, code, message, unreadable = DA.check_proc_in_use(
        str(root), proc_root=proc_root, self_pid=40,
    )
    assert ok is (expected_code == "")
    assert code == expected_code
    assert unreadable == 0
    if expected_pid is not None:
        assert f"pid {expected_pid}:" in message


def test_proc_ancestry_stops_at_unreadable_link_without_double_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    proc_root = tmp_path / "proc"
    for pid, ppid in ((10, 20), (20, 30), (30, 0)):
        _add_fake_proc(
            proc_root, pid, ppid=ppid, cwd=tmp_path,
            cmdline=f"bash\x00{root}\x00".encode(),
        )
    real_read_text = Path.read_text

    def read_stat(path: Path, *args: Any, **kwargs: Any) -> str:
        if path == proc_root / "20" / "stat":
            raise PermissionError(13, "Permission denied", str(path))
        return real_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_stat)
    ok, code, message, unreadable = DA.check_proc_in_use(
        str(root), proc_root=proc_root, self_pid=10,
    )
    assert ok is False and code == "proc_cmdline_in_use"
    assert "pid 30:" in message
    assert unreadable == 1


def test_worktree_add_and_remove_lifecycle_authorization_and_proc_checks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _make_repo_world(tmp_path)
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:PROG01]", lifecycle="open")
        _seed_session(store, "ses_creator", program="[ap:PROG01]")
        _seed_session(store, "ses_lead", program="[ap:PROG01]", seat="program:[ap:PROG01]", holds_seat=1)
        _seed_session(store, "ses_primary", seat="role:primary", holds_seat=1)
        _seed_session(store, "ses_other", program="[ap:PROG01]")

        wt1 = world["scratch_root"] / "wt-1"
        env_creator = {"OPENCODE_SESSION_ID": "ses_creator"}

        # Unattested caller refused.
        with pytest.raises(WT.WorktreeRefused) as unauth:
            WT.add("[ap:PROG01]", str(world["primary"]), str(wt1), store=store, env={})
        assert unauth.value.code == "no_identity"
        assert not wt1.exists()

        # Add succeeds and records active dev_roots row with canonical paths.
        fixed_t1 = datetime(2026, 12, 15, 18, 0, 0, tzinfo=timezone.utc)
        added = WT.add(
            "[ap:PROG01]",
            str(world["primary"]),
            str(wt1),
            git_args=("--", "-b", "feat/wt1", "origin/main"),
            store=store,
            env=env_creator,
            now_fn=lambda: fixed_t1,
        )
        assert added["ok"] is True
        assert added["kind"] == "worktree"
        assert added["state"] == "active"
        assert added["root_path"] == os.path.realpath(wt1)
        assert added["repo_path"] == os.path.realpath(world["primary"])
        assert added["created_by"] == "ses_creator"
        assert wt1.is_dir()

        room = Room.over(store)
        row = room.dev_roots(root_path=os.path.realpath(wt1))["items"][0]
        assert row["program"] == "[ap:PROG01]"
        assert row["state"] == "active"

        # Duplicate active path refused before running git.
        with pytest.raises(WT.WorktreeRefused) as dup:
            WT.add("[ap:PROG01]", str(world["primary"]), str(wt1), store=store, env=env_creator)
        assert dup.value.code == "already_recorded"

        # Linked worktree rejected as --repo.
        with pytest.raises(WT.WorktreeRefused) as bad_repo:
            WT.add("[ap:PROG01]", str(wt1), str(world["scratch_root"] / "wt-nested"), store=store, env=env_creator)
        assert bad_repo.value.code == "invalid_repo"

        # Unauthorized caller cannot remove.
        with pytest.raises(WT.WorktreeRefused) as bad_caller:
            WT.remove(str(wt1), store=store, env={"OPENCODE_SESSION_ID": "ses_other"}, proc_root=world["proc_root"])
        assert bad_caller.value.code == "unauthorized_caller"
        assert wt1.is_dir()

        # Dirty / untracked file holds removal.
        (wt1 / "untracked.txt").write_text("temp\n", encoding="utf-8")
        with pytest.raises(WT.WorktreeRefused) as dirty:
            WT.remove(str(wt1), store=store, env=env_creator, proc_root=world["proc_root"])
        assert dirty.value.code == "git_untracked"
        (wt1 / "untracked.txt").unlink()

        # Stash holds removal.
        (wt1 / "README.md").write_text("changed\n", encoding="utf-8")
        _git(wt1, "stash", "push", "-q", "-m", "wip")
        with pytest.raises(WT.WorktreeRefused) as stashed:
            WT.remove(str(wt1), store=store, env=env_creator, proc_root=world["proc_root"])
        assert stashed.value.code == "git_stash_present"
        _git(wt1, "stash", "drop", "-q")

        # Live /proc cwd match holds removal (including self PID cwd!).
        _add_fake_proc(world["proc_root"], 4001, cwd=wt1, cmdline=b"bash\x00")
        with pytest.raises(WT.WorktreeRefused) as cwd_busy:
            WT.remove(str(wt1), store=store, env=env_creator, proc_root=world["proc_root"], self_pid=4001)
        assert cwd_busy.value.code == "proc_cwd_in_use"
        # Self PID cmdline referencing wt1 does NOT self-block once cwd is outside wt1!
        _add_fake_proc(
            world["proc_root"],
            4001,
            cwd=tmp_path,
            cmdline=f"python3\x00oc_worktree.py\x00remove\x00--path\x00{wt1}\x00".encode(),
        )
        # Other PID cmdline referencing wt1 DOES hold removal.
        _add_fake_proc(world["proc_root"], 4002, cwd=tmp_path, cmdline=f"rg\x00foo\x00{wt1}/README.md\x00".encode())
        with pytest.raises(WT.WorktreeRefused) as cmd_busy:
            WT.remove(str(wt1), store=store, env=env_creator, proc_root=world["proc_root"], self_pid=4001)
        assert cmd_busy.value.code == "proc_cmdline_in_use"

        # Zombie PID with matching cmdline/cwd is skipped (OS fact Z).
        _add_fake_proc(world["proc_root"], 4002, cwd=wt1, cmdline=f"rg\x00{wt1}\x00".encode(), stat_state="Z")

        # Unreadable /proc root itself still holds fail-closed as proc_unreadable!
        with pytest.raises(WT.WorktreeRefused) as missing_proc:
            WT.remove(str(wt1), store=store, env=env_creator, proc_root=tmp_path / "no-such-proc", self_pid=4001)
        assert missing_proc.value.code == "proc_unreadable"

        # Desk D-744 rev 1: simulated EACCES on a live own-UID /proc/<pid>/cwd does NOT hold
        # when no positive match exists, counts proc_unreadable == 1 honestly, and NEVER aborts
        # scanning later PIDs for positive cwd/cmdline matches!
        _add_fake_proc(world["proc_root"], 4003, cwd=tmp_path, cmdline=b"gpg-agent\x00--supervised\x00")
        real_readlink = os.readlink

        def eacces_readlink(p: Any, *a: Any, **kw: Any) -> str:
            if str(p).endswith("/4003/cwd"):
                raise PermissionError(13, "Permission denied", str(p))
            return real_readlink(p, *a, **kw)

        monkeypatch.setattr(os, "readlink", eacces_readlink)
        # Positive readable cwd on later PID 4004 still holds alongside EACCES PID 4003.
        _add_fake_proc(world["proc_root"], 4004, cwd=wt1, cmdline=b"bash\x00")
        with pytest.raises(WT.WorktreeRefused) as cwd_after_eacces:
            WT.remove(str(wt1), store=store, env=env_creator, proc_root=world["proc_root"], self_pid=4001)
        assert cwd_after_eacces.value.code == "proc_cwd_in_use"
        # Positive readable cmdline on later PID 4004 also still holds alongside EACCES PID 4003.
        _add_fake_proc(world["proc_root"], 4004, cwd=tmp_path, cmdline=f"rg\x00foo\x00{wt1}/README.md\x00".encode())
        with pytest.raises(WT.WorktreeRefused) as cmd_after_eacces:
            WT.remove(str(wt1), store=store, env=env_creator, proc_root=world["proc_root"], self_pid=4001)
        assert cmd_after_eacces.value.code == "proc_cmdline_in_use"
        # Remove busy PID 4004, keeping EACCES PID 4003 live: removal MUST succeed with proc_unreadable == 1.
        for child in (world["proc_root"] / "4004").iterdir():
            child.unlink()
        (world["proc_root"] / "4004").rmdir()

        # Unmerged commit still allowed on explicit worktree remove (no uncontracted merge gate!).
        _commit(wt1, "local_only.txt", "wip\n", "local unmerged")
        fixed_t2 = datetime(2026, 12, 15, 18, 5, 0, tzinfo=timezone.utc)
        removed = WT.remove(
            str(wt1),
            store=store,
            env={"OPENCODE_SESSION_ID": "ses_lead"},
            proc_root=world["proc_root"],
            self_pid=4001,
            now_fn=lambda: fixed_t2,
        )
        assert removed["ok"] is True
        assert removed["state"] == "removed"
        assert removed["removed_by"] == "ses_lead"
        assert removed["proc_unreadable"] == 1
        assert not wt1.exists()

        monkeypatch.setattr(os, "readlink", real_readlink)
        for child in (world["proc_root"] / "4003").iterdir():
            child.unlink()
        (world["proc_root"] / "4003").rmdir()

        after = room.dev_roots(root_path=os.path.realpath(wt1))["items"][0]
        assert after["state"] == "removed"
        assert after["removed_by"] == "ses_lead"
        assert after["removed_at"] == "2026-12-15T18:05:00.000000Z"

        # role:primary can also remove a worktree created by another session.
        wt2 = world["scratch_root"] / "wt-2"
        WT.add("[ap:PROG01]", str(world["primary"]), str(wt2), git_args=("-b", "feat/wt2", "origin/main"), store=store, env=env_creator)
        removed2 = WT.remove(
            str(wt2),
            store=store,
            env={"OPENCODE_SESSION_ID": "ses_primary"},
            proc_root=world["proc_root"],
            self_pid=4001,
        )
        assert removed2["ok"] is True
        assert removed2["removed_by"] == "ses_primary"
        assert removed2["proc_unreadable"] == 0
        assert not wt2.exists()
    finally:
        store.close()


def test_dev_artifacts_add_list_clean_program_and_clean_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _make_repo_world(tmp_path)
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:OPEN01]", lifecycle="open")
        _seed_program(store, "[ap:SEAL01]", lifecycle="sealed", sealed_at=100.0)
        _seed_program(store, "[ap:KEPT01]", lifecycle="sealed", sealed_at=100.0)
        _seed_session(store, "ses_worker", program="[ap:SEAL01]")
        with store.write("mark") as tx:
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at) "
                "VALUES ('program:[ap:KEPT01]', 'keep', '', '{}', 1.0)"
            )

        env = {"OPENCODE_SESSION_ID": "ses_worker"}

        # Refuses primary checkout / repository root for scratch & clone.
        with pytest.raises(DA.DevArtifactsRefused) as err_prim:
            DA.add(
                "[ap:SEAL01]",
                str(world["primary"]),
                kind="scratch",
                store=store,
                env=env,
                repos_root=world["repos_root"],
                scratch_root=world["scratch_root"],
            )
        assert err_prim.value.code == "primary_checkout_refused"

        with pytest.raises(DA.DevArtifactsRefused) as err_prim_clone:
            DA.add(
                "[ap:SEAL01]",
                str(world["primary"]),
                kind="clone",
                store=store,
                env=env,
                repos_root=world["repos_root"],
                scratch_root=world["scratch_root"],
            )
        assert err_prim_clone.value.code == "primary_checkout_refused"

        # Register valid scratch, out-of-scratch scratch, ENOENT scratch, pushed clone, unpushed clone,
        # merged worktree, and unmerged worktree all on [ap:SEAL01].
        sc_ok = world["scratch_root"] / "prog-scratch-ok"
        sc_ok.mkdir()
        (sc_ok / "notes.txt").write_text("temp\n", encoding="utf-8")

        sc_outside = tmp_path / "outside-scratch"
        sc_outside.mkdir()

        sc_gone = world["scratch_root"] / "already-gone"
        sc_gone.mkdir()

        clone_ok = world["scratch_root"] / "clone-ok"
        _git(tmp_path, "clone", "-q", str(world["origin"]), str(clone_ok))

        clone_unpushed = world["scratch_root"] / "clone-unpushed"
        _git(tmp_path, "clone", "-q", str(world["origin"]), str(clone_unpushed))
        _commit(clone_unpushed, "unpushed.txt", "local\n", "unpushed")

        wt_merged = world["scratch_root"] / "wt-merged"
        wt_unmerged = world["scratch_root"] / "wt-unmerged"

        for p, k in (
            (sc_ok, "scratch"),
            (sc_outside, "scratch"),
            (sc_gone, "scratch"),
            (clone_ok, "clone"),
            (clone_unpushed, "clone"),
        ):
            DA.add(
                "[ap:SEAL01]",
                str(p),
                kind=k,
                store=store,
                env=env,
                repos_root=world["repos_root"],
                scratch_root=world["scratch_root"],
            )
        # Remove sc_gone on disk before clean to test ENOENT -> state='removed' (already_absent_on_disk).
        sc_gone.rmdir()

        WT.add("[ap:SEAL01]", str(world["primary"]), str(wt_merged), git_args=("-b", "br-merged", "origin/main"), store=store, env=env)
        WT.add("[ap:SEAL01]", str(world["primary"]), str(wt_unmerged), git_args=("-b", "br-unmerged", "origin/main"), store=store, env=env)
        _commit(wt_unmerged, "unmerged.txt", "wip\n", "not in origin/main")

        # dev_artifacts add refuses linked worktrees for kind='clone'.
        with pytest.raises(DA.DevArtifactsRefused) as err_wt_clone:
            DA.add(
                "[ap:SEAL01]",
                str(wt_merged),
                kind="clone",
                store=store,
                env=env,
                repos_root=world["repos_root"],
                scratch_root=world["scratch_root"],
            )
        assert err_wt_clone.value.code == "linked_worktree_refused"

        # Read-only list works with --program and without --program (via Room.programs + Room.dev_roots).
        listed_prog = DA.list_roots(program="[ap:SEAL01]", store=store)
        assert len(listed_prog["items"]) == 7
        listed_all = DA.list_roots(store=store)
        assert len(listed_all["items"]) == 7

        # Clean refuses open program and kept sealed program.
        with pytest.raises(DA.DevArtifactsRefused) as err_open:
            DA.clean("[ap:OPEN01]", apply=False, store=store, repos_root=world["repos_root"], scratch_root=world["scratch_root"], proc_root=world["proc_root"])
        assert err_open.value.code == "program_not_sealed"

        with pytest.raises(DA.DevArtifactsRefused) as err_kept:
            DA.clean("[ap:KEPT01]", apply=False, store=store, repos_root=world["repos_root"], scratch_root=world["scratch_root"], proc_root=world["proc_root"])
        assert err_kept.value.code == "program_kept"

        # Dry run previews removals & holds without deleting anything.
        dry = DA.clean(
            "[ap:SEAL01]",
            apply=False,
            store=store,
            repos_root=world["repos_root"],
            scratch_root=world["scratch_root"],
            proc_root=world["proc_root"],
        )
        assert dry["apply"] is False
        assert dry["removed"] == []
        assert len(dry["would_remove"]) == 4  # sc_ok, sc_gone (already_absent_on_disk), clone_ok, wt_merged
        assert dry["held_by_reason"] == {
            "not_merged_in_origin_main": 1,
            "outside_scratch_root": 1,
            "unpushed_local_commits": 1,
        }
        assert sc_ok.exists() and clone_ok.exists() and wt_merged.exists()

        # Apply as attested job:oc-archive-daily (I-13 synthetic cgroup files, zero session env vars!).
        cg_file = tmp_path / "cgroup"
        cg_file.write_text("0::/system.slice/oc-archive-daily.service\n", encoding="utf-8")
        ns_link = tmp_path / "ns_cgroup"
        os.symlink(INIT_CGROUP_NS, ns_link)

        applied = DA.clean(
            "[ap:SEAL01]",
            apply=True,
            store=store,
            env={},
            cgroup_file=cg_file,
            ns_link=ns_link,
            repos_root=world["repos_root"],
            scratch_root=world["scratch_root"],
            proc_root=world["proc_root"],
        )
        assert applied["actor"] == "job:oc-archive-daily"
        removed_by_path = {r["root_path"]: r for r in applied["removed"]}
        assert set(removed_by_path.keys()) == {
            os.path.realpath(sc_ok),
            os.path.realpath(sc_gone),
            os.path.realpath(clone_ok),
            os.path.realpath(wt_merged),
        }
        assert removed_by_path[os.path.realpath(sc_gone)]["note"] == "already_absent_on_disk"
        assert not sc_ok.exists() and not clone_ok.exists() and not wt_merged.exists()
        assert sc_outside.exists() and clone_unpushed.exists() and wt_unmerged.exists()
        assert applied["held_by_reason"] == {
            "not_merged_in_origin_main": 1,
            "outside_scratch_root": 1,
            "unpushed_local_commits": 1,
        }

        room = Room.over(store)
        still_active = room.dev_roots(program="[ap:SEAL01]", state="active")["items"]
        assert {r["root_path"] for r in still_active} == {
            os.path.realpath(sc_outside),
            os.path.realpath(clone_unpushed),
            os.path.realpath(wt_unmerged),
        }
        now_removed = room.dev_roots(program="[ap:SEAL01]", state="removed")["items"]
        assert len(now_removed) == 4
        assert all(r["removed_by"] == "job:oc-archive-daily" for r in now_removed)

        # Explicit --path clean for hand-created pre-C7 worktree (no dev_roots row): attested session ONLY.
        hand_wt = world["scratch_root"] / "hand-created-wt"
        _git(world["primary"], "worktree", "add", "-q", "-b", "hand-br", str(hand_wt), "origin/main")

        # Must refuse job/unattested caller on --path clean.
        with pytest.raises(DA.DevArtifactsRefused) as err_no_sess:
            DA.clean(path=str(hand_wt), apply=True, store=store, env={}, proc_root=world["proc_root"])
        assert err_no_sess.value.code == "no_identity"
        assert hand_wt.exists()

        # Primary checkout refused on --path clean.
        with pytest.raises(DA.DevArtifactsRefused) as err_prim_path:
            DA.clean(path=str(world["primary"]), apply=True, store=store, env=env, proc_root=world["proc_root"])
        assert err_prim_path.value.code == "primary_checkout_refused"

        # Clean merged hand-created worktree succeeds for attested session and removes it.
        res_path = DA.clean(path=str(hand_wt), apply=True, store=store, env=env, proc_root=world["proc_root"])
        assert res_path["ok"] is True
        assert len(res_path["removed"]) == 1
        assert res_path["removed"][0]["removed_by"] == "ses_worker"
        assert not hand_wt.exists()

        # Unmerged worktree via --path holds cleanly without deleting.
        res_held_path = DA.clean(path=str(wt_unmerged), apply=True, store=store, env=env, proc_root=world["proc_root"])
        assert res_held_path["removed"] == []
        assert res_held_path["held_by_reason"] == {"not_merged_in_origin_main": 1}
        assert wt_unmerged.exists()
    finally:
        store.close()


def test_worktree_cli_via_isolated_oc_engine_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _make_repo_world(tmp_path)
    eng_dir = tmp_path / "eng"
    eng_dir.mkdir()
    monkeypatch.setenv("OC_ENGINE_DIR", str(eng_dir))
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_cli")

    store = Store.open(eng_dir / "engine.sqlite3", create=True)
    try:
        state_schema.ensure(store)
        dev_roots_schema.ensure(store)
        _seed_program(store, "[ap:PROG02]", lifecycle="open")
        _seed_session(store, "ses_cli", program="[ap:PROG02]")
    finally:
        store.close()

    wt_cli = world["scratch_root"] / "wt-cli"
    rc_add = WT.main(["add", "--program", "[ap:PROG02]", "--repo", str(world["primary"]), "--path", str(wt_cli), "--", "-b", "cli-br", "origin/main"])
    assert rc_add == 0
    out_add = json.loads(capsys.readouterr().out)
    assert out_add["ok"] is True and out_add["state"] == "active"

    # Point check_proc_in_use at synthetic empty proc_root for CLI remove test (never live /proc).
    real_check_proc = DA.check_proc_in_use
    monkeypatch.setattr(DA, "check_proc_in_use", lambda rp, **kw: real_check_proc(rp, proc_root=world["proc_root"], self_pid=9999))
    rc_rm = WT.main(["remove", "--path", str(wt_cli)])
    assert rc_rm == 0
    out_rm = json.loads(capsys.readouterr().out)
    assert out_rm["ok"] is True and out_rm["state"] == "removed"
    assert out_rm["proc_unreadable"] == 0
    assert not wt_cli.exists()


def test_proc_check_other_uid_cwd_vs_cmdline_and_clean_eacces_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _make_repo_world(tmp_path)
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:SEAL99]", lifecycle="sealed", sealed_at=100.0)
        _seed_session(store, "ses_w", program="[ap:SEAL99]")
        sc = world["scratch_root"] / "sc-proc"
        sc.mkdir()
        DA.add(
            "[ap:SEAL99]",
            str(sc),
            kind="scratch",
            store=store,
            env={"OPENCODE_SESSION_ID": "ses_w"},
            repos_root=world["repos_root"],
            scratch_root=world["scratch_root"],
        )

        # Other-UID PID (my_uid != st_uid): unreadable cwd does NOT hold or increment proc_unreadable,
        # while matching cmdline DOES hold.
        _add_fake_proc(world["proc_root"], 5001, cwd=tmp_path, cmdline=b"/sbin/init\x00")
        real_readlink = os.readlink

        def eacces_5001(p: Any, *a: Any, **kw: Any) -> str:
            if str(p).endswith("/5001/cwd"):
                raise PermissionError(13, "Permission denied", str(p))
            return real_readlink(p, *a, **kw)

        monkeypatch.setattr(os, "readlink", eacces_5001)
        ok_other, code_other, _, unread_other = DA.check_proc_in_use(
            str(sc),
            proc_root=world["proc_root"],
            self_pid=9999,
            my_uid=os.geteuid() + 1,
        )
        assert ok_other is True and code_other == "" and unread_other == 0

        # Same other-UID PID with cmdline referencing sc MUST hold.
        _add_fake_proc(world["proc_root"], 5001, cwd=tmp_path, cmdline=f"root-tool\x00--dir={sc}\x00".encode())
        ok_cmd, code_cmd, _, unread_cmd = DA.check_proc_in_use(
            str(sc),
            proc_root=world["proc_root"],
            self_pid=9999,
            my_uid=os.geteuid() + 1,
        )
        assert ok_cmd is False and code_cmd == "proc_cmdline_in_use" and unread_cmd == 0

        # Unreadable /proc root itself still holds dev_artifacts clean fail-closed.
        res_bad_root = DA.clean(
            "[ap:SEAL99]",
            apply=True,
            store=store,
            env={"OPENCODE_SESSION_ID": "ses_w"},
            repos_root=world["repos_root"],
            scratch_root=world["scratch_root"],
            proc_root=tmp_path / "unreadable-proc-root",
            self_pid=9999,
        )
        assert res_bad_root["removed"] == []
        assert res_bad_root["held_by_reason"] == {"proc_unreadable": 1}
        assert sc.exists()

        # Desk D-744 rev 1: own-UID PID 5001 with EACCES on cwd PLUS positive readable cwd/cmdline
        # on later PID 5002 STILL holds dev_artifacts clean while reporting proc_unreadable == 1.
        _add_fake_proc(world["proc_root"], 5001, cwd=tmp_path, cmdline=b"gpg-agent\x00--supervised\x00")
        _add_fake_proc(world["proc_root"], 5002, cwd=sc, cmdline=b"bash\x00")
        res_busy_cwd = DA.clean(
            "[ap:SEAL99]",
            apply=True,
            store=store,
            env={"OPENCODE_SESSION_ID": "ses_w"},
            repos_root=world["repos_root"],
            scratch_root=world["scratch_root"],
            proc_root=world["proc_root"],
            self_pid=9999,
        )
        assert res_busy_cwd["removed"] == []
        assert res_busy_cwd["held_by_reason"] == {"proc_cwd_in_use": 1}
        assert res_busy_cwd["proc_unreadable"] == 1
        assert sc.exists()

        _add_fake_proc(world["proc_root"], 5002, cwd=tmp_path, cmdline=f"rg\x00foo\x00{sc}/x\x00".encode())
        res_busy_cmd = DA.clean(
            "[ap:SEAL99]",
            apply=True,
            store=store,
            env={"OPENCODE_SESSION_ID": "ses_w"},
            repos_root=world["repos_root"],
            scratch_root=world["scratch_root"],
            proc_root=world["proc_root"],
            self_pid=9999,
        )
        assert res_busy_cmd["removed"] == []
        assert res_busy_cmd["held_by_reason"] == {"proc_cmdline_in_use": 1}
        assert res_busy_cmd["proc_unreadable"] == 1
        assert sc.exists()

        for child in (world["proc_root"] / "5002").iterdir():
            child.unlink()
        (world["proc_root"] / "5002").rmdir()

        # Own-UID live PID 5001 with EACCES on cwd alone does NOT hold: DA.clean removes sc
        # and reports held == [] and proc_unreadable == 1 honestly.
        res = DA.clean(
            "[ap:SEAL99]",
            apply=True,
            store=store,
            env={"OPENCODE_SESSION_ID": "ses_w"},
            repos_root=world["repos_root"],
            scratch_root=world["scratch_root"],
            proc_root=world["proc_root"],
            self_pid=9999,
        )
        assert res["held"] == []
        assert res["held_by_reason"] == {}
        assert len(res["removed"]) == 1
        assert res["proc_unreadable"] == 1
        assert not sc.exists()

        # Explicit --path clean also succeeds alongside EACCES PID 5001 and reports proc_unreadable == 1
        # in both preview (apply=False) and removal (apply=True) outputs.
        hand_wt = world["scratch_root"] / "hand-eacces-wt"
        _git(world["primary"], "worktree", "add", "-q", "-b", "hand-eacces-br", str(hand_wt), "origin/main")
        res_path_dry = DA.clean(
            path=str(hand_wt),
            apply=False,
            store=store,
            env={"OPENCODE_SESSION_ID": "ses_w"},
            proc_root=world["proc_root"],
            self_pid=9999,
        )
        assert res_path_dry["held"] == []
        assert len(res_path_dry["would_remove"]) == 1
        assert res_path_dry["proc_unreadable"] == 1
        assert hand_wt.exists()

        res_path_apply = DA.clean(
            path=str(hand_wt),
            apply=True,
            store=store,
            env={"OPENCODE_SESSION_ID": "ses_w"},
            proc_root=world["proc_root"],
            self_pid=9999,
        )
        assert res_path_apply["held"] == []
        assert len(res_path_apply["removed"]) == 1
        assert res_path_apply["proc_unreadable"] == 1
        assert not hand_wt.exists()
    finally:
        store.close()


def test_dev_artifacts_list_and_clean_paginate_past_first_page(tmp_path: Path) -> None:
    world = _make_repo_world(tmp_path)
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:PAGE01]", lifecycle="sealed", sealed_at=100.0)
        _seed_program(store, "[ap:BIG001]", lifecycle="sealed", sealed_at=100.0)
        _seed_session(store, "ses_pg", program="[ap:PAGE01]")
        env = {"OPENCODE_SESSION_ID": "ses_pg"}

        # Seed 5 active roots on [ap:PAGE01]: 2 held outside-scratch roots sorting BEFORE 3 eligible scratch roots,
        # so page 1 (limit=2) is 100% held and pages 2-3 carry the eligible removals.
        held_roots: list[Path] = []
        for idx in range(2):
            p = tmp_path / f"00-held-{idx}"
            p.mkdir()
            DA.add(
                "[ap:PAGE01]",
                str(p),
                kind="scratch",
                store=store,
                env=env,
                repos_root=world["repos_root"],
                scratch_root=world["scratch_root"],
            )
            held_roots.append(p)

        eligible_roots: list[Path] = []
        for idx in range(3):
            p = world["scratch_root"] / f"zz-elig-{idx}"
            p.mkdir()
            (p / "f.txt").write_text("temp\n", encoding="utf-8")
            DA.add(
                "[ap:PAGE01]",
                str(p),
                kind="scratch",
                store=store,
                env=env,
                repos_root=world["repos_root"],
                scratch_root=world["scratch_root"],
            )
            eligible_roots.append(p)

        # list_roots with limit=2 pages all 5 rows for both --program and unfiltered listing.
        listed_prog = DA.list_roots(program="[ap:PAGE01]", limit=2, store=store)
        assert len(listed_prog["items"]) == 5
        listed_all = DA.list_roots(limit=2, store=store)
        assert len(listed_all["items"]) == 5

        # Real Room wrapped strictly to set page size=2 proves _clean_program pages past held page 1.
        real_room = Room.over(store)

        class _SmallPageRoom:
            def __init__(self, inner: Room) -> None:
                self._inner = inner
                self.dev_roots_calls: list[dict[str, Any]] = []

            def dev_roots(self, **kwargs: Any) -> dict[str, Any]:
                self.dev_roots_calls.append(dict(kwargs))
                kwargs = dict(kwargs)
                kwargs["limit"] = 2
                return self._inner.dev_roots(**kwargs)

            def __getattr__(self, name: str) -> Any:
                return getattr(self._inner, name)

        paged_room = _SmallPageRoom(real_room)
        cleaned = DA.clean(
            "[ap:PAGE01]",
            apply=True,
            store=store,
            room=paged_room,
            env=env,
            repos_root=world["repos_root"],
            scratch_root=world["scratch_root"],
            proc_root=world["proc_root"],
            self_pid=9999,
        )
        assert len(paged_room.dev_roots_calls) == 3  # 5 rows / limit 2 = 3 real keyset pages
        assert {r["root_path"] for r in cleaned["removed"]} == {os.path.realpath(p) for p in eligible_roots}
        assert all(not p.exists() for p in eligible_roots)
        assert all(p.exists() for p in held_roots)
        assert cleaned["held_by_reason"] == {"outside_scratch_root": 2}

        # Default limit=200 on unwrapped real Room.over(store): 205 ENOENT active rows all transition to removed.
        with store.write("dev_roots") as tx:
            for idx in range(205):
                absent = world["scratch_root"] / f"absent-{idx:03d}"
                tx.execute(
                    "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at) "
                    "VALUES (?, '[ap:BIG001]', 'scratch', NULL, 'active', 'ses_pg', '2026-12-15T00:00:00Z')",
                    (os.path.realpath(absent),),
                )
        cleaned_big = DA.clean(
            "[ap:BIG001]",
            apply=True,
            store=store,
            env=env,
            repos_root=world["repos_root"],
            scratch_root=world["scratch_root"],
            proc_root=world["proc_root"],
            self_pid=9999,
        )
        assert len(cleaned_big["removed"]) == 205
        assert cleaned_big["held"] == []
        assert real_room.dev_roots(program="[ap:BIG001]", state="active")["items"] == []

        # Missing or non-advancing next_cursor raises DevArtifactsRefused loudly.
        class _MissingCursorRoom:
            def dev_roots(self, **_kwargs: Any) -> dict[str, Any]:
                return {"ok": True, "error": None, "items": [{"root_path": "/a"}], "has_more": True, "next_cursor": None}

        with pytest.raises(DA.DevArtifactsRefused, match="missing or non-advancing next_cursor"):
            DA._room_dev_roots_checked(_MissingCursorRoom(), program="[ap:PAGE01]")

        class _StuckCursorRoom:
            def dev_roots(self, **_kwargs: Any) -> dict[str, Any]:
                return {"ok": True, "error": None, "items": [{"root_path": "/a"}], "has_more": True, "next_cursor": "same"}

        with pytest.raises(DA.DevArtifactsRefused, match="missing or non-advancing next_cursor"):
            DA._room_dev_roots_checked(_StuckCursorRoom(), program="[ap:PAGE01]")
    finally:
        store.close()


def test_clean_path_fails_closed_on_post_removal_room_error(tmp_path: Path) -> None:
    world = _make_repo_world(tmp_path)
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:PATH01]", lifecycle="open")
        _seed_session(store, "ses_path", program="[ap:PATH01]")
        env = {"OPENCODE_SESSION_ID": "ses_path"}

        # 1. Post-removal Room.dev_roots error MUST raise DevArtifactsRefused loudly (never ok=True).
        wt_err = world["scratch_root"] / "wt-path-err"
        WT.add(
            "[ap:PATH01]",
            str(world["primary"]),
            str(wt_err),
            git_args=("-b", "br-path-err", "origin/main"),
            store=store,
            env=env,
        )

        class _ErrRoom:
            def dev_roots(self, **_kwargs: Any) -> dict[str, Any]:
                return {
                    "ok": False,
                    "code": "stale_build",
                    "error": {"code": "stale_build", "message": "reader snapshot stale"},
                }

        with pytest.raises(DA.DevArtifactsRefused) as err:
            DA.clean(
                path=str(wt_err),
                apply=True,
                store=store,
                room=_ErrRoom(),
                env=env,
                proc_root=world["proc_root"],
                self_pid=9999,
            )
        assert err.value.code == "stale_build"

        # 2. Malformed post-removal Room.dev_roots reply MUST also raise DevArtifactsRefused.
        wt_bad = world["scratch_root"] / "wt-path-bad"
        _git(world["primary"], "worktree", "add", "-q", "-b", "br-path-bad", str(wt_bad), "origin/main")

        class _MalformedRoom:
            def dev_roots(self, **_kwargs: Any) -> Any:
                return "not-a-dict"

        with pytest.raises(DA.DevArtifactsRefused) as err_bad:
            DA.clean(
                path=str(wt_bad),
                apply=True,
                store=store,
                room=_MalformedRoom(),
                env=env,
                proc_root=world["proc_root"],
                self_pid=9999,
            )
        assert err_bad.value.code == "room_unavailable"

        # 3. Unregistered worktree with ok=True, items=[] succeeds cleanly.
        wt_unreg = world["scratch_root"] / "wt-path-unreg"
        _git(world["primary"], "worktree", "add", "-q", "-b", "br-path-unreg", str(wt_unreg), "origin/main")
        res_unreg = DA.clean(
            path=str(wt_unreg),
            apply=True,
            store=store,
            env=env,
            proc_root=world["proc_root"],
            self_pid=9999,
        )
        assert res_unreg["ok"] is True
        assert len(res_unreg["removed"]) == 1
        assert not wt_unreg.exists()

        # 4. Registered active worktree cleaned via --path marks its dev_roots row removed.
        wt_reg = world["scratch_root"] / "wt-path-reg"
        WT.add(
            "[ap:PATH01]",
            str(world["primary"]),
            str(wt_reg),
            git_args=("-b", "br-path-reg", "origin/main"),
            store=store,
            env=env,
        )
        res_reg = DA.clean(
            path=str(wt_reg),
            apply=True,
            store=store,
            env=env,
            proc_root=world["proc_root"],
            self_pid=9999,
        )
        assert res_reg["ok"] is True
        assert not wt_reg.exists()
        after = Room.over(store).dev_roots(root_path=os.path.realpath(wt_reg))["items"]
        assert len(after) == 1 and after[0]["state"] == "removed" and after[0]["removed_by"] == "ses_path"
    finally:
        store.close()
