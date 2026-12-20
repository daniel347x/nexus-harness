"""Sole writer and reader of host.sqlite3 restart_operations and restart_drained_streams (Unit 3 U3-P15).

Owns every SQL statement on ``host.sqlite3``'s two kept restart tables through ``claude_headless.store.Store``
(plain inline ``PRAGMA synchronous=FULL``, zero second DDL, zero system-catalog probes) and owns the
``<state_root>/restart.lock`` non-blocking mutual-exclusion flock. Reads no session, message, or program fact
and sends nothing.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
import fcntl
import logging
import os
from pathlib import Path
import re
import shlex
import sqlite3
import sys
import time
from typing import Any

from .store import Store, private_dir

logger = logging.getLogger(__name__)

VALID_KINDS: tuple[str, ...] = ("start", "warm", "account", "compact")
VALID_PHASES: tuple[str, ...] = (
    "planned",
    "stopping_old",
    "old_stopped",
    "compacting",
    "starting_new",
    "completed",
    "aborted",
    "failed_uncertain",
)
TERMINAL_PHASES: frozenset[str] = frozenset({"completed", "aborted", "failed_uncertain"})

_PRIVATE_KEYS: frozenset[str] = frozenset(
    {
        "config_dir",
        "state_root",
        "socket_path",
        "control_path",
        "run_dir",
        "recipe",
        "stdout",
        "stderr",
        "system_prompt",
        "original",
        "submitted",
        "input",
        "input_raw",
        "block_raw",
        "raw",
        "tool_input",
        "tool_result",
        "command",
        "argv",
        "env",
    }
)


class RestartLockHeld(RuntimeError):
    """Raised when ``<state_root>/restart.lock`` is already held by another lifecycle driver."""

    code = "restart_in_progress"


def _stable_entry(relative_path: str, *, origin: str | os.PathLike[str]) -> Path:
    try:
        import published_source
    except ModuleNotFoundError:
        scripts_dir = str(Path(__file__).resolve().parents[1])
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import published_source
    return published_source.stable_entry(relative_path, origin=origin)


def _validate_witness(witness: Mapping[str, Any], *, label: str = "witness") -> tuple[int, int, str]:
    if not isinstance(witness, Mapping):
        raise ValueError(f"{label} must be a mapping")
    pid = witness.get("pid")
    pid_start = witness.get("pid_start")
    boot_id = witness.get("boot_id")
    if (
        isinstance(pid, bool)
        or not isinstance(pid, int)
        or pid <= 0
        or isinstance(pid_start, bool)
        or not isinstance(pid_start, int)
        or not isinstance(boot_id, str)
        or not boot_id.strip()
    ):
        raise ValueError(f"{label} must carry whole (pid, pid_start, boot_id)")
    return (pid, pid_start, boot_id.strip())


@contextmanager
def restart_lock(root: str | os.PathLike[str]) -> Iterator[int]:
    """Acquire exclusive non-blocking ``flock`` on ``<root>/restart.lock``; refuse ``restart_in_progress``."""
    state_root = private_dir(root)
    lock_path = state_root / "restart.lock"
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RestartLockHeld("restart_in_progress: restart.lock is held by another operation") from None
        yield fd
    finally:
        os.close(fd)


def ensure_schema(root: str | os.PathLike[str]) -> Path:
    """Initialize ``host.sqlite3`` schema through ``Store`` (plain inline ``PRAGMA synchronous=FULL``)."""
    with Store(root) as store:
        store.ensure_schema()
        return store.path


# @beacon[
#   id=opc@RestartRecord,
#   slice_labels=opc-host-core,opc-host-store,
#   kind=ast,
#   comment=Sole writer and reader of host.sqlite3 restart_operations and restart_drained_streams through plain inline PRAGMA synchronous=FULL Store transactions, and owner of restart.lock.,
# ]
class RestartRecord:
    """Sole SQL owner of ``restart_operations`` and ``restart_drained_streams`` on ``host.sqlite3``."""

    def __init__(self, store: Store) -> None:
        self.store = store

    @classmethod
    @contextmanager
    def open(cls, root: str | os.PathLike[str]) -> Iterator[RestartRecord]:
        with Store(root) as store:
            yield cls(store)

    def create(
        self,
        *,
        operation_id: str,
        kind: str,
        target_commit: str,
        warm_after_compact: int = 0,
        account_target: str | None = None,
        old_host_witness: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        return create_operation(
            self.store,
            operation_id=operation_id,
            kind=kind,
            target_commit=target_commit,
            warm_after_compact=warm_after_compact,
            account_target=account_target,
            old_host_witness=old_host_witness,
            now=now,
        )

    def set_phase(
        self,
        operation_id: str,
        phase: str,
        *,
        error: str | None = None,
        old_host_witness: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        return set_phase(
            self.store,
            operation_id,
            phase,
            error=error,
            old_host_witness=old_host_witness,
            now=now,
        )

    def record_error(
        self,
        operation_id: str,
        error: str,
        *,
        phase: str = "failed_uncertain",
        now: float | None = None,
    ) -> dict[str, Any]:
        return record_error(self.store, operation_id, error, phase=phase, now=now)

    def record_selection_answer(
        self,
        operation_id: str,
        selection_answer: str,
        *,
        error: str | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        return record_selection_answer(self.store, operation_id, selection_answer, error=error, now=now)

    def record_successor_witness(
        self,
        operation_id: str,
        witness: Mapping[str, Any],
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        return record_successor_witness(self.store, operation_id, witness, now=now)

    def stop_successor_reset(
        self,
        operation_id: str,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        return stop_successor_reset(self.store, operation_id, now=now)

    def mark_drained(
        self,
        operation_id: str | None,
        *,
        old_host_witness: Mapping[str, Any] | None,
        streams: Sequence[tuple[str, int]] = (),
        now: float | None = None,
    ) -> bool:
        return mark_drained(
            self.store,
            operation_id,
            old_host_witness=old_host_witness,
            streams=streams,
            now=now,
        )

    def get(self, operation_id: str) -> dict[str, Any] | None:
        return get_operation(self.store, operation_id)

    def list(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        return list_operations(self.store, limit=limit)

    def drained_streams(self, operation_id: str) -> list[tuple[str, int]]:
        return get_drained_streams(self.store, operation_id)


def create_operation(
    host_store: Store,
    *,
    operation_id: str,
    kind: str,
    target_commit: str,
    warm_after_compact: int = 0,
    account_target: str | None = None,
    old_host_witness: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Insert a new ``planned`` row into ``restart_operations`` in one immediate transaction."""
    if not isinstance(operation_id, str) or not operation_id.strip():
        raise ValueError("operation_id must be a non-empty string")
    if kind not in VALID_KINDS:
        raise ValueError(f"unsupported restart kind: {kind!r}")
    if not isinstance(target_commit, str) or not target_commit.strip():
        raise ValueError("target_commit must be a non-empty string")
    warm_flag = 1 if int(warm_after_compact) else 0
    old_pid: int | None = None
    old_start: int | None = None
    old_boot: str | None = None
    if old_host_witness is not None:
        old_pid, old_start, old_boot = _validate_witness(old_host_witness, label="old_host_witness")

    ts = time.time() if now is None else float(now)
    with host_store.transaction() as db:
        db.execute(
            """INSERT INTO restart_operations (
                   operation_id, kind, target_commit, warm_after_compact,
                   account_target, selection_answer,
                   old_host_pid, old_host_pid_start, old_host_boot_id, old_host_drained,
                   new_host_pid, new_host_pid_start, new_host_boot_id,
                   phase, error, created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, 0, NULL, NULL, NULL, 'planned', NULL, ?, ?)""",
            (
                operation_id.strip(),
                kind,
                target_commit.strip(),
                warm_flag,
                account_target,
                old_pid,
                old_start,
                old_boot,
                ts,
                ts,
            ),
        )
        row = db.execute(
            "SELECT * FROM restart_operations WHERE operation_id = ?",
            (operation_id.strip(),),
        ).fetchone()
    assert row is not None
    return dict(row)


