#!/usr/bin/env python3
"""Explicit archive cut, --move-root-to, protected cut-Dock export, strict cuts.jsonl ledger, and reply-only ScryArtifacts (U7-P3).

First-class NEXUS freeze register and Room (engine.sqlite3) authority only:
  - oc.sh archive_cut [ap:P] --pages H... (--target D | --create-target --parent P [--name T]) [--apply]
  - oc.sh archive_cut --move-root-to DEST [ap:P] [--apply]
  - oc.sh archive_cut export DOCK [--apply]
  - oc.sh archive_cut export DOCK --record-receipt FILE --apply
  - oc.sh archive_cut ledger-repair [--apply]
  - oc.sh archive_cut [ap:P] --attest-snapshot FILE --attest-dock DOCK [--attest-apply]

Dry run by default. Every mutating act attests its caller via aligned I-3, validates all
handles and NEXUS freeze register locks before any create or move, runs a non-deduplicated
cache refresh, enforces strict fail-closed cuts.jsonl receipts (zero private flock files),
and deletes exported cut Docks strictly via oc_freeze.archive_delete with unconditional
verified_export.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import signal
import sys
import tempfile
from typing import Any, Mapping, Sequence

import anchor_ids
import nexus_adapter
import oc_freeze
import oc_history_settings
import oc_seal_status
from workflowy_invocation import WorkflowyToolError, tool_error


def title(row: Mapping[str, Any]) -> str:
    """Ordinary title without leading AP-ID or trailing tags."""
    text = str(row.get("title") or row.get("name") or "")
    return re.sub(r"\s+#[\w-]+", "", re.sub(r"^\[ap:[^\]]+\]\s*", "", text)).strip()


def unix_time(value: Any) -> float | None:
    """Normalize seconds, milliseconds, or ISO-8601 timestamp into Unix seconds."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) / 1000.0 if abs(float(value)) > 1e11 else float(value)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            num = float(text)
            return num / 1000.0 if abs(num) > 1e11 else num
        except ValueError:
            pass
        iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def subtree_ids(identifier: str, children: Mapping[Any, Sequence[str]]) -> list[str]:
    """Iterative preorder traversal of reachable node ids under identifier."""
    out: list[str] = []
    seen: set[str] = set()
    stack = [identifier]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        out.append(current)
        stack.extend(reversed(children.get(current) or ()))
    return out


def parent_cycles(records: Sequence[Mapping[str, Any]]) -> list[list[str]]:
    """Detect any parent-pointer cycle among raw record dicts."""
    parent_of = {
        str(r["id"]): (r.get("parent_id") if r.get("parent_id") is not None else r.get("parentId"))
        for r in records
        if isinstance(r, Mapping) and r.get("id")
    }
    cycles: list[list[str]] = []
    state: dict[str, int] = {}  # 1 = visiting, 2 = done
    for node in parent_of:
        if state.get(node) == 2:
            continue
        path: list[str] = []
        index: dict[str, int] = {}
        cur: Any = node
        while cur in parent_of and state.get(str(cur), 0) == 0:
            s = str(cur)
            state[s] = 1
            index[s] = len(path)
            path.append(s)
            cur = parent_of[s]
        if cur is not None and str(cur) in index:
            cycles.append(path[index[str(cur)]:])
        for s in path:
            state[s] = 2
    return cycles

SCRY_DIR = Path("/mnt/c/tmp")
DEFAULT_LEDGER_PATH = Path.home() / ".local/state/opencode-companion/archive/cuts.jsonl"
_SCRY_ARTIFACTS: ContextVar[ScryArtifacts | None] = ContextVar("archive_cut_scry_artifacts", default=None)

_AP_RE = re.compile(r"^(?:\[ap:([A-Za-z0-9]{3,})\]|ap:([A-Za-z0-9]{3,})|([A-Za-z0-9]{6}))$", re.ASCII)


# -----------------------------------------------------------------------------
# Named errors
# -----------------------------------------------------------------------------


class CutRefused(RuntimeError):
    """Fail-closed refusal of a cut, move-root, export, or receipt act."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class LedgerError(CutRefused):
    """Strict cuts.jsonl refusal naming line/offset and damaged pieces."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        offset: int | None = None,
        line: int | None = None,
        pieces: list[dict[str, Any]] | None = None,
    ) -> None:
        self.offset = offset
        self.line = line
        self.pieces = list(pieces or ())
        super().__init__(code, message)


class LedgerMalformedError(LedgerError):
    """A complete cuts.jsonl line is not one valid JSON object."""


class LedgerTornTailError(LedgerError):
    """The final cuts.jsonl line lacks a trailing newline."""


class LedgerRepairConflictError(LedgerError):
    """An existing repair side file holds bytes different from the damaged piece."""


# -----------------------------------------------------------------------------
# Helpers & aligned I-3 attestation
# -----------------------------------------------------------------------------


def _canonical_program(value: Any) -> tuple[str, str]:
    if not isinstance(value, str):
        raise CutRefused("invalid_argument", f"malformed program handle: {value!r}")
    match = _AP_RE.fullmatch(value.strip())
    if match is None:
        raise CutRefused("invalid_argument", f"malformed program handle: {value!r}")
    core = next(part for part in match.groups() if part).upper()
    return f"[ap:{core}]", core


def attest_caller(
    *,
    required_seats: Sequence[str],
    store: Any = None,
    env: Mapping[str, Any] | None = None,
) -> str:
    """Attest caller via aligned I-3 (session_identity + check_caller + holds)."""
    from engine.identity import IdentityRefused, session_identity
    from engine.state import StateRefused
    from engine.state.sessions import check_caller, holds
    from engine.store import Store

    try:
        sid = session_identity(env)
    except IdentityRefused as error:
        raise CutRefused(error.code, error.message) from None

    opened = Store.reader(raise_on_stale=True) if store is None else None
    active = store if store is not None else opened
    try:
        with active.read_snapshot() as snap:
            tx = oc_freeze._SnapshotTx(snap)
            try:
                check_caller(tx, sid, env=env)
            except StateRefused as error:
                raise CutRefused(error.code, error.message) from None
            if required_seats and not any(holds(tx, sid, seat) for seat in required_seats):
                wanted = " or ".join(required_seats)
                raise CutRefused(
                    "seat_not_held",
                    f"caller {sid} does not hold required seat ({wanted})",
                )
    finally:
        if opened is not None:
            opened.close()
    return sid


def _require_program_in_room(prog_handle: str, *, room: Any = None) -> dict[str, Any]:
    from engine.room import Room

    opened = Room.open() if room is None else None
    active = opened if opened is not None else room
    try:
        ans = active.program(prog_handle, live=False)
    finally:
        if opened is not None:
            opened.store.close()
    if not isinstance(ans, dict) or ans.get("ok") is not True or ans.get("error"):
        err = ans.get("error") if isinstance(ans, dict) and isinstance(ans.get("error"), dict) else {}
        code = (ans.get("code") if isinstance(ans, dict) else None) or err.get("code") or "room_unavailable"
        msg = (ans.get("message") if isinstance(ans, dict) else None) or err.get("message") or str(ans)
        raise CutRefused(str(code), f"Room.program({prog_handle}): {msg}")
    data = ans.get("data")
    if not isinstance(data, dict):
        raise CutRefused("room_unavailable", f"Room.program({prog_handle}) returned non-dict data")
    return data


async def jcall(wf: Any, family: str, verb: str, params: dict[str, Any], *, on_reply=None) -> dict[str, Any]:
    text = await wf.call(family, verb, params)
    try:
        data = json.loads(text)
    except (TypeError, ValueError) as error:
        raise WorkflowyToolError(f"{family}.{verb}: unreadable reply: {str(text)[:400]}") from error
    if isinstance(data, dict) and on_reply is not None:
        on_reply(data)
    err = tool_error(data) if isinstance(data, dict) else {}
    if not isinstance(data, dict) or err or data.get("success") is not True:
        raise WorkflowyToolError(f"{family}.{verb}: {str(text)[:400]}", error=err or None)
    return data


async def cache_refresh(wf: Any) -> dict[str, Any]:
    """Run one non-deduplicated system.cache.refresh; refuse deduplicated replies fail-closed."""
    reply = await jcall(wf, "system", "cache.refresh", {})
    if reply.get("deduplicated"):
        raise CutRefused(
            "cache_refresh_deduplicated",
            "system.cache.refresh joined an earlier download; non-deduplicated refresh required",
        )
    return reply


