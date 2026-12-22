#!/usr/bin/env python3
"""Published runtime source selection, lock-free materialization, and readback helpers.

Concentrates canonical ``refs/remotes/origin/main`` resolution, lock-free hard-linked Git
object materialization under ``/var/lib/opencode-companion/runtime``, declared live-data
symlinks, immutable identity lookup, canonical entry path resolution, process cmdline
commit parsing, and Manager App HTML asset stamping in one stdlib-only module.
"""
from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import html as _html
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import threading
import types
from typing import Any

DEFAULT_RUNTIME_ROOT = Path("/var/lib/opencode-companion/runtime")
MANIFEST_NAME = ".published-source.json"
SCHEMA_VERSION = 1
MODE_PUBLISHED = "published"
MODE_CHECKOUT_LOCAL = "checkout_local"
VALID_MODES = frozenset({MODE_PUBLISHED, MODE_CHECKOUT_LOCAL})
REMOTE_NAME = "origin"
BRANCH_NAME = "main"
_UNSET = object()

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
    "prune_failed",
})

_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_CREDENTIAL_URL_RE = re.compile(r"(https?://)([^/\s@:]+(?::[^/\s@]+)?@)")
_CMDLINE_RUNTIME_RE = re.compile(
    r"(?:^|/)runtime/(?P<repo>opencode-companion|workflowy-nexus-mcp-tools)/(?P<commit>[0-9a-f]{40})(?:/|$)"
)
_CMDLINE_ROOT_INSTALL_RE = re.compile(r"(?:^|/)usr/local/lib/oc-(?:tripwire|memory-cap)/commits/([0-9a-f]{40})(?:/|$)")
_STAGING_WITNESS_NAME_RE = re.compile(
    r"^\.staging-(?P<commit>[0-9a-f]{40})-(?P<pid>\d+)-(?P<pid_start>\d+)-(?P<boot_id>.+)-(?P<hex>[0-9a-f]{12})$"
)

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
    mode = data.get("mode", MODE_PUBLISHED)
    if not isinstance(mode, str) or mode not in VALID_MODES:
        raise SourceError(
            "manifest_invalid",
            f"Invalid published-source mode {mode!r} in {expected_root / MANIFEST_NAME}",
        )
    commit = data.get("commit")
    tree = data.get("tree")
    if mode == MODE_PUBLISHED:
        if not _is_hex40(commit) or not _is_hex40(tree):
            return None
    else:
        if not ((commit is None and tree is None) or (_is_hex40(commit) and _is_hex40(tree))):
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


def _import_real_process_module() -> Any:
    """Import the real I-9 module engine.state.process for normal calls."""
    script_file = globals().get("__file__")
    if isinstance(script_file, str) and script_file != "<stdin>":
        scripts_dir = str(Path(script_file).resolve().parent)
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
    import engine.state.process as process_module

    return process_module


def _load_process_module_from_fd(fd: int) -> Any:
    """Compile and execute the I-9 source read from fd as the module engine.state.process."""
    with os.fdopen(fd, "rb") as source_handle:
        source = source_handle.read()
    if not source.strip():
        raise ValueError(f"empty process module source on fd {fd}")
    module = types.ModuleType("engine.state.process")
    module.__file__ = f"<fd:{fd}>"
    module.__package__ = "engine.state"
    exec(compile(source, "engine.state.process", "exec"), module.__dict__)
    if not callable(getattr(module, "capture_witness", None)):
        raise AttributeError("process module source did not define callable capture_witness")
    return module


