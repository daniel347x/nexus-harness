"""One-time C7 host-store transfer from legacy host.sqlite3 into engine.sqlite3 (Unit 3 U3-P16 / 3j).

Temporary migration helper deleted whole in the next commit after the verified C7 run (MigrationSpec §5.6
step 11; Unit 3 §10 U3-P16). Copies every live Claude session and every live and closed Neon session from
predecessor ``host.sqlite3`` tables into ``engine.sqlite3`` ``sessions`` once each (insert-only), writes
atomic F2 ``X6`` ``purges.pending`` rows for carried closed Neon rows, verifies the Neon row count before
dropping all 27 legacy ``host.sqlite3`` tables as its sole done fact, and carries zero lasting
compatibility path, zero synthetic defaults, and zero unproved FIFO probes.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import math
from pathlib import Path
import re
import sys
import time
from typing import Any

_AP_ID_RE = re.compile(r"^\[ap:[A-Za-z0-9_-]+\]$")

# Fixed pin-launcher role table (28dab6a91 config/claude-headless-roles.json, host.py, antigravity.py,
# oc_seat.py, oc_launch.py, claude_manager_headless.py, config/seat_roles.toml). Any unrecognized or
# missing role refuses fail-closed before any write (sessions.role is TEXT NOT NULL).
LEGACY_ROLE_MAP: dict[str, str] = {
    "Manager": "manager",
    "manager": "manager",
    "conductor": "conductor",
    "conductor_fork": "conductor_fork",
    "manager_fork": "manager_fork",
    "worker": "worker",
    "helper": "helper",
    "base": "base",
    "seat": "seat",
    "standing": "standing",
    "inbox": "inbox",
    "desk": "desk",
    "allocator": "allocator",
    "desk-run": "desk-run",
    "desk-explain": "desk-explain",
    "desk-grill": "desk-grill",
    "relay-leg": "relay-leg",
    "relay-auditor": "relay-auditor",
}

_CLOSED_CLAUDE_STATES: frozenset[str] = frozenset({
    "exited",
    "launch_failed",
    "launch_blocked",
})

_CLOSED_NEON_STATES: frozenset[str] = frozenset({
    "closed",
    "ended",
    "exited",
    "failed",
    "setup_failed",
    "closing_failed_start",
})

# Carried session fields, including the lifecycle facts; retired park and close fields are never written.
_SESSION_COLUMNS: tuple[str, ...] = (
    "id",
    "engine",
    "program",
    "socket",
    "parent",
    "role",
    "model",
    "requested_model",
    "requested_ladder",
    "requested_rung",
    "generation",
    "pid",
    "pid_start",
    "boot_id",
    "binding_sha256",
    "spool",
    "read_offset",
    "seat",
    "seat_number",
    "holds_seat",
    "seat_input",
    "covered_seq",
    "stop_kind",
    "stopped_at",
    "context_tokens",
    "context_window",
    "context_at",
    "started_at",
    "started_by_job",
    "live_state",
    "last_activity_at",
    "stop_act_generation",
    "engine_session_id",
    "program_kind",
    "transcript_path",
    "run_dir",
    "run_scope",
    "drained_generation",
    "close_on_done",
    "label",
    "excluded_families",
    "prompt_source",
    "row",
    "context_target",
    "login",
    "login_dir",
    "login_scope",
    "pool",
    "pool_read",
    "cwd",
    "effort",
)

_SESSION_INSERT_SQL: str = (
    f"INSERT OR IGNORE INTO sessions ({', '.join(_SESSION_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in _SESSION_COLUMNS)})"
)

_VERIFY_CHUNK_SIZE = 500


class TransferRefused(RuntimeError):
    """Typed fail-closed refusal raised before any write or legacy-table drop."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _ensure_scripts_on_path() -> None:
    scripts_dir = str(Path(__file__).resolve().parents[1])
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)


def _opt_ap_id(raw: Any) -> str | None:
    if isinstance(raw, str) and _AP_ID_RE.fullmatch(raw):
        return raw
    return None


def _opt_str(raw: Any) -> str | None:
    if isinstance(raw, str) and raw.strip():
        return raw
    return None


