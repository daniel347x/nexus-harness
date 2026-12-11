#!/usr/bin/env python3
"""Published runtime source selection, lock-free materialization, and readback helpers.

Concentrates canonical ``refs/remotes/origin/main`` resolution, lock-free hard-linked Git
object materialization under ``/var/lib/opencode-companion/runtime``, declared live-data
symlinks, immutable identity lookup, canonical entry path resolution, process cmdline
commit parsing, and Manager App HTML asset stamping in one stdlib-only module.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import fcntl
import html as _html
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.request import urlopen

DEFAULT_RUNTIME_ROOT = Path("/var/lib/opencode-companion/runtime")
DEFAULT_E_WORKTREES_ROOT = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-worktrees")
MANIFEST_NAME = ".published-source.json"
PRUNE_LOCK_NAME = ".prune.lock"
PRUNE_STATUS_NAME = "status.json"
PRUNE_LATCH_NAME = "partners-latched.json"
SCHEMA_VERSION = 1
MODE_PUBLISHED = "published"
MODE_CHECKOUT_LOCAL = "checkout_local"
VALID_MODES = frozenset({MODE_PUBLISHED, MODE_CHECKOUT_LOCAL})
REMOTE_NAME = "origin"
BRANCH_NAME = "main"

# Pinned landed S11.3/S11.4 partner commit ([ap:1JAADD]):
# - S11.3: host health.implemented advertises 'context_tool_rebind'
# - S11.4: Manager App /api/pane-quiet companion_source.commit contains this commit
S11_3_HOST_CAPABILITY = "context_tool_rebind"
S11_4_APP_COMMIT = "1d0394b231c83bfcf4644f973361af43b5cf6b4a"

PRUNE_MAX_AGE_SECONDS = 24 * 3600
ORPHAN_STAGING_AGE_SECONDS = 3600
WORKTREE_SEAL_MIN_AGE_SECONDS = 7 * 86400
_ALLOWED_WORKTREE_IGNORED_DIRS = frozenset({"__pycache__", ".pytest_cache"})

DEFAULT_REPOSITORIES: dict[str, Path] = {
    "opencode-companion": Path("/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion"),
    "workflowy-nexus-mcp-tools": Path("/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools"),
}

NEXUS_SUBTREE = "workflowy-glimpse-cache"
COMPANION_LIVE_DATA_LINKS: tuple[str, ...] = (
    "scripts/.oc_config.json",
    "packages",
)

ERROR_CODES = frozenset({
    "unknown_repository",
    "git_fetch_failed",
    "ref_unavailable",
    "commit_unavailable",
    "materialize_failed",
    "runtime_root_unavailable",
    "manifest_invalid",
})

_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_CREDENTIAL_URL_RE = re.compile(r"(https?://)([^/\s@:]+(?::[^/\s@]+)?@)")
_CMDLINE_RUNTIME_RE = re.compile(
    r"(?:^|/)runtime/(?P<repo>opencode-companion|workflowy-nexus-mcp-tools)/(?P<commit>[0-9a-f]{40})(?:/|$)"
)
_CMDLINE_ROOT_INSTALL_RE = re.compile(r"(?:^|/)usr/local/lib/oc-(?:tripwire|memory-cap)/commits/([0-9a-f]{40})(?:/|$)")
_ORPHAN_TEMP_DIR_RE = re.compile(r"^\.(?:pruning|staging)-[0-9a-f]{40}-(\d+)(?:-.*)?$")
_WORKTREE_AP_PREFIX_RE = re.compile(r"^([A-Z0-9]{6})-")

_HTML_TOKEN_RE = re.compile(
    r"(?P<comment><!--.*?-->)"
    r"|(?P<script><script\b[^>]*>)(?P<script_body>.*?)(?P<script_end></script>)"
    r"|(?P<link><link\b[^>]*>)",
    re.IGNORECASE | re.DOTALL,
)
_HEAD_OPEN_RE = re.compile(
    r"(?P<comment><!--.*?-->)|(?P<head><head\b[^>]*>)",
    re.IGNORECASE | re.DOTALL,
)
_ATTR_RE = re.compile(
    r"""(?P<name>[a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:\s*=\s*(?:"(?P<dq>[^"]*)"|'(?P<sq>[^']*)'|(?P<uq>[^\s"'=<>`]+)))?""",
    re.DOTALL,
)


class SourceError(RuntimeError):
    """Typed published-source failure carrying a fixed error code and secret-free detail."""

    def __init__(self, code: str, message: str) -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"Unsupported SourceError code: {code!r}")
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class PublishedSource:
    """Immutable identity record for one materialized published Git commit."""

    schema: int
    repository: str
    remote: str
    branch: str
    commit: str
    tree: str
    root: Path
    checkout: Path
    mode: str = MODE_PUBLISHED

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "repository": self.repository,
            "remote": self.remote,
            "branch": self.branch,
            "commit": self.commit,
            "tree": self.tree,
            "root": str(self.root),
            "checkout": str(self.checkout),
            "mode": self.mode,
        }


def _is_hex40(value: Any) -> bool:
    return isinstance(value, str) and bool(_HEX40_RE.fullmatch(value))


def _sanitize_diagnostic(text: str | bytes | None) -> str:
    if text is None:
        return ""
    if isinstance(text, bytes):
        raw = text.decode("utf-8", errors="replace")
    else:
        raw = str(text)
    cleaned = _CREDENTIAL_URL_RE.sub(r"\1[redacted]@", raw)
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    joined = " | ".join(lines)
    return joined[:400]


def _validate_manifest_dict(
    data: Any,
    expected_root: Path,
    *,
    expected_repo: str | None = None,
    expected_commit: str | None = None,
    expected_tree: str | None = None,
) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None
    if data.get("schema") != SCHEMA_VERSION:
        return None
    repo = data.get("repository")
    if not isinstance(repo, str) or not repo:
        return None
    if expected_repo is not None and repo != expected_repo:
        return None
    if data.get("remote") != REMOTE_NAME or data.get("branch") != BRANCH_NAME:
        return None
    commit = data.get("commit")
    tree = data.get("tree")
    if not _is_hex40(commit) or not _is_hex40(tree):
        return None
    if expected_commit is not None and commit != expected_commit:
        return None
    if expected_tree is not None and tree != expected_tree:
        return None
    root_val = data.get("root")
    checkout_val = data.get("checkout")
    if not isinstance(root_val, str) or not root_val or not isinstance(checkout_val, str) or not checkout_val:
        return None
    try:
        if Path(root_val).resolve() != expected_root.resolve():
            return None
    except OSError:
        return None
    mode = data.get("mode", MODE_PUBLISHED)
    if not isinstance(mode, str) or mode not in VALID_MODES:
        raise SourceError(
            "manifest_invalid",
            f"Invalid published-source mode {mode!r} in {expected_root / MANIFEST_NAME}",
        )
    return {
        "schema": SCHEMA_VERSION,
        "repository": repo,
        "remote": REMOTE_NAME,
        "branch": BRANCH_NAME,
        "commit": commit,
        "tree": tree,
        "root": root_val,
        "checkout": checkout_val,
        "mode": mode,
    }


def _read_manifest(
    directory: Path,
    *,
    expected_repo: str | None = None,
    expected_commit: str | None = None,
    expected_tree: str | None = None,
    strict: bool = False,
) -> dict[str, Any] | None:
    """Read one directory's manifest; a strict caller fails closed on a present but invalid file."""
    manifest_path = directory / MANIFEST_NAME
    if not manifest_path.is_file():
        return None
    try:
        raw = manifest_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        if strict:
            raise SourceError(
                "manifest_invalid",
                f"Unreadable published-source manifest at {manifest_path}: {_sanitize_diagnostic(exc)}",
            ) from exc
        return None
    if strict and (not isinstance(data, dict) or data.get("schema") != SCHEMA_VERSION):
        raise SourceError(
            "manifest_invalid",
            f"Published-source manifest at {manifest_path} is not schema {SCHEMA_VERSION}",
        )
    return _validate_manifest_dict(
        data,
        directory,
        expected_repo=expected_repo,
        expected_commit=expected_commit,
        expected_tree=expected_tree,
    )


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def _default_prune_state_dir() -> Path:
    return Path.home() / ".local" / "state" / "opencode-companion" / "runtime-prune"


