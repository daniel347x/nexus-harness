"""Explicit Asset Catalog loader, validator, fingerprint, and watched-root classifier.

Implements MasterSpec [ap:K22O85] §5.1, §5.2, and §5.6:
- Loads `config/backup.json` v2 and merges active `action == "allowlist"` decisions.
- Refuses catch-all critical tree roots (bare `.config`, `.local/state/opencode-companion`,
  `.claude`, `$HOME`, `/`, relative or forbidden roots) with `GuardError`.
- Computes deterministic SHA-256 `catalog_fingerprint(asset)` for cutover baseline reset.
- Classifies watched-root entries deterministically against declared Asset sources,
  active `ignore`/`allowlist` decisions, `known_unbacked`, and `known_ephemeral`.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import posixpath
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import nexus_adapter

from .decisions import (
    DEFAULT_DECISIONS_REL,
    GLOB_CHARS,
    SQLITE_SIDECARS,
    ActiveDecisions,
    GuardError,
    load_active,
)

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "backup.json"
KNOWN_BACKUP_DUE_KEYS: tuple[str, ...] = (
    "15m",
    "1h",
    "6h",
    "daily",
    "k-second",
    "library-daily",
    "library-memory",
    "library-repository",
    "library-weekly-host",
    "library-weekly-transcripts",
    "verify",
)
VALID_KINDS = ("tree", "sqlite", "nodes", "rebuild", "git")
VALID_CRITICALITIES = ("critical", "standard")
VALID_SHRINK_POLICIES = ("strict", "floor_only", "off")
DRIVE_ROOT_RE = re.compile(r"^/mnt/[A-Za-z]/?$")
BARE_WILDCARD_NAMES = frozenset({"*", "**", ".*", "*.*"})
FORBIDDEN_CRITICAL_REL_DIRS = frozenset({
    ".config",
    ".local",
    ".local/state",
    ".local/state/opencode-companion",
    ".claude",
})
FORBIDDEN_SYSTEM_ROOTS = frozenset({
    "/",
    "/home",
    "/mnt",
    "/mnt/wsl",
    "/mnt/wslg",
    "/var",
    "/var/lib",
    "/tmp",
    "/etc",
    "/usr",
    "/root",
})


@dataclass(frozen=True)
class RetentionDomain:
    domain_id: str
    keep: dict[str, Any]
    max_removals_per_run: int = 4


@dataclass(frozen=True)
class Asset:
    group: str
    title: str
    kind: str  # "tree" | "sqlite" | "nodes" | "rebuild" | "git"
    tiers: tuple[str, ...]
    criticality: str  # "critical" | "standard"
    retention_domain: str
    shrink_policy: str  # "strict" | "floor_only" | "off"
    resolved_root: Path | None
    sources: tuple[str, ...]
    effective_sources: tuple[str, ...]
    exclude: tuple[str, ...]
    effective_excludes: tuple[str, ...]
    required: tuple[str, ...]
    delta: bool = False
    folder: str | None = None
    level: int = 6
    only_when_changed: bool = False
    root_key: str | None = None
    shrink_floor: dict[str, Any] = field(default_factory=dict)
    parse_check: tuple[str, ...] = ()
    library: dict[str, Any] = field(default_factory=dict)
    restore: dict[str, Any] = field(default_factory=dict)
    allowlist_sources: tuple[str, ...] = ()
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Catalog:
    schema_version: int
    config_path: Path
    user: str
    home: Path
    local_root: Path
    library_root: Path | None
    library_credentials: str
    library_repository: dict[str, Any] | None
    state_dir: Path
    decisions_dir: Path
    universal_excludes: tuple[str, ...]
    watched_roots: tuple[str, ...]
    known_unbacked: dict[str, tuple[str, ...]]
    known_ephemeral: dict[str, tuple[str, ...]]
    retention_domains: dict[str, RetentionDomain]
    groups: dict[str, Asset]
    ladder: dict[str, int]
    max_removals_per_run: int
    shrink: dict[str, Any]
    backup_due_s: dict[str, int]
    daily_lock_wait_seconds: int
    six_hour_lock_wait_seconds: int
    library_lock_wait_seconds: int
    verify_lock_wait_seconds: int
    gzip_workers: int
    parallel_gzip_min_bytes: int
    stage_reserve_bytes: int
    library_retention: dict[str, Any]
    scan_workers: int
    raw: dict[str, Any] = field(default_factory=dict)

    def stage_dir(self) -> Path:
        return self.state_dir / "stage"

    def watched_root_paths(self) -> tuple[Path, ...]:
        return tuple(self.home / wr for wr in self.watched_roots)

    def domain_for(self, group: str) -> RetentionDomain:
        asset = self.groups[group]
        return self.retention_domains[asset.retention_domain]

    def protected_roots(self) -> tuple[Path, ...]:
        roots: list[Path] = [self.local_root, self.state_dir, self.decisions_dir]
        if self.library_root is not None:
            roots.append(self.library_root)
        k_asset = self.groups.get("K")
        if k_asset is not None:
            second = k_asset.raw.get("second_root")
            if isinstance(second, str) and second.strip():
                roots.append(Path(second))
        return tuple(roots)


def _is_forbidden_system_root(path_str: str, home_real: str) -> bool:
    clean = path_str.rstrip("/") or "/"
    if clean in FORBIDDEN_SYSTEM_ROOTS or clean == home_real:
        return True
    return bool(DRIVE_ROOT_RE.fullmatch(clean))


def _validate_critical_tree_source(
    group: str,
    src: str,
    resolved_root: Path | None,
    home_real: str,
) -> str:
    """Validate one source entry of a critical tree asset; raise GuardError on catch-all/forbidden roots."""
    if not isinstance(src, str) or not src.strip() or "\x00" in src:
        raise GuardError(f"group {group}: empty or invalid source {src!r}")
    raw = src.strip()
    if raw in ("~", "~/", "$HOME", "${HOME}") or raw.startswith(("~/", "$HOME/", "${HOME}/")):
        raise GuardError(f"group {group}: forbidden home/root token in critical tree source {src!r}")
    if raw.startswith("/"):
        raise GuardError(f"group {group}: absolute/root path forbidden in critical tree source {src!r}")
    if ".." in Path(raw).parts:
        raise GuardError(f"group {group}: parent traversal ('..') forbidden in critical tree source {src!r}")

    norm_rel = posixpath.normpath(raw).strip("/")
    if norm_rel in ("", ".", ".."):
        raise GuardError(f"group {group}: bare root '.' forbidden in critical tree source {src!r}")

    # Reject bare top-level or watched-root wildcard sweeps (e.g., '*', '.config/*', '.claude/*').
    base = posixpath.basename(norm_rel)
    parent = posixpath.dirname(norm_rel)
    if base in BARE_WILDCARD_NAMES:
        if parent in ("", ".") or parent in FORBIDDEN_CRITICAL_REL_DIRS:
            raise GuardError(f"group {group}: catch-all wildcard forbidden in critical tree source {src!r}")

    if resolved_root is not None:
        root_real = os.path.realpath(str(resolved_root))
        if _is_forbidden_system_root(root_real, home_real) and root_real != home_real:
            raise GuardError(f"group {group}: forbidden root {resolved_root} on critical tree asset")
        joined = posixpath.normpath(f"{root_real}/{norm_rel}")
        if _is_forbidden_system_root(joined, home_real):
            raise GuardError(f"group {group}: critical tree source {src!r} resolves to forbidden root {joined}")
        forbidden_abs = {
            posixpath.normpath(f"{home_real}/{rel}") for rel in FORBIDDEN_CRITICAL_REL_DIRS
        }
        if joined in forbidden_abs:
            raise GuardError(
                f"group {group}: critical tree asset must not list bare catch-all directory {src!r} ({joined})"
            )
    elif norm_rel in FORBIDDEN_CRITICAL_REL_DIRS:
        raise GuardError(f"group {group}: critical tree asset must not list bare catch-all directory {src!r}")

    return norm_rel


def _validate_watched_and_known(
    cfg: dict[str, Any],
    path: Path,
) -> tuple[tuple[str, ...], dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
    raw_watched = cfg.get("watched_roots")
    if not isinstance(raw_watched, list):
        raise GuardError(f"{path}: watched_roots must be a list of relative paths")
    watched: list[str] = []
    for item in raw_watched:
        if not isinstance(item, str) or not item.strip():
            raise GuardError(f"{path}: watched_roots entry must be a non-empty string, got {item!r}")
        raw = item.strip()
        if raw.startswith("/") or ".." in Path(raw).parts:
            raise GuardError(f"{path}: watched_roots entry must be a safe relative path, got {item!r}")
        norm = posixpath.normpath(raw).strip("/")
        if norm in ("", "."):
            raise GuardError(f"{path}: watched_roots entry cannot be bare home, got {item!r}")
        if norm not in watched:
            watched.append(norm)

    def _parse_root_map(field_name: str) -> dict[str, tuple[str, ...]]:
        raw_map = cfg.get(field_name, {})
        if not isinstance(raw_map, dict):
            raise GuardError(f"{path}: {field_name} must be an object mapping watched root -> pattern list")
        out: dict[str, tuple[str, ...]] = {}
        for key, vals in raw_map.items():
            if not isinstance(key, str) or not key.strip() or key.startswith("/") or ".." in Path(key).parts:
                raise GuardError(f"{path}: {field_name} key must be a safe relative root, got {key!r}")
            if not isinstance(vals, list) or not all(isinstance(v, str) and v.strip() for v in vals):
                raise GuardError(f"{path}: {field_name}[{key!r}] must be a list of non-empty strings")
            norm_key = posixpath.normpath(key.strip()).strip("/")
            out[norm_key] = tuple(v.strip() for v in vals)
        return out

    known_unbacked = _parse_root_map("known_unbacked")
    known_ephemeral = _parse_root_map("known_ephemeral")
    return tuple(watched), known_unbacked, known_ephemeral


def _parse_retention_domains(
    cfg: dict[str, Any],
    path: Path,
    default_max_removals: int,
) -> dict[str, RetentionDomain]:
    raw_domains = cfg.get("retention_domains")
    if not isinstance(raw_domains, dict) or not raw_domains:
        raise GuardError(f"{path}: retention_domains must be a non-empty object")
    out: dict[str, RetentionDomain] = {}
    for domain_id, spec in raw_domains.items():
        if not isinstance(domain_id, str) or not domain_id.strip():
            raise GuardError(f"{path}: retention_domains key must be non-empty string")
        if not isinstance(spec, dict):
            raise GuardError(f"{path}: retention_domains[{domain_id!r}] must be an object")
        keep = spec.get("keep")
        if not isinstance(keep, dict) or not keep:
            raise GuardError(f"{path}: retention_domains[{domain_id!r}].keep must be a non-empty object")
        max_rem = int(spec.get("max_removals_per_run", default_max_removals))
        if max_rem < 1:
            raise GuardError(f"{path}: retention_domains[{domain_id!r}].max_removals_per_run must be >= 1")
        out[domain_id] = RetentionDomain(domain_id=domain_id, keep=dict(keep), max_removals_per_run=max_rem)
    return out


def _dedupe_preserve(items: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return tuple(out)


def _home_relative(value: str, home_path: Path) -> Path:
    """Resolve a configured path against the catalog's home: only a leading `~/` means home, never $HOME."""
    if value == "~":
        return home_path
    if value.startswith("~/"):
        return home_path / value[2:]
    return Path(value)


