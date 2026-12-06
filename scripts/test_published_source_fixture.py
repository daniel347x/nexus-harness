"""Shared isolated Git-source test fixture for published runtime source tests.

Builds a real local bare Git remote (``origin``), a canonical primary clone, a linked Git
worktree, an optional NEXUS bare remote + canonical clone, and an isolated temporary runtime
root under ``tmp_path`` — never touching ``/var/lib/opencode-companion/runtime`` or ``$HOME``.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

WORKTREE_REPO = Path(__file__).resolve().parent.parent


def write_bound_snapshot_manifest(
    root: Path,
    *,
    commit: str | None = None,
    tree: str | None = None,
    checkout: Path | None = None,
    repository: str = "opencode-companion",
) -> dict[str, object]:
    """Write a valid .published-source.json manifest so a staged test tree runs as a bound snapshot."""
    resolved_root = root.resolve()
    resolved_checkout = (checkout or root).resolve()
    manifest: dict[str, object] = {
        "schema": 1,
        "repository": repository,
        "remote": "origin",
        "branch": "main",
        "commit": commit or hashlib.sha256(str(resolved_root).encode("utf-8")).hexdigest()[:40],
        "tree": tree or hashlib.sha256(b"tree:" + str(resolved_root).encode("utf-8")).hexdigest()[:40],
        "root": str(resolved_root),
        "checkout": str(resolved_checkout),
    }
    resolved_root.mkdir(parents=True, exist_ok=True)
    (resolved_root / ".published-source.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def stage_bound_worktree_view(
    dest: Path,
    *,
    checkout: Path = WORKTREE_REPO,
    real_dirs: tuple[str, ...] = ("scripts", "proxy", "transcription-pane"),
) -> Path:
    """Create a lightweight bound-snapshot view of a checkout using real wrapper dirs and symlinks.

    Wrapper directories (`scripts/`, `proxy/`, `transcription-pane/`) are real directories so POSIX
    `dirname "$0"` and `$HERE/../.published-source.json` resolve to `dest` rather than the unbound
    checkout, while every file inside resolves directly to the worktree's exact bytes.
    """
    resolved_checkout = checkout.resolve()
    if (dest / ".published-source.json").is_file():
        return dest
    dest.mkdir(parents=True, exist_ok=True)
    real_set = set(real_dirs)
    for entry in sorted(resolved_checkout.iterdir(), key=lambda p: p.name):
        if entry.name in (".git", ".published-source.json"):
            continue
        target = dest / entry.name
        if entry.name in real_set and entry.is_dir():
            target.mkdir(exist_ok=True)
            for child in sorted(entry.iterdir(), key=lambda p: p.name):
                link = target / child.name
                if not link.exists() and not link.is_symlink():
                    link.symlink_to(child)
        elif not target.exists() and not target.is_symlink():
            target.symlink_to(entry)
    write_bound_snapshot_manifest(dest, checkout=resolved_checkout)
    return dest


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Published Source Test",
        "GIT_AUTHOR_EMAIL": "published-source-test@example.invalid",
        "GIT_COMMITTER_NAME": "Published Source Test",
        "GIT_COMMITTER_EMAIL": "published-source-test@example.invalid",
    }
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd} (exit {proc.returncode}): {proc.stderr.strip()}")
    return proc.stdout.strip()


def _write_files(root: Path, files: dict[str, str | bytes], executable: set[str] | None = None) -> None:
    exec_set = executable or set()
    for rel, content in files.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            dest.write_bytes(content)
        else:
            dest.write_text(content, encoding="utf-8")
        if rel in exec_set or rel.endswith(".sh"):
            dest.chmod(0o755)


def render_isolated_source_entry(runtime_root: Path, nexus_repo: Path) -> str:
    """Return the worktree's real source_entry.sh configured for an isolated temp runtime/NEXUS path."""
    raw = (WORKTREE_REPO / "scripts" / "source_entry.sh").read_text(encoding="utf-8")
    raw = raw.replace(
        '_DEFAULT_RUNTIME_ROOT="/var/lib/opencode-companion/runtime"',
        f'_DEFAULT_RUNTIME_ROOT="{runtime_root}"',
        1,
    )
    raw = raw.replace(
        '_DEFAULT_NEXUS_REPO="/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools"',
        f'_DEFAULT_NEXUS_REPO="{nexus_repo}"',
        1,
    )
    return raw