def _default_opencode_config() -> Path:
    return Path.home() / ".config" / "opencode" / "opencode.json"


def _default_worktrees_root() -> Path:
    return Path.home() / "oc-worktrees"


def _touch_manifest(directory: Path) -> None:
    """Stamp a published tree's manifest mtime to now before returning its root (P4 §11d S11.1)."""
    manifest_path = directory / MANIFEST_NAME
    try:
        os.utime(manifest_path, None)
    except OSError:
        pass


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _extract_runtime_trees(
    text: str,
    store_root: Path | None = None,
    repo_names: Sequence[str] = (),
) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    if not text:
        return found
    for match in _CMDLINE_RUNTIME_RE.finditer(text):
        found.add((match.group("repo"), match.group("commit")))
    if store_root is not None:
        names = sorted(set(repo_names) | set(DEFAULT_REPOSITORIES.keys()))
        if names:
            root_prefix = re.escape(str(store_root).rstrip("/"))
            repo_alt = "|".join(re.escape(name) for name in names)
            pat = re.compile(rf"{root_prefix}/(?P<repo>{repo_alt})/(?P<commit>[0-9a-f]{{40}})(?:/|$)")
            for match in pat.finditer(text):
                found.add((match.group("repo"), match.group("commit")))
    return found


def _running_runtime_trees(
    proc_root: Path,
    uid: int,
    store_root: Path,
    repo_names: Sequence[str],
) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return found
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            st = entry.stat()
        except OSError:
            continue
        if st.st_uid != uid:
            continue
        try:
            raw_cmdline = (entry / "cmdline").read_bytes()
        except OSError:
            raw_cmdline = b""
        if raw_cmdline:
            for part in raw_cmdline.split(b"\x00"):
                if part:
                    arg = part.decode("utf-8", errors="surrogateescape")
                    found.update(_extract_runtime_trees(arg, store_root, repo_names))
        try:
            cwd = os.readlink(entry / "cwd")
        except OSError:
            cwd = ""
        if cwd:
            found.update(_extract_runtime_trees(cwd, store_root, repo_names))
    return found


def _config_runtime_trees(
    opencode_config: Path,
    store_root: Path,
    repo_names: Sequence[str],
) -> set[tuple[str, str]]:
    try:
        raw = opencode_config.read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    cfg = json.loads(raw)
    if not isinstance(cfg, dict):
        raise ValueError(f"{opencode_config}: expected a JSON object")
    plugins = cfg.get("plugins")
    found: set[tuple[str, str]] = set()
    if isinstance(plugins, str):
        plugins = [plugins]
    if isinstance(plugins, list):
        for entry in plugins:
            candidates: list[str] = []
            if isinstance(entry, str):
                candidates.append(entry)
            elif isinstance(entry, dict):
                for key in ("path", "dir", "url"):
                    val = entry.get(key)
                    if isinstance(val, str):
                        candidates.append(val)
            for cand in candidates:
                cleaned = cand[7:] if cand.startswith("file://") else cand
                found.update(_extract_runtime_trees(cleaned, store_root, repo_names))
                try:
                    found.update(_extract_runtime_trees(str(Path(cleaned).resolve()), store_root, repo_names))
                except OSError:
                    pass
    return found


def _default_host_health_probe() -> dict[str, Any] | None:
    try:
        from claude_headless.client import Client, SOCKET_PATH

        sock = Path(os.environ.get("OC_CLAUDE_HOST_SOCKET", SOCKET_PATH))
        reply = Client(sock).request("health", deadline=time.monotonic() + 5)
        return reply if isinstance(reply, dict) else None
    except Exception:
        return None


def _default_app_status_probe() -> dict[str, Any] | None:
    try:
        with urlopen("http://127.0.0.1:9911/api/pane-quiet", timeout=5) as response:
            payload = json.load(response)
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None


def _default_seal_ledger_reader() -> dict[str, dict[str, Any]]:
    import oc_seal_ledger

    return oc_seal_ledger.read()


def _dir_allocated_bytes(root: Path, *, max_entries: int = 50_000) -> int:
    """Measure allocated bytes of a folder without following symlinks, bounded by max_entries."""
    seen: set[tuple[int, int]] = set()
    total = 0
    count = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            st = os.lstat(current)
        except OSError:
            continue
        is_link = stat.S_ISLNK(st.st_mode)
        is_dir = stat.S_ISDIR(st.st_mode) and not is_link
        if not is_dir and st.st_nlink > 1:
            inode_key = (st.st_dev, st.st_ino)
            if inode_key not in seen:
                seen.add(inode_key)
                total += st.st_blocks * 512
        else:
            total += st.st_blocks * 512
        if is_dir:
            try:
                with os.scandir(current) as listing:
                    for item in listing:
                        count += 1
                        if count > max_entries:
                            return total
                        stack.append(Path(item.path))
            except OSError:
                continue
    return total


