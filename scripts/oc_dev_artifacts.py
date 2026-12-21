#!/usr/bin/env python3
"""First-class development-root registration, listing, and safe cleanup (U7-P11, Design §3.9.10).

    oc.sh dev_artifacts add --program [ap:P] --kind scratch|clone --path <path>
    oc.sh dev_artifacts list [--program [ap:P]] [--state active|removed] [--path <path>]
    oc.sh dev_artifacts clean "[ap:P]" [--apply]
    oc.sh dev_artifacts clean --path <path> [--apply]

Every development root is stored in `engine.sqlite3` under Store module `dev_roots`
(`scripts/engine/dev_roots/schema.py`), read strictly through `Room.dev_roots` /
`Room.program` / `Room.marks`, and mutated only by an attested caller (`I-3` session
or attested `job:oc-archive-daily` with act `dev_artifacts_clean` for program clean).
Cleanup uses git's own first-class answers and a single OS `/proc` pass (positive
readable `cwd`/`cmdline` matches and unreadable `/proc` root hold fail-closed;
unreadable per-PID `/proc/<pid>` entries are counted honestly as unknown in
`proc_unreadable` without holding; zero heuristics, zero process-name allowlists,
zero start-time rules, zero subprocess timeouts; Desk D-744 rev 1).
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Callable, Mapping, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

import anchor_ids

__all__ = [
    "DevArtifactsRefused",
    "add",
    "attest_clean_program_caller",
    "attest_session_caller",
    "canonical_path",
    "canonical_program",
    "check_commits_on_remotes",
    "check_git_clean",
    "check_merged_in_origin_main",
    "check_proc_in_use",
    "clean",
    "inspect_git_checkout",
    "list_roots",
    "main",
]

_PATH_BOUNDARY_LEFT = frozenset(" \t\r\n=\"':;|&()<>")
_PATH_BOUNDARY_RIGHT = frozenset(" \t\r\n\"':;|&()<>")


class DevArtifactsRefused(RuntimeError):
    """Typed refusal for development-root registration, listing, or cleanup."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class _SnapshotCursor:
    """Minimal read-only cursor adapting ReadSnapshot.read for check_caller/holds."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None


class _SnapshotTx:
    """Minimal read-only Tx adapter over Store.read_snapshot() for check_caller/holds."""

    def __init__(self, snap: Any) -> None:
        self._snap = snap

    def execute(self, sql: str, args: Sequence[Any] = ()) -> _SnapshotCursor:
        return _SnapshotCursor(list(self._snap.read(sql, args)))


# ----------------------------------------------------------------------------- path & time helpers


def _default_repos_root() -> str:
    from claude_headless import delete_guard

    return os.path.realpath(delete_guard.default_env().repos)


def _default_scratch_root() -> str:
    from claude_headless import delete_guard

    return os.path.realpath(delete_guard.default_env().scratch)


def _utc_iso(now_fn: Callable[[], datetime] | None = None) -> str:
    dt = datetime.now(timezone.utc) if now_fn is None else now_fn()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def canonical_program(value: Any) -> str:
    """Normalize an Anchor Point program handle to '[ap:CORE]', or refuse invalid_argument."""
    if not isinstance(value, str) or not value.strip():
        raise DevArtifactsRefused("invalid_argument", f"malformed program handle: {value!r}")
    parsed = anchor_ids.try_parse_handle(value.strip())
    if parsed is None or parsed.kind != "ap":
        raise DevArtifactsRefused("invalid_argument", f"malformed program handle: {value!r}")
    return parsed.canonical


def canonical_path(value: Any) -> str:
    """Normalize a filesystem path via os.path.realpath, or refuse invalid_argument."""
    if not isinstance(value, (str, os.PathLike)):
        raise DevArtifactsRefused("invalid_argument", f"invalid path: {value!r}")
    raw = os.fspath(value)
    if not isinstance(raw, str) or not raw.strip():
        raise DevArtifactsRefused("invalid_argument", f"invalid path: {value!r}")
    return os.path.realpath(raw.strip())


def _is_same_or_under(target: str, base: str) -> bool:
    t = Path(target)
    b = Path(base)
    return t == b or t.is_relative_to(b)


def _is_strictly_under(target: str, base: str) -> bool:
    t = Path(target)
    b = Path(base)
    return t != b and t.is_relative_to(b)


def _is_direct_repo_under_repos_root(target: str, repos_root: str, scratch_root: str) -> bool:
    """True when target is a top-level checkout directly under repos_root (outside scratch_root)."""
    if target == repos_root or target == scratch_root:
        return True
    if _is_same_or_under(target, scratch_root):
        return False
    return Path(target).parent == Path(repos_root)


# ----------------------------------------------------------------------------- I-3 / I-13 attestation


def attest_session_caller(
    store: Any,
    *,
    env: Mapping[str, Any] | None = None,
    required_seats: Sequence[str] = (),
    allow_creator: str | None = None,
) -> str:
    """Attest an open session caller strictly via I-3 (session_identity + check_caller + optional seat/creator)."""
    from engine.identity import IdentityRefused, session_identity
    from engine.state import StateRefused
    from engine.state.sessions import check_caller, holds

    try:
        sid = session_identity(env)
    except IdentityRefused as error:
        raise DevArtifactsRefused(error.code, error.message) from None

    with store.read_snapshot() as snap:
        tx = _SnapshotTx(snap)
        try:
            check_caller(tx, sid, env=env)
        except StateRefused as error:
            raise DevArtifactsRefused(error.code, error.message) from None
        if required_seats or allow_creator is not None:
            creator_ok = allow_creator is not None and sid == allow_creator
            seat_ok = any(holds(tx, sid, seat) for seat in required_seats)
            if not (creator_ok or seat_ok):
                allowed = []
                if allow_creator is not None:
                    allowed.append(f"creator {allow_creator}")
                allowed.extend(required_seats)
                raise DevArtifactsRefused(
                    "unauthorized_caller",
                    f"caller {sid} is not authorized (requires {' or '.join(allowed)})",
                )
    return sid


def attest_clean_program_caller(
    store: Any,
    *,
    env: Mapping[str, Any] | None = None,
    cgroup_file: str | os.PathLike[str] | None = None,
    ns_link: str | os.PathLike[str] | None = None,
    config_path: str | os.PathLike[str] | None = None,
) -> str:
    """Attest either an I-3 session caller OR I-13 job:oc-archive-daily (act 'dev_artifacts_clean')."""
    from engine.identity import (
        IdentityRefused,
        SESSION_ENV_VARS,
        attested_unit,
        load_non_session_actors,
    )

    active_env = os.environ if env is None else env
    has_session_env = any(
        isinstance(active_env.get(name), str) and bool(str(active_env.get(name)).strip())
        for name in SESSION_ENV_VARS
    )
    if has_session_env:
        return attest_session_caller(store, env=active_env)

    try:
        kind, bare_unit = attested_unit(
            cgroup_file=cgroup_file,
            ns_link=ns_link,
            environ=active_env,
            config_path=config_path,
        )
        actors = load_non_session_actors(config_path=config_path)
    except IdentityRefused as error:
        raise DevArtifactsRefused(error.code, error.message) from None

    actor = f"{kind}:{bare_unit}"
    row = actors.get(f"{bare_unit}.service") or {}
    if actor != "job:oc-archive-daily" or "dev_artifacts_clean" not in (row.get("acts") or ()):
        raise DevArtifactsRefused(
            "not_attested",
            f"dev_artifacts clean requires an attested session or job:oc-archive-daily (dev_artifacts_clean), got {actor!r}",
        )
    return actor


# ----------------------------------------------------------------------------- first-class git checks


def _run_git(
    cwd: str,
    *args: str,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    read_only: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run one git command with zero subprocess timeout; raise DevArtifactsRefused on OSError."""
    cmd = ["git", "--no-optional-locks", "-C", cwd, *args] if read_only else ["git", "-C", cwd, *args]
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
        raise DevArtifactsRefused("git_failed", f"git {' '.join(args)} failed in {cwd}: {error}") from None