def _resolve_library_repository(
    cfg: dict[str, Any],
    home_path: Path,
    config_path: Path,
) -> dict[str, Any] | None:
    """Resolve `library_repository.source` from `export.json`, fail-closed; `default_source` ONLY when it is absent.

    An existing settings file that cannot be read, is not a UTF-8 JSON object, or names a missing/empty/relative
    repository raises `GuardError`: a broken relocation file must never silently fall back to a stale repository.
    """
    raw = cfg.get("library_repository")
    if not isinstance(raw, dict):
        return None
    lib_repo = dict(raw)
    if "source" in lib_repo:
        return lib_repo
    raw_sp = lib_repo.get("export_settings_path") or "~/.config/opencode-companion/export.json"
    if not isinstance(raw_sp, str) or not raw_sp.strip():
        raise GuardError(f"{config_path}: library_repository.export_settings_path must be a non-empty path")
    settings_path = _home_relative(raw_sp.strip(), home_path)
    try:
        text = settings_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        default_src = lib_repo.get("default_source")
        if not isinstance(default_src, str) or not default_src.strip() or not os.path.isabs(default_src):
            raise GuardError(
                f"{config_path}: {settings_path} does not exist and library_repository.default_source "
                f"is not a non-empty absolute path ({default_src!r})"
            )
        lib_repo["source"] = default_src
        return lib_repo
    except (OSError, UnicodeError) as error:
        raise GuardError(f"{config_path}: cannot read {settings_path}: {error}") from error
    try:
        data = json.loads(text)
    except ValueError as error:
        raise GuardError(f"{config_path}: {settings_path} is not valid JSON: {error}") from error
    if not isinstance(data, dict):
        raise GuardError(f"{config_path}: {settings_path} must hold a JSON object")
    repository = data.get("repository")
    if not isinstance(repository, str) or not repository.strip():
        raise GuardError(f"{config_path}: {settings_path} must name a non-empty 'repository' string")
    repo = _home_relative(repository.strip(), home_path)
    repo = nexus_adapter.windows_to_wsl(repo)
    if not os.path.isabs(str(repo)):
        raise GuardError(f"{config_path}: {settings_path} names a relative repository {repository!r}")
    lib_repo["source"] = str(repo)
    return lib_repo


