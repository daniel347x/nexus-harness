"""Shared pure-stdlib decision ledger, witness, lock, and shrink-credit seam.

Implements MasterSpec [ap:K22O85] §5.1, §5.5, §5.6, §5.7, §5.9, and §6.5
(C12, C14, C15, C16, C17, C19).

Invariants:
- Pure Python standard library ONLY (safe for `delete_guard.py` on every backend).
- Exclusive `decisions.lock` is held (<1 ms) strictly for JSON CAS + O(1) `lstat`
  re-checks, NEVER across `/proc/*/fd` scans, tree walks, unlinks, or DrvFs mirrors.
- Never acquires `run.lock` (universal lock order `run.lock -> decisions.lock`).
- Pure boolean vault/shell mutual exclusion (zero wall-clock timers):
  `claim_for_vault` skips/refuses unconsumed targets with `admitted_at != None`
  unless `takeover_shell=True`; `verify_and_admit_for_guard` refuses `state == "executing"`.
- `expires_at` defaults strictly to `None` (`null` in JSON; [ap:XY27PH], A12).
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import fnmatch
import functools
import hashlib
import json
import os
import posixpath
import re
import secrets
import stat
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator, Mapping, Sequence

if TYPE_CHECKING:
    from .catalog import Catalog

DEFAULT_DECISIONS_REL = ".local/state/opencode-companion/backup/decisions"
MARKER_FILE = ".oc-backup-root.json"
CONSUMED_RETENTION_DAYS = 90

VALID_ACTIONS = ("delete", "ignore", "allowlist")
VALID_STATES = ("active", "executing", "consumed", "cancelled", "superseded")
VALID_ROLES = ("dan", "manager", "desk")
VALID_POST_STATES = (
    "deleted",
    "deleted_by_shell",
    "already_absent",
    "admitted_to_shell",
    "admitted_to_shell_pending",
    "held_in_use",
    "witness_changed",
    "error",
)
VALID_COUNT_SOURCES = ("exact_walk", "witness_on_resume", "witnessed_on_reconcile", "vault_partial_cumulative")
VALID_EXECUTORS = ("backup.vault", "delete_guard.shell")
ALLOWLIST_GROUPS = ("A", "S")

DECISION_ID_RE = re.compile(r"^bd-\d{8}T\d{6}Z-[0-9a-f]{8}$")
RECEIPT_ID_RE = re.compile(r"^dr-\d{8}T\d{6}Z-[0-9a-f]{8}$")
CREDIT_ID_RE = re.compile(r"^sc-\d{8}T\d{6}Z-[0-9a-f]{8}$")
DRIVE_ROOT_RE = re.compile(r"^/mnt/[^/]+$")
GLOB_CHARS = ("*", "?", "[")
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")


class GuardError(RuntimeError):
    """A safety guard refused the operation; nothing was deleted or mutated."""


# ---------------------------------------------------------------- time & ID helpers

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(dt: datetime | None = None) -> str:
    value = (dt or utc_now()).astimezone(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _new_id(prefix: str, now: datetime | None = None) -> str:
    stamp = (now or utc_now()).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{prefix}-{stamp}-{secrets.token_hex(4)}"


def _detect_session(environ: Mapping[str, Any] | None = None) -> str:
    """Read caller session identity strictly through I-3 (`engine.identity.session_identity`).

    `engine.identity` is imported lazily by name (and is pure Python stdlib), keeping this module's
    standard-library-only import surface for `delete_guard.py` and offline backup operations.
    Raises `engine.identity.IdentityRefused` (`no_identity` or `several_identities`) when caller
    identity cannot be established.
    """
    import importlib

    identity_mod = importlib.import_module("engine.identity")
    return identity_mod.session_identity(environ)


def resolve_decisions_dir(decisions_dir: Path | str | None = None) -> Path:
    """Resolve the authoritative ext4 decisions directory (no env override)."""
    if decisions_dir is not None:
        return Path(decisions_dir)
    return Path.home() / DEFAULT_DECISIONS_REL


# ---------------------------------------------------------------- dataclasses

@dataclass(frozen=True)
class Witness:
    st_dev: int
    st_ino: int
    entry_type: str  # "dir" | "file" | "symlink"
    size_bytes: int
    file_count: int
    max_data_mtime_ns: int
    singleton_lock_target: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "st_dev": self.st_dev,
            "st_ino": self.st_ino,
            "entry_type": self.entry_type,
            "size_bytes": self.size_bytes,
            "file_count": self.file_count,
            "max_data_mtime_ns": self.max_data_mtime_ns,
            "singleton_lock_target": self.singleton_lock_target,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Witness:
        return cls(
            st_dev=int(data["st_dev"]),
            st_ino=int(data["st_ino"]),
            entry_type=str(data["entry_type"]),
            size_bytes=int(data["size_bytes"]),
            file_count=int(data["file_count"]),
            max_data_mtime_ns=int(data["max_data_mtime_ns"]),
            singleton_lock_target=data.get("singleton_lock_target"),
        )


@dataclass(frozen=True)
class HolderEvidence:
    checked_at: str
    open_fd_pids: tuple[int, ...] = ()
    lock_symlinks: tuple[dict[str, Any], ...] = ()
    active_in_use: bool = False
    hidden_fd_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "checked_at": self.checked_at,
            "open_fd_pids": list(self.open_fd_pids),
            "lock_symlinks": [dict(item) for item in self.lock_symlinks],
            "active_in_use": self.active_in_use,
        }
        if self.hidden_fd_count > 0:
            out["hidden_fd_count"] = self.hidden_fd_count
        return out


@dataclass(frozen=True)
class AuthorizedBy:
    role: str  # "dan" | "manager" | "desk"
    actor: str | None
    authority_ref: str
    session: str | None = None
    session_refusal: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "role": self.role,
            "actor": self.actor,
            "authority_ref": self.authority_ref,
            "session": self.session,
        }
        if self.session_refusal is not None:
            out["session_refusal"] = self.session_refusal
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AuthorizedBy:
        raw_actor = data.get("actor")
        actor = None if raw_actor is None else str(raw_actor)
        raw_session = data.get("session")
        session = None if raw_session is None else str(raw_session)
        raw_refusal = data.get("session_refusal")
        session_refusal = None if raw_refusal is None else str(raw_refusal)
        return cls(
            role=str(data["role"]),
            actor=actor,
            authority_ref=str(data["authority_ref"]),
            session=session,
            session_refusal=session_refusal,
        )


@dataclass
class DecisionTarget:
    requested_path: str
    canonical_path: str
    entry_type: str  # "dir" | "file" | "symlink" | "absent"
    witness: Witness | None = None
    admitted_at: str | None = None
    consumed_at: str | None = None
    consumed_by: str | None = None
    executor: str | None = None
    receipt_id: str | None = None
    credit_scopes: list[dict[str, str]] = field(default_factory=list)
    # Caught backup.vault partial progress from an earlier pass (never part of decision_sha256):
    # written only when > 0 so existing v1 JSON records stay byte-compatible and hashes never break on resume.
    vault_partial_files: int = field(default=0, repr=False)
    vault_partial_dirs: int = field(default=0, repr=False)
    vault_partial_bytes: int = field(default=0, repr=False)
    vault_partial_error: str | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "requested_path": self.requested_path,
            "canonical_path": self.canonical_path,
            "entry_type": self.entry_type,
            "witness": self.witness.to_dict() if self.witness is not None else None,
            "admitted_at": self.admitted_at,
            "consumed_at": self.consumed_at,
            "consumed_by": self.consumed_by,
            "executor": self.executor,
            "receipt_id": self.receipt_id,
        }
        if self.credit_scopes:
            out["credit_scopes"] = [
                {"group": str(s["group"]), "source": str(s["source"])}
                for s in self.credit_scopes
            ]
        if self.vault_partial_files or self.vault_partial_dirs or self.vault_partial_bytes:
            out["vault_partial"] = {
                "files": self.vault_partial_files,
                "dirs": self.vault_partial_dirs,
                "bytes": self.vault_partial_bytes,
                "error": self.vault_partial_error,
            }
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DecisionTarget:
        raw_witness = data.get("witness")
        raw_scopes = data.get("credit_scopes") or []
        raw_partial = data.get("vault_partial")
        partial = raw_partial if isinstance(raw_partial, dict) else {}
        return cls(
            requested_path=str(data["requested_path"]),
            canonical_path=str(data["canonical_path"]),
            entry_type=str(data["entry_type"]),
            witness=Witness.from_dict(raw_witness) if isinstance(raw_witness, dict) else None,
            admitted_at=data.get("admitted_at"),
            consumed_at=data.get("consumed_at"),
            consumed_by=data.get("consumed_by"),
            executor=data.get("executor"),
            receipt_id=data.get("receipt_id"),
            credit_scopes=[
                {"group": str(s["group"]), "source": str(s["source"])}
                for s in raw_scopes
                if isinstance(s, dict) and "group" in s and "source" in s
            ],
            vault_partial_files=max(0, int(partial.get("files") or 0)),
            vault_partial_dirs=max(0, int(partial.get("dirs") or 0)),
            vault_partial_bytes=max(0, int(partial.get("bytes") or 0)),
            vault_partial_error=partial.get("error"),
        )


@dataclass
class DecisionRequest:
    action: str  # "delete" | "ignore" | "allowlist"
    paths: Sequence[str]
    by_role: str  # "dan" | "manager" | "desk"
    by_ref: str
    reason: str
    by_actor: str | None = None
    session: str | None = None
    allowlist_group: str | None = None
    allowlist_target: dict[str, str] | None = None
    expires_at: str | None = None  # strictly defaults to None (null; [ap:XY27PH], A12)


@dataclass
class DecisionRecord:
    schema_version: int
    decision_id: str
    action: str
    state: str
    authorized_by: AuthorizedBy
    reason: str
    created_at: str
    expires_at: str | None
    targets: list[DecisionTarget]
    allowlist_target: dict[str, str] | None
    decision_sha256: str
    cancelled_at: str | None = None
    # Transient runtime metadata populated by claim_for_vault (never serialized):
    was_executing: bool = field(default=False, repr=False, compare=False)
    claimed_paths: tuple[str, ...] = field(default=(), repr=False, compare=False)
    shell_pending_paths: tuple[str, ...] = field(default=(), repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schema": "backup-decision/1",
            "schema_version": self.schema_version,
            "decision_id": self.decision_id,
            "action": self.action,
            "state": self.state,
            "authorized_by": self.authorized_by.to_dict(),
            "reason": self.reason,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "targets": [t.to_dict() for t in self.targets],
            "allowlist_target": dict(self.allowlist_target) if self.allowlist_target is not None else None,
            "decision_sha256": self.decision_sha256,
        }
        if self.cancelled_at is not None:
            out["cancelled_at"] = self.cancelled_at
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DecisionRecord:
        if not isinstance(data, dict):
            raise ValueError("decision record must be a JSON object")
        if data.get("schema_version") != 1:
            raise ValueError(f"unsupported decision schema_version: {data.get('schema_version')!r}")
        return cls(
            schema_version=1,
            decision_id=str(data["decision_id"]),
            action=str(data["action"]),
            state=str(data["state"]),
            authorized_by=AuthorizedBy.from_dict(data["authorized_by"]),
            reason=str(data["reason"]),
            created_at=str(data["created_at"]),
            expires_at=data.get("expires_at"),
            targets=[DecisionTarget.from_dict(t) for t in data["targets"]],
            allowlist_target=(
                dict(data["allowlist_target"])
                if isinstance(data.get("allowlist_target"), dict)
                else None
            ),
            decision_sha256=str(data["decision_sha256"]),
            cancelled_at=data.get("cancelled_at"),
        )


@dataclass(frozen=True)
class ActiveDecisions:
    decisions: tuple[DecisionRecord, ...] = ()
    corrupt_files: tuple[str, ...] = ()

    def refuse_if_corrupt(self, decision_id: str | None = None) -> None:
        """Fail closed when active/ holds any corrupt decision file (or the named decision_id)."""
        if decision_id is not None:
            fname = decision_id if decision_id.endswith(".json") else f"{decision_id}.json"
            if fname in self.corrupt_files:
                raise GuardError(f"corrupt active decision file refused: {fname}")
            return
        if self.corrupt_files:
            raise GuardError(f"corrupt active decision file(s) refused: {', '.join(self.corrupt_files)}")

    @property
    def delete_targets(self) -> dict[str, list[tuple[DecisionRecord, DecisionTarget]]]:
        out: dict[str, list[tuple[DecisionRecord, DecisionTarget]]] = {}
        for dec in self.decisions:
            if dec.action != "delete" or dec.state not in ("active", "executing"):
                continue
            for target in dec.targets:
                if target.consumed_at is None:
                    out.setdefault(target.canonical_path, []).append((dec, target))
        return out

    @property
    def delete_paths(self) -> frozenset[str]:
        return frozenset(self.delete_targets.keys())

    @property
    def ignore_paths(self) -> frozenset[str]:
        paths: set[str] = set()
        for dec in self.decisions:
            if dec.action == "ignore" and dec.state == "active":
                for target in dec.targets:
                    paths.add(target.canonical_path)
        return frozenset(paths)

    @property
    def allowlist_by_group(self) -> dict[str, tuple[str, ...]]:
        grouped: dict[str, list[str]] = {}
        for dec in self.decisions:
            if dec.action == "allowlist" and dec.state == "active" and dec.allowlist_target:
                group = dec.allowlist_target.get("group")
                if not group:
                    continue
                bucket = grouped.setdefault(group, [])
                for target in dec.targets:
                    if target.canonical_path not in bucket:
                        bucket.append(target.canonical_path)
        return {g: tuple(paths) for g, paths in grouped.items()}

    @property
    def allowlist_paths(self) -> frozenset[str]:
        paths: set[str] = set()
        for items in self.allowlist_by_group.values():
            paths.update(items)
        return frozenset(paths)

    def pending_delete_id(self, canonical_path: str) -> str | None:
        matches = self.delete_targets.get(canonical_path)
        if not matches:
            return None
        return matches[0][0].decision_id

    def as_delete_map(self) -> dict[str, str]:
        return {path: pairs[0][0].decision_id for path, pairs in self.delete_targets.items()}


@dataclass(frozen=True)
class TargetVerifyResult:
    ok: bool
    post_state: str  # "ok" | "already_absent" | "held_in_use" | "witness_changed" | "error"
    reason: str | None = None
    holder_evidence: HolderEvidence | None = None
    current_witness: Witness | None = None
    changed_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class DeleteReceiptTarget:
    canonical_path: str
    witness: Witness | None
    removed_files: int
    removed_dirs: int
    removed_bytes: int
    post_state: str
    count_source: str | None = None
    error: str | None = None
    shrink_credit_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "canonical_path": self.canonical_path,
            "witness": self.witness.to_dict() if self.witness is not None else None,
            "removed_files": self.removed_files,
            "removed_dirs": self.removed_dirs,
            "removed_bytes": self.removed_bytes,
            "post_state": self.post_state,
            "count_source": self.count_source,
            "error": self.error,
            "shrink_credit_ids": list(self.shrink_credit_ids),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DeleteReceiptTarget:
        raw_w = data.get("witness")
        return cls(
            canonical_path=str(data["canonical_path"]),
            witness=Witness.from_dict(raw_w) if isinstance(raw_w, dict) else None,
            removed_files=int(data.get("removed_files", 0)),
            removed_dirs=int(data.get("removed_dirs", 0)),
            removed_bytes=int(data.get("removed_bytes", 0)),
            post_state=str(data["post_state"]),
            count_source=data.get("count_source"),
            error=data.get("error"),
            shrink_credit_ids=tuple(str(x) for x in (data.get("shrink_credit_ids") or [])),
        )


@dataclass(frozen=True)
class DeleteReceipt:
    schema_version: int
    receipt_id: str
    decision_id: str
    decision_sha256: str
    authorized_by: AuthorizedBy
    executor: str  # "backup.vault" | "delete_guard.shell"
    started_at: str
    finished_at: str
    targets: tuple[DeleteReceiptTarget, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "backup-delete-receipt/1",
            "schema_version": self.schema_version,
            "receipt_id": self.receipt_id,
            "decision_id": self.decision_id,
            "decision_sha256": self.decision_sha256,
            "authorized_by": self.authorized_by.to_dict(),
            "executor": self.executor,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "targets": [t.to_dict() for t in self.targets],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DeleteReceipt:
        return cls(
            schema_version=int(data.get("schema_version", 1)),
            receipt_id=str(data["receipt_id"]),
            decision_id=str(data["decision_id"]),
            decision_sha256=str(data["decision_sha256"]),
            authorized_by=AuthorizedBy.from_dict(data["authorized_by"]),
            executor=str(data["executor"]),
            started_at=str(data["started_at"]),
            finished_at=str(data["finished_at"]),
            targets=tuple(DeleteReceiptTarget.from_dict(t) for t in (data.get("targets") or [])),
        )


@dataclass(frozen=True)
class GuardAdmitResult:
    ok: bool
    outcome: str  # "allowed_by_decision" | "would_allow_by_decision" | "refused_decision_mismatch" | "executing_in_vault" | "not_approved" | "default"
    reason: str | None = None
    post_state: str | None = None
    decision_ids: tuple[str, ...] = ()
    receipt_ids: tuple[str, ...] = ()
    matched_paths: tuple[str, ...] = ()
    holder_evidence: HolderEvidence | None = None
    reconciled_receipts: tuple[DeleteReceipt, ...] = ()


@dataclass
class ShrinkCredit:
    credit_id: str
    decision_id: str
    group: str
    source: str
    canonical_path: str
    removed_files: int
    removed_bytes: int
    recorded_at: str
    applied_in_snapshot: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "credit_id": self.credit_id,
            "decision_id": self.decision_id,
            "group": self.group,
            "source": self.source,
            "canonical_path": self.canonical_path,
            "removed_files": self.removed_files,
            "removed_bytes": self.removed_bytes,
            "recorded_at": self.recorded_at,
            "applied_in_snapshot": self.applied_in_snapshot,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ShrinkCredit:
        return cls(
            credit_id=str(data["credit_id"]),
            decision_id=str(data["decision_id"]),
            group=str(data["group"]),
            source=str(data["source"]),
            canonical_path=str(data["canonical_path"]),
            removed_files=int(data["removed_files"]),
            removed_bytes=int(data["removed_bytes"]),
            recorded_at=str(data["recorded_at"]),
            applied_in_snapshot=data.get("applied_in_snapshot"),
        )


@dataclass(frozen=True)
class ShrinkCreditDelta:
    group: str
    snap_id: str
    removed_files: int
    removed_bytes: int
    by_source: dict[str, dict[str, int]] = field(default_factory=dict)
    credit_ids: tuple[str, ...] = ()
    in_flight_decision_ids: tuple[str, ...] = ()

    def apply_to_baseline(self, files_then: int, bytes_then: int) -> tuple[int, int]:
        return (
            max(0, files_then - self.removed_files),
            max(0, bytes_then - self.removed_bytes),
        )


# ---------------------------------------------------------------- canonical path & safety guards

def _compute_decision_sha256(
    *,
    schema_version: int,
    decision_id: str,
    action: str,
    authorized_by: AuthorizedBy,
    reason: str,
    created_at: str,
    expires_at: str | None,
    targets: Sequence[DecisionTarget],
    allowlist_target: dict[str, str] | None,
) -> str:
    body = {
        "schema_version": schema_version,
        "decision_id": decision_id,
        "action": action,
        "authorized_by": authorized_by.to_dict(),
        "reason": reason,
        "created_at": created_at,
        "expires_at": expires_at,
        "targets": [
            {
                "requested_path": t.requested_path,
                "canonical_path": t.canonical_path,
                "entry_type": t.entry_type,
                "witness": t.witness.to_dict() if t.witness is not None else None,
            }
            for t in targets
        ],
        "allowlist_target": dict(allowlist_target) if allowlist_target is not None else None,
    }
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _verify_decision_sha256(record: DecisionRecord) -> bool:
    expected = _compute_decision_sha256(
        schema_version=record.schema_version,
        decision_id=record.decision_id,
        action=record.action,
        authorized_by=record.authorized_by,
        reason=record.reason,
        created_at=record.created_at,
        expires_at=record.expires_at,
        targets=record.targets,
        allowlist_target=record.allowlist_target,
    )
    return record.decision_sha256 == expected


def canonicalize_path(raw_path: str, *, home: Path | str | None = None) -> str:
    """Normalize a target path per §5.6: resolve parent symlinks without following top-level symlink."""
    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        raise GuardError(f"invalid target path: {raw_path!r}")
    if any(ch in raw_path for ch in GLOB_CHARS):
        raise GuardError(f"glob metacharacters are forbidden in decision targets: {raw_path!r}")
    text = raw_path.strip()
    if text == "~" or text.startswith("~/"):
        base = str(home) if home is not None else str(Path.home())
        text = base.rstrip("/") + text[1:]
    if not text.startswith("/"):
        raise GuardError(f"relative target path is forbidden: {raw_path!r}")
    if ".." in Path(text).parts:
        raise GuardError(f"parent-traversal ('..') is forbidden in decision targets: {raw_path!r}")
    stripped = text.rstrip("/")
    if not stripped:
        return "/"
    parent = os.path.dirname(stripped) or "/"
    name = os.path.basename(stripped)
    if not name or name in (".", ".."):
        return os.path.realpath(stripped)
    return str(Path(os.path.realpath(parent)) / name)


def _bidir_contains(path_a: Path, path_b: Path) -> bool:
    return path_a == path_b or path_a.is_relative_to(path_b) or path_b.is_relative_to(path_a)


def _config_root() -> Path:
    return Path(__file__).resolve().parents[2] / "config"


@functools.lru_cache(maxsize=1)
def _load_delete_guard_paths() -> dict[str, Any]:
    """The ONE protected/dangerous/managed path declaration, read from `config/delete-guard.json`.

    Fail-closed: a missing, unreadable, malformed or incomplete file raises `GuardError`; there is no second
    hardcoded list and no fallback. Cached so a steady-state decision is one read, and `cache_clear()` re-reads.
    """
    path = _config_root() / "delete-guard.json"
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
    except (OSError, ValueError) as error:
        raise GuardError(f"{path}: cannot read the shared delete-guard declarations: {error}") from error
    if not isinstance(data, dict):
        raise GuardError(f"{path}: the path declarations must be a JSON object")

    def strings(name: str, *, required: bool) -> list[str]:
        value = data.get(name)
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise GuardError(f"{path}: {name} must be a list of strings")
        if required and not value:
            raise GuardError(f"{path}: {name} must list at least one entry")
        return list(value)

    protected_abs = strings("protected_abs", required=True)
    protected_home_rel = strings("protected_home_rel", required=True)
    dangerous_abs = strings("dangerous_abs", required=True)
    managed_home_rel = strings("managed_home_rel", required=True)
    pattern = data.get("drive_root_pattern")
    if not isinstance(pattern, str) or not pattern:
        raise GuardError(f"{path}: drive_root_pattern must be a non-empty regular expression string")
    try:
        drive_root_re = re.compile(pattern)
    except re.error as error:
        raise GuardError(f"{path}: drive_root_pattern does not compile: {error}") from error
    return {
        "protected_abs": protected_abs,
        "protected_home_rel": protected_home_rel,
        "dangerous_abs": dangerous_abs,
        "managed_home_rel": managed_home_rel,
        "drive_root_re": drive_root_re,
    }


def _danger_hit(canonical_path: str, home_real: str) -> bool:
    """Exact parity with delete_guard.danger_hit (§5.6 / §5.9), from the one shared config declaration."""
    cfg = _load_delete_guard_paths()
    p = canonical_path.rstrip("/") or "/"
    home_clean = home_real.rstrip("/") or "/"
    protected = [x.rstrip("/") or "/" for x in cfg["protected_abs"]] + [
        home_clean if rel == "" else f"{home_clean}/{rel.lstrip('/')}".rstrip("/")
        for rel in cfg["protected_home_rel"]
    ]
    dangerous = protected + [x.rstrip("/") or "/" for x in cfg["dangerous_abs"]]
    if p in dangerous:
        return True
    if any(q.startswith(p + "/") for q in protected):
        return True
    return bool(cfg["drive_root_re"].fullmatch(p))


def validate_target_safety(
    canonical_path: str,
    *,
    home: Path | str | None = None,
    protected_roots: Sequence[Path | str] = (),
) -> None:
    """Enforce §5.6 target safety: danger_hit, P4 N1.5 MANAGED, and vault/state bidirectional containment."""
    if not canonical_path or not canonical_path.startswith("/") or any(ch in canonical_path for ch in GLOB_CHARS):
        raise GuardError(f"unsafe target path: {canonical_path!r}")
    home_real = os.path.realpath(str(home) if home is not None else str(Path.home()))
    p_str = canonical_path.rstrip("/") or "/"
    p_path = Path(p_str)

    if _danger_hit(p_str, home_real):
        raise GuardError(f"refused protected danger_hit root: {canonical_path}")

    # History-managed stores (config/delete-guard.json::managed_home_rel) — exact bidirectional containment;
    # error hint below currently cites retired 'oc.sh history prune --key K [--now]'.
    managed_roots = tuple(
        os.path.realpath(home_real if rel == "" else f"{home_real}/{rel.lstrip('/')}")
        for rel in _load_delete_guard_paths()["managed_home_rel"]
    )
    for managed in managed_roots:
        m_path = Path(managed)
        if _bidir_contains(p_path, m_path):
            raise GuardError(
                f"refused P4 MANAGED store {canonical_path} (conflicts with {managed}); "
                "use: oc.sh history prune --key K [--now]"
            )

    # Configured Backup Vault / state / decisions roots — exact bidirectional containment.
    for raw_root in protected_roots:
        if raw_root is None:
            continue
        r_str = str(raw_root).strip()
        if not r_str:
            continue
        r_path = Path(os.path.realpath(r_str))
        if _bidir_contains(p_path, r_path):
            raise GuardError(
                f"refused protected backup vault/state root {canonical_path} (conflicts with {r_path})"
            )


def _cat_protected_roots(cat: Catalog, decisions_dir: Path) -> tuple[Path, ...]:
    roots: list[Path] = [decisions_dir]
    if hasattr(cat, "protected_roots") and callable(cat.protected_roots):
        roots.extend(cat.protected_roots())
    else:
        for attr in ("local_root", "library_root", "state_dir", "decisions_dir"):
            val = getattr(cat, attr, None)
            if val is not None:
                roots.append(Path(val))
    return tuple(roots)


# ---------------------------------------------------------------- atomic I/O & short lock

def _ensure_store_dirs(decisions_dir: Path) -> None:
    decisions_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(decisions_dir, 0o700)
    for sub in ("active", "consumed", "receipts"):
        p = decisions_dir / sub
        p.mkdir(parents=True, exist_ok=True)
        os.chmod(p, 0o700)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    raw = (json.dumps(payload, indent=2, sort_keys=False) + "\n").encode("utf-8")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o600)
    closed = False
    try:
        os.write(fd, raw)
        os.fsync(fd)
        os.close(fd)
        closed = True
    except Exception as err:
        cleanup_errors: list[str] = []
        if not closed:
            try:
                os.close(fd)
            except OSError as close_err:
                cleanup_errors.append(f"close({tmp}): {close_err}")
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        except OSError as unlink_err:
            cleanup_errors.append(f"unlink({tmp}): {unlink_err}")
        if cleanup_errors:
            err.add_note(f"cleanup failed: {'; '.join(cleanup_errors)}")
        raise
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _read_json(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except ValueError as err:
        raise GuardError(f"{path}: invalid JSON: {err}") from err
    if not isinstance(data, dict):
        raise GuardError(f"{path}: expected a JSON object, got {type(data).__name__}")
    return data


@contextlib.contextmanager
def _decisions_lock(decisions_dir: Path) -> Iterator[None]:
    """Acquire exclusive decisions.lock for <1 ms JSON CAS + O(1) lstat re-check ONLY."""
    _ensure_store_dirs(decisions_dir)
    lock_path = decisions_dir / "decisions.lock"
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _validate_decision_id(decision_id: str) -> None:
    if not isinstance(decision_id, str) or not DECISION_ID_RE.fullmatch(decision_id):
        raise GuardError(f"invalid decision_id: {decision_id!r}")


def _prune_old_records_locked(decisions_dir: Path, now: datetime | None = None) -> int:
    """Prune consumed/ and receipts/ entries older than 90 days by recorded timestamp only (no st_mtime fallback).

    Returns the count of records lacking a valid recorded timestamp (kept rather than guessed).
    """
    cutoff = (now or utc_now()) - timedelta(days=CONSUMED_RETENTION_DAYS)
    unprunable_without_timestamp = 0
    for sub, ts_keys in (
        ("consumed", ("cancelled_at", "created_at")),
        ("receipts", ("finished_at", "started_at")),
    ):
        folder = decisions_dir / sub
        try:
            entries = list(os.scandir(folder))
        except FileNotFoundError:
            continue
        for entry in entries:
            if not entry.name.endswith(".json") or entry.name.startswith("."):
                continue
            path = Path(entry.path)
            data = _read_json(path)
            stamp: datetime | None = None
            if sub == "consumed":
                target_times = [
                    _parse_iso(t.get("consumed_at"))
                    for t in (data.get("targets") or [])
                    if isinstance(t, dict)
                ]
                valid_target_times = [t for t in target_times if t is not None]
                if valid_target_times:
                    stamp = max(valid_target_times)
            if stamp is None:
                for key in ts_keys:
                    stamp = _parse_iso(data.get(key))
                    if stamp is not None:
                        break
            if stamp is None:
                unprunable_without_timestamp += 1
                continue
            if stamp < cutoff:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(path)
    return unprunable_without_timestamp


# ---------------------------------------------------------------- -shm-immune witness & live holders

def _mode_to_entry_type(mode: int) -> str:
    if stat.S_ISLNK(mode):
        return "symlink"
    if stat.S_ISDIR(mode):
        return "dir"
    if stat.S_ISREG(mode):
        return "file"
    raise GuardError(f"unsupported file mode {oct(mode)} for witness")


def _is_ignored_sqlite_sidecar(name: str, size: int) -> bool:
    """Return True for SQLite sidecars created by read-only opens (-shm, or empty 0-byte -wal)."""
    return name.endswith("-shm") or (name.endswith("-wal") and size == 0)


def capture_witness(canonical_path: str) -> Witness:
    """Capture a -shm-immune file/symlink disk witness outside decisions.lock (§5.6)."""
    st = os.lstat(canonical_path)
    entry_type = _mode_to_entry_type(st.st_mode)
    if entry_type == "file":
        return Witness(
            st_dev=st.st_dev,
            st_ino=st.st_ino,
            entry_type="file",
            size_bytes=st.st_size,
            file_count=1,
            max_data_mtime_ns=st.st_mtime_ns,
            singleton_lock_target=None,
        )
    if entry_type == "symlink":
        lock_target: str | None = None
        if os.path.basename(canonical_path) == "SingletonLock":
            lock_target = os.readlink(canonical_path)
        return Witness(
            st_dev=st.st_dev,
            st_ino=st.st_ino,
            entry_type="symlink",
            size_bytes=0,
            file_count=1,
            max_data_mtime_ns=st.st_mtime_ns,
            singleton_lock_target=lock_target,
        )

    # Directory walk: regular files and symlinks only; excludes *-shm sidecars and dir inodes.
    size_bytes = 0
    file_count = 0
    max_data_mtime_ns = 0
    singleton_locks: list[tuple[str, str]] = []
    stack: list[tuple[str, str]] = [(canonical_path, "")]
    while stack:
        cur_dir, rel_prefix = stack.pop()
        try:
            entries = list(os.scandir(cur_dir))
        except FileNotFoundError:
            continue
        for entry in entries:
            rel = f"{rel_prefix}/{entry.name}" if rel_prefix else entry.name
            try:
                est = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(est.st_mode):
                file_count += 1
                if est.st_mtime_ns > max_data_mtime_ns:
                    max_data_mtime_ns = est.st_mtime_ns
                if entry.name == "SingletonLock":
                    try:
                        singleton_locks.append((rel, os.readlink(entry.path)))
                    except FileNotFoundError:
                        pass
            elif stat.S_ISDIR(est.st_mode):
                # Directory inodes explicitly excluded from max_data_mtime_ns.
                stack.append((entry.path, rel))
            elif stat.S_ISREG(est.st_mode):
                if _is_ignored_sqlite_sidecar(entry.name, est.st_size):
                    # *-shm and 0-byte *-wal sidecars excluded so read-only SQLite opens never break witnesses.
                    continue
                file_count += 1
                size_bytes += est.st_size
                if est.st_mtime_ns > max_data_mtime_ns:
                    max_data_mtime_ns = est.st_mtime_ns
            # Sockets, FIFOs, and special files are skipped structurally.

    lock_summary: str | None = None
    if len(singleton_locks) == 1:
        lock_summary = singleton_locks[0][1]
    elif len(singleton_locks) > 1:
        lock_summary = ";".join(f"{rel}={target}" for rel, target in sorted(singleton_locks))

    return Witness(
        st_dev=st.st_dev,
        st_ino=st.st_ino,
        entry_type="dir",
        size_bytes=size_bytes,
        file_count=file_count,
        max_data_mtime_ns=max_data_mtime_ns,
        singleton_lock_target=lock_summary,
    )


def check_live_holders(canonical_path: str) -> HolderEvidence:
    """Check open fds and Chromium SingletonLock PIDs outside decisions.lock; propagate OsProbeUnknown."""
    from adapters import os_probes

    scan = os_probes.scan_proc_fds([canonical_path], match_descendants=True)
    locks = [item.to_dict() for item in os_probes.find_singleton_locks(canonical_path)]
    active = bool(scan.pids) or any(bool(item.get("pid_alive")) for item in locks)
    return HolderEvidence(
        checked_at=utc_iso(),
        open_fd_pids=scan.pids,
        lock_symlinks=tuple(locks),
        active_in_use=active,
        hidden_fd_count=scan.hidden_count,
    )


# ---------------------------------------------------------------- §5.5 strict shrink-credit predicate

def _matches_exclude_pattern(rel: str, basename: str, patterns: Sequence[str]) -> bool:
    clean_rel = rel.strip("/")
    parts = clean_rel.split("/") if clean_rel else []
    for raw_pat in patterns:
        pat = raw_pat.rstrip("/")
        if not pat:
            continue
        if "/" in pat:
            if fnmatch.fnmatchcase(clean_rel, pat):
                return True
            # Also exclude descendants when a directory path itself is excluded.
            if fnmatch.fnmatchcase(clean_rel, pat + "/*"):
                return True
            # Check ancestor prefixes in case canonical_path sits below an excluded directory.
            acc = ""
            for part in parts:
                acc = f"{acc}/{part}" if acc else part
                if fnmatch.fnmatchcase(acc, pat):
                    return True
        else:
            if fnmatch.fnmatchcase(basename, pat):
                return True
            if any(fnmatch.fnmatchcase(part, pat) for part in parts):
                return True
    return False


def matching_strict_sources(cat: Catalog, canonical_path: str) -> list[tuple[str, str]]:
    """Single normative §5.5 strict shrink-credit predicate across backup.vault and backup.decisions."""
    matches: list[tuple[str, str]] = []
    target_path = Path(canonical_path)
    basename = target_path.name
    universal = tuple(getattr(cat, "universal_excludes", ()))

    for asset in cat.groups.values():
        if getattr(asset, "shrink_policy", None) != "strict":
            continue
        resolved_root = getattr(asset, "resolved_root", None)
        if resolved_root is None:
            continue
        root_real = Path(os.path.realpath(str(resolved_root)))
        if not target_path.is_relative_to(root_real):
            continue
        rel_from_root = target_path.relative_to(root_real).as_posix()
        excludes = tuple(getattr(asset, "effective_excludes", ())) + universal
        if _matches_exclude_pattern(rel_from_root, basename, excludes):
            continue

        for src in getattr(asset, "effective_sources", ()):
            clean_src = src.strip("/")
            if not clean_src:
                continue
            if any(ch in clean_src for ch in GLOB_CHARS):
                # Glob source (e.g., .claude/settings*): match rel_from_root or any parent prefix.
                parts = rel_from_root.split("/")
                acc = ""
                matched = False
                for part in parts:
                    acc = f"{acc}/{part}" if acc else part
                    if fnmatch.fnmatchcase(acc, clean_src):
                        matched = True
                        break
                if matched:
                    matches.append((asset.group, src))
            else:
                src_canon = Path(os.path.realpath(str(Path(resolved_root) / clean_src)))
                if target_path.is_relative_to(src_canon):
                    matches.append((asset.group, src))
    return matches


# ---------------------------------------------------------------- public ledger API

def load_active(
    decisions_dir: Path | str | None = None,
    *,
    refuse_corrupt: bool = False,
) -> ActiveDecisions:
    """Load valid active/executing decisions (absent directory -> empty; unreadable dir raises; corrupt entries named).

    When ``refuse_corrupt=True``, any entry recorded in ``corrupt_files`` raises ``GuardError`` naming it.
    """
    root = resolve_decisions_dir(decisions_dir)
    active_dir = root / "active"
    records: list[DecisionRecord] = []
    corrupt: list[str] = []
    try:
        entries = sorted(os.scandir(active_dir), key=lambda e: e.name)
    except FileNotFoundError:
        return ActiveDecisions()
    for entry in entries:
        if not entry.name.endswith(".json") or entry.name.startswith("."):
            continue
        try:
            data = _read_json(Path(entry.path))
            rec = DecisionRecord.from_dict(data)
        except (OSError, GuardError, KeyError, TypeError, ValueError):
            corrupt.append(entry.name)
            continue
        if rec.action not in VALID_ACTIONS or rec.state not in ("active", "executing"):
            corrupt.append(entry.name)
            continue
        if not _verify_decision_sha256(rec):
            corrupt.append(entry.name)
            continue
        records.append(rec)
    records.sort(key=lambda r: (r.created_at, r.decision_id))
    result = ActiveDecisions(decisions=tuple(records), corrupt_files=tuple(corrupt))
    if refuse_corrupt:
        result.refuse_if_corrupt()
    return result


@functools.lru_cache(maxsize=1)
def _load_actor_authorities() -> tuple[str, ...]:
    """The actor authorities declared by `config/actors.toml`; fail closed when they disagree with this writer."""
    path = _config_root() / "actors.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise GuardError(f"{path}: cannot read the actor authorities: {error}") from error
    order = ((data.get("authorities") or {}).get("order")) if isinstance(data, dict) else None
    if not isinstance(order, list) or not all(isinstance(item, str) for item in order):
        raise GuardError(f"{path}: authorities.order must be a list of strings")
    if not set(VALID_ROLES).issubset(set(order)):
        raise GuardError(f"{path}: authorities.order must include {sorted(VALID_ROLES)}")
    return tuple(order)


def _validate_authority_ref(ref: str) -> str:
    """One new authority reference must parse through an H19 codec: AP/UUID handle, DR/CLM/DK/CW id, or Manager-Session id."""
    import anchor_ids
    from memory import ids as memory_ids
    from manager_session_ids import parse_manager_session

    text = ref.strip()
    if anchor_ids.try_parse_handle(text) is not None:
        return text
    if memory_ids.is_valid(text):
        return text
    try:
        parse_manager_session(text)
    except (TypeError, ValueError):
        raise GuardError(
            f"invalid authority_ref {text!r}: must be a valid AP/UUID handle, DR/CLM/DK/CW id, or Manager-Session id"
        ) from None
    return text


# @beacon[
#   id=backup.decisions@create_decision,
#   slice_labels=opc-backup,opc-delete-guard,opc-stores,
#   kind=ast,
#   comment=Validates a delete/ignore/allowlist DecisionRequest via validate_target_safety against config/delete-guard.json danger_hit, bidirectional managed_home_rel containment (unconditionally refusing History-managed stores; error text currently cites retired 'oc.sh history prune --key K [--now]'), vault/state bidirectional containment, and config/actors.toml authorities; captures -shm-immune disk witnesses outside decisions.lock, records caller session strictly via I-3 engine.identity.session_identity (null + session_refusal on IdentityRefused) and explicit --by-actor or null, defaults expires_at to null, prunes consumed/receipts older than 90 days on write, and writes a backup-decision/1 record atomically under <1 ms decisions.lock.,
# ]
def create_decision(
    req: DecisionRequest,
    cat: Catalog,
    decisions_dir: Path | str | None = None,
) -> DecisionRecord:
    """Create and persist a Decision-Record v1 into active/<decision_id>.json."""
    if req.action not in VALID_ACTIONS:
        raise GuardError(f"invalid decision action: {req.action!r}")
    if req.by_role not in VALID_ROLES:
        raise GuardError(f"invalid authorized_by role: {req.by_role!r} (expected dan | manager | desk)")
    _load_actor_authorities()
    if not isinstance(req.by_ref, str) or not req.by_ref.strip():
        raise GuardError("authority_ref (--by-ref) is required and must be non-empty")
    _validate_authority_ref(req.by_ref)
    if not isinstance(req.reason, str) or not req.reason.strip():
        raise GuardError("reason is required and must be non-empty")
    if not req.paths:
        raise GuardError("at least one target path is required")

    store_dir = resolve_decisions_dir(decisions_dir if decisions_dir is not None else getattr(cat, "decisions_dir", None))
    home_path = Path(cat.home)
    home_real = Path(os.path.realpath(str(home_path)))
    protected = _cat_protected_roots(cat, store_dir)

    allowlist_target: dict[str, str] | None = None
    if req.action == "allowlist":
        group = req.allowlist_group
        if group is None and isinstance(req.allowlist_target, dict):
            group = req.allowlist_target.get("group")
        if group not in ALLOWLIST_GROUPS:
            raise GuardError(f"allowlist decisions require group in {ALLOWLIST_GROUPS}, got {group!r}")
        if group not in cat.groups or cat.groups[group].kind != "tree":
            raise GuardError(f"allowlist target group {group!r} is not a tree group in catalog")
        allowlist_target = {"group": group}
    else:
        if req.allowlist_group is not None or req.allowlist_target is not None:
            raise GuardError(f"allowlist_target is only valid for action='allowlist', not {req.action!r}")

    watched_reals = tuple(
        Path(os.path.realpath(str(home_path / wr.strip("/"))))
        for wr in getattr(cat, "watched_roots", ())
    )

    # Validate paths and capture witnesses strictly OUTSIDE decisions.lock.
    targets: list[DecisionTarget] = []
    seen_canonical: set[str] = set()
    for raw_path in req.paths:
        canonical = canonicalize_path(raw_path, home=home_path)
        if canonical in seen_canonical:
            continue
        seen_canonical.add(canonical)
        validate_target_safety(canonical, home=home_real, protected_roots=protected)

        if req.action == "allowlist":
            c_path = Path(canonical)
            if not any(c_path != wr and c_path.is_relative_to(wr) for wr in watched_reals):
                raise GuardError(
                    f"allowlist target {canonical} must sit strictly inside a watched root "
                    f"({[str(w) for w in watched_reals]})"
                )

        witness: Witness | None = None
        if req.action == "delete":
            try:
                witness = capture_witness(canonical)
            except FileNotFoundError as exc:
                raise GuardError(f"delete target does not exist on disk: {canonical}") from exc
            entry_type = witness.entry_type
            scopes = [
                {"group": grp, "source": src}
                for grp, src in matching_strict_sources(cat, canonical)
            ]
        else:
            scopes = []
            if os.path.lexists(canonical):
                witness = capture_witness(canonical)
                entry_type = witness.entry_type
            else:
                entry_type = "absent"

        targets.append(
            DecisionTarget(
                requested_path=raw_path,
                canonical_path=canonical,
                entry_type=entry_type,
                witness=witness,
                credit_scopes=scopes,
            )
        )

    now = utc_now()
    created_at = utc_iso(now)
    decision_id = _new_id("bd", now)
    actor = req.by_actor.strip() if isinstance(req.by_actor, str) and req.by_actor.strip() else None
    session_refusal: str | None = None
    if req.session is not None:
        session: str | None = req.session
    else:
        import importlib

        identity_mod = importlib.import_module("engine.identity")
        try:
            session = _detect_session()
        except identity_mod.IdentityRefused as err:
            session = None
            session_refusal = str(err.code)
    auth = AuthorizedBy(
        role=req.by_role,
        actor=actor,
        authority_ref=req.by_ref.strip(),
        session=session,
        session_refusal=session_refusal,
    )
    expires_at = req.expires_at  # None by default ([ap:XY27PH], A12)
    sha = _compute_decision_sha256(
        schema_version=1,
        decision_id=decision_id,
        action=req.action,
        authorized_by=auth,
        reason=req.reason.strip(),
        created_at=created_at,
        expires_at=expires_at,
        targets=targets,
        allowlist_target=allowlist_target,
    )
    record = DecisionRecord(
        schema_version=1,
        decision_id=decision_id,
        action=req.action,
        state="active",
        authorized_by=auth,
        reason=req.reason.strip(),
        created_at=created_at,
        expires_at=expires_at,
        targets=targets,
        allowlist_target=allowlist_target,
        decision_sha256=sha,
    )

    with _decisions_lock(store_dir):
        _write_json_atomic(store_dir / "active" / f"{decision_id}.json", record.to_dict())
        _prune_old_records_locked(store_dir, now)

    return record


def cancel_decision(decision_id: str, decisions_dir: Path | str | None = None) -> DecisionRecord:
    """Cancel an active decision and move it atomically from active/ to consumed/."""
    _validate_decision_id(decision_id)
    store_dir = resolve_decisions_dir(decisions_dir)
    now = utc_now()
    with _decisions_lock(store_dir):
        active_path = store_dir / "active" / f"{decision_id}.json"
        if not active_path.exists():
            raise FileNotFoundError(f"active decision not found: {decision_id}")
        data = _read_json(active_path)
        try:
            record = DecisionRecord.from_dict(data)
        except (KeyError, TypeError, ValueError) as err:
            raise GuardError(f"corrupt active decision {active_path.name}: {err}") from err
        if not _verify_decision_sha256(record):
            raise GuardError(f"corrupt active decision checksum mismatch: {active_path.name}")
        if record.state == "executing":
            raise GuardError(f"cannot cancel decision {decision_id}: currently executing in backup.vault")
        record.state = "cancelled"
        record.cancelled_at = utc_iso(now)
        _write_json_atomic(store_dir / "consumed" / f"{decision_id}.json", record.to_dict())
        with contextlib.suppress(FileNotFoundError):
            os.unlink(active_path)
        _prune_old_records_locked(store_dir, now)
    return record


# @beacon[
#   id=backup.decisions@verify_target,
#   slice_labels=opc-backup,opc-delete-guard,
#   kind=ast,
#   comment=Verifies one delete target outside decisions.lock: safety guards, parent realpath stability, lstat inode/type identity, os_probes fd-holder and SingletonLock live-holder checks, and -shm-immune witness equality (or monotonic-shrink bounds when allow_partial_retry=True).,
# ]
def verify_target(
    target: DecisionTarget,
    *,
    allow_partial_retry: bool = False,
    home: Path | str | None = None,
    protected_roots: Sequence[Path | str] | None = None,
) -> TargetVerifyResult:
    """Verify a target's safety, parent realpath, live holders, and -shm-immune witness outside decisions.lock."""
    canonical = target.canonical_path
    try:
        validate_target_safety(
            canonical,
            home=home,
            protected_roots=tuple(protected_roots or ()),
        )
    except GuardError as err:
        return TargetVerifyResult(ok=False, post_state="error", reason=str(err))

    # Verify parent realpath unchanged (catch symlink swap of parent directory).
    try:
        recomputed = canonicalize_path(canonical, home=home)
    except GuardError as err:
        return TargetVerifyResult(ok=False, post_state="error", reason=str(err))
    if recomputed != canonical:
        return TargetVerifyResult(
            ok=False,
            post_state="witness_changed",
            reason=f"parent symlink swap detected: {canonical} now resolves to {recomputed}",
            changed_fields=("parent_realpath",),
        )

    if target.witness is None:
        return TargetVerifyResult(
            ok=False,
            post_state="error",
            reason=f"decision target {canonical} carries no witness",
        )
    w = target.witness

    try:
        st = os.lstat(canonical)
    except FileNotFoundError:
        return TargetVerifyResult(
            ok=False,
            post_state="already_absent",
            reason=f"target is already absent on disk: {canonical}",
        )
    except OSError as err:
        return TargetVerifyResult(ok=False, post_state="error", reason=f"lstat failed on {canonical}: {err}")

    try:
        cur_type = _mode_to_entry_type(st.st_mode)
    except GuardError as err:
        return TargetVerifyResult(ok=False, post_state="error", reason=str(err))

    id_changes: list[str] = []
    if st.st_dev != w.st_dev:
        id_changes.append("st_dev")
    if st.st_ino != w.st_ino:
        id_changes.append("st_ino")
    if cur_type != w.entry_type:
        id_changes.append("entry_type")
    if id_changes:
        return TargetVerifyResult(
            ok=False,
            post_state="witness_changed",
            reason=(
                f"target identity changed at {canonical} ({', '.join(id_changes)}): "
                f"witnessed ({w.st_dev}, {w.st_ino}, {w.entry_type}) vs "
                f"current ({st.st_dev}, {st.st_ino}, {cur_type})"
            ),
            changed_fields=tuple(id_changes),
        )

    # Check live holders (/proc/*/fd + SingletonLock PIDs); hold on OsProbeUnknown ("not known").
    from adapters import os_probes

    try:
        holders = check_live_holders(canonical)
    except os_probes.OsProbeUnknown as err:
        return TargetVerifyResult(
            ok=False,
            post_state="held_in_use",
            reason=f"cannot verify live holders at {canonical}: {err}",
        )
    if holders.active_in_use:
        live_lock_pids = sorted(
            {int(ls["pid"]) for ls in holders.lock_symlinks if ls.get("pid_alive") and ls.get("pid") is not None}
        )
        parts: list[str] = []
        if holders.open_fd_pids:
            parts.append(f"open_fd_pids={list(holders.open_fd_pids)}")
        if live_lock_pids:
            parts.append(f"live_singleton_lock_pids={live_lock_pids}")
        return TargetVerifyResult(
            ok=False,
            post_state="held_in_use",
            reason=f"target is held in use at {canonical} ({'; '.join(parts)})",
            holder_evidence=holders,
        )

    # Capture -shm-immune current witness and verify.
    try:
        cur = capture_witness(canonical)
    except FileNotFoundError:
        return TargetVerifyResult(
            ok=False,
            post_state="already_absent",
            reason=f"target disappeared during witness check: {canonical}",
            holder_evidence=holders,
        )
    except (GuardError, OSError) as err:
        return TargetVerifyResult(ok=False, post_state="error", reason=str(err), holder_evidence=holders)

    if (cur.st_dev, cur.st_ino, cur.entry_type) != (w.st_dev, w.st_ino, w.entry_type):
        return TargetVerifyResult(
            ok=False,
            post_state="witness_changed",
            reason=f"target identity changed during scan at {canonical}",
            holder_evidence=holders,
            current_witness=cur,
            changed_fields=("st_ino",),
        )

    changed: list[str] = []
    if allow_partial_retry:
        if cur.file_count > w.file_count:
            changed.append("file_count")
        if cur.size_bytes > w.size_bytes:
            changed.append("size_bytes")
        if cur.max_data_mtime_ns > w.max_data_mtime_ns:
            changed.append("max_data_mtime_ns")
        if cur.singleton_lock_target not in (w.singleton_lock_target, None):
            changed.append("singleton_lock_target")
    else:
        if cur.max_data_mtime_ns != w.max_data_mtime_ns:
            changed.append("max_data_mtime_ns")
        if cur.file_count != w.file_count:
            changed.append("file_count")
        if cur.size_bytes != w.size_bytes:
            changed.append("size_bytes")
        if cur.singleton_lock_target != w.singleton_lock_target:
            changed.append("singleton_lock_target")

    if changed:
        return TargetVerifyResult(
            ok=False,
            post_state="witness_changed",
            reason=(
                f"witness changed at {canonical} (fields: {', '.join(changed)}); "
                "re-inspect via oc.sh backup unaccounted"
            ),
            holder_evidence=holders,
            current_witness=cur,
            changed_fields=tuple(changed),
        )

    return TargetVerifyResult(
        ok=True,
        post_state="ok",
        reason=None,
        holder_evidence=holders,
        current_witness=cur,
    )


