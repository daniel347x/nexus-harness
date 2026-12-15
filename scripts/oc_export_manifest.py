#!/usr/bin/env python3
"""nexus-data's export manifests: what a unit folder holds, said once and validated.

Every exported unit keeps `<unit_folder>/manifest.json` (`nexus-export-unit/1`), and the repository keeps one
root `manifest.json` (`nexus-export-index/1`) naming every unit, where its manifest is and the artifacts. Live
export, the Desk and L3 read those files instead of decoding dates, `quick/` and `--AP--` out of paths; the
human-browsable folders and Markdown files never change.

Pure functions plus the two small loaders; no Workflowy and no Git subprocess here (`Repo.write` in
oc_export_git.py performs the atomic same-folder write).
"""
from __future__ import annotations

import json
from pathlib import Path
import re

import anchor_ids


UNIT_SCHEMA = "nexus-export-unit/1"
INDEX_SCHEMA = "nexus-export-index/1"
UNIT_KINDS = frozenset({"program", "dock"})
PROGRAM_PROFILES = frozenset({"full", "quick"})
LAYOUT_MODES = frozenset({"book", "chapters"})
EXPORT_STATES = frozenset({"live", "frozen"})
HEX8 = re.compile(r"[0-9a-f]{8}")


class ManifestMissingError(RuntimeError):
    """A required nexus-export manifest is absent."""


def is_manifest_path(path: str) -> bool:
    return path == "manifest.json" or path.endswith("/manifest.json")


def _text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _unit_identity(kind: str, unit_id, unit_core: str) -> None:
    """Canonical AP-ID rule: an ID spelling is exact, and only a UUID-only dock may omit it."""
    if unit_id is None:
        if kind != "dock" or not HEX8.fullmatch(unit_core):
            raise ValueError("unit_id may be null only for a dock whose unit_core is 8 lower-case hex")
        return
    if not isinstance(unit_id, str) or unit_id != anchor_ids.canonical_ap(unit_id):
        raise ValueError("unit_id must be a canonical [ap:CORE] Anchor Point ID")
    if unit_core != unit_id[4:-1]:
        raise ValueError("unit_core must be the core of unit_id")


def validate_unit_manifest(obj: dict) -> dict:
    """The closed nexus-export-unit/1 invariants; raise ValueError on the first violation."""
    if not isinstance(obj, dict):
        raise ValueError("a unit manifest must be a JSON object")
    if obj.get("schema") != UNIT_SCHEMA:
        raise ValueError(f'unit manifest schema must be "{UNIT_SCHEMA}"')
    kind = obj.get("unit_kind")
    if kind not in UNIT_KINDS:
        raise ValueError(f"unit_kind must be one of {sorted(UNIT_KINDS)}")
    profile = obj.get("program_profile")
    if kind == "program":
        if profile not in PROGRAM_PROFILES:
            raise ValueError(f"program_profile must be one of {sorted(PROGRAM_PROFILES)} for a program")
    elif profile is not None:
        raise ValueError("program_profile must be null for a dock")
    if obj.get("layout_mode") not in LAYOUT_MODES:
        raise ValueError(f"layout_mode must be one of {sorted(LAYOUT_MODES)}")
    _text(obj.get("folder"), "folder")
    core = _text(obj.get("unit_core"), "unit_core")
    _text(obj.get("node_uuid"), "node_uuid")
    _unit_identity(kind, obj.get("unit_id"), core)
    records = obj.get("records")
    if not isinstance(records, list):
        raise ValueError("records must be a list")
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("every record must be an object")
        _text(record.get("path"), "records[].path")
        _text(record.get("node_uuid"), "records[].node_uuid")
        if record.get("export_state") not in EXPORT_STATES:
            raise ValueError(f"export_state must be one of {sorted(EXPORT_STATES)}")
        if record.get("ap_id") is not None and record["ap_id"] != anchor_ids.canonical_ap(record["ap_id"]):
            raise ValueError("records[].ap_id must be a canonical [ap:CORE] Anchor Point ID")
    docks = obj.get("docks")
    if not isinstance(docks, list):
        raise ValueError("docks must be a list")
    for dock in docks:
        if not isinstance(dock, dict):
            raise ValueError("every dock must be an object")
        _text(dock.get("path"), "docks[].path")
        _text(dock.get("node_uuid"), "docks[].node_uuid")
        _text(dock.get("title"), "docks[].title")
        if dock.get("ap_id") is not None and dock["ap_id"] != anchor_ids.canonical_ap(dock["ap_id"]):
            raise ValueError("docks[].ap_id must be a canonical [ap:CORE] Anchor Point ID")
    artifacts = obj.get("artifacts")
    if not isinstance(artifacts, list):
        raise ValueError("artifacts must be a list")
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            raise ValueError("every artifact must be an object")
        _text(artifact.get("ident"), "artifacts[].ident")
        _text(artifact.get("rel_dir"), "artifacts[].rel_dir")
        _text(artifact.get("repo_dir"), "artifacts[].repo_dir")
        files = artifact.get("files")
        if not isinstance(files, list) or not all(isinstance(name, str) and name for name in files):
            raise ValueError("artifacts[].files must be a list of file names")
        if not isinstance(artifact.get("has_lead"), bool):
            raise ValueError("artifacts[].has_lead must be a boolean")
    return obj