def _parse_backup_due_s(cfg: dict[str, Any], path: Path) -> dict[str, int]:
    """Parse strict `backup_due_s` map (non-empty strings -> positive ints, never bool/float/<=0; zero defaults)."""
    if "backup_due_s" not in cfg:
        return {}
    raw_due = cfg["backup_due_s"]
    if not isinstance(raw_due, dict):
        raise GuardError(f"{path}: backup_due_s must be an object mapping due key -> positive integer seconds")
    out: dict[str, int] = {}
    for key, val in raw_due.items():
        if not isinstance(key, str) or not key.strip() or key != key.strip():
            raise GuardError(f"{path}: backup_due_s key must be a non-empty trimmed string, got {key!r}")
        if type(val) is not int or val <= 0:
            raise GuardError(
                f"{path}: backup_due_s[{key!r}] must be a positive integer (seconds), got {val!r}"
            )
        out[key] = val
    return out


# @beacon[
#   id=backup@configured_due_keys,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Returns the exact ordered tuple of active N-10 backup-due keys configured by this Catalog (tiers present in groups, k-second when K.second_root is set, active Library sets when library_root is set, and verify) with zero hardcoded defaults.,
# ]
def configured_due_keys(cat: Catalog) -> tuple[str, ...]:
    """Return the exact ordered N-10 due keys active for this Catalog configuration."""
    keys: list[str] = []
    group_tiers = {t for asset in cat.groups.values() for t in asset.tiers}
    for tier in ("15m", "1h", "6h", "daily"):
        if tier in group_tiers:
            keys.append(tier)
    k_asset = cat.groups.get("K")
    if k_asset is not None:
        second = k_asset.raw.get("second_root")
        if isinstance(second, str) and second.strip():
            keys.append("k-second")
    if cat.library_root is not None:
        keys.append("library-daily")
        if "M" in cat.groups:
            keys.append("library-memory")
        if cat.library_repository:
            keys.append("library-repository")
        if "F" in cat.groups:
            keys.append("library-weekly-host")
        if "C" in cat.groups:
            keys.append("library-weekly-transcripts")
    keys.append("verify")
    return tuple(keys)


