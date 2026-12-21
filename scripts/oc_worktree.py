#!/usr/bin/env python3
"""First-class git worktree creation and removal tracked in dev_roots (Design §3.9.10).

    oc.sh worktree add --program [ap:P] --repo <repo> --path <path> [-- <git worktree add args...>]
    oc.sh worktree remove --path <path>

Dispatched by `scripts/oc.sh` (`oc_worktree.py`). Every created worktree commits one
`dev_roots(kind='worktree', state='active')` row in Store module `dev_roots` once
`git -C <repo> worktree add` succeeds; removal verifies an attested caller (creator,
program lead, or `role:primary`), git cleanliness, and a single OS `/proc` check
(positive readable matches and unreadable `/proc` root hold fail-closed; unreadable
per-PID `/proc/<pid>` entries are counted honestly in `proc_unreadable` without
holding, Desk D-744 rev 1) before running `git -C <repo_path> worktree remove`
and marking `state='removed'`.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Callable, Mapping, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_dev_artifacts as dev_roots_lib

__all__ = [
    "WorktreeRefused",
    "add",
    "main",
    "remove",
]


class WorktreeRefused(dev_roots_lib.DevArtifactsRefused):
    """Typed refusal for `oc.sh worktree add|remove`."""


def _wrap_refused(error: dev_roots_lib.DevArtifactsRefused) -> WorktreeRefused:
    if isinstance(error, WorktreeRefused):
        return error
    return WorktreeRefused(error.code, error.message)


def _run_git_worktree(
    repo_path: str,
    args: Sequence[str],
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> subprocess.CompletedProcess[str]:
    """Run `git -C <repo_path> worktree ...` with zero subprocess timeout."""
    cmd = ["git", "-C", repo_path, "worktree", *args]
    try:
        return runner(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
        )
    except OSError as error:
        raise WorktreeRefused("git_failed", f"git worktree failed in {repo_path}: {error}") from None


# @beacon[
#   id=oc_worktree@add,
#   slice_labels=opc-trim,opc-engine-stores,
#   kind=ast,
#   comment=Create one git linked worktree under a primary checkout and commit its active dev_roots(kind='worktree') row in Store module dev_roots after git succeeds; attests I-3 session caller and refuses non-primary repos or already-recorded active paths.,
# ]
def add(
    program: str,
    repo: str,
    path: str,
    *,
    git_args: Sequence[str] = (),
    store: Any = None,
    room: Any = None,
    env: Mapping[str, Any] | None = None,
    now_fn: Callable[[], datetime] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    """Run `git -C <repo> worktree add <path> ...` and commit one active `dev_roots` row on success."""
    from engine.dev_roots import schema as dev_roots_schema
    from engine.room import Room
    from engine.store import Store

    try:
        canon_prog = dev_roots_lib.canonical_program(program)
        canon_repo_input = dev_roots_lib.canonical_path(repo)
        canon_target = dev_roots_lib.canonical_path(path)
    except dev_roots_lib.DevArtifactsRefused as error:
        raise _wrap_refused(error) from None

    opened_store = Store.open() if store is None else None
    active_store = opened_store if opened_store is not None else store
    try:
        try:
            caller = dev_roots_lib.attest_session_caller(active_store, env=env)
        except dev_roots_lib.DevArtifactsRefused as error:
            raise _wrap_refused(error) from None

        try:
            repo_info = dev_roots_lib.inspect_git_checkout(canon_repo_input, runner=runner)
        except dev_roots_lib.DevArtifactsRefused as error:
            raise _wrap_refused(error) from None

        if repo_info["error"] or not repo_info["is_git"] or repo_info["is_bare"]:
            raise WorktreeRefused(
                "invalid_repo",
                f"repo must be an existing non-bare git checkout: {canon_repo_input}"
                + (f" ({repo_info['error']})" if repo_info["error"] else ""),
            )
        if repo_info["is_linked_worktree"]:
            raise WorktreeRefused(
                "invalid_repo",
                f"repo must be a primary checkout, not a linked worktree: {canon_repo_input}",
            )
        canon_repo = str(repo_info["toplevel"])
        if canon_target == canon_repo:
            raise WorktreeRefused("primary_checkout_refused", f"worktree path cannot equal repo_path: {canon_repo}")

        dev_roots_schema.ensure(active_store)
        active_room = room if room is not None else Room.over(active_store)
        try:
            existing = dev_roots_lib._room_dev_roots_checked(active_room, root_path=canon_target, state="active")
        except dev_roots_lib.DevArtifactsRefused as error:
            raise _wrap_refused(error) from None
        if existing:
            raise WorktreeRefused(
                "already_recorded",
                f"active dev_roots row already exists for {canon_target} (program {existing[0]['program']})",
            )

        extra = list(git_args)
        if extra and extra[0] == "--":
            extra = extra[1:]

        proc = _run_git_worktree(canon_repo, ["add", canon_target, *extra], runner=runner)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
            raise WorktreeRefused("git_worktree_add_failed", f"git worktree add failed: {detail}")

        final_path = os.path.realpath(canon_target)
        now_iso = dev_roots_lib._utc_iso(now_fn)
        with active_store.write("dev_roots") as tx:
            cur = tx.execute(
                """INSERT INTO dev_roots (
                       root_path, program, kind, repo_path, state,
                       created_by, created_at, removed_at, removed_by
                   ) VALUES (?, ?, 'worktree', ?, 'active', ?, ?, NULL, NULL)
                   ON CONFLICT(root_path) DO UPDATE SET
                       program = excluded.program,
                       kind = 'worktree',
                       repo_path = excluded.repo_path,
                       state = 'active',
                       created_by = excluded.created_by,
                       created_at = excluded.created_at,
                       removed_at = NULL,
                       removed_by = NULL
                   WHERE dev_roots.state = 'removed'""",
                (final_path, canon_prog, canon_repo, caller, now_iso),
            )
            if cur.rowcount != 1:
                raise WorktreeRefused("already_recorded", f"active dev_roots row already exists for {final_path}")

        return {
            "ok": True,
            "root_path": final_path,
            "program": canon_prog,
            "kind": "worktree",
            "repo_path": canon_repo,
            "state": "active",
            "created_by": caller,
            "created_at": now_iso,
        }
    finally:
        if opened_store is not None:
            opened_store.close()


# @beacon[
#   id=oc_worktree@remove,
#   slice_labels=opc-trim,opc-engine-stores,
#   kind=ast,
#   comment=Remove one tracked worktree via git -C repo_path worktree remove and mark its dev_roots row removed: verifies Room.dev_roots row, I-3 caller authorization (creator, program lead, or role:primary), git clean (no change/untracked/stash), and the shared OS /proc scan (self and OS-proven ancestors skip cmdline only, not own-UID cwd checks; positive readable matches and unreadable /proc root hold; unreadable per-PID entries count in proc_unreadable without holding, Desk D-744 rev 1).,
# ]
def remove(
    path: str,
    *,
    store: Any = None,
    room: Any = None,
    env: Mapping[str, Any] | None = None,
    proc_root: Path = Path("/proc"),
    self_pid: int | None = None,
    my_uid: int | None = None,
    now_fn: Callable[[], datetime] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    """Remove a recorded `dev_roots` worktree after caller, git-clean, and `/proc` checks."""
    from engine.room import Room
    from engine.store import Store

    try:
        canon_root = dev_roots_lib.canonical_path(path)
    except dev_roots_lib.DevArtifactsRefused as error:
        raise _wrap_refused(error) from None

    opened_store = Store.open() if store is None else None
    active_store = opened_store if opened_store is not None else store
    try:
        active_room = room if room is not None else Room.over(active_store)
        try:
            # First attest caller identity before revealing/acting on rows.
            dev_roots_lib.attest_session_caller(active_store, env=env)
            rows = dev_roots_lib._room_dev_roots_checked(active_room, root_path=canon_root)
        except dev_roots_lib.DevArtifactsRefused as error:
            raise _wrap_refused(error) from None

        if not rows:
            raise WorktreeRefused(
                "not_recorded",
                f"no dev_roots row for {canon_root} (use `oc.sh dev_artifacts clean --path` for unrecorded worktrees)",
            )
        row = rows[0]
        if row.get("kind") != "worktree":
            raise WorktreeRefused(
                "not_a_worktree",
                f"dev_roots row for {canon_root} has kind={row.get('kind')!r}, expected 'worktree'",
            )
        if row.get("state") != "active":
            raise WorktreeRefused(
                "already_removed",
                f"dev_roots row for {canon_root} is already {row.get('state')!r}",
            )

        program = str(row["program"])
        created_by = str(row["created_by"])
        repo_path = str(row["repo_path"])

        try:
            caller = dev_roots_lib.attest_session_caller(
                active_store,
                env=env,
                required_seats=(f"program:{program}", "role:primary"),
                allow_creator=created_by,
            )
        except dev_roots_lib.DevArtifactsRefused as error:
            raise _wrap_refused(error) from None

        if not os.path.lexists(canon_root):
            raise WorktreeRefused("path_not_found", f"worktree path is missing on disk: {canon_root}")

        try:
            git_info = dev_roots_lib.inspect_git_checkout(canon_root, runner=runner)
        except dev_roots_lib.DevArtifactsRefused as error:
            raise _wrap_refused(error) from None

        if git_info["error"] or not git_info["is_linked_worktree"] or git_info["toplevel"] != canon_root:
            raise WorktreeRefused(
                "not_a_linked_worktree",
                git_info["error"] or f"git does not confirm {canon_root} as a linked worktree root",
            )

        ok, code, detail = dev_roots_lib.check_git_clean(canon_root, runner=runner)
        if not ok:
            raise WorktreeRefused(code, detail)

        ok, code, detail, proc_unreadable = dev_roots_lib.check_proc_in_use(
            canon_root,
            proc_root=proc_root,
            self_pid=self_pid,
            my_uid=my_uid,
        )
        if not ok:
            raise WorktreeRefused(code, detail)

        proc = _run_git_worktree(repo_path, ["remove", canon_root], runner=runner)
        if proc.returncode != 0:
            err_txt = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
            raise WorktreeRefused("git_worktree_remove_failed", f"git worktree remove failed: {err_txt}")

        now_iso = dev_roots_lib._utc_iso(now_fn)
        with active_store.write("dev_roots") as tx:
            tx.execute(
                "UPDATE dev_roots SET state = 'removed', removed_at = ?, removed_by = ? "
                "WHERE root_path = ? AND state = 'active'",
                (now_iso, caller, canon_root),
            )

        return {
            "ok": True,
            "root_path": canon_root,
            "program": program,
            "repo_path": repo_path,
            "state": "removed",
            "removed_at": now_iso,
            "removed_by": caller,
            "proc_unreadable": proc_unreadable,
        }
    finally:
        if opened_store is not None:
            opened_store.close()


# ----------------------------------------------------------------------------- CLI


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oc.sh worktree",
        description="Create or remove git worktrees tracked in dev_roots (Design §3.9.10).",
    )
    sub = parser.add_subparsers(dest="verb", required=True)

    p_add = sub.add_parser("add", help="Create a linked worktree and record it in dev_roots.")
    p_add.add_argument("--program", required=True, help="Owning program handle ([ap:CORE]).")
    p_add.add_argument("--repo", required=True, help="Primary repository checkout path.")
    p_add.add_argument("--path", required=True, help="Target worktree path.")
    p_add.add_argument("git_args", nargs=argparse.REMAINDER, help="Extra arguments passed after `--` to git worktree add.")

    p_rm = sub.add_parser("remove", help="Remove a recorded worktree after clean and /proc checks.")
    p_rm.add_argument("--path", required=True, help="Recorded worktree path.")
    return parser


# @beacon[
#   id=oc_worktree@main,
#   slice_labels=opc-trim,opc-engine-stores,
#   kind=ast,
#   comment=CLI entrypoint for oc.sh worktree add|remove over Store module dev_roots and Room.dev_roots.,
# ]
def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for `oc.sh worktree add|remove`."""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.verb == "add":
            result = add(args.program, args.repo, args.path, git_args=args.git_args)
        else:
            result = remove(args.path)
    except WorktreeRefused as error:
        payload = {
            "ok": False,
            "code": error.code,
            "verb": args.verb,
            "error": error.message,
        }
        print(json.dumps(payload, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
