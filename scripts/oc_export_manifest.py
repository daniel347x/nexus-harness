#!/usr/bin/env python3
"""nexus-data's export manifests: what a unit folder holds, said once and validated.

Every exported unit keeps `<unit_folder>/manifest.json` (`nexus-export-unit/1`), and the repository keeps one
root `manifest.json` (`nexus-export-index/1`) naming every unit, where its manifest is and the artifacts. Live
export, the Desk and L3 read those files instead of decoding dates, `quick/` and `--AP--` out of paths; the
human-browsable folders and Markdown files never change. The one-time backfill (`oc.sh export manifest-backfill`)
is the only code that still reads the old layout to build the manifests the first time.

Pure functions plus the two small loaders; no Workflowy and no Git subprocess here (`Repo.write` in
oc_export_git.py performs the atomic same-folder write).
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re

import anchor_ids
import oc_export_layout as L
import record_kinds


UNIT_SCHEMA = "nexus-export-unit/1"
INDEX_SCHEMA = "nexus-export-index/1"
UNIT_KINDS = frozenset({"program", "dock"})
PROGRAM_PROFILES = frozenset({"full", "quick"})
LAYOUT_MODES = frozenset({"book", "chapters"})
EXPORT_STATES = frozenset({"live", "frozen"})
HEX8 = re.compile(r"[0-9a-f]{8}")
PROGRAM_LEAF = re.compile(r"^\d{2}--([A-Za-z0-9]{3,})--")
DOCK_LEAF = re.compile(r"^([A-Za-z0-9]{3,})--")
REPORT_FOLDER = re.compile(r"^reports/\d{4}/\d{2}/([A-Za-z0-9]{3,})/")


class ManifestMissingError(RuntimeError):
    """A required nexus-export manifest is absent: the one-time backfill has not run."""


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
        if not record_kinds.is_known_record_kind(record.get("record_kind")):
            raise ValueError(f"unknown record kind: {record.get('record_kind')!r}")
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
#   comment=Read and validate the root nexus-export-index/1 manifest.json from the working tree (else the pinned HEAD blob); a missing manifest raises ManifestMissingError naming `oc.sh export manifest-backfill`. Every unit, card and artifact lookup starts here.,
# ]
def load_index_manifest(repo_or_path) -> dict:
    text = _read_manifest(repo_or_path, "manifest.json")
    if text is None:
        raise ManifestMissingError("Root manifest.json is missing; run `oc.sh export manifest-backfill` first.")
    return validate_index_manifest(_parse_manifest(text, "manifest.json"))


# @beacon[
#   id=oc-export-manifest@load_unit_manifest,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=Read and validate one unit's <folder>/manifest.json from the working tree (else the pinned HEAD blob); a missing manifest raises ManifestMissingError naming `oc.sh export manifest-backfill`. The exporter, the Desk and L3 read records, docks and layout from it instead of a folder's file names.,
# ]
def load_unit_manifest(repo_or_path, folder: str) -> dict:
    rel = f"{str(folder).rstrip('/')}/manifest.json"
    text = _read_manifest(repo_or_path, rel)
    if text is None:
        raise ManifestMissingError(f"{rel} is missing; run `oc.sh export manifest-backfill` first.")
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


def infer_record_kind(name: str | None = None, explicit: str | None = None) -> str:
    """A record's kind: the first known trailing tag, else the exporter's explicit kind, else `page`."""
    tag_to_kind = record_kinds.catalog().tag_to_kind
    for tag in L.tags_of(name):
        kind = tag_to_kind.get(tag.split("--", 1)[0].casefold())
        if kind:
            return kind
    if record_kinds.is_known_record_kind(explicit):
        return explicit
    return "page"


# ----------------------------------------------------------------------------- one-time backfill

def _unit_folder_of(path: str) -> str | None:
    parts = path.split("/")
    if parts[0] == "docks":
        return "docks/" + parts[1] if len(parts) >= 3 and DOCK_LEAF.match(parts[1]) else None
    if parts[0] != "programs":
        return None
    if len(parts) >= 6 and parts[3] == "quick" and PROGRAM_LEAF.match(parts[4]):
        return "/".join(parts[:5])
    if len(parts) >= 5 and PROGRAM_LEAF.match(parts[3]):
        return "/".join(parts[:4])
    return None


def _leaf_core(folder: str) -> str:
    leaf = folder.rpartition("/")[2]
    match = PROGRAM_LEAF.match(leaf) or DOCK_LEAF.match(leaf)
    return match[1] if match else ""


def _header(text: str | None) -> dict:
    return L.parse_header(text or "")


def _heading_title(text: str | None) -> str:
    """The first Markdown heading, as a person reads it: no AP-ID, no trailing tags."""
    match = re.search(r"(?m)^#{1,6}[ \t]+(.*)$", text or "")
    return L.plain_title(match[1]) if match else ""


def _raw_heading(text: str | None) -> str:
    """The first Markdown heading verbatim, its trailing tags kept: they are the record-kind evidence."""
    match = re.search(r"(?m)^#{1,6}[ \t]+(.*)$", text or "")
    return match[1].strip() if match else ""


def _archive_marks(readme: str | None) -> dict[str, str]:
    """README links of files no longer in Workflowy: their relative path → the archive file named."""
    marks = {}
    for line in (readme or "").splitlines():
        match = re.match(r"^- \[.*\]\(<(.+?)>\) · archived to (.+)$", line)
        if match:
            marks[match[1]] = match[2]
    return marks


def _head_updated_at(repo) -> str:
    if not repo.head():
        return "1970-01-01T00:00:00Z"
    stamp = repo.git("show", "-s", "--format=%cI", "HEAD").strip()
    try:
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return "1970-01-01T00:00:00Z"
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _identity(raw_core: str, ap_value: str | None, program_value: str | None = None) -> tuple[str, str | None]:
    """(unit_core, unit_id): an `ap:` header is an AP-ID; an 8-hex header or leaf is a UUID-only identity."""
    ap = (ap_value or "").strip()
    if ap:
        unit_id = anchor_ids.canonical_ap(ap)
        if unit_id is None:
            raise ValueError(f"malformed unit AP-ID: {ap!r}")
        return unit_id[4:-1], unit_id
    program = (program_value or "").strip()
    raw = program or raw_core
    if not raw:
        raise ValueError("the unit has no AP-ID or UUID identity")
    if HEX8.fullmatch(raw):
        return raw, None
    unit_id = anchor_ids.canonical_ap(raw)
    if unit_id is None:
        raise ValueError(f"malformed unit identity: {raw!r}")
    return unit_id[4:-1], unit_id


def _backfill_unit(repo, folder: str, files: list[str], head_time: str) -> dict:
    kind = "dock" if folder.startswith("docks/") else "program"
    profile = None
    if kind == "program":
        profile = "quick" if "/quick/" in folder else "full"
    layout_mode = ("chapters" if f"{folder}/README.md" in files and f"{folder}/PROGRAM.md" not in files
                   else "book")
    card_path = f"{folder}/CARD.md" if f"{folder}/CARD.md" in files else None
    book_path = f"{folder}/PROGRAM.md" if f"{folder}/PROGRAM.md" in files else None
    index_path = f"{folder}/README.md" if f"{folder}/README.md" in files else None
    card = _header(repo.show(card_path)) if card_path else {}
    root_path = index_path or book_path or card_path
    root_text = repo.show(root_path) if root_path else None
    root = _header(root_text)
    unit_core, unit_id = _identity(_leaf_core(folder), card.get("ap") or root.get("ap"),
                                   card.get("program") or root.get("program"))
    node_uuid = card.get("node") or root.get("node")
    if not node_uuid:
        raise ValueError(f"{folder}: no node identity line in CARD.md, README.md or PROGRAM.md")
    title = card.get("title") or _heading_title(root_text) or _leaf_core(folder)
    raw_created = root.get("created") or ""
    created_at = raw_created if re.fullmatch(r"\d{4}-\d{2}-\d{2}T.*", raw_created) else ""
    card_day = card.get("created") or ""
    created_day_ny = card_day if re.fullmatch(r"\d{4}-\d{2}-\d{2}", card_day) else ""
    if not created_day_ny and created_at:
        try:
            created_day_ny = datetime.fromisoformat(
                created_at.replace("Z", "+00:00")).astimezone(L.EASTERN).strftime("%Y-%m-%d")
        except ValueError:
            created_day_ny = ""
    readme_marks = _archive_marks(repo.show(f"{folder}/README.md"))
    records, docks, artifacts = [], [], []
    for path in sorted(files):
        if path in (card_path, book_path, index_path) or "/artifacts/" in f"/{path}":
            continue
        if path.endswith(".json"):
            continue
        if not path.endswith(".md"):
            continue
        text = repo.show(path)
        header = _header(text)
        record_ap = (header.get("ap") or "").strip()
        records.append({
            "path": path,
            "node_uuid": header.get("node") or "",
            "ap_id": anchor_ids.canonical_ap(record_ap) if record_ap else None,
            "record_kind": infer_record_kind(_raw_heading(_strip_header(text))),
            "export_state": "frozen" if header.get("state") == "frozen" else "live",
            "created_at": header.get("created") or created_at,
            "archived_to": readme_marks.get(path[len(folder) + 1:]),
        })
    for path in sorted(files):
        if not path.endswith("/README.md") or "/artifacts/" in f"/{path}":
            continue
        parent = path.rpartition("/")[0]
        if parent == folder:
            continue
        header = _header(repo.show(path))
        dock_ap = (header.get("ap") or "").strip()
        docks.append({"path": parent, "node_uuid": header.get("node") or "",
                      "ap_id": anchor_ids.canonical_ap(dock_ap) if dock_ap else None,
                      "title": _heading_title(_strip_header(repo.show(path))) or parent.rpartition("/")[2]})
    seen = {}
    for path in sorted(files):
        marker = f"{folder}/artifacts/"
        if not path.startswith(marker):
            continue
        rest = path[len(marker):].split("/")
        if len(rest) >= 2:
            ident = rest[0]
            seen.setdefault(ident, []).append("/".join(rest[1:]))
    for ident, names in sorted(seen.items()):
        artifacts.append({"ident": ident, "rel_dir": f"artifacts/{ident}",
                          "repo_dir": f"{folder}/artifacts/{ident}", "files": sorted(names),
                          "has_lead": "lead.json" in names})
    return {
        "schema": UNIT_SCHEMA, "unit_id": unit_id, "unit_core": unit_core, "node_uuid": node_uuid,
        "unit_kind": kind, "program_profile": profile, "layout_mode": layout_mode, "folder": folder,
        "title": title, "created_at": created_at, "created_day_ny": created_day_ny, "updated_at": head_time,
        "card_path": card_path, "book_path": book_path, "index_path": index_path,
        "records": records, "docks": docks, "artifacts": artifacts,
    }


def _strip_header(text: str | None) -> str:
    """A file's body after its identity header (the backfill reads the first heading of the body)."""
    body = text or ""
    if body.startswith("---\n"):
        end = body.find("\n---\n", 4)
        if end >= 0:
            return body[end + len("\n---\n"):]
    return body