# @beacon[
#   id=backup@validate_backup_due_s,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Validates cat.backup_due_s strictly against configured_due_keys(cat) (allowing k-second when Group K is declared even if second_root is off, while requiring it when second_root is set), refusing missing or unconfigured keys by name and returning the active key -> due_s map.,
# ]
def validate_backup_due_s(cat: Catalog) -> dict[str, int]:
    """Validate cat.backup_due_s against configured_due_keys(cat); refuse missing or unconfigured keys by name."""
    active_keys = configured_due_keys(cat)
    required = set(active_keys)
    allowed = set(active_keys)
    if "K" in cat.groups:
        allowed.add("k-second")
    present = set(cat.backup_due_s)
    missing = sorted(required - present)
    if missing:
        raise GuardError(
            f"{cat.config_path}: backup_due_s is missing configured key(s): {', '.join(missing)}"
        )
    extra = sorted(present - allowed)
    if extra:
        raise GuardError(
            f"{cat.config_path}: backup_due_s declares unconfigured key(s): {', '.join(extra)}"
        )
    out: dict[str, int] = {}
    for key in active_keys:
        val = cat.backup_due_s[key]
        if type(val) is not int or val <= 0:
            raise GuardError(
                f"{cat.config_path}: backup_due_s[{key!r}] must be a positive integer (seconds), got {val!r}"
            )
        out[key] = val
    return out


