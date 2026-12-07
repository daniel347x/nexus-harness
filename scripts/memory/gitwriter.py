"""The memory's exact-path writer, sharing nexus-data's export lock (§6)."""
from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
import time
from typing import Callable

from oc_export_git import Busy, GitError, Repo


def _paths(repo: Repo, paths) -> list[str]:
    """Keep writes and recovery inside memory/, except the root README."""
    result = sorted(paths)
    root = repo.path.resolve()
    for rel in result:
        path = PurePosixPath(rel)
        if (path.is_absolute() or ".." in path.parts
                or not (rel == "README.md" or (path.parts and path.parts[0] == "memory" and len(path.parts) > 1))
                or not (repo.path / rel).resolve().is_relative_to(root)):
            raise ValueError(f"memory path required: {rel}")
    return result


def _commit(repo: Repo, message: str) -> str | None:
    if not repo.staged():
        return None
    repo.git("-c", "user.name=nexus-data memory", "-c", "user.email=nexus-data@localhost",
             "commit", "-q", "--no-verify", "--no-status", "-F", "-", input_text=message)
    return repo.head()


# @beacon[
#   id=memory-gitwriter@recover,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Under the caller's export lock commits only surviving intent paths with the memory author then clears the intent.,
# ]
def recover(repo: Repo, state_dir: Path) -> str | None:
    """Recover an interrupted write. The caller must already hold repo's lock."""
    intent = Path(state_dir) / "git-intent.json"
    if not intent.exists():
        return None
    record = json.loads(intent.read_text(encoding="utf-8"))
    paths = _paths(repo, record["paths"])
    paths = [rel for rel in paths if (repo.path / rel).exists()]
    try:
        if repo.staged():
            repo.reset_index()
        repo.add(paths)
        sha = _commit(repo, f"memory · recovered · {len(paths)} files\n\n"
                      "Reason: recovered an interrupted memory write\n"
                      "Level: -\nWritten-By: memory recovery\n")
    except BaseException:
        repo.reset_index()
        raise
    intent.unlink()
    return sha


# @beacon[
#   id=memory-gitwriter@MemoryWriter,
#   slice_labels=opc-memory,opc-export,opc-desk-rulings,
#   kind=ast,
#   comment=The one writer of nexus-data/memory/ (the Desk, claims, horizon, modes, README seed): _lock tries the export's writer.lock every 2 s up to lock_wait_s (900 s) with no queue or turn, then raises Busy; git-intent.json is written only once the lock is held, so a wait that ends or is killed persists nothing. Under the lock: recover, staging reset, prepare from HEAD (a callable), write, exact add, memory-authored commit; never pushes.,
# ]
class MemoryWriter:
    """One intent-backed writer, with locked post-recovery batch preparation."""

    def __init__(self, nexus_path: Path, state_dir: Path, *,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self.nexus_path = Path(nexus_path)
        self.state_dir = Path(state_dir)
        self.sleep = sleep
        self.clock = clock

    def _lock(self, repo: Repo, wait_s: float) -> None:
        deadline = self.clock() + wait_s
        while True:
            try:
                repo.lock(wait=False)
                return
            except Busy:
                remaining = deadline - self.clock()
                if remaining <= 0:
                    raise Busy(f"nexus-data busy: {wait_s:g} s") from None
                self.sleep(min(2, remaining))

    def commit(self, files: dict[str, bytes] | Callable[[Repo], tuple[dict[str, bytes], str]],
               message: str = "", *,
               lock_wait_s: float = 900) -> str | None:
        """Commit exact bytes, or prepare (files, message) from recovered HEAD.

        A callable receives the locked Repo once, after intent recovery and
        staging cleanup. Return the SHA, or None for unchanged bytes; never push.
        """
        repo = Repo(self.nexus_path)
        paths = None if callable(files) else _paths(repo, files)
        self._lock(repo, lock_wait_s)
        intent = self.state_dir / "git-intent.json"
        try:
            recover(repo, self.state_dir)
            if repo.staged():
                repo.reset_index()
            if callable(files):
                files, message = files(repo)
                paths = _paths(repo, files)
            try:
                self.state_dir.mkdir(parents=True, exist_ok=True)
                side = intent.with_name(".git-intent.json.tmp")
                side.write_text(json.dumps({"paths": paths, "message": message,
                                            "at": int(time.time() * 1000)}, ensure_ascii=False) + "\n",
                                encoding="utf-8")
                os.replace(side, intent)
                for rel in paths:
                    repo.write(rel, files[rel])
                repo.add(paths)
                sha = _commit(repo, message)
            except BaseException:
                repo.reset_index()
                raise
            intent.unlink()
            return sha
        finally:
            repo.unlock()