def _same_ignoring_updated(existing: dict, new: dict) -> bool:
    return ({key: value for key, value in existing.items() if key != "updated_at"}
            == {key: value for key, value in new.items() if key != "updated_at"})


# @beacon[
#   id=oc-export-manifest@backfill_from_git,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=The one-time `oc.sh export manifest-backfill`: reads committed HEAD only (programs/, docks/, reports/), groups it into units, and builds every <unit>/manifest.json plus the root manifest from the old layout's headers — never renaming or rewriting a human-readable file. Idempotent: a manifest equal to the committed one ignoring updated_at keeps that stamp, so a second run writes zero bytes and makes zero commits; --dry-run writes nothing. Sole permitted oc_export_layout.parse_header caller.,
# ]
def backfill_from_git(repo, *, dry_run: bool = False) -> dict:
    head_time = _head_updated_at(repo)
    committed = repo.ls_files("programs") + repo.ls_files("docks") + repo.ls_files("reports")
    grouped: dict[str, list[str]] = {}
    for path in committed:
        folder = _unit_folder_of(path)
        if folder:
            grouped.setdefault(folder, []).append(path)
    units = {}
    for folder, files in sorted(grouped.items()):
        unit = _backfill_unit(repo, folder, files, head_time)
        existing_text = repo.show(f"{folder}/manifest.json")
        if existing_text is not None:
            existing = validate_unit_manifest(_parse_manifest(existing_text, f"{folder}/manifest.json"))
            if _same_ignoring_updated(existing, unit):
                unit["updated_at"] = existing.get("updated_at") or unit["updated_at"]
        validate_unit_manifest(unit)
        units[folder] = unit
    index = empty_index_manifest(head_time)
    for folder, unit in units.items():
        upsert_index_entry(index, unit, updated_at=unit["updated_at"])
        for artifact in unit["artifacts"]:
            upsert_artifact_entry(index, artifact["ident"], artifact["repo_dir"], unit_core=unit["unit_core"],
                                  updated_at=unit["updated_at"])
    for path in sorted(committed):
        match = REPORT_FOLDER.match(path)
        if match:
            ident = match[1]
            upsert_artifact_entry(index, ident, f"reports/{path.split('/')[1]}/{path.split('/')[2]}/{ident}")
    existing_text = repo.show("manifest.json")
    if existing_text is not None:
        existing = validate_index_manifest(_parse_manifest(existing_text, "manifest.json"))
        if _same_ignoring_updated(existing, index):
            index["updated_at"] = existing.get("updated_at") or index["updated_at"]
    validate_index_manifest(index)
    summary = {"dry_run": bool(dry_run), "units": len(units), "artifacts": len(index["artifacts"]),
               "committed": False, "commit": None}
    if dry_run:
        return summary
    with repo.bulk():
        if repo.staged():
            repo.reset_index()
        paths = ["manifest.json"] + [f"{folder}/manifest.json" for folder in units]
        for folder, unit in units.items():
            atomic_write_manifest(repo, f"{folder}/manifest.json", unit)
        atomic_write_manifest(repo, "manifest.json", index)
        repo.add(sorted(paths))
        if repo.staged():
            summary["commit"] = repo.commit(
                f"nexus-data · manifest-backfill · {len(units)} units, {len(index['artifacts'])} artifacts\n\n"
                "Reason: one-time nexus-export manifest backfill\n")
            summary["committed"] = True
    return summary