def _parse_worktree_porcelain(stdout: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for block in stdout.strip().split("\n\n"):
        if not block.strip():
            continue
        item: dict[str, Any] = {}
        for line in block.splitlines():
            key, _, val = line.partition(" ")
            item[key] = val
        if "worktree" in item:
            item["worktree"] = os.path.realpath(item["worktree"])
            entries.append(item)
    return entries


def inspect_git_checkout(
    path: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    """Ask git directly whether `path` is non-git, bare, primary checkout, standalone clone, or linked worktree."""
    target = canonical_path(path)
    if not os.path.isdir(target):
        return {
            "exists": os.path.lexists(target),
            "is_git": False,
            "is_bare": False,
            "inside_work_tree": False,
            "toplevel": None,
            "git_dir": None,
            "common_dir": None,
            "is_linked_worktree": False,
            "worktrees": [],
            "primary_worktree": None,
            "error": None,
        }

    probe = _run_git(
        target,
        "rev-parse",
        "--is-bare-repository",
        "--is-inside-work-tree",
        "--git-dir",
        "--git-common-dir",
        runner=runner,
        read_only=True,
    )
    if probe.returncode != 0:
        detail = (probe.stderr or probe.stdout or "").strip()
        dot_git = os.path.lexists(os.path.join(target, ".git"))
        if not dot_git and probe.returncode == 128 and "not a git repository" in detail.lower():
            return {
                "exists": True,
                "is_git": False,
                "is_bare": False,
                "inside_work_tree": False,
                "toplevel": None,
                "git_dir": None,
                "common_dir": None,
                "is_linked_worktree": False,
                "worktrees": [],
                "primary_worktree": None,
                "error": None,
            }
        return {
            "exists": True,
            "is_git": True,
            "is_bare": False,
            "inside_work_tree": False,
            "toplevel": None,
            "git_dir": None,
            "common_dir": None,
            "is_linked_worktree": False,
            "worktrees": [],
            "primary_worktree": None,
            "error": detail or f"git rev-parse exited {probe.returncode}",
        }

    lines = [ln.strip() for ln in probe.stdout.splitlines() if ln.strip()]
    if len(lines) < 4:
        return {
            "exists": True,
            "is_git": True,
            "is_bare": False,
            "inside_work_tree": False,
            "toplevel": None,
            "git_dir": None,
            "common_dir": None,
            "is_linked_worktree": False,
            "worktrees": [],
            "primary_worktree": None,
            "error": f"unexpected git rev-parse output: {probe.stdout!r}",
        }

    is_bare = lines[0] == "true"
    inside_work_tree = lines[1] == "true"
    git_dir = os.path.realpath(os.path.join(target, lines[2]))
    common_dir = os.path.realpath(os.path.join(target, lines[3]))

    toplevel: str | None = None
    if inside_work_tree and not is_bare:
        top = _run_git(target, "rev-parse", "--show-toplevel", runner=runner, read_only=True)
        if top.returncode != 0 or not top.stdout.strip():
            detail = (top.stderr or top.stdout or "").strip() or f"exit {top.returncode}"
            return {
                "exists": True,
                "is_git": True,
                "is_bare": is_bare,
                "inside_work_tree": inside_work_tree,
                "toplevel": None,
                "git_dir": git_dir,
                "common_dir": common_dir,
                "is_linked_worktree": False,
                "worktrees": [],
                "primary_worktree": None,
                "error": f"git rev-parse --show-toplevel failed: {detail}",
            }
        toplevel = os.path.realpath(top.stdout.strip())

    worktrees: list[dict[str, Any]] = []
    primary_worktree: str | None = None
    wt_proc = _run_git(target, "worktree", "list", "--porcelain", runner=runner, read_only=True)
    if wt_proc.returncode == 0:
        worktrees = _parse_worktree_porcelain(wt_proc.stdout)
        if worktrees:
            primary_worktree = worktrees[0]["worktree"]

    is_linked = bool(inside_work_tree and not is_bare and git_dir != common_dir)
    return {
        "exists": True,
        "is_git": True,
        "is_bare": is_bare,
        "inside_work_tree": inside_work_tree,
        "toplevel": toplevel,
        "git_dir": git_dir,
        "common_dir": common_dir,
        "is_linked_worktree": is_linked,
        "worktrees": worktrees,
        "primary_worktree": primary_worktree,
        "error": None,
    }


def check_git_clean(
    path: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[bool, str, str]:
    """Confirm no modified/staged changes, no untracked files, and no stash entries via git."""
    status_proc = _run_git(path, "status", "--porcelain=v1", "--untracked-files=all", runner=runner, read_only=True)
    if status_proc.returncode != 0:
        detail = (status_proc.stderr or status_proc.stdout or "").strip() or f"exit {status_proc.returncode}"
        return False, "git_status_failed", detail
    dirty_lines = [ln for ln in status_proc.stdout.splitlines() if ln.strip()]
    if dirty_lines:
        untracked = sum(1 for ln in dirty_lines if ln.startswith("?? "))
        tracked = len(dirty_lines) - untracked
        if tracked == 0:
            return False, "git_untracked", f"{untracked} untracked file(s)"
        return False, "git_dirty", f"{tracked} modified/staged and {untracked} untracked path(s)"

    stash_proc = _run_git(path, "stash", "list", runner=runner, read_only=True)
    if stash_proc.returncode != 0:
        detail = (stash_proc.stderr or stash_proc.stdout or "").strip() or f"exit {stash_proc.returncode}"
        return False, "git_stash_check_failed", detail
    stashes = [ln for ln in stash_proc.stdout.splitlines() if ln.strip()]
    if stashes:
        return False, "git_stash_present", f"{len(stashes)} stash entry(s)"
    return True, "", ""


def check_merged_in_origin_main(
    path: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[bool, str, str]:
    """Confirm refs/remotes/origin/main exists and HEAD is an ancestor of refs/remotes/origin/main."""
    ref = _run_git(path, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main", runner=runner, read_only=True)
    if ref.returncode != 0:
        return False, "origin_main_missing", "refs/remotes/origin/main is not present"

    anc = _run_git(path, "merge-base", "--is-ancestor", "HEAD", "refs/remotes/origin/main", runner=runner, read_only=True)
    if anc.returncode == 0:
        return True, "", ""
    if anc.returncode == 1:
        return False, "not_merged_in_origin_main", "HEAD is not merged into origin/main"
    detail = (anc.stderr or anc.stdout or "").strip() or f"exit {anc.returncode}"
    return False, "git_merge_check_failed", detail


def check_commits_on_remotes(
    path: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[bool, str, str]:
    """Confirm HEAD exists, remote-tracking refs exist, and all local branch/HEAD commits are on remote refs."""
    head = _run_git(path, "rev-parse", "--verify", "--quiet", "HEAD", runner=runner, read_only=True)
    if head.returncode != 0:
        return False, "unborn_head", "HEAD has no commit"

    remotes = _run_git(path, "for-each-ref", "refs/remotes", runner=runner, read_only=True)
    if remotes.returncode != 0:
        detail = (remotes.stderr or remotes.stdout or "").strip() or f"exit {remotes.returncode}"
        return False, "git_remote_check_failed", detail
    if not remotes.stdout.strip():
        return False, "no_remote_refs", "clone has no remote-tracking refs under refs/remotes"

    unpushed = _run_git(path, "rev-list", "--branches", "HEAD", "--not", "--remotes", runner=runner, read_only=True)
    if unpushed.returncode != 0:
        detail = (unpushed.stderr or unpushed.stdout or "").strip() or f"exit {unpushed.returncode}"
        return False, "git_remote_check_failed", detail
    commits = [ln for ln in unpushed.stdout.splitlines() if ln.strip()]
    if commits:
        return False, "unpushed_local_commits", f"{len(commits)} local commit(s) not on any remote ref"
    return True, "", ""


# ----------------------------------------------------------------------------- first-class /proc check


def _proc_stat(pid_dir: Path) -> tuple[str | None, int | None, OSError | None]:
    """Read state and ppid after comm's closing parenthesis in /proc/<pid>/stat."""
    stat_path = pid_dir / "stat"
    try:
        raw = stat_path.read_text(encoding="ascii", errors="replace")
    except (FileNotFoundError, ProcessLookupError):
        return None, None, None
    except OSError as error:
        return None, None, error
    rparen = raw.rfind(")")
    if rparen < 0:
        return None, None, None
    fields = raw[rparen + 1 :].split()
    try:
        ppid = int(fields[1])
    except (IndexError, ValueError):
        ppid = None
    return (fields[0] if fields else None), ppid, None


def _token_references_root(token: str, canonical_root: str) -> bool:
    """True iff `token` names a path equal to or inside `canonical_root` (exact path boundaries)."""
    candidates = [token]
    if "=" in token:
        candidates.append(token.split("=", 1)[1])
    if token.startswith("-C") and len(token) > 2:
        candidates.append(token[2:])

    for cand in candidates:
        if not cand or not cand.startswith("/"):
            continue
        norm = os.path.normpath(cand)
        if _is_same_or_under(norm, canonical_root):
            return True
        if os.path.lexists(cand):
            if _is_same_or_under(os.path.realpath(cand), canonical_root):
                return True

    # Also catch shell command strings such as `bash -c "cd /path/to/root && ..."`.
    start = 0
    root_len = len(canonical_root)
    while True:
        idx = token.find(canonical_root, start)
        if idx < 0:
            return False
        left_ok = idx == 0 or token[idx - 1] in _PATH_BOUNDARY_LEFT
        end_idx = idx + root_len
        right_ok = (
            end_idx == len(token)
            or token[end_idx] == "/"
            or token[end_idx] in _PATH_BOUNDARY_RIGHT
        )
        if left_ok and right_ok:
            return True
        start = idx + 1


# @beacon[
#   id=oc_dev_artifacts@check_proc_in_use,
#   slice_labels=opc-trim,opc-engine-stores,
#   kind=ast,
#   comment=Single OS /proc scan under Design §3.9.10: one live stat ppid walk from self exempts only self and ancestors from cmdline matching; own-UID cwd checks still include them. Every other live PID keeps the same cmdline matcher. Skips exited PIDs and zombies (Z/X/x), holds on unreadable /proc root or positive readable matches, and counts unreadable per-PID entries in proc_unreadable without holding or double-counting discovery reads (Desk D-744 rev 1).,
# ]
def check_proc_in_use(
    root_path: str,
    *,
    proc_root: Path = Path("/proc"),
    self_pid: int | None = None,
    my_uid: int | None = None,
) -> tuple[bool, str, str, int]:
    """Check readable cwd and cmdline use, exempting OS-proven self/ancestor cmdlines only.

    Own-UID cwd checks still include self and ancestors. Count unreadable per-PID
    entries in `proc_unreadable` without holding (Desk D-744 rev 1).
    """
    canonical_root = canonical_path(root_path)
    pid_self = os.getpid() if self_pid is None else int(self_pid)
    uid_self = os.geteuid() if my_uid is None else int(my_uid)

    try:
        entries = os.listdir(proc_root)
    except OSError as error:
        return False, "proc_unreadable", f"cannot list {proc_root}: {error}", 0

    ancestry_pids = {pid_self}
    ancestor = pid_self
    while True:
        _, ppid, _ = _proc_stat(proc_root / str(ancestor))
        if ppid is None or ppid <= 0 or ppid in ancestry_pids:
            break
        ancestry_pids.add(ppid)
        ancestor = ppid

    proc_unreadable = 0
    pids = sorted(int(name) for name in entries if name.isdigit())
    for pid in pids:
        pid_dir = proc_root / str(pid)
        try:
            st = pid_dir.stat()
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            proc_unreadable += 1
            continue

        own_uid = st.st_uid == uid_self
        state, _, stat_err = _proc_stat(pid_dir)
        if state in ("Z", "X", "x"):
            continue
        if stat_err is not None and own_uid:
            if not pid_dir.exists():
                continue
            proc_unreadable += 1

        # Exempt only this invocation's OS-proven ancestry from cmdline matching.
        if pid not in ancestry_pids:
            raw_cmd: bytes | None = None
            try:
                raw_cmd = (pid_dir / "cmdline").read_bytes()
            except (FileNotFoundError, ProcessLookupError):
                if not pid_dir.exists():
                    continue
                if own_uid:
                    proc_unreadable += 1
            except OSError:
                if not pid_dir.exists():
                    continue
                proc_unreadable += 1

            if raw_cmd:
                for raw_tok in raw_cmd.split(b"\x00"):
                    if not raw_tok:
                        continue
                    tok = raw_tok.decode("utf-8", errors="replace")
                    if _token_references_root(tok, canonical_root):
                        return (
                            False,
                            "proc_cmdline_in_use",
                            f"pid {pid}: cmdline references {canonical_root}",
                            proc_unreadable,
                        )

        # Check cwd across own-UID live PIDs, including self and ancestors.
        if own_uid:
            cwd_target: str | None = None
            try:
                cwd_target = os.readlink(pid_dir / "cwd")
            except (FileNotFoundError, ProcessLookupError):
                if not pid_dir.exists():
                    continue
                state_after, _, _ = _proc_stat(pid_dir)
                if state_after in ("Z", "X", "x"):
                    continue
                proc_unreadable += 1
            except OSError:
                if not pid_dir.exists():
                    continue
                state_after, _, _ = _proc_stat(pid_dir)
                if state_after in ("Z", "X", "x"):
                    continue
                proc_unreadable += 1

            if cwd_target is not None:
                cleaned = cwd_target[:-10] if cwd_target.endswith(" (deleted)") else cwd_target
                norm_cwd = os.path.normpath(cleaned)
                if _is_same_or_under(norm_cwd, canonical_root):
                    return (
                        False,
                        "proc_cwd_in_use",
                        f"pid {pid}: cwd {cwd_target} is inside {canonical_root}",
                        proc_unreadable,
                    )
                if os.path.lexists(cleaned) and _is_same_or_under(os.path.realpath(cleaned), canonical_root):
                    return (
                        False,
                        "proc_cwd_in_use",
                        f"pid {pid}: cwd {cwd_target} resolves inside {canonical_root}",
                        proc_unreadable,
                    )

    return True, "", "", proc_unreadable


# ----------------------------------------------------------------------------- Room / Store helpers


def _room_dev_roots_checked(room: Any, **kwargs: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    call_kwargs = dict(kwargs)
    cursor: str | None = call_kwargs.pop("cursor", None)
    seen_cursors: set[str] = set()
    if cursor is not None:
        seen_cursors.add(cursor)
    while True:
        req = dict(call_kwargs)
        if cursor is not None:
            req["cursor"] = cursor
        ans = room.dev_roots(**req)
        if not isinstance(ans, dict) or ans.get("ok") is not True or ans.get("error"):
            err = ans.get("error") if isinstance(ans, dict) and isinstance(ans.get("error"), dict) else {}
            code = (ans.get("code") if isinstance(ans, dict) else None) or err.get("code") or "room_unavailable"
            msg = (ans.get("message") if isinstance(ans, dict) else None) or err.get("message") or str(ans)
            raise DevArtifactsRefused(str(code), f"Room.dev_roots failed: {msg}")
        raw_items = ans.get("items")
        if raw_items is not None and not isinstance(raw_items, list):
            raise DevArtifactsRefused(
                "room_unavailable",
                f"Room.dev_roots returned non-list items: {type(raw_items).__name__}",
            )
        items.extend(raw_items or ())
        if not ans.get("has_more"):
            return items
        nxt = ans.get("next_cursor")
        if not isinstance(nxt, str) or not nxt or nxt in seen_cursors:
            raise DevArtifactsRefused(
                "room_unavailable",
                "Room.dev_roots signalled has_more with missing or non-advancing next_cursor",
            )
        seen_cursors.add(nxt)
        cursor = nxt


def _room_all_program_ids(room: Any) -> list[str]:
    program_ids: list[str] = []
    cursor: str | None = None
    while True:
        page = room.programs(limit=200, cursor=cursor, include_sealed=True, live=False)
        if not isinstance(page, dict) or page.get("ok") is not True or page.get("error"):
            err = page.get("error") if isinstance(page, dict) and isinstance(page.get("error"), dict) else {}
            code = (page.get("code") if isinstance(page, dict) else None) or err.get("code") or "room_unavailable"
            msg = (page.get("message") if isinstance(page, dict) else None) or err.get("message") or str(page)
            raise DevArtifactsRefused(str(code), f"Room.programs failed: {msg}")
        for row in page.get("items") or ():
            if isinstance(row, dict) and isinstance(row.get("id"), str):
                program_ids.append(row["id"])
        if not page.get("has_more"):
            return program_ids
        cursor = page.get("next_cursor")
        if not cursor:
            raise DevArtifactsRefused("room_unavailable", "Room.programs signalled has_more without next_cursor")


def _room_program_checked(room: Any, program: str) -> dict[str, Any]:
    ans = room.program(program, live=False)
    if not isinstance(ans, dict) or ans.get("ok") is not True or ans.get("error"):
        err = ans.get("error") if isinstance(ans, dict) and isinstance(ans.get("error"), dict) else {}
        code = (ans.get("code") if isinstance(ans, dict) else None) or err.get("code") or "room_unavailable"
        msg = (ans.get("message") if isinstance(ans, dict) else None) or err.get("message") or str(ans)
        raise DevArtifactsRefused(str(code), f"Room.program({program}) failed: {msg}")
    data = ans.get("data")
    if not isinstance(data, dict):
        raise DevArtifactsRefused("room_unavailable", f"Room.program({program}) returned non-dict data")
    return data


def _room_program_has_keep(room: Any, program: str) -> bool:
    subject = f"program:{program}"
    cursor: str | None = None
    while True:
        page = room.marks(kind="keep", subject=subject, limit=100, cursor=cursor)
        if not isinstance(page, dict) or page.get("ok") is not True or page.get("error"):
            err = page.get("error") if isinstance(page, dict) and isinstance(page.get("error"), dict) else {}
            code = (page.get("code") if isinstance(page, dict) else None) or err.get("code") or "marks_unreadable"
            msg = (page.get("message") if isinstance(page, dict) else None) or err.get("message") or str(page)
            raise DevArtifactsRefused(str(code), f"Room.marks(keep, {subject}) failed: {msg}")
        if page.get("items"):
            return True
        if not page.get("has_more"):
            return False
        cursor = page.get("next_cursor")
        if not cursor:
            raise DevArtifactsRefused("marks_unreadable", "Room.marks signalled has_more without next_cursor")


def _mark_removed(store: Any, root_path: str, *, removed_at: str, removed_by: str) -> None:
    with store.write("dev_roots") as tx:
        tx.execute(
            "UPDATE dev_roots SET state = 'removed', removed_at = ?, removed_by = ? "
            "WHERE root_path = ? AND state = 'active'",
            (removed_at, removed_by, root_path),
        )


# ----------------------------------------------------------------------------- public verbs


# @beacon[
#   id=oc_dev_artifacts@add,
#   slice_labels=opc-trim,opc-engine-stores,
#   kind=ast,
#   comment=Register one owned scratch folder or disposable clone in Store module dev_roots for a program under Design §3.9.10: attests I-3 session caller, canonicalizes path, refuses primary checkouts/repository roots and already-recorded active paths, and commits one active dev_roots row with repo_path=NULL.,
# ]
def add(
    program: str,
    path: str,
    *,
    kind: str = "scratch",
    store: Any = None,
    room: Any = None,
    env: Mapping[str, Any] | None = None,
    repos_root: str | os.PathLike[str] | None = None,
    scratch_root: str | os.PathLike[str] | None = None,
    now_fn: Callable[[], datetime] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    """Register one owned `scratch` folder or disposable `clone` in `dev_roots` (`state='active'`)."""
    from engine.dev_roots import schema as dev_roots_schema
    from engine.room import Room
    from engine.store import Store

    canon_prog = canonical_program(program)
    if kind not in ("scratch", "clone"):
        raise DevArtifactsRefused(
            "invalid_argument",
            f"dev_artifacts add accepts kind 'scratch' or 'clone' (use `oc.sh worktree add` for worktrees), got {kind!r}",
        )
    canon_root = canonical_path(path)
    canon_repos = _default_repos_root() if repos_root is None else canonical_path(repos_root)
    canon_scratch = _default_scratch_root() if scratch_root is None else canonical_path(scratch_root)

    opened_store = Store.open() if store is None else None
    active_store = opened_store if opened_store is not None else store
    try:
        caller = attest_session_caller(active_store, env=env)
        dev_roots_schema.ensure(active_store)
        active_room = room if room is not None else Room.over(active_store)

        if _is_direct_repo_under_repos_root(canon_root, canon_repos, canon_scratch):
            raise DevArtifactsRefused(
                "primary_checkout_refused",
                f"refusing primary checkout or top-level root: {canon_root}",
            )

        git_info = inspect_git_checkout(canon_root, runner=runner)
        if kind == "scratch":
            if git_info["is_git"] or os.path.lexists(os.path.join(canon_root, ".git")):
                raise DevArtifactsRefused(
                    "repository_root_refused",
                    f"scratch root must never be a git repository or checkout: {canon_root}",
                )
        else:
            if not git_info["exists"] or not git_info["is_git"] or git_info["error"]:
                raise DevArtifactsRefused(
                    "not_a_git_repository",
                    f"clone path must be an existing git repository root: {canon_root}"
                    + (f" ({git_info['error']})" if git_info["error"] else ""),
                )
            if git_info["is_bare"]:
                raise DevArtifactsRefused("primary_checkout_refused", f"refusing bare repository: {canon_root}")
            if git_info["is_linked_worktree"]:
                raise DevArtifactsRefused(
                    "linked_worktree_refused",
                    f"path is a linked git worktree; register worktrees via `oc.sh worktree add`: {canon_root}",
                )
            if git_info["toplevel"] != canon_root:
                raise DevArtifactsRefused(
                    "not_repository_root",
                    f"clone path must be the clone repository root (toplevel={git_info['toplevel']}): {canon_root}",
                )
            if len(git_info["worktrees"]) > 1 and git_info["primary_worktree"] == canon_root:
                raise DevArtifactsRefused(
                    "primary_checkout_refused",
                    f"refusing primary checkout with linked worktrees: {canon_root}",
                )

        existing = _room_dev_roots_checked(active_room, root_path=canon_root, state="active")
        if existing:
            raise DevArtifactsRefused(
                "already_recorded",
                f"active dev_roots row already exists for {canon_root} (program {existing[0]['program']})",
            )

        now_iso = _utc_iso(now_fn)
        with active_store.write("dev_roots") as tx:
            cur = tx.execute(
                """INSERT INTO dev_roots (
                       root_path, program, kind, repo_path, state,
                       created_by, created_at, removed_at, removed_by
                   ) VALUES (?, ?, ?, NULL, 'active', ?, ?, NULL, NULL)
                   ON CONFLICT(root_path) DO UPDATE SET
                       program = excluded.program,
                       kind = excluded.kind,
                       repo_path = NULL,
                       state = 'active',
                       created_by = excluded.created_by,
                       created_at = excluded.created_at,
                       removed_at = NULL,
                       removed_by = NULL
                   WHERE dev_roots.state = 'removed'""",
                (canon_root, canon_prog, kind, caller, now_iso),
            )
            if cur.rowcount != 1:
                raise DevArtifactsRefused("already_recorded", f"active dev_roots row already exists for {canon_root}")

        return {
            "ok": True,
            "root_path": canon_root,
            "program": canon_prog,
            "kind": kind,
            "repo_path": None,
            "state": "active",
            "created_by": caller,
            "created_at": now_iso,
        }
    finally:
        if opened_store is not None:
            opened_store.close()


# @beacon[
#   id=oc_dev_artifacts@list_roots,
#   slice_labels=opc-trim,opc-engine-stores,
#   kind=ast,
#   comment=Pure read-only development-root listing strictly via keyset-paginated Room.dev_roots (and paginated Room.programs when --program and --path are omitted so unbounded Room.dev_roots is never called).,
# ]
def list_roots(
    *,
    program: str | None = None,
    state: str | None = None,
    root_path: str | None = None,
    limit: int = 200,
    room: Any = None,
    store: Any = None,
) -> dict[str, Any]:
    """Read-only display of `dev_roots` strictly through `Room.dev_roots`."""
    from engine.room import Room

    if state is not None and state not in ("active", "removed"):
        raise DevArtifactsRefused("invalid_argument", f"state must be 'active' or 'removed', got {state!r}")
    canon_prog = canonical_program(program) if program is not None else None
    canon_root = canonical_path(root_path) if root_path is not None else None

    opened_room = None
    if room is not None:
        active_room = room
    elif store is not None:
        active_room = Room.over(store)
    else:
        opened_room = Room.open()
        active_room = opened_room

    try:
        if canon_root is not None:
            items = _room_dev_roots_checked(
                active_room,
                root_path=canon_root,
                program=canon_prog,
                state=state,
                limit=limit,
            )
        elif canon_prog is not None:
            items = _room_dev_roots_checked(
                active_room,
                program=canon_prog,
                state=state,
                limit=limit,
            )
        else:
            items = []
            for pid in _room_all_program_ids(active_room):
                items.extend(_room_dev_roots_checked(active_room, program=pid, state=state, limit=limit))
            items.sort(key=lambda r: (str(r.get("program", "")), str(r.get("state", "")), str(r.get("root_path", ""))))
        return {
            "ok": True,
            "program": canon_prog,
            "state": state,
            "root_path": canon_root,
            "items": items,
        }
    finally:
        if opened_room is not None:
            opened_room.store.close()


def _evaluate_recorded_root(
    row: Mapping[str, Any],
    *,
    repos_root: str,
    scratch_root: str,
    proc_root: Path,
    self_pid: int | None,
    my_uid: int | None,
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> tuple[bool, str, str, dict[str, Any]]:
    """Evaluate one active dev_roots row at the act; returns (eligible, reason, detail, extra)."""
    root_path = str(row["root_path"])
    kind = str(row["kind"])

    if not os.path.lexists(root_path):
        return True, "", "", {"already_absent_on_disk": True}

    if kind == "worktree":
        git_info = inspect_git_checkout(root_path, runner=runner)
        if git_info["error"] or not git_info["is_linked_worktree"] or git_info["toplevel"] != root_path:
            return (
                False,
                "not_a_linked_worktree",
                git_info["error"] or f"git does not report {root_path} as a linked worktree root",
                {},
            )
        ok, code, detail = check_git_clean(root_path, runner=runner)
        if not ok:
            return False, code, detail, {}
        ok, code, detail = check_merged_in_origin_main(root_path, runner=runner)
        if not ok:
            return False, code, detail, {}
        ok, code, detail, proc_unreadable = check_proc_in_use(
            root_path, proc_root=proc_root, self_pid=self_pid, my_uid=my_uid
        )
        if not ok:
            return False, code, detail, {"proc_unreadable": proc_unreadable}
        return True, "", "", {
            "primary_worktree": row.get("repo_path") or git_info["primary_worktree"],
            "proc_unreadable": proc_unreadable,
        }

    if kind == "clone":
        if _is_direct_repo_under_repos_root(root_path, repos_root, scratch_root):
            return False, "primary_checkout_refused", f"refusing primary checkout under repos_root: {root_path}", {}
        git_info = inspect_git_checkout(root_path, runner=runner)
        if git_info["error"] or not git_info["is_git"] or git_info["is_bare"] or git_info["is_linked_worktree"]:
            return (
                False,
                "not_a_disposable_clone",
                git_info["error"] or f"{root_path} is not a standalone non-bare git clone",
                {},
            )
        if git_info["toplevel"] != root_path:
            return False, "not_repository_root", f"clone path is not repository toplevel: {root_path}", {}
        if len(git_info["worktrees"]) > 1 and git_info["primary_worktree"] == root_path:
            return False, "primary_checkout_refused", f"refusing repository owning linked worktrees: {root_path}", {}
        ok, code, detail = check_git_clean(root_path, runner=runner)
        if not ok:
            return False, code, detail, {}
        ok, code, detail = check_commits_on_remotes(root_path, runner=runner)
        if not ok:
            return False, code, detail, {}
        ok, code, detail, proc_unreadable = check_proc_in_use(
            root_path, proc_root=proc_root, self_pid=self_pid, my_uid=my_uid
        )
        if not ok:
            return False, code, detail, {"proc_unreadable": proc_unreadable}
        return True, "", "", {"proc_unreadable": proc_unreadable}

    if kind == "scratch":
        if not _is_strictly_under(root_path, scratch_root):
            return (
                False,
                "outside_scratch_root",
                f"{root_path} is not strictly under configured scratch root {scratch_root}",
                {},
            )
        git_info = inspect_git_checkout(root_path, runner=runner)
        if git_info["is_git"] or os.path.lexists(os.path.join(root_path, ".git")):
            return False, "scratch_is_git_repo", f"scratch path must never be a git repo: {root_path}", {}
        ok, code, detail, proc_unreadable = check_proc_in_use(
            root_path, proc_root=proc_root, self_pid=self_pid, my_uid=my_uid
        )
        if not ok:
            return False, code, detail, {"proc_unreadable": proc_unreadable}
        return True, "", "", {"proc_unreadable": proc_unreadable}

    return False, "unknown_kind", f"unsupported dev_roots kind: {kind!r}", {}


def _clean_program(
    target: str,
    *,
    apply: bool,
    store: Any,
    room: Any,
    env: Mapping[str, Any] | None,
    cgroup_file: str | os.PathLike[str] | None,
    ns_link: str | os.PathLike[str] | None,
    config_path: str | os.PathLike[str] | None,
    repos_root: str,
    scratch_root: str,
    proc_root: Path,
    self_pid: int | None,
    my_uid: int | None,
    now_fn: Callable[[], datetime] | None,
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> dict[str, Any]:
    from engine.dev_roots import schema as dev_roots_schema
    from engine.room import Room
    from engine.store import Store

    canon_prog = canonical_program(target)
    opened_store = Store.open() if (store is None and (apply or room is None)) else None
    active_store = opened_store if opened_store is not None else store
    active_room = room if room is not None else Room.over(active_store)
    try:
        caller: str | None = None
        if apply:
            caller = attest_clean_program_caller(
                active_store,
                env=env,
                cgroup_file=cgroup_file,
                ns_link=ns_link,
                config_path=config_path,
            )
            dev_roots_schema.ensure(active_store)

        prog_row = _room_program_checked(active_room, canon_prog)
        if prog_row.get("lifecycle") != "sealed":
            raise DevArtifactsRefused(
                "program_not_sealed",
                f"program {canon_prog} lifecycle is {prog_row.get('lifecycle')!r}, expected 'sealed'",
            )
        if _room_program_has_keep(active_room, canon_prog):
            raise DevArtifactsRefused(
                "program_kept",
                f"program {canon_prog} carries an active keep mark",
            )

        rows = _room_dev_roots_checked(active_room, program=canon_prog, state="active")
        removed: list[dict[str, Any]] = []
        would_remove: list[dict[str, Any]] = []
        held: list[dict[str, Any]] = []
        proc_unreadable_total = 0

        for row in rows:
            root_path = str(row["root_path"])
            kind = str(row["kind"])
            eligible, reason, detail, extra = _evaluate_recorded_root(
                row,
                repos_root=repos_root,
                scratch_root=scratch_root,
                proc_root=proc_root,
                self_pid=self_pid,
                my_uid=my_uid,
                runner=runner,
            )
            row_proc_unreadable = int(extra.get("proc_unreadable", 0))
            proc_unreadable_total += row_proc_unreadable
            if not eligible:
                held_item: dict[str, Any] = {
                    "root_path": root_path,
                    "kind": kind,
                    "reason": reason,
                    "detail": detail,
                }
                if row_proc_unreadable:
                    held_item["proc_unreadable"] = row_proc_unreadable
                held.append(held_item)
                continue

            if extra.get("already_absent_on_disk"):
                if not apply:
                    would_remove.append({"root_path": root_path, "kind": kind, "note": "already_absent_on_disk"})
                    continue
                now_iso = _utc_iso(now_fn)
                _mark_removed(active_store, root_path, removed_at=now_iso, removed_by=str(caller))
                removed.append(
                    {
                        "root_path": root_path,
                        "kind": kind,
                        "note": "already_absent_on_disk",
                        "removed_at": now_iso,
                        "removed_by": caller,
                    }
                )
                continue

            if not apply:
                would_item: dict[str, Any] = {"root_path": root_path, "kind": kind}
                if row_proc_unreadable:
                    would_item["proc_unreadable"] = row_proc_unreadable
                would_remove.append(would_item)
                continue

            if kind == "worktree":
                primary = str(extra["primary_worktree"])
                proc = _run_git(primary, "worktree", "remove", root_path, runner=runner, read_only=False)
                if proc.returncode != 0:
                    err_txt = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
                    held_err: dict[str, Any] = {
                        "root_path": root_path,
                        "kind": kind,
                        "reason": "git_worktree_remove_failed",
                        "detail": err_txt,
                    }
                    if row_proc_unreadable:
                        held_err["proc_unreadable"] = row_proc_unreadable
                    held.append(held_err)
                    continue
            else:
                try:
                    shutil.rmtree(root_path)
                except OSError as error:
                    held_rm: dict[str, Any] = {
                        "root_path": root_path,
                        "kind": kind,
                        "reason": "rmtree_failed",
                        "detail": str(error),
                    }
                    if row_proc_unreadable:
                        held_rm["proc_unreadable"] = row_proc_unreadable
                    held.append(held_rm)
                    continue

            now_iso = _utc_iso(now_fn)
            _mark_removed(active_store, root_path, removed_at=now_iso, removed_by=str(caller))
            removed_item: dict[str, Any] = {
                "root_path": root_path,
                "kind": kind,
                "removed_at": now_iso,
                "removed_by": caller,
            }
            if row_proc_unreadable:
                removed_item["proc_unreadable"] = row_proc_unreadable
            removed.append(removed_item)

        counts = dict(sorted(Counter(item["reason"] for item in held).items()))
        return {
            "ok": True,
            "mode": "program",
            "program": canon_prog,
            "apply": bool(apply),
            "actor": caller,
            "removed": removed,
            "would_remove": would_remove,
            "held": held,
            "held_by_reason": counts,
            "proc_unreadable": proc_unreadable_total,
        }
    finally:
        if opened_store is not None:
            opened_store.close()


def _clean_path(
    path: str,
    *,
    apply: bool,
    store: Any,
    room: Any,
    env: Mapping[str, Any] | None,
    proc_root: Path,
    self_pid: int | None,
    my_uid: int | None,
    now_fn: Callable[[], datetime] | None,
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> dict[str, Any]:
    """Attested-session-only cleanup for an explicit non-primary worktree path (pre-C7 / hand-created)."""
    from engine.room import Room
    from engine.store import Store

    canon_root = canonical_path(path)
    opened_store = Store.open() if (store is None and apply) else None
    active_store = opened_store if opened_store is not None else store
    try:
        caller: str | None = None
        if apply:
            caller = attest_session_caller(active_store, env=env)

        if not os.path.lexists(canon_root):
            raise DevArtifactsRefused("path_not_found", f"path does not exist on disk: {canon_root}")

        git_info = inspect_git_checkout(canon_root, runner=runner)
        if git_info["error"] or not git_info["is_git"] or git_info["is_bare"]:
            raise DevArtifactsRefused(
                "not_a_linked_worktree",
                git_info["error"] or f"path is not a linked git worktree: {canon_root}",
            )
        if not git_info["is_linked_worktree"] or git_info["toplevel"] != canon_root:
            raise DevArtifactsRefused(
                "primary_checkout_refused" if git_info["toplevel"] == canon_root else "not_a_linked_worktree",
                f"refusing path that is not a non-primary linked worktree root: {canon_root}",
            )
        linked_entries = git_info["worktrees"][1:]
        if not git_info["primary_worktree"] or not any(e["worktree"] == canon_root for e in linked_entries):
            raise DevArtifactsRefused(
                "not_a_linked_worktree",
                f"git worktree list does not confirm {canon_root} as a linked worktree",
            )

        held: list[dict[str, Any]] = []
        proc_unreadable = 0
        ok, code, detail = check_git_clean(canon_root, runner=runner)
        if not ok:
            held.append({"root_path": canon_root, "kind": "worktree", "reason": code, "detail": detail})
        else:
            ok, code, detail = check_merged_in_origin_main(canon_root, runner=runner)
            if not ok:
                held.append({"root_path": canon_root, "kind": "worktree", "reason": code, "detail": detail})
            else:
                ok, code, detail, proc_unreadable = check_proc_in_use(
                    canon_root,
                    proc_root=proc_root,
                    self_pid=self_pid,
                    my_uid=my_uid,
                )
                if not ok:
                    held.append({"root_path": canon_root, "kind": "worktree", "reason": code, "detail": detail})

        if held:
            counts = dict(sorted(Counter(item["reason"] for item in held).items()))
            return {
                "ok": True,
                "mode": "path",
                "root_path": canon_root,
                "apply": bool(apply),
                "actor": caller,
                "removed": [],
                "would_remove": [],
                "held": held,
                "held_by_reason": counts,
                "proc_unreadable": proc_unreadable,
            }

        if not apply:
            return {
                "ok": True,
                "mode": "path",
                "root_path": canon_root,
                "apply": False,
                "actor": None,
                "removed": [],
                "would_remove": [{"root_path": canon_root, "kind": "worktree"}],
                "held": [],
                "held_by_reason": {},
                "proc_unreadable": proc_unreadable,
            }

        primary = str(git_info["primary_worktree"])
        proc = _run_git(primary, "worktree", "remove", canon_root, runner=runner, read_only=False)
        if proc.returncode != 0:
            err_txt = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
            raise DevArtifactsRefused("git_worktree_remove_failed", f"git worktree remove failed: {err_txt}")

        now_iso = _utc_iso(now_fn)
        # If a dev_roots active row happens to exist for this path, keep the single store truthful.
        active_room = room if room is not None else Room.over(active_store)
        existing_rows = _room_dev_roots_checked(active_room, root_path=canon_root, state="active")
        if existing_rows:
            _mark_removed(active_store, canon_root, removed_at=now_iso, removed_by=str(caller))

        return {
            "ok": True,
            "mode": "path",
            "root_path": canon_root,
            "apply": True,
            "actor": caller,
            "removed": [
                {
                    "root_path": canon_root,
                    "kind": "worktree",
                    "repo_path": primary,
                    "removed_at": now_iso,
                    "removed_by": caller,
                }
            ],
            "would_remove": [],
            "held": [],
            "held_by_reason": {},
            "proc_unreadable": proc_unreadable,
        }
    finally:
        if opened_store is not None:
            opened_store.close()


# @beacon[
#   id=oc_dev_artifacts@clean,
#   slice_labels=opc-trim,opc-engine-stores,
#   kind=ast,
#   comment=Clean development roots for a sealed unkept program (keyset-paginated Room.dev_roots, attested I-3 session or job:oc-archive-daily dev_artifacts_clean, marking ENOENT rows removed as already_absent_on_disk, checking git/scratch + single OS /proc pass reporting unreadable per-PID entries honestly in proc_unreadable without holding per Desk D-744 rev 1) or an explicit hand-created worktree path (--path, attested I-3 session only, failing closed on post-removal Room.dev_roots errors); apply=False runs a read-only preview.,
# ]
def clean(
    target: str | None = None,
    *,
    path: str | None = None,
    apply: bool = False,
    store: Any = None,
    room: Any = None,
    env: Mapping[str, Any] | None = None,
    cgroup_file: str | os.PathLike[str] | None = None,
    ns_link: str | os.PathLike[str] | None = None,
    config_path: str | os.PathLike[str] | None = None,
    repos_root: str | os.PathLike[str] | None = None,
    scratch_root: str | os.PathLike[str] | None = None,
    proc_root: Path = Path("/proc"),
    self_pid: int | None = None,
    my_uid: int | None = None,
    now_fn: Callable[[], datetime] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    """Clean active `dev_roots` for a sealed program or an explicit non-primary worktree `--path`."""
    if bool(target) == bool(path):
        raise DevArtifactsRefused(
            "invalid_argument",
            "clean requires either a program handle or --path, not both or neither",
        )
    if path is not None:
        return _clean_path(
            path,
            apply=bool(apply),
            store=store,
            room=room,
            env=env,
            proc_root=proc_root,
            self_pid=self_pid,
            my_uid=my_uid,
            now_fn=now_fn,
            runner=runner,
        )
    canon_repos = _default_repos_root() if repos_root is None else canonical_path(repos_root)
    canon_scratch = _default_scratch_root() if scratch_root is None else canonical_path(scratch_root)
    return _clean_program(
        str(target),
        apply=bool(apply),
        store=store,
        room=room,
        env=env,
        cgroup_file=cgroup_file,
        ns_link=ns_link,
        config_path=config_path,
        repos_root=canon_repos,
        scratch_root=canon_scratch,
        proc_root=proc_root,
        self_pid=self_pid,
        my_uid=my_uid,
        now_fn=now_fn,
        runner=runner,
    )


# ----------------------------------------------------------------------------- CLI


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oc.sh dev_artifacts",
        description="Register, list, or clean first-class development roots (Design §3.9.10).",
    )
    sub = parser.add_subparsers(dest="verb", required=True)

    p_add = sub.add_parser("add", help="Register an owned scratch folder or disposable clone.")
    p_add.add_argument("--program", required=True, help="Program handle ([ap:CORE]).")
    p_add.add_argument("--kind", required=True, choices=("scratch", "clone"), help="Root kind (scratch or clone).")
    p_add.add_argument("--path", required=True, help="Disk path of the development root.")

    p_list = sub.add_parser("list", help="List recorded development roots via Room.dev_roots.")
    p_list.add_argument("--program", default=None, help="Filter to one program handle ([ap:CORE]).")
    p_list.add_argument("--state", default=None, choices=("active", "removed"), help="Filter by state.")
    p_list.add_argument("--path", default=None, help="Look up one canonical root_path.")
    p_list.add_argument("--limit", type=int, default=200, help="Page size for Room.dev_roots pagination (<= 500).")

    p_clean = sub.add_parser("clean", help="Clean development roots for a sealed program or explicit --path.")
    p_clean.add_argument("target", nargs="?", default=None, help="Program handle ([ap:CORE]).")
    p_clean.add_argument("--path", default=None, help="Explicit non-primary worktree path (attested session only).")
    p_clean.add_argument("--apply", action="store_true", help="Remove eligible roots (dry run by default).")
    return parser


# @beacon[
#   id=oc_dev_artifacts@main,
#   slice_labels=opc-trim,opc-engine-stores,
#   kind=ast,
#   comment=CLI entrypoint for oc.sh dev_artifacts add|list|clean over Store module dev_roots and Room.dev_roots.,
# ]
def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for `oc.sh dev_artifacts add|list|clean`."""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.verb == "add":
            result = add(args.program, args.path, kind=args.kind)
        elif args.verb == "list":
            result = list_roots(
                program=args.program,
                state=args.state,
                root_path=args.path,
                limit=int(args.limit),
            )
        else:
            result = clean(args.target, path=args.path, apply=bool(args.apply))
    except DevArtifactsRefused as error:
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