def created_id(ack: dict[str, Any]) -> str | None:
    detail = ack.get("detail") if isinstance(ack.get("detail"), dict) else {}
    return detail.get("uuid") or ack.get("uuid") or (detail.get("root_node_ids") or [None])[0]


def created_ap_id(ack: dict[str, Any]) -> str | None:
    detail = ack.get("detail") if isinstance(ack.get("detail"), dict) else {}
    ap = detail.get("ap_id") or ack.get("ap_id")
    if not isinstance(ap, str) or not ap.strip():
        return None
    ap = ap.strip()
    return ap if ap.startswith("[ap:") else f"[ap:{ap}]"


def _retry_name(path: Path) -> Path:
    """Return path if unused, else <stem>-retry-N<suffix> without overwriting or unlinking kept exports."""
    if not os.path.lexists(path):
        return path
    stem = path.stem
    suffix = path.suffix or ".json"
    n = 1
    while True:
        candidate = path.with_name(f"{stem}-retry-{n}{suffix}")
        if not os.path.lexists(candidate):
            return candidate
        n += 1


def workflowy_folder(library_dir: str | Path | None = None) -> PureWindowsPath:
    """The Manager Library's workflowy/ folder as the Windows path the daemon writes to."""
    base = str(library_dir) if library_dir is not None else oc_history_settings.load().library_dir
    parts = PurePosixPath(base, "workflowy").parts
    if len(parts) > 3 and parts[:2] == ("/", "mnt") and len(parts[2]) == 1:
        return PureWindowsPath(parts[2].upper() + ":\\", *parts[3:])
    return PureWindowsPath(*parts)


def archive_target(
    root: dict[str, Any],
    number: int | None = None,
    now: datetime | None = None,
    *,
    library_dir: str | Path | None = None,
) -> tuple[str, PureWindowsPath, Path]:
    """Return (archive_name, Windows path, local path) without overwriting existing files."""
    now = now or datetime.now(timezone.utc)
    raw_title = root.get("title") or title(root) or "archive"
    head = raw_title.split(" — ", 1)[0].strip()
    base = raw_title if number is None else f"{head} · earlier record, cut at -{number:03d}"
    slug = re.sub(r"[^a-z0-9]+", "-", head.lower()).strip("-")
    if len(slug) > 60:
        slug = slug[:60].rsplit("-", 1)[0]
    ap = re.search(r"\[ap:([^\]]+)\]", root.get("ap_id") or "")
    ident = ap[1] if ap else str(root.get("uuid") or root.get("id") or "root")[:8]
    stem = (
        f"program-{slug or 'untitled'}-{ident}"
        if number is None
        else f"{slug or 'program'}-{ident}-earlier-record-{number:03d}"
    )
    local_dir = Path(library_dir if library_dir is not None else oc_history_settings.load().library_dir) / "workflowy"
    win_dir = workflowy_folder(library_dir)
    for name_suffix, file_suffix in (
        ("", ""),
        (f" · {now:%Y-%m-%d}", f"-{now:%Y%m%d}"),
        (f" · {now:%Y-%m-%d %H%M%S}Z", f"-{now:%Y%m%dT%H%M%S}Z"),
    ):
        filename = stem + file_suffix + ".json"
        if not os.path.lexists(local_dir / filename):
            return base + name_suffix, win_dir / filename, local_dir / filename
    candidate = _retry_name(local_dir / f"{stem}.json")
    return base, win_dir / candidate.name, candidate


# -----------------------------------------------------------------------------
# Reply-only ScryArtifacts & scry_source (U7-P3; preserves signature for oc_seal & oc_archive)
# -----------------------------------------------------------------------------


# @beacon[
#   id=oc-archive-cut@ScryArtifacts,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Reply-only scry artifact lifecycle owning solely its own temporary run directory (explicit directory or SCRY_DIR, zero env overrides) and unlinking a keystone copy ONLY when named directly in that node.scry call's keystone_backup_path reply field validated inside nexus_backups without following symlinks.,
# ]
class ScryArtifacts:
    """Own one temporary run directory and any exact keystone_backup_path named in a scry reply."""

    def __init__(self, directory: str | Path | None = None, keep: bool = False) -> None:
        self.base = Path(directory) if directory is not None else SCRY_DIR
        self.keep = keep
        self.directory: Path | None = None
        self.directories: set[Path] = set()
        self.keystones: set[Path] = set()
        self.scry_bytes = 0
        self.removed_scry_bytes = 0
        self.removed_keystone_bytes = 0

    def output(self) -> Path:
        if self.directory is None:
            self.base.mkdir(parents=True, exist_ok=True)
            self.directory = Path(tempfile.mkdtemp(prefix="oc-archive-cut-", dir=self.base))
        directory = Path(tempfile.mkdtemp(prefix="scry-", dir=self.directory))
        self.directories.add(directory)
        return directory / "inventory.terrain.json"

    @staticmethod
    def local_path(value: Any) -> Path:
        """Translate a daemon drive path without resolving its leaf symlink."""
        windows = PureWindowsPath(str(value))
        path = (
            Path("/mnt", windows.drive[0].lower(), *windows.parts[1:])
            if re.fullmatch(r"[a-zA-Z]:", windows.drive)
            else Path(str(value))
        )
        return Path(os.path.abspath(path))

    def keystone(self, reply: Mapping[str, Any]) -> Path | None:
        """Own ONLY the exact path returned in this node.scry reply's keystone_backup_path field."""
        value = reply.get("keystone_backup_path") if isinstance(reply, Mapping) else None
        if not isinstance(value, str) or not value.strip():
            return None
        path = self.local_path(value)
        print(f"KEYSTONE: {path} (reply: {value})", flush=True)
        if "nexus_backups" not in path.parts[:-1]:
            print(f"WARN: keystone outside nexus_backups; not deleted: {path}", flush=True)
            return None
        for ancestor in path.parents:
            if ancestor.is_symlink():
                print(f"WARN: keystone path traverses symlink ancestor {ancestor}; not deleted: {path}", flush=True)
                return None
        self.keystones.add(path)
        return path

    def size(self, path: Path) -> int:
        try:
            return path.stat().st_size
        except FileNotFoundError:
            return 0
        except OSError as error:
            print(f"WARN: cleanup size unavailable: {path}: {error}", flush=True)
            return 0

    def directory_bytes(self, directory: Path) -> int:
        total = 0

        def unreadable(error: OSError) -> None:
            if not isinstance(error, FileNotFoundError):
                print(f"WARN: cleanup listing unavailable: {error}", flush=True)

        for parent, _, files in os.walk(directory, onerror=unreadable):
            total += sum(self.size(Path(parent) / name) for name in files)
        return total

    def remove_directory(self, directory: Path) -> None:
        before = self.directory_bytes(directory)
        try:
            shutil.rmtree(directory)
        except FileNotFoundError:
            self.directories.discard(directory)
        except OSError as error:
            print(f"WARN: scry cleanup failed: {directory}: {error}", flush=True)
        else:
            self.directories.discard(directory)
        after = self.directory_bytes(directory)
        self.removed_scry_bytes += max(0, before - after)

    def remove_keystone(self, path: Path) -> None:
        size = self.size(path)
        try:
            path.unlink()
        except FileNotFoundError:
            self.keystones.discard(path)
        except OSError as error:
            print(f"WARN: keystone cleanup failed: {path}: {error}", flush=True)
        else:
            self.removed_keystone_bytes += size
            self.keystones.discard(path)

    def consumed(self, output: Path, keystone: Path | None) -> None:
        self.scry_bytes += self.directory_bytes(output.parent)
        if not self.keep:
            self.remove_directory(output.parent)
            if keystone is not None:
                self.remove_keystone(keystone)

    def close(self) -> None:
        if self.directory is None:
            return
        if self.keep:
            print(f"KEPT SCRY: {self.directory} (including owned keystones)", flush=True)
            return
        for directory in list(self.directories):
            self.remove_directory(directory)
        for path in list(self.keystones):
            self.remove_keystone(path)
        self.remove_directory(self.directory)
        print(
            f"CLEANUP: removed {self.removed_scry_bytes + self.removed_keystone_bytes} B "
            f"(scry {self.removed_scry_bytes} B; keystones {self.removed_keystone_bytes} B)",
            flush=True,
        )


@contextmanager
def scry_artifacts(directory: str | Path | None = None, keep: bool = False):
    """Reuse the run owner, or give an imported reader its own finally cleanup."""
    existing = _SCRY_ARTIFACTS.get()
    if existing is not None:
        yield existing
        return
    owner = ScryArtifacts(directory, keep)
    token = _SCRY_ARTIFACTS.set(owner)
    try:
        yield owner
    finally:
        try:
            owner.close()
        finally:
            _SCRY_ARTIFACTS.reset(token)