def set_phase(
    host_store: Store,
    operation_id: str,
    phase: str,
    *,
    error: str | None = None,
    old_host_witness: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Advance ``phase`` and ``updated_at`` (and optionally ``error`` / ``old_host_*``) on one row."""
    if phase not in VALID_PHASES:
        raise ValueError(f"unsupported restart phase: {phase!r}")
    ts = time.time() if now is None else float(now)
    sets = ["phase = ?", "updated_at = ?"]
    params: list[Any] = [phase, ts]
    if error is not None:
        sets.append("error = ?")
        params.append(str(error))
    if old_host_witness is not None:
        old_pid, old_start, old_boot = _validate_witness(old_host_witness, label="old_host_witness")
        sets.extend(("old_host_pid = ?", "old_host_pid_start = ?", "old_host_boot_id = ?"))
        params.extend((old_pid, old_start, old_boot))
    params.append(operation_id)

    with host_store.transaction() as db:
        cur = db.execute(
            f"UPDATE restart_operations SET {', '.join(sets)} WHERE operation_id = ?",
            params,
        )
        if cur.rowcount != 1:
            raise ValueError(f"unknown restart operation: {operation_id}")
        row = db.execute(
            "SELECT * FROM restart_operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
    assert row is not None
    return dict(row)


def record_error(
    host_store: Store,
    operation_id: str,
    error: str,
    *,
    phase: str = "failed_uncertain",
    now: float | None = None,
) -> dict[str, Any]:
    """Record ``error`` and advance to ``phase`` (default ``failed_uncertain``) on one row."""
    return set_phase(host_store, operation_id, phase, error=str(error), now=now)


def record_selection_answer(
    host_store: Store,
    operation_id: str,
    selection_answer: str,
    *,
    error: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Record ``selection_answer`` (and optional ``error``) and ``updated_at`` in one immediate transaction."""
    if not isinstance(selection_answer, str) or not selection_answer.strip():
        raise ValueError("selection_answer must be a non-empty string")
    ts = time.time() if now is None else float(now)
    sets = ["selection_answer = ?", "updated_at = ?"]
    params: list[Any] = [selection_answer.strip(), ts]
    if error is not None:
        sets.append("error = ?")
        params.append(str(error))
    params.append(operation_id)

    with host_store.transaction() as db:
        cur = db.execute(
            f"UPDATE restart_operations SET {', '.join(sets)} WHERE operation_id = ?",
            params,
        )
        if cur.rowcount != 1:
            raise ValueError(f"unknown restart operation: {operation_id}")
        row = db.execute(
            "SELECT * FROM restart_operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
    assert row is not None
    return dict(row)


def get_operation(host_store: Store, operation_id: str) -> dict[str, Any] | None:
    """Return one ``restart_operations`` row by ``operation_id``, or ``None``."""
    row = host_store.db.execute(
        "SELECT * FROM restart_operations WHERE operation_id = ?",
        (operation_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def get_drained_streams(host_store: Store, operation_id: str) -> list[tuple[str, int]]:
    """Return ``(session_id, generation)`` rows recorded in ``restart_drained_streams`` for ``operation_id``."""
    rows = host_store.db.execute(
        """SELECT session_id, generation
           FROM restart_drained_streams
           WHERE operation_id = ?
           ORDER BY session_id ASC, generation ASC""",
        (operation_id,),
    ).fetchall()
    return [(str(r["session_id"]), int(r["generation"])) for r in rows]


def list_operations(host_store: Store, *, limit: int | None = None) -> list[dict[str, Any]]:
    """Return ``restart_operations`` rows newest first, optionally capped to ``limit``."""
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("limit must be a non-negative integer")
        rows = host_store.db.execute(
            """SELECT * FROM restart_operations
               ORDER BY updated_at DESC, created_at DESC, operation_id DESC
               LIMIT ?""",
            (limit,),
        ).fetchall()
    else:
        rows = host_store.db.execute(
            """SELECT * FROM restart_operations
               ORDER BY updated_at DESC, created_at DESC, operation_id DESC"""
        ).fetchall()
    return [dict(r) for r in rows]


def read_operations(
    root: str | os.PathLike[str],
    operation_id: str | None = None,
    *,
    limit: int | None = None,
) -> dict[str, Any] | list[dict[str, Any]] | None:
    """Read-only lookup of ``restart_operations`` without creating or mutating ``host.sqlite3``."""
    path = Path(root) / "host.sqlite3"
    if not path.exists():
        return None if operation_id is not None else []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if operation_id is not None:
            row = db.execute(
                "SELECT * FROM restart_operations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            return dict(row) if row is not None else None
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
                raise ValueError("limit must be a non-negative integer")
            rows = db.execute(
                """SELECT * FROM restart_operations
                   ORDER BY updated_at DESC, created_at DESC, operation_id DESC
                   LIMIT ?""",
                (limit,),
            ).fetchall()
        else:
            rows = db.execute(
                """SELECT * FROM restart_operations
                   ORDER BY updated_at DESC, created_at DESC, operation_id DESC"""
            ).fetchall()
        return [dict(r) for r in rows]


def _read_drained_streams_ro(root: str | os.PathLike[str], operation_id: str) -> list[tuple[str, int]]:
    path = Path(root) / "host.sqlite3"
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            """SELECT session_id, generation
               FROM restart_drained_streams
               WHERE operation_id = ?
               ORDER BY session_id ASC, generation ASC""",
            (operation_id,),
        ).fetchall()
        return [(str(r["session_id"]), int(r["generation"])) for r in rows]


# @beacon[
#   id=opc@mark_drained,
#   slice_labels=opc-host-core,opc-host-store,
#   kind=ast,
#   comment=Write warm-host drain evidence to the stopping restart_operations row matched by operation id and whole old-host witness, without taking restart.lock. In one inline host.sqlite3 transaction, set old_host_drained and record the supplied known input streams in restart_drained_streams; mismatch or SQLite error leaves drain unproved. This is not a session drained_generation receipt.,
# ]
def mark_drained(
    host_store: Store,
    operation_id: str | None,
    *,
    old_host_witness: Mapping[str, Any] | None,
    streams: Sequence[tuple[str, int]] = (),
    now: float | None = None,
) -> bool:
    """Mark ``old_host_drained = 1`` on this exiting host's own operation row and insert known streams.

    Takes NO ``restart.lock``. Any SQLite or OS error is logged visibly and leaves ``old_host_drained = 0``.
    """
    if not isinstance(operation_id, str) or not operation_id.strip():
        return False
    if not isinstance(old_host_witness, Mapping):
        return False
    pid = old_host_witness.get("pid")
    pid_start = old_host_witness.get("pid_start")
    boot_id = old_host_witness.get("boot_id")
    if (
        not isinstance(pid, int)
        or isinstance(pid, bool)
        or not isinstance(pid_start, int)
        or not isinstance(boot_id, str)
    ):
        return False

    ts = time.time() if now is None else float(now)
    try:
        with host_store.transaction() as db:
            cur = db.execute(
                """UPDATE restart_operations
                   SET old_host_drained = 1, updated_at = ?
                   WHERE operation_id = ?
                     AND old_host_pid = ?
                     AND old_host_pid_start = ?
                     AND old_host_boot_id = ?""",
                (ts, operation_id, pid, pid_start, boot_id),
            )
            if cur.rowcount != 1:
                logger.error(
                    "mark_drained matched %d rows for operation %s with old host pid %s; old_host_drained remains 0",
                    cur.rowcount,
                    operation_id,
                    pid,
                )
                return False
            for sid, gen in streams:
                db.execute(
                    """INSERT OR IGNORE INTO restart_drained_streams (operation_id, session_id, generation)
                       VALUES (?, ?, ?)""",
                    (operation_id, str(sid), int(gen)),
                )
        return True
    except (sqlite3.Error, OSError) as exc:
        logger.error(
            "mark_drained failed for operation %s (%s: %s); old_host_drained remains 0",
            operation_id,
            type(exc).__name__,
            exc,
        )
        return False


# @beacon[
#   id=opc@stopping_operation_for,
#   slice_labels=opc-host-core,opc-claude-restart,
#   kind=ast,
#   comment=Find the restart operation that is stopping this host: the one restart_operations row in phase stopping_old whose whole old_host witness is this host's. An exiting host learns only SIGTERM, never the driver's operation id, and its own start operation names the host before it as old_host; returns None on no row, several rows or a SQLite error.,
# ]
def stopping_operation_for(
    host_store: Store,
    old_host_witness: Mapping[str, Any] | None,
) -> str | None:
    """Return the ``operation_id`` of the one ``stopping_old`` row naming this host as its old host, else ``None``."""
    if not isinstance(old_host_witness, Mapping):
        return None
    pid = old_host_witness.get("pid")
    pid_start = old_host_witness.get("pid_start")
    boot_id = old_host_witness.get("boot_id")
    if (
        not isinstance(pid, int)
        or isinstance(pid, bool)
        or not isinstance(pid_start, int)
        or not isinstance(boot_id, str)
    ):
        return None
    try:
        rows = host_store.db.execute(
            """SELECT operation_id FROM restart_operations
               WHERE phase = 'stopping_old'
                 AND old_host_pid = ?
                 AND old_host_pid_start = ?
                 AND old_host_boot_id = ?""",
            (pid, pid_start, boot_id),
        ).fetchall()
    except (sqlite3.Error, OSError) as exc:
        logger.error("stopping_operation_for failed (%s: %s)", type(exc).__name__, exc)
        return None
    if len(rows) != 1:
        if rows:
            logger.error("stopping_operation_for: %d stopping_old rows name host pid %s; none chosen", len(rows), pid)
        return None
    return str(rows[0][0])


def record_successor_witness(
    host_store: Store,
    operation_id: str,
    witness: Mapping[str, Any],
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Record a successor host's whole witness on ``restart_operations``.

    A first successor witness (``new_host_pid IS NULL``) preserves ``old_host_drained``.
    A second successor witness (``new_host_pid IS NOT NULL``) returns ``old_host_drained`` to ``0``
    in the same transaction (U3-P11).
    """
    ts = time.time() if now is None else float(now)
    with host_store.transaction() as db:
        row = db.execute(
            "SELECT new_host_pid, old_host_drained FROM restart_operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"unknown restart operation: {operation_id}")
        is_second = row["new_host_pid"] is not None
        new_drained = 0 if is_second else int(row["old_host_drained"])
        db.execute(
            """UPDATE restart_operations
               SET new_host_pid = ?, new_host_pid_start = ?, new_host_boot_id = ?,
                   old_host_drained = ?, phase = 'starting_new', updated_at = ?
               WHERE operation_id = ?""",
            (
                int(witness["pid"]),
                int(witness["pid_start"]),
                str(witness["boot_id"]),
                new_drained,
                ts,
                operation_id,
            ),
        )
    return {"operation_id": operation_id, "second_successor": is_second, "old_host_drained": new_drained}


def stop_successor_reset(
    host_store: Store,
    operation_id: str,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Return ``restart_operations`` to ``old_stopped`` with ``old_host_drained = 0`` (U3-P11)."""
    ts = time.time() if now is None else float(now)
    with host_store.transaction() as db:
        cur = db.execute(
            """UPDATE restart_operations
               SET phase = 'old_stopped', old_host_drained = 0,
                   new_host_pid = NULL, new_host_pid_start = NULL, new_host_boot_id = NULL,
                   updated_at = ?
               WHERE operation_id = ?""",
            (ts, operation_id),
        )
        if cur.rowcount != 1:
            raise ValueError(f"unknown restart operation: {operation_id}")
    return {"operation_id": operation_id, "phase": "old_stopped", "old_host_drained": 0}


def adopted_drained_streams(
    host_store: Any,
    operation_id: str | None,
    *,
    host_witness: Mapping[str, Any] | None = None,
) -> tuple[bool, frozenset[tuple[str, int]]]:
    """Return ``(drain_valid, frozenset((session_id, generation)))`` from host.sqlite3 restart tables.

    Input streams are writable ONLY when:
    1. ``operation_id`` names an existing ``restart_operations`` row;
    2. ``kind in ('warm', 'account')`` or ``(kind == 'compact' and warm_after_compact == 1)``;
    3. ``old_host_drained == 1``;
    4. if ``host_witness`` is given and ``new_host_*`` is populated on the row, this host's exact
       whole witness matches ``(new_host_pid, new_host_pid_start, new_host_boot_id)``; and
    5. ``(session_id, generation)`` is explicitly listed in ``restart_drained_streams`` for that operation.
    """
    if not isinstance(operation_id, str) or not operation_id.strip():
        return (False, frozenset())
    db = getattr(host_store, "db", None)
    if db is None:
        return (False, frozenset())
    try:
        row = db.execute(
            """SELECT kind, warm_after_compact, old_host_drained,
                      new_host_pid, new_host_pid_start, new_host_boot_id
               FROM restart_operations
               WHERE operation_id = ?""",
            (operation_id,),
        ).fetchone()
    except sqlite3.Error:
        return (False, frozenset())
    if row is None:
        return (False, frozenset())
    kind = row["kind"]
    warm_ok = kind in ("warm", "account") or (kind == "compact" and row["warm_after_compact"] == 1)
    if not warm_ok or row["old_host_drained"] != 1:
        return (False, frozenset())
    if host_witness is not None and row["new_host_pid"] is not None:
        if (
            row["new_host_pid"] != host_witness.get("pid")
            or row["new_host_pid_start"] != host_witness.get("pid_start")
            or row["new_host_boot_id"] != host_witness.get("boot_id")
        ):
            return (False, frozenset())
    try:
        stream_rows = db.execute(
            "SELECT session_id, generation FROM restart_drained_streams WHERE operation_id = ?",
            (operation_id,),
        ).fetchall()
    except sqlite3.Error:
        return (False, frozenset())
    streams = frozenset((str(r["session_id"]), int(r["generation"])) for r in stream_rows)
    return (True, streams)


def public_value(value: Any) -> Any:
    """Secret-free presentation, without private local paths or native/tool bodies."""
    if isinstance(value, dict):
        return {k: public_value(v) for k, v in value.items() if k not in _PRIVATE_KEYS}
    if isinstance(value, list):
        return [public_value(v) for v in value]
    if isinstance(value, str):
        return re.sub(r'(?<!\w)/(?:[^\s;,\'"<>])+', "[private path]", value)
    return value


def commands(
    operation_id: str,
    namespace: Mapping[str, Any] | None = None,
    *,
    public: bool = False,
) -> dict[str, str]:
    """Operator status command for ``operation_id`` (no recovery command exists)."""
    if public:
        prefix = "bash scripts/claude_restart.sh"
    else:
        prefix = "bash " + shlex.quote(str(_stable_entry("scripts/claude_restart.sh", origin=__file__)))
        ns = namespace or {}
        if "namespace" in ns and isinstance(ns["namespace"], Mapping):
            ns = ns["namespace"]
        for key in ("socket_path", "state_root"):
            if ns.get(key):
                prefix += " --" + key.replace("_", "-") + " " + shlex.quote(str(ns[key]))
    return {"status": prefix + " --status " + shlex.quote(operation_id)}


def _witness_dict(row: Mapping[str, Any], prefix: str) -> dict[str, Any] | None:
    pid = row.get(f"{prefix}_pid")
    pid_start = row.get(f"{prefix}_pid_start")
    boot_id = row.get(f"{prefix}_boot_id")
    if pid is None and pid_start is None and boot_id is None:
        return None
    return {"pid": pid, "pid_start": pid_start, "boot_id": boot_id}


def envelope(
    row: Mapping[str, Any] | None,
    *,
    drained_streams: Sequence[tuple[str, int]] = (),
    ready_record: Mapping[str, Any] | None = None,
    compaction: Mapping[str, Any] | None = None,
    namespace: Mapping[str, Any] | None = None,
    public: bool = False,
) -> dict[str, Any]:
    """Build a canonical secret-safe ``claude-restart/1`` envelope directly from one ``restart_operations`` row."""
    if row is None:
        raise ValueError("unknown restart operation")
    op_id = str(row["operation_id"])
    result: dict[str, Any] = {
        "schema": "claude-restart/1",
        "operation_id": op_id,
        "kind": row["kind"],
        "target_commit": row["target_commit"],
        "warm_after_compact": bool(row.get("warm_after_compact")),
        "account_target": row.get("account_target"),
        "selection_answer": row.get("selection_answer"),
        "old_host": _witness_dict(row, "old_host"),
        "old_host_drained": bool(row.get("old_host_drained")),
        "drained_streams": [
            {"session_id": sid, "generation": gen} for sid, gen in drained_streams
        ],
        "new_host": _witness_dict(row, "new_host"),
        "phase": row["phase"],
        "error": row.get("error"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "commands": commands(op_id, namespace, public=public),
    }
    if ready_record is not None:
        result["ready"] = dict(ready_record)
    if compaction is not None:
        result["compaction"] = dict(compaction)
    return public_value(result) if public else result


def read_receipt(
    root: str | os.PathLike[str],
    operation_id: str,
    *,
    namespace: Mapping[str, Any] | None = None,
    public: bool = False,
) -> dict[str, Any] | None:
    """Read one operation row and its drained streams read-only, formatted as a ``claude-restart/1`` envelope."""
    row = read_operations(root, operation_id)
    if row is None or not isinstance(row, dict):
        return None
    streams = _read_drained_streams_ro(root, operation_id)
    return envelope(row, drained_streams=streams, namespace=namespace, public=public)


def warm_outcome_text(result: Mapping[str, Any]) -> str:
    """Concise operator summary built strictly from the recorded operation envelope."""
    op_id = str(result.get("operation_id") or "?")
    kind = str(result.get("kind") or "warm")
    phase = str(result.get("phase") or "unknown")
    commit = str(result.get("target_commit") or "")
    commit_note = f" · commit {commit[:8]}" if commit else ""
    lines: list[str] = []
    if phase == "completed":
        new_host = result.get("new_host") if isinstance(result.get("new_host"), Mapping) else None
        pid_note = f" · pid {new_host['pid']}" if new_host and new_host.get("pid") else ""
        if kind == "compact" and not result.get("warm_after_compact"):
            lines.append(f"Compact store completed{commit_note}.")
        elif kind == "start":
            lines.append(f"Claude host started and ready{commit_note}{pid_note}.")
        elif kind == "account":
            acct = result.get("account_target") or "?"
            ans = result.get("selection_answer")
            ans_note = f" ({ans})" if ans else ""
            drained_note = " · old host drained" if result.get("old_host_drained") else " · old host drain unrecorded"
            lines.append(
                f"Account-switch restart completed: account {acct}{ans_note} · host ready{commit_note}{pid_note}{drained_note}."
            )
        else:
            drained_note = " · old host drained" if result.get("old_host_drained") else " · old host drain unrecorded"
            lines.append(f"Warm restart completed: host ready{commit_note}{pid_note}{drained_note}.")
    else:
        err = result.get("error")
        err_note = f": {err}" if err else ""
        lines.append(f"Restart {kind} ended in phase {phase}{err_note}. Rerun the command to start a new operation.")
    status_cmd = ((result.get("commands") or {}).get("status") if isinstance(result.get("commands"), Mapping) else None)
    lines.append(f"Operation {op_id}")
    if status_cmd:
        lines.append(str(status_cmd))
    return "\n".join(lines)