def claim_for_vault(
    decision_id: str,
    decisions_dir: Path | str | None = None,
    *,
    takeover_shell: bool = False,
) -> DecisionRecord:
    """Atomically claim eligible delete targets for backup.vault under <1 ms decisions.lock.

    Pure boolean mutual exclusion (zero wall-clock timers): any unconsumed target
    carrying `admitted_at != None` is skipped (`shell_pending_paths`) unless
    `takeover_shell=True`.
    """
    _validate_decision_id(decision_id)
    store_dir = resolve_decisions_dir(decisions_dir)
    with _decisions_lock(store_dir):
        active_path = store_dir / "active" / f"{decision_id}.json"
        if not active_path.exists():
            raise FileNotFoundError(f"active decision not found: {decision_id}")
        data = _read_json(active_path)
        try:
            record = DecisionRecord.from_dict(data)
        except (KeyError, TypeError, ValueError) as err:
            raise GuardError(f"corrupt active decision {active_path.name}: {err}") from err
        if not _verify_decision_sha256(record):
            raise GuardError(f"decision checksum mismatch: {decision_id} ({active_path.name})")
        if record.action != "delete":
            raise GuardError(f"decision {decision_id} has action={record.action!r}, not 'delete'")
        if record.state not in ("active", "executing"):
            raise GuardError(f"decision {decision_id} is in state={record.state!r}, cannot claim")

        was_executing = record.state == "executing"
        claimed: list[str] = []
        shell_pending: list[str] = []
        for target in record.targets:
            if target.consumed_at is not None:
                continue
            if target.admitted_at is not None and not takeover_shell:
                shell_pending.append(target.canonical_path)
            else:
                claimed.append(target.canonical_path)

        if claimed:
            record.state = "executing"
            _write_json_atomic(active_path, record.to_dict())

        record.was_executing = was_executing
        record.claimed_paths = tuple(claimed)
        record.shell_pending_paths = tuple(shell_pending)
    return record