def with_scry_artifacts(function):
    @wraps(function)
    async def wrapped(*args, **kwargs):
        with scry_artifacts(kwargs.get("scry_dir"), kwargs.get("keep_scry", False)):
            return await function(*args, **kwargs)

    return wrapped


@with_scry_artifacts
async def scry_source(
    wf: Any,
    program: str,
    *,
    read_route: str = "file",
    scry_dir: str | Path | None = None,
    depth: int | None = None,
    keep_scry: bool = False,
):
    """Consume one node.scry and clean its own temp dir plus any reply-named keystone copy."""
    params: dict[str, Any] = {"root_handle": program, "allow_anchor_dock": True, "size_limit": 0}
    terrain, output = None, None
    if depth is not None:
        params["depth"] = depth
    artifacts = _SCRY_ARTIFACTS.get()
    if read_route == "file":
        assert artifacts is not None
        output = artifacts.output()
        params.update({"size_limit": sys.maxsize, "output_file": str(output)})
    keystone: Path | None = None

    def returned(reply: dict[str, Any]) -> None:
        nonlocal keystone
        if artifacts is not None:
            keystone = artifacts.keystone(reply)

    try:
        reply = await jcall(wf, "node", "scry", params, on_reply=returned if output is not None else None)
        if output is not None:
            terrain = json.loads(output.read_text(encoding="utf-8"))
        return reply, terrain, output if output is not None and artifacts is not None and artifacts.keep else None
    finally:
        if output is not None and artifacts is not None:
            artifacts.consumed(output, keystone)


# -----------------------------------------------------------------------------
# Strict cuts.jsonl ledger (O_APPEND + fsync, fail-closed read, atomic 6-step repair)
# -----------------------------------------------------------------------------


def ledger_path(path: str | Path | None = None) -> Path:
    """Return explicit ledger path or the fixed default cuts.jsonl path (zero ambient env overrides)."""
    return Path(path) if path is not None else DEFAULT_LEDGER_PATH


