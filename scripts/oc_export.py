#!/usr/bin/env python3
"""oc.sh export: nexus-data, a readable Git history of every program in Workflowy (and of Docks tagged #git--nexus).

    oc.sh export run [--sweep]               the timer's tick: read the write journal, commit each program that has been
                                             quiet two minutes (fifteen at most); the nightly sweep when due (--sweep: now).
                                             Creates the repository the first time.
    oc.sh export now "[ap:X]" --reason TEXT  bring the repository up to date for everything exported at, above or
                                             beneath X, now (the checkpoint; also how a Dock tagged #git--nexus joins)
    oc.sh export dir "[ap:X]"                the folder for X's artifacts and reports (found by its name when it exists,
                                             else created; printed as a WSL path)
    oc.sh export status [--json]             set up?, the last commit, how far the journal is covered, the timer, E: view
    oc.sh export relocate [--to PATH] [--apply] [--allow-dirty-view] [--pause-view | --unpause-view]
                                             crash-safe move of nexus-data to Linux ext4 with read-only E: clone (dry run by default)
    oc.sh export timer --install | --on | --off | --status
                                             the system timer (every minute); --install leaves it OFF; --on is Dan's word
    oc.sh export manifest-backfill [--dry-run] one-time: build every nexus-export manifest from committed nexus-data

The contract is plan.html §4 of program [ap:EU5RD2] (Leg 5, locked); the layout lives in oc_export_layout.py, Git in
oc_export_git.py. The export reads only the daemon's cache (node.export, the composer's render to a file): it needs no
Workflowy tab and writes nothing to Workflowy. Settings: ~/.config/opencode-companion/export.json (the repository folder,
the cap, the quiet and the wait), written when the repository is created; without it the export is not set up, and
`now` (the checkpoint before an archive's delete) lets everything through as before.

Exit 0 done (nothing to do included) · 1 failed (nothing half-committed) · 2 not set up or busy (said plainly).

`now --reason` also takes `--reason-file FILE` ('-' is stdin): use it, or a quoted heredoc, for long prose and for
anything holding $, a backtick or a quote.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import fnmatch
import html
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import time
import uuid

import anchor_ids
import oc_export_layout as L
import oc_export_manifest as M
from oc_export_git import Busy, GitError, Repo
from published_source import stable_entry
from workflowy_invocation import tool_error, tool_error_code

_UNSET = object()
METRICS_WINDOW_S = 86400.0
METRICS_PRUNE_AGE_S = 2 * 86400.0
CHURN_WINDOW_DAYS = 7

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
BACKUP_CONFIG = REPO_ROOT / "config" / "backup.json"
UNIT = "oc-export"
UNIT_DIR = Path("/etc/systemd/system")
SWEEP_HOUR = 3                   # the nightly sweep runs on the first tick at or after 03:00 Eastern
NOW_LOCK_WAIT = 600              # `now` waits this long for a running export (a sweep can hold the lock)
JOURNAL_NAME = re.compile(r"^activity-(\d{4})-(\d{2})\.jsonl$")
EARLIER_NAME = re.compile(r"·\s*earlier record, cut at -(\d{3})")
EARLIER_NOTE = re.compile(r"Moved out of (\[ap:[A-Za-z0-9]+\]|[0-9a-f]{8}-[0-9a-f-]{27})")
EARLIER_WORKING = "📁 Working notes · earlier"
ARCHIVED_MARK = re.compile(r"^- \[.*\]\(<(.+?)>\) · archived to (.+)$", re.M)
ARTIFACT_IDENT = re.compile(r"[A-Z0-9]{6}|[0-9a-f]{8}")   # a report's own AP-ID, or a page's uuid8


class NotSetUp(RuntimeError):
    pass


class ExportFailed(RuntimeError):
    """Workflowy export or render failure, preserving any structured daemon error code."""

    def __init__(self, message: str, *, code: str | None = None, error: dict | None = None):
        super().__init__(message)
        self.code = code
        self.error = error


class EmptyExport(ExportFailed):
    """node.export succeeded without error but returned no records."""

    def __init__(self, message: str):
        super().__init__(message, code="empty_records")


# ============================================================================= settings

@dataclass
class Settings:
    repository: Path
    cap: int = L.CAP_BYTES
    quiet: int = L.QUIET_SECONDS
    wait: int = L.MAX_WAIT_SECONDS
    configured: bool = False
    view_repository: Path | None = None
    view_paused: bool = False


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


def settings_path() -> Path:
    """~/.config/opencode-companion/export.json, or OC_EXPORT_SETTINGS (read at each call: tests isolate it)."""
    return Path(os.environ.get("OC_EXPORT_SETTINGS") or Path.home() / ".config/opencode-companion/export.json")


def export_status_path() -> Path:
    """~/.local/state/opencode-companion/export/status.json, or OC_EXPORT_STATUS (isolated under OC_EXPORT_SETTINGS)."""
    if os.environ.get("OC_EXPORT_STATUS"):
        return Path(os.environ["OC_EXPORT_STATUS"])
    if os.environ.get("OC_EXPORT_SETTINGS"):
        return Path(os.environ["OC_EXPORT_SETTINGS"]).parent / "status.json"
    return Path.home() / ".local/state/opencode-companion/export/status.json"


def load_settings(path: Path | None = None) -> Settings:
    path = path or settings_path()
    if not path.exists():
        return Settings(repository=default_repository(), configured=False)
    data = json.loads(path.read_text(encoding="utf-8"))
    raw_repo = data.get("repository")
    repo = Path(raw_repo).expanduser() if raw_repo else default_repository()
    raw_view = data.get("view_repository")
    view_repo = Path(raw_view).expanduser() if raw_view else None
    return Settings(repository=repo,
                    cap=int(data.get("cap_bytes", L.CAP_BYTES)), quiet=int(data.get("quiet_seconds", L.QUIET_SECONDS)),
                    wait=int(data.get("max_wait_seconds", L.MAX_WAIT_SECONDS)), configured=True,
                    view_repository=view_repo, view_paused=bool(data.get("view_paused", False)))


def save_settings(settings: Settings, path: Path | None = None) -> None:
    path = path or settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict = {"repository": str(settings.repository), "cap_bytes": settings.cap, "quiet_seconds": settings.quiet,
                  "max_wait_seconds": settings.wait}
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


# ============================================================================= an artifact folder, by its name

# @beacon[
#   id=oc-export@artifact_dir,
#   slice_labels=opc-export,opc-html-report,
#   kind=ast,
#   comment=Find a report folder by identifier with the standard library only: root manifest artifact lookup first then advertised unit folders then the complete artifact_globs layout set. The final lookup also finds git--none and not-yet-exported program or Dock folders when a root manifest exists. A committed artifact takes no directory walk; no Workflowy call or folder creation.,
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
#   comment=Resolves the Windows-visible scratch folder for Workflowy daemon output_file calls (Source.records / Source.render): honors OC_EXPORT_RENDER_DIR, keeps repo.state_dir()/render when already under a /mnt/<letter>/ drive mount, otherwise uses /mnt/c/tmp/oc-export-render on WSL (when /mnt/c is a drvfs mount), falling back to repo.state_dir()/render on non-WSL hosts.,
# ]
def render_scratch_dir(repo: Repo) -> Path:
    """Windows-visible scratch directory for Workflowy daemon `output_file` calls (`Source.records` / `Source.render`)."""
    override = (os.environ.get("OC_EXPORT_RENDER_DIR") or "").strip()
    if override:
        return Path(override).expanduser()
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
#   comment=The composer adapter: the daemon behind one seam. node.export's raw records (per-PID records-<pid>.json when the reply is too large) and the composer's render to a file (glimpse.run root_handle + output_file to per-PID render-<pid>.md, or one node alone), both from the cache, with no Workflowy tab; scratch lives in a Windows-visible dir chosen by render_scratch_dir (/mnt/c/tmp/oc-export-render on WSL for Linux repos) and every temp file is unlinked in finally. Tests use a fake with the same four methods.,
# ]
class Source:
    """The daemon: records, renders, a root's identity and a node's ancestors. Cache only; no tab; no write."""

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

    async def read_root(self, handle: str) -> dict:
        import oc_seal_status
        self.calls += 1
        return await oc_seal_status.read_root(self.wf, handle)

    async def ancestors(self, handle: str) -> list[dict]:
        data = await self._json("node", "ancestors", {"node_handle": handle, "detail": "full", "metrics": False,
                                                      "markers": False})
        return data.get("rows") or []


# ============================================================================= the write journal

def journal_folder() -> Path:
    import oc_history_settings
    return Path(oc_history_settings.load().library_dir) / "workflowy" / "state"


def cursor_key(cursor: str | None) -> tuple:
    if not cursor:
        return ("", -1)
    name, _, offset = cursor.rpartition(":")
    return (name, int(offset or 0))


def format_cursor(name: str, offset: int) -> str:
    return f"{name}:{offset}"


class Journal:
    """The daemon's write journal (activity-YYYY-MM.jsonl, append-only): read from a cursor, whole lines only."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def files(self) -> list[str]:
        try:
            return sorted(p.name for p in self.folder.iterdir() if JOURNAL_NAME.match(p.name))
        except FileNotFoundError:
            return []

    def end(self) -> str | None:
        files = self.files()
        if not files:
            return None
        return format_cursor(files[-1], (self.folder / files[-1]).stat().st_size)

    def read(self, cursor: str | None) -> tuple[list[tuple[str, dict]], str | None]:
        """(lines with the cursor at their start, the cursor after the last whole line)."""
        files = self.files()
        if not files:
            return [], cursor
        start_name, start_offset = cursor_key(cursor)
        out, after = [], cursor
        for name in files:
            if name < start_name:
                continue
            offset = start_offset if name == start_name else 0
            with open(self.folder / name, "rb") as stream:
                stream.seek(offset)
                data = stream.read()
            position = offset
            for raw in data.split(b"\n")[:-1]:
                line_at = format_cursor(name, position)
                position += len(raw) + 1
                try:
                    entry = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    out.append((line_at, entry))
            after = format_cursor(name, position)
        return out, after