class SourceStore:
    """Lock-free published-source store backed by a hard-linked content-addressed blob pool."""

    def __init__(
        self,
        repositories: dict[str, Path] | None = None,
        root: Path = DEFAULT_RUNTIME_ROOT,
        *,
        runner=subprocess.run,
        process_module: Any = _UNSET,
    ) -> None:
        source_repos = DEFAULT_REPOSITORIES if repositories is None else repositories
        self.repositories: dict[str, Path] = {str(name): Path(path) for name, path in source_repos.items()}
        self.root = Path(root)
        self._runner = runner
        self._process_module: Any = process_module
        self._cache_lock = threading.Lock()
        self._latest_cache: dict[tuple[str, str], PublishedSource] = {}
        self._packed_refs_cache: dict[Path, tuple[tuple[int, int, int], dict[str, str]]] = {}

    def _process_oracle(self) -> Any:
        if self._process_module is _UNSET:
            return _import_real_process_module()
        return self._process_module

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
    #   comment=Resolves canonical refs/remotes/origin/main once (fetching origin main first when refresh=True) via shared _resolve_origin_main and materializes that commit into the runtime store; raises typed SourceError on failure without checkout or older-commit fallback.,
    # ]
    def select_published(self, repository: str, *, refresh: bool = False) -> PublishedSource:
        commit = self._resolve_origin_main(repository, refresh=refresh)
        return self.materialize(repository, commit)

    # @beacon[
    #   id=opc-source@latest_published,
    #   slice_labels=opc-runtime-code,opc-basic,
    #   kind=ast,
    #   comment=Resolves the newest locally published refs/remotes/origin/main commit with zero fetch and zero timer via shared _resolve_origin_main, returning the cached, already-materialized or freshly materialized PublishedSource; raises SourceError without checkout or stale fallback.,
    # ]
    def latest_published(self, repository: str) -> PublishedSource:
        commit = self._resolve_origin_main(repository, refresh=False)
        key = (repository, commit)
        with self._cache_lock:
            cached = self._latest_cache.get(key)
        if cached is not None and (cached.root / MANIFEST_NAME).is_file():
            return cached
        target = self.root / repository / commit
        existing = _read_manifest(target, expected_repo=repository, expected_commit=commit)
        if existing is not None:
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
    #   comment=Atomically materializes one exact Git commit into /var/lib/opencode-companion/runtime using a lock-free hard-linked blob pool (NEXUS scoped to workflowy-glimpse-cache) and declared live-data symlinks for scripts/.oc_config.json and packages/. Names its staging folder .staging-<commit>-<pid>-<pid_start>-<boot_id>-<hex12> from capture_witness(os.getpid()) or .staging-<commit>-nowitness-<hex12>; on its own failure removes only that staging folder and names any removal error.,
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

        oracle = self._process_oracle()
        witness = oracle.capture_witness(os.getpid()) if oracle is not None else None
        token = secrets.token_hex(6)
        if witness is not None:
            staging_name = (
                f".staging-{commit}-{witness['pid']}-{witness['pid_start']}-{witness['boot_id']}-{token}"
            )
        else:
            staging_name = f".staging-{commit}-nowitness-{token}"
        staging = repo_dir / staging_name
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
        created_staging = False

        def _cleanup_staging() -> str | None:
            nonlocal created_staging
            if not created_staging:
                return None
            created_staging = False
            try:
                shutil.rmtree(staging)
            except FileNotFoundError:
                return None
            except OSError as cleanup_exc:
                return f"{type(cleanup_exc).__name__}: {cleanup_exc}"
            return None

        try:
            staging.mkdir(parents=True, exist_ok=False)
            created_staging = True
            for relpath, oid, git_mode in regular_files:
                dest = staging / relpath
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.link(self._blob_path(oid, git_mode), dest)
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
                    cleanup_error = _cleanup_staging()
                    if cleanup_error is not None:
                        raise SourceError(
                            "materialize_failed",
                            f"Staging cleanup failed at {staging}: {cleanup_error}",
                        ) from exc
                    return _source_from_dict(winner)
                raise SourceError(
                    "materialize_failed",
                    f"Atomic publish failed for {repository}@{commit} at {target}: {exc}",
                ) from exc
            created_staging = False
            return identity
        except SourceError as exc:
            cleanup_error = _cleanup_staging()
            if cleanup_error is not None:
                raise SourceError(
                    exc.code,
                    f"{exc}; staging cleanup failed at {staging}: {cleanup_error}",
                ) from exc
            raise
        except OSError as exc:
            cleanup_error = _cleanup_staging()
            message = f"Materialization failed for {repository}@{commit}: {exc}"
            if cleanup_error is not None:
                message += f"; staging cleanup failed at {staging}: {cleanup_error}"
            raise SourceError("materialize_failed", message) from exc

    # @beacon[
    #   id=opc-source@materialized_root,
    #   slice_labels=opc-runtime-code,
    #   kind=ast,
    #   comment=Returns the resolved path of an already-materialized commit tree without Git I/O; no manifest touch and no control-plane state.,
    # ]
    def materialized_root(self, repository: str, commit: str) -> Path | None:
        if repository not in self.repositories or not _is_hex40(commit):
            return None
        target = self.root / repository / commit
        if _read_manifest(target, expected_repo=repository, expected_commit=commit) is None:
            return None
        return target.resolve()

    # @beacon[
    #   id=opc-source@prune,
    #   slice_labels=opc-runtime-code,opc-stores,
    #   kind=ast,
    #   comment=Runtime-source pruner: enumerates its own runtime repository and blob directories only, removes staging only when its recorded I-9 witness reads gone, keeps and lists every undecidable staging folder and every snapshot and blob entry including temporary blob files, writes no status file lock or time window, and fails by name on an OSError.,
    # ]
    def prune(self, *, apply: bool = False) -> dict[str, Any]:
        oracle = self._process_oracle()
        folders: list[dict[str, Any]] = []
        removed = 0
        already_gone = 0
        would_remove = 0
        kept = 0

        def _record(path: Path, kind: str, fact: str, action: str) -> None:
            folders.append({"path": str(path), "kind": kind, "fact": fact, "action": action})

        for repo in self.repositories:
            repo_dir = self.root / repo
            if not repo_dir.is_dir():
                continue
            for entry in sorted(repo_dir.iterdir(), key=lambda p: p.name):
                if entry.is_symlink() or not entry.is_dir():
                    continue
                name = entry.name
                if _is_hex40(name):
                    kept += 1
                    _record(entry, "snapshot", "kept · no use record", "kept")
                    continue
                if name.startswith(".pruning-"):
                    kept += 1
                    _record(entry, "pruning", "no witness", "kept")
                    continue
                if not name.startswith(".staging-"):
                    continue
                witness_match = _STAGING_WITNESS_NAME_RE.match(name)
                if witness_match is None:
                    kept += 1
                    _record(entry, "staging", "no witness", "kept")
                    continue
                state = (
                    "not known"
                    if oracle is None
                    else oracle.read_process(
                        int(witness_match.group("pid")),
                        int(witness_match.group("pid_start")),
                        witness_match.group("boot_id"),
                    )
                )
                if state != "gone":
                    kept += 1
                    _record(entry, "staging", str(state), "kept")
                    continue
                if not apply:
                    would_remove += 1
                    _record(entry, "staging", "gone", "would remove")
                    continue
                try:
                    shutil.rmtree(entry)
                except FileNotFoundError:
                    already_gone += 1
                    _record(entry, "staging", "gone", "already gone")
                    continue
                except OSError as exc:
                    raise SourceError(
                        "prune_failed",
                        f"Failed to remove staging folder {entry}: {exc}",
                    ) from exc
                removed += 1
                _record(entry, "staging", "gone", "removed")

        blobs_root = self.root / "blobs"
        if blobs_root.is_dir():
            for bucket in sorted(blobs_root.iterdir(), key=lambda p: p.name):
                if bucket.is_symlink() or not bucket.is_dir():
                    continue
                for blob_file in sorted(bucket.iterdir(), key=lambda p: p.name):
                    kept += 1
                    _record(blob_file, "blob", "kept · no use record", "kept")

        return {
            "ok": True,
            "applied": apply,
            "folders": folders,
            "removed": removed,
            "already_gone": already_gone,
            "would_remove": would_remove,
            "kept": kept,
        }