def _load_shrink_credits_locked(store_dir: Path) -> dict[str, Any]:
    path = store_dir / "shrink-credits.json"
    if not path.exists():
        return {"schema": "backup-shrink-credits/1", "schema_version": 1, "credits": [], "high_water": {}}
    data = _read_json(path)
    if data.get("schema_version") != 1:
        raise GuardError(f"{path}: unsupported shrink-credits schema_version {data.get('schema_version')!r}")
    credits = data.get("credits")
    high_water = data.get("high_water")
    return {
        "schema": "backup-shrink-credits/1",
        "schema_version": 1,
        "credits": list(credits) if isinstance(credits, list) else [],
        "high_water": dict(high_water) if isinstance(high_water, dict) else {},
    }


def _hw_key(decision_id: str, canonical_path: str, group: str, source: str) -> str:
    return f"{decision_id}|{canonical_path}|{group}|{source}"


def _prune_shrink_credits_locked(
    store: dict[str, Any],
    store_dir: Path,
    now: datetime | None = None,
) -> None:
    cutoff = (now or utc_now()) - timedelta(days=CONSUMED_RETENTION_DAYS)
    kept_credits: list[dict[str, Any]] = []
    live_keys: set[str] = set()
    for row in store.get("credits", []):
        if not isinstance(row, dict):
            continue
        applied = row.get("applied_in_snapshot")
        rec_ts = _parse_iso(row.get("recorded_at"))
        if applied is not None and rec_ts is not None and rec_ts < cutoff:
            continue
        kept_credits.append(row)
        live_keys.add(
            _hw_key(
                str(row.get("decision_id", "")),
                str(row.get("canonical_path", "")),
                str(row.get("group", "")),
                str(row.get("source", "")),
            )
        )
    store["credits"] = kept_credits

    active_ids: set[str] = set()
    active_dir = store_dir / "active"
    try:
        active_entries = list(os.scandir(active_dir))
    except FileNotFoundError:
        active_entries = []
    for entry in active_entries:
        if entry.name.endswith(".json") and not entry.name.startswith("."):
            active_ids.add(entry.name[:-5])

    hw = store.get("high_water") or {}
    kept_hw: dict[str, Any] = {}
    for key, entry in hw.items():
        if not isinstance(entry, dict):
            continue
        dec_id = str(entry.get("decision_id", ""))
        upd = _parse_iso(entry.get("updated_at"))
        if key in live_keys or dec_id in active_ids or upd is None or upd >= cutoff:
            kept_hw[key] = entry
    store["high_water"] = kept_hw


