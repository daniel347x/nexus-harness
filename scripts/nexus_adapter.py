"""The ONE strict NEXUS adapter: coherence manifests, daemon nodes snapshots and verified archive exports.

Pure stdlib and deliberately outside the Engine Room's control plane (never `engine.*`, `Room`, `Mail` or
`oc_meta`), so `oc.sh backup` and `restore --in-place` keep working with `oc-engine.service` stopped and
`engine.sqlite3` absent or unreadable.

Zero fallback: a live daemon snapshot must carry `snapshot_schema_version == 1` (a real `int`), a coherence
manifest `schema_version == 1`, and a manifest-vs-snapshot `epoch_number` that agrees. The only reader that
accepts a historical pre-W7 unversioned `--inventory-out` artifact is `parse_inventory_snapshot`.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path, PureWindowsPath
import re
from typing import Any, NoReturn, Sequence


COHERENCE_MANIFEST_SCHEMA_VERSION = 1
SNAPSHOT_SCHEMA_VERSION = 1
ACCOUNT_DIR_RE = re.compile(r"^[0-9a-f]{32}$")

NEXUS_ERROR_CODES = frozenset({
    "missing",
    "unreadable",
    "malformed",
    "unsupported_manifest_schema",
    "unsupported_snapshot_schema",
    "invalid_snapshot_envelope",
    "duplicate_node_ids",
    "epoch_mismatch",
    "manifest_advanced",
    "invalid_archive_export",
})


class NexusAdapterError(ValueError):
    """One coded boundary error; `code` is always one of `NEXUS_ERROR_CODES` and never a new refusal."""

    def __init__(self, code: str, message: str):
        if code not in NEXUS_ERROR_CODES:
            raise ValueError(f"unregistered nexus_adapter error code: {code!r}")
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class CoherenceManifest:
    schema_version: int
    manifest_path: Path
    snapshot_path: Path
    epoch_number: int | None
    epoch_id: str | None
    updated_at: str | None
    account_id: str


@dataclass(frozen=True)
class NexusSnapshot:
    snapshot_schema_version: int | None
    nodes: list[dict[str, Any]]
    node_count: int
    epoch_number: int | None
    epoch_id: str | None
    snapshot_timestamp: Any
    publication_kind: str | None
    inventory_complete: bool | None
    source_path: Path | None = None
    file_bytes: int | None = None


@dataclass(frozen=True)
class NexusArchiveExport:
    archive: dict[str, Any]
    nodes: list[dict[str, Any]]
    node_count: int
    source_path: Path | None = None


def windows_to_wsl(value: str | Path) -> Path:
    """Translate a Windows drive path (`C:\\...` -> `/mnt/c/...`); pass a POSIX path through normalized."""
    text = str(value)
    windows = PureWindowsPath(text)
    if re.fullmatch(r"[a-zA-Z]:", windows.drive):
        path = Path("/mnt", windows.drive[0].lower(), *windows.parts[1:])
    else:
        path = Path(text)
    return Path(os.path.normpath(str(path)))


# @beacon[
#   id=nexus-adapter@runtime_path,
#   slice_labels=opc-archive,opc-workflowy-size,
#   kind=ast,
#   comment=Resolves the NEXUS daemon runtime folder strictly from workflowy_endpoint.state_dir (config/workflowy_pointers.toml [nexus] state_dir), failing closed when undeclared; zero oc_view or token-file reads.,
# ]
def runtime_path(
    *,
    pointers_path: Path | str | None = None,
    candidates: Sequence[Path | str] | None = None,
) -> Path | None:
    """The daemon runtime folder from workflowy_endpoint.state_dir (declared [nexus] state_dir); never reads tokens."""
    if candidates is None:
        import workflowy_endpoint
        return workflowy_endpoint.state_dir(pointers_path)
    for candidate in candidates:
        try:
            if Path(candidate).exists():
                return Path(candidate).parent
        except OSError:
            continue
    return None


def snapshot_identity(path: Path | str) -> tuple[Path, int, int, int, int, int]:
    """One cheap stat() witness of the snapshot file; the same tuple `Meta._snapshot_cache` compares."""
    p = Path(path)
    info = p.stat()
    return (p.absolute(), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _parse_manifest_file(manifest_path: Path, account_id: str) -> CoherenceManifest:
    """Decode one `schema_version == 1` coherence manifest; strictly, with no unversioned fallback."""
    try:
        raw = manifest_path.read_bytes()
    except FileNotFoundError as error:
        raise NexusAdapterError("missing", f"no coherence manifest at {manifest_path}") from error
    except OSError as error:
        raise NexusAdapterError("unreadable", f"cannot read {manifest_path}: {error}") from error
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError as error:
        raise NexusAdapterError("malformed", f"{manifest_path}: not UTF-8: {error}") from error
    try:
        data = json.loads(text)
    except ValueError as error:
        raise NexusAdapterError("malformed", f"{manifest_path}: not JSON: {error}") from error
    if not isinstance(data, dict):
        raise NexusAdapterError("malformed", f"{manifest_path}: a manifest must be a JSON object")
    version = data.get("schema_version")
    if not (type(version) is int and version == COHERENCE_MANIFEST_SCHEMA_VERSION):
        raise NexusAdapterError(
            "unsupported_manifest_schema",
            f"{manifest_path}: unsupported schema_version {version!r} (only {COHERENCE_MANIFEST_SCHEMA_VERSION} is understood)",
        )
    base_snapshot_path = data.get("base_snapshot_path")
    if not isinstance(base_snapshot_path, str) or not base_snapshot_path.strip():
        raise NexusAdapterError("malformed", f"{manifest_path}: base_snapshot_path must be a non-empty string")
    epoch_number = data.get("epoch_number")
    if epoch_number is not None and type(epoch_number) is not int:
        raise NexusAdapterError("malformed", f"{manifest_path}: epoch_number must be an integer or null")
    epoch_id = data.get("epoch_id") if isinstance(data.get("epoch_id"), str) else None
    updated_at = data.get("updated_at") if isinstance(data.get("updated_at"), str) else None
    return CoherenceManifest(
        schema_version=COHERENCE_MANIFEST_SCHEMA_VERSION,
        manifest_path=manifest_path,
        snapshot_path=windows_to_wsl(base_snapshot_path),
        epoch_number=epoch_number,
        epoch_id=epoch_id,
        updated_at=updated_at,
        account_id=account_id,
    )


def find_coherence_manifest(runtime_dir: Path | str, *, require_single_account: bool = False) -> CoherenceManifest:
    """Find the daemon's coherence manifest under `<runtime>/cartographer_jobs/.coherence/<account>/`.

    `require_single_account` demands exactly one account directory named 32 lowercase hex; otherwise the newest
    valid manifest (by `updated_at`, then path) wins. Errors keep their precedence: an unsupported manifest
    schema outranks a malformed manifest, which outranks an unreadable one; an absent `manifest.json` is skipped.
    """
    coherence_dir = Path(runtime_dir) / "cartographer_jobs" / ".coherence"
    try:
        with os.scandir(coherence_dir) as entries:
            account_dirs = [entry for entry in entries if entry.is_dir(follow_symlinks=False)]
    except FileNotFoundError as error:
        raise NexusAdapterError("missing", f"no coherence directory at {coherence_dir}") from error
    except OSError as error:
        raise NexusAdapterError("unreadable", f"cannot read {coherence_dir}: {error}") from error
    if require_single_account:
        if len(account_dirs) != 1 or not ACCOUNT_DIR_RE.fullmatch(account_dirs[0].name):
            raise NexusAdapterError("malformed", "expected exactly one 32-lowercase-hex coherence account directory")
        return _parse_manifest_file(Path(account_dirs[0].path) / "manifest.json", account_dirs[0].name)
    precedence = {"unsupported_manifest_schema": 0, "malformed": 1, "unreadable": 2}
    valid: list[CoherenceManifest] = []
    best_error: tuple[int, NexusAdapterError] | None = None
    for entry in account_dirs:
        if not ACCOUNT_DIR_RE.fullmatch(entry.name):
            continue
        try:
            manifest = _parse_manifest_file(Path(entry.path) / "manifest.json", entry.name)
        except NexusAdapterError as error:
            if error.code == "missing":
                continue
            rank = precedence[error.code]
            if best_error is None or rank < best_error[0]:
                best_error = (rank, error)
            continue
        valid.append(manifest)
    if valid:
        return max(valid, key=lambda item: (item.updated_at or "", str(item.manifest_path)))
    if best_error is not None:
        raise best_error[1]
    raise NexusAdapterError("missing", "no coherence manifest found")


# @beacon[
#   id=nexus-adapter@parse_snapshot_v1,
#   slice_labels=opc-backup,opc-archive,opc-workflowy-size,
#   kind=ast,
#   comment=The sole decoder of a live NEXUS daemon nodes snapshot: O(1) envelope check only (dict, strictly int snapshot_schema_version == 1, nodes_export.nodes a list), never walking the caller's node list, returning the nodes by reference for the reader's own single validation pass.,
# ]
def parse_snapshot_v1(
    parsed: Any,
    *,
    source_path: Path | None = None,
    file_bytes: int | None = None,
) -> NexusSnapshot:
    """Decode the ONE authoritative NEXUS v1 snapshot envelope, O(1): zero fallback, zero node-list walk."""
    if not isinstance(parsed, dict):
        raise NexusAdapterError("invalid_snapshot_envelope", f"a NEXUS snapshot must be a JSON object, not {type(parsed).__name__}")
    version = parsed.get("snapshot_schema_version")
    if not (type(version) is int and version == SNAPSHOT_SCHEMA_VERSION):
        raise NexusAdapterError(
            "unsupported_snapshot_schema",
            f"unsupported snapshot_schema_version {version!r} (only {SNAPSHOT_SCHEMA_VERSION} is understood)",
        )
    export = parsed.get("nodes_export")
    if not isinstance(export, dict):
        raise NexusAdapterError("invalid_snapshot_envelope", "a NEXUS v1 snapshot must carry a nodes_export object")
    nodes = export.get("nodes")
    if not isinstance(nodes, list):
        raise NexusAdapterError("invalid_snapshot_envelope", "a NEXUS v1 snapshot must carry nodes_export.nodes as a list")
    return NexusSnapshot(
        snapshot_schema_version=SNAPSHOT_SCHEMA_VERSION,
        nodes=nodes,
        node_count=len(nodes),
        epoch_number=parsed.get("epoch_number"),
        epoch_id=parsed.get("epoch_id"),
        snapshot_timestamp=parsed.get("snapshot_timestamp"),
        publication_kind=parsed.get("publication_kind"),
        inventory_complete=parsed.get("inventory_complete"),
        source_path=source_path,
        file_bytes=file_bytes,
    )


def read_snapshot_v1(
    path: Path | str,
    *,
    raw_bytes_out: list[bytes] | None = None,
    cache: dict | None = None,
) -> NexusSnapshot:
    """Read one v1 daemon snapshot with the file-identity cache and release-before-parse RSS contract.

    A cache hit costs one stat() and no read or JSON decode. On a miss the old entry is released BEFORE opening
    the file, so only one copy is ever resident. A file that changes during the read stays usable for this call
    but is not cached. `raw_bytes_out` receives the exact bytes read (one read, no second pass).
    """
    p = Path(path)
    identity = None
    if cache is not None and raw_bytes_out is None:
        try:
            identity = snapshot_identity(p)
        except FileNotFoundError as error:
            raise NexusAdapterError("missing", f"no snapshot at {p}") from error
        except OSError as error:
            raise NexusAdapterError("unreadable", f"cannot stat {p}: {error}") from error
        if cache.get("identity") == identity and isinstance(cache.get("snapshot"), NexusSnapshot):
            return cache["snapshot"]
        cache.clear()
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError as error:
        raise NexusAdapterError("missing", f"no snapshot at {p}") from error
    except OSError as error:
        raise NexusAdapterError("unreadable", f"cannot open {p}: {error}") from error
    with os.fdopen(fd, "rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        data = handle.read()
    if len(data) != size:
        raise NexusAdapterError("unreadable", f"short read: {len(data)} of {size} bytes")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError as error:
        raise NexusAdapterError("malformed", f"{p}: not UTF-8: {error}") from error
    try:
        parsed = json.loads(text)
    except ValueError as error:
        raise NexusAdapterError("malformed", f"{p}: not JSON: {error}") from error
    snapshot = parse_snapshot_v1(parsed, source_path=p, file_bytes=len(data))
    if raw_bytes_out is not None:
        raw_bytes_out.append(data)
    if cache is not None and raw_bytes_out is None:
        try:
            if snapshot_identity(p) == identity:
                cache["identity"] = identity
                cache["snapshot"] = snapshot
        except OSError:
            pass
    return snapshot


def _raise_missing_or_advanced(manifest: CoherenceManifest, error: Exception) -> NoReturn:
    """A vanished snapshot: `manifest_advanced` when the manifest now names another file, else `missing`."""
    try:
        again = _parse_manifest_file(manifest.manifest_path, manifest.account_id)
    except NexusAdapterError as reread_error:
        raise NexusAdapterError(
            "missing",
            f"snapshot {manifest.snapshot_path} is missing and its manifest could not be re-read: {reread_error}",
        ) from error
    if again.snapshot_path != manifest.snapshot_path:
        raise NexusAdapterError(
            "manifest_advanced",
            f"the coherence manifest advanced from {manifest.snapshot_path} to {again.snapshot_path} during the read",
        ) from error
    raise NexusAdapterError("missing", f"snapshot {manifest.snapshot_path} is missing: {error}") from error


# @beacon[
#   id=nexus-adapter@read_manifest_snapshot,
#   slice_labels=opc-backup,opc-archive,opc-workflowy-size,opc-record-kinds,
#   kind=ast,
#   comment=Reads the coherence manifest and its named v1 snapshot as one epoch-witnessed pair: a cache hit costs one manifest read plus one stat and no snapshot decode, a miss releases the cached list before parsing, a vanished snapshot re-reads the manifest once to answer manifest_advanced versus missing, and a manifest-vs-snapshot epoch_number mismatch is always epoch_mismatch.,
# ]
def read_manifest_snapshot(
    runtime_dir: Path | str,
    *,
    require_single_account: bool = False,
    raw_bytes_out: list[bytes] | None = None,
    cache: dict | None = None,
) -> tuple[CoherenceManifest, NexusSnapshot]:
    """Read the manifest-named snapshot; cache on file identity AND the manifest's epoch_number."""
    manifest = find_coherence_manifest(runtime_dir, require_single_account=require_single_account)
    identity = None
    if cache is not None and raw_bytes_out is None:
        try:
            identity = snapshot_identity(manifest.snapshot_path)
        except FileNotFoundError as error:
            _raise_missing_or_advanced(manifest, error)
        except OSError as error:
            raise NexusAdapterError("unreadable", f"cannot stat {manifest.snapshot_path}: {error}") from error
        if (
            cache.get("identity") == identity
            and cache.get("epoch_number") == manifest.epoch_number
            and isinstance(cache.get("snapshot"), NexusSnapshot)
        ):
            return manifest, cache["snapshot"]
        cache.clear()
    try:
        snapshot = read_snapshot_v1(manifest.snapshot_path, raw_bytes_out=raw_bytes_out, cache=None)
    except NexusAdapterError as error:
        if error.code == "missing":
            _raise_missing_or_advanced(manifest, error)
        raise
    if manifest.epoch_number is not None and snapshot.epoch_number != manifest.epoch_number:
        raise NexusAdapterError(
            "epoch_mismatch",
            f"manifest epoch {manifest.epoch_number} != snapshot epoch {snapshot.epoch_number}",
        )
    if cache is not None and raw_bytes_out is None:
        try:
            if snapshot_identity(manifest.snapshot_path) == identity:
                cache["identity"] = identity
                cache["epoch_number"] = manifest.epoch_number
                cache["snapshot"] = snapshot
        except OSError:
            pass
    return manifest, snapshot


