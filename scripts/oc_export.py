#!/usr/bin/env python3
"""oc.sh export: nexus-data, a readable Git history of Room programs and opted-in Docks.

    oc.sh export run [--sweep]               export every non-opted-out Room program and declared opted-in Dock;
                                             the nightly sweep when due (--sweep: now) also rebuilds STARRED.md and
                                             runs Git housekeeping. Creates the repository the first time.
    oc.sh export now "[ap:X]" --reason TEXT  checkpoint the innermost enclosing program or opted-in Dock;
                                             with no enclosing unit, select eligible units beneath X, including
                                             cut-ledger earlier-record Docks; an opted-out innermost program selects nothing
    oc.sh export dir "[ap:X]"                the folder for X's artifacts and reports (found by its name when it exists,
                                             else created; printed as a WSL path)
    oc.sh export dock add|remove|list        manage explicitly opted-in non-program Anchor Docks in export.json
    oc.sh export status [--json]             set up?, the last commit, run status, the timer, E: view
    oc.sh export relocate [--to PATH] [--apply] [--allow-dirty-view] [--pause-view | --unpause-view]
                                             crash-safe move of nexus-data to Linux ext4 with read-only E: clone
    oc.sh export timer --install | --on | --off | --status
                                             the system timer; --install does not enable or disable; --on is Dan's word

The layout lives in oc_export_layout.py, manifests in oc_export_manifest.py, Git in oc_export_git.py. The export reads
Room for program ownership/kind/card/marks, export.json Settings.docks for opted-in Docks, the cut ledger for earlier
records, and the daemon cache (node.export, glimpse.run) for page content: it needs no Workflowy tab and writes nothing
to Workflowy.

Exit 0 command completed or scheduled admission skipped · 1 failed (earlier commits may remain) ·
2 not set up or busy (said plainly). Exit 0 alone is not a complete export-coverage receipt.

`now --reason` also takes `--reason-file FILE` ('-' is stdin): use it, or a quoted heredoc, for long prose and for
anything holding $, a backtick or a quote.
"""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Mapping
import contextlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
import fnmatch
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import time
from typing import Any
import uuid

import anchor_ids
import oc_export_layout as L
import oc_export_manifest as M
import oc_tripwire
from oc_export_git import Busy, GitError, Repo
from published_source import stable_entry
import report_taxonomy
from workflowy_invocation import tool_error, tool_error_code

METRICS_WINDOW_S = 86400.0
METRICS_PRUNE_AGE_S = 2 * 86400.0
CHURN_WINDOW_DAYS = 7

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
BACKUP_CONFIG = REPO_ROOT / "config" / "backup.json"
UNIT = "oc-export"
UNIT_DIR = Path("/etc/systemd/system")
SWEEP_HOUR = 3                   # the nightly sweep runs on the first run at or after 03:00 Eastern
EARLIER_WORKING = "📁 Working notes · earlier"
ARCHIVED_MARK = re.compile(r"^- \[.*\]\(<(.+?)>\) · archived to (.+)$", re.M)
ARTIFACT_IDENT = re.compile(r"[A-Z0-9]{6}|[0-9a-f]{8}")   # a report's own AP-ID, or a page's uuid8

EXPORT_NOTICE_SENDER = "job:oc-export"
EXPORT_FAIL_PREFIX = "nexus:export:failed:"


class NotSetUp(RuntimeError):
    pass


class ExportFailed(RuntimeError):
    """Workflowy export, Room read, or render failure, preserving any structured error code."""

    def __init__(self, message: str, *, code: str | None = None, error: dict | None = None):
        super().__init__(message)
        self.code = code
        self.error = error


class EmptyExport(ExportFailed):
    """node.export succeeded without error but returned no records."""

    def __init__(self, message: str):
        super().__init__(message, code="empty_records")


# ============================================================================= settings

def _normalize_docks(raw) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("export.json docks must be a list of {core, root_id} objects")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("every export.json dock entry must be an object")
        core = item.get("core")
        root_id = item.get("root_id")
        if not isinstance(core, str) or not core.strip():
            raise ValueError("export.json dock entry requires a non-empty core")
        if not isinstance(root_id, str) or not root_id.strip():
            raise ValueError("export.json dock entry requires a non-empty root_id")
        norm_core = L.ap_of(core) or core.strip()
        norm_id = root_id.strip()
        if norm_id in seen:
            continue
        seen.add(norm_id)
        out.append({"core": norm_core, "root_id": norm_id})
    return out