def _append_shrink_credits_locked(
    store_dir: Path,
    credits: Sequence[ShrinkCredit],
    now: datetime | None = None,
) -> None:
    """Persist prepared credits, keeping a strictly higher cumulative for one (decision, path, group, source).

    Exact duplicate credit_ids and non-increasing repeats are dropped, so Pass 2's remainder after a Pass 1
    partial credit is never lost and a re-prepared identical total is never double-counted. A prior cumulative
    already applied in a snapshot stays untouched; the higher total is appended under its own credit_id.
    """
    if not credits:
        return
    store = _load_shrink_credits_locked(store_dir)
    existing_by_id = {
        str(row.get("credit_id")): idx
        for idx, row in enumerate(store["credits"])
        if isinstance(row, dict)
    }
    indexes_by_tuple: dict[tuple[str, str, str, str], list[int]] = {}
    for idx, row in enumerate(store["credits"]):
        if not isinstance(row, dict):
            continue
        tup = (
            str(row.get("decision_id")),
            str(row.get("canonical_path")),
            str(row.get("group")),
            str(row.get("source")),
        )
        indexes_by_tuple.setdefault(tup, []).append(idx)
    for credit in credits:
        tup = (credit.decision_id, credit.canonical_path, credit.group, credit.source)
        if credit.credit_id in existing_by_id:
            continue
        prior_rows = [store["credits"][i] for i in indexes_by_tuple.get(tup, [])]
        if prior_rows:
            top_files = max(int(row.get("removed_files", 0)) for row in prior_rows)
            top_bytes = max(int(row.get("removed_bytes", 0)) for row in prior_rows)
            if credit.removed_files <= top_files and credit.removed_bytes <= top_bytes:
                continue  # exact duplicate or non-increasing repeat: already represented
        store["credits"].append(credit.to_dict())
        existing_by_id[credit.credit_id] = len(store["credits"]) - 1
        indexes_by_tuple.setdefault(tup, []).append(len(store["credits"]) - 1)
    _prune_shrink_credits_locked(store, store_dir, now)
    _write_json_atomic(store_dir / "shrink-credits.json", store)