def parse_inventory_snapshot(parsed: Any, *, source_path: Path | None = None) -> NexusSnapshot:
    """Decode a historical `--inventory-out` artifact; the ONLY place an unversioned snapshot is accepted."""
    if not isinstance(parsed, dict):
        raise NexusAdapterError("invalid_snapshot_envelope", f"an inventory snapshot must be a JSON object, not {type(parsed).__name__}")
    version: int | None = None
    if "snapshot_schema_version" in parsed:
        declared = parsed["snapshot_schema_version"]
        if not (type(declared) is int and declared == SNAPSHOT_SCHEMA_VERSION):
            raise NexusAdapterError(
                "unsupported_snapshot_schema",
                f"unsupported snapshot_schema_version {declared!r} (only {SNAPSHOT_SCHEMA_VERSION} is understood)",
            )
        version = SNAPSHOT_SCHEMA_VERSION
    export = parsed.get("nodes_export")
    if not isinstance(export, dict):
        raise NexusAdapterError("invalid_snapshot_envelope", "an inventory snapshot must carry a nodes_export object")
    nodes = export.get("nodes")
    if not isinstance(nodes, list):
        raise NexusAdapterError("invalid_snapshot_envelope", "an inventory snapshot must carry nodes_export.nodes as a list")
    seen: set[str] = set()
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get("id"), str):
            raise NexusAdapterError("invalid_snapshot_envelope", "every inventory node must be an object with a string id")
        if node["id"] in seen:
            raise NexusAdapterError("duplicate_node_ids", f"duplicate node id {node['id']!r}")
        seen.add(node["id"])
    return NexusSnapshot(
        snapshot_schema_version=version,
        nodes=nodes,
        node_count=len(nodes),
        epoch_number=parsed.get("epoch_number"),
        epoch_id=parsed.get("epoch_id"),
        snapshot_timestamp=parsed.get("snapshot_timestamp"),
        publication_kind=parsed.get("publication_kind"),
        inventory_complete=parsed.get("inventory_complete"),
        source_path=source_path,
        file_bytes=None,
    )