# @beacon[
#   id=opc-source@identity_from_file,
#   slice_labels=opc-runtime-code,
#   kind=ast,
#   comment=Walks upward from a file path and returns its validated schema-1 .published-source.json identity dict with explicit mode (published/omitted requires 40-hex commit/tree; checkout_local accepts paired None or paired 40-hex), or None when absent; unparseable, non-schema-1, or invalid-mode manifests raise SourceError fail-closed.,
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


# @beacon[
#   id=opc-source@write_checkout_local_manifest,
#   slice_labels=opc-runtime-code,
#   kind=ast,
#   comment=Atomically writes a validated schema-1 mode='checkout_local' manifest (commit=None, tree=None, resolved root and checkout) strictly inside an isolated staging directory; refuses any directory containing .git.,
# ]
def write_checkout_local_manifest(
    target_root: str | Path,
    *,
    checkout: str | Path,
    repository: str = "opencode-companion",
) -> dict[str, Any]:
    """Write a schema-1 checkout_local manifest (commit=None, tree=None) strictly inside an isolated staging dir."""
    raw_target = Path(target_root)
    if (raw_target / ".git").exists():
        raise SourceError(
            "manifest_invalid",
            f"Refusing to write checkout_local manifest inside a Git checkout/worktree: {raw_target}",
        )
    try:
        raw_target.mkdir(parents=True, exist_ok=True)
        resolved_root = raw_target.resolve()
        resolved_checkout = Path(checkout).resolve()
    except OSError as exc:
        raise SourceError("manifest_invalid", f"Cannot prepare checkout_local manifest root {raw_target}: {exc}") from exc
    if (resolved_root / ".git").exists():
        raise SourceError(
            "manifest_invalid",
            f"Refusing to write checkout_local manifest inside a Git checkout/worktree: {resolved_root}",
        )
    data: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "repository": repository,
        "remote": REMOTE_NAME,
        "branch": BRANCH_NAME,
        "commit": None,
        "tree": None,
        "root": str(resolved_root),
        "checkout": str(resolved_checkout),
        "mode": MODE_CHECKOUT_LOCAL,
    }
    validated = _validate_manifest_dict(data, resolved_root, expected_repo=repository)
    if validated is None:
        raise SourceError("manifest_invalid", f"Invalid checkout_local manifest for {resolved_root}")
    tmp = resolved_root / f".tmp-{MANIFEST_NAME}-{os.getpid()}-{secrets.token_hex(4)}"
    try:
        tmp.write_text(json.dumps(validated, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, resolved_root / MANIFEST_NAME)
    except OSError as exc:
        raise SourceError("manifest_invalid", f"Failed to write checkout_local manifest at {resolved_root}: {exc}") from exc
    finally:
        tmp.unlink(missing_ok=True)
    return validated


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
#   comment=Single-parameter use-time root resolver for non-App Python readers: derives its runtime store and returns SourceStore.latest_published(repo).root only when identity_from_file(origin) has mode == 'published' (propagating SourceError loudly); mode == 'checkout_local' or absent manifest falls through to the local checkout-root walk.,
# ]
def latest_published_root(origin: str | Path) -> Path:
    """Return the newest locally published snapshot root for a bound reader, or the checkout root when unbound."""
    ident = identity_from_file(origin)
    if ident is not None and ident.get("mode") == MODE_PUBLISHED:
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


# @beacon[
#   id=opc-source@_cli,
#   slice_labels=opc-runtime-code,
#   kind=ast,
#   comment=CLI for published_source: materialize selects its I-9 process module lazily (fd source compiled as engine.state.process, or nowitness on stdin/no fd or printed i9_module_not_loaded warning), prune removes only gone-witness staging folders and lists kept snapshots/blobs and staging, and status reads identity_from_file(__file__) strictly and prints the bound commit or JSON identity.,
# ]
def _cli(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Published runtime source materializer, pruner and status readback")
    sub = parser.add_subparsers(dest="command", required=True)
    mat = sub.add_parser("materialize", help="Materialize one exact Git commit into the runtime store")
    mat.add_argument("--repo", required=True, type=Path)
    mat.add_argument("--name", required=True)
    mat.add_argument("--commit", required=True)
    mat.add_argument("--root", type=Path, default=DEFAULT_RUNTIME_ROOT)
    mat.add_argument(
        "--process-module-fd",
        type=int,
        default=None,
        help="File descriptor carrying engine.state.process source for capture_witness",
    )

    pr = sub.add_parser("prune", help="Remove gone-witness staging folders and report kept snapshots, blobs and staging")
    pr.add_argument("--apply", action="store_true", help="Remove staging folders whose creator witness reads gone")
    pr.add_argument("--root", type=Path, default=DEFAULT_RUNTIME_ROOT)
    pr.add_argument("--json", action="store_true", help="Emit JSON output (one entry per folder with its fact and action)")

    st = sub.add_parser("status", help="Attest the running published snapshot's bound commit")
    st.add_argument("--json", action="store_true", help="Emit JSON identity instead of the plain 40-hex commit")

    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "materialize":
        process_module: Any = _UNSET
        if args.process_module_fd is not None:
            try:
                process_module = _load_process_module_from_fd(args.process_module_fd)
            except Exception as exc:
                print(f"i9_module_not_loaded: {type(exc).__name__}: {exc}", file=sys.stderr)
                process_module = None
        elif globals().get("__file__") == "<stdin>":
            process_module = None
        try:
            store = SourceStore(
                repositories={args.name: args.repo},
                root=args.root,
                process_module=process_module,
            )
            published = store.materialize(args.name, args.commit)
        except SourceError as exc:
            print(f"published_source[{exc.code}]: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(published.to_dict()))
        return 0

    if args.command == "status":
        try:
            identity = identity_from_file(__file__)
            if identity is None:
                raise SourceError(
                    "manifest_invalid",
                    f"No published-source manifest found for {__file__}",
                )
            if identity.get("mode") != MODE_PUBLISHED:
                raise SourceError(
                    "manifest_invalid",
                    f"Running snapshot is not published (mode {identity.get('mode')!r}): {__file__}",
                )
        except SourceError as exc:
            print(f"published_source[{exc.code}]: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps({
                "ok": True,
                "mode": identity["mode"],
                "repository": identity["repository"],
                "commit": identity["commit"],
                "tree": identity["tree"],
                "root": identity["root"],
                "checkout": identity["checkout"],
            }))
        else:
            print(identity["commit"])
        return 0

    try:
        res = SourceStore(root=args.root).prune(apply=args.apply)
    except SourceError as exc:
        print(f"published_source[{exc.code}]: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"published_source[prune_failed]: prune failed: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res))
    else:
        for entry in res["folders"]:
            print(f"{entry['action']} · {entry['fact']} · {entry['path']}")
        print(
            f"removed {res['removed']} · already gone {res['already_gone']} · "
            f"would remove {res['would_remove']} · kept {res['kept']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