def complete_vault_delete(
    decision_id: str,
    receipt: DeleteReceipt,
    decisions_dir: Path | str | None = None,
    *,
    shrink_credits: Sequence[ShrinkCredit] = (),
) -> DecisionRecord:
    """Finalize a backup.vault delete pass under <1 ms decisions.lock (§5.7 step 6)."""
    _validate_decision_id(decision_id)
    store_dir = resolve_decisions_dir(decisions_dir)
    now = utc_now()
    by_path = {t.canonical_path: t for t in receipt.targets}

    with _decisions_lock(store_dir):
        active_path = store_dir / "active" / f"{decision_id}.json"
        if not active_path.exists():
            raise FileNotFoundError(f"active decision not found: {decision_id}")
        data = _read_json(active_path)
        try:
            record = DecisionRecord.from_dict(data)
        except (KeyError, TypeError, ValueError) as err:
            raise GuardError(f"corrupt active decision {active_path.name}: {err}") from err

        _append_shrink_credits_locked(store_dir, shrink_credits, now)

        for target in record.targets:
            rt = by_path.get(target.canonical_path)
            if rt is None:
                continue
            if rt.post_state in ("deleted", "already_absent", "deleted_by_shell"):
                target.consumed_at = receipt.finished_at
                target.consumed_by = receipt.executor
                target.executor = receipt.executor
                target.receipt_id = receipt.receipt_id
                target.vault_partial_files = 0
                target.vault_partial_dirs = 0
                target.vault_partial_bytes = 0
                target.vault_partial_error = None
            elif rt.removed_files > 0 or rt.removed_dirs > 0 or rt.removed_bytes > 0:
                # Caught partial progress (post_state error / witness_changed / held_in_use): keep it on the
                # recorded approval so a later apply resumes monotonically instead of refusing witness_changed.
                target.vault_partial_files = max(target.vault_partial_files, rt.removed_files)
                target.vault_partial_dirs = max(target.vault_partial_dirs, rt.removed_dirs)
                target.vault_partial_bytes = max(target.vault_partial_bytes, rt.removed_bytes)
                target.vault_partial_error = rt.error

        if all(t.consumed_at is not None for t in record.targets):
            record.state = "consumed"
            _write_json_atomic(store_dir / "consumed" / f"{decision_id}.json", record.to_dict())
            with contextlib.suppress(FileNotFoundError):
                os.unlink(active_path)
        else:
            record.state = "active"
            _write_json_atomic(active_path, record.to_dict())

        _prune_old_records_locked(store_dir, now)

    return record