# @beacon[
#   id=backup@load_catalog,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Loads config/backup.json v2 merged with active allowlist decisions (no env overrides); refuses bare catch-all critical roots and relative/forbidden roots; validates watched_roots, known_unbacked, known_ephemeral, retention_domains, and strict positive-int backup_due_s; resolves library_repository.source strictly from export.json (default_source ONLY when that file is absent; any unreadable, malformed, non-object, empty or relative repository fails closed).,
# ]
def load_catalog(
    config_path: Path | str | None = None,
    decisions_dir: Path | str | None = None,
) -> Catalog:
    """Load config/backup.json v2, merge active allowlist decisions, and enforce all catalog guards."""
    resolved_cfg_path = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
    try:
        cfg = json.loads(resolved_cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise GuardError(f"{resolved_cfg_path}: failed to read config JSON: {err}") from err
    if not isinstance(cfg, dict):
        raise GuardError(f"{resolved_cfg_path}: config root must be a JSON object")

    schema_version = cfg.get("schema_version")
    if schema_version != 2:
        raise GuardError(f"{resolved_cfg_path}: expected schema_version=2, got {schema_version!r}")

    for key in ("user", "home", "local_root", "state_dir"):
        val = cfg.get(key)
        if not isinstance(val, str) or not val.strip():
            raise GuardError(f"{resolved_cfg_path}: {key} is empty")
    for key in ("home", "local_root", "state_dir", "library_root"):
        if key in cfg and cfg[key] is not None:
            if not isinstance(cfg[key], str) or not os.path.isabs(cfg[key]):
                raise GuardError(f"{resolved_cfg_path}: {key} must be an absolute path, got {cfg[key]!r}")

    home_path = Path(cfg["home"])
    home_real = os.path.realpath(str(home_path))
    if home_real in ("/", "/home"):
        raise GuardError(f"{resolved_cfg_path}: home cannot be {cfg['home']!r}")

    for key in ("local_root", "state_dir", "library_root"):
        val = cfg.get(key)
        if val is not None:
            real_val = os.path.realpath(val)
            if _is_forbidden_system_root(real_val, home_real):
                raise GuardError(f"{resolved_cfg_path}: {key} cannot be forbidden root {val!r}")

    library_credentials = cfg.get("library_credentials", "none")
    if library_credentials not in ("none", "clear"):
        raise GuardError(f"{resolved_cfg_path}: library_credentials must be 'none' or 'clear'")

    # Resolve decisions directory strictly from explicit arg or config decisions_dir (no env override).
    if decisions_dir is not None:
        resolved_dec_dir = Path(decisions_dir)
    else:
        raw_dec = cfg.get("decisions_dir", DEFAULT_DECISIONS_REL)
        if not isinstance(raw_dec, str) or not raw_dec.strip():
            raise GuardError(f"{resolved_cfg_path}: decisions_dir must be a non-empty path")
        resolved_dec_dir = Path(raw_dec) if os.path.isabs(raw_dec) else (home_path / raw_dec)

    raw_uex = cfg.get("universal_excludes", ["*.lock", "*.pid", "*.tmp", "*.part"])
    if not isinstance(raw_uex, list) or not all(isinstance(x, str) and x.strip() for x in raw_uex):
        raise GuardError(f"{resolved_cfg_path}: universal_excludes must be a list of non-empty strings")
    universal_excludes = tuple(x.strip() for x in raw_uex)

    watched_roots, known_unbacked, known_ephemeral = _validate_watched_and_known(cfg, resolved_cfg_path)
    default_max_rem = int(cfg.get("max_removals_per_run", 4))
    retention_domains = _parse_retention_domains(cfg, resolved_cfg_path, default_max_rem)

    raw_groups = cfg.get("groups")
    if not isinstance(raw_groups, dict) or not raw_groups:
        raise GuardError(f"{resolved_cfg_path}: groups must be a non-empty object")

    active_decisions = load_active(resolved_dec_dir)
    allowlist_by_group = active_decisions.allowlist_by_group

    groups: dict[str, Asset] = {}
    for gname, gcfg in raw_groups.items():
        if not isinstance(gcfg, dict):
            raise GuardError(f"{resolved_cfg_path}: group {gname} must be an object")

        kind = gcfg.get("kind")
        if kind not in VALID_KINDS:
            raise GuardError(f"{resolved_cfg_path}: group {gname}: invalid kind {kind!r}")

        criticality = gcfg.get("criticality", "critical")
        if criticality not in VALID_CRITICALITIES:
            raise GuardError(f"{resolved_cfg_path}: group {gname}: invalid criticality {criticality!r}")

        shrink_policy = gcfg.get("shrink_policy", "strict")
        if shrink_policy not in VALID_SHRINK_POLICIES:
            raise GuardError(f"{resolved_cfg_path}: group {gname}: invalid shrink_policy {shrink_policy!r}")

        retention_domain = gcfg.get("retention_domain") or gcfg.get("folder") or "ladder"
        if retention_domain not in retention_domains:
            raise GuardError(
                f"{resolved_cfg_path}: group {gname}: unknown retention_domain {retention_domain!r}"
            )

        root_key = gcfg.get("root_key")
        if root_key is not None:
            if not isinstance(root_key, str) or not root_key.strip() or "root" in gcfg:
                raise GuardError(
                    f"{resolved_cfg_path}: group {gname}: root_key must be a non-empty string and never beside root"
                )
            resolved_root: Path | None = None
        else:
            raw_root = gcfg.get("root")
            if raw_root is not None:
                if not isinstance(raw_root, str) or not raw_root.strip() or not os.path.isabs(raw_root):
                    raise GuardError(
                        f"{resolved_cfg_path}: group {gname}: root must be an absolute path, got {raw_root!r}"
                    )
                if _is_forbidden_system_root(os.path.realpath(raw_root), home_real):
                    raise GuardError(
                        f"{resolved_cfg_path}: group {gname}: root cannot be forbidden root {raw_root!r}"
                    )
                resolved_root = Path(raw_root)
            else:
                resolved_root = home_path

        tiers_raw = gcfg.get("tiers") or ["15m", "daily"]
        if not isinstance(tiers_raw, list) or not all(isinstance(t, str) and t.strip() for t in tiers_raw):
            raise GuardError(f"{resolved_cfg_path}: group {gname}: tiers must be a list of strings")
        tiers = tuple(t.strip() for t in tiers_raw)

        # Normalize declared sources & required paths per kind.
        if kind == "tree":
            raw_sources = gcfg.get("sources")
            if not isinstance(raw_sources, list) or not raw_sources:
                raise GuardError(f"{resolved_cfg_path}: group {gname}: tree group requires non-empty sources list")
            declared_sources_list: list[str] = []
            for src in raw_sources:
                if criticality == "critical":
                    norm_src = _validate_critical_tree_source(gname, src, resolved_root, home_real)
                else:
                    if not isinstance(src, str) or not src.strip() or src.strip().startswith("/") or ".." in Path(src).parts:
                        raise GuardError(f"{resolved_cfg_path}: group {gname}: invalid tree source {src!r}")
                    norm_src = posixpath.normpath(src.strip()).strip("/")
                    if norm_src in ("", "."):
                        raise GuardError(f"{resolved_cfg_path}: group {gname}: invalid bare tree source {src!r}")
                declared_sources_list.append(norm_src)
            declared_sources = _dedupe_preserve(declared_sources_list)
            raw_req = gcfg.get("required", [])
            if not isinstance(raw_req, list):
                raise GuardError(f"{resolved_cfg_path}: group {gname}: required must be a list for tree groups")
            required = tuple(posixpath.normpath(str(r).strip()).strip("/") for r in raw_req if str(r).strip())
        elif kind == "sqlite":
            src = gcfg.get("source")
            if not isinstance(src, str) or not src.strip() or src.strip().startswith("/") or ".." in Path(src).parts:
                raise GuardError(f"{resolved_cfg_path}: group {gname}: sqlite group requires safe relative source")
            norm_src = posixpath.normpath(src.strip()).strip("/")
            declared_sources = (norm_src,)
            required = (norm_src,) if bool(gcfg.get("required", False)) else ()
        elif kind == "git":
            raw_roots = gcfg.get("roots")
            if not isinstance(raw_roots, list) or not raw_roots:
                raise GuardError(f"{resolved_cfg_path}: group {gname}: git group requires non-empty roots list")
            for gr in raw_roots:
                if not isinstance(gr, str) or not os.path.isabs(gr):
                    raise GuardError(f"{resolved_cfg_path}: group {gname}: git root must be absolute, got {gr!r}")
            declared_sources = tuple(raw_roots)
            required = ()
        else:
            raw_sources = gcfg.get("sources") or []
            declared_sources = tuple(str(s) for s in raw_sources)
            raw_req = gcfg.get("required")
            if isinstance(raw_req, list):
                required = tuple(str(r) for r in raw_req)
            else:
                required = ()

        # Merge active allowlist decisions for tree groups (auto-deduplicated against declared config sources).
        merged_allowlist: list[str] = []
        if kind == "tree" and resolved_root is not None and gname in allowlist_by_group:
            root_real_path = Path(os.path.realpath(str(resolved_root)))
            for canon in allowlist_by_group[gname]:
                c_path = Path(canon)
                if not c_path.is_relative_to(root_real_path) or c_path == root_real_path:
                    continue
                rel = c_path.relative_to(root_real_path).as_posix()
                if criticality == "critical":
                    rel = _validate_critical_tree_source(gname, rel, resolved_root, home_real)
                if rel not in declared_sources and rel not in merged_allowlist:
                    merged_allowlist.append(rel)

        effective_sources = _dedupe_preserve(list(declared_sources) + merged_allowlist)

        raw_exclude = gcfg.get("exclude") or []
        if not isinstance(raw_exclude, list):
            raise GuardError(f"{resolved_cfg_path}: group {gname}: exclude must be a list")
        group_excludes = tuple(str(x).strip() for x in raw_exclude if str(x).strip())
        if kind == "tree":
            effective_excludes = _dedupe_preserve(list(group_excludes) + list(universal_excludes))
        else:
            effective_excludes = group_excludes

        groups[gname] = Asset(
            group=gname,
            title=str(gcfg.get("title", "")),
            kind=kind,
            tiers=tiers,
            criticality=criticality,
            retention_domain=retention_domain,
            shrink_policy=shrink_policy,
            resolved_root=resolved_root,
            sources=declared_sources,
            effective_sources=effective_sources,
            exclude=group_excludes,
            effective_excludes=effective_excludes,
            required=required,
            delta=bool(gcfg.get("delta", False)),
            folder=gcfg.get("folder"),
            level=int(gcfg.get("level", 6)),
            only_when_changed=bool(gcfg.get("only_when_changed", False)),
            root_key=root_key,
            shrink_floor=dict(gcfg.get("shrink_floor") or {}),
            parse_check=tuple(str(p) for p in (gcfg.get("parse_check") or [])),
            library=dict(gcfg.get("library") or {}),
            restore=dict(gcfg.get("restore") or {}),
            allowlist_sources=tuple(merged_allowlist),
            raw=dict(gcfg),
        )

    return Catalog(
        schema_version=2,
        config_path=resolved_cfg_path,
        user=cfg["user"],
        home=home_path,
        local_root=Path(cfg["local_root"]),
        library_root=Path(cfg["library_root"]) if cfg.get("library_root") is not None else None,
        library_credentials=library_credentials,
        library_repository=_resolve_library_repository(cfg, home_path, resolved_cfg_path),
        state_dir=Path(cfg["state_dir"]),
        decisions_dir=resolved_dec_dir,
        universal_excludes=universal_excludes,
        watched_roots=watched_roots,
        known_unbacked=known_unbacked,
        known_ephemeral=known_ephemeral,
        retention_domains=retention_domains,
        groups=groups,
        ladder=dict(cfg.get("ladder") or {}),
        max_removals_per_run=default_max_rem,
        shrink=dict(cfg.get("shrink") or {}),
        backup_due_s=_parse_backup_due_s(cfg, resolved_cfg_path),
        daily_lock_wait_seconds=int(cfg.get("daily_lock_wait_seconds", 900)),
        six_hour_lock_wait_seconds=int(cfg.get("six_hour_lock_wait_seconds", 3600)),
        library_lock_wait_seconds=int(cfg.get("library_lock_wait_seconds", 3600)),
        verify_lock_wait_seconds=int(cfg.get("verify_lock_wait_seconds", 3600)),
        gzip_workers=int(cfg.get("gzip_workers", 8)),
        parallel_gzip_min_bytes=int(cfg.get("parallel_gzip_min_bytes", 268435456)),
        stage_reserve_bytes=int(cfg.get("stage_reserve_bytes", 8589934592)),
        library_retention=dict(cfg.get("library_retention") or {}),
        scan_workers=int(cfg.get("scan_workers", 16)),
        raw=cfg,
    )


# @beacon[
#   id=backup@is_clean_group_receipt,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=The ONE clean-receipt rule: a group entry counts as a clean/good copy only when it reports status "ok" AND names no missing required source, so a receipt with missing_required is never selected for restore, last-good, unchanged reuse, verification or retention.,
# ]
def is_clean_group_receipt(group: Any) -> bool:
    """True only for a group entry that is both `status == "ok"` and free of `missing_required` (§5.3, WO1)."""
    return isinstance(group, Mapping) and group.get("status") == "ok" and not group.get("missing_required")


# @beacon[
#   id=backup@catalog_fingerprint,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Computes the deterministic SHA-256 scope digest for one Asset (kind, resolved_root, effective_sources, effective_excludes, required, delta, and the tree-only measure contract) so declared catalog edits or a measure-rule change trigger a one-shot baseline_reset instead of a false shrink alarm.,
# ]
def catalog_fingerprint(asset: Asset) -> str:
    """Deterministic SHA-256 digest of an Asset's declared scope and measure contract (§5.2, §5.4)."""
    root_str = str(asset.resolved_root) if asset.resolved_root is not None else f"root_key:{asset.root_key}"
    payload: dict[str, Any] = {
        "kind": asset.kind,
        "root": root_str,
        "sources": sorted(asset.effective_sources),
        "exclude": sorted(asset.effective_excludes),
        "required": sorted(asset.required),
        "delta": bool(asset.delta),
    }
    if asset.kind == "tree":
        # Tree measures count packed files only: SQLite -wal/-shm/-journal sidecars are excluded.
        # Changing the rule changes the digest, so the first run on the new rule resets the
        # percentage baseline once instead of comparing clean counts against old inflated ones.
        payload["measure_excludes_sqlite_sidecars"] = True
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def assets_for_tier(cat: Catalog, tier: str) -> list[Asset]:
    """Return every Asset participating in the given backup tier in catalog order."""
    return [asset for asset in cat.groups.values() if tier in asset.tiers]


def _excluded(rel: str, patterns: Sequence[str]) -> bool:
    for pattern in patterns:
        pat = pattern.rstrip("/")
        if fnmatch.fnmatchcase(rel, pat):
            return True
        if "/" not in pat and fnmatch.fnmatchcase(os.path.basename(rel), pat):
            return True
    return False


def _normalize_scope_rel(rel: str) -> str | None:
    if not isinstance(rel, str):
        return None
    parts: list[str] = []
    for part in rel.split("/"):
        if part == "" or part == ".":
            continue
        if part == "..":
            return None
        parts.append(part)
    if not parts:
        return None
    return "/".join(parts)


def _source_match_depth(parts: list[str], source: str) -> int | None:
    clean = source.strip("/")
    if not clean:
        return None
    if clean == ".":
        return 0
    src_parts = [p for p in clean.split("/") if p and p != "."]
    if not src_parts or ".." in src_parts or len(parts) < len(src_parts):
        return None
    if any(ch in clean for ch in GLOB_CHARS):
        if all(fnmatch.fnmatchcase(parts[i], src_parts[i]) for i in range(len(src_parts))):
            return len(src_parts)
        return None
    if parts[: len(src_parts)] == src_parts:
        return len(src_parts)
    return None


def scope_admits_member(
    sources: Sequence[str],
    exclude: Sequence[str] | Any,
    rel: str,
) -> bool:
    """The ONE shared tree-scope membership predicate used by both walk_tree and Library projection.

    Returns True iff `rel` falls under at least one entry in `sources` and neither the matched
    source entry nor any descendant prefix through `rel` is rejected by `exclude`.
    """
    skip = exclude if callable(exclude) else (lambda p: _excluded(p, exclude))
    if rel == ".":
        return any(s.strip("/") == "." for s in sources) and not skip(".")
    norm = _normalize_scope_rel(rel)
    if norm is None:
        return False
    parts = norm.split("/")
    for source in sources:
        depth = _source_match_depth(parts, source)
        if depth is None:
            continue
        if depth == 0:
            if skip("."):
                continue
            start = 1
        else:
            start = depth
        rejected = False
        for i in range(start, len(parts) + 1):
            if skip("/".join(parts[:i])):
                rejected = True
                break
        if not rejected:
            return True
    return False


# @beacon[
#   id=backup@asset_admits_member,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Single catalog-owned tree-member scope predicate over Asset.{effective_sources,effective_excludes}, backed by the same scope_admits_member function used by walk_tree and Library projection.,
# ]
def asset_admits_member(asset: Asset, rel: str) -> bool:
    """True iff POSIX relative path `rel` is admitted by `asset`'s effective sources and excludes."""
    if _normalize_scope_rel(rel) is None:
        return False
    return scope_admits_member(asset.effective_sources, asset.effective_excludes, rel)


def _source_covers_path(
    rel_from_root: str,
    src: str,
    asset: Asset,
    root_real: Path,
    target_path: Path,
) -> bool:
    clean_src = src.strip("/")
    if not clean_src:
        return False
    # Exact or glob match on the relative path from root.
    if any(ch in clean_src for ch in GLOB_CHARS):
        if fnmatch.fnmatchcase(rel_from_root, clean_src):
            return True
        # Also handle an entry sitting inside a glob-matched parent dir, or a depth-1 parent of a glob source.
        parts = rel_from_root.split("/")
        acc = ""
        for part in parts:
            acc = f"{acc}/{part}" if acc else part
            if fnmatch.fnmatchcase(acc, clean_src):
                return True
        # Depth-1 watched directory holding a glob source (e.g., clean_src starts with rel_from_root + '/').
        if clean_src.startswith(rel_from_root + "/"):
            return True
        return False

    src_canon = Path(os.path.realpath(str(root_real / clean_src)))
    # Entry is the source itself OR inside the source directory.
    if target_path == src_canon or target_path.is_relative_to(src_canon):
        return True
    # Entry is a directory containing a declared source (e.g. `engine` contains `engine/engine.sqlite3`).
    if src_canon.is_relative_to(target_path):
        return True
    # SQLite sidecars (-wal, -shm, -journal) of a declared SQLite source (e.g., usage.sqlite-wal).
    if asset.kind == "sqlite" or clean_src.endswith((".sqlite", ".sqlite3", ".db")):
        for suffix in SQLITE_SIDECARS:
            if rel_from_root == clean_src + suffix:
                return True
    return False


def _matches_root_patterns(rel_in_root: str, basename: str, patterns: tuple[str, ...]) -> bool:
    for pat in patterns:
        clean = pat.rstrip("/")
        if "/" in clean:
            if fnmatch.fnmatchcase(rel_in_root, clean):
                return True
        else:
            if fnmatch.fnmatchcase(rel_in_root, clean) or fnmatch.fnmatchcase(basename, clean):
                return True
    return False


def classify_watched_entry(
    cat: Catalog,
    canonical_path: str,
    active_decisions: ActiveDecisions,
) -> str:
    """Classify an entry under a watched root: backed | allowlisted | ignored | known_unbacked | known_ephemeral | unaccounted.

    Note: active `delete` decisions intentionally stay `unaccounted` (annotated with
    `pending_decision_id` by `scan_unaccounted`) until reconciled to `consumed/`.
    """
    target_path = Path(canonical_path)
    basename = target_path.name

    # 1. Active `ignore` decision (exact match or ignored ancestor directory).
    for ign in active_decisions.ignore_paths:
        ign_path = Path(ign)
        if target_path == ign_path or target_path.is_relative_to(ign_path):
            return "ignored"

    # 2. Declared static config sources across all catalog assets (excluding dynamic allowlist additions).
    for asset in cat.groups.values():
        if asset.resolved_root is None or asset.kind == "git":
            continue
        root_real = Path(os.path.realpath(str(asset.resolved_root)))
        if not target_path.is_relative_to(root_real) or target_path == root_real:
            continue
        rel_from_root = target_path.relative_to(root_real).as_posix()
        # Check if explicitly excluded from this asset before crediting it as backed.
        excluded = any(
            fnmatch.fnmatchcase(rel_from_root, pat.rstrip("/"))
            or fnmatch.fnmatchcase(rel_from_root, pat.rstrip("/") + "/*")
            for pat in asset.exclude
        )
        if excluded:
            continue
        for src in asset.sources:
            if _source_covers_path(rel_from_root, src, asset, root_real, target_path):
                return "backed"

    # 3. Active `allowlist` decision (either from active_decisions or merged into cat.groups).
    for al in active_decisions.allowlist_paths:
        al_path = Path(al)
        if target_path == al_path or target_path.is_relative_to(al_path) or al_path.is_relative_to(target_path):
            return "allowlisted"
    for asset in cat.groups.values():
        if asset.resolved_root is None or not asset.allowlist_sources:
            continue
        root_real = Path(os.path.realpath(str(asset.resolved_root)))
        if not target_path.is_relative_to(root_real) or target_path == root_real:
            continue
        rel_from_root = target_path.relative_to(root_real).as_posix()
        for src in asset.allowlist_sources:
            if _source_covers_path(rel_from_root, src, asset, root_real, target_path):
                return "allowlisted"

    # 4. Identify matching watched root for known_unbacked / known_ephemeral lookups.
    home_real = Path(os.path.realpath(str(cat.home)))
    matched_wr: str | None = None
    rel_in_wr: str = basename
    for wr in cat.watched_roots:
        wr_real = Path(os.path.realpath(str(home_real / wr)))
        if target_path != wr_real and target_path.is_relative_to(wr_real):
            matched_wr = wr
            rel_in_wr = target_path.relative_to(wr_real).as_posix()
            break

    if matched_wr is not None:
        unbacked_pats = cat.known_unbacked.get(matched_wr, ())
        if unbacked_pats and _matches_root_patterns(rel_in_wr, basename, unbacked_pats):
            return "known_unbacked"

        ephemeral_pats = cat.known_ephemeral.get(matched_wr, ())
        if ephemeral_pats and _matches_root_patterns(rel_in_wr, basename, ephemeral_pats):
            return "known_ephemeral"

    # 5. Universal ephemeral excludes (*.lock, *.pid, *.tmp, *.part).
    if any(fnmatch.fnmatchcase(basename, pat) for pat in cat.universal_excludes):
        return "known_ephemeral"

    return "unaccounted"