@dataclass
class PublishedSourceHarness:
    """Real bare remote + canonical primary clone + linked worktree + isolated runtime root."""

    base_dir: Path
    remote_bare: Path
    primary: Path
    worktree: Path
    runtime_root: Path
    nexus_remote: Path
    nexus_primary: Path
    initial_commit: str
    initial_nexus_commit: str

    def head_commit(self, repo: Path | None = None) -> str:
        return _git(repo or self.primary, "rev-parse", "HEAD")

    def origin_main(self, repo: Path | None = None) -> str:
        return _git(repo or self.primary, "rev-parse", "refs/remotes/origin/main")

    def remote_main(self, bare: Path | None = None) -> str:
        return _git(bare or self.remote_bare, "rev-parse", "refs/heads/main")

    def commit_and_push_from_worktree(
        self,
        files: dict[str, str | bytes],
        message: str = "advance origin/main from worktree",
        *,
        executable: set[str] | None = None,
        update_tracking: bool = True,
    ) -> str:
        """Commit in the linked worktree and push directly to origin/main while leaving primary HEAD behind."""
        _write_files(self.worktree, files, executable=executable)
        _git(self.worktree, "add", *list(files.keys()))
        _git(self.worktree, "commit", "-m", message)
        if update_tracking:
            _git(self.worktree, "push", "origin", "HEAD:main")
        else:
            # Push from an independent temp clone so primary's refs/remotes/origin/main stays stale until fetch.
            tmp_push = self.base_dir / f"pusher-{os.getpid()}-{len(list(self.base_dir.iterdir()))}"
            _git(self.base_dir, "clone", "--branch", "main", str(self.remote_bare), str(tmp_push))
            try:
                _write_files(tmp_push, files, executable=executable)
                _git(tmp_push, "add", *list(files.keys()))
                _git(tmp_push, "commit", "-m", message)
                _git(tmp_push, "push", "origin", "HEAD:main")
                return _git(tmp_push, "rev-parse", "HEAD")
            finally:
                shutil.rmtree(tmp_push, ignore_errors=True)
        return _git(self.worktree, "rev-parse", "HEAD")

    def push_remote_only(
        self,
        files: dict[str, str | bytes],
        message: str = "remote-only push to origin/main",
        *,
        executable: set[str] | None = None,
        nexus: bool = False,
    ) -> str:
        """Advance the bare remote's main branch without updating primary's local tracking ref or HEAD."""
        bare = self.nexus_remote if nexus else self.remote_bare
        tmp_push = self.base_dir / f"remote-pusher-{len(list(self.base_dir.iterdir()))}"
        _git(self.base_dir, "clone", "--branch", "main", str(bare), str(tmp_push))
        try:
            _write_files(tmp_push, files, executable=executable)
            _git(tmp_push, "add", *list(files.keys()))
            _git(tmp_push, "commit", "-m", message)
            _git(tmp_push, "push", "origin", "HEAD:main")
            return _git(tmp_push, "rev-parse", "HEAD")
        finally:
            shutil.rmtree(tmp_push, ignore_errors=True)

    def dirty_primary(self, files: dict[str, str | bytes]) -> None:
        """Write uncommitted local changes in the primary checkout."""
        _write_files(self.primary, files)

    def commit_primary_local_only(self, files: dict[str, str | bytes], message: str = "unpushed primary commit") -> str:
        """Make primary HEAD ahead of origin/main without pushing."""
        _write_files(self.primary, files)
        _git(self.primary, "add", *list(files.keys()))
        _git(self.primary, "commit", "-m", message)
        return _git(self.primary, "rev-parse", "HEAD")


