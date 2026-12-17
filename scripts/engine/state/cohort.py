"""One-time C7 stage 7c cohort translation and carry (Unit 2 checkpoint 2h, U2-P9).

Pure deterministic cohort carry over locked pre-C7 source tables (``meta_program_truth``, ``msg_messages``,
``msg_attempts``, and read-only ``host.sqlite3`` ``receipts`` / ``agy_sends``) into Destination 2's core
tables (``programs``, ``sessions``, ``messages``, ``cutover``). Zero Workflowy, zero I-3, zero YAML,
zero inference, zero prefix stripping, and zero silent defaults. Deleted at C7 step 11.
"""
from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
import sqlite3
from typing import Any


class CutoverRefused(RuntimeError):
    """Typed refusal for C7 cutover preconditions and fail-closed cohort validation."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# Fixed message kind map (Core LOCK 08-s8:134 + Desk D-675 point 3 DR-20261215-081).
# Every historical msg_messages kind maps deterministically; any unknown kind refuses 7c with zero writes.
KIND_MAP: dict[str, str] = {
    "steer": "steer",
    "ask": "ask",
    "answer": "answer",
    "notice": "notice",
    "wake": "ring",
    "ruling": "answer",
    "note": "notice",
    "relay": "notice",
    "batch": "notice",
    "reminder": "notice",
    "offer": "notice",
}

RETIRED_OLD_KINDS: frozenset[str] = frozenset({
    "ruling",
    "note",
    "relay",
    "batch",
    "reminder",
    "offer",
})

# Fixed returned_why map for historical returned/withdrawn rows (U2-P9:59, edits-32K09H.md:102).
# Unrecorded or unmapped reasons enter state='not known' with returned_why=None.
RETURNED_WHY_MAP: dict[str, str] = {
    "superseded": "superseded",
    "dropped": "dropped",
    "retired": "retired",
}

_MESSAGE_INSERT_COLUMNS: tuple[str, ...] = (
    "id",
    "key",
    "kind",
    "sender",
    '"to"',
    "body",
    "record",
    "reply_to",
    "supersedes",
    "carry_of",
    "wake",
    "delivery",
    "created_at",
    "state",
    "passed_to",
    "native_id",
    "generation",
    "claim_pid",
    "claim_start",
    "claim_boot",
    "claims",
    "rang_on",
    "marked_at",
    "passed_at",
    "passed_seq",
    "replied_at",
    "reply_error",
    "refused_at",
    "refused_why",
    "returned_why",
    "body_dropped_at",
)

_MESSAGE_KEYS: tuple[str, ...] = tuple(col.strip('"') for col in _MESSAGE_INSERT_COLUMNS)
_MESSAGE_INSERT_SQL: str = (
    f"INSERT INTO messages ({', '.join(_MESSAGE_INSERT_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in _MESSAGE_INSERT_COLUMNS)})"
)


def load_completed_receipts(
    host_db_path: Path | str,
) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """Read exact completed (execution_id, message_id) keys from read-only ``host.sqlite3``.

    Returns ``(claude_completed, neon_completed)`` with zero prefix stripping:
    - Claude ``receipts``: JSON object ``body`` with ``status == 'completed'`` and non-empty
      string ``execution_id`` paired with non-empty ``mid``.
    - Neon ``agy_sends``: ``status == 'completed'`` and JSON object ``body_json`` with non-empty
      string ``execution_id`` paired with non-empty ``message_uuid``.

    Missing, non-file, unreadable, or schema-incomplete ``host.sqlite3`` refuses with
    ``CutoverRefused("unreadable_source", ...)``. Non-JSON receipt rows never match.
    """
    host_path = Path(host_db_path).expanduser()
    if not host_path.is_file():
        raise CutoverRefused("unreadable_source", f"unreadable_source: host store not found at {host_path}")

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(
            f"{host_path.resolve().as_uri()}?mode=ro",
            uri=True,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        missing = [name for name in ("receipts", "agy_sends") if name not in tables]
        if missing:
            raise CutoverRefused(
                "unreadable_source",
                f"unreadable_source: host store {host_path} missing required table(s): {', '.join(missing)}",
            )

        claude_completed: set[tuple[str, str]] = set()
        for row in conn.execute("SELECT mid, body FROM receipts").fetchall():
            mid = row["mid"]
            raw_body = row["body"]
            if not isinstance(mid, str) or not mid or not isinstance(raw_body, str):
                continue
            try:
                parsed = json.loads(raw_body)
            except (json.JSONDecodeError, TypeError, ValueError):
                continue
            if not isinstance(parsed, dict) or parsed.get("status") != "completed":
                continue
            exec_id = parsed.get("execution_id")
            if isinstance(exec_id, str) and exec_id:
                claude_completed.add((exec_id, mid))

        neon_completed: set[tuple[str, str]] = set()
        for row in conn.execute("SELECT message_uuid, status, body_json FROM agy_sends").fetchall():
            if row["status"] != "completed":
                continue
            message_uuid = row["message_uuid"]
            raw_body = row["body_json"]
            if not isinstance(message_uuid, str) or not message_uuid or not isinstance(raw_body, str):
                continue
            try:
                parsed = json.loads(raw_body)
            except (json.JSONDecodeError, TypeError, ValueError):
                continue
            if not isinstance(parsed, dict):
                continue
            exec_id = parsed.get("execution_id")
            if isinstance(exec_id, str) and exec_id:
                neon_completed.add((exec_id, message_uuid))

        return claude_completed, neon_completed
    except CutoverRefused:
        raise
    except (OSError, sqlite3.Error) as error:
        raise CutoverRefused(
            "unreadable_source",
            f"unreadable_source: cannot read host store {host_path}: {error}",
        ) from None
    finally:
        if conn is not None:
            conn.close()


def map_message_row(
    row: Mapping[str, Any] | sqlite3.Row,
    *,
    attempt_count: int,
    completed_receipts: set[tuple[str, str]],
) -> dict[str, Any]:
    """Deterministically translate one pre-C7 ``msg_messages`` row into all 31 core ``messages`` columns."""
    old_kind = row["kind"]
    if not isinstance(old_kind, str) or old_kind not in KIND_MAP:
        raise CutoverRefused(
            "unknown_message_kind",
            f"unknown_message_kind: msg_messages id={row['id']!r} carries unrecognized kind={old_kind!r}",
        )

    kind = KIND_MAP[old_kind]
    delivery = "queue" if old_kind == "ask" else "steer"
    not_before = row["not_before"]
    wake = f"at:{not_before}" if not_before is not None else "now"

    old_state = row["state"]
    delivered_to = row["delivered_to"]
    native_message_id = row["native_message_id"]

    passed_to: str | None
    native_id: str | None
    passed_at: float | None = None
    returned_why: str | None = None

    if old_state == "delivered":
        legacy = int(row["legacy"])
        if (
            legacy == 0
            and isinstance(delivered_to, str)
            and bool(delivered_to)
            and isinstance(native_message_id, str)
            and bool(native_message_id)
            and (delivered_to, native_message_id) in completed_receipts
        ):
            state = "passed"
            passed_to = delivered_to
            native_id = native_message_id
            passed_at = row["delivered_at"]
        else:
            state = "not known"
            passed_to = delivered_to
            native_id = native_message_id
    elif old_state == "pending":
        if attempt_count > 0 or delivered_to is not None:
            state = "not known"
            passed_to = delivered_to
            native_id = native_message_id
        elif row["when"] in ("idle", "with_next") or old_kind in RETIRED_OLD_KINDS:
            state = "returned"
            returned_why = "retired"
            passed_to = None
            native_id = None
        elif row["when"] == "now":
            state = "waiting"
            passed_to = None
            native_id = None
        else:
            raise CutoverRefused(
                "unknown_message_when",
                f"unknown_message_when: msg_messages id={row['id']!r} carries unrecognized when={row['when']!r}",
            )
    elif old_state in ("returned", "withdrawn"):
        raw_why = row["why"]
        mapped_why = RETURNED_WHY_MAP.get(raw_why) if isinstance(raw_why, str) else None
        if mapped_why is None:
            waiting_for = row["waiting_for"]
            if isinstance(waiting_for, str):
                mapped_why = RETURNED_WHY_MAP.get(waiting_for)
        if mapped_why is not None:
            state = "returned"
            returned_why = mapped_why
        else:
            state = "not known"
            returned_why = None
        passed_to = delivered_to
        native_id = native_message_id
    elif old_state in ("uncertain", "held", "delivering"):
        state = "not known"
        passed_to = delivered_to
        native_id = native_message_id
    else:
        raise CutoverRefused(
            "unknown_message_state",
            f"unknown_message_state: msg_messages id={row['id']!r} carries unrecognized state={old_state!r}",
        )

    return {
        "id": row["id"],
        "key": row["key"],
        "kind": kind,
        "sender": None,
        "to": row["recipient"],
        "body": row["body"],
        "record": row["about"],
        "reply_to": row["reply_to"],
        "supersedes": row["repeats"],
        "carry_of": None,
        "wake": wake,
        "delivery": delivery,
        "created_at": row["created_at"],
        "state": state,
        "passed_to": passed_to,
        "native_id": native_id,
        "generation": None,
        "claim_pid": None,
        "claim_start": None,
        "claim_boot": None,
        "claims": 0,
        "rang_on": None,
        "marked_at": None,
        "passed_at": passed_at,
        "passed_seq": None,
        "replied_at": None,
        "reply_error": None,
        "refused_at": None,
        "refused_why": None,
        "returned_why": returned_why,
        "body_dropped_at": None,
    }


# @beacon[
#   id=engine.state.cohort@carry_cohort,
#   slice_labels=opc-data-map,opc-stores,
#   kind=ast,
#   comment=One-time C7 stage 7c cohort carry inside Store.cutover_write(): copies meta_program_truth handles into programs(id) with all other 20 columns NULL, carries zero sessions, maps every msg_messages row via Desk D-675 point 3's fixed delivery/kind/state table and read-only host.sqlite3 completed receipts (failing loudly on any unknown kind before writing), and inserts the singleton cutover boot record.,
# ]
def carry_cohort(
    tx: Any,
    *,
    host_db_path: Path | str,
    boot_id: str,
    now: float,
) -> dict[str, Any]:
    """Carry ``programs``, zero ``sessions``, all ``messages``, and the singleton ``cutover`` row."""
    claude_completed, neon_completed = load_completed_receipts(host_db_path)
    completed_receipts = claude_completed | neon_completed

    program_ids = [
        row["handle"]
        for row in tx.execute("SELECT handle FROM meta_program_truth ORDER BY handle").fetchall()
    ]
    attempt_counts: dict[int, int] = {
        int(row[0]): int(row[1])
        for row in tx.execute("SELECT message, COUNT(*) FROM msg_attempts GROUP BY message").fetchall()
    }
    old_messages = tx.execute("SELECT * FROM msg_messages ORDER BY id").fetchall()

    # Translate and validate EVERY row before issuing any INSERT (fail-closed on unknown kind/state/when).
    mapped_messages = [
        map_message_row(
            row,
            attempt_count=attempt_counts.get(int(row["id"]), 0),
            completed_receipts=completed_receipts,
        )
        for row in old_messages
    ]

    if program_ids:
        tx.executemany("INSERT INTO programs (id) VALUES (?)", [(pid,) for pid in program_ids])

    if mapped_messages:
        tx.executemany(
            _MESSAGE_INSERT_SQL,
            [tuple(msg[key] for key in _MESSAGE_KEYS) for msg in mapped_messages],
        )

    tx.execute(
        "INSERT INTO cutover (id, boot_id, recorded_at) VALUES (1, ?, ?)",
        (boot_id, float(now)),
    )

    messages_by_state: dict[str, int] = {}
    for msg in mapped_messages:
        st = msg["state"]
        messages_by_state[st] = messages_by_state.get(st, 0) + 1

    return {
        "programs_carried": len(program_ids),
        "sessions_carried": 0,
        "messages_carried": len(mapped_messages),
        "messages_by_state": messages_by_state,
    }