@dataclass
class Settings:
    repository: Path
    cap: int = L.CAP_BYTES
    configured: bool = False
    view_repository: Path | None = None
    view_paused: bool = False
    docks: list[dict[str, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.docks = _normalize_docks(self.docks)


def default_repository() -> Path:
    """Default authoritative nexus-data location on Linux ext4 (~/nexus-data; P4 rev 2.8 §11c S10.5)."""
    return Path.home() / "nexus-data"


def default_view_repository() -> Path:
    """E: read-only view clone under the repositories folder the daily Git backup reads (config/backup.json groups.K.roots)."""
    config = json.loads(BACKUP_CONFIG.read_text(encoding="utf-8"))
    roots = ((config.get("groups") or {}).get("K") or {}).get("roots") or []
    if not roots:
        raise NotSetUp(f"{BACKUP_CONFIG} names no Git root (groups.K.roots)")
    return Path(roots[0]) / "nexus-data"


DEFAULT_SETTINGS_PATH = Path.home() / ".config/opencode-companion/export.json"
DEFAULT_STATUS_PATH = Path.home() / ".local/state/opencode-companion/export/status.json"


def settings_path() -> Path:
    """Fixed settings location: ~/.config/opencode-companion/export.json (tests pass explicit path arguments)."""
    return Path(DEFAULT_SETTINGS_PATH)


def export_status_path() -> Path:
    """Fixed run-status location: ~/.local/state/opencode-companion/export/status.json (tests pass explicit paths)."""
    return Path(DEFAULT_STATUS_PATH)


def load_settings(path: Path | None = None) -> Settings:
    path = Path(path) if path is not None else settings_path()
    if not path.exists():
        return Settings(repository=default_repository(), configured=False)
    data = json.loads(path.read_text(encoding="utf-8"))
    raw_repo = data.get("repository")
    repo = Path(raw_repo).expanduser() if raw_repo else default_repository()
    raw_view = data.get("view_repository")
    view_repo = Path(raw_view).expanduser() if raw_view else None
    return Settings(
        repository=repo,
        cap=int(data.get("cap_bytes", L.CAP_BYTES)),
        configured=True,
        view_repository=view_repo,
        view_paused=bool(data.get("view_paused", False)),
        docks=_normalize_docks(data.get("docks")),
    )


def save_settings(settings: Settings, path: Path | None = None) -> None:
    path = Path(path) if path is not None else settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict = {
        "repository": str(settings.repository),
        "cap_bytes": settings.cap,
        "docks": _normalize_docks(settings.docks),
    }
    if settings.view_repository is not None:
        data["view_repository"] = str(settings.view_repository)
        data["view_paused"] = bool(settings.view_paused)
    elif settings.view_paused:
        data["view_paused"] = True
    side = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    raw = (json.dumps(data, indent=2) + "\n").encode("utf-8")
    fd = os.open(side, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o644)
    try:
        os.write(fd, raw)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(side, path)


def carry_manifest_docks(repo: Repo, settings: Settings, *, settings_file: Path | None = None) -> list[dict[str, str]]:
    """C7 one-time carry: copy committed unit_kind == 'dock' entries from nexus-data/manifest.json into export.json."""
    if not (repo.path / "manifest.json").is_file():
        return []
    index = M.load_index_manifest(repo.path)
    known = {entry["root_id"] for entry in settings.docks}
    added: list[dict[str, str]] = []
    for unit in sorted((index.get("units") or {}).values(), key=lambda u: str(u.get("unit_core") or "")):
        if unit.get("unit_kind") != "dock":
            continue
        core = str(unit.get("unit_core") or "").strip()
        root_id = str(unit.get("node_uuid") or "").strip()
        if not core or not root_id or root_id in known:
            continue
        entry = {"core": core, "root_id": root_id}
        settings.docks.append(entry)
        known.add(root_id)
        added.append(entry)
    if added:
        save_settings(settings, settings_file)
    return added


# ============================================================================= an artifact folder, by its name

# @beacon[
#   id=oc-export@artifact_dir,
#   slice_labels=opc-export,opc-html-report,
#   kind=ast,
#   comment=Find a report folder by identifier with the standard library only: root manifest artifact lookup first then advertised unit folders then the complete artifact_globs layout set. The final lookup also finds opted-out and not-yet-exported program or Dock folders when a root manifest exists. A committed artifact takes no directory walk; no Workflowy call or folder creation.,
# ]
def artifact_dir(repository: Path, ident: str) -> Path | None:
    """The existing folder named `ident`: root manifest O(1) first, unit hints next, all layout globs last.
    A malformed identifier is refused (ValueError), so no pattern ever carries a path."""
    if not isinstance(ident, str) or not ARTIFACT_IDENT.fullmatch(ident):
        raise ValueError(f"not a report identifier (six of A-Z0-9, or eight hex): {ident!r}")
    repository = Path(repository)
    if (repository / "manifest.json").is_file():
        index = M.load_index_manifest(repository)
        entry = (index.get("artifacts") or {}).get(ident)
        if entry:
            candidate = repository / entry["repo_dir"]
            if candidate.is_dir():
                return candidate
        for unit in sorted((index.get("units") or {}).values(), key=lambda u: str(u.get("folder") or "")):
            candidate = repository / str(unit.get("folder") or "") / "artifacts" / ident
            if candidate.is_dir():
                return candidate
    found = sorted({path for pattern in L.artifact_globs(ident) for path in repository.glob(pattern) if path.is_dir()})
    return found[0] if found else None


def _index_manifest(repo: Repo, *, now: float | None = None) -> dict:
    """The root manifest; a repository with committed export content but no manifest is refused, never
    read as empty (a fresh repository bootstraps to an empty index)."""
    if (repo.path / "manifest.json").is_file():
        return M.load_index_manifest(repo.path)
    if repo.ls_files("programs") or repo.ls_files("docks") or repo.ls_files("reports"):
        raise M.ManifestMissingError("Root manifest.json is missing beside committed export content.")
    stamp = time.time() if now is None else now
    return M.empty_index_manifest(L.iso_utc(stamp))


def unit_folder(repo: Repo, *, kind: str, core: str, now: float | None = None) -> str | None:
    """The unit's committed folder, from the root manifest's unit entry (zero directory walk)."""
    if not core:
        return None
    entry = (_index_manifest(repo, now=now).get("units") or {}).get(core)
    return entry.get("folder") if entry and entry.get("unit_kind") == kind else None


def _tracked_report_dir(room, ident: str, *, settings: Settings, taxonomy=None) -> Path | None:
    """Resolve a tracked report's folder from Room.report(ident) + report_taxonomy (one reader contract)."""
    if not isinstance(ident, str) or not ARTIFACT_IDENT.fullmatch(ident):
        raise ValueError(f"not a report identifier (six of A-Z0-9, or eight hex): {ident!r}")
    res = room.report(f"[ap:{ident}]")
    if not res.get("ok"):
        code = res.get("code")
        if code in ("not_found", "invalid_argument"):
            return None
        raise ExportFailed(f"Room.report([ap:{ident}]): {res.get('message') or code}", code=code)
    report = res["data"]
    repo_name = report.get("repository") or report_taxonomy.DEFAULT_REPO
    repo_root = report_taxonomy.resolve_repo(repo_name, settings=settings, taxonomy=taxonomy)
    if report.get("artifact_path"):
        return report_taxonomy.resolve_artifact_folder(repo_root, report["artifact_path"])
    found = artifact_dir(repo_root, ident)
    if found is None:
        raise ExportFailed(f"report [ap:{ident}]: historical report folder not found", code="report_folder_not_found")
    return found


# @beacon[
#   id=oc-export@report_folder,
#   slice_labels=opc-export,opc-html-report,
#   kind=ast,
#   comment=Single Option C-lite report folder locator shared with oc_html: honors existing_artifact_path via report_taxonomy.resolve_artifact_folder, historical NULL-kind reuse via artifact_dir, and new tracked reports under reports/programs/<folder_name>/<YYYYMM>/<ID> or reports/standalone/<YYYYMM>/<ID> (keeping programs/ and docks/ exclusively for oc_export Markdown).,
# ]
def report_folder(
    repo: Repo,
    ident: str,
    *,
    report_kind: str | None = None,
    folder_name: str | None = None,
    existing_artifact_path: str | None = None,
    now: float | None = None,
    create: bool = True,
) -> Path:
    """Compute a report's Option C-lite folder (or preserve an existing recorded/historical folder)."""
    if not isinstance(ident, str) or not ARTIFACT_IDENT.fullmatch(ident):
        raise ValueError(f"not a report identifier (six of A-Z0-9, or eight hex): {ident!r}")
    if existing_artifact_path is not None:
        folder = report_taxonomy.resolve_artifact_folder(repo.path, existing_artifact_path)
        if create:
            folder.mkdir(parents=True, exist_ok=True)
        return folder
    if report_kind is None:
        found = artifact_dir(repo.path, ident)
        if found is None:
            raise ExportFailed(
                f"report [ap:{ident}]: historical report folder not found",
                code="report_folder_not_found",
            )
        return found
    stamp = time.time() if now is None else float(now)
    ym = f"{L.eastern(stamp):%Y%m}"
    if report_kind == "program":
        if (
            not isinstance(folder_name, str)
            or len(folder_name) < 5
            or folder_name != folder_name.strip()
            or "/" in folder_name
            or "\\" in folder_name
            or ".." in folder_name
            or " " in folder_name
        ):
            raise ExportFailed(
                f"report [ap:{ident}]: invalid or missing program folder_name {folder_name!r}",
                code="program_folder_not_recorded",
            )
        folder = repo.path / "reports" / "programs" / folder_name / ym / ident
    elif report_kind == "standalone":
        folder = repo.path / "reports" / "standalone" / ym / ident
    else:
        raise ValueError(f"unsupported tracked report_kind: {report_kind!r}")
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


# ============================================================================= the daemon, behind one seam

_WIN_MOUNT_RE = re.compile(r"^/mnt/[A-Za-z]/")
WSL_C_DRIVE = Path("/mnt/c")
WSL_RENDER_SCRATCH = Path("/mnt/c/tmp/oc-export-render")


def _is_windows_visible(path: Path) -> bool:
    """True when `path` resolves under a WSL Windows drive mount (`/mnt/<single-letter>/`)."""
    return bool(_WIN_MOUNT_RE.match(path.resolve().as_posix()))


def _is_wsl_drive_mount(mount_point: Path = WSL_C_DRIVE) -> bool:
    """True when `mount_point` (default `/mnt/c`) is a live WSL Windows drive mount (drvfs)."""
    try:
        if not mount_point.is_mount():
            return False
        target = mount_point.as_posix()
        with open("/proc/mounts", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 4 and parts[1] == target and (parts[2] == "drvfs" or "drvfs" in parts[3]):
                    return True
        return False
    except OSError:
        return False


# @beacon[
#   id=oc-export@render_scratch_dir,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=Resolves the Windows-visible scratch folder for Workflowy daemon output_file calls (Source.records / Source.render): accepts an explicit scratch_dir argument for tests, keeps repo.state_dir()/render when already under a /mnt/<letter>/ drive mount, otherwise uses /mnt/c/tmp/oc-export-render on WSL (when /mnt/c is a drvfs mount), falling back to repo.state_dir()/render on non-WSL hosts.,
# ]
def render_scratch_dir(repo: Repo, *, scratch_dir: Path | None = None) -> Path:
    """Windows-visible scratch directory for Workflowy daemon `output_file` calls (`Source.records` / `Source.render`)."""
    if scratch_dir is not None:
        return Path(scratch_dir)
    state_render = repo.git_dir / "nexus-export" / "render"
    if _is_windows_visible(state_render):
        return state_render
    if _is_wsl_drive_mount():
        return WSL_RENDER_SCRATCH
    return state_render


# @beacon[
#   id=oc-export@Source,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=The composer adapter: the daemon behind one seam. node.export's raw records (per-PID records-<pid>.json when the reply is too large), glimpse.run's render to a file (root_handle or render_spec={'node': id} when alone=True), and node.ancestors — all from the cache with no Workflowy tab; scratch lives in a Windows-visible dir chosen by render_scratch_dir and every temp file is unlinked in finally. Tests use a fake with the same three methods.,
# ]
class Source:
    """The daemon: records, renders, and a node's ancestors. Cache only; no tab; no write."""

    def __init__(self, wf, scratch: Path):
        self.wf = wf
        self.scratch = scratch
        self.scratch.mkdir(parents=True, exist_ok=True)
        self.calls = 0
        self.seconds = 0.0

    async def _json(self, family, verb, params):
        started = time.perf_counter()
        try:
            text = await self.wf.call(family, verb, params)
        finally:
            self.calls += 1
            self.seconds += time.perf_counter() - started
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            raise ExportFailed(f"{family}.{verb}: {str(text)[:300]}") from None
        err = tool_error(data)
        if not isinstance(data, dict) or err or data.get("success") is False:
            code = tool_error_code(data)
            raise ExportFailed(f"{family}.{verb}: {str(text)[:300]}", code=code, error=err or None)
        return data

    async def records(self, handle: str) -> list[dict]:
        """Every node of the subtree, raw (ids, parents, names, notes, times, completed), completed ones included."""
        from workflowy_invocation import ReplyTooLarge
        try:
            data = await self._json("node", "export", {"node_handle": handle})
        except ReplyTooLarge:
            target = self.scratch / f"records-{os.getpid()}.json"
            target.unlink(missing_ok=True)
            try:
                await self._json("node", "export", {"node_handle": handle, "output_file": str(target),
                                                    "archive_name": "nexus-data export (scratch)"})
                data = json.loads(target.read_bytes())
            finally:
                target.unlink(missing_ok=True)
        rows = data.get("nodes")
        if not isinstance(rows, list) or not rows:
            raise EmptyExport(f"node.export {handle}: no records")
        return rows

    async def render(self, node_id: str, *, alone: bool = False) -> str:
        """The composer's Markdown for a node and everything beneath it (alone: the node and its note only)."""
        target = self.scratch / f"render-{os.getpid()}.md"
        target.unlink(missing_ok=True)
        params = {"output_file": str(target)}
        if alone:
            params["render_spec"] = {"node": node_id}
        else:
            params.update(root_handle=node_id, allow_anchor_dock=True)
        try:
            await self._json("glimpse", "run", params)
            text = target.read_bytes().decode("utf-8")
        finally:
            target.unlink(missing_ok=True)
        return text.rstrip("\n")

    async def ancestors(self, handle: str) -> list[dict]:
        data = await self._json("node", "ancestors", {"node_handle": handle, "detail": "full", "metrics": False,
                                                      "markers": False})
        return data.get("rows") or []


def parse_trailer(message: str, key: str) -> str | None:
    match = re.search(rf"^{re.escape(key)}:\s*(.+?)\s*$", message or "", re.M)
    return match[1] if match else None


# ============================================================================= Room & cut-ledger readers

def _require_export_opt_out(row: Mapping[str, Any], program_id: str) -> bool:
    """Require SQLite int|None export_opt_out on Room program rows (F4 §3.14.6: NULL/0 = False, 1 = True)."""
    if "export_opt_out" not in row:
        raise ExportFailed(
            f"program {program_id}: missing explicit export_opt_out fact on Room program row",
            code="export_opt_out_not_recorded",
        )
    value = row["export_opt_out"]
    if value is None:
        return False
    if type(value) is int and value in (0, 1):
        return value == 1
    raise ExportFailed(
        f"program {program_id}: export_opt_out must be None, 0, or 1, got {value!r}",
        code="export_opt_out_invalid",
    )


def _room_all_programs(room) -> dict[str, dict]:
    """Read every program row from Room (sealed included, live=False), keyed by canonical AP core."""
    out: dict[str, dict] = {}
    cursor: str | None = None
    while True:
        ans = room.programs(include_sealed=True, live=False, limit=100, cursor=cursor)
        if not isinstance(ans, dict) or ans.get("ok") is not True:
            code = ans.get("code") if isinstance(ans, dict) else None
            msg = ans.get("message") if isinstance(ans, dict) else str(ans)
            raise ExportFailed(f"Room.programs failed: {code}: {msg}", code=code)
        for item in ans.get("items") or ():
            pid = item.get("id")
            core = L.ap_of(pid)
            if not core:
                raise ExportFailed(f"Room.programs returned non-canonical program id: {pid!r}")
            out[core] = item
        if not ans.get("has_more"):
            break
        cursor = ans.get("next_cursor")
        if not cursor:
            break
    return out


def _room_program_kind(room, core: str) -> tuple[str | None, str | None]:
    """Read Room.program_kind([ap:core]); returns (kind, None) or (None, 'not_recorded'|'no_program')."""
    handle = f"[ap:{core}]"
    ans = room.program_kind(handle)
    if isinstance(ans, dict) and ans.get("ok") is True:
        kind = (ans.get("data") or {}).get("kind")
        if kind in ("quick", "full"):
            return kind, None
        raise ExportFailed(f"Room.program_kind({handle}) returned invalid kind: {kind!r}")
    code = ans.get("code") if isinstance(ans, dict) else None
    if code in ("not_recorded", "no_program"):
        return None, code
    msg = ans.get("message") if isinstance(ans, dict) else str(ans)
    raise ExportFailed(f"Room.program_kind({handle}) failed: {code}: {msg}", code=code)


def _kind_unrecorded_message(core: str, step: str, code: str) -> str:
    handle = f"[ap:{core}]"
    return f"skipped {step} for {handle} ({code}): declare kind with `oc.sh room program-meta set {handle} --kind quick|full`"


def _room_card_markdown(room, core: str) -> str | None:
    """Read Room.card([ap:core]) and format it for CARD.md; absent card returns None, errors raise loudly."""
    handle = f"[ap:{core}]"
    ans = room.card(handle)
    if isinstance(ans, dict) and ans.get("ok") is True:
        from engine.prog.cards import CardsStore
        data = ans["data"]
        owed = (data.get("owed") or {}).get("items") or ()
        reports = data.get("reports") or ()
        return CardsStore.render_card_markdown(data, owed_items=owed, reports=reports)
    code = ans.get("code") if isinstance(ans, dict) else None
    if code == "not_found":
        return None
    msg = ans.get("message") if isinstance(ans, dict) else str(ans)
    raise ExportFailed(f"Room.card({handle}) failed: {code}: {msg}", code=code)


def _room_marked_program_cores(room, kind: str) -> set[str]:
    """Read active program marks of `kind` directly from Room.marks (paged); fails loudly on error."""
    out: set[str] = set()
    cursor: str | None = None
    while True:
        ans = room.marks(kind=kind, subject_prefix="program:", limit=100, cursor=cursor)
        if not isinstance(ans, dict) or ans.get("ok") is not True:
            code = ans.get("code") if isinstance(ans, dict) else None
            msg = ans.get("message") if isinstance(ans, dict) else str(ans)
            raise ExportFailed(f"Room.marks(kind={kind!r}) failed: {code}: {msg}", code=code)
        for item in ans.get("items") or ():
            subject = str(item.get("subject") or "")
            if subject.startswith("program:"):
                core = L.ap_of(subject[len("program:"):])
                if core:
                    out.add(core)
        if not ans.get("has_more"):
            break
        cursor = ans.get("next_cursor")
        if not cursor:
            break
    return out


def _cut_ledger_docks(ledger_path: Path | None = None) -> dict[str, dict]:
    """Read earlier-record Dock receipts from the cut ledger loudly (zero swallow, zero regex fallback)."""
    import oc_archive_cut
    events = oc_archive_cut.ledger_read(ledger_path)
    return {e["dock"]: e for e in events if e.get("event") == "cut" and e.get("dock")}


def _cut_earlier_unit(row: dict, cuts: dict[str, dict]) -> "Unit | None":
    """Resolve an earlier-record Dock strictly from a cut-ledger receipt (dock UUID -> program & root)."""
    receipt = cuts.get(row.get("id"))
    if not receipt or not receipt.get("root"):
        return None
    raw_prog = str(receipt.get("program") or "")
    core = L.ap_of(raw_prog) or (re.sub(r"^\[ap:|\]$", "", raw_prog).strip().upper() or None)
    file = re.split(r"[\\/]", str(receipt.get("file") or ""))[-1] or None
    cut_name = str(receipt.get("name") or "").strip() or None
    return Unit("earlier", row["id"], core, program_root=receipt["root"], archive=file, cut_name=cut_name)


def _absent_removals(unit_manifest: dict | None, nodes: dict, *,
                     keep_paths: set[str] | frozenset[str] = frozenset()) -> list[str]:
    """Manifested unfrozen, unarchived records absent from a complete live subtree (`nodes` includes completed)."""
    if unit_manifest is None:
        return []
    out: list[str] = []
    for record in unit_manifest.get("records") or ():
        path = str(record.get("path") or "")
        if not path or path in keep_paths:
            continue
        if (
            record.get("export_state") != "frozen"
            and record.get("archived_to") is None
            and record.get("node_uuid") not in nodes
        ):
            out.append(path)
    return out


# ============================================================================= units

@dataclass
class Unit:
    kind: str                     # "program", "dock", or "earlier" (an earlier-record Dock, about to be archived)
    root_id: str
    core: str | None = None       # its AP-ID (an earlier-record Dock: its program's)
    folder: str | None = None
    program_root: str | None = None   # an earlier-record Dock's program root
    archive: str | None = None        # the archive file a leaving unit goes to, when known
    cut_name: str | None = None       # cut ledger receipt name for earlier-record commit subjects


@dataclass
class Outcome:
    unit: str
    folder: str | None = None
    commit: str | None = None
    commits: int = 0
    files: int = 0
    changed: int = 0
    seconds: float = 0.0
    skipped: str | None = None
    error: str | None = None
    error_code: str | None = None
    lines: list = field(default_factory=list)


@dataclass
class PreparedUnit:
    """In-flight prepare output staged in .git/nexus-export/render/<unit>/ while holding only run.lock."""
    unit: Unit
    root: L.Node | None = None
    nodes: dict = field(default_factory=dict)
    folder: str | None = None
    folder_at_prepare: str | None = None
    promote_from: str | None = None
    quick: bool = False
    chapters: bool = False
    full: bool = True
    staged_dir: Path | None = None
    staged_files: dict[str, Path] = field(default_factory=dict)
    moves: list[tuple[str, str]] = field(default_factory=list)
    structural_removed: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    reason: str = ""
    leaving: dict | None = None
    skipped: str | None = None
    gone: bool = False
    existing_manifest: dict | None = None
    manifest_records: list[dict] = field(default_factory=list)
    manifest_docks: list[dict] = field(default_factory=list)
    extra_records: list[dict] = field(default_factory=list)
    archived_marks: dict[str, str] = field(default_factory=dict)


# ============================================================================= the exporter

# @beacon[
#   id=oc-export@Exporter,
#   slice_labels=opc-export,opc-data-map,
#   kind=ast,
#   comment=nexus-data's engine: selects units from Room.programs() (export_opt_out in (None, 0)) union Settings.docks, isolates nested independent roots via RootBoundaries and unbounded render_chapter, prepares each unit outside writer.lock (holding only run.lock) and applies under Repo.bulk() with fail-closed absence-based removal of unfrozen unarchived missing records, publishing closed unit and root manifests with zero write-journal reads.,
# ]
class Exporter:
    def __init__(self, repo: Repo, source, settings: Settings, *, room=None, store=None, clock=time.time,
                 log=print, memory_state_dir: Path | None = None, cut_ledger_path: Path | None = None,
                 taxonomy=None):
        self.repo = repo
        self.source = source
        self.settings = settings
        self.room = room
        self.store = store
        self._owned_store = None
        self.clock = clock
        self.log = log
        self.memory_state_dir = Path(memory_state_dir) if memory_state_dir is not None else None
        self.cut_ledger_path = Path(cut_ledger_path) if cut_ledger_path is not None else None
        self.taxonomy = taxonomy
        self._dirs = None
        self._housekeeping_due = False

    def _room(self):
        if self.room is not None:
            return self.room
        from engine.room import Room
        if self.store is not None:
            self.room = Room.over(self.store)
            return self.room
        from engine.store import Store
        self._owned_store = Store.open()
        self.room = Room.over(self._owned_store)
        return self.room

    def close(self) -> None:
        if self._owned_store is not None:
            self._owned_store.close()
            self._owned_store = None
            self.room = None

    def __enter__(self) -> "Exporter":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------ local state, inside .git
    def _state_path(self) -> Path:
        return self.repo.state_dir() / "state.json"

    def state(self) -> dict:
        try:
            raw = self._state_path().read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ExportFailed(f"state.json must be a JSON object: {self._state_path()}")
        return data

    def save_state(self, **changes) -> None:
        state = {**self.state(), **changes}
        side = self._state_path().with_suffix(".tmp")
        side.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(side, self._state_path())

    def _record_apply_time(self, seconds: float) -> None:
        try:
            log = self.repo.state_dir() / "apply-times.jsonl"
            line = json.dumps({"at": float(self.clock()), "apply_s": round(float(seconds), 6)}) + "\n"
            fd = os.open(log, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o644)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
        except OSError:
            pass

    def _drain_under_writer(self, *, max_requests: int = 20) -> list[dict]:
        """Drain pending foreground requests while caller already holds writer.lock; yields to waiting marks."""
        if self.memory_state_dir is None:
            return []
        from memory import gitwriter
        return gitwriter.drain(self.repo, self.memory_state_dir, max_requests=max_requests, yield_to_waiters=True)

    def drain_pending(self, *, max_requests: int = 20) -> list[dict]:
        """Drain pending foreground requests in bounded bulk holds, taking writer.lock only when pending exist."""
        if self.memory_state_dir is None:
            return []
        from memory import gitwriter
        total: list[dict] = []
        while gitwriter.has_pending_requests(self.memory_state_dir):
            started = time.perf_counter()
            with self.repo.bulk():
                self.repo.ensure_ref_lock_timeouts()
                batch = gitwriter.drain(self.repo, self.memory_state_dir, max_requests=max_requests,
                                        yield_to_waiters=True)
            if batch:
                self._record_apply_time(time.perf_counter() - started)
                total.extend(batch)
            if not any(row.get("progressed") for row in batch):
                break
        return total

    def units(self) -> dict[str, Unit]:
        return {rid: Unit(**u) for rid, u in (self.state().get("units") or {}).items()}

    def remember(self, unit: Unit) -> None:
        units = self.state().get("units") or {}
        if unit.kind == "earlier":
            return
        units[unit.root_id] = {"kind": unit.kind, "root_id": unit.root_id, "core": unit.core, "folder": unit.folder}
        self.save_state(units=units)

    def forget(self, unit: Unit) -> None:
        units = self.state().get("units") or {}
        changed = units.pop(unit.root_id, None) is not None
        if unit.core:
            for rid in [k for k, v in units.items()
                        if isinstance(v, dict) and v.get("kind") == unit.kind and v.get("core") == unit.core]:
                units.pop(rid, None)
                changed = True
        if changed:
            self.save_state(units=units)

    # ------------------------------------------------------------------ selection vs boundary exclusion
    # @beacon[
    #   id=oc-export@exportable_units,
    #   slice_labels=opc-export,
    #   kind=ast,
    #   comment=Returns the export selection set: every non-export_opt_out Room.program (by canonical AP core, requiring SQLite int|None export_opt_out: 0/1/None) union every export.json Settings.docks entry (by Workflowy UUID), with zero tag discovery.,
    # ]
    def exportable_units(self) -> list[Unit]:
        """Selection set for discover()/run: non-export_opt_out Room programs union Settings.docks."""
        programs = _room_all_programs(self._room())
        found: list[Unit] = []
        for core in sorted(programs):
            row = programs[core]
            if not _require_export_opt_out(row, f"[ap:{core}]"):
                found.append(Unit(kind="program", root_id=f"[ap:{core}]", core=core))
        for dock in self.settings.docks:
            found.append(Unit(kind="dock", root_id=dock["root_id"], core=dock["core"]))
        return found

    def root_boundaries(self) -> L.RootBoundaries:
        """Nested-root exclusion set: ALL Room.programs() AP cores (incl. export_opt_out) union ALL Settings.docks UUIDs."""
        programs = _room_all_programs(self._room())
        return L.RootBoundaries(
            program_cores=frozenset(programs.keys()),
            dock_uuids=frozenset(dock["root_id"] for dock in self.settings.docks),
        )

    # ------------------------------------------------------------------ finding folders by AP-ID
    def _load_index(self) -> dict:
        """The root manifest; a repository with committed export content but no manifest is refused, never
        read as empty (a fresh repository bootstraps to an empty index)."""
        return _index_manifest(self.repo, now=self.clock())

    def _load_unit_manifest(self, folder: str | None, *, advertised: bool = False) -> dict | None:
        """The unit's manifest from its folder. `advertised` (a folder the root manifest already names) fails
        closed with ManifestMissingError, so a lost unit manifest is never mistaken for a brand-new unit."""
        if not folder:
            return None
        if advertised or (self.repo.path / folder / "manifest.json").is_file():
            return M.load_unit_manifest(self.repo, folder)
        return None

    def find_folder(self, unit: Unit) -> str | None:
        """The unit's committed folder, from the root manifest's unit entry (zero directory walk)."""
        return unit_folder(self.repo, kind=unit.kind, core=unit.core, now=self.clock())

    # ------------------------------------------------------------------ stage helper (prepare phase)
    def _stage_file(self, staged_dir: Path, staged_files: dict[str, Path], rel: str, data: bytes) -> None:
        target = staged_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        side = target.with_name(f".{target.name}.stage-tmp")
        side.write_bytes(data)
        os.replace(side, target)
        staged_files[rel] = target

    # ------------------------------------------------------------------ one unit (prepare + apply)
    async def prepare_unit(self, unit: Unit, *, reason: str, full: bool = True,
                           extra_files: dict[str, bytes] | None = None,
                           extra_records: list[dict] | None = None,
                           archived=None, leaving: dict | None = None) -> PreparedUnit:
        """Prepare one unit outside writer.lock (holding only run.lock): daemon reads/renders staged under
        .git/nexus-export/render/<unit>/; touches zero working-tree paths and makes zero Git writes."""
        prepared = PreparedUnit(
            unit=unit, reason=reason, leaving=leaving, full=full,
            extra_records=[dict(record) for record in extra_records or ()],
            archived_marks=dict(archived or ()),
        )
        try:
            records = await self.source.records(unit.root_id)
        except ExportFailed as error:
            if not gone_error(error):
                raise
            prepared.gone = True
            prepared.skipped = "gone from Workflowy: its files stay"
            return prepared
        unit.root_id = root_id_of(records, unit.root_id)
        root, nodes = L.build_tree(records, unit.root_id)
        unit.core = L.ap_of(root.name) or unit.core or root.id.replace("-", "")[:8]
        prepared.root = root
        prepared.nodes = nodes

        room = self._room()
        if unit.kind == "program":
            prog_ans = room.program(f"[ap:{unit.core}]", live=False)
            if not isinstance(prog_ans, dict):
                raise ExportFailed(f"Room.program([ap:{unit.core}]) returned invalid payload")
            if prog_ans.get("ok") is True:
                if _require_export_opt_out(prog_ans["data"], f"[ap:{unit.core}]"):
                    prepared.skipped = "export_opt_out"
                    return prepared
            elif prog_ans.get("code") == "not_found":
                msg = _kind_unrecorded_message(unit.core, "prepare_unit", "no_program")
                self.log(msg)
                prepared.skipped = msg
                return prepared
            else:
                raise ExportFailed(
                    f"Room.program([ap:{unit.core}]) failed: {prog_ans.get('code')}: {prog_ans.get('message')}",
                    code=prog_ans.get("code"),
                )
            kind, missing_code = _room_program_kind(room, unit.core)
            if kind is None:
                msg = _kind_unrecorded_message(unit.core, "prepare_unit", missing_code or "not_recorded")
                self.log(msg)
                prepared.skipped = msg
                return prepared
            quick = kind == "quick"
        elif unit.kind == "dock":
            opted_in = {dock["root_id"] for dock in self.settings.docks}
            if unit.root_id not in opted_in:
                prepared.skipped = "dock not opted in"
                return prepared
            quick = False
        else:
            raise ExportFailed(f"unsupported unit kind for prepare_unit: {unit.kind!r}")

        prepared.quick = quick
        boundaries = self.root_boundaries().excluding(core=unit.core, root_id=root.id)
        self._dirs = None
        existing_folder = self.find_folder(unit)
        prepared.folder_at_prepare = existing_folder
        existing_manifest = self._load_unit_manifest(existing_folder, advertised=existing_folder is not None)
        prepared.existing_manifest = existing_manifest
        if existing_folder is None:
            folder = (L.program_folder(root.created, unit.core, root.name, quick) if unit.kind == "program"
                      else L.dock_folder(unit.core, root.name))
            full = True
            promote_from = None
        elif (unit.kind == "program" and existing_manifest is not None
              and existing_manifest.get("program_profile") == "quick" and not quick):
            promote_from = existing_folder
            folder = L.promoted_folder(existing_folder)
        else:
            promote_from = None
            folder = existing_folder
        prepared.folder = folder
        prepared.promote_from = promote_from
        prepared.full = full
        unit.folder = folder

        # Read HEAD committed files (remapped across a pending promotion) strictly read-only.
        if promote_from:
            committed = {folder + p[len(promote_from):] for p in self.repo.ls_files(promote_from)}
        else:
            committed = set(self.repo.ls_files(folder))

        safe_key = re.sub(r"[^A-Za-z0-9._-]+", "_", unit.core or unit.root_id[:8])
        staged_dir = self.repo.state_dir() / "render" / f"{safe_key}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        staged_dir.mkdir(parents=True, exist_ok=True)
        prepared.staged_dir = staged_dir

        chapters = bool(existing_manifest and existing_manifest.get("layout_mode") == "chapters")
        structural_removed: list[str] = []
        notes: list[str] = []
        keep_preview = set(archived or ()) | {r["path"] for r in prepared.extra_records}
        preview_removed = _absent_removals(existing_manifest, nodes, keep_paths=keep_preview)
        if promote_from:
            preview_removed = [
                folder + p[len(promote_from):] if p.startswith(promote_from + "/") else p
                for p in preview_removed
            ]
        if not chapters and L.holds_unit(root, boundaries):
            chapters, full = True, True  # an independent nested root at any depth keeps its own folder
            if f"{folder}/PROGRAM.md" in committed:
                structural_removed.append(f"{folder}/PROGRAM.md")
        if not chapters:
            data = None
            if L.visible_bytes(root, boundaries) < 2 * self.settings.cap:
                body = await self.source.render(root.id)
                data = L.with_header(L.header(root.id, L.ap_of(root.name), unit.core, root.created, "live"), body)
            if data is not None and len(data) < self.settings.cap:
                self._stage_file(staged_dir, prepared.staged_files, f"{folder}/PROGRAM.md", data)
            else:
                chapters, full = True, True
                if f"{folder}/PROGRAM.md" in committed:
                    structural_removed.append(f"{folder}/PROGRAM.md")
                    notes.append("grew past 256 KiB: a book became chapters")
        prepared.chapters = chapters
        prepared.full = full
        prepared.structural_removed = structural_removed
        prepared.notes = notes
        for rel, raw in (extra_files or {}).items():
            self._stage_file(staged_dir, prepared.staged_files, rel, raw)
        if chapters:
            await self._prepare_chapters(
                prepared, committed, preview_removed, boundaries=boundaries,
                archived=archived or {}, head_folder=promote_from or folder,
            )
        if unit.kind == "program":
            card_note = _room_card_markdown(room, unit.core)
            self._stage_file(
                staged_dir, prepared.staged_files, f"{folder}/CARD.md",
                L.card_text(unit.core, root.title, "quick" if quick else "full",
                            root.created, root.id, card_note),
            )
        return prepared

    async def _prepare_chapters(self, prepared: PreparedUnit, committed: set[str],
                                preview_removed: list[str], *, boundaries: L.RootBoundaries,
                                archived: dict, head_folder: str) -> None:
        unit, root, folder = prepared.unit, prepared.root, prepared.folder
        manifest, promote_from = prepared.existing_manifest, prepared.promote_from
        files_by_ident, dirs_by_ident = {}, {}

        def remap(path: str) -> str:
            return folder + path[len(promote_from):] if promote_from and path.startswith(promote_from + "/") else path

        for rec in (manifest or {}).get("records") or ():
            token = L.ap_of(rec.get("ap_id")) or str(rec.get("node_uuid") or "").replace("-", "")[:8].lower()
            if token:
                files_by_ident[token] = remap(str(rec.get("path") or ""))
        for dock in (manifest or {}).get("docks") or ():
            token = L.ap_of(dock.get("ap_id")) or str(dock.get("node_uuid") or "").replace("-", "")[:8].lower()
            if token:
                dirs_by_ident[token] = remap(str(dock.get("path") or "")).rpartition("/")[2]
        placement = L.place(root, folder, dirs_by_ident, boundaries=boundaries)
        repo_windows = L.windows_path(str(self.repo.path))
        live_files, file_of = set(), {}
        moved_sources: set[str] = set()
        for record_id, (parent, node) in placement.records.items():
            token = L.ident(node.id, node.name)
            current = files_by_ident.get(token)
            if current:
                target = f"{parent}/{current.rpartition('/')[2]}"
                if current != target:
                    prepared.moves.append((current, target))
                    moved_sources.add(current)
                    prepared.notes.append(f"moved inside the program: {current} → {target}")
            else:
                target = f"{parent}/" + L.record_file_name(node.created, node.id, node.name, parent_path=parent,
                                                           repo_windows=repo_windows)
            live_files.add(target)
            file_of[record_id] = target
            state = "frozen" if L.is_frozen(node.name) else "live"
            prepared.manifest_records.append({
                "path": target,
                "node_uuid": node.id,
                "ap_id": anchor_ids.canonical_ap(L.ap_of(node.name)),
                "export_state": state,
                "created_at": L.iso_utc(node.created),
                "archived_to": None,
            })
            body = await L.render_chapter(node, boundaries, self.source)
            self._stage_file(
                prepared.staged_dir, prepared.staged_files, target,
                L.with_header(L.header(node.id, L.ap_of(node.name), unit.core, node.created, state), body),
            )
        artifacts_of = self.artifact_index(folder) or (
            self.artifact_index(head_folder) if head_folder != folder else [])
        present = committed | set(prepared.staged_files)
        removed_preview_set = set(prepared.structural_removed) | set(preview_removed) | moved_sources
        for folder_id, (path, node) in placement.folders.items():
            head_readme = (head_folder + path[len(folder):] + "/README.md") if head_folder != folder else f"{path}/README.md"
            marks = {f"{path}/{rel}": file for rel, file in ARCHIVED_MARK.findall(self.repo.show(head_readme) or "")}
            marks.update(archived or {})
            entries = []
            for child in node.children:
                if child.completed or L.is_boundary_root(child, boundaries):
                    continue
                if child.id in placement.folders:
                    entries.append({"title": child.title, "path": f"{placement.folders[child.id][0][len(path) + 1:]}/README.md",
                                    "folder": True})
                elif child.id in placement.records:
                    entries.append({"title": child.title, "path": file_of[child.id][len(path) + 1:],
                                    "frozen": L.is_frozen(child.name)})
            for file in sorted(f for f in present if f.startswith(path + "/") and f.count("/") == path.count("/") + 1):
                leaf = file.rpartition("/")[2]
                if (leaf in ("README.md", "PROGRAM.md", "CARD.md") or file in live_files
                        or file in removed_preview_set or not leaf.endswith(".md")):
                    continue
                entries.append({"title": leaf[:-3], "path": leaf, "gone": True,
                                "why": f"archived to {marks[file]}" if file in marks else "no longer in Workflowy"})
            note = await self.source.render(node.id, alone=True)
            body = L.index_text(node.title, note, entries, artifacts_of if node is root else [])
            ap = L.ap_of(node.name)
            self._stage_file(
                prepared.staged_dir, prepared.staged_files, f"{path}/README.md",
                L.with_header(L.header(node.id, ap, unit.core, node.created, "live"), body),
            )
            if node is not root:
                prepared.manifest_docks.append({
                    "path": path,
                    "node_uuid": node.id,
                    "ap_id": anchor_ids.canonical_ap(ap),
                    "title": node.title,
                })

    def _manifest_shape(self, manifest: dict) -> dict:
        """A manifest without its timestamp and with dump_manifest's list order: equality of meaning."""
        return {
            **{key: value for key, value in manifest.items()
               if key not in ("updated_at", "records", "docks", "artifacts")},
            "records": sorted((dict(row) for row in manifest.get("records") or []),
                              key=lambda row: str(row.get("path") or "")),
            "docks": sorted((dict(row) for row in manifest.get("docks") or []),
                            key=lambda row: str(row.get("path") or "")),
            "artifacts": sorted(({**row, "files": sorted(row.get("files") or [])}
                                 for row in manifest.get("artifacts") or []),
                                key=lambda row: str(row.get("ident") or "")),
        }

    # @beacon[
    #   id=oc-export@publish_manifests,
    #   slice_labels=opc-export,opc-html-report,
    #   kind=ast,
    #   comment=Publish the unit and root manifests under writer.lock using the closed 6-field record shape (path, node_uuid, ap_id, export_state, created_at, archived_to). Carry identifier-named HTML report inventories from committed HEAD only; other artifacts come from this unit apply.,
    # ]
    def publish_manifests(self, prepared: PreparedUnit, folder: str, removed, artifacts) -> list[str]:
        """Write this unit's manifest and the root index inside the caller's writer.lock; return both paths to stage."""
        unit, root = prepared.unit, prepared.root
        if prepared.folder_at_prepare is None:
            existing = None
        else:
            existing = self._load_unit_manifest(folder, advertised=True)
        ap = L.ap_of(root.name)
        core = ap or root.id.replace("-", "")[:8].lower()
        record_keys = ("path", "node_uuid", "ap_id", "export_state", "created_at", "archived_to")
        live_records = [{k: record.get(k) for k in record_keys} for record in prepared.manifest_records]
        live_paths = {record["path"] for record in live_records}
        extra_paths = {record["path"] for record in prepared.extra_records}
        dropped = set(removed or ()) | {src for src, _ in prepared.moves}
        records = live_records + [{k: record.get(k) for k in record_keys} for record in prepared.extra_records]
        for record in (existing or {}).get("records") or ():
            path = str(record.get("path") or "")
            if path in live_paths or path in extra_paths or path in dropped:
                continue
            carried = {k: record.get(k) for k in record_keys}
            if path in prepared.archived_marks:
                carried["archived_to"] = prepared.archived_marks[path]
            records.append(carried)
        for record in records:
            if record.get("path") in prepared.archived_marks:
                record["archived_to"] = prepared.archived_marks[record["path"]]
        live_docks = [dict(dock) for dock in prepared.manifest_docks]
        live_dock_paths = {dock["path"] for dock in live_docks}
        docks = live_docks + [dict(dock) for dock in (existing or {}).get("docks") or ()
                              if str(dock.get("path") or "") not in live_dock_paths]
        prefix = f"{folder}/artifacts/"
        by_ident: dict[str, list[str]] = {}
        committed_reports = [path for path in self.repo.ls_files(prefix)
                             if ARTIFACT_IDENT.fullmatch(path[len(prefix):].partition("/")[0])
                             and not path.endswith(".nexus-tmp")]
        for path in sorted(set(artifacts or ()) | set(committed_reports)):
            if str(path).startswith(prefix):
                rest = str(path)[len(prefix):].split("/")
                if len(rest) >= 2:
                    by_ident.setdefault(rest[0], []).append("/".join(rest[1:]))
        unit_artifacts = [{"ident": ident, "rel_dir": f"artifacts/{ident}",
                           "repo_dir": f"{folder}/artifacts/{ident}", "files": sorted(names),
                           "has_lead": "lead.json" in names}
                          for ident, names in sorted(by_ident.items())]
        chaptered = bool(prepared.chapters)
        unit_manifest = {
            "schema": M.UNIT_SCHEMA,
            "unit_id": anchor_ids.canonical_ap(ap) if ap else None,
            "unit_core": core,
            "node_uuid": root.id,
            "unit_kind": unit.kind,
            "program_profile": ("quick" if prepared.quick else "full") if unit.kind == "program" else None,
            "layout_mode": "chapters" if chaptered else "book",
            "folder": folder,
            "title": root.title,
            "created_at": L.iso_utc(root.created),
            "created_day_ny": f"{L.eastern(root.created):%Y-%m-%d}",
            "updated_at": L.iso_utc(self.clock()),
            "card_path": f"{folder}/CARD.md" if unit.kind == "program" else None,
            "book_path": None if chaptered else f"{folder}/PROGRAM.md",
            "index_path": f"{folder}/README.md" if chaptered else None,
            "records": records,
            "docks": docks,
            "artifacts": unit_artifacts,
        }
        if existing is not None and self._manifest_shape(existing) == self._manifest_shape(unit_manifest):
            unit_manifest["updated_at"] = existing.get("updated_at") or unit_manifest["updated_at"]
        index = self._load_index()
        M.upsert_index_entry(index, unit_manifest, updated_at=unit_manifest["updated_at"])
        idents = set()
        for artifact in unit_artifacts:
            idents.add(artifact["ident"])
            M.upsert_artifact_entry(index, artifact["ident"], artifact["repo_dir"], unit_core=core,
                                    updated_at=unit_manifest["updated_at"])
        for ident, entry in list((index.get("artifacts") or {}).items()):
            if (entry or {}).get("unit_core") == core and ident not in idents:
                index["artifacts"].pop(ident, None)
        M.atomic_write_manifest(self.repo, f"{folder}/manifest.json", unit_manifest)
        M.atomic_write_manifest(self.repo, "manifest.json", index)
        return [f"{folder}/manifest.json", "manifest.json"]

    def _publish_earlier_manifests(self, folder: str, extra_records: list[dict], archive: str) -> None:
        """The typed `not_found` fallback's manifests: archived pages join the unit's records with their destination."""
        unit_manifest = self._load_unit_manifest(folder, advertised=True)
        if unit_manifest is None:
            return
        record_keys = ("path", "node_uuid", "ap_id", "export_state", "created_at", "archived_to")
        paths = {record["path"] for record in extra_records}
        records = [{k: record.get(k) for k in record_keys} for record in unit_manifest.get("records") or ()
                   if record.get("path") not in paths]
        records.extend({**{k: record.get(k) for k in record_keys}, "archived_to": archive} for record in extra_records)
        unit_manifest["records"] = records
        unit_manifest["updated_at"] = L.iso_utc(self.clock())
        index = self._load_index()
        M.upsert_index_entry(index, unit_manifest, updated_at=unit_manifest["updated_at"])
        M.atomic_write_manifest(self.repo, f"{folder}/manifest.json", unit_manifest)
        M.atomic_write_manifest(self.repo, "manifest.json", index)
        self.repo.add([f"{folder}/manifest.json", "manifest.json"])

    def apply_unit(self, prepared: PreparedUnit, out: Outcome) -> str:
        """Apply one complete error-free prepared unit under Repo.bulk() writer.lock; returns 'ok' or 'reprepare'."""
        with self.repo.bulk():
            apply_started = time.perf_counter()
            self.repo.ensure_ref_lock_timeouts()
            self._dirs = None
            current_folder = self.find_folder(prepared.unit)
            if current_folder != prepared.folder_at_prepare:
                return "reprepare"
            try:
                if self.repo.staged():
                    self.repo.reset_index()
                if prepared.promote_from:
                    self.promote(prepared.unit, prepared.promote_from, out)
                folder = prepared.folder
                head_committed = set(self.repo.ls_files(folder))
                removed = [p for p in prepared.structural_removed if p in head_committed]
                if not prepared.gone and prepared.chapters:
                    unit_manifest = self._load_unit_manifest(folder, advertised=prepared.folder_at_prepare is not None)
                    keep = (set(prepared.staged_files) | set(prepared.archived_marks)
                            | {r["path"] for r in prepared.extra_records})
                    removed += [p for p in _absent_removals(unit_manifest, prepared.nodes, keep_paths=keep)
                                if p in head_committed]
                for src, dst in prepared.moves:
                    if src in head_committed:
                        self.repo.move(src, dst)
                written: list[str] = []
                for rel, staged_path in prepared.staged_files.items():
                    self.repo.write(rel, staged_path.read_bytes())
                    written.append(rel)
                artifacts, skipped = self.artifacts(folder)
                notes = list(prepared.notes) + [
                    f"not committed, over 5 MB (keep it in the Library, with a pointer here): {s}" for s in skipped]
                out.files = len(written)
                self.repo.add(sorted(set(written + artifacts)))
                self.repo.remove(sorted(set(removed)))
                self.repo.add(sorted(self.publish_manifests(prepared, folder, removed, artifacts)))
                if self.repo.staged() or prepared.leaving:
                    changes = self.repo.staged_names()
                    out.changed = len(changes)
                    message = self.message(prepared.unit, prepared.root, changes, prepared.reason,
                                           notes, leaving=prepared.leaving)
                    out.commit = self.repo.commit(message, allow_empty=bool(prepared.leaving))
                    out.commits += 1
                    out.lines = changes
                self.remember(prepared.unit)
                self._record_apply_time(time.perf_counter() - apply_started)
                self._drain_under_writer()
                return "ok"
            except BaseException:
                with contextlib.suppress(GitError):
                    self.repo.reset_index()
                raise
            finally:
                self._dirs = None

    # @beacon[
    #   id=oc-export@export_unit,
    #   slice_labels=opc-export,
    #   kind=ast,
    #   comment=One program or opted-in Dock brought up to date in two phases: prepare_unit (outside writer.lock: Room reads, daemon reads, RootBoundaries/render_chapter staged under .git/nexus-export/render/<unit>/) then apply_unit (under Repo.bulk() writer.lock: reconcile folder from root manifest, re-prepare once if moved, apply fail-closed absence removals on unfrozen unarchived missing records, publish unit and root manifests, commit, drain pending requests). A prepare failure does not enter apply_unit; a later failure can retain prior commits.,
    # ]
    async def export_unit(self, unit: Unit, *, reason: str, full: bool = True,
                          extra_written=(), extra_files: dict[str, bytes] | None = None,
                          extra_records: list[dict] | None = None,
                          archived=None, leaving: dict | None = None) -> Outcome:
        """Bring one unit up to date via Prepare (no writer) -> Apply (writer.lock).

        Failure is recorded in the outcome without rolling back preceding commits.
        """
        started = time.perf_counter()
        out = Outcome(unit=unit.core or unit.root_id[:8])
        staged_dirs: list[Path] = []
        merged_extra = dict(extra_files or {})
        for rel in extra_written or ():
            if rel not in merged_extra:
                full_path = self.repo.path / rel
                if full_path.is_file():
                    merged_extra[rel] = full_path.read_bytes()
        try:
            for attempt in range(2):
                prepared = await self.prepare_unit(
                    unit, reason=reason, full=full, extra_files=merged_extra,
                    extra_records=extra_records, archived=archived, leaving=leaving,
                )
                if prepared.staged_dir is not None:
                    staged_dirs.append(prepared.staged_dir)
                out.unit = unit.core or out.unit
                out.folder = prepared.folder
                if prepared.gone:
                    out.skipped = prepared.skipped
                    self.forget(unit)
                    return out
                if prepared.skipped:
                    out.skipped = prepared.skipped
                    return out
                status = self.apply_unit(prepared, out)
                if status == "ok":
                    return out
                if attempt == 1:
                    raise ExportFailed(f"{out.unit}: folder moved at HEAD twice during apply")
            return out
        except Exception as error:  # noqa: BLE001 — record failure; prior promotion or content commits remain
            out.error = f"{type(error).__name__}: {str(error)[:300]}"
            out.error_code = tool_error_code(error)
            return out
        finally:
            for sdir in staged_dirs:
                shutil.rmtree(sdir, ignore_errors=True)
            out.seconds = round(time.perf_counter() - started, 2)
            self._dirs = None

    def put(self, rel: str, data: bytes, written: list) -> None:
        self.repo.write(rel, data)
        written.append(rel)

    # @beacon[
    #   id=oc-export@promote,
    #   slice_labels=opc-export,
    #   kind=ast,
    #   comment=The one promotion move out of quick/ as a rename-only commit inside apply_unit's writer hold, carrying the two manifests changed with it (folder, program_profile 'full', and every card/book/index/record/dock/artifact path remapped).,
    # ]
    def promote(self, unit: Unit, folder: str, out: Outcome) -> str:
        """The one move: out of quick/, as a commit that only moves (Git sees renames, byte for byte) plus manifests."""
        new = L.promoted_folder(folder)

        def remap(path: str | None) -> str | None:
            return new + str(path)[len(folder):] if path and str(path).startswith(folder + "/") else path

        if self.repo.staged():
            self.repo.reset_index()
        self.repo.move(folder, new)
        unit_manifest = M.load_unit_manifest(self.repo, new)
        unit_manifest["folder"] = new
        unit_manifest["program_profile"] = "full"
        for key in ("card_path", "book_path", "index_path"):
            unit_manifest[key] = remap(unit_manifest.get(key))
        for record in unit_manifest.get("records") or ():
            record["path"] = remap(record.get("path"))
        for dock in unit_manifest.get("docks") or ():
            dock["path"] = remap(dock.get("path"))
        for artifact in unit_manifest.get("artifacts") or ():
            artifact["repo_dir"] = remap(artifact.get("repo_dir"))
        unit_manifest["updated_at"] = L.iso_utc(self.clock())
        M.atomic_write_manifest(self.repo, f"{new}/manifest.json", unit_manifest)
        index = self._load_index()
        M.upsert_index_entry(index, unit_manifest, updated_at=unit_manifest["updated_at"])
        for entry in (index.get("artifacts") or {}).values():
            if entry and str(entry.get("repo_dir") or "").startswith(folder + "/"):
                entry["repo_dir"] = new + str(entry["repo_dir"])[len(folder):]
        M.atomic_write_manifest(self.repo, "manifest.json", index)
        self.repo.add([f"{new}/manifest.json", "manifest.json"])
        message = (f"{unit.core} · promoted · moved out of quick/\n\nMoved-From: {folder}\nMoved-To: {new}\n"
                   "Reason: promoted to the full procedure (a commit of renames only)\n")
        out.commit = self.repo.commit(message)
        out.commits += 1
        self._dirs = None
        return new

    # @beacon[
    #   id=oc-export@artifact_index,
    #   slice_labels=opc-export,opc-html-report,
    #   kind=ast,
    #   comment=List ordinary working artifacts and optionally committed HTML report paths for unit indexes. Prune every identifier-named report directory before walking files; report paths come only from HEAD and survive missing or dirty working files.,
    # ]
    def artifact_index(self, folder: str, *, include_reports: bool = True) -> list[str]:
        """Unit-relative artifact paths: ordinary files on disk, HTML reports only from committed HEAD."""
        base = self.repo.path / folder / "artifacts"
        prefix = f"{folder}/artifacts/"
        found = set()
        if include_reports:
            found.update(path[len(folder) + 1:] for path in self.repo.ls_files(prefix)
                         if ARTIFACT_IDENT.fullmatch(path[len(prefix):].partition("/")[0])
                         and not path.endswith(".nexus-tmp"))
        if not base.is_dir():
            return sorted(found)
        for dirpath, dirs, filenames in os.walk(base):
            if Path(dirpath) == base:
                dirs[:] = [name for name in dirs if not ARTIFACT_IDENT.fullmatch(name)]
            for name in filenames:
                if not name.endswith(".nexus-tmp"):
                    found.add(str(Path(dirpath, name).relative_to(self.repo.path / folder)).replace(os.sep, "/"))
        return sorted(found)

    # @beacon[
    #   id=oc-export@artifacts,
    #   slice_labels=opc-export,opc-html-report,
    #   kind=ast,
    #   comment=Select ordinary artifact files for bulk unit staging with the existing 5 MB limit. Identifier-named HTML report directories are never selected whether unlanded or already landed; commit_artifact owns their content commits.,
    # ]
    def artifacts(self, folder: str) -> tuple[list[str], list[str]]:
        """Bulk-stage ordinary artifacts up to 5 MB; report folders are committed only by commit_artifact."""
        keep, skipped = [], []
        for rel in self.artifact_index(folder, include_reports=False):
            full = self.repo.path / folder / rel
            (skipped if full.stat().st_size > L.ARTIFACT_LIMIT else keep).append(f"{folder}/{rel}")
        return keep, skipped

    def message(self, unit, root, changes, reason, notes, *, leaving=None) -> str:
        kinds = {"A": 0, "M": 0, "D": 0, "R": 0}
        for line in changes:
            kinds[line[:1]] = kinds.get(line[:1], 0) + 1
        content_changes = [line for line in changes if not M.is_manifest_path(line.partition("\t")[2])]
        only_card = len(content_changes) == 1 and content_changes[0].endswith("/CARD.md")
        title = L.short_title(root.name)[:60]
        if only_card:
            what = "card"
        else:
            parts = [f"{n} {w}" for n, w in ((kinds["A"], "new"), (kinds["M"], "changed"), (kinds["D"], "removed"),
                                              (kinds["R"], "moved")) if n]
            what = ", ".join(parts) or "updated"
        if leaving:
            what = leaving.get("subject") or "leaves Workflowy"
        body = [f"{unit.core} · {title} · {what}", ""]
        for line in changes[:30]:
            status, _, path = line.partition("\t")
            body.append(f"{status[:1].lower()}  {path.replace(chr(9), ' → ')}")
        if len(changes) > 30:
            body.append(f"…  and {len(changes) - 30} more")
        body += [f"leaving  {line}" for line in (leaving or {}).get("lines") or ()]
        body += [""] + [f"Note: {n}" for n in notes] + [f"Reason: {reason}"]
        if leaving:
            body.append(f"Archive: {leaving.get('archive') or 'leaving Workflowy for an archive file'}")
        return "\n".join(body) + "\n"

    # ------------------------------------------------------------------ the timer's tick & nightly sweep
    # @beacon[
    #   id=oc-export@tick,
    #   slice_labels=opc-export,
    #   kind=ast,
    #   comment=One scheduled run holding only run.lock: drains pending foreground requests, selects units from exportable_units() (non-export_opt_out Room.programs() union Settings.docks), exports each via Prepare (outside writer) then Apply (under Repo.bulk()), and records last_tick.,
    # ]
    async def tick(self, reason: str = "export run") -> list[Outcome]:
        self.drain_pending()
        units = self.exportable_units()
        outcomes = [await self.export_unit(unit, reason=reason, full=True) for unit in units]
        self.save_state(last_tick=self.clock())
        return outcomes

    async def discover(self) -> list[Unit]:
        """Every exportable unit: non-export_opt_out Room programs union declared Settings.docks."""
        return self.exportable_units()

    # @beacon[
    #   id=oc-export@sweep,
    #   slice_labels=opc-export,
    #   kind=ast,
    #   comment=The nightly sweep (first run at or after 03:00 Eastern, or run --sweep), under run.lock: exports exportable_units() unit by unit (releasing writer.lock between units), rebuilds STARRED.md from Room.marks, updates sweep state, and marks housekeeping due so cmd_run runs git gc at idle priority AFTER releasing run.lock.,
    # ]
    async def sweep(self, reason: str = "nightly sweep", only: list[Unit] | None = None) -> list[Outcome]:
        self.drain_pending()
        units = only if only is not None else await self.discover()
        outcomes = [await self.export_unit(unit, reason=reason, full=True) for unit in units]
        if only is None:
            outcomes.append(self.write_starred())
            self._housekeeping_due = True
            now = self.clock()
            self.save_state(last_tick=now, last_sweep=now, last_sweep_day=f"{L.eastern(now):%Y-%m-%d}")
        return outcomes

    def write_starred(self) -> Outcome:
        """Prepare STARRED.md from Room.marks outside writer.lock (under run.lock), then apply under Repo.bulk()."""
        out = Outcome(unit="STARRED.md")
        staged_dir = None
        try:
            room = self._room()
            stars = _room_marked_program_cores(room, "star")
            pins = _room_marked_program_cores(room, "showcase")
            rows = []
            self._dirs = None
            index = self._load_index()
            for core in stars | pins:
                entry = (index.get("units") or {}).get(core)
                if not entry or entry.get("unit_kind") != "program":
                    continue
                rows.append({"core": core, "folder": entry.get("folder"), "starred": core in stars,
                             "pinned": core in pins, "date": entry.get("created_day_ny"),
                             "title": entry.get("title")})
            rows.sort(key=lambda r: (r["date"], r["core"]), reverse=True)
            data = L.starred_text(rows).encode("utf-8")
            staged_dir = self.repo.state_dir() / "render" / f"STARRED-{os.getpid()}-{uuid.uuid4().hex[:6]}"
            staged_dir.mkdir(parents=True, exist_ok=True)
            staged_file = staged_dir / "STARRED.md"
            staged_file.write_bytes(data)
            with self.repo.bulk():
                apply_started = time.perf_counter()
                self.repo.ensure_ref_lock_timeouts()
                if self.repo.staged():
                    self.repo.reset_index()
                try:
                    self.repo.write("STARRED.md", staged_file.read_bytes())
                    self.repo.add(["STARRED.md"])
                    if self.repo.staged():
                        out.commit = self.repo.commit(
                            f"nexus-data · STARRED.md · {len(rows)} programs\n\nReason: nightly sweep\n")
                        out.commits = 1
                except BaseException:
                    with contextlib.suppress(GitError):
                        self.repo.reset_index()
                    raise
                self._record_apply_time(time.perf_counter() - apply_started)
                self._drain_under_writer()
        except Exception as error:  # noqa: BLE001
            out.error = f"{type(error).__name__}: {str(error)[:200]}"
        finally:
            if staged_dir is not None:
                shutil.rmtree(staged_dir, ignore_errors=True)
            self._dirs = None
        return out

    def sweep_due(self) -> bool:
        now = L.eastern(self.clock())
        return now.hour >= SWEEP_HOUR and self.state().get("last_sweep_day") != f"{now:%Y-%m-%d}"

    # ------------------------------------------------------------------ dock opt-in acts
    async def dock_add(self, handle: str, *, settings_file: Path | None = None) -> tuple[dict[str, str], Outcome]:
        """Verify live Anchor Dock (and not a Room program) via one read, record in export.json, and export it."""
        records = await self.source.records(handle)
        root_id = root_id_of(records, handle)
        root, _ = L.build_tree(records, root_id)
        if not L.is_dock(root.name):
            raise ExportFailed(f"{handle} is not an Anchor Dock", code="not_a_dock")
        ap = L.ap_of(root.name)
        if ap is not None:
            ans = self._room().program(f"[ap:{ap}]", live=False)
            if isinstance(ans, dict) and ans.get("ok") is True:
                raise ExportFailed(f"[ap:{ap}] is a Room program, not a standalone Dock", code="is_a_program")
            if not isinstance(ans, dict) or ans.get("code") != "not_found":
                code = ans.get("code") if isinstance(ans, dict) else None
                msg = ans.get("message") if isinstance(ans, dict) else str(ans)
                raise ExportFailed(f"Room.program([ap:{ap}]) failed: {code}: {msg}", code=code)
        core = ap or root.id.replace("-", "")[:8].lower()
        entry = {"core": core, "root_id": root.id}
        self.settings.docks = [d for d in self.settings.docks if d["root_id"] != root.id] + [entry]
        save_settings(self.settings, settings_file)
        outcome = await self.export_unit(Unit("dock", root.id, core), reason=f"dock add {handle}", full=True)
        if outcome.error:
            raise ExportFailed(outcome.error, code=outcome.error_code)
        return entry, outcome

    # ------------------------------------------------------------------ now, the checkpoint, and dir
    # @beacon[
    #   id=oc-export@now,
    #   slice_labels=opc-export,
    #   kind=ast,
    #   comment=oc.sh export now HANDLE --reason and the archive checkpoint: select the innermost enclosing Room program or Settings.docks Dock; an opted-out innermost program selects nothing. With no enclosing unit select eligible units beneath the handle including cut-ledger earlier-record Docks. leaving=True adds an Archive line even when nothing changed; any failed outcome raises ExportFailed.,
    # ]
    async def now(self, handle: str, reason: str, *, leaving: bool = False, archive: str | None = None) -> list[Outcome]:
        """Checkpoint units_for's innermost enclosing selection, or its unenclosed descendant selection.

        An opted-out innermost program selects nothing. Unenclosed descendants include cut-ledger
        earlier-record Docks; their archive destination is carried into the leaving commit.
        """
        units = await self.units_for(handle)
        outcomes = []
        for unit in units:
            if unit.kind == "earlier":
                if archive:  # the file this delete names wins over the cut receipt's first file
                    unit.archive = archive
                outcomes.append(await self.export_earlier(unit, reason=f"now: {reason}"))
                continue
            gone = {"subject": "leaves Workflowy", "archive": archive} if leaving else None
            outcomes.append(await self.export_unit(unit, reason=f"now: {reason}", full=True, leaving=gone))
        failed = [o for o in outcomes if o.error]
        if failed:
            raise ExportFailed("; ".join(f"{o.unit}: {o.error}" for o in failed))
        return outcomes

    async def units_for(self, handle: str) -> list[Unit]:
        """Innermost Room program or Settings.docks Dock holding handle (stopping immediately on export_opt_out),
        else exportable units and cut-ledger earlier-record Docks at or beneath it."""
        rows = await self.source.ancestors(handle)
        chain = [r for r in rows if r.get("id")]
        if not chain:
            raise ExportFailed(f"{handle}: not found", code="not_found")
        programs = _room_all_programs(self._room())
        docks_by_id = {dock["root_id"]: dock["core"] for dock in self.settings.docks}
        for row in reversed(chain):
            ap = L.ap_of(row.get("name"))
            if ap is not None and ap in programs:
                if _require_export_opt_out(programs[ap], f"[ap:{ap}]"):
                    return []
                return [Unit("program", row["id"], ap)]
            if row["id"] in docks_by_id:
                return [Unit("dock", row["id"], docks_by_id[row["id"]])]
        records = await self.source.records(chain[-1]["id"])
        cuts = _cut_ledger_docks(self.cut_ledger_path)
        exportable_cores = {
            core for core, row in programs.items()
            if not _require_export_opt_out(row, f"[ap:{core}]")
        }
        found: list[Unit] = []
        for row in records:
            ap = L.ap_of(row.get("name"))
            if ap is not None and ap in exportable_cores:
                found.append(Unit("program", row["id"], ap))
            elif row["id"] in docks_by_id:
                found.append(Unit("dock", row["id"], docks_by_id[row["id"]]))
            else:
                earlier = _cut_earlier_unit(row, cuts)
                if earlier is not None:
                    found.append(earlier)
        return found

    # @beacon[
    #   id=oc-export@export_earlier,
    #   slice_labels=opc-export,
    #   kind=ast,
    #   comment=The checkpoint for a cut-ledger earlier-record Dock about to be archived: renders every page outside writer.lock, then applies into the program's folder under Repo.bulk() (a page's file is found by the unit manifest, README marks archived, the manifest records archived_to; one commit with an Archive line). The result.error_code == not_found branch commits pages alone under Repo.bulk() and carries them into both manifests. Failure returns an error outcome without rolling back preceding commits.,
    # ]
    async def export_earlier(self, unit: Unit, *, reason: str) -> Outcome:
        """Checkpoint earlier-record pages, recording failure without rolling back preceding commits."""
        started = time.perf_counter()
        out = Outcome(unit=f"{unit.core} (earlier record)")
        try:
            records = await self.source.records(unit.root_id)
            dock, _ = L.build_tree(records, unit.root_id)
            program = Unit("program", unit.program_root, unit.core)
            self._dirs = None
            folder = self.find_folder(program)
            if folder is None:
                first = await self.export_unit(program, reason=reason, full=True)
                if first.error:
                    raise ExportFailed(f"its program {unit.core} could not be exported first: {first.error}")
                out.commits += first.commits
                folder = first.folder
            unit_manifest = self._load_unit_manifest(folder, advertised=True) or {}
            by_ident = {}
            for record in unit_manifest.get("records") or ():
                token = L.ap_of(record.get("ap_id")) or str(record.get("node_uuid") or "").replace("-", "")[:8].lower()
                if token:
                    by_ident[token] = str(record.get("path") or "")
            working = next((str(dock_entry.get("path")) for dock_entry in unit_manifest.get("docks") or ()
                            if str(dock_entry.get("title") or "").strip().lower() == EARLIER_WORKING.lower()), None)
            pages = []
            for child in dock.children:
                if child.title.strip() == EARLIER_WORKING:
                    pages += [(page, working or folder) for page in child.children]
                else:
                    pages.append((child, folder))
            repo_windows = L.windows_path(str(self.repo.path))
            extra_files: dict[str, bytes] = {}
            extra_records: list[dict] = []
            lines = []
            for page, place_in in pages:
                target = by_ident.get(L.ident(page.id, page.name)) or f"{place_in}/" + L.record_file_name(
                    page.created, page.id, page.name, parent_path=place_in, repo_windows=repo_windows)
                body = await self.source.render(page.id)
                state = "frozen" if L.is_frozen(page.name) else "live"
                extra_files[target] = L.with_header(
                    L.header(page.id, L.ap_of(page.name), unit.core, page.created, state), body)
                extra_records.append({
                    "path": target,
                    "node_uuid": page.id,
                    "ap_id": anchor_ids.canonical_ap(L.ap_of(page.name)),
                    "export_state": state,
                    "created_at": L.iso_utc(page.created),
                    "archived_to": None,
                })
                lines.append(target)
            archive = unit.archive or "an archive file"
            label = unit.cut_name or "earlier record"
            leaving = {
                "subject": f"{label} · {len(pages)} page{'s' if len(pages) != 1 else ''} archived to {archive}",
                "archive": archive,
                "lines": lines,
            }
            program.folder = folder
            result = await self.export_unit(program, reason=reason,
                                            extra_files=extra_files, extra_records=extra_records,
                                            archived={p: archive for p in lines}, leaving=leaving)
            if result.error and result.error_code == "not_found":
                with self.repo.bulk():
                    apply_started = time.perf_counter()
                    self.repo.ensure_ref_lock_timeouts()
                    if self.repo.staged():
                        self.repo.reset_index()
                    try:
                        written_paths = sorted(extra_files)
                        for rel in written_paths:
                            self.repo.write(rel, extra_files[rel])
                        self.repo.add(written_paths)  # the program itself is gone: commit the pages alone
                        self._publish_earlier_manifests(folder, extra_records, archive)
                        result = Outcome(unit=unit.core, folder=folder)
                        result.commit = self.repo.commit(
                            f"{unit.core} · {leaving['subject']}\n\n"
                            + "".join(f"leaving  {p}\n" for p in lines)
                            + f"\nReason: {reason}\nArchive: {archive}\n",
                            allow_empty=True,
                        )
                        result.commits = 1
                    except BaseException:
                        with contextlib.suppress(GitError):
                            self.repo.reset_index()
                        raise
                    self._record_apply_time(time.perf_counter() - apply_started)
                    self._drain_under_writer()
            if result.error:
                raise ExportFailed(result.error, code=result.error_code)
            out.folder, out.commit = folder, result.commit
            out.commits += result.commits
            out.changed, out.files, out.lines = result.changed, len(extra_files), result.lines
            return out
        except Exception as error:  # noqa: BLE001 — record failure; prior commits are not rolled back
            out.error = f"{type(error).__name__}: {str(error)[:300]}"
            out.error_code = tool_error_code(error)
            return out
        finally:
            out.seconds = round(time.perf_counter() - started, 2)
            self._dirs = None

    # @beacon[
    #   id=oc-export@folder_for,
    #   slice_labels=opc-export,opc-html-report,
    #   kind=ast,
    #   comment=oc.sh export dir path: checks Room.report + report_taxonomy.resolve_repo/resolve_artifact_folder first (O(1) across nexus-data and declared [repos], zero daemon call on AP handle or token), then legacy artifact_dir, then non-report unit ancestor walk over Room programs and Settings.docks. Nothing is committed here; commit_artifact commits report folders through html land.,
    # ]
    async def folder_for(self, handle: str, *, token: str | None = None) -> Path:
        """oc.sh export dir: resolve tracked reports via Room.report + report_taxonomy first, else legacy/unit folder."""
        room = self._room()
        if token is not None:
            tracked = _tracked_report_dir(room, token, settings=self.settings, taxonomy=self.taxonomy)
            if tracked is not None:
                return tracked
            if (found := artifact_dir(self.repo.path, token)) is not None:
                return found
        else:
            handle_core = L.ap_of(handle)
            if handle_core is not None and ARTIFACT_IDENT.fullmatch(handle_core):
                tracked = _tracked_report_dir(room, handle_core, settings=self.settings, taxonomy=self.taxonomy)
                if tracked is not None:
                    return tracked
        rows = [r for r in await self.source.ancestors(handle) if r.get("id")]
        if not rows:
            raise ExportFailed(f"{handle}: not found", code="not_found")
        target = rows[-1]
        if token is None:
            token = L.ap_of(target.get("name")) or target["id"].replace("-", "")[:8]
            if ARTIFACT_IDENT.fullmatch(token):
                tracked = _tracked_report_dir(room, token, settings=self.settings, taxonomy=self.taxonomy)
                if tracked is not None:
                    return tracked
                if (found := artifact_dir(self.repo.path, token)) is not None:
                    return found
        programs = _room_all_programs(room)
        docks_by_id = {dock["root_id"]: dock["core"] for dock in self.settings.docks}
        for row in reversed(rows):
            ap = L.ap_of(row.get("name"))
            if ap is not None and ap in programs:
                if _require_export_opt_out(programs[ap], f"[ap:{ap}]"):
                    break  # opted-out innermost program stops immediately -> standalone reports/YYYY/MM/<token>
                unit = Unit("program", row["id"], ap)
                folder = self.find_folder(unit)
                if folder is None:
                    prog_kind, missing_code = _room_program_kind(room, ap)
                    if prog_kind is None:
                        raise ExportFailed(
                            _kind_unrecorded_message(ap, "folder_for", missing_code or "not_recorded"),
                            code=missing_code or "not_recorded",
                        )
                    records = await self.source.records(row["id"])
                    root, _ = L.build_tree(records, row["id"])
                    folder = L.program_folder(root.created, ap, root.name, prog_kind == "quick")
                path = self.repo.path / folder / "artifacts" / token
                path.mkdir(parents=True, exist_ok=True)
                return path
            if row["id"] in docks_by_id:
                core = docks_by_id[row["id"]]
                unit = Unit("dock", row["id"], core)
                folder = self.find_folder(unit)
                if folder is None:
                    records = await self.source.records(row["id"])
                    root, _ = L.build_tree(records, row["id"])
                    folder = L.dock_folder(core, root.name)
                path = self.repo.path / folder / "artifacts" / token
                path.mkdir(parents=True, exist_ok=True)
                return path
        day = L.eastern(self.clock())
        path = self.repo.path / "reports" / f"{day:%Y}" / f"{day:%m}" / token
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _publish_artifact_manifests(self, rel: Path, paths: list[str]) -> None:
        """Carry one artifact folder into its unit's manifest and the root index (inside the caller's writer.lock)."""
        ident = rel.name
        prefix = rel.as_posix().rstrip("/") + "/"
        rel_files = sorted(path[len(prefix):] for path in paths if path.startswith(prefix))
        index = self._load_index()
        unit_core = M.unit_ident_for_path(index, rel.as_posix())
        if unit_core:
            folder = str(((index.get("units") or {}).get(unit_core) or {}).get("folder") or "")
            unit_manifest = self._load_unit_manifest(folder, advertised=True)
            if unit_manifest is None:
                raise M.ManifestMissingError(f"the root manifest names no folder for {unit_core}.")
            artifacts = [artifact for artifact in unit_manifest.get("artifacts") or ()
                         if artifact.get("ident") != ident]
            if rel_files:
                artifacts.append({"ident": ident, "rel_dir": f"artifacts/{ident}", "repo_dir": rel.as_posix(),
                                  "files": rel_files, "has_lead": "lead.json" in rel_files})
            unit_manifest["artifacts"] = artifacts
            unit_manifest["updated_at"] = L.iso_utc(self.clock())
            M.atomic_write_manifest(self.repo, f"{folder}/manifest.json", unit_manifest)
            if rel_files:
                M.upsert_artifact_entry(index, ident, rel.as_posix(), unit_core=unit_core,
                                        updated_at=unit_manifest["updated_at"])
            else:
                (index.get("artifacts") or {}).pop(ident, None)
            M.atomic_write_manifest(self.repo, "manifest.json", index)
            self.repo.add([f"{folder}/manifest.json", "manifest.json"])
            return
        if rel_files:
            M.upsert_artifact_entry(index, ident, rel.as_posix(), unit_core=None)
        else:
            (index.get("artifacts") or {}).pop(ident, None)
        if M.atomic_write_manifest(self.repo, "manifest.json", index):
            self.repo.add(["manifest.json"])

    # @beacon[
    #   id=oc-export@commit_artifact,
    #   slice_labels=opc-export,opc-html-report,
    #   kind=ast,
    #   comment=Commit one artifact folder matching L.artifact_globs (incl. Option C-lite reports/programs/<folder>/<YYYYMM>/<ID> and reports/standalone/<YYYYMM>/<ID>) under the caller's writer lock, upserting root manifest.json (unit_core=None for reports/) and <unit>/manifest.json for legacy unit artifacts. Request-driven commits carry Request: <id>; nothing staged -> None.,
    # ]
    def commit_artifact(self, folder: Path, *, title: str, reason: str,
                        request_id: str | None = None) -> str | None:
        """One artifact folder (a report's, named by its identifier), committed now under writer.lock."""
        folder = Path(folder)
        try:
            rel = folder.resolve().relative_to(self.repo.path.resolve())
        except ValueError:
            raise ValueError(f"{folder} is not inside {self.repo.path}") from None
        ident, parts = rel.name, rel.parts
        if not ARTIFACT_IDENT.fullmatch(ident) or not any(
                len(pattern.split("/")) == len(parts) and all(fnmatch.fnmatchcase(part, glob) for part, glob
                                                              in zip(parts, pattern.split("/")))
                for pattern in L.artifact_globs(ident)):
            raise ValueError(f"{rel.as_posix()} is not an artifact folder named by its identifier")
        paths = []
        for dirpath, _, filenames in os.walk(folder):
            for name in filenames:
                full = Path(dirpath, name)
                if not name.endswith(".nexus-tmp") and full.stat().st_size <= L.ARTIFACT_LIMIT:
                    paths.append((rel / full.relative_to(folder)).as_posix())
        if self.repo.staged():
            self.repo.reset_index()  # this commit holds this folder's paths only
        try:
            self.repo.add(sorted(paths))
            self.repo.remove([path for path in self.repo.ls_files(rel.as_posix() + "/")
                              if not (self.repo.path / path).exists()])
            if not self.repo.staged():
                return None
            self._publish_artifact_manifests(rel, paths)
            body = [f"{ident} · HTML report · {' '.join(str(title).split())}", ""]
            for line in self.repo.staged_names():
                status, _, path = line.partition("\t")
                body.append(f"{status[:1].lower()}  {path.replace(chr(9), ' → ')}")
            body += ["", f"Reason: {' '.join(str(reason).split())}"]
            if request_id:
                body.append(f"Request: {request_id}")
            return self.repo.commit("\n".join(body) + "\n")
        except Exception:
            self.repo.reset_index()
            raise


def gone_error(error: Exception) -> bool:
    """Final answers for a node no longer live in Workflowy, including an archived read-only root."""
    return tool_error_code(error) in ("not_found", "archived_node_read_only")


def root_id_of(records: list[dict], handle: str) -> str:
    """The subtree root's UUID among node.export's records, whatever handle asked for it (a UUID or an AP-ID)."""
    ids = {r["id"] for r in records}
    if handle in ids:
        return handle
    tops = [r["id"] for r in records if (r.get("parent_id") or r.get("parentId")) not in ids]
    if len(tops) != 1:
        raise ExportFailed(f"{handle}: the records have {len(tops)} roots")
    return tops[0]


def dock_remove(settings: Settings, handle: str, *, settings_file: Path | None = None) -> dict[str, str] | None:
    """Remove an opted-in Dock from export.json while leaving committed nexus-data/docks/ history untouched."""
    raw = str(handle or "").strip()
    core = L.ap_of(raw) or re.sub(r"^\[ap:|\]$", "", raw).strip().upper()
    removed = None
    kept: list[dict[str, str]] = []
    for entry in settings.docks:
        if removed is None and (entry["root_id"] == raw or entry["core"].upper() == core):
            removed = dict(entry)
        else:
            kept.append(entry)
    if removed is not None:
        settings.docks = kept
        save_settings(settings, settings_file)
    return removed


def dock_list(settings: Settings) -> list[dict[str, str]]:
    """Return declared opted-in Docks from export.json."""
    return [dict(entry) for entry in settings.docks]


def parse_time(text) -> float | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


# ============================================================================= the timer

def _resolve_timer_manager(*, registry_path: Path | None = None) -> str:
    row = oc_tripwire.check_timer_registry_for_enable(
        f"{UNIT}.timer",
        timer_path=HERE / "systemd" / f"{UNIT}.timer",
        registry_path=registry_path,
    )
    return row["manager"]


def _timer_unit_dir(manager: str, *, unit_dir: Path | None = None) -> Path:
    if unit_dir is not None:
        return Path(unit_dir)
    if manager == "system":
        return UNIT_DIR
    if manager == "user":
        return Path.home() / ".config" / "systemd" / "user"
    raise ValueError(f"unsupported systemd manager {manager!r}")


def render_units(user: str, home: str) -> dict[str, str]:
    launcher = str(stable_entry("scripts/oc.sh", origin=__file__)).replace("\\", "\\\\").replace('"', '\\"') \
        .replace("%", "%%").replace("$", "$$")
    return {name: (HERE / "systemd" / name).read_text(encoding="utf-8")
            .replace("@OC_SH@", launcher).replace("@USER@", user).replace("@HOME@", home)
            for name in (f"{UNIT}.service", f"{UNIT}.timer")}


def sudo(*command, input_text=None) -> str:
    done = subprocess.run(["sudo", "-n", *command], input=input_text, capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(f"sudo {' '.join(command)}: {(done.stderr or done.stdout or '').strip()[:300]}")
    return done.stdout


def _run_systemctl(manager: str, *args: str) -> str:
    if manager == "system":
        return sudo("systemctl", *args)
    if manager == "user":
        done = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)
        if done.returncode != 0:
            raise RuntimeError(f"systemctl --user {' '.join(args)}: {(done.stderr or done.stdout or '').strip()[:300]}")
        return done.stdout
    raise ValueError(f"unsupported systemd manager {manager!r}")


def _write_user_unit(target: Path, content: str) -> None:
    import tempfile

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content.encode("utf-8"))
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def timer_state(*, unit_dir: Path | None = None, registry_path: Path | None = None) -> dict:
    manager = _resolve_timer_manager(registry_path=registry_path)
    target_dir = _timer_unit_dir(manager, unit_dir=unit_dir)
    prefix = ["systemctl"] if manager == "system" else ["systemctl", "--user"]

    def ask(*args):
        done = subprocess.run([*prefix, *args, f"{UNIT}.timer"], capture_output=True, text=True)
        return done.stdout.strip() or done.stderr.strip()

    installed = (target_dir / f"{UNIT}.timer").exists()
    return {"installed": installed, "enabled": ask("is-enabled") if installed else "not installed",
            "active": ask("is-active") if installed else "inactive"}


# @beacon[
#   id=oc-export@timer,
#   slice_labels=opc-export,opc-runtime-code,
#   kind=ast,
#   comment=X-12 export timer installer: validates oc-export.timer via oc_tripwire.check_timer_registry_for_enable before writing, reloading, or enabling, derives system/user manager and default unit dir solely from its registry row, binds canonical stable_entry oc.sh, and installs without enabling or disabling the timer. --on/--off change enablement; --status reads it.,
# ]
def timer(action: str, *, unit_dir: Path | None = None, registry_path: Path | None = None) -> int:
    """Install without enabling or disabling; on/off change enablement, and status reads the actual state."""
    import pwd
    manager = _resolve_timer_manager(registry_path=registry_path)
    target_dir = _timer_unit_dir(manager, unit_dir=unit_dir)
    timer_unit = f"{UNIT}.timer"
    if action == "install":
        if manager == "system" and os.geteuid() == 0:
            raise RuntimeError("run --install as the user the export runs as (it uses sudo -n itself), not as root")
        user, home = pwd.getpwuid(os.getuid()).pw_name, str(Path.home())
        for name, content in render_units(user, home).items():
            target = target_dir / name
            current = target.read_text(encoding="utf-8") if target.exists() and not target.is_symlink() else None
            if current != content:
                if manager == "system":
                    sudo("tee", str(target), input_text=content)
                    sudo("chmod", "0644", str(target))
                else:
                    _write_user_unit(target, content)
                print(f"installed {target}")
        timer_target = target_dir / timer_unit
        if timer_target.exists():
            oc_tripwire.check_timer_registry_for_enable(
                timer_unit,
                manager=manager,
                timer_path=timer_target,
                registry_path=registry_path,
            )
        _run_systemctl(manager, "daemon-reload")
        print("installed; no timer enable or disable requested; read the state below (`oc.sh export timer --on` is Dan's word)")
    elif action == "on":
        timer_target = target_dir / timer_unit
        if timer_target.exists():
            oc_tripwire.check_timer_registry_for_enable(
                timer_unit,
                manager=manager,
                timer_path=timer_target,
                registry_path=registry_path,
            )
        _run_systemctl(manager, "enable", "--now", timer_unit)
    elif action == "off":
        _run_systemctl(manager, "disable", "--now", timer_unit)
    state = timer_state(unit_dir=target_dir, registry_path=registry_path)
    print(f"timer {timer_unit}: installed {'yes' if state['installed'] else 'no'} · enabled {state['enabled']} · "
          f"active {state['active']}")
    return 0


# ============================================================================= S10.6 status record, churn_7d & notices

def _is_record_path(path: str) -> bool:
    if M.is_manifest_path(path):
        return False
    if not (path.startswith("programs/") or path.startswith("docks/")):
        return False
    if not path.endswith(".md") or "/artifacts/" in f"/{path}":
        return False
    leaf = path.rpartition("/")[2]
    return leaf not in ("README.md", "PROGRAM.md", "CARD.md")


def _program_ident_of(path: str, index: dict | None = None) -> str:
    """The unit the path belongs to, from the root manifest's longest-folder rule; else its top segment."""
    return (M.unit_ident_for_path(index, path) if index is not None else None) or path.split("/", 1)[0]


def compute_churn_7d(repo: Repo, *, now: float | None = None) -> dict:
    """Count record files added and then deleted over the last 7 days (S10.6), plus bytes and top 5 programs."""
    if not repo.exists() or not repo.head():
        return {"files": 0, "bytes": 0, "top_programs": []}
    index = (M.load_index_manifest(repo.path) if (repo.path / "manifest.json").is_file()
             else {"units": {}})
    now = time.time() if now is None else float(now)
    since = datetime.fromtimestamp(now - CHURN_WINDOW_DAYS * 86400.0, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    code, raw = repo.git("log", "--reverse", f"--since={since}", "--diff-filter=AD",
                         "--raw", "--no-abbrev", "--no-renames", "--format=", check=False)
    if code != 0 or not raw:
        return {"files": 0, "bytes": 0, "top_programs": []}
    added: dict[str, str] = {}
    churned: list[tuple[str, str]] = []
    for line in raw.splitlines():
        if not line.startswith(":"):
            continue
        meta, sep, path = line.partition("\t")
        if not sep or not _is_record_path(path):
            continue
        fields = meta[1:].split()
        if len(fields) < 5:
            continue
        old_sha, new_sha, status = fields[2], fields[3], fields[4]
        if status.startswith("A"):
            added[path] = new_sha
        elif status.startswith("D") and path in added:
            blob = old_sha if old_sha.strip("0") else added[path]
            churned.append((path, blob))
            added.pop(path, None)
    if not churned:
        return {"files": 0, "bytes": 0, "top_programs": []}
    unique_blobs = list(dict.fromkeys(blob for _, blob in churned if blob and blob.strip("0")))
    sizes: dict[str, int] = {}
    if unique_blobs:
        code, out = repo.git("cat-file", "--batch-check=%(objectname) %(objectsize)",
                             input_text="\n".join(unique_blobs) + "\n", check=False)
        if code == 0:
            for row in out.splitlines():
                sha, _, size_s = row.partition(" ")
                if size_s.isdigit():
                    sizes[sha] = int(size_s)
    total_bytes = 0
    by_prog: dict[str, dict] = {}
    for path, blob in churned:
        b = sizes.get(blob, 0)
        total_bytes += b
        prog = _program_ident_of(path, index)
        entry = by_prog.setdefault(prog, {"program": prog, "files": 0, "bytes": 0})
        entry["files"] += 1
        entry["bytes"] += b
    top = sorted(by_prog.values(), key=lambda r: (-r["bytes"], -r["files"], r["program"]))[:5]
    return {"files": len(churned), "bytes": total_bytes, "top_programs": top}


def _read_metric_samples(path: Path, field: str, cutoff: float, *, prune_before: float | None = None) -> list[float]:
    if not path.is_file():
        return []
    kept_lines: list[str] = []
    values: list[float] = []
    try:
        raw_lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for raw in raw_lines:
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        at = row.get("at")
        val = row.get(field)
        if isinstance(at, (int, float)) and isinstance(val, (int, float)):
            if at >= cutoff:
                values.append(float(val))
            if prune_before is None or at >= prune_before:
                kept_lines.append(raw)
    if prune_before is not None and len(kept_lines) < len(raw_lines):
        try:
            side = path.with_name(f".{path.name}.tmp")
            side.write_text(("\n".join(kept_lines) + "\n") if kept_lines else "", encoding="utf-8")
            os.replace(side, path)
        except OSError:
            pass
    return values


def _pending_request_metrics(memory_state_dir: Path | None, now: float) -> tuple[int, float]:
    if memory_state_dir is None:
        return 0, 0.0
    active_dir = Path(memory_state_dir) / "requests" / "active"
    if not active_dir.is_dir():
        return 0, 0.0
    count = 0
    oldest_s = 0.0
    for entry in active_dir.iterdir():
        if entry.name.startswith(".") or entry.suffix != ".json":
            continue
        try:
            data = json.loads(entry.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("state") != "pending":
            continue
        count += 1
        created_ms = data.get("created_at")
        if isinstance(created_ms, (int, float)):
            age = max(0.0, now - (created_ms / 1000.0))
            oldest_s = max(oldest_s, age)
    return count, oldest_s


def _previous_last_ok_at(target: Path) -> str | None:
    if not target.is_file():
        return None
    try:
        prev = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(prev, dict):
        return None
    if prev.get("last_ok_at"):
        return str(prev["last_ok_at"])
    if prev.get("ok") is True and prev.get("at"):
        return str(prev["at"])
    return None


# @beacon[
#   id=oc-export@write_status,
#   slice_labels=opc-export,opc-stores,
#   kind=ast,
#   comment=Atomically writes export status.json after every run (last_run_at, last_ok_at, outcome, error, 24h apply/wait metrics, churn_7d, and E: view fields); raises loudly on any write failure so cmd_run exits non-zero and triggers ExecStopPost.,
# ]
def write_status(repo: Repo, *, ok: bool, run_s: float, error: str | None = None,
                 memory_state_dir: Path | None = None, status_path: Path | None = None,
                 now: float | None = None, view_status: dict | None = None) -> dict:
    """Write run-outcome status.json atomically; any write error propagates loudly."""
    now = time.time() if now is None else float(now)
    cutoff = now - METRICS_WINDOW_S
    state_dir = repo.state_dir() if repo.exists() else None
    apply_samples = (_read_metric_samples(state_dir / "apply-times.jsonl", "apply_s", cutoff,
                                          prune_before=now - METRICS_PRUNE_AGE_S)
                     if state_dir is not None else [])
    wait_samples = (_read_metric_samples(state_dir / "foreground-waits.jsonl", "wait_s", cutoff)
                    if state_dir is not None else [])
    pending_count, oldest_s = _pending_request_metrics(memory_state_dir, now)
    churn = compute_churn_7d(repo, now=now)
    target = Path(status_path) if status_path is not None else export_status_path()
    at_iso = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    last_ok_at = at_iso if ok else _previous_last_ok_at(target)
    record = {
        "at": at_iso,
        "last_run_at": at_iso,
        "last_ok_at": last_ok_at,
        "outcome": "ok" if ok else "error",
        "ok": bool(ok),
        "run_s": round(float(run_s), 3),
        "applies": len(apply_samples),
        "apply_s_p50": round(statistics.median(apply_samples), 4) if apply_samples else None,
        "apply_s_max": round(max(apply_samples), 4) if apply_samples else None,
        "foreground_wait_s_max": round(max(wait_samples), 4) if wait_samples else None,
        "pending_requests": pending_count,
        "oldest_request_s": round(oldest_s, 3),
        "churn_7d": churn,
        "view_head": view_status.get("view_head") if view_status else None,
        "view_behind_s": view_status.get("view_behind_s") if view_status else None,
        "view_blocked": view_status.get("view_blocked") if view_status else None,
        "error": error,
    }
    if view_status is not None:
        record["late_e_artifacts"] = list(view_status.get("late_e_artifacts") or [])
    target.parent.mkdir(parents=True, exist_ok=True)
    side = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    side.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(side, target)
    return record


def send_failure_notice(error_text: str, *, now: float | None = None, store=None,
                        send_notice=None, env: dict | None = None) -> dict:
    """Send an act-2 failure notice to role:inbox under job:oc-export."""
    from engine.msg.store import Mail
    from engine.store import Store

    ts = time.time() if now is None else float(now)
    key = f"{EXPORT_FAIL_PREFIX}{int(ts)}"
    body = json.dumps({
        "source": "oc-export",
        "sender": EXPORT_NOTICE_SENDER,
        "at": ts,
        "error": error_text,
    }, ensure_ascii=False)
    owned_store = None
    active_store = store
    if active_store is None and send_notice is None:
        owned_store = Store.open()
        active_store = owned_store
    try:
        dispatch = send_notice if send_notice is not None else Mail(active_store).send
        dispatch(
            kind="notice",
            to="role:inbox",
            key=key,
            body=body,
            attested_actor=True,
            act="notice",
            env=env,
            now=ts,
        )
        return {"sent": True, "key": key, "sender": EXPORT_NOTICE_SENDER}
    finally:
        if owned_store is not None:
            owned_store.close()


# @beacon[
#   id=oc-export@publish_view,
#   slice_labels=opc-export,opc-stores,
#   kind=ast,
#   comment=Read-only E: clone fast-forward publication entry point delegating to oc_export_relocate.publish_view; takes no lock on the Linux copy, never overwrites or restores E: files, and sends act-2 Mail notices under job:oc-export via store/send_notice.,
# ]
def publish_view(repo: Repo, settings: Settings | None = None, *, view_path: Path | None = None,
                 paused: bool | None = None, now: float | None = None, store=None,
                 send_notice=None, env: dict | None = None) -> dict | None:
    """Fast-forward the configured read-only E: clone from the Linux authoritative copy."""
    import oc_export_relocate as R
    if settings is None and view_path is None:
        settings = load_settings()
    target_view = view_path if view_path is not None else (settings.view_repository if settings else None)
    is_paused = paused if paused is not None else (bool(settings.view_paused) if settings else False)
    return R.publish_view(repo, target_view, paused=is_paused, now=now,
                          store=store, send_notice=send_notice, env=env)


# @beacon[
#   id=oc-export@cmd_relocate,
#   slice_labels=opc-export,opc-stores,
#   kind=ast,
#   comment=CLI entry for `oc.sh export relocate` (dry run by default; --apply acts; --allow-dirty-view; --pause-view / --unpause-view), delegating to oc_export_relocate.cmd_relocate.,
# ]
def cmd_relocate(args) -> int:
    """Crash-safe move of nexus-data to Linux ext4 with read-only E: clone (P4 rev 2.8 §11c S10.5)."""
    import oc_export_relocate as R
    return R.cmd_relocate(args)


def _memory_state_for_repo(repo: Repo, *, memory_state_dir: Path | None = None,
                           memory_config_path: Path | None = None,
                           memory_user_path: Path | None = None) -> Path | None:
    """Resolve the matching memory state_dir only when memory config targets this repo; reports errors by name."""
    if memory_state_dir is not None:
        return Path(memory_state_dir)
    try:
        from memory import config as mem_config
        cfg = mem_config.load(path=memory_config_path, user_path=memory_user_path)
        nexus = Path(cfg["nexus_data"])
        if nexus.resolve() == repo.path.resolve():
            return Path(cfg["state_dir"])
        return None
    except Exception as error:  # noqa: BLE001
        raise ExportFailed(
            f"memory_config_unreadable: {type(error).__name__}: {error}",
            code="memory_config_unreadable",
        ) from None


# ============================================================================= the CLI

def open_repo(settings: Settings, *, create: bool, settings_file: Path | None = None) -> Repo:
    repo = Repo(settings.repository)
    target_settings = settings_file if settings_file is not None else settings_path()
    if not settings.configured:
        if not create:
            raise NotSetUp(f"the export is not set up ({target_settings} does not exist): `oc.sh export run` creates "
                           f"the repository at {settings.repository}")
        repo.init()
        settings.configured = True
        save_settings(settings, target_settings)
        print(f"created {settings.repository} and {target_settings}")
    elif not repo.exists():
        raise ExportFailed(f"the export is set up but its repository {settings.repository} is missing")
    return repo


@contextlib.asynccontextmanager
async def _blocking_run_lock(repo: Repo):
    """Acquire run.lock via direct OS blocking fcntl.flock(LOCK_EX) off the event loop (zero polling/deadline)."""
    cm = repo.run_lock(wait=True)
    await asyncio.to_thread(cm.__enter__)
    try:
        yield repo
    finally:
        await asyncio.to_thread(cm.__exit__, None, None, None)


# @beacon[
#   id=oc-export@checkpoint,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=The delete checkpoint (one hook, fail closed): called first by oc_freeze.archive_delete with the archive's own Workflowy connection. Not set up -> None. Set up -> takes run.lock via direct OS blocking flock (asyncio.to_thread, zero polling/deadline) and runs now() over Room/Settings.docks/cut ledger; fails closed with ExportFailed or Busy.,
# ]
async def checkpoint(wf, handle: str, *, archive: str | None = None, reason: str | None = None,
                     settings_file: Path | None = None, store=None, room=None,
                     memory_state_dir: Path | None = None, cut_ledger_path: Path | None = None):
    cfg_path = Path(settings_file) if settings_file is not None else settings_path()
    if not cfg_path.exists():
        return None
    settings = load_settings(cfg_path)
    repo = Repo(settings.repository)
    if not repo.exists():
        raise ExportFailed(f"the export is set up but its repository {settings.repository} is missing")
    mem_state = memory_state_dir if memory_state_dir is not None else _memory_state_for_repo(repo)
    async with _blocking_run_lock(repo):
        with Exporter(repo, Source(wf, render_scratch_dir(repo)), settings,
                      room=room, store=store, log=lambda *a: None,
                      memory_state_dir=mem_state, cut_ledger_path=cut_ledger_path) as exporter:
            name = re.split(r"[\\/]", str(archive))[-1] if archive else None
            return await exporter.now(handle, reason or f"before the archive deletes {handle}",
                                      leaving=True, archive=name)


def print_outcomes(outcomes: list[Outcome]) -> None:
    for o in outcomes:
        if o.error:
            print(f"✗ {o.unit}: {o.error}")
        elif o.skipped:
            print(f"- {o.unit}: skipped ({o.skipped})")
        elif o.commits:
            print(f"✓ {o.unit}: {o.commits} commit{'s' if o.commits != 1 else ''}, {o.changed} paths · "
                  f"{o.folder or ''} · {o.seconds}s")
        else:
            print(f"= {o.unit}: no change · {o.seconds}s")


async def with_source(repo: Repo, settings: Settings, body, *, store=None, room=None,
                      memory_state_dir: Path | None = None, cut_ledger_path: Path | None = None,
                      taxonomy=None):
    from oc_view import Workflowy
    async with Workflowy() as wf:
        source = Source(wf, render_scratch_dir(repo))
        with Exporter(repo, source, settings, room=room, store=store,
                      memory_state_dir=memory_state_dir, cut_ledger_path=cut_ledger_path,
                      taxonomy=taxonomy) as exporter:
            return await body(exporter)


# @beacon[
#   id=oc-export@cmd_run,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=The timer's entry (oc-export.service): takes run.lock non-blocking (skips on Busy), drains pending foreground memory requests, runs tick() or due sweep() over exportable_units(), publishes the read-only E: clone when configured, sends act-2 failure notice on error, writes status.json loudly (raising on write failure so ExecStopPost fires), releases run.lock, and runs synchronous idle-priority git gc after sweep outside both locks (--auto for the writable repo and plain gc for the configured view clone).,
# ]
def cmd_run(args, *, settings_file: Path | None = None, status_file: Path | None = None,
            store=None, room=None, memory_state_dir: Path | None = None,
            send_notice=None, env: dict | None = None) -> int:
    settings = load_settings(settings_file)
    created = not settings.configured
    repo = open_repo(settings, create=True, settings_file=settings_file)
    try:
        run_cm = repo.run_lock(wait=False)
        run_cm.__enter__()
    except Busy:
        print("another export is running: this tick skips")
        return 0
    started = time.perf_counter()
    mem_state = memory_state_dir if memory_state_dir is not None else _memory_state_for_repo(repo)
    ran_sweep = False
    run_ok = True
    run_error: str | None = None
    outcomes: list[Outcome] = []
    view_status = None
    try:
        try:
            if mem_state is not None:
                Exporter(repo, None, settings, memory_state_dir=mem_state).drain_pending()

            async def body(exporter: Exporter):
                nonlocal ran_sweep
                if args.sweep or (exporter.sweep_due() and not created):
                    ran_sweep = True
                    return await exporter.sweep("run --sweep" if args.sweep else "nightly sweep")
                return await exporter.tick()

            outcomes = asyncio.run(with_source(repo, settings, body, store=store, room=room,
                                               memory_state_dir=mem_state))
            if mem_state is not None:
                Exporter(repo, None, settings, memory_state_dir=mem_state).drain_pending()
            print_outcomes(outcomes)
            failed = [o for o in outcomes if o.error]
            if failed:
                run_ok = False
                run_error = "; ".join(f"{o.unit}: {o.error}" for o in failed)[:400]
            exit_code = 1 if failed else 0
        except Exception as error:  # noqa: BLE001
            run_ok = False
            run_error = f"{type(error).__name__}: {str(error)[:300]}"
            raise
        finally:
            if settings.view_repository is not None:
                try:
                    view_status = publish_view(repo, settings, store=store, send_notice=send_notice, env=env)
                except Exception as error:  # noqa: BLE001
                    print(f"publish_view: {error}", file=sys.stderr)
            write_status(repo, ok=run_ok, run_s=time.perf_counter() - started, error=run_error,
                         memory_state_dir=mem_state, status_path=status_file, view_status=view_status)
            if not run_ok and run_error:
                send_failure_notice(run_error, store=store, send_notice=send_notice, env=env)
        return exit_code
    finally:
        run_cm.__exit__(None, None, None)
        if ran_sweep and run_ok:
            try:
                repo.housekeeping()
            except Exception as error:  # noqa: BLE001
                print(f"housekeeping: {error}", file=sys.stderr)
            if settings.view_repository is not None:
                try:
                    Repo(settings.view_repository).housekeeping(auto=False)
                except Exception as error:  # noqa: BLE001
                    print(f"view housekeeping: {error}", file=sys.stderr)


def cmd_now(args, *, settings_file: Path | None = None, store=None, room=None,
            memory_state_dir: Path | None = None) -> int:
    """Run the explicit checkpoint and report an empty eligible-unit selection without a coverage claim."""
    settings = load_settings(settings_file)
    repo = open_repo(settings, create=False, settings_file=settings_file)
    mem_state = memory_state_dir if memory_state_dir is not None else _memory_state_for_repo(repo)
    with repo.run_lock(wait=True):
        async def body(exporter: Exporter):
            return await exporter.now(args.handle, args.reason)
        outcomes = asyncio.run(with_source(repo, settings, body, store=store, room=room, memory_state_dir=mem_state))
        print_outcomes(outcomes)
        if not outcomes:
            print(f"no eligible export unit selected for {args.handle}")
        return 0


def cmd_dir(args, *, settings_file: Path | None = None, store=None, room=None, taxonomy=None) -> int:
    settings = load_settings(settings_file)
    handle_core = L.ap_of(args.handle)

    def _run_with_room(active_room) -> int:
        if handle_core is not None and ARTIFACT_IDENT.fullmatch(handle_core):
            found = _tracked_report_dir(active_room, handle_core, settings=settings, taxonomy=taxonomy)
            if found is not None:
                print(found)
                return 0
        repo = open_repo(settings, create=False, settings_file=settings_file)
        path = asyncio.run(
            with_source(
                repo,
                settings,
                lambda e: e.folder_for(args.handle),
                store=store,
                room=active_room,
                taxonomy=taxonomy,
            )
        )
        print(path)
        return 0

    if room is not None:
        return _run_with_room(room)
    from engine.room import Room
    if store is not None:
        return _run_with_room(Room.over(store))
    from engine.store import Store
    with Store.reader() as reader_store:
        return _run_with_room(Room.over(reader_store))


def cmd_dock(args, *, settings_file: Path | None = None, store=None, room=None,
             memory_state_dir: Path | None = None) -> int:
    settings = load_settings(settings_file)
    if args.dock_verb == "list":
        entries = dock_list(settings)
        if getattr(args, "json", False):
            print(json.dumps(entries, indent=2))
            return 0
        if not entries:
            print("no opted-in Docks")
            return 0
        for entry in entries:
            print(f"[ap:{entry['core']}] · {entry['root_id']}")
        return 0
    if args.dock_verb == "remove":
        removed = dock_remove(settings, args.handle, settings_file=settings_file)
        if removed is None:
            print(f"{args.handle}: not in opted-in Docks")
            return 0
        print(f"removed opted-in Dock {removed['core']} ({removed['root_id']}); committed history kept")
        return 0
    if args.dock_verb == "add":
        repo = open_repo(settings, create=False, settings_file=settings_file)
        mem_state = memory_state_dir if memory_state_dir is not None else _memory_state_for_repo(repo)
        with repo.run_lock(wait=True):
            async def body(exporter: Exporter):
                return await exporter.dock_add(args.handle, settings_file=settings_file)
            entry, outcome = asyncio.run(with_source(repo, settings, body, store=store, room=room,
                                                     memory_state_dir=mem_state))
            print(f"opted in Dock {entry['core']} ({entry['root_id']})")
            print_outcomes([outcome])
            return 0
    raise ExportFailed(f"unknown dock subcommand: {args.dock_verb!r}")


def cmd_status(args, *, settings_file: Path | None = None, status_file: Path | None = None) -> int:
    cfg_path = Path(settings_file) if settings_file is not None else settings_path()
    settings = load_settings(cfg_path)
    report: dict = {
        "configured": settings.configured,
        "repository": str(settings.repository),
        "settings": str(cfg_path),
        "opted_in_docks": len(settings.docks),
    }
    repo = Repo(settings.repository)
    report["exists"] = repo.exists()
    if repo.exists():
        exporter = Exporter(repo, None, settings)
        head = repo.git("log", "-1", "--format=%H%x00%cI%x00%s") if repo.head() else ""
        sha, _, rest = head.strip().partition("\x00")
        when, _, subject = rest.partition("\x00")
        state = exporter.state()
        units = exporter.units()
        stale = []
        for message in repo.log_messages("Moved-From:"):
            old = parse_trailer(message, "Moved-From")
            if old and (repo.path / old).exists():
                stale.append(old)
        report.update(
            head=sha[:12], head_time=when, head_subject=subject,
            last_tick=state.get("last_tick"), last_sweep=state.get("last_sweep"),
            programs=sum(1 for u in units.values() if u.kind == "program"),
            docks=sum(1 for u in units.values() if u.kind == "dock"),
            written_to_old_places=stale,
        )
    try:
        report["timer"] = timer_state()
    except (OSError, subprocess.SubprocessError):
        report["timer"] = {"installed": None}
    status_rec = None
    status_error: str | None = None
    sp = Path(status_file) if status_file is not None else export_status_path()
    if sp.is_file():
        try:
            parsed = json.loads(sp.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("status.json must be a JSON object")
            status_rec = parsed
        except (OSError, ValueError) as error:
            status_error = f"status_unreadable: {sp}: {error}"
            report["status_error"] = status_error
    if isinstance(status_rec, dict):
        report["status"] = {
            "last_run_at": status_rec.get("last_run_at") or status_rec.get("at"),
            "last_ok_at": status_rec.get("last_ok_at"),
            "outcome": status_rec.get("outcome") or ("ok" if status_rec.get("ok") else "error"),
            "error": status_rec.get("error"),
        }
    if settings.view_repository is not None or (
        isinstance(status_rec, dict)
        and any(status_rec.get(k) is not None for k in ("view_head", "view_behind_s", "view_blocked"))
    ):
        report["view"] = {
            "repository": str(settings.view_repository) if settings.view_repository else None,
            "paused": bool(settings.view_paused),
            "view_head": status_rec.get("view_head") if isinstance(status_rec, dict) else None,
            "view_behind_s": status_rec.get("view_behind_s") if isinstance(status_rec, dict) else None,
            "view_blocked": status_rec.get("view_blocked") if isinstance(status_rec, dict) else None,
            "late_e_artifacts": status_rec.get("late_e_artifacts") if isinstance(status_rec, dict) else None,
        }
    if args.json:
        print(json.dumps(report, indent=2))
        if status_error:
            print(status_error, file=sys.stderr)
            return 1
        return 0
    print(f"nexus-data · {'set up' if settings.configured else 'NOT set up'} · {settings.repository}"
          + ("" if report["exists"] else " (missing)"))
    if report.get("head"):
        print(f"  last commit {report['head']} · {report['head_time']} · {report['head_subject']}")
        tick = report.get("last_tick")
        sweep = report.get("last_sweep")
        print(f"  last tick {datetime.fromtimestamp(tick).isoformat(timespec='seconds') if tick else 'never'} · "
              f"last sweep {datetime.fromtimestamp(sweep).isoformat(timespec='seconds') if sweep else 'never'} · "
              f"{report['programs']} programs, {report['docks']} Docks known ({report['opted_in_docks']} opted in)")
        for old in report["written_to_old_places"]:
            print(f"  ⚠️  files written to a folder that moved out of quick/: {old}")
    if status_error:
        print(f"  ✗ {status_error}", file=sys.stderr)
    elif "status" in report:
        st = report["status"]
        print(f"  last run {st.get('last_run_at') or 'never'} · outcome {st.get('outcome') or '?'} · "
              f"last ok {st.get('last_ok_at') or 'never'}"
              + (f" · error {st['error']}" if st.get("error") else ""))
    if "view" in report:
        v = report["view"]
        vh = (v.get("view_head") or "none")[:12]
        vb = v.get("view_behind_s")
        behind_str = f"{vb:.1f}s behind" if isinstance(vb, (int, float)) else "behind unknown"
        print(f"  view {v.get('repository') or '?'} · head {vh} · {behind_str}"
              + (" · PAUSED" if v.get("paused") else ""))
        blocked = v.get("view_blocked")
        if blocked:
            if isinstance(blocked, dict):
                files = blocked.get("files") or []
                reason = blocked.get("reason") or "blocked"
                detail = ", ".join(files) if files else (blocked.get("error") or "")
                print(f"  ⚠️  view publication blocked ({reason}): {detail}")
            else:
                print(f"  ⚠️  view publication blocked: {blocked}")
    t = report["timer"]
    print(f"  timer {UNIT}.timer: installed {'yes' if t.get('installed') else 'no'} · enabled {t.get('enabled')} · "
          f"active {t.get('active')}")
    return 1 if status_error else 0


def main(argv=None) -> int:
    from oc_common import prose_flag
    parser = argparse.ArgumentParser(prog="oc.sh export", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="verb", required=True)
    run = sub.add_parser("run", help="export non-opted-out Room programs and opted-in Docks (and sweep when due)")
    run.add_argument("--sweep", action="store_true", help="run the full sweep now")
    now = sub.add_parser("now", help="checkpoint the innermost enclosing program or opted-in Dock (opt-out selects nothing); otherwise eligible units beneath the handle")
    now.add_argument("handle")
    prose_flag(now, "--reason", required=True, help="why this checkpoint runs, in your own words")
    folder = sub.add_parser("dir", help="the folder for a page's artifacts and reports")
    folder.add_argument("handle")
    dock = sub.add_parser("dock", help="manage explicitly opted-in Anchor Docks in export.json")
    dock_sub = dock.add_subparsers(dest="dock_verb", required=True)
    dock_a = dock_sub.add_parser("add", help="opt in a live non-program Anchor Dock and export it")
    dock_a.add_argument("handle")
    dock_r = dock_sub.add_parser("remove", help="remove Dock opt-in while keeping committed history")
    dock_r.add_argument("handle")
    dock_l = dock_sub.add_parser("list", help="list opted-in Anchor Docks")
    dock_l.add_argument("--json", action="store_true")
    status = sub.add_parser("status", help="set up?, the last commit, run status, the timer, E: view")
    status.add_argument("--json", action="store_true")
    rel = sub.add_parser("relocate", help="crash-safe move of nexus-data to Linux ext4 with read-only E: clone (dry run by default)")
    rel.add_argument("--to", default=None, help="destination Linux repository path (default: ~/nexus-data)")
    rel.add_argument("--from", dest="from_path", default=None, help="explicit source E: repository path (for recovery)")
    rel.add_argument("--apply", action="store_true", help="execute the relocation (without --apply, dry run only)")
    rel.add_argument("--allow-dirty-view", action="store_true",
                     help="proceed with dirty/untracked E: artifacts by pausing E: publication (--pause-view)")
    rel.add_argument("--pause-view", action="store_true", help="pause E: read-only view publication")
    rel.add_argument("--unpause-view", action="store_true", help="resume E: read-only view publication")
    rel.add_argument("--json", action="store_true", help="print structured JSON result")
    tm = sub.add_parser("timer", help="the system timer: --install (does not enable) | --on | --off | --status")
    group = tm.add_mutually_exclusive_group(required=True)
    for flag in ("install", "on", "off", "status"):
        group.add_argument(f"--{flag}", action="store_const", const=flag, dest="action")
    args = parser.parse_args(argv)
    try:
        if args.verb == "run":
            return cmd_run(args)
        if args.verb == "now":
            return cmd_now(args)
        if args.verb == "dir":
            return cmd_dir(args)
        if args.verb == "dock":
            return cmd_dock(args)
        if args.verb == "status":
            return cmd_status(args)
        if args.verb == "relocate":
            return cmd_relocate(args)
        return timer(args.action)
    except NotSetUp as error:
        print(f"oc.sh export: {error}", file=sys.stderr)
        return 2
    except Busy as error:
        print(f"oc.sh export: {error}", file=sys.stderr)
        return 2
    except (ExportFailed, GitError, RuntimeError, OSError, ValueError) as error:
        print(f"oc.sh export: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