def write_delete_receipt(
    receipt: DeleteReceipt,
    decisions_dir: Path | str | None = None,
    *,
    mirror_root: Path | str | None = None,
) -> Path:
    """Write an authoritative delete receipt in ext4 and best-effort mirror to local_root/receipts/deletes/."""
    store_dir = resolve_decisions_dir(decisions_dir)
    _ensure_store_dirs(store_dir)
    receipt_path = store_dir / "receipts" / f"{receipt.receipt_id}.json"
    _write_json_atomic(receipt_path, receipt.to_dict())

    if mirror_root is not None:
        m_root = Path(mirror_root)
        marker = m_root / MARKER_FILE
        if m_root.is_dir() and marker.is_file():
            deletes_dir = m_root / "receipts" / "deletes"
            deletes_dir.mkdir(parents=True, exist_ok=True)
            _write_json_atomic(deletes_dir / f"{receipt.receipt_id}.json", receipt.to_dict())
    return receipt_path


# @beacon[
#   id=backup.decisions@verify_and_admit_for_guard,
#   slice_labels=opc-backup,opc-delete-guard,
#   kind=ast,
#   comment=Guard-side step-4 admission seam: verifies parent realpath, -shm-immune witness, and live holders outside decisions.lock; reconciles vanished/replaced admitted inodes; performs <1 ms decisions.lock JSON CAS + O(1) lstat re-check refusing state=='executing'; stamps admitted_at in enforce mode (never prematurely consuming) or dry-runs in shadow mode.,
# ]
def verify_and_admit_for_guard(
    matched_paths: list[str],
    meta: dict[str, Any],
    decisions_dir: Path | str | None = None,
    *,
    dry_run: bool = False,
) -> GuardAdmitResult:
    """Verify every matched delete path outside lock, then CAS-stamp admitted_at under <1 ms decisions.lock."""
    if not matched_paths:
        return GuardAdmitResult(ok=False, outcome="not_approved", reason="no matched paths provided")

    store_dir = resolve_decisions_dir(decisions_dir)
    home = meta.get("home") if isinstance(meta, dict) else None
    cat = meta.get("catalog") if isinstance(meta, dict) else None
    if home is None and cat is not None:
        home = getattr(cat, "home", None)

    canonical_paths: list[str] = []
    seen: set[str] = set()
    for raw in matched_paths:
        try:
            canon = canonicalize_path(raw, home=home)
        except GuardError as err:
            return GuardAdmitResult(ok=False, outcome="refused_decision_mismatch", post_state="error", reason=str(err))
        if canon not in seen:
            seen.add(canon)
            canonical_paths.append(canon)

    # Step 1 (OUTSIDE decisions.lock): load active decisions and verify every target.
    active = load_active(store_dir)
    if active.corrupt_files:
        return GuardAdmitResult(
            ok=False,
            outcome="refused_decision_mismatch",
            post_state="error",
            reason=f"corrupt active decision file(s) refused: {', '.join(active.corrupt_files)}",
        )
    protected_roots: list[Path | str] = [store_dir]
    if cat is not None:
        protected_roots.extend(_cat_protected_roots(cat, store_dir))

    selected: list[tuple[DecisionRecord, DecisionTarget]] = []
    for canon in canonical_paths:
        candidates = active.delete_targets.get(canon) or []
        if not candidates:
            return GuardAdmitResult(
                ok=False,
                outcome="not_approved",
                reason=f"no active delete decision covers {canon}",
            )
        # Refuse immediately if any active decision for this target is executing in backup.vault.
        for dec, _tgt in candidates:
            if dec.state == "executing":
                return GuardAdmitResult(
                    ok=False,
                    outcome="executing_in_vault",
                    post_state="held_in_use",
                    reason=f"decision {dec.decision_id} for {canon} is currently executing in backup.vault",
                    decision_ids=(dec.decision_id,),
                )

        # Pick the newest active candidate matching this path.
        dec, tgt = candidates[-1]
        allow_retry = tgt.admitted_at is not None
        vr = verify_target(
            tgt,
            allow_partial_retry=allow_retry,
            home=home,
            protected_roots=protected_roots,
        )
        if not vr.ok:
            # If previously admitted and approved inode is gone or replaced, reconcile old decision and refuse new object.
            inode_gone_or_replaced = (
                vr.post_state == "already_absent"
                or "st_ino" in vr.changed_fields
                or "st_dev" in vr.changed_fields
            )
            if allow_retry and inode_gone_or_replaced:
                reconciled = reconcile_admitted(cat, store_dir) if not dry_run else []
                return GuardAdmitResult(
                    ok=False,
                    outcome="default",
                    post_state=vr.post_state,
                    reason=(
                        f"prior admitted decision {dec.decision_id} for {canon} reconciled because approved inode "
                        "is absent or replaced; new object requires a new decision"
                    ),
                    decision_ids=(dec.decision_id,),
                    reconciled_receipts=tuple(reconciled),
                )
            return GuardAdmitResult(
                ok=False,
                outcome="refused_decision_mismatch",
                post_state=vr.post_state,
                reason=vr.reason,
                decision_ids=(dec.decision_id,),
                holder_evidence=vr.holder_evidence,
            )
        selected.append((dec, tgt))

    # Group selected targets by decision_id.
    by_dec_id: dict[str, list[str]] = {}
    for dec, tgt in selected:
        by_dec_id.setdefault(dec.decision_id, []).append(tgt.canonical_path)

    # Step 2 (INSIDE <1 ms decisions.lock): JSON CAS + O(1) lstat re-check ONLY.
    now = utc_now()
    now_iso = utc_iso(now)
    admitted_records: list[tuple[DecisionRecord, list[DecisionTarget]]] = []

    with _decisions_lock(store_dir):
        loaded: list[tuple[Path, DecisionRecord, list[DecisionTarget]]] = []
        for dec_id, paths_for_dec in by_dec_id.items():
            active_path = store_dir / "active" / f"{dec_id}.json"
            if not active_path.exists():
                return GuardAdmitResult(
                    ok=False,
                    outcome="not_approved",
                    reason=f"decision {dec_id} is no longer active",
                )
            try:
                data = _read_json(active_path)
                rec = DecisionRecord.from_dict(data)
            except (OSError, GuardError, KeyError, TypeError, ValueError) as err:
                return GuardAdmitResult(
                    ok=False,
                    outcome="refused_decision_mismatch",
                    post_state="error",
                    reason=f"corrupt active decision {active_path.name}: {err}",
                    decision_ids=(dec_id,),
                )
            if not _verify_decision_sha256(rec) or rec.action != "delete":
                return GuardAdmitResult(
                    ok=False,
                    outcome="refused_decision_mismatch",
                    post_state="error",
                    reason=f"decision {dec_id} failed integrity check",
                    decision_ids=(dec_id,),
                )
            if rec.state == "executing":
                return GuardAdmitResult(
                    ok=False,
                    outcome="executing_in_vault",
                    post_state="held_in_use",
                    reason=f"decision {dec_id} is currently executing in backup.vault",
                    decision_ids=(dec_id,),
                )
            if rec.state != "active":
                return GuardAdmitResult(
                    ok=False,
                    outcome="not_approved",
                    reason=f"decision {dec_id} state changed to {rec.state!r}",
                    decision_ids=(dec_id,),
                )
            tgt_map = {t.canonical_path: t for t in rec.targets}
            dec_targets: list[DecisionTarget] = []
            for p in paths_for_dec:
                tgt = tgt_map.get(p)
                if tgt is None or tgt.consumed_at is not None or tgt.witness is None:
                    return GuardAdmitResult(
                        ok=False,
                        outcome="not_approved",
                        reason=f"target {p} in decision {dec_id} is already consumed",
                        decision_ids=(dec_id,),
                    )
                # O(1) parent realpath + lstat re-check under lock (zero tree walks or /proc scans).
                if canonicalize_path(p, home=home) != p:
                    return GuardAdmitResult(
                        ok=False,
                        outcome="refused_decision_mismatch",
                        post_state="witness_changed",
                        reason=f"parent symlink swap detected on {p} before admission",
                        decision_ids=(dec_id,),
                    )
                try:
                    st = os.lstat(p)
                    cur_type = _mode_to_entry_type(st.st_mode)
                except (OSError, GuardError) as err:
                    return GuardAdmitResult(
                        ok=False,
                        outcome="refused_decision_mismatch",
                        post_state="witness_changed",
                        reason=f"target {p} changed before admission: {err}",
                        decision_ids=(dec_id,),
                    )
                if (st.st_dev, st.st_ino, cur_type) != (
                    tgt.witness.st_dev,
                    tgt.witness.st_ino,
                    tgt.witness.entry_type,
                ):
                    return GuardAdmitResult(
                        ok=False,
                        outcome="refused_decision_mismatch",
                        post_state="witness_changed",
                        reason=f"target {p} inode changed before admission",
                        decision_ids=(dec_id,),
                    )
                dec_targets.append(tgt)
            loaded.append((active_path, rec, dec_targets))

        # All targets verified under lock: in enforce mode stamp admitted_at (keep state="active"!).
        if not dry_run:
            for active_path, rec, dec_targets in loaded:
                for tgt in dec_targets:
                    tgt.admitted_at = now_iso
                _write_json_atomic(active_path, rec.to_dict())
                admitted_records.append((rec, dec_targets))
        else:
            for _active_path, rec, dec_targets in loaded:
                admitted_records.append((rec, dec_targets))

    # Step 3 (OUTSIDE decisions.lock): write admission receipt in enforce mode only.
    receipt_ids: list[str] = []
    if not dry_run:
        for rec, dec_targets in admitted_records:
            receipt_id = _new_id("dr", now)
            receipt = DeleteReceipt(
                schema_version=1,
                receipt_id=receipt_id,
                decision_id=rec.decision_id,
                decision_sha256=rec.decision_sha256,
                authorized_by=rec.authorized_by,
                executor="delete_guard.shell",
                started_at=now_iso,
                finished_at=now_iso,
                targets=tuple(
                    DeleteReceiptTarget(
                        canonical_path=t.canonical_path,
                        witness=t.witness,
                        removed_files=0,
                        removed_dirs=0,
                        removed_bytes=0,
                        post_state="admitted_to_shell",
                        count_source="witnessed_on_reconcile",
                        error=None,
                        shrink_credit_ids=(),
                    )
                    for t in dec_targets
                ),
            )
            write_delete_receipt(receipt, store_dir)
            receipt_ids.append(receipt_id)

    return GuardAdmitResult(
        ok=True,
        outcome="would_allow_by_decision" if dry_run else "allowed_by_decision",
        decision_ids=tuple(by_dec_id.keys()),
        receipt_ids=tuple(receipt_ids),
        matched_paths=tuple(canonical_paths),
    )