def build_published_source_harness(
    tmp_path: Path,
    *,
    extra_companion_files: dict[str, str | bytes] | None = None,
    extra_nexus_files: dict[str, str | bytes] | None = None,
    prepare_runtime: bool = True,
) -> PublishedSourceHarness:
    """Create a complete isolated Git harness populated with worktree published_source.py and source_entry.sh."""
    base = tmp_path / "source-harness"
    base.mkdir(parents=True, exist_ok=True)
    remote_bare = base / "companion-origin.git"
    primary = base / "opencode-companion"
    worktree = base / "wt-feature"
    runtime_root = base / "runtime"
    nexus_remote = base / "nexus-origin.git"
    nexus_primary = base / "workflowy-nexus-mcp-tools"

    if prepare_runtime:
        (runtime_root / "blobs").mkdir(parents=True, exist_ok=True)

    # Bare companion remote + canonical primary clone
    _git(base, "init", "--bare", "--initial-branch=main", str(remote_bare))
    _git(base, "clone", str(remote_bare), str(primary))
    _git(primary, "checkout", "-B", "main")

    companion_files: dict[str, str | bytes] = {
        ".gitignore": "scripts/.oc_config.json\npackages/\n",
        "scripts/published_source.py": (WORKTREE_REPO / "scripts" / "published_source.py").read_text(encoding="utf-8"),
        "scripts/source_entry.sh": render_isolated_source_entry(runtime_root, nexus_primary),
    }
    if extra_companion_files:
        companion_files.update(extra_companion_files)
    _write_files(primary, companion_files, executable={"scripts/source_entry.sh"})
    _git(primary, "add", "-A")
    _git(primary, "commit", "-m", "initial published companion commit")
    _git(primary, "push", "-u", "origin", "main")
    initial_commit = _git(primary, "rev-parse", "HEAD")

    # Create gitignored live-data dirs/files in canonical primary checkout.
    (primary / "packages").mkdir(parents=True, exist_ok=True)
    (primary / "scripts" / ".oc_config.json").write_text('{"seq": 1}\n', encoding="utf-8")

    # Linked worktree branching from origin/main
    _git(primary, "worktree", "add", "-b", "feat/work", str(worktree), "refs/remotes/origin/main")

    # Bare NEXUS remote + canonical clone with workflowy-glimpse-cache plus unrelated large file outside subtree
    _git(base, "init", "--bare", "--initial-branch=main", str(nexus_remote))
    _git(base, "clone", str(nexus_remote), str(nexus_primary))
    _git(nexus_primary, "checkout", "-B", "main")
    nexus_files: dict[str, str | bytes] = {
        "workflowy-glimpse-cache/marked.min.js": "/* marked v1 */\n",
        "workflowy-glimpse-cache/katex/katex.min.css": ".katex{font-size:1em}\n",
        "workflowy-glimpse-cache/katex/fonts/KaTeX_Main-Regular.woff2": b"woff2-v1-bytes",
        "unrelated-outside-subtree/big.txt": "must-not-be-extracted\n",
    }
    if extra_nexus_files:
        nexus_files.update(extra_nexus_files)
    _write_files(nexus_primary, nexus_files)
    _git(nexus_primary, "add", "-A")
    _git(nexus_primary, "commit", "-m", "initial published nexus commit")
    _git(nexus_primary, "push", "-u", "origin", "main")
    initial_nexus_commit = _git(nexus_primary, "rev-parse", "HEAD")

    return PublishedSourceHarness(
        base_dir=base,
        remote_bare=remote_bare,
        primary=primary,
        worktree=worktree,
        runtime_root=runtime_root,
        nexus_remote=nexus_remote,
        nexus_primary=nexus_primary,
        initial_commit=initial_commit,
        initial_nexus_commit=initial_nexus_commit,
    )