def validate_index_manifest(obj: dict) -> dict:
    """The closed nexus-export-index/1 invariants; raise ValueError on the first violation."""
    if not isinstance(obj, dict):
        raise ValueError("the root manifest must be a JSON object")
    if obj.get("schema") != INDEX_SCHEMA:
        raise ValueError(f'root manifest schema must be "{INDEX_SCHEMA}"')
    units, artifacts = obj.get("units"), obj.get("artifacts")
    if not isinstance(units, dict):
        raise ValueError("units must be an object")
    if not isinstance(artifacts, dict):
        raise ValueError("artifacts must be an object")
    for core, entry in units.items():
        if not isinstance(entry, dict):
            raise ValueError("every unit entry must be an object")
        kind = entry.get("unit_kind")
        if kind not in UNIT_KINDS:
            raise ValueError(f"units[{core}].unit_kind must be one of {sorted(UNIT_KINDS)}")
        profile = entry.get("program_profile")
        if kind == "program":
            if profile not in PROGRAM_PROFILES:
                raise ValueError(f"units[{core}].program_profile must be one of {sorted(PROGRAM_PROFILES)}")
        elif profile is not None:
            raise ValueError(f"units[{core}].program_profile must be null for a dock")
        if entry.get("layout_mode") not in LAYOUT_MODES:
            raise ValueError(f"units[{core}].layout_mode must be one of {sorted(LAYOUT_MODES)}")
        unit_core = _text(entry.get("unit_core"), f"units[{core}].unit_core")
        _unit_identity(kind, entry.get("unit_id"), unit_core)
        _text(entry.get("folder"), f"units[{core}].folder")
        _text(entry.get("manifest_path"), f"units[{core}].manifest_path")
    for ident, entry in artifacts.items():
        if not isinstance(entry, dict):
            raise ValueError("every artifact entry must be an object")
        _text(entry.get("ident"), f"artifacts[{ident}].ident")
        _text(entry.get("repo_dir"), f"artifacts[{ident}].repo_dir")
        unit_core = entry.get("unit_core")
        if unit_core is not None:
            _text(unit_core, f"artifacts[{ident}].unit_core")
    return obj