def _inode_is_gone_or_replaced(canonical_path: str, witness: Witness) -> bool:
    try:
        st = os.lstat(canonical_path)
    except FileNotFoundError:
        return True
    return (st.st_dev, st.st_ino) != (witness.st_dev, witness.st_ino)


# @beacon[
#   id=backup.decisions@reconcile_admitted,
#   slice_labels=opc-backup,opc-delete-guard,
#   kind=ast,
#   comment=Reconciles shell-admitted delete targets whose approved inode is absent or replaced: writes witnessed ShrinkCredits under the strict witnessed-removal predicate, writes/mirrors completion receipts (deleted_by_shell), stamps consumed_at, and moves completed decisions active/ -> consumed/ under <1 ms decisions.lock.,
# ]
def reconcile_admitted(
    cat: Catalog | None,
    decisions_dir: Path | str | None = None,
) -> list[DeleteReceipt]:
    """Reconcile shell-admitted targets whose approved inode is gone/replaced (§5.9, §6.5 C14/C16)."""
    store_dir = resolve_decisions_dir(
        decisions_dir if decisions_dir is not None else (getattr(cat, "decisions_dir", None) if cat is not None else None)
    )
    active = load_active(store_dir, refuse_corrupt=True)
    if not active.decisions:
        return []

    # Step 1 (OUTSIDE decisions.lock): find admitted targets whose approved inode is gone/replaced.
    candidates: list[tuple[DecisionRecord, list[DecisionTarget]]] = []
    for dec in active.decisions:
        if dec.action != "delete" or dec.state != "active":
            continue
        ready_targets: list[DecisionTarget] = []
        for target in dec.targets:
            if target.admitted_at is None or target.consumed_at is not None or target.witness is None:
                continue
            if _inode_is_gone_or_replaced(target.canonical_path, target.witness):
                ready_targets.append(target)
        if ready_targets:
            candidates.append((dec, ready_targets))

    if not candidates:
        return []

    mirror_root = getattr(cat, "local_root", None) if cat is not None else None
    receipts: list[DeleteReceipt] = []

    for dec, ready_targets in candidates:
        now = utc_now()
        now_iso = utc_iso(now)
        receipt_id = _new_id("dr", now)
        ready_paths = {t.canonical_path for t in ready_targets}

        # Compute strict shrink credits outside lock using live cat (or creation-time scopes if cat is None).
        prepared_credits: list[ShrinkCredit] = []
        credit_ids_by_path: dict[str, list[str]] = {}
        for target in ready_targets:
            assert target.witness is not None
            if cat is not None:
                scopes = matching_strict_sources(cat, target.canonical_path)
            else:
                scopes = [(s["group"], s["source"]) for s in target.credit_scopes]
            for grp, src in scopes:
                cid = _new_id("sc", now)
                prepared_credits.append(
                    ShrinkCredit(
                        credit_id=cid,
                        decision_id=dec.decision_id,
                        group=grp,
                        source=src,
                        canonical_path=target.canonical_path,
                        removed_files=target.witness.file_count,
                        removed_bytes=target.witness.size_bytes,
                        recorded_at=now_iso,
                        applied_in_snapshot=None,
                    )
                )
                credit_ids_by_path.setdefault(target.canonical_path, []).append(cid)

        # Step 2 (INSIDE <1 ms decisions.lock): re-check state + O(1) lstat, persist credits, stamp consumed_at.
        finalized_targets: list[DecisionTarget] = []
        finalized_credits: list[ShrinkCredit] = []
        with _decisions_lock(store_dir):
            active_path = store_dir / "active" / f"{dec.decision_id}.json"
            if not active_path.exists():
                continue
            data = _read_json(active_path)
            live_rec = DecisionRecord.from_dict(data)
            if live_rec.state != "active":
                continue

            for tgt in live_rec.targets:
                if tgt.canonical_path not in ready_paths:
                    continue
                if tgt.admitted_at is None or tgt.consumed_at is not None or tgt.witness is None:
                    continue
                if not _inode_is_gone_or_replaced(tgt.canonical_path, tgt.witness):
                    continue
                tgt.consumed_at = now_iso
                tgt.consumed_by = "delete_guard.shell"
                tgt.executor = "delete_guard.shell"
                tgt.receipt_id = receipt_id
                finalized_targets.append(tgt)

            if not finalized_targets:
                continue

            finalized_paths = {t.canonical_path for t in finalized_targets}
            finalized_credits = [c for c in prepared_credits if c.canonical_path in finalized_paths]
            _append_shrink_credits_locked(store_dir, finalized_credits, now)

            if all(t.consumed_at is not None for t in live_rec.targets):
                live_rec.state = "consumed"
                _write_json_atomic(store_dir / "consumed" / f"{live_rec.decision_id}.json", live_rec.to_dict())
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(active_path)
            else:
                _write_json_atomic(active_path, live_rec.to_dict())

            _prune_old_records_locked(store_dir, now)

        # Step 3 (OUTSIDE decisions.lock): write local receipt + best-effort mirror to E:.
        receipt = DeleteReceipt(
            schema_version=1,
            receipt_id=receipt_id,
            decision_id=dec.decision_id,
            decision_sha256=dec.decision_sha256,
            authorized_by=dec.authorized_by,
            executor="delete_guard.shell",
            started_at=min(t.admitted_at or now_iso for t in finalized_targets),
            finished_at=now_iso,
            targets=tuple(
                DeleteReceiptTarget(
                    canonical_path=t.canonical_path,
                    witness=t.witness,
                    removed_files=t.witness.file_count if t.witness else 0,
                    removed_dirs=0,
                    removed_bytes=t.witness.size_bytes if t.witness else 0,
                    post_state="deleted_by_shell",
                    count_source="witnessed_on_reconcile",
                    error=None,
                    shrink_credit_ids=tuple(credit_ids_by_path.get(t.canonical_path, ())),
                )
                for t in finalized_targets
            ),
        )
        write_delete_receipt(receipt, store_dir, mirror_root=mirror_root)
        receipts.append(receipt)

    return receipts


