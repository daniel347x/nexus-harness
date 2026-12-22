#!/usr/bin/env python3
"""Static vocabulary and single repository/path resolver for HTML reports (Option C-lite, [ap:T97NBK] rev 2).

Pure stdlib tomllib module (zero SQLite access, zero stat cache, zero hardcoded fallback):
- config/report_taxonomy.toml owns [repo_kinds] (0-DB-row kinds -> repo-relative root) and non-nexus-data [repos].
- "nexus-data" is reserved and always resolves exclusively through oc_export.load_settings().repository.
- Shared by oc.sh export dir, oc.sh html open/land/file, phone_links_server /r/<ID>/, and memory/gitwriter.py.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re
import tomllib
from typing import Any

DEFAULT_PATH: Path = Path(__file__).resolve().parent.parent / "config" / "report_taxonomy.toml"
TRACKED_KINDS: frozenset[str] = frozenset({"program", "standalone"})
DEFAULT_REPO: str = "nexus-data"
RESERVED_TOP_DIRS: frozenset[str] = frozenset({"programs", "docks", "reports", "memory", ".git"})

_KIND_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_REPO_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


@dataclass(frozen=True)
class ReportTaxonomy:
    schema_version: int
    repo_kinds: dict[str, str]
    repos: dict[str, Path]


def _validate_rel_dir(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"invalid_taxonomy: {label} must be a non-empty trimmed relative POSIX path")
    if "\\" in value or "\x00" in value or value.startswith("/") or value.endswith("/"):
        raise ValueError(f"invalid_taxonomy: {label} must be a normalized relative POSIX path, got {value!r}")
    parts = value.split("/")
    if any(not p or p in (".", "..") for p in parts):
        raise ValueError(f"invalid_taxonomy: {label} contains invalid segment in {value!r}")
    if parts[0] in RESERVED_TOP_DIRS:
        raise ValueError(f"invalid_taxonomy: {label} top segment {parts[0]!r} is reserved")
    return value


def _validate_rel_html_path(relpath: Any, *, field: str = "file") -> str:
    if not isinstance(relpath, str) or not relpath or relpath != relpath.strip():
        raise ValueError(f"invalid_path: {field} must be a non-empty trimmed relative POSIX path")
    if "\\" in relpath or "\x00" in relpath or relpath.startswith("/") or relpath.endswith("/"):
        raise ValueError(f"invalid_path: {field} must be a normalized relative POSIX path, got {relpath!r}")
    parts = relpath.split("/")
    for seg in parts:
        if not seg or seg in (".", "..", ".git") or seg.endswith(".nexus-tmp") or seg == ".nexus-tmp":
            raise ValueError(f"invalid_path: {field} contains forbidden segment {seg!r} in {relpath!r}")
    lower_name = parts[-1].lower()
    if not (lower_name.endswith(".html") or lower_name.endswith(".htm")) or lower_name in (".html", ".htm"):
        raise ValueError(f"invalid_path: {field} must end in .html or .htm, got {relpath!r}")
    return relpath


# @beacon[
#   id=report-taxonomy@load_report_taxonomy,
#   slice_labels=opc-html-report,opc-export,
#   kind=ast,
#   comment=Fail-closed tomllib loader for config/report_taxonomy.toml (schema_version=1, [repo_kinds] root map, non-nexus-data [repos]); shared with resolve_repo, resolve_artifact_folder, resolve_repo_report_path, and validate_repo_report_rel_path across all report readers and writers.,
# ]
def load_report_taxonomy(path: Path | None = None) -> ReportTaxonomy:
    """Load and strictly validate config/report_taxonomy.toml on every call (zero cache, zero fallback)."""
    cfg_path = DEFAULT_PATH if path is None else Path(path)
    if not cfg_path.is_file():
        raise ValueError(f"taxonomy_missing: {cfg_path}")
    try:
        with cfg_path.open("rb") as fh:
            raw = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as err:
        raise ValueError(f"invalid_taxonomy: failed to load {cfg_path}: {err}") from None

    version = raw.get("schema_version")
    if isinstance(version, bool) or version != 1:
        raise ValueError(f"invalid_taxonomy: schema_version must be 1, got {version!r}")

    raw_kinds = raw.get("repo_kinds")
    if not isinstance(raw_kinds, dict):
        raise ValueError("invalid_taxonomy: [repo_kinds] table is required")
    repo_kinds: dict[str, str] = {}
    for key, val in raw_kinds.items():
        if not isinstance(key, str) or not _KIND_RE.fullmatch(key) or key in TRACKED_KINDS:
            raise ValueError(f"invalid_taxonomy: invalid repo_kind key {key!r}")
        repo_kinds[key] = _validate_rel_dir(val, label=f"repo_kinds.{key}")

    raw_repos = raw.get("repos")
    if raw_repos is None:
        raw_repos = {}
    if not isinstance(raw_repos, dict):
        raise ValueError("invalid_taxonomy: [repos] must be a table")
    repos: dict[str, Path] = {}
    for name, repo_val in raw_repos.items():
        if not isinstance(name, str) or not _REPO_NAME_RE.fullmatch(name):
            raise ValueError(f"invalid_taxonomy: invalid repository name {name!r}")
        if name == DEFAULT_REPO:
            raise ValueError(
                f"invalid_taxonomy: {DEFAULT_REPO!r} is reserved and owned exclusively by export.json"
            )
        if not isinstance(repo_val, str) or not repo_val.strip() or repo_val != repo_val.strip():
            raise ValueError(f"invalid_taxonomy: repos.{name} must be a non-empty absolute path string")
        repo_path = Path(repo_val)
        if not repo_path.is_absolute():
            raise ValueError(f"invalid_taxonomy: repos.{name} must be an absolute path, got {repo_val!r}")
        repos[name] = repo_path

    return ReportTaxonomy(schema_version=1, repo_kinds=repo_kinds, repos=repos)


def resolve_repo(
    repo_name: str,
    *,
    taxonomy: ReportTaxonomy | None = None,
    settings: Any = None,
) -> Path:
    """Resolve a declared repository name to its verified Git checkout root."""
    if not isinstance(repo_name, str) or not repo_name or repo_name != repo_name.strip():
        raise ValueError(f"invalid_repository: {repo_name!r}")
    if repo_name == DEFAULT_REPO:
        import oc_export

        active_settings = settings if settings is not None else oc_export.load_settings()
        repo_root = Path(active_settings.repository)
    else:
        tax = taxonomy if taxonomy is not None else load_report_taxonomy()
        if repo_name not in tax.repos:
            raise ValueError(f"unknown_repository: {repo_name!r}")
        repo_root = tax.repos[repo_name]
    if not repo_root.is_dir() or not (repo_root / ".git").is_dir():
        raise ValueError(f"repository_unavailable: {repo_name!r} at {repo_root}")
    return repo_root


def resolve_artifact_folder(repo_root: Path, artifact_path: str) -> Path:
    """Resolve a tracked report's relative artifact_path to its contained parent folder inside repo_root."""
    if not isinstance(artifact_path, str) or not artifact_path or artifact_path != artifact_path.strip():
        raise ValueError(f"invalid_artifact_path: {artifact_path!r}")
    if "\\" in artifact_path or "\x00" in artifact_path or artifact_path.startswith("/") or artifact_path.endswith("/"):
        raise ValueError(f"invalid_artifact_path: {artifact_path!r}")
    parts = artifact_path.split("/")
    if len(parts) < 2 or any(not p or p in (".", "..") for p in parts):
        raise ValueError(f"invalid_artifact_path: {artifact_path!r}")
    root = Path(repo_root).resolve()
    folder = (root / PurePosixPath(artifact_path)).parent.resolve()
    if not folder.is_relative_to(root) or folder == root:
        raise ValueError(f"artifact_path_escapes_repo: {artifact_path!r}")
    return folder