# @beacon[
#   id=nexus-adapter@parse_archive_export,
#   slice_labels=opc-archive,opc-record-kinds,
#   kind=ast,
#   comment=The sole decoder of a verified NEXUS node.export file: requires an archive object and a nodes list whose every row is an object with a unique string id, raising invalid_archive_export for any violation (never duplicate_node_ids, which stays the inventory reader's code).,
# ]
def parse_archive_export(parsed: Any, *, source_path: Path | None = None) -> NexusArchiveExport:
    """Decode a verified `node.export` document (`{"archive": {...}, "nodes": [...]}`), strictly."""
    if not isinstance(parsed, dict):
        raise NexusAdapterError("invalid_archive_export", f"an archive export must be a JSON object, not {type(parsed).__name__}")
    archive = parsed.get("archive")
    if not isinstance(archive, dict):
        raise NexusAdapterError("invalid_archive_export", "an archive export must carry an archive object")
    nodes = parsed.get("nodes")
    if not isinstance(nodes, list):
        raise NexusAdapterError("invalid_archive_export", "an archive export must carry a nodes list")
    seen: set[str] = set()
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get("id"), str):
            raise NexusAdapterError("invalid_archive_export", "every archive node must be an object with a string id")
        if node["id"] in seen:
            raise NexusAdapterError("invalid_archive_export", f"duplicate archive node id {node['id']!r}")
        seen.add(node["id"])
    return NexusArchiveExport(archive=archive, nodes=nodes, node_count=len(nodes), source_path=source_path)


def read_archive_export(path: Path | str) -> NexusArchiveExport:
    """Read and strictly decode one verified `node.export` file (optional UTF-8 BOM accepted)."""
    p = Path(path)
    try:
        raw = p.read_bytes()
    except FileNotFoundError as error:
        raise NexusAdapterError("missing", f"no archive export at {p}") from error
    except OSError as error:
        raise NexusAdapterError("unreadable", f"cannot read {p}: {error}") from error
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError as error:
        raise NexusAdapterError("malformed", f"{p}: not UTF-8: {error}") from error
    try:
        parsed = json.loads(text)
    except ValueError as error:
        raise NexusAdapterError("malformed", f"{p}: not JSON: {error}") from error
    return parse_archive_export(parsed, source_path=p)