def parse_trailer(message: str, key: str) -> str | None:
    match = re.search(rf"^{re.escape(key)}:\s*(.+?)\s*$", message or "", re.M)
    return match[1] if match else None


# ============================================================================= units

@dataclass
class Unit:
    kind: str                     # "program", "dock", or "earlier" (an earlier-record Dock, about to be archived)
    root_id: str
    core: str | None = None       # its AP-ID (an earlier-record Dock: its program's)
    folder: str | None = None
    program_root: str | None = None   # an earlier-record Dock's program root
    archive: str | None = None        # the archive file a leaving unit goes to, when known


@dataclass
class Pending:
    first: float
    last: float
    first_at: str
    paths: list = field(default_factory=list)
    deletes: set = field(default_factory=set)
    writes: int = 0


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
    full: bool = False
    staged_dir: Path | None = None
    staged_files: dict[str, Path] = field(default_factory=dict)
    moves: list[tuple[str, str]] = field(default_factory=list)
    deletes: set = field(default_factory=set)
    structural_removed: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    reason: str = ""
    journal_through: str | None = None
    promote_journal_through: str | None = None
    advance_cursor: str | None = None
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
#   comment=nexus-data's engine: splits every export, sweep and checkpoint unit into Prepare (holding only run.lock: journal, Workflowy reads/renders staged under .git/nexus-export/render/<unit>/) and Apply (holding writer.lock via Repo.bulk: reconcile folder by AP-ID with HEAD, recompute removals, promote+commit under the unified Journal-Through trailer rule, advance cursor, drain pending foreground requests); releases writer.lock between units; housekeeping runs outside both locks.,
# ]
class Exporter:
    def __init__(self, repo: Repo, source, settings: Settings, *, journal: Journal | None = None, clock=time.time,
                 log=print, memory_state_dir: Path | None = None):
        self.repo = repo
        self.source = source
        self.settings = settings
        self.journal = journal
        self.clock = clock
        self.log = log
        self.memory_state_dir = Path(memory_state_dir) if memory_state_dir is not None else None
        self._dirs = None
        self._housekeeping_due = False

    # ------------------------------------------------------------------ local state, inside .git
    def _state_path(self) -> Path:
        return self.repo.state_dir() / "state.json"

    def state(self) -> dict:
        try:
            return json.loads(self._state_path().read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}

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
        if units.pop(unit.root_id, None) is not None:
            self.save_state(units=units)

    def cursor(self) -> str | None:
        """The journal position everything before which is committed: the newest export commit's Journal-Through
        reachable from HEAD (request commits carry none), or the local state cursor (whichever is later)."""
        committed = parse_trailer(self.repo.latest_export_message(), "Journal-Through")
        local = self.state().get("cursor")
        return max((c for c in (committed, local) if c), key=cursor_key, default=None)

    # ------------------------------------------------------------------ finding folders by AP-ID
    def _load_index(self) -> dict:
        """The root manifest; a repository with committed export content but no manifest is refused, never
        read as empty (a fresh repository bootstraps to an empty index)."""
        if (self.repo.path / "manifest.json").is_file():
            return M.load_index_manifest(self.repo.path)
        if self.repo.ls_files("programs") or self.repo.ls_files("docks") or self.repo.ls_files("reports"):
            raise M.ManifestMissingError(
                "Root manifest.json is missing beside committed export content; "
                "run `oc.sh export manifest-backfill` first.")
        return M.empty_index_manifest(L.iso_utc(self.clock()))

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
        core = unit.core
        if not core:
            return None
        entry = (self._load_index().get("units") or {}).get(core)
        return entry.get("folder") if entry and entry.get("unit_kind") == unit.kind else None

    # ------------------------------------------------------------------ stage helper (prepare phase)
    def _stage_file(self, staged_dir: Path, staged_files: dict[str, Path], rel: str, data: bytes) -> None:
        target = staged_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        side = target.with_name(f".{target.name}.stage-tmp")
        side.write_bytes(data)
        os.replace(side, target)
        staged_files[rel] = target

    # ------------------------------------------------------------------ one unit (prepare + apply)
    async def prepare_unit(self, unit: Unit, *, paths=None, deletes=(), reason: str, journal_through: str | None,
                           promote_journal_through=_UNSET, advance_cursor: str | None = None,
                           full: bool = False, extra_files: dict[str, bytes] | None = None,
                           extra_records: list[dict] | None = None,
                           archived=None, leaving: dict | None = None) -> PreparedUnit:
        """Prepare one unit outside writer.lock (holding only run.lock): daemon reads/renders staged under
        .git/nexus-export/render/<unit>/; touches zero working-tree paths and makes zero Git writes."""
        promo_through = journal_through if promote_journal_through is _UNSET else promote_journal_through
        prepared = PreparedUnit(
            unit=unit, reason=reason, journal_through=journal_through, promote_journal_through=promo_through,
            advance_cursor=advance_cursor, deletes=set(deletes or ()), leaving=leaving, full=full,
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
        if unit.kind == "program" and L.has_tag(root.name, L.OPT_OUT_TAG):
            prepared.skipped = "#git--none"
            return prepared
        if unit.kind == "dock" and not L.has_tag(root.name, L.DOCK_TAG):
            prepared.skipped = "the Dock no longer carries #git--nexus"
            return prepared
        quick = unit.kind == "program" and self.is_quick(root)
        prepared.quick = quick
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
        preview_removed = self.journaled_removals(promote_from or folder, prepared.deletes, nodes)
        if promote_from:
            preview_removed = [folder + p[len(promote_from):] for p in preview_removed]
        if not chapters and L.holds_unit(root):
            chapters, full = True, True  # a program or tagged Dock inside keeps its own folder, never copied
            if f"{folder}/PROGRAM.md" in committed:
                structural_removed.append(f"{folder}/PROGRAM.md")
        if not chapters:
            data = None
            if L.visible_bytes(root) < 2 * self.settings.cap:  # far past the cap: no whole-program render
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
                prepared, committed, paths, full, preview_removed,
                archived=archived or {}, head_folder=promote_from or folder,
            )
        if unit.kind == "program":
            card = next((c for c in root.children if not c.completed and L.has_tag(c.name, L.CARD_TAG)), None)
            self._stage_file(
                staged_dir, prepared.staged_files, f"{folder}/CARD.md",
                L.card_text(unit.core, root.title, "quick" if quick else "full",
                            root.created, root.id, card.note if card else None),
            )
        return prepared

    async def _prepare_chapters(self, prepared: PreparedUnit, committed: set[str], paths, full: bool,
                                preview_removed: list[str], *, archived: dict, head_folder: str) -> None:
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
        placement = L.place(root, folder, dirs_by_ident)
        dirty = set()
        for path_ids in paths or ():
            owner = L.record_owner(list(path_ids), placement)
            if owner:
                dirty.add(owner)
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
            prepared.manifest_records.append({
                "path": target,
                "node_uuid": node.id,
                "ap_id": anchor_ids.canonical_ap(L.ap_of(node.name)),
                "record_kind": M.infer_record_kind(node.name, node.record_kind),
                "export_state": "frozen" if L.is_frozen(node.name) else "live",
                "created_at": L.iso_utc(node.created),
                "archived_to": None,
            })
            if full or not current or record_id in dirty:
                body = await self.source.render(node.id)
                state = "frozen" if L.is_frozen(node.name) else "live"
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
                if child.completed or L.is_program_root(child.name):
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
    #   comment=Publish the unit and root manifests under writer.lock. Carry identifier-named HTML report inventories from committed HEAD only even when their working files are being revised or removed; other artifacts come from this unit apply. This also adopts a report landed before its first unit export without staging report bytes.,
    # ]
    def publish_manifests(self, prepared: PreparedUnit, folder: str, removed, artifacts) -> list[str]:
        """Write this unit's manifest and the root index inside the caller's writer.lock; return both paths to stage.
        Report inventories come from HEAD, never from an unfinished or mid-revision working folder.
        A manifest equal to the committed one ignoring updated_at keeps its stamp, so an unchanged unit writes nothing."""
        unit, root = prepared.unit, prepared.root
        if prepared.folder_at_prepare is None:
            existing = None  # a genuinely brand-new unit: nothing to carry over
        else:
            # An existing — or just-promoted — unit: promote() has already committed the remapped manifest
            # under the new folder, and it is the only source of the carried-over non-live records and docks.
            existing = self._load_unit_manifest(folder, advertised=True)
        ap = L.ap_of(root.name)
        core = ap or root.id.replace("-", "")[:8].lower()
        live_records = [dict(record) for record in prepared.manifest_records]
        live_paths = {record["path"] for record in live_records}
        extra_paths = {record["path"] for record in prepared.extra_records}
        dropped = set(removed or ()) | {src for src, _ in prepared.moves}
        records = live_records + [dict(record) for record in prepared.extra_records]
        for record in (existing or {}).get("records") or ():
            path = str(record.get("path") or "")
            if path in live_paths or path in extra_paths or path in dropped:
                continue
            carried = dict(record)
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
        """The typed `not_found` fallback's manifests: the archived pages join the unit's records with their
        destination, and the root index entry follows; staged under the caller's Repo.bulk()."""
        unit_manifest = self._load_unit_manifest(folder, advertised=True)
        if unit_manifest is None:
            return
        paths = {record["path"] for record in extra_records}
        records = [dict(record) for record in unit_manifest.get("records") or ()
                   if record.get("path") not in paths]
        records.extend({**record, "archived_to": archive} for record in extra_records)
        unit_manifest["records"] = records
        unit_manifest["updated_at"] = L.iso_utc(self.clock())
        index = self._load_index()
        M.upsert_index_entry(index, unit_manifest, updated_at=unit_manifest["updated_at"])
        M.atomic_write_manifest(self.repo, f"{folder}/manifest.json", unit_manifest)
        M.atomic_write_manifest(self.repo, "manifest.json", index)
        self.repo.add([f"{folder}/manifest.json", "manifest.json"])

    def apply_unit(self, prepared: PreparedUnit, out: Outcome) -> str:
        """Apply one prepared unit under writer.lock (Repo.bulk()): reconcile folder with HEAD, recompute
        removals against HEAD, promote+commit under the unified Journal-Through rule, advance cursor, drain
        pending requests, release writer.lock. Returns 'ok' or 'reprepare'."""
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
                    self.promote(prepared.unit, prepared.promote_from, prepared.promote_journal_through, out)
                folder = prepared.folder
                head_committed = set(self.repo.ls_files(folder))
                removed = [p for p in prepared.structural_removed if p in head_committed]
                removed += self.journaled_removals(folder, prepared.deletes, prepared.nodes)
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
                                           prepared.journal_through, notes, leaving=prepared.leaving)
                    out.commit = self.repo.commit(message, allow_empty=bool(prepared.leaving))
                    out.commits += 1
                    out.lines = changes
                self.remember(prepared.unit)
                if prepared.advance_cursor:
                    local = self.state().get("cursor")
                    new_cursor = max((c for c in (local, prepared.advance_cursor) if c), key=cursor_key)
                    self.save_state(cursor=new_cursor)
                self._record_apply_time(time.perf_counter() - apply_started)
                self._drain_under_writer()
                return "ok"
            except BaseException:
                try:
                    self.repo.reset_index()
                except GitError:
                    pass
                raise
            finally:
                self._dirs = None

    # @beacon[
    #   id=oc-export@export_unit,
    #   slice_labels=opc-export,
    #   kind=ast,
    #   comment=One program or tagged Dock brought up to date in two phases: prepare_unit (outside writer.lock: daemon reads/renders staged under .git/nexus-export/render/<unit>/) then apply_unit (under Repo.bulk() writer.lock: reconcile folder from the root manifest, re-prepare once outside writer if moved, recompute removals, publish <unit>/manifest.json and the root manifest in the same commit, promotion+unit commits under the unified Journal-Through rule, advance cursor, drain pending requests, release writer). A failed prepare writes nothing; a unit gone from Workflowy keeps its files.,
    # ]
    async def export_unit(self, unit: Unit, *, paths=None, deletes=(), reason: str, journal_through: str | None,
                          promote_journal_through=_UNSET, advance_cursor: str | None = None,
                          full: bool = False, extra_written=(), extra_files: dict[str, bytes] | None = None,
                          extra_records: list[dict] | None = None,
                          archived=None, leaving: dict | None = None) -> Outcome:
        """Bring one program (or tagged Dock) up to date via Prepare (no writer) -> Apply (writer.lock)."""
        started = time.perf_counter()
        out = Outcome(unit=unit.core or unit.root_id[:8])
        staged_dirs: list[Path] = []
        # Back-compat for callers passing extra_written paths already on disk: read bytes for staging.
        merged_extra = dict(extra_files or {})
        for rel in extra_written or ():
            if rel not in merged_extra:
                full_path = self.repo.path / rel
                if full_path.is_file():
                    merged_extra[rel] = full_path.read_bytes()
        try:
            for attempt in range(2):
                prepared = await self.prepare_unit(
                    unit, paths=paths, deletes=deletes, reason=reason, journal_through=journal_through,
                    promote_journal_through=promote_journal_through, advance_cursor=advance_cursor,
                    full=full, extra_files=merged_extra, extra_records=extra_records, archived=archived,
                    leaving=leaving,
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
        except Exception as error:  # noqa: BLE001 — one program's failure never commits half of it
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

    @staticmethod
    def is_quick(root: L.Node) -> bool:
        from oc_common import quick_policy
        return quick_policy(html.unescape(root.note or "")) is not None

    # @beacon[
    #   id=oc-export@promote,
    #   slice_labels=opc-export,
    #   kind=ast,
    #   comment=The one promotion move out of quick/ as a rename-only commit inside apply_unit's writer hold, carrying the two manifests changed with it (folder, program_profile "full", and every card/book/index/record/dock/artifact path remapped): its Journal-Through obeys the unified trailer rule (earliest first-write among later ripe, unripe, failed, and the promoted unit itself) so a failure before the unit's content commit leaves the cursor at or before this unit's first write.,
    # ]
    def promote(self, unit: Unit, folder: str, journal_through: str | None, out: Outcome) -> str:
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
                   f"Reason: promoted to the full procedure (a commit of renames only)\n"
                   + (f"Journal-Through: {journal_through}\n" if journal_through else ""))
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

    def journaled_removals(self, folder: str, deletes, nodes) -> list[str]:
        """A file is removed only for a journaled delete of an unfrozen page: the unit manifest names the file the
        page had and whether it was frozen, so no Git search or file header is read."""
        unit_manifest = self._load_unit_manifest(folder)
        if unit_manifest is None:
            return []
        out = []
        for node_id in deletes or ():
            if node_id in nodes:
                continue  # still there (deleted and restored, or a different subtree)
            for record in unit_manifest.get("records") or ():
                if record.get("node_uuid") == node_id and record.get("export_state") != "frozen":
                    out.append(record["path"])
        return out

    def message(self, unit, root, changes, reason, journal_through, notes, *, leaving=None) -> str:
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
        if journal_through:
            body.append(f"Journal-Through: {journal_through}")
        return "\n".join(body) + "\n"

    # ------------------------------------------------------------------ the timer's tick
    # @beacon[
    #   id=oc-export@tick,
    #   slice_labels=opc-export,
    #   kind=ast,
    #   comment=One timer tick, holding only run.lock: drains pending foreground requests first (taking writer.lock only when pending exist), reads the write journal from the cursor, marks ripe units (quiet 2 min or waiting 15 min), and exports each oldest first via Prepare (outside writer) then Apply (under Repo.bulk()); unified Journal-Through rule puts a promotion rename commit at or before the promoted unit's first write; saves cursor after each apply and at end of tick.,
    # ]
    async def tick(self) -> list[Outcome]:
        self.drain_pending()
        if self.journal is None:
            return []
        cursor = self.cursor()
        if cursor is None:
            end = self.journal.end()
            self.save_state(cursor=end)
            self.log(f"journal: starting at its end {end}; the sweep covers what came before")
            return []
        lines, end = self.journal.read(cursor)
        units = self.units()
        pending: dict[str, Pending] = {}
        now = self.clock()
        for at, line in lines:
            if line.get("outcome") != "accepted":
                continue
            target, tags = line.get("target"), line.get("tags") or []
            when = parse_time(line.get("t")) or now
            if target and L.ROOT_TAG in tags and target not in units and L.OPT_OUT_TAG not in tags:
                units[target] = Unit(kind="program", root_id=target)
            chains = [list(line.get("ancestors") or [])]
            if line.get("parent_ancestors") is not None:
                chains.append(list(line.get("parent_ancestors") or []) + [target])
            for chain in chains:
                owner = next((nid for nid in reversed(chain) if nid in units), None)
                if owner is None:
                    continue
                entry = pending.get(owner)
                if entry is None:
                    entry = pending[owner] = Pending(first=when, last=when, first_at=at)
                entry.last = max(entry.last, when)
                entry.paths.append(chain)
                entry.writes += 1
                if line.get("kind") == "delete" and target:
                    entry.deletes.add(target)
        ripe = sorted((rid for rid, p in pending.items()
                       if now - p.last >= self.settings.quiet or now - p.first >= self.settings.wait),
                      key=lambda rid: cursor_key(pending[rid].first_at))
        waiting = [p.first_at for rid, p in pending.items() if rid not in ripe]
        outcomes = []
        for index, rid in enumerate(ripe):
            later = [pending[r].first_at for r in ripe[index + 1:]] + waiting
            through = min(later, key=cursor_key) if later else end
            p = pending[rid]
            promote_through = min([p.first_at] + later, key=cursor_key)
            outcome = await self.export_unit(
                units[rid], paths=p.paths, deletes=p.deletes, journal_through=through,
                promote_journal_through=promote_through, advance_cursor=through,
                reason=f"journal: {p.writes} write{'s' if p.writes != 1 else ''}, "
                       f"{'quiet two minutes' if now - p.last >= self.settings.quiet else 'fifteen minutes waiting'}",
            )
            outcomes.append(outcome)
            if outcome.error:
                waiting.append(p.first_at)
        failed_at = [pending[o_rid].first_at for o_rid, o in zip(ripe, outcomes) if o.error]
        keep = [p.first_at for rid, p in pending.items() if rid not in ripe] + failed_at
        self.save_state(cursor=min(keep, key=cursor_key) if keep else end, last_tick=now)
        return outcomes

    # ------------------------------------------------------------------ the nightly sweep
    async def discover(self) -> list[Unit]:
        """Every live program Room's indexed inventory lists (sealed ones included: a sealed root not yet archived still
        exports), a root tagged #git--none skipped; plus every Dock already exported."""
        import oc_seal_status
        found = []
        for core in sorted(await oc_seal_status.program_cores(include_sealed=True)):
            root = await self.source.read_root(f"[ap:{core}]")
            if root.get("error") or root.get("archived") or not root.get("id"):
                continue
            name = root.get("name") or ""
            if L.is_program_root(name) and not L.has_tag(name, L.OPT_OUT_TAG):
                found.append(Unit(kind="program", root_id=root["id"], core=core))
        found += [u for u in self.units().values() if u.kind == "dock"]
        return found

    # @beacon[
    #   id=oc-export@sweep,
    #   slice_labels=opc-export,
    #   kind=ast,
    #   comment=The nightly sweep (the first run at or after 03:00 Eastern, or run --sweep), under run.lock: discovers and prepares/applies every live program and exported Dock unit by unit (releasing writer.lock between units), applies STARRED.md as a unit, updates sweep state, and marks housekeeping due so cmd_run spawns git gc at idle priority AFTER releasing run.lock.,
    # ]
    async def sweep(self, reason: str = "nightly sweep", only: list[Unit] | None = None) -> list[Outcome]:
        start = self.journal.end() if self.journal else None
        through = self.cursor()
        units = only if only is not None else await self.discover()
        outcomes = []
        for unit in units:
            outcomes.append(await self.export_unit(unit, reason=reason, journal_through=through, full=True))
        if only is None:
            outcomes.append(self.write_starred(through))
            self._housekeeping_due = True
            changes = {"last_sweep": self.clock(), "last_sweep_day": f"{L.eastern(self.clock()):%Y-%m-%d}"}
            if start and not any(o.error for o in outcomes):
                changes["cursor"] = max((c for c in (start, self.state().get("cursor")) if c), key=cursor_key)
            self.save_state(**changes)
        return outcomes

    def write_starred(self, through) -> Outcome:
        """Prepare STARRED.md outside writer.lock (under run.lock), then apply under Repo.bulk()."""
        out = Outcome(unit="STARRED.md")
        staged_dir = None
        try:
            import oc_history_settings
            settings = oc_history_settings.load()
            stars = set(_mark_cores(settings.mark_path("stars"), "pins"))
            pins = set(_mark_cores(settings.mark_path("showcase"), "showcase"))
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
                            f"nexus-data · STARRED.md · {len(rows)} programs\n\nReason: nightly sweep\n"
                            + (f"Journal-Through: {through}\n" if through else ""))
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

    # ------------------------------------------------------------------ now, the checkpoint, and dir
    # @beacon[
    #   id=oc-export@now,
    #   slice_labels=opc-export,
    #   kind=ast,
    #   comment=oc.sh export now HANDLE --reason, and the checkpoint before an archive's delete: every program (or Dock tagged #git--nexus) at, above or beneath the handle exported in full, and every earlier-record Dock beneath it rendered into its program's folder (export_earlier); leaving=True marks each commit with an Archive line, made even when nothing changed, naming the file the delete names when the checkpoint passes one (a retried piece's -retry-N export), else the cut receipt's. Raises ExportFailed when any of them fails, so the delete fails closed.,
    # ]
    async def now(self, handle: str, reason: str, *, leaving: bool = False, archive: str | None = None) -> list[Outcome]:
        units = await self.units_for(handle)
        outcomes = []
        for unit in units:
            if unit.kind == "earlier":
                if archive:  # the file this delete names wins over the cut receipt's first file
                    unit.archive = archive
                outcomes.append(await self.export_earlier(unit, reason=f"now: {reason}", journal_through=self.cursor()))
                continue
            gone = {"subject": "leaves Workflowy", "archive": archive} if leaving else None
            outcomes.append(await self.export_unit(unit, reason=f"now: {reason}", journal_through=self.cursor(),
                                                   full=True, leaving=gone))
        failed = [o for o in outcomes if o.error]
        if failed:
            raise ExportFailed("; ".join(f"{o.unit}: {o.error}" for o in failed))
        return outcomes

    async def units_for(self, handle: str) -> list[Unit]:
        """The program or tagged Dock holding a handle (the innermost one), else every program, tagged Dock and
        earlier-record Dock at or beneath it (completed ones too: they leave with the rest)."""
        rows = await self.source.ancestors(handle)
        chain = [r for r in rows if r.get("id")]
        for row in reversed(chain):
            name = row.get("name") or ""
            if L.is_program_root(name):
                return [] if L.has_tag(name, L.OPT_OUT_TAG) else [Unit("program", row["id"], L.ap_of(name))]
            if L.is_dock(name) and L.has_tag(name, L.DOCK_TAG):
                return [Unit("dock", row["id"], L.ap_of(name))]
        if not chain:
            raise ExportFailed(f"{handle}: not found")
        records = await self.source.records(chain[-1]["id"])
        cuts = earlier_index()
        found = []
        for row in records:
            name = row.get("name") or ""
            if L.has_tag(name, L.OPT_OUT_TAG):
                continue
            if L.is_program_root(name):
                found.append(Unit("program", row["id"], L.ap_of(name)))
            elif L.is_dock(name) and L.has_tag(name, L.DOCK_TAG):
                found.append(Unit("dock", row["id"], L.ap_of(name)))
            else:
                earlier = earlier_unit(row, cuts)
                if earlier:
                    found.append(earlier)
        return found

    # @beacon[
    #   id=oc-export@export_earlier,
    #   slice_labels=opc-export,
    #   kind=ast,
    #   comment=The checkpoint for an earlier-record Dock about to be archived: renders every page outside writer.lock (in-memory/render scratch), then applies into the program's folder under Repo.bulk() (a page's file is found by the unit manifest, a nested page gets its own file, README marks archived, the manifest records archived_to; one commit with an Archive line). When the program is gone (not_found), commits the pages alone under Repo.bulk() and carries them into both manifests there too.,
    # ]
    async def export_earlier(self, unit: Unit, *, reason: str, journal_through: str | None) -> Outcome:
        started = time.perf_counter()
        out = Outcome(unit=f"{unit.core} (earlier record)")
        try:
            records = await self.source.records(unit.root_id)
            dock, _ = L.build_tree(records, unit.root_id)
            program = Unit("program", unit.program_root, unit.core)
            self._dirs = None
            folder = self.find_folder(program)
            if folder is None:
                first = await self.export_unit(program, reason=reason, journal_through=journal_through, full=True)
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
                    "path": target, "node_uuid": page.id,
                    "ap_id": anchor_ids.canonical_ap(L.ap_of(page.name)),
                    "record_kind": M.infer_record_kind(page.name, page.record_kind),
                    "export_state": state, "created_at": L.iso_utc(page.created), "archived_to": None,
                })
                lines.append(target)
            archive = unit.archive or "an archive file"
            number = EARLIER_NAME.search(L.name_text(dock.name))
            leaving = {"subject": f"earlier record{f', cut at -{number[1]}' if number else ''} · "
                                  f"{len(pages)} page{'s' if len(pages) != 1 else ''} archived to {archive}",
                       "archive": archive, "lines": lines}
            program.folder = folder
            result = await self.export_unit(program, reason=reason, journal_through=journal_through,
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
                            + f"\nReason: {reason}\nArchive: {archive}\n"
                            + (f"Journal-Through: {journal_through}\n" if journal_through else ""),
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
        except Exception as error:  # noqa: BLE001 — nothing half-committed; the archive is refused and retries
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
    #   comment=oc.sh export dir and the HTML door find an existing identifier folder first without a daemon call when token is given; otherwise create it under its program or tagged Dock or standalone reports/yyyy/mm. Nothing is committed here; identifier-named report folders are committed only by commit_artifact through html land.,
    # ]
    async def folder_for(self, handle: str, *, token: str | None = None) -> Path:
        """oc.sh export dir: the folder for a page's artifacts, named by `token` (a report's own AP-ID) when given,
        else by the page's own AP-ID or uuid8. A folder of that name that already exists is the answer, wherever its
        program's folder has moved; otherwise ‹unit folder›/artifacts/‹ident›/ for a page in a program or tagged Dock
        (the unit's own AP for the root), else reports/‹yyyy›/‹mm›/‹ident›/. The folder is created; nothing is
        committed until commit_artifact through oc.sh html land."""
        if token is not None and (found := artifact_dir(self.repo.path, token)) is not None:
            return found
        rows = [r for r in await self.source.ancestors(handle) if r.get("id")]
        if not rows:
            raise ExportFailed(f"{handle}: not found", code="not_found")
        target = rows[-1]
        if token is None:
            token = L.ap_of(target.get("name")) or target["id"].replace("-", "")[:8]
            if ARTIFACT_IDENT.fullmatch(token) and (found := artifact_dir(self.repo.path, token)) is not None:
                return found
        for row in reversed(rows):
            name = row.get("name") or ""
            kind = "program" if L.is_program_root(name) else ("dock" if L.is_dock(name) and L.has_tag(name, L.DOCK_TAG) else None)
            if not kind:
                continue
            unit = Unit(kind, row["id"], L.ap_of(name))
            folder = self.find_folder(unit)
            if folder is None:
                records = await self.source.records(row["id"])
                root, _ = L.build_tree(records, row["id"])
                folder = (L.program_folder(root.created, unit.core, root.name, self.is_quick(root))
                          if kind == "program" else L.dock_folder(unit.core, root.name))
            path = self.repo.path / folder / "artifacts" / token
            path.mkdir(parents=True, exist_ok=True)
            return path
        day = L.eastern(self.clock())
        path = self.repo.path / "reports" / f"{day:%Y}" / f"{day:%m}" / token
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _publish_artifact_manifests(self, rel: Path, paths: list[str]) -> None:
        """Carry one artifact folder into its unit's manifest and the root index (inside the caller's writer.lock);
        the root manifest is staged only when its bytes changed. A standalone reports/ artifact carries no unit.
        An advertised unit's manifest must exist (ManifestMissingError otherwise): a genuinely empty repository
        bootstraps, while a pre-manifest repository with export content is refused until
        `oc.sh export manifest-backfill` runs."""
        ident = rel.name
        prefix = rel.as_posix().rstrip("/") + "/"
        rel_files = sorted(path[len(prefix):] for path in paths if path.startswith(prefix))
        index = self._load_index()
        unit_core = M.unit_ident_for_path(index, rel.as_posix())
        if unit_core:
            folder = str(((index.get("units") or {}).get(unit_core) or {}).get("folder") or "")
            unit_manifest = self._load_unit_manifest(folder, advertised=True)
            if unit_manifest is None:
                raise M.ManifestMissingError(
                    f"the root manifest names no folder for {unit_core}; run `oc.sh export manifest-backfill` first.")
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
    #   comment=Commit one artifact folder now, including tracked files gone from that folder, in a commit of its own under the caller's writer lock (Repo.foreground() via gitwriter's artifact applier or direct caller), carrying the folder into <unit>/manifest.json and the root manifest. Request-driven commits carry Request: <id> and no Journal-Through trailer. Every existing file up to the 5 MB limit, never a .nexus-tmp; nothing staged, no commit (None). No other folder is staged.,
    # ]
    def commit_artifact(self, folder: Path, *, title: str, reason: str,
                        request_id: str | None = None, carry_journal_through: bool = True) -> str | None:
        """One artifact folder (a report's, named by its identifier), committed now; the commit, or None when nothing
        changed, including tracked removals inside this folder only. The caller holds writer.lock."""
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
            through = self.cursor() if (carry_journal_through and not request_id) else None
            body = [f"{ident} · HTML report · {' '.join(str(title).split())}", ""]
            for line in self.repo.staged_names():
                status, _, path = line.partition("\t")
                body.append(f"{status[:1].lower()}  {path.replace(chr(9), ' → ')}")
            body += ["", f"Reason: {' '.join(str(reason).split())}"]
            if through:
                body.append(f"Journal-Through: {through}")
            if request_id:
                body.append(f"Request: {request_id}")
            return self.repo.commit("\n".join(body) + "\n")
        except Exception:
            self.repo.reset_index()
            raise


def gone_error(error: Exception) -> bool:
    """Final answers for a node no longer live in Workflowy, including an archived read-only root.
    Its archive checkpoint already committed it; forget the watched unit without touching its files or marks."""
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


def earlier_index() -> dict[str, dict]:
    """The cut ledger's earlier-record Docks: {dock uuid: its cut receipt} (program, root, file)."""
    try:
        import oc_archive_cut
        events = oc_archive_cut.ledger_read()
    except Exception:  # noqa: BLE001 — no ledger: the Dock's name and note still tie it to its program
        return {}
    return {e["dock"]: e for e in events if e.get("event") == "cut" and e.get("dock")}


def earlier_unit(row: dict, cuts: dict) -> Unit | None:
    """An earlier-record Dock tied to its program by the cut ledger's dock and root, else by its name and note."""
    receipt = cuts.get(row.get("id"))
    if receipt and receipt.get("root"):
        core = re.sub(r"^\[ap:|\]$", "", str(receipt.get("program") or "")) or None
        file = re.split(r"[\\/]", str(receipt.get("file") or ""))[-1] or None
        return Unit("earlier", row["id"], core, program_root=receipt["root"], archive=file)
    name, note = L.name_text(row.get("name")), html.unescape(row.get("note") or "")
    match = EARLIER_NOTE.search(note) if EARLIER_NAME.search(name) else None
    if not match:
        return None
    handle = match[1]
    core = re.sub(r"^\[ap:|\]$", "", handle) if handle.startswith("[ap:") else None
    return Unit("earlier", row["id"], core.upper() if core else None, program_root=handle)


def _mark_cores(path, key) -> list[str]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    marks = data.get(key) if isinstance(data, dict) else None
    return [k.split(":", 1)[1] for k in (marks or {}) if isinstance(k, str) and k.startswith("program:")]


def parse_time(text) -> float | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


# ============================================================================= the timer

def render_units(user: str, home: str) -> dict[str, str]:
    launcher = str(stable_entry("scripts/oc.sh", origin=__file__)).replace("\\", "\\\\").replace('"', '\\"') \
        .replace("%", "%%").replace("$", "$$")
    return {name: (HERE / "systemd" / name).read_text(encoding="utf-8")
            .replace("@OC_SH@", launcher).replace("@USER@", user).replace("@HOME@", home)
            for name in (f"{UNIT}.service", f"{UNIT}.timer")}


def sudo(*command, input_text=None) -> str:
    done = subprocess.run(["sudo", "-n", *command], input=input_text, capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError(f"sudo {' '.join(command)}: {(done.stderr or done.stdout or '').strip()[:300]}")
    return done.stdout


def timer_state() -> dict:
    def ask(*args):
        done = subprocess.run(["systemctl", *args, f"{UNIT}.timer"], capture_output=True, text=True, timeout=30)
        return done.stdout.strip() or done.stderr.strip()
    installed = (UNIT_DIR / f"{UNIT}.timer").exists()
    return {"installed": installed, "enabled": ask("is-enabled") if installed else "not installed",
            "active": ask("is-active") if installed else "inactive"}


# @beacon[
#   id=oc-export@timer,
#   slice_labels=opc-export,opc-runtime-code,
#   kind=ast,
#   comment=Installs export system units bound to the canonical stable_entry oc.sh path so each timer tick dispatches published origin/main; preserves reload, off-by-default install and on/off/status behavior.,
# ]
def timer(action: str) -> int:
    import pwd
    if action == "install":
        if os.geteuid() == 0:
            raise RuntimeError("run --install as the user the export runs as (it uses sudo -n itself), not as root")
        user, home = pwd.getpwuid(os.getuid()).pw_name, str(Path.home())
        for name, content in render_units(user, home).items():
            target = UNIT_DIR / name
            current = target.read_text(encoding="utf-8") if target.exists() else None
            if current != content:
                sudo("tee", str(target), input_text=content)
                sudo("chmod", "0644", str(target))
                print(f"installed {target}")
        sudo("systemctl", "daemon-reload")
        print("installed; the timer is OFF until `oc.sh export timer --on` (Dan's word)")
    elif action == "on":
        sudo("systemctl", "enable", "--now", f"{UNIT}.timer")
    elif action == "off":
        sudo("systemctl", "disable", "--now", f"{UNIT}.timer")
    state = timer_state()
    print(f"timer {UNIT}.timer: installed {'yes' if state['installed'] else 'no'} · enabled {state['enabled']} · "
          f"active {state['active']}")
    return 0


# ============================================================================= S10.6 status record & churn_7d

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


# @beacon[
#   id=oc-export@write_status,
#   slice_labels=opc-export,opc-stores,
#   kind=ast,
#   comment=Atomically writes ~/.local/state/opencode-companion/export/status.json after every export run: folds 24h apply durations and Repo.foreground() waits, active pending request counts/age, 7-day record churn (churn_7d), and E: view publication fields (view_head, view_behind_s, view_blocked, late_e_artifacts when configured).,
# ]
def write_status(repo: Repo, *, ok: bool, run_s: float, error: str | None = None,
                 memory_state_dir: Path | None = None, status_path: Path | None = None,
                 now: float | None = None, view_status: dict | None = None) -> dict:
    """Write S10.6/S10.5's status record atomically for S0's nexus:write, nexus:view and store:nexus-data lines."""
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
    record = {
        "at": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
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
    target = Path(status_path) if status_path is not None else export_status_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    side = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    side.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(side, target)
    return record


# @beacon[
#   id=oc-export@publish_view,
#   slice_labels=opc-export,opc-stores,
#   kind=ast,
#   comment=Read-only E: clone fast-forward publication entry point delegating to oc_export_relocate.publish_view; takes no lock on the Linux copy, never overwrites or restores E: files, and raises/clears one nexus:view standing item on block/resume.,
# ]
def publish_view(repo: Repo, settings: Settings | None = None, *, view_path: Path | None = None,
                 paused: bool | None = None, now: float | None = None, intake=None,
                 state_path: Path | None = None) -> dict | None:
    """Fast-forward the configured read-only E: clone from the Linux authoritative copy."""
    import oc_export_relocate as R
    if settings is None and view_path is None:
        settings = load_settings()
    target_view = view_path if view_path is not None else (settings.view_repository if settings else None)
    is_paused = paused if paused is not None else (bool(settings.view_paused) if settings else False)
    return R.publish_view(repo, target_view, paused=is_paused, now=now, intake=intake, state_path=state_path)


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


def _memory_state_for_repo(repo: Repo) -> Path | None:
    """Resolve the matching memory state_dir only when memory config targets this same nexus-data repo."""
    override = os.environ.get("OC_MEMORY_STATE_DIR")
    if override:
        return Path(override)
    if os.environ.get("OC_EXPORT_SETTINGS"):
        # Isolated export settings (tests or scratch repos) must never inherit the live user's
        # ~/.local/state/opencode-companion/memory through memory.config.load()'s settings fallback.
        return None
    try:
        from memory import config as mem_config
        cfg = mem_config.load()
        nexus = Path(cfg["nexus_data"])
        if nexus.resolve() == repo.path.resolve():
            return Path(cfg["state_dir"])
    except Exception:  # noqa: BLE001
        return None
    return None


# ============================================================================= the CLI

def open_repo(settings: Settings, *, create: bool) -> Repo:
    repo = Repo(settings.repository)
    if not settings.configured:
        if not create:
            raise NotSetUp(f"the export is not set up ({settings_path()} does not exist): `oc.sh export run` creates "
                           f"the repository at {settings.repository}")
        repo.init()
        settings.configured = True
        save_settings(settings)
        print(f"created {settings.repository} and {settings_path()}")
    elif not repo.exists():
        raise ExportFailed(f"the export is set up but its repository {settings.repository} is missing")
    return repo


@contextlib.asynccontextmanager
async def _run_lock_async(repo: Repo, wait: float):
    """Acquire run.lock (never writer.lock) asynchronously up to wait seconds; fails closed with Busy."""
    deadline = time.monotonic() + wait
    cm = None
    while True:
        cm = repo.run_lock(wait=False)
        try:
            cm.__enter__()
            break
        except Busy:
            if time.monotonic() >= deadline:
                raise
            await asyncio.sleep(0.1)
    try:
        yield repo
    finally:
        cm.__exit__(None, None, None)


# @beacon[
#   id=oc-export@checkpoint,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=The delete checkpoint (one hook, fail closed): called first by oc_freeze.archive_delete with the archive's own Workflowy connection. Not set up → None. Set up → takes run.lock (never writer.lock) up to NOW_LOCK_WAIT and runs now(), which prepares each unit outside writer.lock and applies under Repo.bulk(); fails closed with ExportFailed or Busy.,
# ]
async def checkpoint(wf, handle: str, *, archive: str | None = None, reason: str | None = None):
    if not settings_path().exists():
        return None
    settings = load_settings()
    repo = Repo(settings.repository)
    if not repo.exists():
        raise ExportFailed(f"the export is set up but its repository {settings.repository} is missing")
    async with _run_lock_async(repo, NOW_LOCK_WAIT):
        exporter = Exporter(repo, Source(wf, render_scratch_dir(repo)), settings,
                            journal=Journal(journal_folder()), log=lambda *a: None,
                            memory_state_dir=_memory_state_for_repo(repo))
        name = re.split(r"[\\/]", str(archive))[-1] if archive else None
        return await exporter.now(handle, reason or f"before the archive deletes {handle}", leaving=True, archive=name)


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


async def with_source(repo: Repo, settings: Settings, body, *, journal=True):
    from oc_view import Workflowy
    async with Workflowy() as wf:
        source = Source(wf, render_scratch_dir(repo))
        exporter = Exporter(repo, source, settings, journal=Journal(journal_folder()) if journal else None)
        return await body(exporter)


# @beacon[
#   id=oc-export@cmd_run,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=The timer's entry (oc-export.service, every minute): takes run.lock non-blocking (skips when held), drains pending foreground memory requests before Workflowy connect, runs tick() and due sweep() (each unit prepares outside writer.lock and applies under Repo.bulk()), publishes the read-only E: clone via publish_view when configured, writes S10.6/S10.5 export/status.json, releases run.lock, and after sweep spawns idle-priority git gc outside both locks: --auto for the writable repo and plain gc for the configured view clone.,
# ]
def cmd_run(args) -> int:
    settings = load_settings()
    created = not settings.configured
    repo = open_repo(settings, create=True)
    try:
        run_cm = repo.run_lock(wait=False)
        run_cm.__enter__()
    except Busy:
        print("another export is running: this tick skips")
        return 0
    started = time.perf_counter()
    mem_state = _memory_state_for_repo(repo)
    ran_sweep = False
    run_ok = True
    run_error: str | None = None
    outcomes: list[Outcome] = []
    try:
        if mem_state is not None:
            Exporter(repo, None, settings, memory_state_dir=mem_state).drain_pending()

        async def body(exporter: Exporter):
            nonlocal ran_sweep
            if exporter.memory_state_dir is None and mem_state is not None:
                exporter.memory_state_dir = mem_state
            result = await exporter.tick()
            if args.sweep or (exporter.sweep_due() and not created):  # the creating run only sets the cursor
                result += await exporter.sweep("run --sweep" if args.sweep else "nightly sweep")
                ran_sweep = True
            return result

        outcomes = asyncio.run(with_source(repo, settings, body))
        if mem_state is not None:
            Exporter(repo, None, settings, memory_state_dir=mem_state).drain_pending()
        print_outcomes(outcomes)
        failed = [o for o in outcomes if o.error]
        if failed:
            run_ok = False
            run_error = "; ".join(f"{o.unit}: {o.error}" for o in failed)[:400]
        return 1 if failed else 0
    except Exception as error:  # noqa: BLE001
        run_ok = False
        run_error = f"{type(error).__name__}: {str(error)[:300]}"
        raise
    finally:
        view_status = None
        if settings.view_repository is not None:
            try:
                view_status = publish_view(repo, settings)
            except Exception as error:  # noqa: BLE001
                print(f"publish_view: {error}", file=sys.stderr)
        with contextlib.suppress(Exception):
            write_status(repo, ok=run_ok, run_s=time.perf_counter() - started, error=run_error,
                         memory_state_dir=mem_state, view_status=view_status)
        run_cm.__exit__(None, None, None)
        if ran_sweep:
            try:
                repo.housekeeping(detach=True)
            except Exception as error:  # noqa: BLE001
                print(f"housekeeping: {error}", file=sys.stderr)
            if settings.view_repository is not None:
                try:
                    Repo(settings.view_repository).housekeeping(detach=True, auto=False)
                except Exception as error:  # noqa: BLE001
                    print(f"view housekeeping: {error}", file=sys.stderr)


def cmd_now(args) -> int:
    settings = load_settings()
    repo = open_repo(settings, create=False)
    mem_state = _memory_state_for_repo(repo)
    with repo.run_lock(wait_s=NOW_LOCK_WAIT):
        async def body(exporter: Exporter):
            if exporter.memory_state_dir is None and mem_state is not None:
                exporter.memory_state_dir = mem_state
            return await exporter.now(args.handle, args.reason)
        outcomes = asyncio.run(with_source(repo, settings, body))
        print_outcomes(outcomes)
        if not outcomes:
            print(f"nothing exported at, above or beneath {args.handle}")
        return 0


def cmd_dir(args) -> int:
    settings = load_settings()
    repo = open_repo(settings, create=False)
    path = asyncio.run(with_source(repo, settings, lambda e: e.folder_for(args.handle), journal=False))
    print(path)
    return 0


def cmd_status(args) -> int:
    settings = load_settings()
    report = {"configured": settings.configured, "repository": str(settings.repository), "settings": str(settings_path())}
    repo = Repo(settings.repository)
    report["exists"] = repo.exists()
    if repo.exists():
        exporter = Exporter(repo, None, settings, journal=Journal(journal_folder()))
        head = repo.git("log", "-1", "--format=%H%x00%cI%x00%s") if repo.head() else ""
        sha, _, rest = head.strip().partition("\x00")
        when, _, subject = rest.partition("\x00")
        cursor, end = exporter.cursor(), exporter.journal.end()
        behind = None
        if cursor and end:
            c_name, c_off = cursor_key(cursor)
            e_name, e_off = cursor_key(end)
            behind = (e_off - c_off) if c_name == e_name else None
        state = exporter.state()
        units = exporter.units()
        stale = []
        for message in repo.log_messages("Moved-From:"):
            old = parse_trailer(message, "Moved-From")
            if old and (repo.path / old).exists():
                stale.append(old)
        report.update(head=sha[:12], head_time=when, head_subject=subject, cursor=cursor, journal_end=end,
                      journal_bytes_behind=behind, last_tick=state.get("last_tick"),
                      last_sweep=state.get("last_sweep"), programs=sum(1 for u in units.values() if u.kind == "program"),
                      docks=sum(1 for u in units.values() if u.kind == "dock"),
                      written_to_old_places=stale)
    try:
        report["timer"] = timer_state()
    except (OSError, subprocess.SubprocessError):
        report["timer"] = {"installed": None}
    status_rec = None
    try:
        sp = export_status_path()
        if sp.is_file():
            status_rec = json.loads(sp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status_rec = None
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
        return 0
    print(f"nexus-data · {'set up' if settings.configured else 'NOT set up'} · {settings.repository}"
          + ("" if report["exists"] else " (missing)"))
    if report.get("head"):
        print(f"  last commit {report['head']} · {report['head_time']} · {report['head_subject']}")
        lag = report["journal_bytes_behind"]
        print(f"  journal covered through {report['cursor']} · end {report['journal_end']}"
              + (f" · {lag:,} bytes behind" if isinstance(lag, int) else ""))
        tick = report.get("last_tick")
        sweep = report.get("last_sweep")
        print(f"  last tick {datetime.fromtimestamp(tick).isoformat(timespec='seconds') if tick else 'never'} · "
              f"last sweep {datetime.fromtimestamp(sweep).isoformat(timespec='seconds') if sweep else 'never'} · "
              f"{report['programs']} programs, {report['docks']} Docks known")
        for old in report["written_to_old_places"]:
            print(f"  ⚠️  files written to a folder that moved out of quick/: {old}")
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
    return 0


def main(argv=None) -> int:
    from oc_common import prose_flag
    parser = argparse.ArgumentParser(prog="oc.sh export", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="verb", required=True)
    run = sub.add_parser("run", help="the timer's tick (and the nightly sweep when due)")
    run.add_argument("--sweep", action="store_true", help="run the full sweep now")
    now = sub.add_parser("now", help="the checkpoint: export everything at, above or beneath a handle, now")
    now.add_argument("handle")
    prose_flag(now, "--reason", required=True, help="why this checkpoint runs, in your own words")
    folder = sub.add_parser("dir", help="the folder for a page's artifacts and reports")
    folder.add_argument("handle")
    status = sub.add_parser("status", help="set up?, the last commit, the journal, the timer, E: view")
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
    tm = sub.add_parser("timer", help="the system timer: --install (off) | --on | --off | --status")
    group = tm.add_mutually_exclusive_group(required=True)
    for flag in ("install", "on", "off", "status"):
        group.add_argument(f"--{flag}", action="store_const", const=flag, dest="action")
    backfill = sub.add_parser("manifest-backfill",
                              help="one-time: build the nexus-export manifests for committed nexus-data")
    backfill.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.verb == "run":
            return cmd_run(args)
        if args.verb == "now":
            return cmd_now(args)
        if args.verb == "dir":
            return cmd_dir(args)
        if args.verb == "status":
            return cmd_status(args)
        if args.verb == "relocate":
            return cmd_relocate(args)
        if args.verb == "manifest-backfill":
            summary = M.backfill_from_git(open_repo(load_settings(), create=False), dry_run=args.dry_run)
            print(json.dumps(summary, indent=2))
            return 0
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