def resolve_repo_report_path(
    kind: str,
    relpath: str,
    *,
    repo_name: str = DEFAULT_REPO,
    taxonomy: ReportTaxonomy | None = None,
    settings: Any = None,
) -> tuple[Path, str]:
    """Validate a repository-scope report (--kind + --file + --repo) and return (repo_root, full_rel_path)."""
    tax = taxonomy if taxonomy is not None else load_report_taxonomy()
    if kind in TRACKED_KINDS:
        raise ValueError(
            f"tracked_report_kind: --kind {kind!r} is tracked in engine.sqlite3; use oc.sh html open instead"
        )
    if kind not in tax.repo_kinds:
        raise ValueError(f"unknown_report_kind: {kind!r}")
    clean_file = _validate_rel_html_path(relpath, field="--file")
    repo_root = resolve_repo(repo_name, taxonomy=tax, settings=settings)
    root_rel = tax.repo_kinds[kind]
    full_rel = f"{root_rel}/{clean_file}"
    root_abs = (repo_root / root_rel).resolve()
    target_abs = (repo_root / full_rel).resolve()
    if not target_abs.is_relative_to(root_abs) or target_abs == root_abs:
        raise ValueError(f"invalid_path: {full_rel!r} escapes {root_rel!r}")
    return repo_root, full_rel


def validate_repo_report_rel_path(
    kind: str,
    rel_path: str,
    *,
    repo_root: Path,
    taxonomy: ReportTaxonomy | None = None,
) -> str:
    """Validate an already-prefixed repo-report rel_path inside repo_root (used by MemoryWriter drain)."""
    tax = taxonomy if taxonomy is not None else load_report_taxonomy()
    if kind not in tax.repo_kinds:
        raise ValueError(f"unknown_report_kind: {kind!r}")
    root_rel = tax.repo_kinds[kind]
    prefix = f"{root_rel}/"
    if not isinstance(rel_path, str) or not rel_path.startswith(prefix):
        raise ValueError(f"invalid_path: {rel_path!r} must sit under {prefix!r}")
    sub_rel = rel_path[len(prefix):]
    clean_sub = _validate_rel_html_path(sub_rel, field="rel_path")
    clean_full = f"{root_rel}/{clean_sub}"
    root_abs = (Path(repo_root) / root_rel).resolve()
    target_abs = (Path(repo_root) / clean_full).resolve()
    if not target_abs.is_relative_to(root_abs) or target_abs == root_abs:
        raise ValueError(f"invalid_path: {clean_full!r} escapes {root_rel!r}")
    return clean_full