def _worktree_status_clean(wt: Path, runner=subprocess.run) -> bool:
    """Return True iff `git status --porcelain --ignored -z` lists nothing except __pycache__/ and .pytest_cache/."""
    try:
        proc = runner(
            ["git", "-C", str(wt), "status", "--porcelain", "--ignored", "-z"],
            capture_output=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if proc.returncode != 0:
        return False
    raw = proc.stdout if isinstance(proc.stdout, bytes) else str(proc.stdout).encode("utf-8")
    for token in raw.split(b"\x00"):
        if not token:
            continue
        if len(token) < 4 or token[:3] != b"!! ":
            return False
        rel = token[3:].decode("utf-8", errors="surrogateescape").rstrip("/")
        parts = tuple(p for p in rel.split("/") if p)
        if not parts or not any(p in _ALLOWED_WORKTREE_IGNORED_DIRS for p in parts):
            return False
    return True


def _source_from_dict(data: dict[str, Any]) -> PublishedSource:
    return PublishedSource(
        schema=int(data["schema"]),
        repository=str(data["repository"]),
        remote=str(data["remote"]),
        branch=str(data["branch"]),
        commit=str(data["commit"]),
        tree=str(data["tree"]),
        root=Path(data["root"]),
        checkout=Path(data["checkout"]),
        mode=str(data.get("mode", MODE_PUBLISHED)),
    )


def _validate_relpath(relpath: str) -> Path:
    if not relpath or "\x00" in relpath or relpath.startswith("/"):
        raise SourceError("materialize_failed", f"Invalid tree entry path: {relpath!r}")
    rel = Path(relpath)
    if rel.is_absolute() or ".." in rel.parts:
        raise SourceError("materialize_failed", f"Unsafe tree entry path: {relpath!r}")
    return rel


def _parse_ls_tree(raw: bytes) -> tuple[list[tuple[str, str, str]], list[tuple[str, str]]]:
    regular_files: list[tuple[str, str, str]] = []
    symlinks: list[tuple[str, str]] = []
    for entry in raw.split(b"\x00"):
        if not entry:
            continue
        meta_bytes, sep, path_bytes = entry.partition(b"\t")
        if not sep:
            raise SourceError("materialize_failed", "Malformed git ls-tree output")
        parts = meta_bytes.decode("ascii", errors="strict").split(" ")
        if len(parts) != 3:
            raise SourceError("materialize_failed", f"Malformed git ls-tree header: {meta_bytes!r}")
        mode, obj_type, oid = parts
        relpath = path_bytes.decode("utf-8", errors="surrogateescape")
        _validate_relpath(relpath)
        if obj_type != "blob" or not _is_hex40(oid):
            raise SourceError("materialize_failed", f"Unsupported git tree entry {mode} {obj_type} for {relpath}")
        if mode in ("100644", "100755"):
            regular_files.append((relpath, oid, mode))
        elif mode == "120000":
            symlinks.append((relpath, oid))
        else:
            raise SourceError("materialize_failed", f"Unsupported git entry mode {mode} for {relpath}")
    return regular_files, symlinks


def _mode_suffix(git_mode: str) -> tuple[str, int]:
    if git_mode == "100755":
        return "0755", 0o755
    return "0644", 0o644


def _write_blob_atomic(blob_path: Path, data: bytes, file_mode: int) -> None:
    blob_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = blob_path.parent / f".tmp-{blob_path.name}-{os.getpid()}-{secrets.token_hex(6)}"
    try:
        with open(tmp_path, "wb") as handle:
            handle.write(data)
        os.chmod(tmp_path, file_mode)
        os.replace(tmp_path, blob_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _stream_blob_atomic(blob_path: Path, stream: Any, size: int, file_mode: int) -> None:
    blob_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = blob_path.parent / f".tmp-{blob_path.name}-{os.getpid()}-{secrets.token_hex(6)}"
    try:
        remaining = size
        with open(tmp_path, "wb") as handle:
            while remaining > 0:
                chunk = stream.read(min(remaining, 65536))
                if not chunk:
                    raise SourceError("materialize_failed", f"Truncated git cat-file stream for {blob_path.name}")
                handle.write(chunk)
                remaining -= len(chunk)
        os.chmod(tmp_path, file_mode)
        os.replace(tmp_path, blob_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _read_exact(stream: Any, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = stream.read(min(remaining, 65536))
        if not chunk:
            raise SourceError("materialize_failed", "Truncated git cat-file stream")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


class SourceStore:
    """Lock-free published-source store backed by a hard-linked content-addressed blob pool."""

    def __init__(
        self,
        repositories: dict[str, Path] | None = None,
        root: Path = DEFAULT_RUNTIME_ROOT,
        *,
        runner=subprocess.run,
    ) -> None:
        source_repos = DEFAULT_REPOSITORIES if repositories is None else repositories
        self.repositories: dict[str, Path] = {str(name): Path(path) for name, path in source_repos.items()}
        self.root = Path(root)
        self._runner = runner
        self._cache_lock = threading.Lock()
        self._latest_cache: dict[tuple[str, str], PublishedSource] = {}
        self._packed_refs_cache: dict[Path, tuple[tuple[int, int, int], dict[str, str]]] = {}

    def _checkout_for(self, repository: str) -> Path:
        if repository not in self.repositories:
            raise SourceError("unknown_repository", f"Unknown published-source repository: {repository}")
        return self.repositories[repository]

    def _run_git(
        self,
        checkout: Path,
        args: list[str],
        *,
        error_code: str,
        action: str,
        input_bytes: bytes | None = None,
    ) -> bytes:
        cmd = ["git", "-C", str(checkout), *args]
        kwargs: dict[str, Any] = {"capture_output": True, "check": False}
        if input_bytes is not None:
            kwargs["input"] = input_bytes
        try:
            result = self._runner(cmd, **kwargs)
        except OSError as exc:
            raise SourceError(error_code, f"Git {action} failed to launch for {checkout}: {exc}") from exc
        if result.returncode != 0:
            detail = _sanitize_diagnostic(getattr(result, "stderr", b""))
            suffix = f": {detail}" if detail else ""
            raise SourceError(error_code, f"Git {action} failed (exit {result.returncode}) for {checkout}{suffix}")
        stdout = result.stdout
        return stdout if isinstance(stdout, bytes) else str(stdout).encode("utf-8")

    def _read_packed_ref(self, git_dir: Path, ref_name: str) -> str | None:
        packed_path = git_dir / "packed-refs"
        try:
            st = packed_path.stat()
        except OSError:
            return None
        sig = (st.st_ino, st.st_mtime_ns, st.st_size)
        with self._cache_lock:
            cached = self._packed_refs_cache.get(packed_path)
            if cached is not None and cached[0] == sig:
                return cached[1].get(ref_name)
        try:
            raw = packed_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        refs: dict[str, str] = {}
        for line in raw.splitlines():
            if not line or line[0] in ("#", "^"):
                continue
            parts = line.split(None, 1)
            if len(parts) == 2 and _is_hex40(parts[0]):
                refs[parts[1].strip()] = parts[0]
        with self._cache_lock:
            self._packed_refs_cache[packed_path] = (sig, refs)
        return refs.get(ref_name)

    def _resolve_origin_main(self, repository: str, *, refresh: bool = False) -> str:
        checkout = self._checkout_for(repository)
        ref_name = f"refs/remotes/{REMOTE_NAME}/{BRANCH_NAME}"
        if refresh:
            self._run_git(
                checkout,
                ["fetch", "--quiet", REMOTE_NAME, BRANCH_NAME],
                error_code="git_fetch_failed",
                action=f"fetch {REMOTE_NAME} {BRANCH_NAME}",
            )
        elif self._runner is subprocess.run:
            git_dir = _git_common_dir(checkout)
            if git_dir is not None:
                loose_path = git_dir / "refs" / "remotes" / REMOTE_NAME / BRANCH_NAME
                try:
                    raw_loose = loose_path.read_text(encoding="ascii", errors="replace").strip()
                except FileNotFoundError:
                    packed_commit = self._read_packed_ref(git_dir, ref_name)
                    if packed_commit is not None and _is_hex40(packed_commit):
                        return packed_commit
                except OSError:
                    pass
                else:
                    if _is_hex40(raw_loose):
                        return raw_loose
        raw_commit = self._run_git(
            checkout,
            ["rev-parse", "--verify", f"{ref_name}^{{commit}}"],
            error_code="ref_unavailable",
            action=f"resolve {ref_name}",
        )
        commit = raw_commit.decode("ascii", errors="replace").strip()
        if not _is_hex40(commit):
            raise SourceError("ref_unavailable", f"Resolved non-commit ref value for {repository}: {commit!r}")
        return commit

    def _cache_latest(self, repository: str, commit: str, source: PublishedSource) -> None:
        key = (repository, commit)
        with self._cache_lock:
            if key in self._latest_cache:
                self._latest_cache[key] = source
                return
            repo_keys = [k for k in self._latest_cache if k[0] == repository]
            while len(repo_keys) >= 8:
                oldest = repo_keys.pop(0)
                self._latest_cache.pop(oldest, None)
            self._latest_cache[key] = source

    # @beacon[
    #   id=opc-source@select_published,
    #   slice_labels=opc-runtime-code,opc-basic,
    #   kind=ast,
    #   comment=Resolves canonical refs/remotes/origin/main once (fetching origin main first when refresh=True) via shared _resolve_origin_main, materializes that commit into the runtime store and stamps its manifest mtime to now before returning; raises typed SourceError on failure without checkout or older-commit fallback.,
    # ]
    def select_published(self, repository: str, *, refresh: bool = False) -> PublishedSource:
        commit = self._resolve_origin_main(repository, refresh=refresh)
        published = self.materialize(repository, commit)
        _touch_manifest(published.root)
        return published

    # @beacon[
    #   id=opc-source@latest_published,
    #   slice_labels=opc-runtime-code,opc-basic,
    #   kind=ast,
    #   comment=Resolves the newest locally published refs/remotes/origin/main commit with zero fetch and zero timer via shared _resolve_origin_main, stamping the tree's manifest mtime to now before returning on cache hit, materialized adoption or cold materialization; raises SourceError without checkout or stale fallback.,
    # ]
    def latest_published(self, repository: str) -> PublishedSource:
        commit = self._resolve_origin_main(repository, refresh=False)
        key = (repository, commit)
        with self._cache_lock:
            cached = self._latest_cache.get(key)
        if cached is not None and (cached.root / MANIFEST_NAME).is_file():
            _touch_manifest(cached.root)
            return cached
        target = self.root / repository / commit
        existing = _read_manifest(target, expected_repo=repository, expected_commit=commit)
        if existing is not None:
            _touch_manifest(target)
            resolved_source = _source_from_dict(existing)
            self._cache_latest(repository, commit, resolved_source)
            return resolved_source
        published = self.materialize(repository, commit)
        self._cache_latest(repository, commit, published)
        return published

    def _blob_path(self, oid: str, git_mode: str) -> Path:
        suffix, _ = _mode_suffix(git_mode)
        return self.root / "blobs" / oid[:2] / f"{oid}.{suffix}"

    def _populate_objects(
        self,
        checkout: Path,
        needed_blobs: dict[str, set[str]],
        symlink_oids: set[str],
    ) -> dict[str, str]:
        ordered_oids = sorted(set(needed_blobs.keys()) | symlink_oids)
        if not ordered_oids:
            return {}
        request_bytes = "".join(f"{oid}\n" for oid in ordered_oids).encode("ascii")
        symlink_targets: dict[str, str] = {}

        if self._runner is subprocess.run:
            try:
                proc = subprocess.Popen(
                    ["git", "-C", str(checkout), "cat-file", "--batch"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            except OSError as exc:
                raise SourceError("materialize_failed", f"Failed to launch git cat-file --batch: {exc}") from exc

            write_error: list[BaseException] = []

            def _feed_stdin() -> None:
                assert proc.stdin is not None
                try:
                    proc.stdin.write(request_bytes)
                except BaseException as exc:  # pragma: no cover - surfaced below
                    write_error.append(exc)
                finally:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass

            feeder = threading.Thread(target=_feed_stdin, daemon=True)
            feeder.start()
            try:
                assert proc.stdout is not None
                for expected_oid in ordered_oids:
                    header_line = proc.stdout.readline()
                    if not header_line:
                        raise SourceError("materialize_failed", f"Unexpected EOF reading blob {expected_oid}")
                    parts = header_line.decode("ascii", errors="replace").strip().split(" ")
                    if len(parts) != 3 or parts[0] != expected_oid or parts[1] != "blob":
                        raise SourceError("materialize_failed", f"Unexpected cat-file header for {expected_oid}: {header_line!r}")
                    size = int(parts[2])
                    modes = sorted(needed_blobs.get(expected_oid, ()))
                    if expected_oid in symlink_oids or len(modes) > 1:
                        data = _read_exact(proc.stdout, size)
                        if expected_oid in symlink_oids:
                            symlink_targets[expected_oid] = data.decode("utf-8", errors="surrogateescape")
                        for git_mode in modes:
                            _, file_mode = _mode_suffix(git_mode)
                            _write_blob_atomic(self._blob_path(expected_oid, git_mode), data, file_mode)
                    elif len(modes) == 1:
                        git_mode = modes[0]
                        _, file_mode = _mode_suffix(git_mode)
                        _stream_blob_atomic(self._blob_path(expected_oid, git_mode), proc.stdout, size, file_mode)
                    else:
                        _read_exact(proc.stdout, size)
                    trailer = proc.stdout.read(1)
                    if trailer != b"\n":
                        raise SourceError("materialize_failed", f"Malformed cat-file record trailer for {expected_oid}")
                stderr_bytes = proc.stderr.read() if proc.stderr is not None else b""
                returncode = proc.wait()
            finally:
                feeder.join(timeout=5.0)
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            if write_error:
                raise SourceError("materialize_failed", f"Failed writing git cat-file batch input: {write_error[0]}")
            if returncode != 0:
                detail = _sanitize_diagnostic(stderr_bytes)
                raise SourceError("materialize_failed", f"git cat-file --batch failed (exit {returncode}): {detail}")
            return symlink_targets

        # Custom injected runner path (tests).
        raw_batch = self._run_git(
            checkout,
            ["cat-file", "--batch"],
            error_code="materialize_failed",
            action="cat-file --batch",
            input_bytes=request_bytes,
        )
        pos = 0
        total = len(raw_batch)
        for expected_oid in ordered_oids:
            nl = raw_batch.find(b"\n", pos)
            if nl < 0:
                raise SourceError("materialize_failed", f"Truncated cat-file batch output at {expected_oid}")
            header = raw_batch[pos:nl].decode("ascii", errors="replace").strip().split(" ")
            pos = nl + 1
            if len(header) != 3 or header[0] != expected_oid or header[1] != "blob":
                raise SourceError("materialize_failed", f"Unexpected cat-file header for {expected_oid}: {header!r}")
            size = int(header[2])
            if pos + size + 1 > total:
                raise SourceError("materialize_failed", f"Truncated cat-file payload for {expected_oid}")
            data = raw_batch[pos : pos + size]
            pos += size
            if raw_batch[pos : pos + 1] != b"\n":
                raise SourceError("materialize_failed", f"Malformed cat-file trailer for {expected_oid}")
            pos += 1
            if expected_oid in symlink_oids:
                symlink_targets[expected_oid] = data.decode("utf-8", errors="surrogateescape")
            for git_mode in sorted(needed_blobs.get(expected_oid, ())):
                _, file_mode = _mode_suffix(git_mode)
                _write_blob_atomic(self._blob_path(expected_oid, git_mode), data, file_mode)
        return symlink_targets

    # @beacon[
    #   id=opc-source@materialize,
    #   slice_labels=opc-runtime-code,opc-stores,
    #   kind=ast,
    #   comment=Atomically materializes one exact Git commit into /var/lib/opencode-companion/runtime using a lock-free hard-linked blob pool (NEXUS scoped to workflowy-glimpse-cache) and declared live-data symlinks for scripts/.oc_config.json and packages/. Refetches and retries once if a pooled blob vanishes before os.link, and stamps the tree's manifest mtime to now before returning.,
    # ]
    def materialize(self, repository: str, commit: str) -> PublishedSource:
        checkout = self._checkout_for(repository)
        if not _is_hex40(commit):
            raise SourceError("commit_unavailable", f"Invalid commit SHA for {repository}: {commit!r}")
        raw_tree = self._run_git(
            checkout,
            ["rev-parse", "--verify", f"{commit}^{{tree}}"],
            error_code="commit_unavailable",
            action=f"verify commit {commit}",
        )
        tree = raw_tree.decode("ascii", errors="replace").strip()
        if not _is_hex40(tree):
            raise SourceError("commit_unavailable", f"Invalid tree SHA resolved for {repository}@{commit}: {tree!r}")

        try:
            self.root.mkdir(parents=True, exist_ok=True)
            resolved_root = self.root.resolve()
        except OSError as exc:
            raise SourceError(
                "runtime_root_unavailable",
                f"Runtime store root {self.root} is unavailable (run scripts/source_entry.sh --prepare): {exc}",
            ) from exc
        if not resolved_root.is_dir():
            raise SourceError("runtime_root_unavailable", f"Runtime store root is not a directory: {resolved_root}")

        repo_dir = resolved_root / repository
        target = repo_dir / commit
        existing = _read_manifest(target, expected_repo=repository, expected_commit=commit, expected_tree=tree)
        if existing is not None:
            _touch_manifest(target)
            return _source_from_dict(existing)

        try:
            (resolved_root / "blobs").mkdir(parents=True, exist_ok=True)
            repo_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise SourceError(
                "runtime_root_unavailable",
                f"Runtime store directory setup failed under {resolved_root} (run scripts/source_entry.sh --prepare): {exc}",
            ) from exc

        ls_args = ["ls-tree", "-r", "-z", commit]
        if repository == "workflowy-nexus-mcp-tools":
            ls_args.extend(["--", NEXUS_SUBTREE])
        raw_tree_list = self._run_git(
            checkout,
            ls_args,
            error_code="materialize_failed",
            action=f"list tree for {commit}",
        )
        regular_files, symlinks = _parse_ls_tree(raw_tree_list)
        if repository == "workflowy-nexus-mcp-tools" and not regular_files and not symlinks:
            raise SourceError(
                "materialize_failed",
                f"NEXUS commit {commit} has no tracked entries under {NEXUS_SUBTREE}",
            )

        needed_blobs: dict[str, set[str]] = {}
        for _, oid, git_mode in regular_files:
            if not self._blob_path(oid, git_mode).is_file():
                needed_blobs.setdefault(oid, set()).add(git_mode)
        symlink_oids = {oid for _, oid in symlinks}
        symlink_targets = self._populate_objects(checkout, needed_blobs, symlink_oids)

        staging = repo_dir / f".staging-{commit}-{os.getpid()}-{secrets.token_hex(6)}"
        resolved_checkout = checkout.resolve()
        identity = PublishedSource(
            schema=SCHEMA_VERSION,
            repository=repository,
            remote=REMOTE_NAME,
            branch=BRANCH_NAME,
            commit=commit,
            tree=tree,
            root=target,
            checkout=resolved_checkout,
            mode=MODE_PUBLISHED,
        )
        try:
            staging.mkdir(parents=True, exist_ok=False)
            for relpath, oid, git_mode in regular_files:
                dest = staging / relpath
                dest.parent.mkdir(parents=True, exist_ok=True)
                blob_file = self._blob_path(oid, git_mode)
                try:
                    os.link(blob_file, dest)
                except FileNotFoundError:
                    # S11.2: a concurrent prune removed an old single-link blob between check and link;
                    # refetch that blob from Git and retry the link once.
                    self._populate_objects(checkout, {oid: {git_mode}}, set())
                    os.link(blob_file, dest)
            for relpath, oid in symlinks:
                dest = staging / relpath
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(symlink_targets[oid], dest)
            if repository == "opencode-companion":
                for rel_link in COMPANION_LIVE_DATA_LINKS:
                    link_dest = staging / rel_link
                    if not link_dest.exists() and not link_dest.is_symlink():
                        link_dest.parent.mkdir(parents=True, exist_ok=True)
                        os.symlink(str(resolved_checkout / rel_link), str(link_dest))
            manifest_tmp = staging / f".tmp-{MANIFEST_NAME}-{os.getpid()}-{secrets.token_hex(4)}"
            manifest_tmp.write_text(json.dumps(identity.to_dict(), indent=2) + "\n", encoding="utf-8")
            os.replace(manifest_tmp, staging / MANIFEST_NAME)
            try:
                os.rename(staging, target)
            except OSError as exc:
                winner = _read_manifest(target, expected_repo=repository, expected_commit=commit, expected_tree=tree)
                if winner is not None:
                    _touch_manifest(target)
                    return _source_from_dict(winner)
                raise SourceError(
                    "materialize_failed",
                    f"Atomic publish failed for {repository}@{commit} at {target}: {exc}",
                ) from exc
            _touch_manifest(target)
            return identity
        except SourceError:
            raise
        except OSError as exc:
            raise SourceError("materialize_failed", f"Materialization failed for {repository}@{commit}: {exc}") from exc
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)

    # @beacon[
    #   id=opc-source@materialized_root,
    #   slice_labels=opc-runtime-code,
    #   kind=ast,
    #   comment=Returns the resolved path of an already-materialized commit tree without Git I/O, stamping its manifest mtime to now before returning so active reads pin the tree for 24 h (S11.1).,
    # ]
    def materialized_root(self, repository: str, commit: str) -> Path | None:
        if repository not in self.repositories or not _is_hex40(commit):
            return None
        target = self.root / repository / commit
        if _read_manifest(target, expected_repo=repository, expected_commit=commit) is None:
            return None
        _touch_manifest(target)
        return target.resolve()

    def _commit_contains_ancestor(self, repository: str, ancestor: str, commit: str) -> bool:
        if not _is_hex40(ancestor) or not _is_hex40(commit):
            return False
        if commit == ancestor:
            return True
        checkout = self.repositories.get(repository)
        if checkout is None:
            return False
        try:
            res = self._runner(
                ["git", "-C", str(checkout), "merge-base", "--is-ancestor", ancestor, commit],
                capture_output=True,
                check=False,
                timeout=10,
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _check_partner_gate(
        self,
        state_dir: Path,
        *,
        now: float,
        dry_run: bool,
        host_health_probe: Callable[[], dict[str, Any] | None],
        app_status_probe: Callable[[], dict[str, Any] | None],
        app_commit_check: Callable[[str], bool],
    ) -> tuple[bool, str | None]:
        latch_path = state_dir / PRUNE_LATCH_NAME
        latched = _read_json_dict(latch_path)
        if latched and latched.get("latched") is True and latched.get("required_app_commit") == S11_4_APP_COMMIT:
            return True, None

        health = host_health_probe()
        implemented = health.get("implemented") if isinstance(health, dict) else None
        host_ready = isinstance(implemented, list) and S11_3_HOST_CAPABILITY in implemented

        app_payload = app_status_probe()
        app_commit = (
            (app_payload.get("companion_source") or {}).get("commit")
            if isinstance(app_payload, dict) and isinstance(app_payload.get("companion_source"), dict)
            else None
        )
        app_ready = _is_hex40(app_commit) and bool(app_commit_check(str(app_commit)))

        if host_ready and app_ready:
            if not dry_run:
                _write_json_atomic(
                    latch_path,
                    {
                        "latched": True,
                        "latched_at": _iso_utc(now),
                        "host_capability": S11_3_HOST_CAPABILITY,
                        "app_commit": str(app_commit),
                        "required_app_commit": S11_4_APP_COMMIT,
                    },
                )
            return True, None
        missing: list[str] = []
        if not host_ready:
            missing.append("host")
        if not app_ready:
            missing.append("app")
        return False, ",".join(missing)

    # @beacon[
    #   id=opc-source@prune_worktrees,
    #   slice_labels=opc-runtime-code,opc-stores,
    #   kind=ast,
    #   comment=Reclaims merged, clean (or __pycache__/.pytest_cache-only) git worktrees under ~/oc-worktrees (or E: on Sundays) whose folder name carries a program AP core sealed >= 7 days in oc_seal_ledger.read, via unforced git worktree remove and git branch -d; never touches symlink targets, and counts/reports kept and unknown folders with largest unknown folders for census detail.,
    # ]
    def prune_worktrees(
        self,
        *,
        roots: Sequence[Path] | None = None,
        dry_run: bool = False,
        now: float | None = None,
        min_sealed_seconds: float = WORKTREE_SEAL_MIN_AGE_SECONDS,
        seal_ledger_reader: Callable[[], dict[str, dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        now_ts = time.time() if now is None else float(now)
        scan_roots = [Path(r) for r in (roots if roots is not None else (_default_worktrees_root(),))]
        reader = _default_seal_ledger_reader if seal_ledger_reader is None else seal_ledger_reader
        seals = reader()

        removed = 0
        kept = 0
        unknown = 0
        unknown_entries: list[dict[str, Any]] = []
        removed_paths: list[str] = []

        for wt_root in scan_roots:
            if not wt_root.exists() or not wt_root.is_dir():
                continue
            try:
                children = sorted(wt_root.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            for entry in children:
                if entry.is_symlink() or not entry.is_dir():
                    unknown += 1
                    try:
                        size = os.lstat(entry).st_blocks * 512
                    except OSError:
                        size = 0
                    unknown_entries.append({
                        "name": entry.name,
                        "path": str(entry),
                        "bytes": size,
                        "reason": "not a directory",
                    })
                    continue

                dot_git = entry / ".git"
                if not dot_git.is_file() or dot_git.is_symlink():
                    unknown += 1
                    unknown_entries.append({
                        "name": entry.name,
                        "path": str(entry),
                        "bytes": _dir_allocated_bytes(entry),
                        "reason": "not a git worktree",
                    })
                    continue

                main_repo = _git_common_checkout(entry)
                if main_repo is None or not (main_repo / ".git").exists():
                    unknown += 1
                    unknown_entries.append({
                        "name": entry.name,
                        "path": str(entry),
                        "bytes": _dir_allocated_bytes(entry),
                        "reason": "worktree main repository unavailable",
                    })
                    continue

                prefix_match = _WORKTREE_AP_PREFIX_RE.match(entry.name)
                if prefix_match is None:
                    unknown += 1
                    unknown_entries.append({
                        "name": entry.name,
                        "path": str(entry),
                        "bytes": _dir_allocated_bytes(entry),
                        "reason": "folder name has no program AP core prefix",
                    })
                    continue

                core = prefix_match.group(1)
                seal_entry = seals.get(core)
                if not isinstance(seal_entry, dict) or not isinstance(seal_entry.get("sealed_at"), (int, float)):
                    kept += 1
                    continue
                sealed_at_s = float(seal_entry["sealed_at"]) / 1000.0
                if (now_ts - sealed_at_s) < min_sealed_seconds:
                    kept += 1
                    continue

                try:
                    head_proc = self._runner(
                        ["git", "-C", str(entry), "rev-parse", "--verify", "HEAD"],
                        capture_output=True,
                        check=False,
                        timeout=15,
                    )
                except (OSError, subprocess.SubprocessError):
                    kept += 1
                    continue
                head_stdout = (
                    head_proc.stdout.decode("ascii", errors="replace").strip()
                    if isinstance(head_proc.stdout, bytes)
                    else str(head_proc.stdout).strip()
                )
                if head_proc.returncode != 0 or not _is_hex40(head_stdout):
                    kept += 1
                    continue

                try:
                    anc_proc = self._runner(
                        ["git", "-C", str(entry), "merge-base", "--is-ancestor", "HEAD", "refs/remotes/origin/main"],
                        capture_output=True,
                        check=False,
                        timeout=15,
                    )
                except (OSError, subprocess.SubprocessError):
                    kept += 1
                    continue
                if anc_proc.returncode != 0:
                    kept += 1
                    continue

                if not _worktree_status_clean(entry, runner=self._runner):
                    kept += 1
                    continue

                branch: str | None = None
                try:
                    br_proc = self._runner(
                        ["git", "-C", str(entry), "symbolic-ref", "--quiet", "--short", "HEAD"],
                        capture_output=True,
                        check=False,
                        timeout=15,
                    )
                    if br_proc.returncode == 0:
                        br_out = (
                            br_proc.stdout.decode("utf-8", errors="replace").strip()
                            if isinstance(br_proc.stdout, bytes)
                            else str(br_proc.stdout).strip()
                        )
                        if br_out and br_out not in ("main", "master"):
                            branch = br_out
                except (OSError, subprocess.SubprocessError):
                    branch = None

                if dry_run:
                    removed += 1
                    removed_paths.append(str(entry))
                    continue

                try:
                    rm_proc = self._runner(
                        ["git", "-C", str(main_repo), "worktree", "remove", str(entry)],
                        capture_output=True,
                        check=False,
                        timeout=60,
                    )
                except (OSError, subprocess.SubprocessError):
                    kept += 1
                    continue
                if rm_proc.returncode != 0:
                    kept += 1
                    continue

                removed += 1
                removed_paths.append(str(entry))
                if branch is not None:
                    try:
                        self._runner(
                            ["git", "-C", str(main_repo), "branch", "-d", branch],
                            capture_output=True,
                            check=False,
                            timeout=30,
                        )
                    except (OSError, subprocess.SubprocessError):
                        pass

        largest_unknown = sorted(unknown_entries, key=lambda r: (-r["bytes"], r["name"]))[:10]
        return {
            "worktrees_removed": removed,
            "worktrees_kept": kept,
            "worktrees_unknown": unknown,
            "worktrees_unknown_largest": largest_unknown,
            "removed_paths": removed_paths,
        }

    # @beacon[
    #   id=opc-source@prune,
    #   slice_labels=opc-runtime-code,opc-stores,
    #   kind=ast,
    #   comment=Daily runtime-source pruner under non-blocking flock on runtime/.prune.lock: gates pruning until host health.implemented advertises context_tool_rebind and App /api/pane-quiet carries its required quiet-endpoint commit (then latches); keeps trees resolved within 24 h, named by any live user process /proc/<pid>/cmdline or cwd (companion and NEXUS), or named by ~/.config/opencode/opencode.json plugins; removes other trees via rename-to-.pruning, second manifest-mtime inode check, then delete; reaps orphaned .pruning-/.staging- folders (>1 h, dead PID); prunes single-link blobs with ctime > 24 h last; optionally runs prune_worktrees and atomically writes runtime-prune/status.json.,
    # ]
    def prune(
        self,
        *,
        dry_run: bool = False,
        worktrees: bool = False,
        worktree_roots: Sequence[Path] | None = None,
        now: float | None = None,
        max_age_seconds: float = PRUNE_MAX_AGE_SECONDS,
        staging_max_age_seconds: float = ORPHAN_STAGING_AGE_SECONDS,
        proc_root: Path = Path("/proc"),
        uid: int | None = None,
        opencode_config: Path | None = None,
        state_dir: Path | None = None,
        host_health_probe: Callable[[], dict[str, Any] | None] | None = None,
        app_status_probe: Callable[[], dict[str, Any] | None] | None = None,
        app_commit_check: Callable[[str], bool] | None = None,
        seal_ledger_reader: Callable[[], dict[str, dict[str, Any]]] | None = None,
        before_rename_hook: Callable[[str, str, Path], None] | None = None,
        after_rename_hook: Callable[[str, str, Path], None] | None = None,
    ) -> dict[str, Any]:
        now_ts = time.time() if now is None else float(now)
        resolved_state_dir = _default_prune_state_dir() if state_dir is None else Path(state_dir)
        resolved_oc_config = _default_opencode_config() if opencode_config is None else Path(opencode_config)
        effective_uid = os.getuid() if uid is None else int(uid)
        health_probe = _default_host_health_probe if host_health_probe is None else host_health_probe
        app_probe = _default_app_status_probe if app_status_probe is None else app_status_probe
        commit_check = (
            (lambda commit: self._commit_contains_ancestor("opencode-companion", S11_4_APP_COMMIT, commit))
            if app_commit_check is None
            else app_commit_check
        )

        if not self.root.exists():
            if not dry_run:
                self.root.mkdir(parents=True, exist_ok=True)
        resolved_root = self.root.resolve() if self.root.exists() else self.root

        lock_fd: int | None = None
        if resolved_root.is_dir():
            lock_path = resolved_root / PRUNE_LOCK_NAME
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                os.close(lock_fd)
                if exc.errno in (errno.EACCES, errno.EAGAIN):
                    return {
                        "at": _iso_utc(now_ts),
                        "ok": True,
                        "skipped_locked": True,
                        "dry_run": dry_run,
                    }
                raise

        record: dict[str, Any] = {
            "at": _iso_utc(now_ts),
            "ok": True,
            "trees": 0,
            "kept_resolved": 0,
            "kept_running": 0,
            "kept_config": 0,
            "waiting": None,
            "pruned": 0,
            "blobs_removed": 0,
            "staging_removed": 0,
            "worktrees_removed": 0,
            "worktrees_kept": 0,
            "worktrees_unknown": 0,
            "error": "",
        }
        try:
            repo_names = tuple(self.repositories.keys())
            running_trees = _running_runtime_trees(proc_root, effective_uid, resolved_root, repo_names)
            config_trees = _config_runtime_trees(resolved_oc_config, resolved_root, repo_names)

            partners_ready, waiting = self._check_partner_gate(
                resolved_state_dir,
                now=now_ts,
                dry_run=dry_run,
                host_health_probe=health_probe,
                app_status_probe=app_probe,
                app_commit_check=commit_check,
            )
            record["waiting"] = waiting

            # 1. Scan repository trees and prune eligible trees via rename -> recheck -> delete.
            for repo in repo_names:
                repo_dir = resolved_root / repo
                if not repo_dir.is_dir():
                    continue
                try:
                    entries = sorted(repo_dir.iterdir(), key=lambda p: p.name)
                except OSError:
                    continue
                for entry in entries:
                    if entry.is_symlink() or not entry.is_dir():
                        continue
                    name = entry.name
                    if _is_hex40(name):
                        record["trees"] += 1
                        manifest_path = entry / MANIFEST_NAME
                        try:
                            mstat = manifest_path.stat()
                        except OSError:
                            try:
                                mstat = entry.stat()
                            except OSError:
                                continue
                        pre_mtime_ns = mstat.st_mtime_ns
                        is_resolved = (now_ts - mstat.st_mtime) <= max_age_seconds
                        is_running = (repo, name) in running_trees
                        is_config = (repo, name) in config_trees
                        if is_resolved:
                            record["kept_resolved"] += 1
                        if is_running:
                            record["kept_running"] += 1
                        if is_config:
                            record["kept_config"] += 1
                        if is_resolved or is_running or is_config:
                            continue
                        if not partners_ready:
                            continue
                        if dry_run:
                            record["pruned"] += 1
                            continue

                        if before_rename_hook is not None:
                            before_rename_hook(repo, name, entry)

                        pruning_dir = repo_dir / f".pruning-{name}-{os.getpid()}"
                        if pruning_dir.exists():
                            pruning_dir = repo_dir / f".pruning-{name}-{os.getpid()}-{secrets.token_hex(4)}"
                        try:
                            os.rename(entry, pruning_dir)
                        except FileNotFoundError:
                            continue

                        if after_rename_hook is not None:
                            after_rename_hook(repo, name, pruning_dir)

                        renamed_manifest = pruning_dir / MANIFEST_NAME
                        try:
                            post_mtime_ns = renamed_manifest.stat().st_mtime_ns
                        except OSError:
                            post_mtime_ns = pre_mtime_ns

                        if post_mtime_ns > pre_mtime_ns:
                            restored = False
                            if not entry.exists():
                                try:
                                    os.rename(pruning_dir, entry)
                                    restored = True
                                except OSError:
                                    restored = False
                            if restored:
                                record["kept_resolved"] += 1
                                continue
                            # A new materialization took `entry`'s name and serves; delete only `pruning_dir`.
                            shutil.rmtree(pruning_dir, ignore_errors=False)
                            continue

                        shutil.rmtree(pruning_dir, ignore_errors=False)
                        record["pruned"] += 1
                    else:
                        match = _ORPHAN_TEMP_DIR_RE.match(name)
                        if match is None or not partners_ready:
                            continue
                        owner_pid = match.group(1)
                        if (proc_root / owner_pid).exists():
                            continue
                        try:
                            ost = entry.stat()
                        except OSError:
                            continue
                        if (now_ts - ost.st_mtime) <= staging_max_age_seconds:
                            continue
                        if not dry_run:
                            shutil.rmtree(entry, ignore_errors=False)
                        record["staging_removed"] += 1

            # 2. Prune single-link blobs older than 24 h (ctime) LAST.
            if partners_ready:
                blobs_root = resolved_root / "blobs"
                if blobs_root.is_dir():
                    for bucket in sorted(blobs_root.iterdir(), key=lambda p: p.name):
                        if bucket.is_symlink() or not bucket.is_dir():
                            continue
                        try:
                            blob_entries = list(bucket.iterdir())
                        except OSError:
                            continue
                        for blob_file in blob_entries:
                            if blob_file.name.startswith("."):
                                continue
                            try:
                                bst = os.lstat(blob_file)
                            except OSError:
                                continue
                            if not stat.S_ISREG(bst.st_mode):
                                continue
                            if bst.st_nlink == 1 and (now_ts - bst.st_ctime) > max_age_seconds:
                                if not dry_run:
                                    try:
                                        blob_file.unlink()
                                    except FileNotFoundError:
                                        continue
                                record["blobs_removed"] += 1

            # 3. Optional worktree prune (S11.5).
            if worktrees:
                wt_res = self.prune_worktrees(
                    roots=worktree_roots,
                    dry_run=dry_run,
                    now=now_ts,
                    seal_ledger_reader=seal_ledger_reader,
                )
                record["worktrees_removed"] = wt_res["worktrees_removed"]
                record["worktrees_kept"] = wt_res["worktrees_kept"]
                record["worktrees_unknown"] = wt_res["worktrees_unknown"]
                if wt_res["worktrees_unknown_largest"]:
                    record["worktrees_unknown_largest"] = wt_res["worktrees_unknown_largest"]

            if not dry_run:
                _write_json_atomic(resolved_state_dir / PRUNE_STATUS_NAME, record)
            return {**record, "dry_run": dry_run}
        except Exception as exc:
            record["ok"] = False
            record["error"] = f"{type(exc).__name__}: {exc}"
            if not dry_run:
                try:
                    _write_json_atomic(resolved_state_dir / PRUNE_STATUS_NAME, record)
                except OSError:
                    pass
            return {**record, "dry_run": dry_run}
        finally:
            if lock_fd is not None:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                os.close(lock_fd)


# @beacon[
#   id=opc-source@identity_from_file,
#   slice_labels=opc-runtime-code,
#   kind=ast,
#   comment=Walks upward from a file path inside a materialized runtime snapshot and returns its validated .published-source.json identity dict with the explicit mode (a pre-existing schema-1 manifest without mode reads as published), or None outside a published snapshot; a manifest that is present but unparseable or not schema 1 raises SourceError fail-closed.,
# ]
def identity_from_file(path: str | Path) -> dict[str, Any] | None:
    """Return the validated published-source dict for a path inside a materialized snapshot, else None."""
    try:
        resolved = Path(path).resolve()
    except OSError:
        return None
    start = resolved if resolved.is_dir() else resolved.parent
    for directory in (start, *start.parents):
        manifest = _read_manifest(directory, strict=True)
        if manifest is not None:
            return manifest
    return None


def commit_from_cmdline(argv: Sequence[str]) -> str | None:
    """Extract a 40-hex commit SHA from a runtime-store or commit-addressed root-install argv path."""
    for arg in argv:
        if not isinstance(arg, str):
            continue
        match = _CMDLINE_RUNTIME_RE.search(arg)
        if match:
            return match.group("commit")
        match = _CMDLINE_ROOT_INSTALL_RE.search(arg)
        if match:
            return match.group(1)
    return None


def _git_common_dir(checkout: Path) -> Path | None:
    """Resolve the canonical .git common directory for a checkout or linked worktree in pure Python."""
    dot_git = checkout / ".git"
    if dot_git.is_dir():
        return dot_git
    if dot_git.is_file():
        try:
            raw = dot_git.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        for line in raw.splitlines():
            if line.startswith("gitdir:"):
                gitdir_raw = line.partition(":")[2].strip()
                gitdir = Path(gitdir_raw)
                if not gitdir.is_absolute():
                    gitdir = (checkout / gitdir).resolve()
                commondir_file = gitdir / "commondir"
                if commondir_file.is_file():
                    try:
                        rel = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
                        return (gitdir / rel).resolve()
                    except OSError:
                        return None
                return gitdir
    return None


def _git_common_checkout(origin_dir: Path) -> Path | None:
    """Resolve the canonical Git checkout root in pure Python (handles primary checkouts and linked worktrees)."""
    for candidate in (origin_dir, *origin_dir.parents):
        dot_git = candidate / ".git"
        if dot_git.is_dir():
            return candidate
        if dot_git.is_file():
            try:
                raw = dot_git.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for line in raw.splitlines():
                if line.startswith("gitdir:"):
                    gitdir_raw = line.partition(":")[2].strip()
                    gitdir = Path(gitdir_raw)
                    if not gitdir.is_absolute():
                        gitdir = (candidate / gitdir).resolve()
                    commondir_file = gitdir / "commondir"
                    if commondir_file.is_file():
                        try:
                            rel = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
                            common = (gitdir / rel).resolve()
                            return common.parent if common.name == ".git" else common
                        except OSError:
                            pass
                    if gitdir.name == ".git":
                        return gitdir.parent
                    break
    return None


# @beacon[
#   id=opc-source@stable_entry,
#   slice_labels=opc-runtime-code,opc-addressing,
#   kind=ast,
#   comment=Canonical resolver mapping a relative path (such as 'scripts/oc.sh') from any materialized runtime snapshot or worktree back to the canonical checkout path that re-enters source_entry.sh -> latest published origin/main instead of pinning a snapshot SHA.,
# ]
def stable_entry(relative_path: str, *, origin: str | Path) -> Path:
    """Resolve a stable canonical checkout entry path from a bound snapshot or any checkout/worktree."""
    ident = identity_from_file(origin)
    base: Path | None = None
    if ident is not None and ident.get("checkout"):
        base = Path(ident["checkout"])
    else:
        origin_path = Path(origin).resolve()
        origin_dir = origin_path if origin_path.is_dir() else origin_path.parent
        base = _git_common_checkout(origin_dir)
        if base is None:
            try:
                proc = subprocess.run(
                    ["git", "-C", str(origin_dir), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    common = Path(proc.stdout.strip())
                    base = common.parent if common.name == ".git" else common
            except (OSError, TypeError):
                base = None
        if base is None:
            for candidate in (origin_dir, *origin_dir.parents):
                if (candidate / ".git").exists() or (candidate / "scripts" / "oc.sh").is_file():
                    base = candidate
                    break
        if base is None:
            base = origin_dir.parent if origin_dir.name == "scripts" else origin_dir
    if not relative_path:
        return base
    return base / relative_path


_DEFAULT_STORES_LOCK = threading.Lock()
_DEFAULT_STORES: dict[tuple[str, Path, Path], SourceStore] = {}


# @beacon[
#   id=opc-source@latest_published_root,
#   slice_labels=opc-runtime-code,opc-basic,
#   kind=ast,
#   comment=Single-parameter use-time root resolver for non-App Python readers: inside a bound published snapshot, derives its runtime store and returns SourceStore.latest_published(repo).root with zero checkout or startup fallback (propagating SourceError loudly); in an unbound checkout/worktree (tests), walks up to the checkout root.,
# ]
def latest_published_root(origin: str | Path) -> Path:
    """Return the newest locally published snapshot root for a bound reader, or the checkout root when unbound."""
    ident = identity_from_file(origin)
    if ident is not None:
        repo = str(ident["repository"])
        checkout = Path(ident["checkout"]).resolve()
        store_root = Path(ident["root"]).resolve().parent.parent
        store_key = (repo, checkout, store_root)
        with _DEFAULT_STORES_LOCK:
            store = _DEFAULT_STORES.get(store_key)
            if store is None:
                store = SourceStore({repo: checkout}, root=store_root)
                _DEFAULT_STORES[store_key] = store
        return store.latest_published(repo).root
    origin_path = Path(origin).resolve()
    origin_dir = origin_path if origin_path.is_dir() else origin_path.parent
    for candidate in (origin_dir, *origin_dir.parents):
        if (candidate / ".git").exists() or (candidate / "scripts" / "oc.sh").is_file():
            return candidate
    return origin_dir.parent if origin_dir.name == "scripts" else origin_dir


def _rewrite_asset_url(url: str, companion_commit: str, nexus_commit: str) -> str | None:
    stripped = url.strip()
    if not stripped:
        return None
    lower = stripped.lower()
    if lower.startswith(("http://", "https://", "//", "data:", "blob:", "javascript:", "#")):
        return None
    if stripped.startswith(("/api/", "/oc/", "/files/", "/src/companion/", "/src/nexus/")):
        return None
    if stripped.startswith("/nexus-md/"):
        rel = stripped[len("/nexus-md/") :]
        return f"/src/nexus/{nexus_commit}/{rel}" if rel else None
    rel = stripped
    while rel.startswith("./"):
        rel = rel[2:]
    rel = rel.lstrip("/")
    if not rel:
        return None
    return f"/src/companion/{companion_commit}/{rel}"


def _rewrite_tag_attr(tag: str, attr_name: str, companion_commit: str, nexus_commit: str) -> str:
    tag_name_match = re.match(r"<\s*[a-zA-Z0-9_-]+", tag)
    if not tag_name_match:
        return tag
    prefix_end = tag_name_match.end()
    body = tag[prefix_end:]
    out: list[str] = [tag[:prefix_end]]
    last = 0
    for match in _ATTR_RE.finditer(body):
        name = match.group("name").lower()
        if name != attr_name:
            continue
        if match.group("dq") is not None:
            quote = '"'
            value = match.group("dq")
        elif match.group("sq") is not None:
            quote = "'"
            value = match.group("sq")
        elif match.group("uq") is not None:
            quote = ""
            value = match.group("uq")
        else:
            continue
        rewritten = _rewrite_asset_url(value, companion_commit, nexus_commit)
        if rewritten is None:
            continue
        out.append(body[last : match.start()])
        if quote:
            out.append(f"{match.group('name')}={quote}{rewritten}{quote}")
        else:
            out.append(f'{match.group("name")}="{rewritten}"')
        last = match.end()
    out.append(body[last:])
    return "".join(out)


def _link_rel_is_source_asset(tag: str) -> bool:
    tag_name_match = re.match(r"<\s*[a-zA-Z0-9_-]+", tag)
    if not tag_name_match:
        return False
    body = tag[tag_name_match.end() :]
    for match in _ATTR_RE.finditer(body):
        if match.group("name").lower() != "rel":
            continue
        value = match.group("dq") if match.group("dq") is not None else (
            match.group("sq") if match.group("sq") is not None else (match.group("uq") or "")
        )
        tokens = {tok.lower() for tok in value.split()}
        return bool(tokens & {"stylesheet", "manifest"})
    return False


# @beacon[
#   id=opc-source@asset_document,
#   slice_labels=opc-runtime-code,opc-pane,
#   kind=ast,
#   comment=Stamps 40-hex companion and NEXUS commit meta tags (plus optional escaped extra_meta tags such as restart-required notices) into served Manager App HTML and rewrites source-bearing script/stylesheet/manifest URLs to /src/companion/<commit>/ and /src/nexus/<commit>/ without altering API, file or navigation links.,
# ]
def asset_document(
    html: bytes,
    companion: dict[str, Any],
    renderer: dict[str, Any],
    *,
    extra_meta: dict[str, str] | None = None,
) -> bytes:
    if not isinstance(companion, dict) or not isinstance(renderer, dict):
        raise ValueError("asset_document requires companion and renderer source dicts")
    companion_commit = companion.get("commit")
    nexus_commit = renderer.get("commit")
    if not _is_hex40(companion_commit) or not _is_hex40(nexus_commit):
        raise ValueError("asset_document requires valid 40-hex companion and renderer commits")

    text = html.decode("utf-8")

    def _replace_token(match: re.Match[str]) -> str:
        if match.group("comment") is not None:
            return match.group(0)
        if match.group("script") is not None:
            open_tag = _rewrite_tag_attr(match.group("script"), "src", companion_commit, nexus_commit)
            return f"{open_tag}{match.group('script_body')}{match.group('script_end')}"
        link_tag = match.group("link")
        if link_tag is not None and _link_rel_is_source_asset(link_tag):
            return _rewrite_tag_attr(link_tag, "href", companion_commit, nexus_commit)
        return match.group(0)

    rewritten = _HTML_TOKEN_RE.sub(_replace_token, text)

    meta_lines = [
        f'\n  <meta name="opc-companion-commit" content="{companion_commit}">',
        f'\n  <meta name="opc-nexus-commit" content="{nexus_commit}">',
    ]
    if extra_meta:
        for meta_name, meta_value in extra_meta.items():
            safe_name = _html.escape(str(meta_name), quote=True)
            safe_value = _html.escape(str(meta_value), quote=True)
            meta_lines.append(f'\n  <meta name="{safe_name}" content="{safe_value}">')
    meta_block = "".join(meta_lines)
    injected = False

    def _inject_head(match: re.Match[str]) -> str:
        nonlocal injected
        if match.group("comment") is not None or injected:
            return match.group(0)
        injected = True
        return match.group("head") + meta_block

    stamped = _HEAD_OPEN_RE.sub(_inject_head, rewritten)
    if not injected:
        stamped = meta_block.lstrip("\n") + "\n" + stamped
    return stamped.encode("utf-8")


def _cli(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Published runtime source materializer and pruner")
    sub = parser.add_subparsers(dest="command", required=True)
    mat = sub.add_parser("materialize", help="Materialize one exact Git commit into the runtime store")
    mat.add_argument("--repo", required=True, type=Path)
    mat.add_argument("--name", required=True)
    mat.add_argument("--commit", required=True)
    mat.add_argument("--root", type=Path, default=DEFAULT_RUNTIME_ROOT)

    pr = sub.add_parser("prune", help="Prune old runtime-source trees, single-link blobs, and eligible worktrees")
    pr.add_argument("--dry-run", action="store_true", help="Report what would be pruned without deleting or writing status")
    pr.add_argument("--worktrees", action="store_true", help="Also prune merged, clean worktrees of 7-day-sealed programs")
    pr.add_argument("--e-worktrees", action="store_true", help="Prune only E: worktrees (Sunday census step)")
    pr.add_argument("--worktrees-only", action="store_true", help="Prune worktrees only without pruning runtime trees")
    pr.add_argument("--worktree-root", action="append", type=Path, dest="worktree_roots",
                    help="Explicit worktree root to scan (repeatable)")
    pr.add_argument("--root", type=Path, default=DEFAULT_RUNTIME_ROOT)
    pr.add_argument("--state-dir", type=Path, default=None)
    pr.add_argument("--json", action="store_true", help="Emit JSON output (default)")

    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "materialize":
        try:
            store = SourceStore(repositories={args.name: args.repo}, root=args.root)
            published = store.materialize(args.name, args.commit)
        except SourceError as exc:
            print(f"published_source[{exc.code}]: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(published.to_dict()))
        return 0

    store = SourceStore(root=args.root)
    if args.e_worktrees or args.worktrees_only:
        roots = list(args.worktree_roots or ())
        if args.e_worktrees and not roots:
            roots = [DEFAULT_E_WORKTREES_ROOT]
        res = store.prune_worktrees(roots=roots or None, dry_run=args.dry_run)
        print(json.dumps({"ok": True, "dry_run": args.dry_run, **res}))
        return 0

    res = store.prune(
        dry_run=args.dry_run,
        worktrees=bool(args.worktrees or args.worktree_roots),
        worktree_roots=args.worktree_roots,
        state_dir=args.state_dir,
    )
    print(json.dumps(res))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(_cli())
