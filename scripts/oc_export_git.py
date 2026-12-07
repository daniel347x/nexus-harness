#!/usr/bin/env python3
"""nexus-data's committer: exact paths, never a status, one writer at a time.

The export never walks the working tree (on E: through WSL every file costs a slow call, and the tree grows by about
90,000 files a year). It adds the paths it wrote, removes the paths it removed, reads what is committed from the object
store (`ls-tree`, `grep` on HEAD), and asks `diff --cached` whether anything changed. A run that changed nothing makes
no commit.
"""
from __future__ import annotations

import fcntl
import os
from pathlib import Path
import subprocess

from oc_export_layout import GITATTRIBUTES, NEXUSIGNORE, REPO_README

GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
IDENTITY = ("nexus-data export", "nexus-data@localhost")


class GitError(RuntimeError):
    pass


class Busy(RuntimeError):
    """Another export holds the repository: one writer at a time."""


# @beacon[
#   id=oc-export-git@Repo,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=nexus-data's committer: exact paths only (add, rm, mv), never a status or a working-tree walk; what is committed is read from the object store (ls-tree, show, grep HEAD); one writer at a time: lock() is an exclusive flock on .git/nexus-export/writer.lock with no queue, turn or priority, raising Busy at once when held (every waiter polls it itself); a file is written beside, then renamed; init once with no line-ending conversion and gc.auto 0; the nightly sweep runs housekeeping (git gc, up to 3600 s) in the foreground under its writer lock.,
# ]
class Repo:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = None

    # ------------------------------------------------------------------ plumbing
    def git(self, *args: str, input_text: str | None = None, check: bool = True, timeout: int = 600) -> str:
        env = {**os.environ, **GIT_ENV}
        done = subprocess.run(["git", "-C", str(self.path), *args], input=input_text, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", env=env, timeout=timeout)
        if check and done.returncode != 0:
            raise GitError(f"git {' '.join(args[:3])}: {(done.stderr or done.stdout).strip()[:400]}")
        return done.stdout if check else (done.returncode, done.stdout)

    @property
    def git_dir(self) -> Path:
        return self.path / ".git"

    def exists(self) -> bool:
        return (self.path / ".git").is_dir()

    def state_dir(self) -> Path:
        """Local bookkeeping inside .git: never committed, never walked by Git."""
        folder = self.git_dir / "nexus-export"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    # ------------------------------------------------------------------ one writer at a time
    def lock(self, *, wait: bool = False):
        handle = open(self.state_dir() / "writer.lock", "a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            handle.close()
            raise Busy(f"another export holds {self.path}") from None
        self._lock = handle
        return self

    def unlock(self):
        if self._lock:
            self._lock.close()
            self._lock = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.unlock()

    # ------------------------------------------------------------------ creation, once
    def init(self) -> None:
        """git init, no line-ending conversion, a README, a .nexusignore and .gitattributes, one first commit."""
        self.path.mkdir(parents=True, exist_ok=True)
        if not self.exists():
            self.git("init", "-q", "-b", "main")
        for key, value in (("core.autocrlf", "false"), ("core.safecrlf", "false"), ("core.quotepath", "false"),
                           ("user.name", IDENTITY[0]), ("user.email", IDENTITY[1]), ("gc.auto", "0"),
                           ("commit.gpgsign", "false"), ("core.untrackedCache", "false")):
            self.git("config", key, value)
        written = []
        for name, text in (("README.md", REPO_README), (".nexusignore", NEXUSIGNORE), (".gitattributes", GITATTRIBUTES)):
            target = self.path / name
            if not target.exists():
                target.write_bytes(text.encode("utf-8"))
                written.append(name)
        if written:
            self.add(written)
        if self.head() is None:
            self.commit("nexus-data · created\n\nReason: created by oc.sh export run\n", allow_empty=True)

    # ------------------------------------------------------------------ reading what is committed
    def head(self) -> str | None:
        code, out = self.git("rev-parse", "--verify", "-q", "HEAD", check=False)
        return out.strip() if code == 0 and out.strip() else None

    def head_message(self) -> str:
        return self.git("log", "-1", "--format=%B") if self.head() else ""

    def ls_dirs(self, prefix: str) -> list[str]:
        """Every committed directory under `prefix` (recursive), from the object store."""
        if not self.head():
            return []
        out = self.git("ls-tree", "-r", "-d", "--name-only", "HEAD", "--", prefix)
        return [line for line in out.splitlines() if line]

    def ls_files(self, prefix: str) -> list[str]:
        if not self.head():
            return []
        out = self.git("ls-tree", "-r", "--name-only", "HEAD", "--", prefix)
        return [line for line in out.splitlines() if line]

    def show(self, path: str) -> str | None:
        code, out = self.git("show", f"HEAD:{path}", check=False)
        return out if code == 0 else None

    def log_messages(self, grep: str, limit: int = 500) -> list[str]:
        if not self.head():
            return []
        out = self.git("log", f"-{limit}", f"--grep={grep}", "--format=%B%x00")
        return [m.strip() for m in out.split("\x00") if m.strip()]

    # ------------------------------------------------------------------ writing
    def write(self, rel: str, data: bytes) -> bool:
        """Write beside, then rename: a reader or a killed run never sees half a file. True when the bytes changed."""
        target = self.path / rel
        try:
            if target.read_bytes() == data:
                return False
        except (FileNotFoundError, IsADirectoryError):
            pass
        target.parent.mkdir(parents=True, exist_ok=True)
        side = target.with_name(f".{target.name}.nexus-tmp")
        side.write_bytes(data)
        os.replace(side, target)
        return True

    def add(self, paths: list[str]) -> None:
        for start in range(0, len(paths), 200):
            chunk = paths[start:start + 200]
            if chunk:
                self.git("add", "--", *chunk)

    def remove(self, paths: list[str]) -> None:
        for start in range(0, len(paths), 200):
            chunk = paths[start:start + 200]
            if chunk:
                self.git("rm", "-q", "--ignore-unmatch", "--", *chunk)

    def move(self, src: str, dst: str) -> None:
        (self.path / dst).parent.mkdir(parents=True, exist_ok=True)
        self.git("mv", "-k", "--", src, dst)

    def staged(self) -> bool:
        code, _ = self.git("diff", "--cached", "--quiet", check=False)
        return code == 1

    def staged_names(self) -> list[str]:
        out = self.git("diff", "--cached", "--name-status", "-M")
        return [line for line in out.splitlines() if line]

    def commit(self, message: str, *, allow_empty: bool = False) -> str:
        args = ["commit", "-q", "--no-verify", "--no-status", "-F", "-"]
        if allow_empty:
            args.insert(1, "--allow-empty")
        self.git(*args, input_text=message)
        return self.head() or ""

    def reset_index(self) -> None:
        """Drop whatever a failed program staged (the index back to HEAD, the working tree untouched and unwalked),
        so the next program's commit holds only its own paths."""
        if self.head():
            self.git("read-tree", "HEAD")

    def housekeeping(self) -> None:
        """Git's own housekeeping, once a night in the sweep, in the foreground under its writer lock.
        Never inside a commit (gc.auto is 0 for commits); no detached gc may outlive the oneshot sweep."""
        self.git("-c", "gc.auto=6700", "-c", "gc.autoDetach=false", "gc", "--auto", "--quiet", timeout=3600)