def record_shrink_credit(
    credit: ShrinkCredit,
    decisions_dir: Path | str | None = None,
) -> None:
    """Persist one finalized ShrinkCredit into shrink-credits.json under <1 ms decisions.lock."""
    store_dir = resolve_decisions_dir(decisions_dir)
    with _decisions_lock(store_dir):
        _append_shrink_credits_locked(store_dir, [credit], utc_now())


# @beacon[
#   id=backup.decisions@consume_shrink_credits,
#   slice_labels=opc-backup,opc-delete-guard,
#   kind=ast,
#   comment=Computes incremental high-water shrink credits (delta_k = max(0, cum_removed - cumulative_credited)) across finalized unapplied credits and in-flight executing/admitted targets (measured strictly on disk outside decisions.lock so unexecuted deletions yield 0), using a local per-key monotonic high-water so multiple unapplied rows for one key — a partial Pass 1 credit plus a higher cumulative Pass 2 credit — count exactly once even in the commit=False preview pass, advancing cumulative_credited and stamping applied_in_snapshot on finalized credits under <1 ms decisions.lock.,
# ]
def consume_shrink_credits(
    group: str,
    since_iso: str,
    snap_id: str,
    decisions_dir: Path | str | None = None,
    *,
    cat: Catalog | None = None,
    commit: bool = True,
) -> ShrinkCreditDelta:
    """Compute (and when commit=True, advance high-water / stamp) incremental shrink credits (§5.5)."""
    store_dir = resolve_decisions_dir(
        decisions_dir if decisions_dir is not None else (getattr(cat, "decisions_dir", None) if cat is not None else None)
    )
    if not store_dir.is_dir():
        return ShrinkCreditDelta(group=group, snap_id=snap_id, removed_files=0, removed_bytes=0)

    since_dt = _parse_iso(since_iso) if since_iso else None

    # Step 1 (OUTSIDE decisions.lock): inspect active in-flight targets and measure current disk delta.
    active = load_active(store_dir, refuse_corrupt=True)
    # Map key -> (decision_id, canonical_path, source, cum_removed_files, cum_removed_bytes)
    in_flight_measured: dict[str, tuple[str, str, str, int, int]] = {}
    for dec in active.decisions:
        if dec.action != "delete":
            continue
        for target in dec.targets:
            if target.consumed_at is not None or target.witness is None:
                continue
            in_flight = dec.state == "executing" or target.admitted_at is not None
            if not in_flight:
                continue
            if cat is not None:
                scopes = [s for s in matching_strict_sources(cat, target.canonical_path) if s[0] == group]
            else:
                scopes = [
                    (s["group"], s["source"])
                    for s in target.credit_scopes
                    if s.get("group") == group
                ]
            if not scopes:
                continue

            w = target.witness
            if _inode_is_gone_or_replaced(target.canonical_path, w):
                cum_files = w.file_count
                cum_bytes = w.size_bytes
            else:
                try:
                    cur = capture_witness(target.canonical_path)
                    if (cur.st_dev, cur.st_ino) != (w.st_dev, w.st_ino):
                        cum_files = w.file_count
                        cum_bytes = w.size_bytes
                    else:
                        cum_files = max(0, w.file_count - cur.file_count)
                        cum_bytes = max(0, w.size_bytes - cur.size_bytes)
                except FileNotFoundError:
                    cum_files = w.file_count
                    cum_bytes = w.size_bytes
                except (GuardError, OSError) as err:
                    raise GuardError(
                        f"cannot read witness for decision {dec.decision_id} target {target.canonical_path}: {err}"
                    ) from err

            for _grp, src in scopes:
                key = _hw_key(dec.decision_id, target.canonical_path, group, src)
                in_flight_measured[key] = (dec.decision_id, target.canonical_path, src, cum_files, cum_bytes)

    # Step 2 (INSIDE <1 ms decisions.lock): apply monotonic high-water formula and optionally commit.
    now = utc_now()
    now_iso = utc_iso(now)
    total_files = 0
    total_bytes = 0
    by_source: dict[str, dict[str, int]] = {}
    applied_credit_ids: list[str] = []
    in_flight_dec_ids: list[str] = []

    with _decisions_lock(store_dir):
        store = _load_shrink_credits_locked(store_dir)
        hw_map: dict[str, dict[str, Any]] = store["high_water"]
        finalized_keys: set[str] = set()
        # Local monotonic high-water per key, independent of hw_map mutation: with commit=False the store is
        # untouched between loop iterations, so several unapplied rows for one key must still never double-count.
        local_top: dict[str, tuple[int, int]] = {}
        dirty = False

        # 2a. Unapplied finalized credits for this group with recorded_at >= since_iso.
        for row in store["credits"]:
            if not isinstance(row, dict):
                continue
            if row.get("group") != group or row.get("applied_in_snapshot") is not None:
                continue
            rec_dt = _parse_iso(row.get("recorded_at"))
            if since_dt is not None and rec_dt is not None and rec_dt < since_dt:
                continue

            dec_id = str(row["decision_id"])
            canon = str(row["canonical_path"])
            src = str(row["source"])
            cid = str(row["credit_id"])
            cum_files = max(0, int(row["removed_files"]))
            cum_bytes = max(0, int(row["removed_bytes"]))

            key = _hw_key(dec_id, canon, group, src)
            finalized_keys.add(key)
            hw_entry = hw_map.get(key) or {
                "decision_id": dec_id,
                "canonical_path": canon,
                "group": group,
                "source": src,
                "cumulative_credited_files": 0,
                "cumulative_credited_bytes": 0,
                "updated_at": now_iso,
            }
            prev_files = int(hw_entry.get("cumulative_credited_files", 0))
            prev_bytes = int(hw_entry.get("cumulative_credited_bytes", 0))
            if key in local_top:
                prev_files = max(prev_files, local_top[key][0])
                prev_bytes = max(prev_bytes, local_top[key][1])
            delta_files = max(0, cum_files - prev_files)
            delta_bytes = max(0, cum_bytes - prev_bytes)
            local_top[key] = (prev_files + delta_files, prev_bytes + delta_bytes)

            total_files += delta_files
            total_bytes += delta_bytes
            if delta_files > 0 or delta_bytes > 0:
                src_bucket = by_source.setdefault(src, {"files": 0, "bytes": 0})
                src_bucket["files"] += delta_files
                src_bucket["bytes"] += delta_bytes
                applied_credit_ids.append(cid)

            if commit:
                hw_entry["cumulative_credited_files"] = prev_files + delta_files
                hw_entry["cumulative_credited_bytes"] = prev_bytes + delta_bytes
                hw_entry["updated_at"] = now_iso
                hw_map[key] = hw_entry
                row["applied_in_snapshot"] = snap_id
                dirty = True

        # 2b. In-flight active targets (deduplicated against finalized credits and local high-water).
        for key, (dec_id, canon, src, cum_files, cum_bytes) in in_flight_measured.items():
            if key in finalized_keys:
                continue
            hw_entry = hw_map.get(key) or {
                "decision_id": dec_id,
                "canonical_path": canon,
                "group": group,
                "source": src,
                "cumulative_credited_files": 0,
                "cumulative_credited_bytes": 0,
                "updated_at": now_iso,
            }
            prev_files = int(hw_entry.get("cumulative_credited_files", 0))
            prev_bytes = int(hw_entry.get("cumulative_credited_bytes", 0))
            if key in local_top:
                prev_files = max(prev_files, local_top[key][0])
                prev_bytes = max(prev_bytes, local_top[key][1])
            delta_files = max(0, cum_files - prev_files)
            delta_bytes = max(0, cum_bytes - prev_bytes)
            if delta_files == 0 and delta_bytes == 0:
                continue
            local_top[key] = (prev_files + delta_files, prev_bytes + delta_bytes)

            total_files += delta_files
            total_bytes += delta_bytes
            src_bucket = by_source.setdefault(src, {"files": 0, "bytes": 0})
            src_bucket["files"] += delta_files
            src_bucket["bytes"] += delta_bytes
            if dec_id not in in_flight_dec_ids:
                in_flight_dec_ids.append(dec_id)

            if commit:
                hw_entry["cumulative_credited_files"] = prev_files + delta_files
                hw_entry["cumulative_credited_bytes"] = prev_bytes + delta_bytes
                hw_entry["updated_at"] = now_iso
                hw_map[key] = hw_entry
                dirty = True

        if commit and dirty:
            _prune_shrink_credits_locked(store, store_dir, now)
            _write_json_atomic(store_dir / "shrink-credits.json", store)

    return ShrinkCreditDelta(
        group=group,
        snap_id=snap_id,
        removed_files=total_files,
        removed_bytes=total_bytes,
        by_source=by_source,
        credit_ids=tuple(applied_credit_ids),
        in_flight_decision_ids=tuple(in_flight_dec_ids),
    )


def list_delete_receipts(
    decisions_dir: Path | str | None = None,
    limit: int = 20,
) -> list[DeleteReceipt]:
    """List recent delete receipts newest-first (absent directory -> []; unreadable/corrupt raises)."""
    if limit <= 0:
        return []
    store_dir = resolve_decisions_dir(decisions_dir)
    receipts_dir = store_dir / "receipts"
    try:
        entries = list(os.scandir(receipts_dir))
    except FileNotFoundError:
        return []
    receipts: list[DeleteReceipt] = []
    for entry in entries:
        if not entry.name.endswith(".json") or entry.name.startswith("."):
            continue
        data = _read_json(Path(entry.path))
        receipts.append(DeleteReceipt.from_dict(data))
    receipts.sort(key=lambda r: (r.finished_at, r.started_at, r.receipt_id), reverse=True)
    return receipts[:limit]