def _fsync_dir(directory: Path) -> None:
    fd = os.open(str(directory), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def inspect_ledger(path: str | Path | None = None) -> dict[str, Any]:
    """Read raw cuts.jsonl bytes and classify clean receipts vs malformed lines and torn tails.

    Absent file returns empty events/pieces; any other OSError propagates loudly.
    """
    target = ledger_path(path)
    try:
        raw = target.read_bytes()
    except FileNotFoundError:
        return {
            "path": target,
            "exists": False,
            "raw": b"",
            "events": [],
            "clean_chunks": [],
            "pieces": [],
        }

    events: list[dict[str, Any]] = []
    clean_chunks: list[bytes] = []
    pieces: list[dict[str, Any]] = []

    offset = 0
    lineno = 0
    total = len(raw)
    while offset < total:
        lineno += 1
        nl = raw.find(b"\n", offset)
        if nl == -1:
            chunk = raw[offset:]
            pieces.append({
                "kind": "torn",
                "line": lineno,
                "offset": offset,
                "length": len(chunk),
                "sha256": hashlib.sha256(chunk).hexdigest(),
                "raw": chunk,
            })
            break
        chunk = raw[offset : nl + 1]
        try:
            decoded = chunk[:-1].decode("utf-8")
            obj = json.loads(decoded)
        except (UnicodeDecodeError, ValueError):
            obj = None
        if not isinstance(obj, dict):
            pieces.append({
                "kind": "malformed",
                "line": lineno,
                "offset": offset,
                "length": len(chunk),
                "sha256": hashlib.sha256(chunk).hexdigest(),
                "raw": chunk,
            })
        else:
            events.append(obj)
            clean_chunks.append(chunk)
        offset = nl + 1

    return {
        "path": target,
        "exists": True,
        "raw": raw,
        "events": events,
        "clean_chunks": clean_chunks,
        "pieces": pieces,
    }


# @beacon[
#   id=oc-archive-cut@ledger_read,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Strict cuts.jsonl reader: absent file returns empty list, non-ENOENT OSErrors raise loudly, any non-object JSON line raises LedgerMalformedError (ledger_malformed with line and byte offset), and any trailing bytes without newline raise LedgerTornTailError (ledger_torn_tail with byte offset).,
# ]
def ledger_read(path: str | Path | None = None) -> list[dict[str, Any]]:
    """Read every receipt from cuts.jsonl; refuse malformed lines or torn tails loudly."""
    info = inspect_ledger(path)
    pieces = info["pieces"]
    if pieces:
        malformed = [p for p in pieces if p["kind"] == "malformed"]
        if malformed:
            first = malformed[0]
            raise LedgerMalformedError(
                "ledger_malformed",
                f"{info['path']}: malformed JSON object at line {first['line']} (byte offset {first['offset']})",
                offset=first["offset"],
                line=first["line"],
                pieces=pieces,
            )
        torn = pieces[0]
        raise LedgerTornTailError(
            "ledger_torn_tail",
            f"{info['path']}: torn tail without trailing newline at byte offset {torn['offset']} (line {torn['line']})",
            offset=torn["offset"],
            line=torn["line"],
            pieces=pieces,
        )
    return info["events"]


# @beacon[
#   id=oc-archive-cut@ledger_append,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Single-line O_APPEND + fsync receipt writer for cuts.jsonl: refuses ledger_torn_tail if existing file does not end with newline so damaged bytes are never joined to a new receipt, then writes one UTF-8 JSON object line in one os.write call and fsyncs before returning.,
# ]
def ledger_append(event: dict[str, Any], *, path: str | Path | None = None) -> dict[str, Any]:
    """Append one JSON object receipt in one O_APPEND write + fsync; refuse torn tails."""
    if not isinstance(event, dict):
        raise ValueError("ledger event must be a dict")
    target = ledger_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    if target.exists():
        size = target.stat().st_size
        if size > 0:
            with target.open("rb") as probe:
                probe.seek(size - 1)
                last = probe.read(1)
            if last != b"\n":
                raise LedgerTornTailError(
                    "ledger_torn_tail",
                    f"{target}: last byte is not newline (size {size}); run archive_cut ledger-repair first",
                    offset=size,
                )

    record = {"at": datetime.now(timezone.utc).isoformat(), **event}
    payload = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        written = os.write(fd, payload)
        if written != len(payload):
            raise OSError(f"short write to {target}: wrote {written} of {len(payload)} bytes")
        os.fsync(fd)
    finally:
        os.close(fd)
    return record


# @beacon[
#   id=oc-archive-cut@ledger_repair,
#   slice_labels=opc-archive,
#   kind=ast,
#   comment=Explicit 6-step crash-safe cuts.jsonl repair (role:primary via aligned I-3 on --apply): preserves every malformed line or torn tail into exact cuts.jsonl.<kind>-<offset>-<sha256> side files via exclusive temp + fsync + non-replacing link + dir fsync (refusing ledger_repair_conflict on mismatched existing side bytes), then atomically replaces cuts.jsonl with clean lines plus one repair receipt and fsyncs the directory.,
# ]
def ledger_repair(
    *,
    apply: bool = False,
    path: str | Path | None = None,
    actor: str | None = None,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
    _step_hook=None,
) -> dict[str, Any]:
    """Inspect or repair damaged pieces in cuts.jsonl without deleting damaged bytes."""
    target = ledger_path(path)
    info = inspect_ledger(target)
    pieces = info["pieces"]
    summary_pieces = [
        {
            "kind": p["kind"],
            "line": p["line"],
            "offset": p["offset"],
            "length": p["length"],
            "sha256": p["sha256"],
            "file": f"{target.name}.{p['kind']}-{p['offset']}-{p['sha256']}",
        }
        for p in pieces
    ]

    if not apply:
        return {
            "path": str(target),
            "apply": False,
            "damaged": summary_pieces,
            "clean_count": len(info["events"]),
            "repaired": False,
        }

    who = actor if actor is not None else attest_caller(required_seats=("role:primary",), store=store, env=env)
    if not pieces:
        return {
            "path": str(target),
            "apply": True,
            "damaged": [],
            "clean_count": len(info["events"]),
            "repaired": False,
            "by": who,
        }

    directory = target.parent
    directory.mkdir(parents=True, exist_ok=True)

    # Step (1): write each damaged piece exclusively to its deterministic temp name and fsync it.
    tmp_paths: list[tuple[dict[str, Any], Path, Path]] = []
    for piece, meta in zip(pieces, summary_pieces):
        tmp = directory / f"{target.name}.repair-tmp-{piece['offset']}-{piece['sha256']}"
        side = directory / meta["file"]
        tmp.unlink(missing_ok=True)
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        try:
            view = memoryview(piece["raw"])
            sent = 0
            while sent < len(view):
                sent += os.write(fd, view[sent:])
            os.fsync(fd)
        finally:
            os.close(fd)
        tmp_paths.append((piece, tmp, side))
    if _step_hook is not None:
        _step_hook(1)

    # Step (2): non-replacing link to each side file (comparing bytes if already present), then unlink temp.
    for piece, tmp, side in tmp_paths:
        if not os.path.lexists(side):
            os.link(str(tmp), str(side))
        else:
            existing_bytes = side.read_bytes()
            if existing_bytes != piece["raw"]:
                tmp.unlink(missing_ok=True)
                raise LedgerRepairConflictError(
                    "ledger_repair_conflict",
                    f"side file {side} already exists with different bytes; ledger untouched",
                    offset=piece["offset"],
                    line=piece["line"],
                    pieces=summary_pieces,
                )
        tmp.unlink(missing_ok=True)
    if _step_hook is not None:
        _step_hook(2)

    # Step (3): fsync directory so every side-file binding is durable before modifying cuts.jsonl.
    _fsync_dir(directory)
    if _step_hook is not None:
        _step_hook(3)

    # Step (4): write clean lines + one repair receipt to exclusive cuts.jsonl.repair-new and fsync it.
    repair_receipt = {
        "at": datetime.now(timezone.utc).isoformat(),
        "event": "repair",
        "pieces": [
            {
                "kind": m["kind"],
                "offset": m["offset"],
                "length": m["length"],
                "sha256": m["sha256"],
                "file": m["file"],
            }
            for m in summary_pieces
        ],
        "by": who,
    }
    repair_line = (json.dumps(repair_receipt, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    new_bytes = b"".join(info["clean_chunks"]) + repair_line
    new_path = directory / f"{target.name}.repair-new"
    new_path.unlink(missing_ok=True)
    fd = os.open(str(new_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        view = memoryview(new_bytes)
        sent = 0
        while sent < len(view):
            sent += os.write(fd, view[sent:])
        os.fsync(fd)
    finally:
        os.close(fd)
    if _step_hook is not None:
        _step_hook(4)

    # Step (5): atomic replace over cuts.jsonl.
    os.replace(str(new_path), str(target))
    if _step_hook is not None:
        _step_hook(5)

    # Step (6): fsync directory to persist replacement.
    _fsync_dir(directory)
    if _step_hook is not None:
        _step_hook(6)

    return {
        "path": str(target),
        "apply": True,
        "damaged": summary_pieces,
        "clean_count": len(info["events"]),
        "repaired": True,
        "receipt": repair_receipt,
        "by": who,
    }


def recorded_placements(events: Sequence[dict[str, Any]], root_id: str, program_ap: str):
    """Return ({root: [placement records...]}, {dock: [moved root uuids...]}) from cuts.jsonl events."""
    by_root: dict[str, list[dict[str, Any]]] = {}
    cut_order: dict[str, list[str]] = {}
    event_order: dict[str, list[str]] = {}
    for position, event in enumerate(events):
        if not isinstance(event, dict) or event.get("program") not in (program_ap, root_id):
            continue
        dock = event.get("dock")
        items = event.get("placements")
        if not isinstance(items, list):
            items = []
        source = "placement" if event.get("event") == "placement" else "cut"
        for item in items:
            if not isinstance(item, dict) or not item.get("root"):
                continue
            by_root.setdefault(str(item["root"]), []).append({
                "placement": {key: item.get(key) for key in ("original_parent", "after", "before")},
                "source": source,
                "dock": dock,
                "position": position,
            })
        if dock is None:
            continue
        order = event.get("frozen_roots") or [
            item.get("root") for item in items if isinstance(item, dict) and item.get("root")
        ]
        target = cut_order if event.get("event") == "cut" else event_order
        merged = target.setdefault(str(dock), [])
        merged.extend(str(root) for root in order if str(root) not in merged)
    dock_order = dict(event_order)
    for dock, order in cut_order.items():
        if order:
            dock_order[dock] = order
    return by_root, dock_order


# -----------------------------------------------------------------------------
# Explicit Cut, --move-root-to, Export Cut Dock, Record Receipt, Offline Attestation
# -----------------------------------------------------------------------------


def _ancestry_ids(rows: Sequence[dict[str, Any]]) -> list[str]:
    return [str(row["id"]) for row in rows]


async def _resolve_live_ancestry(wf: Any, handle: str, *, label_name: str) -> tuple[str, list[dict[str, Any]]]:
    root = await oc_seal_status.read_root(wf, handle)
    if root["error"] == "unreadable":
        raise CutRefused("source_not_found", f"{label_name} {handle}: not found")
    if root["error"] == "transient":
        raise CutRefused("source_transient_error", f"{label_name} {handle}: {root.get('detail')}")
    if root["error"]:
        raise CutRefused(str(root["error"]), f"{label_name} {handle}: {root.get('detail')}")
    if root["archived"] is True:
        raise CutRefused("source_already_archived", f"{label_name} {handle}: already archived")
    try:
        rows = await oc_seal_status.ancestors_via_verb(wf, handle)
    except (
        oc_seal_status.AncestorReadError,
        oc_seal_status.AncestorCycleError,
        oc_seal_status.AncestorDepthLimitError,
    ) as error:
        raise CutRefused("ancestry_unreadable", f"{label_name} {handle}: {error}") from None
    return str(rows[-1]["id"]), rows


# @beacon[
#   id=oc-archive-cut@apply_cut,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Explicit caller-named cut (dry run default): attests caller (program seat or role:primary) via aligned I-3, checks Room.program and cuts.jsonl integrity before any effect, runs non-deduplicated cache.refresh, validates all handles for non-overlap, ancestry, already_in_target retry skip, and NEXUS freeze.status/verify BEFORE dock.create or any node.move, refuses container_create_uncertain on lost dock.create reply with zero moves, and appends one fsynced cuts.jsonl receipt.,
# ]
async def apply_cut(
    wf: Any,
    program: str,
    pages: Sequence[str],
    *,
    target: str | None = None,
    create_target: bool = False,
    parent: str | None = None,
    name: str | None = None,
    apply: bool = False,
    room: Any = None,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
    ledger: str | Path | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Validate and optionally execute an explicit caller-named frozen-page cut."""
    prog_handle, _ = _canonical_program(program)
    if not pages:
        raise CutRefused("invalid_argument", "at least one page handle is required (--pages / --handles)")
    if bool(target) == bool(create_target):
        raise CutRefused("invalid_argument", "pass exactly one of --target or --create-target")
    if create_target and not parent:
        raise CutRefused("invalid_argument", "--create-target requires --parent")

    who = (
        actor
        if actor is not None
        else attest_caller(required_seats=(f"program:{prog_handle}", "role:primary"), store=store, env=env)
    )
    prog_row = _require_program_in_room(prog_handle, room=room)

    # Precheck ledger before any effect on --apply (never write over damage).
    if apply:
        ledger_read(ledger)

    await cache_refresh(wf)

    prog_id, _prog_rows = await _resolve_live_ancestry(wf, prog_handle, label_name="program")
    dest_handle = target if target else str(parent)
    dest_id, dest_rows = await _resolve_live_ancestry(
        wf, dest_handle, label_name="target" if target else "parent"
    )
    dest_chain_ids = set(_ancestry_ids(dest_rows))

    # Resolve every requested page handle and validate BEFORE dock.create or any move.
    resolved_pages: list[dict[str, Any]] = []
    seen_uuids: set[str] = set()
    for raw_handle in pages:
        uid, rows = await _resolve_live_ancestry(wf, raw_handle, label_name="page")
        if uid in seen_uuids:
            raise CutRefused(
                "overlapping_cut_handles",
                f"duplicate cut handle resolves to {uid}: {raw_handle}",
            )
        seen_uuids.add(uid)
        chain_ids = _ancestry_ids(rows)
        parent_id = chain_ids[-2] if len(chain_ids) >= 2 else None
        resolved_pages.append({
            "handle": raw_handle,
            "uuid": uid,
            "chain": chain_ids,
            "chain_set": set(chain_ids),
            "parent_id": parent_id,
            "name": rows[-1].get("name") or "",
        })

    # Check ancestor/descendant overlap among all requested handles.
    for left in resolved_pages:
        for right in resolved_pages:
            if left["uuid"] == right["uuid"]:
                continue
            if left["uuid"] in right["chain_set"]:
                raise CutRefused(
                    "overlapping_cut_handles",
                    f"cut handles overlap: {left['handle']} ({left['uuid']}) is an ancestor of {right['handle']} ({right['uuid']})",
                )

    # Target or parent must never equal or lie inside any cut handle.
    for item in resolved_pages:
        if item["uuid"] in dest_chain_ids:
            raise CutRefused(
                "target_inside_cut_handle",
                f"destination {dest_handle} ({dest_id}) lies at or inside cut handle {item['handle']} ({item['uuid']})",
            )

    queued: list[dict[str, Any]] = []
    already_in_target: list[dict[str, Any]] = []
    for item in resolved_pages:
        uid = item["uuid"]
        if uid == prog_id:
            raise CutRefused("invalid_cut_handle", f"cannot cut program root {prog_handle} itself")
        if prog_id in item["chain_set"]:
            queued.append(item)
        elif target and item["parent_id"] == dest_id:
            already_in_target.append(item)
        else:
            raise CutRefused(
                "handle_not_in_program",
                f"handle {item['handle']} ({uid}) is neither inside {prog_handle} nor already in target {dest_handle}",
            )

    # Validate NEXUS freeze.status + freeze.verify for every queued handle BEFORE dock.create / move.
    for item in queued:
        uid = item["uuid"]
        try:
            st = await oc_freeze.status(wf, uid)
        except oc_freeze.FreezeUnavailable as error:
            raise CutRefused("freeze_unavailable", str(error)) from None
        if st.get("success") is not True:
            raise CutRefused("freeze_status_failed", f"node.freeze.status({uid}) failed: {st.get('error')}")
        reg = st.get("register")
        if reg is not None and (not isinstance(reg, dict) or reg.get("readable") is False):
            raise CutRefused("freeze_register_unreadable", f"freeze register unreadable for {uid}")
        if st.get("enclosing_frozen_roots"):
            raise CutRefused(
                "enclosed_by_frozen_root",
                f"handle {item['handle']} ({uid}) lies inside an enclosing frozen root",
            )
        if st.get("pins"):
            raise CutRefused(
                "pinned_target",
                f"handle {item['handle']} ({uid}) has active pins in freeze register",
            )
        if st.get("registered_without_mark"):
            raise CutRefused(
                "freeze_register_mismatch",
                f"handle {item['handle']} ({uid}) has registered_without_mark anomalies",
            )
        frozen_roots = {
            str(r.get("root") or r.get("handle"))
            for r in (st.get("frozen_roots") or ())
            if isinstance(r, dict) and (r.get("root") or r.get("handle"))
        }
        if uid not in frozen_roots:
            raise CutRefused(
                "unfrozen_cut_handle",
                f"handle {item['handle']} ({uid}) is not a registered frozen root",
            )
        try:
            await oc_freeze.check_frozen(wf, [uid])
        except oc_freeze.ArchiveRefused as error:
            raise CutRefused("contested_or_unverified_cut_handle", str(error)) from None

    prog_title = str(prog_row.get("title") or prog_handle)
    target_name = name.strip() if isinstance(name, str) and name.strip() else f"{prog_title} · earlier record"

    if not apply:
        return {
            "apply": False,
            "program": prog_handle,
            "root": prog_id,
            "target": dest_id if target else None,
            "create_target": bool(create_target),
            "parent": dest_id if create_target else None,
            "target_name": target_name,
            "queued": [{"handle": i["handle"], "uuid": i["uuid"], "parent_id": i["parent_id"]} for i in queued],
            "already_in_target": [{"handle": i["handle"], "uuid": i["uuid"]} for i in already_in_target],
            "by": who,
        }

    # All validations passed. Create target Dock if requested (zero kind parameter or birth refs).
    target_id = dest_id
    target_ap: str | None = None
    if create_target:
        desc = (
            f"Moved out of {prog_handle} ({datetime.now(timezone.utc).date()}): "
            "explicitly cut frozen pages, this program's earlier record."
        )
        create_params = {
            "topic": target_name,
            "description": desc,
            "parent_handle": dest_id,
            "local": True,
            "ap_id": "auto",
        }
        try:
            raw_reply = await wf.call("anchor", "dock.create", create_params)
            ack = json.loads(raw_reply)
        except Exception as error:  # noqa: BLE001 — lost or unreadable create reply refuses with zero moves
            raise CutRefused(
                "container_create_uncertain",
                f"anchor.dock.create reply lost or unreadable ({error}); inspect --parent {parent} "
                "via anchor.dock.peek and re-run with --target <handle> if created or --create-target if not",
            ) from None
        err = tool_error(ack) if isinstance(ack, dict) else {}
        new_uuid = created_id(ack) if isinstance(ack, dict) else None
        if not isinstance(ack, dict) or err or ack.get("success") is not True or not new_uuid:
            raise CutRefused(
                "container_create_uncertain",
                f"anchor.dock.create failed or returned no UUID; inspect --parent {parent} "
                "via anchor.dock.peek and re-run with --target <handle> if created or --create-target if not",
            )
        target_id = str(new_uuid)
        target_ap = created_ap_id(ack)
        print(f"Created target Dock: {target_ap or target_id} ({target_id})", flush=True)

    # Sequential confirmed moves.
    moved: list[dict[str, Any]] = []
    try:
        for item in queued:
            await jcall(
                wf,
                "node",
                "move",
                {"node_handle": item["uuid"], "parent_handle": target_id, "position": "bottom"},
            )
            moved.append(item)
            print(f"MOVED: {item['handle']} ({item['uuid']}) -> {target_ap or target_id}", flush=True)
    except BaseException:
        if moved:
            ledger_append(
                {
                    "event": "cut",
                    "program": prog_handle,
                    "root": prog_id,
                    "dock": target_id,
                    "dock_ap": target_ap,
                    "name": target_name,
                    "moved": len(moved),
                    "frozen_roots": [m["uuid"] for m in moved],
                    "placements": [
                        {"root": m["uuid"], "original_parent": m["parent_id"], "after": None, "before": None}
                        for m in moved
                        if m.get("parent_id")
                    ],
                    "stopped": True,
                    "by": who,
                },
                path=ledger,
            )
        raise

    receipt = None
    if moved:
        receipt = ledger_append(
            {
                "event": "cut",
                "program": prog_handle,
                "root": prog_id,
                "dock": target_id,
                "dock_ap": target_ap,
                "name": target_name,
                "moved": len(moved),
                "frozen_roots": [m["uuid"] for m in moved],
                "placements": [
                    {"root": m["uuid"], "original_parent": m["parent_id"], "after": None, "before": None}
                    for m in moved
                    if m.get("parent_id")
                ],
                "stopped": False,
                "by": who,
            },
            path=ledger,
        )

    return {
        "apply": True,
        "program": prog_handle,
        "root": prog_id,
        "dock": target_id,
        "dock_ap": target_ap,
        "moved": [m["uuid"] for m in moved],
        "already_in_target": [i["uuid"] for i in already_in_target],
        "receipt": receipt,
        "by": who,
    }


async def move_root_to(
    wf: Any,
    program: str,
    destination: str,
    *,
    apply: bool = False,
    room: Any = None,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Explicit caller-named move of a live program root with aligned I-3 and NEXUS lock check."""
    prog_handle, _ = _canonical_program(program)
    who = (
        actor
        if actor is not None
        else attest_caller(required_seats=(f"program:{prog_handle}", "role:primary"), store=store, env=env)
    )
    _require_program_in_room(prog_handle, room=room)
    await cache_refresh(wf)

    prog_id, _ = await _resolve_live_ancestry(wf, prog_handle, label_name="program")
    dest_id, dest_rows = await _resolve_live_ancestry(wf, destination, label_name="destination")
    if prog_id in set(_ancestry_ids(dest_rows)):
        raise CutRefused(
            "invalid_move_topology",
            f"destination {destination} ({dest_id}) equals or lies inside program root {prog_handle} ({prog_id})",
        )

    try:
        st = await oc_freeze.status(wf, prog_id)
    except oc_freeze.FreezeUnavailable as error:
        raise CutRefused("freeze_unavailable", str(error)) from None
    if st.get("success") is not True:
        raise CutRefused("freeze_status_failed", f"node.freeze.status({prog_id}) failed: {st.get('error')}")
    reg = st.get("register")
    if reg is not None and (not isinstance(reg, dict) or reg.get("readable") is False):
        raise CutRefused("freeze_register_unreadable", f"freeze register unreadable for {prog_id}")
    if st.get("enclosing_frozen_roots"):
        raise CutRefused("enclosed_by_frozen_root", f"program root {prog_handle} lies inside an enclosing frozen root")
    if st.get("registered_without_mark"):
        raise CutRefused("freeze_register_mismatch", f"program root {prog_handle} has registered_without_mark entries")
    frozen_roots = [
        str(r.get("root") or r.get("handle"))
        for r in (st.get("frozen_roots") or ())
        if isinstance(r, dict) and (r.get("root") or r.get("handle"))
    ]
    if prog_id in frozen_roots:
        try:
            await oc_freeze.check_frozen(wf, [prog_id])
        except oc_freeze.ArchiveRefused as error:
            raise CutRefused("contested_frozen_root", str(error)) from None

    if not apply:
        return {
            "apply": False,
            "program": prog_handle,
            "root": prog_id,
            "destination": dest_id,
            "moved": False,
            "by": who,
        }

    await jcall(wf, "node", "move", {"node_handle": prog_id, "parent_handle": dest_id, "position": "bottom"})
    return {
        "apply": True,
        "program": prog_handle,
        "root": prog_id,
        "destination": dest_id,
        "moved": True,
        "by": who,
    }


async def _direct_child_ids(wf: Any, dock_id: str) -> list[str]:
    """Read direct child UUIDs of a cut Dock from cache fail-closed."""
    reply = await jcall(wf, "node", "children", {"node_handle": dock_id})
    raw_children = reply.get("children")
    if raw_children is None:
        raw_children = reply.get("rows")
    if not isinstance(raw_children, list):
        raise CutRefused("children_unreadable", f"node.children({dock_id}) returned no children list")
    ids: list[str] = []
    for item in raw_children:
        if not isinstance(item, dict):
            raise CutRefused("children_unreadable", f"node.children({dock_id}) returned malformed child {item!r}")
        cid = item.get("id") or item.get("uuid")
        if not isinstance(cid, str) or not cid:
            raise CutRefused("children_unreadable", f"node.children({dock_id}) child missing id")
        ids.append(cid)
    return ids


# @beacon[
#   id=oc-archive-cut@export_cut_dock,
#   slice_labels=opc-archive,
#   kind=ast,
#   comment=Protected export and deletion of one cut Dock (role:primary via aligned I-3): prechecks cuts.jsonl, runs non-deduplicated cache.refresh, distinguishes positive archived=True (requiring matching delete or delete-attested receipt, else refusing already_archived_missing_ledger_receipt) from unreadable (source_not_found) and transient (source_transient_error), verifies every direct child is a registered frozen root with zero pins/register mismatch, writes verified export using -retry-N without overwriting kept files, runs witness cache.refresh, deletes strictly via oc_freeze.archive_delete, and appends one delete receipt.,
# ]
async def export_cut_dock(
    wf: Any,
    dock_handle: str,
    *,
    apply: bool = False,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
    ledger: str | Path | None = None,
    library_dir: str | Path | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Export and delete one cut Dock fail-closed via oc_freeze.archive_delete."""
    who = (
        actor
        if actor is not None
        else attest_caller(required_seats=("role:primary",), store=store, env=env)
    )
    if apply:
        ledger_read(ledger)

    await cache_refresh(wf)
    root = await oc_seal_status.read_root(wf, dock_handle)

    if root["error"] is None and root["archived"] is True:
        events = ledger_read(ledger)
        dock_id = root.get("id")
        matched = [
            e
            for e in events
            if e.get("event") in ("delete", "deleted", "delete-attested")
            and (e.get("dock") in (dock_id, dock_handle) or e.get("dock_handle") == dock_handle)
        ]
        if matched:
            return {
                "outcome": "already_archived",
                "dock": dock_id,
                "dock_handle": dock_handle,
                "receipt": matched[-1],
                "by": who,
            }
        raise CutRefused(
            "already_archived_missing_ledger_receipt",
            f"{dock_handle} ({dock_id}) is positively archived in NEXUS, but cuts.jsonl holds no delete receipt; "
            f"verify system.archives.list and run: oc.sh archive_cut export {dock_handle} --record-receipt <file> --apply",
        )

    if root["error"] == "unreadable":
        raise CutRefused("source_not_found", f"cut Dock {dock_handle} not found in live Workflowy or archives")
    if root["error"] == "transient":
        raise CutRefused("source_transient_error", f"cut Dock {dock_handle} read failed: {root.get('detail')}")
    if root["error"] is not None:
        raise CutRefused(str(root["error"]), f"cut Dock {dock_handle}: {root.get('detail')}")

    dock_id = str(root["id"])
    try:
        st = await oc_freeze.status(wf, dock_id)
    except oc_freeze.FreezeUnavailable as error:
        raise CutRefused("freeze_unavailable", str(error)) from None
    if st.get("success") is not True:
        raise CutRefused("freeze_status_failed", f"node.freeze.status({dock_id}) failed: {st.get('error')}")
    reg = st.get("register")
    if reg is not None and (not isinstance(reg, dict) or reg.get("readable") is False):
        raise CutRefused("freeze_register_unreadable", f"freeze register unreadable for {dock_id}")
    if st.get("pins"):
        raise CutRefused("pinned_target", f"cut Dock {dock_handle} ({dock_id}) contains active pins")
    if st.get("registered_without_mark"):
        raise CutRefused(
            "freeze_register_mismatch",
            f"cut Dock {dock_handle} ({dock_id}) contains registered_without_mark entries",
        )

    frozen_roots = {
        str(r.get("root") or r.get("handle"))
        for r in (st.get("frozen_roots") or ())
        if isinstance(r, dict) and (r.get("root") or r.get("handle"))
    }
    child_ids = await _direct_child_ids(wf, dock_id)
    unfrozen_children = [cid for cid in child_ids if cid not in frozen_roots]
    if unfrozen_children:
        raise CutRefused(
            "unfrozen_child_in_cut_dock",
            f"cut Dock {dock_handle} ({dock_id}) contains non-frozen direct child(ren): {', '.join(unfrozen_children)}",
        )
    if frozen_roots:
        try:
            await oc_freeze.check_frozen(wf, sorted(frozen_roots))
        except oc_freeze.ArchiveRefused as error:
            raise CutRefused("contested_or_unverified_frozen_root", str(error)) from None

    dock_title = title({"name": root.get("name") or ""}) or dock_handle
    archive_name, win_path, local_path = archive_target(
        {"title": dock_title, "ap_id": dock_handle if dock_handle.startswith("[ap:") else None, "uuid": dock_id},
        None,
        library_dir=library_dir,
    )
    local_path = _retry_name(local_path)
    win_path = workflowy_folder(library_dir) / local_path.name

    if not apply:
        return {
            "outcome": "would_export",
            "dock": dock_id,
            "dock_handle": dock_handle,
            "file": str(win_path),
            "local_file": str(local_path),
            "frozen_roots": sorted(frozen_roots),
            "by": who,
        }

    local_path.parent.mkdir(parents=True, exist_ok=True)
    installed = False
    delete_attempted = False
    try:
        with tempfile.TemporaryDirectory(dir=local_path.parent, prefix=".cut-export-") as folder:
            temp_local = Path(folder) / local_path.name
            temp_win = workflowy_folder(library_dir) / temp_local.parent.name / local_path.name
            ack = await jcall(
                wf,
                "node",
                "export",
                {"node_handle": dock_id, "output_file": str(temp_win), "archive_name": archive_name},
            )
            if (
                ack.get("verified") is not True
                or type(ack.get("node_count")) is not int
                or ack.get("node_id") != dock_id
                or not temp_local.is_file()
                or ack.get("bytes_written") != temp_local.stat().st_size
            ):
                raise CutRefused("export_not_verified", f"node.export for {dock_id} did not verify")
            exported = nexus_adapter.read_archive_export(temp_local)
            if len(exported.nodes) != ack["node_count"]:
                raise CutRefused(
                    "export_count_mismatch",
                    f"node.export declared {ack['node_count']} nodes but file holds {len(exported.nodes)}",
                )
            os.link(str(temp_local), str(local_path))
            installed = True

        # Witness non-deduplicated cache refresh before archive_delete.
        await cache_refresh(wf)

        delete_attempted = True
        try:
            del_ack = await oc_freeze.archive_delete(wf, dock_id, export=str(win_path))
        except oc_freeze.ArchiveRefused as error:
            raise CutRefused("archive_delete_refused", f"{error}; verified export kept at {local_path}") from None
        detail = del_ack.get("detail") if isinstance(del_ack.get("detail"), dict) else del_ack
        if not isinstance(detail, dict) or detail.get("deleted_id") not in (dock_id, None):
            raise CutRefused(
                "delete_receipt_mismatch",
                f"node.delete receipt did not match {dock_id}; verified export kept at {local_path}",
            )

        receipt = ledger_append(
            {
                "event": "delete",
                "dock": dock_id,
                "dock_handle": dock_handle,
                "file": str(win_path),
                "nodes": ack["node_count"],
                "bytes_written": ack.get("bytes_written"),
                "nodes_sha256": ack.get("nodes_sha256"),
                "by": who,
            },
            path=ledger,
        )
        from workflowy_read import archive_states

        states = await archive_states(wf)
        return {
            "outcome": "archived",
            "dock": dock_id,
            "dock_handle": dock_handle,
            "file": str(win_path),
            "local_file": str(local_path),
            "nodes": ack["node_count"],
            "receipt": receipt,
            "archive_states": states,
            "by": who,
        }
    except BaseException:
        if installed and not delete_attempted:
            local_path.unlink(missing_ok=True)
        raise


def _match_archive_list_entry(
    files: Sequence[Any],
    archive_file: str,
    dock_id: str | None,
    dock_archive_root: str | None,
) -> dict[str, Any] | None:
    wanted_norm = archive_file.replace("\\", "/")
    wanted_name = PurePosixPath(wanted_norm).name
    for entry in files:
        if not isinstance(entry, dict):
            continue
        raw_file = entry.get("file") or entry.get("path") or ""
        if not isinstance(raw_file, str) or not raw_file:
            continue
        entry_norm = raw_file.replace("\\", "/")
        entry_name = PurePosixPath(entry_norm).name
        if entry_norm != wanted_norm and entry_name != wanted_name:
            continue
        entry_root = entry.get("root_id") or entry.get("node_id") or entry.get("root")
        if entry_root is not None and dock_id is not None:
            if str(entry_root) not in {str(dock_id), str(dock_archive_root or "")}:
                continue
        return entry
    return None


# @beacon[
#   id=oc-archive-cut@record_receipt,
#   slice_labels=opc-archive,
#   kind=ast,
#   comment=Explicit operator attestation of a missing delete receipt (role:primary via aligned I-3): prechecks cuts.jsonl, requires non-deduplicated cache.refresh, read_root(dock) archived=True, and system.archives.list naming the exact archive file for that Dock, then appends one delete-attested pairing receipt without claiming we performed the delete.,
# ]
async def record_receipt(
    wf: Any,
    dock_handle: str,
    archive_file: str,
    *,
    apply: bool = False,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
    ledger: str | Path | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Attest a verified NEXUS Dock-to-archive-file pairing into cuts.jsonl as delete-attested."""
    who = (
        actor
        if actor is not None
        else attest_caller(required_seats=("role:primary",), store=store, env=env)
    )
    if apply:
        ledger_read(ledger)

    await cache_refresh(wf)
    root = await oc_seal_status.read_root(wf, dock_handle)
    if root["error"] is not None or root["archived"] is not True:
        raise CutRefused(
            "dock_not_archived",
            f"cannot record receipt for {dock_handle}: read_root did not return positive archived=True "
            f"(error={root.get('error')}, archived={root.get('archived')})",
        )
    dock_id = str(root["id"])

    raw_list = await wf.call("system", "archives.list", {"detail": "full"})
    try:
        listed = json.loads(raw_list)
    except (TypeError, ValueError) as error:
        raise CutRefused("archives_list_unreadable", f"system.archives.list unreadable: {error}") from None
    err = tool_error(listed) if isinstance(listed, dict) else {}
    files = listed.get("files") if isinstance(listed, dict) else None
    if not isinstance(listed, dict) or err or listed.get("success") is False or not isinstance(files, list):
        raise CutRefused("archives_list_failed", f"system.archives.list failed: {str(raw_list)[:300]}")

    matched = _match_archive_list_entry(files, archive_file, dock_id, root.get("archive_root"))
    if matched is None:
        raise CutRefused(
            "archive_file_not_listed",
            f"system.archives.list does not name {archive_file!r} for Dock {dock_handle} ({dock_id})",
        )

    # Cross-check read_root's own CH-P-16 archive_file provenance when present.
    prov_file = root.get("archive_file")
    if isinstance(prov_file, str) and prov_file:
        prov_name = PurePosixPath(prov_file.replace("\\", "/")).name
        want_name = PurePosixPath(archive_file.replace("\\", "/")).name
        if prov_name != want_name:
            raise CutRefused(
                "archive_file_mismatch",
                f"read_root names archive_file {prov_file!r}, which does not match {archive_file!r}",
            )

    event = {
        "event": "delete-attested",
        "dock": dock_id,
        "dock_handle": dock_handle,
        "file": archive_file,
        "by": who,
        "basis": {"archived": True, "archives_list": matched},
    }
    if not apply:
        return {"apply": False, "event": event}

    written = ledger_append(event, path=ledger)
    return {"apply": True, "event": written}


# -----------------------------------------------------------------------------
# Offline placement attestation (retained for historical cuts)
# -----------------------------------------------------------------------------


def program_tree(root: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]):
    root_id = str(root["id"])
    program: dict[str, dict[str, Any]] = {}
    for idx, raw in enumerate(rows):
        if not isinstance(raw, Mapping) or not raw.get("id"):
            continue
        if raw.get("in_program", True) is False:
            continue
        rid = str(raw["id"])
        program[rid] = {
            **dict(raw),
            "id": rid,
            "uuid": rid,
            "parent_id": raw.get("parent_id", raw.get("parentId")),
            "order": raw.get("order", idx),
        }
    program[root_id] = {
        **dict(root),
        "id": root_id,
        "uuid": root_id,
        "parent_id": root.get("parent_id", root.get("parentId")),
        "order": root.get("order", -1),
    }
    children: dict[Any, list[str]] = defaultdict(list)
    for identifier, row in program.items():
        if identifier != root_id:
            children[row.get("parent_id")].append(identifier)
    for identifiers in children.values():
        identifiers.sort(key=lambda i: program[i]["order"])
    return program[root_id], {i: program[i] for i in subtree_ids(root_id, children)}, children


def order_anchors(children: Mapping[Any, Sequence[str]], parent_id: Any, node_id: str):
    siblings = list(children.get(parent_id) or ())
    try:
        at = siblings.index(node_id)
    except ValueError:
        return None, None
    return (
        siblings[at - 1] if at else None,
        siblings[at + 1] if at + 1 < len(siblings) else None,
    )


def _snapshot_root(records: Sequence[Mapping[str, Any]], program: str) -> dict[str, Any]:
    wanted_core = anchor_ids.ap_core(program)
    for row in records:
        rid = str(row.get("id") or "")
        ap_match = anchor_ids.leading_ap(str(row.get("name") or ""))
        row_ap = f"[ap:{ap_match[1].upper()}]" if ap_match else None
        if program in (rid, row_ap) or (wanted_core and ap_match and ap_match[1].upper() == wanted_core):
            return {**dict(row), "id": rid, "uuid": rid, "ap_id": row_ap}
    raise ValueError(f"attestation refused: the snapshot does not contain program root {program}")


def attest_placements(
    snapshot: dict[str, Any],
    program: str,
    dock: str,
    frozen_roots: Sequence[str],
    *,
    cut_at: str | None = None,
    cut_ats: Sequence[str | None] = (),
    snapshot_path: str | None = None,
    sha256: str | None = None,
) -> dict[str, Any]:
    """Build one append-only placement event from a retained pre-cut inventory snapshot."""
    if not snapshot.get("inventory_complete"):
        raise ValueError("attestation refused: the snapshot is not marked inventory_complete")
    records = nexus_adapter.parse_inventory_snapshot(snapshot).nodes
    if parent_cycles(records):
        raise ValueError("attestation refused: parent-pointer cycle in the snapshot")
    root_row = _snapshot_root(records, program)
    if program not in (root_row.get("ap_id"), root_row["id"], root_row["uuid"]):
        raise ValueError(
            f"attestation refused: the snapshot's root {root_row['id']} is not this program's root ({program})"
        )
    stamp = snapshot.get("snapshot_timestamp")
    moment = unix_time(stamp)
    if moment is None:
        raise ValueError("attestation refused: the snapshot has no readable snapshot_timestamp")
    checked = []
    for at in cut_ats:
        cut_moment = unix_time(at)
        if cut_moment is None:
            raise ValueError(f"attestation refused: the cut receipt's time is unreadable ({at!r})")
        if moment >= cut_moment:
            raise ValueError(
                f"attestation refused: the snapshot ({stamp}) is not earlier than the cut receipt at {at}"
            )
        checked.append((cut_moment, at))
    _proot, program_by_id, children = program_tree(root_row, records)
    placements, unplaced = [], []
    for identifier in frozen_roots:
        row = program_by_id.get(str(identifier))
        if row is None:
            unplaced.append({"root": str(identifier), "why": "absent from the snapshot"})
            continue
        parent = row.get("parent_id")
        if parent is None or parent not in program_by_id:
            unplaced.append({"root": str(identifier), "why": "its snapshot parent lies outside the program"})
            continue
        after, before = order_anchors(children, parent, row["id"])
        placements.append({"root": row["id"], "original_parent": parent, "after": after, "before": before})
    if cut_at is None and checked:
        cut_at = max(checked)[1]
    evidence = {
        "snapshot": snapshot_path,
        "sha256": sha256,
        "snapshot_timestamp": stamp,
        "placement_as_of": stamp,
        "cut_at": cut_at,
    }
    return {
        "event": "placement",
        "program": root_row.get("ap_id") or root_row["id"],
        "root": root_row["id"],
        "dock": dock,
        "placements": placements,
        "unplaced": unplaced,
        "evidence": evidence,
    }


# @beacon[
#   id=oc-archive-cut@run_attestation,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Offline placement attestation path: reads strict cuts.jsonl via ledger_read (refusing damaged ledgers before any effect), builds one placement event from a retained pre-cut inventory snapshot, and appends via ledger_append only on --attest-apply.,
# ]
def run_attestation(args: argparse.Namespace, *, ledger: str | Path | None = None) -> int:
    """Dry-run by default: build and print the placement event; --attest-apply appends it."""
    events = ledger_read(ledger)
    receipts = [
        e
        for e in events
        if isinstance(e, dict)
        and e.get("event") == "cut"
        and e.get("dock") == args.attest_dock
        and args.program in (e.get("program"), e.get("root"))
    ]
    if not receipts:
        raise ValueError(
            f"attestation refused: no cut receipt names Dock {args.attest_dock} for {args.program}"
        )
    source = Path(args.attest_snapshot)
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    snapshot = json.loads(data)
    roots = list(dict.fromkeys(str(root) for receipt in receipts for root in receipt.get("frozen_roots") or ()))
    event = attest_placements(
        snapshot,
        args.program,
        args.attest_dock,
        roots,
        cut_ats=[receipt.get("at") for receipt in receipts],
        snapshot_path=str(source),
        sha256=digest,
    )
    print(json.dumps(event, ensure_ascii=False, indent=2))
    if args.attest_apply:
        ledger_append(event, path=ledger)
        print(
            f"APPENDED: one placement event for Dock {args.attest_dock} "
            f"({len(event['placements'])} placed, {len(event['unplaced'])} unplaced)."
        )
    else:
        print("DRY RUN: nothing written. Add --attest-apply to append this event.")
    return 0


# -----------------------------------------------------------------------------
# CLI entrypoint
# -----------------------------------------------------------------------------


def _build_main_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oc.sh archive_cut",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("program", nargs="?", help="program handle [ap:CORE]")
    parser.add_argument("--program", dest="program_opt", metavar="HANDLE", help="program handle [ap:CORE]")
    parser.add_argument(
        "--pages",
        "--handles",
        dest="pages",
        action="extend",
        nargs="+",
        default=[],
        metavar="HANDLE",
        help="explicit frozen page handle(s) to cut",
    )
    dest = parser.add_mutually_exclusive_group()
    dest.add_argument("--target", metavar="DOCK", help="existing destination Dock handle")
    dest.add_argument("--create-target", action="store_true", help="create one local destination Dock under --parent")
    parser.add_argument("--parent", metavar="HANDLE", help="parent handle for --create-target")
    parser.add_argument("--name", metavar="TITLE", help="topic title for --create-target")
    parser.add_argument("--move-root-to", metavar="DEST", help="explicitly move the live program root under DEST")
    parser.add_argument("--apply", action="store_true", help="execute writes (default: dry run)")
    parser.add_argument("--ledger", type=Path, default=None, help="explicit cuts.jsonl path")
    parser.add_argument("--attest-snapshot", metavar="FILE", help="offline pre-cut inventory snapshot")
    parser.add_argument("--attest-dock", metavar="HANDLE", help="cut Dock attested by --attest-snapshot")
    parser.add_argument("--attest-apply", action="store_true", help="append attested placement event")
    return parser


def _build_export_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oc.sh archive_cut export")
    parser.add_argument("dock", help="cut Dock handle to export and delete")
    parser.add_argument("--record-receipt", metavar="FILE", help="record delete-attested pairing for an archived Dock")
    parser.add_argument("--apply", action="store_true", help="execute export/delete or append receipt")
    parser.add_argument("--ledger", type=Path, default=None, help="explicit cuts.jsonl path")
    parser.add_argument("--library-dir", type=Path, default=None, help="explicit ManagerLibrary directory")
    return parser


def _build_repair_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oc.sh archive_cut ledger-repair")
    parser.add_argument("--apply", action="store_true", help="repair cuts.jsonl preserving damaged pieces")
    parser.add_argument("--ledger", type=Path, default=None, help="explicit cuts.jsonl path")
    return parser


# @beacon[
#   id=oc-archive-cut@main,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=CLI dispatcher for explicit archive_cut (cut --pages/--handles, --move-root-to, export [--record-receipt], ledger-repair, offline --attest-snapshot) with dry run default, zero private flock files, zero ambient env overrides, and clean SIGTERM/SIGHUP handler restoration.,
# ]
def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    def interrupted(signum, frame):
        raise KeyboardInterrupt(f"signal {signum}")

    previous = {signum: signal.signal(signum, interrupted) for signum in (signal.SIGTERM, signal.SIGHUP)}
    try:
        if raw_argv and raw_argv[0] == "ledger-repair":
            args = _build_repair_parser().parse_args(raw_argv[1:])
            result = ledger_repair(apply=args.apply, path=args.ledger)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if raw_argv and raw_argv[0] == "export":
            args = _build_export_parser().parse_args(raw_argv[1:])

            async def _run_export():
                from oc_view import Workflowy

                async with Workflowy() as wf:
                    if args.record_receipt:
                        return await record_receipt(
                            wf, args.dock, args.record_receipt, apply=args.apply, ledger=args.ledger
                        )
                    return await export_cut_dock(
                        wf, args.dock, apply=args.apply, ledger=args.ledger, library_dir=args.library_dir
                    )

            result = asyncio.run(_run_export())
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
            return 0

        args = _build_main_parser().parse_args(raw_argv)
        prog = args.program_opt or args.program
        if not prog:
            print("archive_cut: a program handle [ap:CORE] is required", file=sys.stderr)
            return 2
        args.program = prog

        if args.attest_snapshot:
            if not args.attest_dock:
                print("archive_cut: --attest-snapshot requires --attest-dock", file=sys.stderr)
                return 2
            return run_attestation(args, ledger=args.ledger)

        async def _run_cut():
            from oc_view import Workflowy

            async with Workflowy() as wf:
                if args.move_root_to and not args.pages:
                    return await move_root_to(wf, prog, args.move_root_to, apply=args.apply)
                cut_res = await apply_cut(
                    wf,
                    prog,
                    args.pages,
                    target=args.target,
                    create_target=args.create_target,
                    parent=args.parent,
                    name=args.name,
                    apply=args.apply,
                    ledger=args.ledger,
                )
                if args.move_root_to:
                    move_res = await move_root_to(wf, prog, args.move_root_to, apply=args.apply)
                    return {"cut": cut_res, "move_root": move_res}
                return cut_res

        result = asyncio.run(_run_cut())
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0
    except (CutRefused, WorkflowyToolError, ValueError, RuntimeError, KeyError, OSError) as error:
        print(f"archive_cut: {error}", file=sys.stderr)
        return 1
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, signal.SIG_DFL if handler is None else handler)


if __name__ == "__main__":
    raise SystemExit(main())