def _opt_finite_float(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    val = float(raw)
    return val if math.isfinite(val) else None


def _opt_pos_int(raw: Any) -> int | None:
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 1:
        return raw
    return None


def _opt_nonneg_int(raw: Any) -> int | None:
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    return None


def _override_row(labels: Any) -> str | None:
    if isinstance(labels, Mapping) and labels.get("row_by") == "override":
        raw_row = _opt_str(labels.get("row"))
        if raw_row is not None:
            return raw_row.strip()
    return None


def _map_role(raw: Any, *, session_id: str) -> str:
    if isinstance(raw, str) and raw in LEGACY_ROLE_MAP:
        return LEGACY_ROLE_MAP[raw]
    raise TransferRefused(
        "unknown_legacy_role",
        f"legacy session {session_id!r} has unmapped role {raw!r}",
    )


def _parse_witness(pid_raw: Any, witness_raw: Any) -> tuple[int | None, int | None, str | None]:
    """Parse predecessor process witness strictly all-or-none (I-9 / T2R10-3 (b))."""
    pid = _opt_pos_int(pid_raw)
    if pid is None or not isinstance(witness_raw, Mapping):
        return (None, None, None)

    w_pid = witness_raw.get("pid")
    if w_pid is not None and (isinstance(w_pid, bool) or not isinstance(w_pid, int) or w_pid != pid):
        return (None, None, None)

    raw_ticks = witness_raw.get("start_ticks")
    if isinstance(raw_ticks, bool):
        return (None, None, None)
    if isinstance(raw_ticks, int):
        if raw_ticks <= 0:
            return (None, None, None)
        pid_start = raw_ticks
    elif isinstance(raw_ticks, str):
        if not (raw_ticks.isascii() and raw_ticks.isdigit()):
            return (None, None, None)
        pid_start = int(raw_ticks)
        if pid_start <= 0:
            return (None, None, None)
    else:
        return (None, None, None)

    raw_boot = witness_raw.get("boot_id")
    if not isinstance(raw_boot, str) or not raw_boot or raw_boot != raw_boot.strip():
        return (None, None, None)

    return (pid, pid_start, raw_boot)


def _canonical_live_neon_model(choices: Any) -> str | None:
    """Return canonical antigravity/<native> ONLY when legacy choices.verified is True."""
    if not isinstance(choices, Mapping) or choices.get("verified") is not True:
        return None
    applied = _opt_str(choices.get("applied_model"))
    if applied is None:
        return None
    _ensure_scripts_on_path()
    import oc_backend

    try:
        return oc_backend.canonical_model_id("antigravity", applied)
    except oc_backend.SeatError:
        return None


def _base_session_row() -> dict[str, Any]:
    row = {col: None for col in _SESSION_COLUMNS}
    row["holds_seat"] = 0
    row["covered_seq"] = 0
    row["close_on_done"] = 0
    row["live_state"] = "running"
    return row


def _is_live_claude(record: Mapping[str, Any]) -> bool:
    if bool(record.get("archived")):
        return False
    if record.get("owner") == "gone":
        return False
    close_obj = record.get("close")
    if isinstance(close_obj, Mapping) and close_obj.get("state") == "closed":
        return False
    if record.get("state") in _CLOSED_CLAUDE_STATES:
        return False
    return True


def map_legacy_claude_row(
    sid: str,
    raw_record: str | Mapping[str, Any],
    stream_ends_map: Mapping[tuple[str, int], int] | None = None,
) -> dict[str, Any] | None:
    """Decode and map one legacy Claude ``sessions`` row, or return ``None`` if non-live."""
    if isinstance(raw_record, str):
        try:
            decoded = json.loads(raw_record)
        except json.JSONDecodeError as exc:
            raise TransferRefused(
                "corrupt_legacy_record",
                f"legacy Claude session {sid!r} record is not valid JSON: {exc}",
            ) from None
        if not isinstance(decoded, dict):
            raise TransferRefused(
                "corrupt_legacy_record",
                f"legacy Claude session {sid!r} record must be a JSON object",
            )
        record: Mapping[str, Any] = decoded
    elif isinstance(raw_record, Mapping):
        record = raw_record
    else:
        raise TransferRefused(
            "corrupt_legacy_record",
            f"legacy Claude session {sid!r} record has unexpected type {type(raw_record).__name__}",
        )

    if not _is_live_claude(record):
        return None

    clean_sid = _opt_str(sid)
    exec_id = _opt_str(record.get("execution_id")) or (f"cc-{clean_sid}" if clean_sid is not None else None)
    if exec_id is None or not exec_id.startswith("cc-"):
        raise TransferRefused(
            "corrupt_legacy_record",
            f"legacy Claude session {sid!r} has invalid execution_id {exec_id!r}",
        )

    role = _map_role(record.get("role"), session_id=exec_id)
    program = _opt_ap_id(record.get("program"))
    socket = _opt_ap_id(record.get("socket"))
    parent = _opt_str(record.get("parent"))
    gen = _opt_pos_int(record.get("generation"))
    pid, pid_start, boot_id = _parse_witness(record.get("pid"), record.get("process_witness"))
    run_dir = _opt_str(record.get("run_dir"))
    spool = str(Path(run_dir) / "stdout.bin") if run_dir is not None else None
    read_offset = (
        stream_ends_map.get((sid, gen))
        if (stream_ends_map is not None and gen is not None and run_dir is not None)
        else None
    )

    out = _base_session_row()
    out.update(
        id=exec_id,
        engine="claude",
        program=program,
        socket=socket,
        parent=parent,
        role=role,
        # Claude model enters None at C7 (never legacy init model; zero unproved FIFO readback per U3F-F2-2 / D-510).
        model=None,
        generation=gen,
        pid=pid,
        pid_start=pid_start,
        boot_id=boot_id,
        # Core LOCK [ap:ZOOST3] / [ap:681MOM]: every carried session enters binding_sha256=None.
        binding_sha256=None,
        spool=spool,
        read_offset=read_offset,
        started_at=_opt_finite_float(record.get("first_launched_at")),
        last_activity_at=_opt_finite_float(record.get("first_launched_at")),
        program_kind="program" if program is not None else None,
        run_dir=run_dir,
        cwd=_opt_str(record.get("cwd")),
        effort=_opt_str(record.get("requested_effort")),
        row=_override_row(record.get("labels")),
    )
    return out


def map_legacy_neon_row(
    row_mapping: Mapping[str, Any],
    *,
    now: float,
) -> tuple[dict[str, Any], bool]:
    """Decode and map one legacy ``agy_sessions`` row (live or closed); returns ``(session_row, is_closed)``."""
    host_uuid = _opt_str(row_mapping.get("host_uuid"))
    body_raw = row_mapping.get("body_json")
    if not isinstance(body_raw, str):
        raise TransferRefused(
            "corrupt_legacy_record",
            f"legacy Neon session {host_uuid!r} body_json must be a JSON string",
        )
    try:
        body = json.loads(body_raw)
    except json.JSONDecodeError as exc:
        raise TransferRefused(
            "corrupt_legacy_record",
            f"legacy Neon session {host_uuid!r} body_json is not valid JSON: {exc}",
        ) from None
    if not isinstance(body, dict):
        raise TransferRefused(
            "corrupt_legacy_record",
            f"legacy Neon session {host_uuid!r} body_json must decode to a JSON object",
        )

    labels_raw = row_mapping.get("labels_json")
    if labels_raw is None or labels_raw == "":
        labels: dict[str, Any] = {}
    elif isinstance(labels_raw, str):
        try:
            decoded_labels = json.loads(labels_raw)
        except json.JSONDecodeError as exc:
            raise TransferRefused(
                "corrupt_legacy_record",
                f"legacy Neon session {host_uuid!r} labels_json is not valid JSON: {exc}",
            ) from None
        if not isinstance(decoded_labels, dict):
            raise TransferRefused(
                "corrupt_legacy_record",
                f"legacy Neon session {host_uuid!r} labels_json must decode to a JSON object",
            )
        labels = decoded_labels
    else:
        raise TransferRefused(
            "corrupt_legacy_record",
            f"legacy Neon session {host_uuid!r} labels_json has unexpected type {type(labels_raw).__name__}",
        )

    raw_typed_nulls = body.get("_typed_nulls")
    if raw_typed_nulls is None:
        typed_nulls: frozenset[str] = frozenset()
    elif isinstance(raw_typed_nulls, list) and all(isinstance(k, str) for k in raw_typed_nulls):
        typed_nulls = frozenset(raw_typed_nulls)
    else:
        raise TransferRefused(
            "corrupt_legacy_record",
            f"legacy Neon session {host_uuid!r} _typed_nulls must be a list of strings",
        )

    def _col(name: str) -> Any:
        return None if name in typed_nulls else row_mapping.get(name)

    exec_id = _opt_str(_col("execution_id")) or (f"agy-{host_uuid}" if host_uuid is not None else None)
    if exec_id is None or not exec_id.startswith("agy-"):
        raise TransferRefused(
            "corrupt_legacy_record",
            f"legacy Neon session {host_uuid!r} has invalid execution_id {exec_id!r}",
        )

    role = _map_role(_col("role"), session_id=exec_id)
    close_obj = body.get("close") if isinstance(body.get("close"), Mapping) else {}
    is_closed = (
        bool(row_mapping.get("forgotten"))
        or (_col("owner") == "gone")
        or (_col("state") in _CLOSED_NEON_STATES)
        or (close_obj.get("state") == "closed")
    )

    program = _opt_ap_id(_col("program"))
    socket = _opt_ap_id(_col("socket"))
    parent = _opt_str(_col("parent"))
    engine_session_id = _opt_str(_col("native_session_id"))
    run_dir = _opt_str(_col("run_dir"))
    cwd = _opt_str(body.get("cwd"))
    effort = _opt_str(_col("effort"))
    gen = _opt_pos_int(body.get("generation"))
    started_at = _opt_finite_float(_col("first_launched_at"))
    row_label = _override_row(labels)

    if is_closed:
        closed_at = _opt_finite_float(close_obj.get("closed_at"))
        requested_at = _opt_finite_float(close_obj.get("requested_at"))
        last_activity_at: float | None = (
            closed_at if closed_at is not None else (requested_at if requested_at is not None else float(now))
        )
        model: str | None = None
        pid: int | None = None
        pid_start: int | None = None
        boot_id: str | None = None
        spool: str | None = None
        read_offset: int | None = None
    else:
        last_activity_at = started_at
        model = _canonical_live_neon_model(body.get("choices"))
        pid, pid_start, boot_id = _parse_witness(body.get("pid"), body.get("process_witness"))
        spool = str(Path(run_dir) / "stdout.bin") if run_dir is not None else None
        offsets = body.get("acp_offsets")
        read_offset = (
            _opt_nonneg_int(offsets.get("stdout"))
            if (isinstance(offsets, Mapping) and run_dir is not None)
            else None
        )

    out = _base_session_row()
    out.update(
        id=exec_id,
        engine="antigravity",
        program=program,
        socket=socket,
        parent=parent,
        role=role,
        model=model,
        generation=gen,
        pid=pid,
        pid_start=pid_start,
        boot_id=boot_id,
        # Core LOCK [ap:ZOOST3] / [ap:681MOM]: every carried session enters binding_sha256=None.
        binding_sha256=None,
        spool=spool,
        read_offset=read_offset,
        started_at=started_at,
        live_state="stopped" if is_closed else "running",
        last_activity_at=last_activity_at,
        stop_act_generation=gen if is_closed else None,
        engine_session_id=engine_session_id,
        program_kind="program" if program is not None else None,
        run_dir=run_dir,
        cwd=cwd,
        effort=effort,
        row=row_label,
    )
    return (out, is_closed)


def _count_sessions_present(tx: Any, session_ids: Sequence[str]) -> int:
    total = 0
    for idx in range(0, len(session_ids), _VERIFY_CHUNK_SIZE):
        chunk = session_ids[idx : idx + _VERIFY_CHUNK_SIZE]
        placeholders = ", ".join("?" for _ in chunk)
        row = tx.execute(
            f"SELECT COUNT(*) FROM sessions WHERE id IN ({placeholders})",
            tuple(chunk),
        ).fetchone()
        total += int(row[0])
    return total


# @beacon[
#   id=opc@transfer_host_at_c7,
#   slice_labels=opc-host-store,
#   kind=ast,
#   comment=One-time C7 host-store transfer (U3-P16, temporary until C7 step 11 deletion): while legacy tables remain in host.sqlite3, validates and insert-only transfers live Claude and all live/closed Neon rows into engine.sqlite3 in one transaction with atomic X6 purge rows, verifies the Neon count, and drops all 27 legacy tables as its sole done fact.,
# ]
def transfer_host_at_c7(
    host_store: Any,
    engine_store: Any,
    *,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Run the one-time C7 host-store transfer if any legacy host.sqlite3 table still exists."""
    present = host_store.present_legacy_tables()
    if not present:
        return None

    present_set = frozenset(present)
    ts = time.time() if now is None else float(now)

    # Read and validate ALL predecessor rows strictly before opening engine.sqlite3's write transaction.
    stream_ends_map: dict[tuple[str, int], int] = {}
    if "stream_ends" in present_set:
        for row in host_store.db.execute(
            "SELECT sid, generation, end FROM stream_ends WHERE stream = 'stdout'"
        ).fetchall():
            r_sid = row["sid"]
            r_gen = _opt_pos_int(row["generation"])
            r_end = _opt_nonneg_int(row["end"])
            if isinstance(r_sid, str) and r_gen is not None and r_end is not None:
                stream_ends_map[(r_sid, r_gen)] = r_end

    claude_rows: list[dict[str, Any]] = []
    claude_skipped_closed = 0
    seen_ids: set[str] = set()
    if "sessions" in present_set:
        for row in host_store.db.execute("SELECT sid, record FROM sessions ORDER BY sid ASC").fetchall():
            mapped = map_legacy_claude_row(row["sid"], row["record"], stream_ends_map)
            if mapped is None:
                claude_skipped_closed += 1
                continue
            sid_key = mapped["id"]
            if sid_key in seen_ids:
                raise TransferRefused(
                    "corrupt_legacy_record",
                    f"duplicate legacy Claude execution_id {sid_key!r}",
                )
            seen_ids.add(sid_key)
            claude_rows.append(mapped)

    neon_rows: list[tuple[dict[str, Any], bool]] = []
    closed_neon_ids: list[str] = []
    expected_neon_count = 0
    if "agy_sessions" in present_set:
        expected_neon_count = int(host_store.db.execute("SELECT COUNT(*) FROM agy_sessions").fetchone()[0])
        for row in host_store.db.execute("SELECT * FROM agy_sessions ORDER BY host_uuid ASC").fetchall():
            mapped, is_closed = map_legacy_neon_row(dict(row), now=ts)
            sid_key = mapped["id"]
            if sid_key in seen_ids:
                raise TransferRefused(
                    "corrupt_legacy_record",
                    f"duplicate legacy Neon execution_id {sid_key!r}",
                )
            seen_ids.add(sid_key)
            neon_rows.append((mapped, is_closed))
            if is_closed:
                closed_neon_ids.append(sid_key)
        if len(neon_rows) != expected_neon_count:
            raise TransferRefused(
                "neon_transfer_count_mismatch",
                f"decoded {len(neon_rows)} Neon rows from agy_sessions, expected {expected_neon_count}",
            )

    claude_inserted = 0
    claude_existing = 0
    neon_live_inserted = 0
    neon_closed_inserted = 0
    neon_existing = 0

    # Step 1: ONE insert-only engine.sqlite3 transaction (+ atomic X6 for newly inserted closed Neon rows).
    if claude_rows or neon_rows or ("agy_sessions" in present_set and expected_neon_count > 0):
        _ensure_scripts_on_path()
        from engine import identity as engine_identity, state as engine_state

        if closed_neon_ids:
            exts = engine_identity.load_extension_fillers()
            write_modules: str | tuple[str, ...] = engine_state.park_write_modules()
        else:
            exts = None
            write_modules = "state"

        with engine_store.write(write_modules) as tx:
            if exts is not None:
                engine_state.check_tx_modules(tx, exts, ("X6",))

            for row_dict in claude_rows:
                cur = tx.execute(_SESSION_INSERT_SQL, tuple(row_dict[col] for col in _SESSION_COLUMNS))
                if cur.rowcount == 1:
                    claude_inserted += 1
                else:
                    claude_existing += 1

            for row_dict, is_closed in neon_rows:
                cur = tx.execute(_SESSION_INSERT_SQL, tuple(row_dict[col] for col in _SESSION_COLUMNS))
                if cur.rowcount == 1:
                    if is_closed:
                        neon_closed_inserted += 1
                        assert exts is not None
                        for _piece, hook in exts.hooks_for("X6"):
                            hook(tx, session=row_dict["id"], closer=None, door=None, now=ts)
                    else:
                        neon_live_inserted += 1
                else:
                    neon_existing += 1

            # Verify Neon count BEFORE committing & before dropping agy_sessions (design/08-s8-V6LXFU.md:174).
            if "agy_sessions" in present_set:
                neon_ids = [row_dict["id"] for row_dict, _ in neon_rows]
                present_neon_count = _count_sessions_present(tx, neon_ids)
                if len(neon_rows) != expected_neon_count or present_neon_count != expected_neon_count:
                    raise TransferRefused(
                        "neon_transfer_count_mismatch",
                        f"expected {expected_neon_count} Neon rows in sessions, found {present_neon_count}",
                    )

    # Step 2: ONE host.sqlite3 transaction dropping all 27 legacy tables — the sole done fact.
    dropped = host_store.drop_legacy_tables()
    return {
        "claude_inserted": claude_inserted,
        "claude_existing": claude_existing,
        "claude_skipped_closed": claude_skipped_closed,
        "neon_live_inserted": neon_live_inserted,
        "neon_closed_inserted": neon_closed_inserted,
        "neon_existing": neon_existing,
        "neon_total_verified": expected_neon_count,
        "legacy_tables_present": list(present),
        "legacy_tables_dropped": len(dropped),
    }