def dump_manifest(obj: dict) -> bytes:
    """Validated, deterministic JSON: records/docks by path, artifacts by ident, files sorted, trailing newline."""
    if not isinstance(obj, dict):
        raise ValueError("a manifest must be a JSON object")
    schema = obj.get("schema")
    normalized = dict(obj)
    if schema == UNIT_SCHEMA:
        validate_unit_manifest(obj)
        normalized["records"] = [dict(row) for row in sorted(obj.get("records") or [], key=lambda r: r["path"])]
        normalized["docks"] = [dict(row) for row in sorted(obj.get("docks") or [], key=lambda d: d["path"])]
        normalized["artifacts"] = [
            {**artifact, "files": sorted(artifact.get("files") or [])}
            for artifact in sorted(obj.get("artifacts") or [], key=lambda a: a["ident"])
        ]
    elif schema == INDEX_SCHEMA:
        validate_index_manifest(obj)
    else:
        raise ValueError(f"unknown manifest schema: {schema!r}")
    return (json.dumps(normalized, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _read_manifest(repo_or_path, rel: str) -> str | None:
    """One manifest's text: the working tree when it has it, else the Repo's pinned HEAD blob."""
    root = Path(getattr(repo_or_path, "path", repo_or_path))
    target = root / rel
    if target.is_file():
        return target.read_text(encoding="utf-8")
    show = getattr(repo_or_path, "show", None)
    return show(rel) if callable(show) else None


def _parse_manifest(text: str, name: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError as error:
        raise ValueError(f"{name} is not valid JSON: {error}") from None
    return data


# @beacon[
#   id=oc-export-manifest@load_index_manifest,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=Read and validate the root nexus-export-index/1 manifest.json from the working tree (else the pinned HEAD blob); a missing manifest raises ManifestMissingError by name. Every unit, card and artifact lookup starts here.,
# ]
def load_index_manifest(repo_or_path) -> dict:
    text = _read_manifest(repo_or_path, "manifest.json")
    if text is None:
        raise ManifestMissingError("Root manifest.json is missing.")
    return validate_index_manifest(_parse_manifest(text, "manifest.json"))


# @beacon[
#   id=oc-export-manifest@load_unit_manifest,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=Read and validate one unit's <folder>/manifest.json from the working tree (else the pinned HEAD blob); records hold path, node_uuid, ap_id, export_state, created_at and archived_to; a missing manifest raises ManifestMissingError by name.,
# ]
def load_unit_manifest(repo_or_path, folder: str) -> dict:
    rel = f"{str(folder).rstrip('/')}/manifest.json"
    text = _read_manifest(repo_or_path, rel)
    if text is None:
        raise ManifestMissingError(f"{rel} is missing.")
    return validate_unit_manifest(_parse_manifest(text, rel))


def empty_index_manifest(updated_at: str) -> dict:
    return {"schema": INDEX_SCHEMA, "updated_at": updated_at, "units": {}, "artifacts": {}}


def upsert_index_entry(index: dict, unit_manifest: dict, *, updated_at: str | None = None) -> dict:
    """The unit's index entry, refreshed; `updated_at` moves only when the entry really changed."""
    validate_unit_manifest(unit_manifest)
    entry = {key: unit_manifest.get(key) for key in (
        "unit_id", "unit_core", "node_uuid", "unit_kind", "program_profile", "layout_mode",
        "folder", "card_path", "title", "created_day_ny")}
    entry["manifest_path"] = f"{unit_manifest['folder']}/manifest.json"
    units = index.setdefault("units", {})
    core = unit_manifest["unit_core"]
    previous = units.get(core)
    units[core] = entry
    if previous != entry or not index.get("updated_at"):
        index["updated_at"] = updated_at or unit_manifest.get("updated_at") or index.get("updated_at") or ""
    return index


def upsert_artifact_entry(index: dict, ident: str, repo_dir: str, unit_core: str | None = None, *,
                          updated_at: str | None = None) -> dict:
    """The artifact's index entry, refreshed; `updated_at` moves only when the entry changed."""
    entry = {"ident": ident, "unit_core": unit_core, "repo_dir": repo_dir}
    artifacts = index.setdefault("artifacts", {})
    previous = artifacts.get(ident)
    artifacts[ident] = entry
    if previous != entry and updated_at is not None:
        index["updated_at"] = updated_at
    return index


def remove_unit_entry(index: dict, unit_core: str) -> dict:
    (index.get("units") or {}).pop(unit_core, None)
    return index


def unit_ident_for_path(index: dict, path: str) -> str | None:
    """The deepest unit folder containing `path` (`folder + '/'`, never a lookalike prefix), else None."""
    best = None
    for unit in (index.get("units") or {}).values():
        folder = str(unit.get("folder") or "")
        if folder and (path == folder or path.startswith(folder + "/")):
            if best is None or len(folder) > len(str(best.get("folder") or "")):
                best = unit
    return best.get("unit_core") if best is not None else None


def atomic_write_manifest(repo, rel: str, obj: dict) -> bool:
    """Validate and write one manifest through Repo.write (same-folder temp + os.replace); True when bytes changed."""
    return bool(repo.write(rel, dump_manifest(obj)))
